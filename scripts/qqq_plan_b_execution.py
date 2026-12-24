#!/usr/bin/env python3
"""Prepare and reconcile Plan B Robinhood orders against a ledger snapshot.

The caller must publish the modified snapshot with GitHub's current file SHA
before using an order payload. This module does not call a broker or GitHub.
"""
import argparse
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from options_overlay import parse_occ
from qqq_leap import _apply_fills, _config, _lock_ledger, _save_ledger
from signals import load_json, save_json


EASTERN = ZoneInfo("America/New_York")
ORDER_FIELD = {"buy": "buys", "take_profit": "gtc_targets", "protective": "sells"}
WORKING = {"unconfirmed", "queued", "confirmed", "partially_filled", "pending_cancelled"}
TERMINAL = {"filled", "cancelled", "rejected", "failed", "voided"}
TENORS = {"dte~90", "dte~180", "dte~365"}
USD_PER_CONTRACT_FEE_RESERVE = Decimal("1")


def number(value):
    parsed = Decimal(str(value))
    if not parsed.is_finite() or parsed < 0:
        raise ValueError("invalid nonnegative amount")
    return parsed


def quantity(value):
    parsed = number(value)
    if parsed != parsed.to_integral_value():
        raise ValueError("expected an integer number of contracts")
    return int(parsed)


def iso_time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timestamp must specify a timezone")
    return result


def fresh(value, now):
    if not timedelta(seconds=-5) <= now - iso_time(value) <= timedelta(seconds=120):
        raise ValueError("snapshot or signal quote is stale")


def rows_from_pages(pages, field):
    """Require every broker page and reject repeated record identities."""
    if not isinstance(pages, list) or not pages:
        raise ValueError(f"missing broker {field} pages")
    rows = []
    for index, page in enumerate(pages):
        data = page["data"]
        if bool(data.get("next")) != (index < len(pages) - 1):
            raise ValueError(f"incomplete broker {field} pagination")
        items = data[field]
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError(f"invalid broker {field} response")
        rows.extend(items)
    key = "id" if field == "orders" else "option_id"
    if len({row[key] for row in rows}) != len(rows):
        raise ValueError(f"duplicate broker {field} records")
    return rows


