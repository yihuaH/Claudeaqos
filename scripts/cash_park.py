#!/usr/bin/env python3
"""
闲置现金停放引擎 (SGOV)。用户 2026-12-09 授权 (「没有现金利息」→「用SGOV吧」)。

QQQ 方案 B 大多数时间不出信号, 现金闲置且账户没有现金利息。本引擎把闲置现金停在 SGOV
(0-3 个月美国国债 ETF), 方案 B 出信号且现金不够时先卖 SGOV 再买期权。

**只算不下单** (红线2): 输出订单清单, 由会话 review → place; 成交后用 `apply` 回写账本。
参数全部来自 `strategy/cash_park.json`。

子命令:
  funds  —— 算「方案 B 能看到的资金」: 实时 cash / buying_power 各加上 SGOV 市值 × haircut。
            会话把输出的 effective_cash / effective_buying_power 传给 qqq_leap.py signal。
  plan   —— 给定方案 B 本窗口的订单 (可无), 产出 SGOV 卖单 (变现) 或买单 (停放), 或什么都不做。
  apply  —— 按券商成交回写 state/cash_park_positions.json (按 order_id 幂等)。

规则 (与 cash_park.json `_design` 一致):
  变现: 方案 B 本窗口有开仓单, 合计成本 > 实时 min(buying_power, cash) → 卖出
        缺口 × sell_overshoot 的 SGOV (按股数, 向上取到 6 位小数, 不超过持仓)。
        会话必须**先确认卖单成交、实时 min(bp, cash) 已覆盖**, 才按梯子顺序下期权单;
        覆盖不了的那一档照旧整单跳过不缩量 (红线9③), 绝不借钱。
  停放: 仅当日最后一个盘中窗口 (距开市时间闸上限 < park_when_minutes_to_gate_close_lt 分钟)、
        本窗口方案 B 无开仓单、券商无未成交期权买单时, 买入 min(bp, cash) − buffer_usd
        (向下取到分); 不足 min_order_usd 不下单。
  enabled=false: funds 不计 SGOV、plan 不出任何单 (红线4); apply 仍可回写 (记账不是交易)。
"""
import argparse
import json
import math
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        if default is not None:
            return default
        raise


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def held(led, sym):
    p = (led.get("strategy_positions") or {}).get(sym) or {}
    return float(p.get("qty") or 0.0), float(p.get("cost") or 0.0)


def cmd_funds(a):
    cfg = load(a.config)
    led = load(a.ledger, {})
    sym = cfg["symbol"]
    qty, cost = held(led, sym)
    price = a.price if a.price else (cost / qty if qty else 0.0)
    on = bool(cfg.get("enabled"))
    parked = qty * price * float(cfg["liquidation_haircut"]) if on else 0.0
    out = {"symbol": sym, "enabled": on, "qty": qty,
           "price": round(price, 4), "price_source": "quote" if a.price else "ledger_avg_cost",
           "parked_value_haircut": round(parked, 2),
           "cash": a.cash, "buying_power": a.buying_power,
           "effective_cash": round(a.cash + parked, 2),
           "effective_buying_power": round(a.buying_power + parked, 2),
           "_note": "effective_* 只用于让方案 B 看到停放的钱; 下期权单前仍以卖出 SGOV 后的**实时** "
                    "min(buying_power, cash) 为准 (红线3/9)"}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if a.out:
        save(a.out, out)


def cmd_plan(a):
    cfg = load(a.config)
    led = load(a.ledger, {})
    sym = cfg["symbol"]
    qty, cost = held(led, sym)
    out = {"date": a.date, "symbol": sym, "sells": [], "buys": [], "reasons": []}
    if not cfg.get("enabled"):
        out["reasons"].append("cash_park.json enabled=false → 只读 (红线4)")
        return _emit(a, out)
    if not a.price or a.price <= 0:
        out["reasons"].append(f"缺 {sym} 实时报价 → 本窗口不停放也不变现")
        return _emit(a, out)
    avail = min(a.cash, a.buying_power)
    leap = load(a.leap_orders, {}) if a.leap_orders else {}
    leap_buys = leap.get("buys") or []
    need = round(sum(float(b["total_cost_usd"]) for b in leap_buys), 2)
    out.update({"real_avail": round(avail, 2), "leap_buys": len(leap_buys),
                "leap_buy_cost": need, "held_qty": qty, "price": a.price})
    ot = cfg["order"]

    if leap_buys:
        short = need - avail
        if short <= 0:
            out["reasons"].append(f"方案 B 开仓 ${need:,.2f} ≤ 实时可用 ${avail:,.2f}, 无需变现")
        elif qty <= 0:
            out["reasons"].append(f"方案 B 缺口 ${short:,.2f} 但未持有 {sym}")
        else:
            want = math.ceil(short * float(cfg["sell_overshoot"]) / a.price * 1e6) / 1e6
            sq = min(want, qty)
            out["sells"].append({
                "symbol": sym, "side": "sell", "quantity": round(sq, 6),
                "type": ot["type"], "time_in_force": ot["time_in_force"],
                "market_hours": ot["market_hours"], "est_price": a.price,
                "est_proceeds_usd": round(sq * a.price, 2), "shortfall_usd": round(short, 2),
                "all_held": sq >= qty - 1e-9,
                "purpose": "funding_for_qqq_plan_b",
                "then": "确认成交 + 重新取 min(buying_power, cash) 后, 按梯子顺序下期权单; "
                        "仍不够的那一档整单跳过不缩量"})
        out["reasons"].append("本窗口方案 B 有开仓单 → 不停放")
        return _emit(a, out)

    if a.leap_unresolved:
        out["reasons"].append("方案 B 本窗口结果未定 (需会话补链跑 signal) → 不停放")
        return _emit(a, out)
    if a.open_option_buys:
        out["reasons"].append(f"券商有 {a.open_option_buys} 张未成交期权买单 → 不停放 (钱可能被占)")
        return _emit(a, out)
    lim = float(a.park_threshold_min if a.park_threshold_min is not None
                else cfg["park_when_minutes_to_gate_close_lt"])
    if a.minutes_to_gate_close is None or a.minutes_to_gate_close >= lim:
        out["reasons"].append(f"距开市时间闸上限 {a.minutes_to_gate_close} 分钟, 不是当日最后窗口 "
                              f"(< {lim:g}) → 不停放")
        return _emit(a, out)
    amt = math.floor((avail - float(cfg["buffer_usd"])) * 100) / 100
    if amt < float(cfg["min_order_usd"]):
        out["reasons"].append(f"可停放 ${amt:,.2f} < min_order_usd ${cfg['min_order_usd']} → 不下单")
        return _emit(a, out)
    out["buys"].append({
        "symbol": sym, "side": "buy", "dollar_amount": amt,
        "type": ot["type"], "time_in_force": ot["time_in_force"],
        "market_hours": ot["market_hours"], "est_price": a.price,
        "purpose": "park_idle_cash",
        "cap_check": "下单前重新取 min(buying_power, cash); dollar_amount 超过它则整单跳过不缩量"})
    out["reasons"].append(f"当日最后窗口, 停放 ${amt:,.2f} (保留 ${cfg['buffer_usd']})")
    return _emit(a, out)


