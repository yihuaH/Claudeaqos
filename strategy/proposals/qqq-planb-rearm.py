#!/usr/bin/env python3
"""方案 B 档位「无持仓 + 回升后再跌」重新可用 vs 现行 (只在创新高时清零)。仅研究用, 不产生订单 (红线2)。

起因: 用户 2026-12-10「如果有持仓算用掉, 如果涨上去又跌下来, 并且没有持仓, 是不是应该再次买入」。
REARM=4/5 (无持仓 且 前一日收盘高于/低于 200 日均线才可), 2026-12-10 用户「再测一下高于200日均线和低于200日均线」。
REARM=1 (无持仓即可) / 2 (上一批三张全部止盈平仓才可) / 3 (上一批至少一张止盈才可), 2026-12-10 用户「回测一下只有止盈才重新可用」。
规则: 某次检查时若方案 B **没有任何未平仓合约**, 且当前所在档 < 已消耗档 (价格已回升到更浅的档),
则把已消耗档降为当前档; 之后再跌进更深的档即视为新档买入。其余规则与现行相同。
持仓判定按日: 某笔在其出场日 (含) 之前都算持有 (偏保守, 不会在出场当天就重新开放)。
依赖同目录 qqq-planb-param-sweep.py。用法: python3 -I strategy/proposals/qqq-planb-rearm.py <数据目录> <KAPPA, 0=校准>
"""
import pathlib, sys, os, statistics
from datetime import date as _D
HERE = pathlib.Path(__file__).resolve().parent
sys.argv = ["x", sys.argv[1], "none", sys.argv[2]]
src = open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
old = "                go = rung and rung > consumed"
new = """                if REARM and rung < consumed and trades and all(t["i"] + t["held"] < i for t in trades):
                    last = max((t["i"], t["hm"]) for t in trades)
                    why = [t["why"] for t in trades if (t["i"], t["hm"]) == last]
                    if (REARM == 1 or (REARM == 2 and all(w == "take_profit" for w in why))
                            or (REARM == 3 and any(w == "take_profit" for w in why))
                            or (REARM in (4, 5) and i >= 201 and (closes[i - 1] > sum(closes[i - 201:i - 1]) / 200) == (REARM == 4))):
                        consumed = rung
                go = rung and rung > consumed"""
assert old in src
src = src.replace(old, new)
g = {"__name__": "m", "REARM": 0}
os.environ["START"] = "2016-06-01"
exec(compile(src, "sweep", "exec"), g)
print(f"KAPPA={g['KAPPA']:.2f}")
for start in (os.environ.get("STARTS") or "2016-06-01,2023-12-10,2025-12-10").split(","):
    g["START"] = start
    g["yrs"] = (_D.fromisoformat(g["dates"][-1]) - _D.fromisoformat(start)).days / 365.25
    print(f"\n== 起点 {start} ({g['yrs']:.1f} 年) ==")
    print("规则                信号/年 张/年  均值%  中位%  止盈%  亏≥50% | 不限现金$/年 | $10k留账户 年化$  最大回撤$ 回撤%  跳过 | 压力(非止盈≤-70%) 年化$  回撤$")
    for name, rearm, tp in (("现行 TP1.30", 0, 1.30), ("现行 TP1.20", 0, 1.20), ("无持仓即可再买", 1, 1.30),
                         ("上批全部止盈 TP1.30", 2, 1.30), ("上批全部止盈 TP1.20", 2, 1.20), ("现行 TP1.25", 0, 1.25), ("上批全部止盈 TP1.25", 2, 1.25), ("上批≥1张止盈才可再买", 3, 1.30),
                         ("无持仓+高于SMA200", 4, 1.30), ("无持仓+低于SMA200", 5, 1.30)):
        if os.environ.get("ONLY") and str(rearm) + str(tp) not in os.environ["ONLY"].split(","): continue
        g["REARM"] = rearm; g["_set"](TP=tp, MAXHOLD=20, MODE="rung", REFWIN=None)
        sigs = g["run"]([180, 90, 365], .30); ts = g["_trades"](sigs); y = g["yrs"]
        p = sorted(t["pnl"] * 100 for t in ts)
        a = g["_port"](sigs, 10000, True); s = g["_port"](sigs, 10000, True, True)
        print(f"{name:18s} {len(sigs)/y:6.1f} {len(ts)/y:6.1f} {statistics.mean(p):+6.1f} {statistics.median(p):+6.1f} "
              f"{sum(t['why']=='take_profit' for t in ts)/len(ts)*100:5.0f} {sum(x<=-50 for x in p)/len(p)*100:6.1f} | "
              f"{sum(t['usd'] for t in ts)/y:+12,.0f} | {a[0]:+12,.0f} {a[1]:+10,.0f} {a[2]*100:5.1f}% {a[4]:4d} | {s[0]:+12,.0f} {s[1]:+8,.0f}", flush=True)
