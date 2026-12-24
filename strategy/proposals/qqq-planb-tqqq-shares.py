#!/usr/bin/env python3
"""方案 B「信号不变, 改买 TQQQ 正股」回测 (2026-12-24) —— 仅研究用, 不产生订单 (红线2)。

起因: 用户 2026-12-24 问「tqqq有什么优势」后「可以。试一下」: 同样的档位信号, 直接买 TQQQ 股票,
不再受期权到期与 20 天时间止损约束, 涨到一定幅度就卖。
口径: 信号 = 现行实盘模式 Q (QQQ 档位 + H 重开 + 低点反弹 3%), 组合引擎复用 qqq-planb-rearm-after-exit.py;
每个信号买 N 份 TQQQ (N 同现行张数规则, 每份金额 = LOT_USD, 默认约等于一张 0.30 delta QQQ 期权的成本, 即等美元投入);
出场 = TQQQ 盘中触及 买价×(1+TP) 即按该价卖出 (常驻限价单口径), 可选时间止损 HOLD 交易日 (在 10:02 按当时价卖);
往返摩擦 0.05%。不复投分红。逐日按 TQQQ 收盘盯市。

用法: START=2023-12-08 python3 -I strategy/proposals/qqq-planb-tqqq-shares.py <QQQ数据目录> <TQQQ数据目录>
"""
import pathlib, sys, os, statistics
HERE = pathlib.Path(__file__).resolve().parent
QDIR, TDIR = sys.argv[1], sys.argv[2]
LOT_USD = float(os.environ.get("LOT_USD", "1050"))
FRICTION = 0.0005

sys.argv = ["x", QDIR]
src = open(HERE / "qqq-planb-rearm-after-exit.py").read().split("NAMES = {")[0]
R = {"__name__": "m", "__file__": str(HERE / "qqq-planb-rearm-after-exit.py")}
exec(compile(src, "rearm", "exec"), R)
R.update(LOW_MIN_DD=0.04, REB=0.03, REB2=0.06)
sys.argv = ["x", TDIR, "none", str(R["g"]["KAPPA"])]
srcS = open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
gT = {"__name__": "m"}; exec(compile(srcS, "sweepT", "exec"), gT)
assert gT["dates"] == R["dates"]
dates, tcl = gT["dates"], gT["closes"]; n = len(dates)

TP, HOLD = 0.30, None
_c = {}
def cand_shares(i, hm, S_qqq, tdte):
    key = (i, hm, tdte)
    if key in _c: return _c[key]
    P = gT["px_at"](dates[i], hm)
    if P is None: _c[key] = None; return None
    line = P * (1 + TP); out = None
    for j in range(i, n):
        held = j - i
        if HOLD is not None and j > i and held >= HOLD:
            px = gT["px_at"](dates[j], "10:02") or tcl[j]
            out = dict(pnl=px / P - 1 - FRICTION, why="time_stop", held=held); break
        hi = gT["high_after"](dates[j], hm if j == i else "09:30")
        if hi is not None and hi >= line:
            out = dict(pnl=TP - FRICTION, why="take_profit", held=held); break
    if out is None:
        out = dict(pnl=tcl[-1] / P - 1 - FRICTION, why="open", held=n - 1 - i)
    t = dict(i=i, d=dates[i], hm=hm, S=P, dte=tdte, K=None, ask=P, cost=LOT_USD, **out)
    t["xi"] = i + t["held"]; _c[key] = t; return t

def mtm_shares(t, j):
    return t["cost"] * t["q"] * tcl[j] / t["S"]

R["candidate"], R["mtm"] = cand_shares, mtm_shares
yrs = R["yrs"]
print(f"入场 {R['START']} → {dates[-1]} ({yrs:.2f} 年)  每份 ${LOT_USD:,.0f} TQQQ (等美元于一张 0.30 delta QQQ 期权)")
print("止盈   时间止损  笔数  胜率%  均值%  中位%  止盈%  均持日  最长持日 | 年化%   最低$   盯市最大回撤%  买不起跳过")
for tp in (0.10, 0.20, 0.30, 0.50):
    for hold in (None, 60, 20):
        TP, HOLD = tp, hold; _c.clear()
        u = R["run"]("Q", unlimited=True); ts = [t for t in u["closed"] if t["d"] >= R["START"]]
        p = [t["pnl"] * 100 for t in ts]
        r = R["run"]("Q")
        print(f"+{tp*100:3.0f}%  {('无' if hold is None else str(hold)+'日'):>6s} {len(ts):5d} {sum(x>0 for x in p)/len(p)*100:6.1f} "
              f"{statistics.mean(p):+6.1f} {statistics.median(p):+6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:6.1f} "
              f"{statistics.mean(t['held'] for t in ts):7.1f} {max(t['held'] for t in ts):8d} | "
              f"{((r['eq']/10000)**(1/yrs)-1)*100:+7.1f} {r['low']:>8,.0f} {r['mdd']*100:12.1f} {r['skipped']:8d}")