def _emit(a, out):
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if a.out:
        save(a.out, out)


def cmd_apply(a):
    cfg = load(a.config)
    sym = cfg["symbol"]
    led = load(a.ledger, {"strategy_positions": {}, "trades": [], "realized_pnl_usd": 0.0})
    led.setdefault("strategy_positions", {})
    led.setdefault("trades", [])
    seen = {t["order_id"] for t in led["trades"]}
    fills = load(a.fills)
    fills = fills.get("fills", fills) if isinstance(fills, dict) else fills
    added = 0
    for f in fills:
        if f["symbol"] != sym:
            raise SystemExit(f"成交标的 {f['symbol']} 不是 {sym}, 拒绝回写")
        oid = f["order_id"]
        if not oid or oid in seen:
            continue
        q, px = float(f["qty"]), float(f["price"])
        pos = led["strategy_positions"].get(sym, {"qty": 0.0, "cost": 0.0})
        if f["side"] == "buy":
            pos = {"qty": round(pos["qty"] + q, 6), "cost": round(pos["cost"] + q * px, 4)}
        elif f["side"] == "sell":
            if q > pos["qty"] + 1e-6:
                raise SystemExit(f"卖出 {q} 超过账本持仓 {pos['qty']}, 拒绝回写 (红线6)")
            basis = pos["cost"] * q / pos["qty"]
            led["realized_pnl_usd"] = round(float(led.get("realized_pnl_usd") or 0) + q * px - basis, 4)
            pos = {"qty": round(pos["qty"] - q, 6), "cost": round(pos["cost"] - basis, 4)}
        else:
            raise SystemExit(f"未知 side {f['side']}")
        if pos["qty"] <= 1e-6:
            led["strategy_positions"].pop(sym, None)
        else:
            led["strategy_positions"][sym] = pos
        led["trades"].append({"order_id": oid, "date": f.get("date", a.date), "side": f["side"],
                              "symbol": sym, "qty": q, "price": px,
                              "purpose": f.get("purpose")})
        seen.add(oid)
        added += 1
    save(a.ledger, led)
    print(json.dumps({"applied": added, "position": led["strategy_positions"].get(sym)},
                     ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("funds", "plan", "apply"):
        s = sub.add_parser(name)
        s.add_argument("--config", default=f"{REPO}/strategy/cash_park.json")
        s.add_argument("--ledger", default=f"{REPO}/state/cash_park_positions.json")
        s.add_argument("--date", required=True)
        s.add_argument("--out")
        if name in ("funds", "plan"):
            s.add_argument("--cash", type=float, required=True, help="实时 cash")
            s.add_argument("--buying-power", type=float, required=True, help="实时 buying_power")
            s.add_argument("--price", type=float, help="SGOV 券商实时价 (bid 或 last)")
        if name == "plan":
            s.add_argument("--leap-orders", help="qqq_leap.py signal 的输出 (含 buys)")
            s.add_argument("--leap-unresolved", action="store_true",
                           help="方案 B 本窗口需要补链但还没跑 signal")
            s.add_argument("--open-option-buys", type=int, default=0,
                           help="券商未成交的期权买单张数")
            s.add_argument("--park-threshold-min", type=float,
                           help="覆盖停放门槛 (分钟); daily.py 在每小时模式下传 60")
            s.add_argument("--minutes-to-gate-close", type=float,
                           help="距盘中开市时间闸上限的分钟数")
        if name == "apply":
            s.add_argument("--fills", required=True,
                           help='[{order_id, side, symbol, qty, price, date?, purpose?}]')
    a = p.parse_args()
    {"funds": cmd_funds, "plan": cmd_plan, "apply": cmd_apply}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
