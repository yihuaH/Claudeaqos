#!/usr/bin/env python3
"""方案 B 检查频率: 每小时 (现行 10:02..15:02) vs 每 30 分钟 vs 每 15 分钟。仅研究用, 不产生订单 (红线2)。

起因: 用户 2026-12-10 盘中 QQQ 11:45~11:52 跌破第 4 档线 639.92 (最低 639.07), 落在 11:02 与 12:02 两个窗口之间
未买入 →「最快可以多久检查一次」→「先回测一下15分钟和每小时对比」。
检查时点都落在开市时间闸 [开盘+30, 收盘−30] 内; 时间止损/DTE 兜底一律在 10:02 执行; 其余规则与现行方案 B 相同。
价格取 5 分钟 bar (时点前最后一根的收盘), 故 15 分钟已接近该数据的分辨率。依赖同目录 qqq-planb-param-sweep.py。

用法: python3 -I strategy/proposals/qqq-planb-check-frequency.py <数据目录> <KAPPA, 0=校准>
"""
import pathlib, sys, os, statistics
HERE = pathlib.Path(__file__).resolve().parent
sys.argv = ["x", sys.argv[1], "none", sys.argv[2]]
src = open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
g = {"__name__": "m"}
os.environ["START"] = "2016-06-01"
exec(compile(src, "sweep", "exec"), g)
def times(step):
    out = []; m = 10 * 60 + 2
    while m <= 15 * 60 + 30:
        out.append(f"{m//60:02d}:{m%60:02d}"); m += step
    return out
CFG = [("每小时(现行)", times(60)), ("每30分钟", times(30)), ("每15分钟", times(15))]
from datetime import date as _D
print(f"KAPPA={g['KAPPA']:.2f}")
for start in ("2016-06-01", "2023-12-10", "2025-12-10"):
    g["START"] = start
    g["yrs"] = (_D.fromisoformat(g["dates"][-1]) - _D.fromisoformat(start)).days / 365.25
    print(f"\n== 起点 {start} ({g['yrs']:.1f} 年) ==")
    print("频率          检查/日 信号/年 张/年  均值%  去尾5%  中位%  止盈%  亏≥50% | 不限现金$/年 | $10k留账户: 年化$  最大回撤$ 回撤%  跳过信号")
    for name, ck in CFG:
        g["CK"] = ck; g["_set"](TP=1.30, MAXHOLD=20, MODE="rung", REFWIN=None)
        sigs = g["run"]([180, 90, 365], .30); ts = g["_trades"](sigs)
        p = sorted(t["pnl"] * 100 for t in ts)
        a = g["_port"](sigs, 10000, True)
        y = g["yrs"]
        print(f"{name:12s} {len(ck):5d} {len(sigs)/y:7.1f} {len(ts)/y:6.1f} {statistics.mean(p):+6.1f} {statistics.mean(p[:int(len(p)*.95)]):+6.1f} "
              f"{statistics.median(p):+6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:5.0f} {sum(x<=-50 for x in p)/len(p)*100:6.1f} | "
              f"{sum(t['usd'] for t in ts)/y:+12,.0f} | {a[0]:+12,.0f} {a[1]:+10,.0f} {a[2]*100:5.1f}% {a[4]:5d}", flush=True)
