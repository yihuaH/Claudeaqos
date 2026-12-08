#!/usr/bin/env python3
"""Prepare and reconcile Plan B Robinhood orders against a ledger snapshot.

The caller must publish the modified snapshot with GitHub's current file SHA
before using an order payload. This module does not call a broker or GitHub.
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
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
WORKING = {"queued", "confirmed", "partially_filled", "pending_cancelled"}
TERMINAL = {"filled", "cancelled", "rejected", "failed", "voided"}
TENORS = {"dte~90", "dte~180", "dte~365"}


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


def position_quantity(snapshot, occ):
    return quantity(snapshot["positions"].get(occ, 0))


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
    pos = ledger.get("positions", {}).get(occ)
    held = quantity(pos["contracts"]) if pos else 0
    if position_quantity(snapshot, occ) != held:
        raise ValueError("broker position and ledger disagree")

    if role == "buy":
        entry = plan["plan_b"]
        if (not plan.get("entry_signal") or entry.get("blocked") or entry["date"] != day
                or entry["rung"] <= entry["consumed_rung"] or qty != 1
                or order["rung"] not in TENORS or order["action"] != "buy_to_open"
                or order["time_in_force"] != "gfd"):
            raise ValueError("no valid new Plan B rung for this buy")
        key = f"buy:{number(entry['reset_high']).normalize()}:{entry['rung']}:{order['rung']}"
        if key in intents:
            return None
        if any(i["status"] == "submitting" for i in intents.values()):
            raise ValueError("reconcile the unresolved submission before using cash for another buy")
        if any(o["side"] == "buy" for o in working):
            raise ValueError("a buy for this contract is already working")
        available = min(number(snapshot["cash"]), number(snapshot["unleveraged_buying_power"]))
        remaining = available - number(snapshot["reserved_buy_premium"])
        if qty * price * 100 + number(snapshot["order_fee_reserve"]) > remaining:
            raise ValueError("current cash is insufficient for the whole order")
        if limit_at_tick(price, instrument["min_ticks"]) != price:
            raise ValueError("engine buy limit is not accepted on the broker price grid")
        buy_context = {k: order[k] for k in ("occ", "limit_price", "delta", "dte", "spread_pct", "entry_spot",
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
    if receipt.get("ref_id") and receipt["ref_id"] != intent["ref_id"]:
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
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--config", default="strategy/qqq_leap.json")
    parser.add_argument("--account-config", default="strategy/config.json")
    sub = parser.add_subparsers(dest="command", required=True)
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
