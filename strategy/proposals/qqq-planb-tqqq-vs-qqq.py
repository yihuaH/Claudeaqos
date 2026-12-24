#!/usr/bin/env python3
"""方案 B「买 TQQQ 期权代替 QQQ 期权」回测 (2026-12-24) —— 仅研究用, 不产生订单 (红线2)。

起因: 用户 2026-12-24「假如买相应的tqqq期权会不会收益更高」。
口径: 买卖信号完全不变 (QQQ 档位 + H 重开 + 低点反弹 3%, 即现行实盘模式 Q), 只把每个信号买的合约
从 QQQ call 换成 TQQQ call —— 同样 180/90/365 天、delta 0.30 带 [0.25,0.35]、×1.30 常驻止盈、20 交易日时间止损、
DTE≤30 兜底、现行张数规则与资金闸。成本按各自今日价位折算 (×今日价/当时价)。
TQQQ 期权定价: IV = 与 QQQ 同一 KAPPA × TQQQ 已实现波动 (上限 0.80, 与 sweep 同), 行权价网格按价位 1% 步长;
半点差按 QQQ 同档的 SPREAD_MULT 倍 (默认 2, 另跑 1 作对照)。
局限: BS 模型价非成交价, 只看两者相对差; TQQQ 的真实 IV 溢价/偏斜、更宽点差与 2016 年前后的小价位都会让实盘更差。

用法: START=2023-12-08 SPREAD_MULT=2 DELTA=0.30 python3 -I strategy/proposals/qqq-planb-tqqq-vs-qqq.py <QQQ数据目录> <TQQQ数据目录>
两个目录都放 qqq_1d.json / qqq_5m.json (TQQQ 目录里文件名照旧, 内容是 TQQQ 的 bars)。
"""
import pathlib, sys, os, statistics
from datetime import date as _D
HERE = pathlib.Path(__file__).resolve().parent
QDIR, TDIR = sys.argv[1], sys.argv[2]
SPREAD_MULT = float(os.environ.get("SPREAD_MULT", "2"))

# --- QQQ: 现行规则的信号与组合引擎 (复用 rearm 脚本, 只取到报告之前) ---
sys.argv = ["x", QDIR]
src = open(HERE / "qqq-planb-rearm-after-exit.py").read().split("NAMES = {")[0]
R = {"__name__": "m", "__file__": str(HERE / "qqq-planb-rearm-after-exit.py")}
exec(compile(src, "rearm", "exec"), R)
gQ = R["g"]; KAPPA = gQ["KAPPA"]
R.update(LOW_MIN_DD=0.04, REB=0.03, REB2=0.06)   # 与现行配置 plan_b_rebound 一致 (rearm 脚本里定义在报告段)

# --- TQQQ: 同一 sweep 模拟器载入 TQQQ 数据, KAPPA 沿用 QQQ 的校准 ---
sys.argv = ["x", TDIR, "none", str(KAPPA)]
srcS = open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
gT = {"__name__": "m"}; exec(compile(srcS, "sweepT", "exec"), gT)
gT["_set"](TP=1.30, MAXHOLD=20, MODE="rung", REFWIN=None, LADDER=[180, 90, 365], TGT=.30, BAND=(.25, .35))
assert gT["dates"] == gQ["dates"], "QQQ 与 TQQQ 交易日不一致"
DELTA = float(os.environ.get("DELTA", "0.30"))   # 2026-12-24 用户「如果改delta呢」: 两个标的同时改目标 delta (带宽 ±0.05)
for _g in (gQ, gT):
    _g["_set"](TGT=DELTA, BAND=(DELTA - .05, DELTA + .05))
SPOT_T = gT["closes"][-1]
HALF_T = {k: v * SPREAD_MULT for k, v in gT["HALF"].items()}

def pickT(S, T, r, s):
    best = None; step = max(0.01, round(S * 0.01, 2)); k = S * 0.2
    while k <= S * 1.6:
        dl = gT["bs_delta"](S, k, T, r, gT["Q"], s)
        if gT["BAND"][0] <= dl <= gT["BAND"][1] and (best is None or abs(dl - gT["TGT"]) < best[1]):
            best = (round(k, 2), abs(dl - gT["TGT"]))
        k += step
    return best and best[0]
gT["pick"] = pickT   # pick30 也经由全局名用到它

def pickQ(S, T, r, s):
    """QQQ 行权价网格放宽到 0.3S (深度实值 delta 0.8/0.9 需要; 0.30 档结果不变)"""
    best = None
    for k in range(int(S * .3 / 5) * 5, int(S * 1.6 / 5) * 5 + 1, 5):
        dl = gQ["bs_delta"](S, k, T, r, gQ["Q"], s)
        if gQ["BAND"][0] <= dl <= gQ["BAND"][1] and (best is None or abs(dl - gQ["TGT"]) < best[1]):
            best = (k, abs(dl - gQ["TGT"]))
    return best and best[0]