def broker_snapshot(raw, account, now):
    """Build the execution snapshot directly from account-scoped connector replies."""
    if raw["account_number"] != account:
        raise ValueError("broker snapshot account mismatch")
    clock = raw["clock"]
    if isinstance(clock.get("result"), str):
        clock = json.loads(clock["result"])
    fresh(clock["timestamp"], now)
    day = now.astimezone(EASTERN).date().isoformat()
    if (clock["is_open"] is not True or now >= iso_time(clock["next_close"])
            or iso_time(clock["timestamp"]).astimezone(EASTERN).date().isoformat() != day):
        raise ValueError("market clock is outside the current regular session")

    quotes = raw["quote"]["data"]["results"]
    qqq_quotes = [q["quote"] for q in quotes if q and q["symbol"] == "QQQ"]
    if len(qqq_quotes) != 1 or not qqq_quotes[0]:
        raise ValueError("missing unique QQQ quote")
    quote = qqq_quotes[0]
    if quote["has_traded"] is not True or quote["state"] != "active" or not number(quote["last_trade_price"]):
        raise ValueError("QQQ regular-session quote is unavailable")
    fresh(quote["venue_last_trade_time"], now)

    portfolio = raw["portfolio"]["data"]
    power = portfolio["buying_power"]
    if portfolio["currency"] != "USD" or not power or power["display_currency"] != "USD":
        raise ValueError("missing USD buying power")
    cash = Decimal(str(portfolio["cash"]))
    unleveraged = Decimal(str(power["unleveraged_buying_power"]))
    if not cash.is_finite() or not unleveraged.is_finite():
        raise ValueError("invalid account amounts")

    instruments = raw["instruments"]["data"]["instruments"]
    by_id = {instrument["id"]: instrument for instrument in instruments}
    if len(by_id) != len(instruments):
        raise ValueError("duplicate broker option instruments")
    holdings = {}
    for position in rows_from_pages(raw["positions"], "positions"):
        if position["chain_symbol"] != "QQQ" or not quantity(position["quantity"]):
            continue
        contract = by_id.get(position["option_id"])
        if not contract or contract["chain_symbol"] != "QQQ" or contract["expiration_date"] != position["expiration_date"]:
            raise ValueError("missing verified instrument for QQQ holding")
        if contract["type"] != "call":
            continue
        strike = number(contract["strike_price"]) * 1000
        if (position["type"] != "long" or number(position["trade_value_multiplier"]) != 100
                or number(contract["trade_value_multiplier"]) != 100 or not 0 < strike < 10**8
                or strike != strike.to_integral_value()):
            raise ValueError("unsupported QQQ call position")
        expiry = date.fromisoformat(contract["expiration_date"])
        occ = f"QQQ{expiry:%y%m%d}C{int(strike):08d}"
        if occ in holdings or any(quantity(position.get(key, 0)) for key in
                                  ("pending_assignment_quantity", "pending_exercise_quantity", "pending_expiration_quantity")):
            raise ValueError("QQQ holding requires broker reconciliation")
        holdings[occ] = quantity(position["quantity"])

    working, held_cash, unknown_reserve = [], Decimal("0"), False
    for order in rows_from_pages(raw["orders"], "orders"):
        if order["state"] in TERMINAL:
            continue
        if order["state"] not in WORKING:
            raise ValueError("broker returned an unknown live order status")
        pending = quantity(order["pending_quantity"])
        if order["direction"] == "debit":
            price = number(order["price"] or 0)
            multiplier = number(order["trade_value_multiplier"] or 0)
            if order["type"] != "limit" or not price or not multiplier:
                unknown_reserve = True
            else:
                held_cash += pending * (price * multiplier + USD_PER_CONTRACT_FEE_RESERVE)
        if order["chain_symbol"] == "QQQ":
            if not order["legs"] or any(not leg.get("option_id") or leg["side"] not in ("buy", "sell")
                                        for leg in order["legs"]):
                raise ValueError("working QQQ option order has missing leg identifiers")
            working.extend({"id": order["id"], "option_id": leg["option_id"], "side": leg["side"]}
                           for leg in order["legs"])

    return {"account_number": account, "observed_at": clock["timestamp"],
            "plan_quote_at": quote["venue_last_trade_time"], "session_date": day, "regular_session": True,
            "qqq_spot": quote["last_trade_price"],
            "positions": holdings, "working_orders": working, "cash": str(max(cash, 0)),
            "unleveraged_buying_power": str(max(unleveraged, 0)), "reserved_buy_premium": str(held_cash),
            "order_fee_reserve": str(USD_PER_CONTRACT_FEE_RESERVE), "buy_reserve_unknown": unknown_reserve}