gQ["pick"] = R["pick"] = pickQ

_cT = {}
COST_F = 1.0   # 一「张」TQQQ = COST_F 张真实合约, 使每信号投入美元与 QQQ 相同 (下方自动校准)
def candT(i, hm, S_qqq, tdte):
    key = (i, hm, tdte)
    if key in _cT: return _cT[key]
    day = gT["dates"][i]; S = gT["px_at"](day, hm)
    if S is None or gT["iv"](i) is None: _cT[key] = None; return None
    T0 = tdte / 365; r = gT["rate"](day); s = gT["iv"](i)
    K = pickT(S, T0, r, s)
    if K is None: _cT[key] = None; return None
    K30 = gT["pick30"](S, T0, r, s); mid = gT["bs_call"](S, K, T0, r, gT["Q"], s)
    m30 = gT["bs_call"](S, K30, T0, r, gT["Q"], s) if K30 else mid
    hd = HALF_T[tdte] * m30; gT["HALFX"][key] = hd / mid; ask = mid + hd
    t = dict(i=i, d=day, hm=hm, S=S, dte=tdte, K=K, ask=ask, cost=ask * 100 * SPOT_T / S * COST_F,
             **gT["exit_path"](i, hm, K, tdte, ask, "10:02"))
    t["xi"] = i + t["held"]; _cT[key] = t; return t

def mtmT(t, j):
    cd = (_D.fromisoformat(gT["dates"][j]) - _D.fromisoformat(t["d"])).days
    s = gT["iv"](j) or gT["iv"](t["i"])
    v = gT["bs_call"](gT["closes"][j], t["K"], max(0, (t["dte"] - cd) / 365), gT["rate"](gT["dates"][j]), gT["Q"], s) \
        * (1 - gT["HALFX"][(t["i"], t["hm"], t["dte"])]) / t["ask"]
    return t["cost"] * t["q"] * v

qq_cand, qq_mtm = R["candidate"], R["mtm"]
yrs = R["yrs"]
def run_with(which, **kw):
    R["candidate"], R["mtm"] = (candT, mtmT) if which == "TQQQ" else (qq_cand, qq_mtm)
    return R["run"]("Q", **kw)

print(f"delta {DELTA:.2f}  入场 {R['START']} → {gQ['dates'][-1]} ({yrs:.2f} 年)  KAPPA={KAPPA:.3f}  TQQQ 半点差 = QQQ×{SPREAD_MULT:g}"
      f"  今日价位 QQQ {gQ['SPOT']:.2f} / TQQQ {SPOT_T:.2f}")
print("\n## 每张统计 (不限现金, 每信号 3 张)")
print("标的   张数  胜率%  均值%  中位%  止盈%  亏≥50%占比  每$1净赚  每信号成本$(今日价位)")
for u in ("QQQ", "TQQQ"):
    r = run_with(u, unlimited=True); ts = [t for t in r["closed"] if t["d"] >= R["START"]]
    p = [t["pnl"] * 100 for t in ts]; inv = sum(t["cost"] * t["q"] for t in ts)
    print(f"{u:5s} {sum(t['q'] for t in ts):5d} {sum(x>0 for x in p)/len(p)*100:6.1f} {statistics.mean(p):+6.1f} "
          f"{statistics.median(p):+6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:6.1f} "
          f"{sum(x<=-50 for x in p)/len(p)*100:9.1f} {sum(t['pnl']*t['cost']*t['q'] for t in ts)/inv:+8.3f} "
          f"{inv/max(1, r['sig']):12,.0f}")
costs = {}
for u in ("QQQ", "TQQQ"):
    r = run_with(u, unlimited=True); costs[u] = sum(t["cost"] * t["q"] for t in r["closed"]) / max(1, r["sig"])
COST_F = costs["QQQ"] / costs["TQQQ"]; _cT.clear(); gT["HALFX"].clear()
print(f"\n(组合层按等美元比较: 每 1 张 QQQ 对应约 {COST_F:.1f} 张 TQQQ)")
print("\n## 组合层: 本金 $10k, 利润留账户, 现行张数规则, 逐日盯市")
print("标的   情景   年化%   最低$    盯市最大回撤%  信号  买不起跳过张数")
for stress in (False, True):
    for u in ("QQQ", "TQQQ"):
        r = run_with(u, stress=stress)
        print(f"{u:5s} {'压力' if stress else '基准'}  {((r['eq']/10000)**(1/yrs)-1)*100:+7.1f} {r['low']:>9,.0f} "
              f"{r['mdd']*100:12.1f} {r['sig']:5d} {r['skipped']:10d}")