def limit_at_tick(value, ticks):
    cutoff = number(ticks["cutoff_price"])
    above, below = number(ticks["above_tick"]), number(ticks["below_tick"])
    if not above or not below:
        raise ValueError("invalid broker price increment")
    tick = below if value < cutoff else above
    rounded = (value / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    if value < cutoff <= rounded:
        rounded = (cutoff / above).to_integral_value(rounding=ROUND_CEILING) * above
    return rounded


def claim(ledger, plan, snapshot, instrument, role, index, account, now):
    """Claim one exact engine order or return None when already covered."""
    if ledger.get("halted") or plan.get("halted") or plan.get("enabled") is not True:
        raise ValueError("Plan B is disabled or halted")
    if plan.get("simulation_only") is not False or snapshot["account_number"] != account:
        raise ValueError("live plan and matching broker account are required")
    fresh(snapshot["observed_at"], now)
    fresh(snapshot["plan_quote_at"], now)
    day = now.astimezone(EASTERN).date().isoformat()
    if plan["date"] != day or snapshot["session_date"] != day or not snapshot["regular_session"]:
        raise ValueError("orders require a current regular market session")
    if "qqq_spot" in snapshot and abs(number(snapshot["qqq_spot"]) - number(plan["spot"])) > Decimal("0.00005"):
        raise ValueError("plan and execution snapshot reference different QQQ quotes")
    candidates = plan[ORDER_FIELD[role]]
    if not 0 <= index < len(candidates):
        raise ValueError("order index is out of range")
    order = candidates[index]
    occ = order["occ"]
    contract = parse_occ(occ)
    if (not contract or contract["underlying"] != "QQQ" or contract["type"] != "C"
            or instrument["chain_symbol"] != "QQQ" or instrument["type"] != "call"
            or instrument["expiration_date"] != contract["expiry"]
            or number(instrument["strike_price"]) != number(contract["strike"])
            or number(instrument["trade_value_multiplier"]) != 100):
        raise ValueError("Robinhood instrument does not match the engine's QQQ call")
    if instrument.get("tradability") != "tradable" or instrument.get("state") != "active":
        raise ValueError("option is not active and tradable")
    option_id = str(UUID(instrument["id"]))
    qty = quantity(order["contracts"])
    price = number(order["limit_price"])
    if not qty or not price or order["order_type"] != "limit":
        raise ValueError("positive limit price and contract quantity are required")
    intents = ledger.setdefault("plan_b_order_intents", {})
    working = [o for o in snapshot["working_orders"] if o["option_id"] == option_id]
    positions = ledger.get("positions", {})
    logged = {symbol: quantity(position["contracts"]) for symbol, position in positions.items()}
    if {symbol: quantity(size) for symbol, size in snapshot["positions"].items()} != logged:
        raise ValueError("broker QQQ holdings and ledger disagree")
    pos = positions.get(occ)
    held = quantity(pos["contracts"]) if pos else 0

    if role == "buy":
        entry = plan["plan_b"]
        continuing = entry.get("continuing") is True and order["rung"] in (entry.get("open_tenors") or [])
        # 反弹买点 (用户 2026-12-21「加入 H 加反弹」) 不看档位; 档位信号仍须是新档
        fresh_signal = entry.get("kind") == "rebound" or entry["rung"] > entry["consumed_rung"]
        if (not plan.get("entry_signal") or entry.get("blocked") or entry["date"] != day
                or (not fresh_signal and not continuing)
                or qty > int(order.get("quota", 1))
                or order["rung"] not in TENORS or order["action"] != "buy_to_open"
                or order["time_in_force"] != "gfd"):
            raise ValueError("no valid new Plan B rung for this buy")
        signal = entry.get("signal_key") or f"{number(entry['reset_high']).normalize()}:{entry['rung']}"
        key = f"buy:{signal}:{order['rung']}"
        if key in intents:
            return None
        if any(i["status"] == "submitting" for i in intents.values()):
            raise ValueError("reconcile the unresolved submission before using cash for another buy")
        if any(o["side"] == "buy" for o in working):
            raise ValueError("a buy for this contract is already working")
        if snapshot.get("buy_reserve_unknown"):
            raise ValueError("outstanding debit order has no known cash reserve")
        # 在途买单只扣一次 (用户 2026-12-24「修一下吧」): 券商的 buying_power 已冻结在途买单,
        # 所以在途金额只从 cash 里扣, 再与 buying_power 取小。原写法是两者取小后再扣一次在途,
        # 12-22 第 2 档时把 90 天在途单 ($1,431) 扣了两遍, 365 天那张被误判买不起。
        # 若 cash 本身也已扣过在途单, 本式退化为原写法 (仍偏保守), 不会多花钱也不会借钱。
        remaining = min(number(snapshot["cash"]) - number(snapshot["reserved_buy_premium"]),
                        number(snapshot["unleveraged_buying_power"]))
        if qty * price * 100 + number(snapshot["order_fee_reserve"]) > remaining:
            raise ValueError("current cash is insufficient for the whole order")
        if limit_at_tick(price, instrument["min_ticks"]) != price:
            raise ValueError("engine buy limit is not accepted on the broker price grid")
        buy_context = {k: order[k] for k in ("occ", "rung", "contracts", "quota", "limit_price", "delta", "dte", "spread_pct", "entry_spot",
                                             "entry_day_return_pct") if k in order}
        context = {"plan_b": entry, "simulation_only": False, "buys": [buy_context]}
        side, effect, reason = "buy", "open", "plan_b_entry"
    else:
        if not held or qty != held or order["action"] != "sell_to_close":
            raise ValueError("sell quantity must match the reconciled holding")
        if any(o["side"] == "sell" for o in working):
            raise ValueError("an active sell must be reconciled before a new sell")
        if role == "take_profit":
            if order["time_in_force"] != "gtc":
                raise ValueError("take profit must be GTC")
            price = limit_at_tick(number(pos["entry_fill_price"]) * Decimal("1.30"), instrument["min_ticks"])
        elif order["time_in_force"] != "gfd" or not order.get("requires_gtc_reconciliation"):
            raise ValueError("protective exit must come from the reconciled engine output")
        elif limit_at_tick(price, instrument["min_ticks"]) != price:
            raise ValueError("engine exit limit is not accepted on the broker price grid")
        seen = sum(t["side"] == "buy" and t["symbol"] == occ for t in ledger.get("trades", []))
        key = f"{role}:{occ}:{seen}:{qty}:{price.normalize()}"
        while key in intents and intents[key]["status"] == "cancelled":
            key = f"{role}:{intents[key]['ref_id']}"
        if key in intents:
            return None
        sell_context = {k: order[k] for k in ("occ", "held_trading_days", "reason") if k in order}
        context = {"plan_b": plan["plan_b"], "simulation_only": False, "sells": [sell_context]}
        side, effect, reason = "sell", "close", order.get("reason", "take_profit")

    booked_gtc_ids = set()
    for intent in intents.values():
        if intent["occ"] != occ or intent["status"] in TERMINAL:
            continue
        broker_order_id = intent.get("broker_order_id")
        booked_gtc = (intent["payload"]["time_in_force"] == "gtc" and intent["reason"] == "take_profit"
                      and intent["status"] in WORKING - {"pending_cancelled"}
                      and broker_order_id and any(o["side"] == "sell" and o.get("id") == broker_order_id
                                                  for o in working))
        if role != "buy" or not booked_gtc:
            raise ValueError("there is an unresolved or active intent for this contract")
        booked_gtc_ids.add(broker_order_id)
    if role == "buy" and any(o["side"] == "sell" and o.get("id") not in booked_gtc_ids for o in working):
        raise ValueError("an untracked working sell requires reconciliation")
    ref_id = str(uuid5(NAMESPACE_URL, "claudeaqos-plan-b:" + key))
    payload = {"ref_id": ref_id, "legs": [{"option_id": option_id, "position_effect": effect, "side": side}],
               "quantity": str(qty), "type": "limit", "price": format(price, "f"),
               "time_in_force": order["time_in_force"], "market_hours": "regular_hours"}
    intents[key] = {"occ": occ, "status": "submitting", "ref_id": ref_id, "payload": payload,
                    "context": context, "reason": reason}
    return {"key": key, "broker_order": {"account_number": account, **payload}}


def reconcile(ledger, key, receipt, *, submission_response=False):
    """Validate a broker receipt and return ordered execution records."""
    intent = ledger["plan_b_order_intents"][key]
    expected = intent["payload"]
    actual_id = str(UUID(receipt["id"]))
    if intent.get("broker_order_id"):
        if intent["broker_order_id"] != actual_id:
            raise ValueError("broker order ID changed")
    elif receipt.get("ref_id") != intent["ref_id"] and not submission_response:
        raise ValueError("unconfirmed submission requires a matching reference")
    # Robinhood 按 approval id 下单, 回执 ref_id 与提交值不同 (工具文档明说); 只有本轮直接提交的回执
    # 或已绑定的同一券商订单 ID 才可接受不同 ref_id, 其余仍须引用一致。
    if (receipt.get("ref_id") and receipt["ref_id"] != intent["ref_id"]
            and not (submission_response or intent.get("broker_order_id"))):
        raise ValueError("broker returned a different reference")
    legs = receipt["legs"]
    target = expected["legs"][0]
    if (receipt["chain_symbol"] != "QQQ" or len(legs) != 1
            or any(legs[0].get(k) != target[k] for k in target)
            or legs[0].get("option_type") != "call"
            or quantity(legs[0]["ratio_quantity"]) != 1
            or quantity(receipt["quantity"]) != quantity(expected["quantity"])
            or number(receipt["price"]) != number(expected["price"])
            or receipt["time_in_force"] != expected["time_in_force"]
            or receipt["market_hours"] != "regular_hours" or receipt["type"] != "limit"
            or receipt.get("trigger", "immediate") != "immediate"):
        raise ValueError("broker order differs from the claimed order")
    state = receipt["state"]
    if state not in WORKING | TERMINAL or (intent["status"] in TERMINAL and intent["status"] != state):
        raise ValueError("broker order state requires manual reconciliation")
    fills = []
    for fill in legs[0].get("executions") or []:
        fill_id = str(UUID(fill["id"]))
        trade_date = iso_time(fill["timestamp"]).astimezone(EASTERN).date().isoformat()
        if fill.get("trade_date", trade_date) != trade_date:
            raise ValueError("broker execution date and timestamp disagree")
        price, limit = number(fill["price"]), number(expected["price"])
        if ((target["side"] == "buy" and price > limit)
                or (target["side"] == "sell" and price < limit)):
            raise ValueError("broker execution price violates the claimed limit")
        fills.append({"fill_id": fill_id, "side": target["side"], "symbol": intent["occ"],
                      "qty": quantity(fill["quantity"]), "price": float(price), "date": trade_date,
                      "reason": intent["reason"]})
    processed = quantity(receipt["processed_quantity"])
    if (sum(f["qty"] for f in fills) != processed or len({f["fill_id"] for f in fills}) != len(fills)
            or not intent.get("processed_quantity", 0) <= processed <= quantity(expected["quantity"])
            or (state == "filled" and processed != quantity(expected["quantity"]))
            or (state in {"queued", "confirmed", "rejected", "failed", "voided"} and processed)):
        raise ValueError("broker fills disagree with order quantity")
    intent.update(status=state, broker_order_id=actual_id, processed_quantity=processed)
    return intent, sorted(fills, key=lambda f: f["date"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger")
    parser.add_argument("--config", default="strategy/qqq_leap.json")
    parser.add_argument("--account-config", default="strategy/config.json")
    sub = parser.add_subparsers(dest="command", required=True)
    snapshot = sub.add_parser("snapshot")
    snapshot.add_argument("--raw", required=True)
    snapshot.add_argument("--out", required=True)
    prepare = sub.add_parser("claim")
    for name in ("plan", "snapshot", "instrument"):
        prepare.add_argument("--" + name, required=True)
    prepare.add_argument("--role", required=True, choices=ORDER_FIELD)
    prepare.add_argument("--index", type=int, required=True)
    observe = sub.add_parser("reconcile")
    observe.add_argument("--key", required=True)
    observe.add_argument("--receipt", required=True)
    observe.add_argument("--submission-response", action="store_true")
    args = parser.parse_args()
    args.plan_b = args.plan_b_live = True
    _config(args)
    account = load_json(args.account_config)["account_number"]
    if args.command == "snapshot":
        data = broker_snapshot(load_json(args.raw), account, datetime.now(timezone.utc))
        save_json(args.out, data)
        return
    if not args.ledger:
        parser.error("claim and reconcile require a ledger")
    with _lock_ledger(args.ledger):
        ledger = load_json(args.ledger)
        if args.command == "claim":
            intent = claim(ledger, load_json(args.plan), load_json(args.snapshot), load_json(args.instrument),
                           args.role, args.index, account, datetime.now(timezone.utc))
            if intent:
                _save_ledger(args.ledger, ledger)
            print(json.dumps({"claim": intent}))
            return
        receipt = load_json(args.receipt)
        if receipt["account_number"] != account:
            raise ValueError("broker receipt account mismatch")
        intent, fills = reconcile(ledger, args.key, receipt["order"],
                                  submission_response=args.submission_response)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            working = root / "ledger.json"
            context = root / "context.json"
            events = root / "fills.json"
            save_json(working, ledger)
            save_json(context, intent["context"])
            for day in sorted({fill["date"] for fill in fills}):
                save_json(events, {"fills": [fill for fill in fills if fill["date"] == day]})
                _apply_fills(SimpleNamespace(ledger=working, fills=events, context=context, date=day,
                                             config=args.config, plan_b=True, plan_b_live=True,
                                             reconciled_intent_key=args.key))
            _save_ledger(args.ledger, load_json(working))
        print(json.dumps({"key": args.key, "status": intent["status"],
                          "processed_quantity": intent["processed_quantity"]}))


if __name__ == "__main__":
    main()
