#!/usr/bin/env python3
"""方案 B「清仓后已用档位能否重新买入」回测 (2026-12-18) —— 仅研究用, 不产生订单 (红线2)。

起因: 用户 2026-12-18「策略不是如果清仓的话，重新跌到3档4档可以重新买入吗」。
现行规则: 档位一旦成交即消耗, 只有日线创参考高点新高才重置 (qqq_leap.py:_plan_b_entry)。
比较三种规则 (其余参数全部与现行一致: 180/90/365 · Δ0.30 带[0.25,0.35] · ×1.30 常驻 GTC · 20 交易日时间止损 ·
DTE≤30 兜底 · 检查时点 10:02..15:02 · 时间止损在 10:02):
  A 现行          : 只有新高重置
  B 全部清仓后重开: 账户里已没有本轨道持仓时, 已消耗档位降到「当前所在档」, 之后再跌到更深一档就重新买
  C 该档出场后重开: 已出场的档位只要价格已回到它上方就重新开放 (仍有持仓的档位不重开)
  D 空仓即重买所在档 (2026-12-21 用户「假如空仓，买过的档位再买」): 空仓时只要价格处在某个已买过的档位,
    当场再买该档 (不必等跌到更深一档); 有持仓时同现行
  E 牛市才按 B 重开 (2026-12-21 用户「你不是有那个看熊市还是牛市的指数吗」): 前一日收盘 > 200 日均线时同 B,
    否则同现行 (熊市里已用档位不重开)
  F/G/H (2026-12-21 用户「那我牛市吃不满啊」): 想多吃牛市又少挨熊市的三种重开条件 ——
    F 上一批全部止盈出场才重开 (熊市多是时间止损出场) / G 前一日收盘 > 50 日均线才重开 (比 SMA200 快) /
    H 同一参考高点下只允许重开 1 次
  L/M (2026-12-21 用户「假如我们从低点开始算呢可以有什么策略」): 在现行规则之上加「从本轮回撤低点往上算」的买点,
    只在距参考高点回撤 ≥LOW_MIN_DD (默认 4%) 的回撤里启用 ——
    L 低点反弹确认: 价格比本轮最低点反弹 ≥REB (默认 3%) 买一批; 之后要再创比上次低点低 2% 的新低才再给一次
    R (2026-12-21 用户「反弹到3%买一笔 再反弹到6%呢」): H + 同一低点反弹 3% 买一笔、6% 再买一笔
    P/Q (2026-12-21 用户「F 加低点反弹3%呢」): P = F 的重开条件 + L 的反弹买点; Q = H + L
    M 顺势加仓: 从低点起每涨 2% 买一批, 直到回到参考高点 (创新高后全部重置); 新低比锚点再低 2% 则重新起算
组合层按现行实盘 sizing: 每信号 N = 3 + floor((盯市净值 − $10k) / $5k) 张 (≥3), 180→90→365 轮流,
资金闸按张逐轮, 买不起的整张跳过; 某档至少成交 1 张才算消耗 (与引擎一致)。出场回款次日可用。
成本按今日 QQQ 价位折算 (×SPOT/S, 与 qqq-planb-sizing-scale.py 同口径)。
局限: BS 模型价非成交价, 胜率严重偏乐观, **只看方案之间的相对差**; 未模拟 SGOV 停放利息与浮动选档。

用法: START=2023-12-08 MODES=ABCD python3 -I strategy/proposals/qqq-planb-rearm-after-exit.py <数据目录> [KAPPA]
数据同 qqq-planb-param-sweep.py (<目录>/qqq_1d.json 与 qqq_5m.json)。
"""
import pathlib, sys, statistics, collections, os
HERE = pathlib.Path(__file__).resolve().parent
sys.argv = ["x", sys.argv[1], "none"] + sys.argv[2:]
src = open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
g = {"__name__": "m"}; exec(compile(src, "sweep", "exec"), g)
dates, closes, highs, n = g["dates"], g["closes"], g["highs"], g["n"]
bs, iv, rate, Q, px_at, intra = g["bs_call"], g["iv"], g["rate"], g["Q"], g["px_at"], g["intra"]
pick, pick30, exit_path, HALFX, HALF = g["pick"], g["pick30"], g["exit_path"], g["HALFX"], g["HALF"]
START, SPOT, CK = g["START"], g["SPOT"], g["CK"]
from datetime import date as _D
g["_set"](TP=1.30, MAXHOLD=20, MODE="rung", REFWIN=None, LADDER=[180, 90, 365], TGT=.30, BAND=(.25, .35))
LADDER = [180, 90, 365]
yrs = (_D.fromisoformat(dates[-1]) - _D.fromisoformat(START)).days / 365.25

_cand = {}
def candidate(i, hm, S, tdte):
    """该时点该期限的候选合约与其出场路径 (与 sweep 的 simulate 同算法); 缓存以免重复算"""
    key = (i, hm, tdte)
    if key in _cand: return _cand[key]
    day = dates[i]; T0 = tdte / 365; K = pick(S, T0, rate(day), iv(i))
    if K is None: _cand[key] = None; return None
    K30 = pick30(S, T0, rate(day), iv(i)); mid = bs(S, K, T0, rate(day), Q, iv(i))
    m30 = bs(S, K30, T0, rate(day), Q, iv(i)) if K30 else mid
    hd = g["HALF"][tdte] * m30; HALFX[key] = hd / mid; ask = mid + hd
    t = dict(i=i, d=day, hm=hm, S=S, dte=tdte, K=K, ask=ask, cost=ask * 100 * SPOT / S, **exit_path(i, hm, K, tdte, ask, "10:02"))
    t["xi"] = i + t["held"]; _cand[key] = t; return t

def mtm(t, j):
    cd = (_D.fromisoformat(dates[j]) - _D.fromisoformat(t["d"])).days
    v = bs(closes[j], t["K"], max(0, (t["dte"] - cd) / 365), rate(dates[j]), Q, iv(j) or iv(t["i"])) * (1 - HALFX[(t["i"], t["hm"], t["dte"])]) / t["ask"]
    return t["cost"] * t["q"] * v

def run(mode, stress=False, unlimited=False, c0=10000.0):
    ref = max(highs[:20]); consumed = int(max(0, (ref - closes[19]) * 100 / ref) // 2)
    rearms = {}; last_tp = False
    lo = None; l_done = False; l_lo = None; anchor = None; up_used = 0   # L/M: 本轮回撤的低点状态
    r_done = set(); r_lo = None
    cash = c0; open_ = []; closed = []; peak = c0; mdd = 0.0; low = c0; skipped_units = 0; sig = 0; sig_zero = 0; eq = c0
    for i in range(20, n):
        day = dates[i]
        # 出场回款: 出场日之后可用 (保守)
        gone = [x for x in open_ if x["xi"] < i]
        if gone:   # F 用: 最近一批出场是否全部止盈 (按同一回款日分组)
            last_tp = all(x["why"] == "take_profit" for x in gone)
        for t in gone:
            p = min(t["pnl"], -.7) if (stress and t["why"] != "take_profit") else t["pnl"]
            cash += t["cost"] * t["q"] * (1 + p); open_.remove(t); closed.append(dict(t, pnl_eff=p))
        newref = max(ref, highs[i - 1]) if i > 20 else ref
        if newref > ref:
            ref, consumed = newref, 0
            lo = None; l_done = False; l_lo = None; anchor = None; up_used = 0; r_done = set(); r_lo = None
        if day not in intra or iv(i) is None: continue
        for hm in CK:
            S = px_at(day, hm)
            if S is None: continue
            rung = max(0, int(((ref - S) * 100 / ref) // 2))
            if day >= START and mode == "D" and not open_ and 1 <= rung <= consumed:
                consumed = rung - 1      # 空仓时当前所在的已买档位立即再买
            bull = i >= 201 and closes[i - 1] > sum(closes[i - 200:i]) / 200   # 前一日收盘在 200 日均线上方
            bull50 = i >= 51 and closes[i - 1] > sum(closes[i - 50:i]) / 50
            if day >= START and not open_ and rung < consumed and (
                    (mode in "FP" and last_tp) or (mode == "G" and bull50) or
                    (mode in "HQR" and rearms.get(ref, 0) < 1)):
                if mode in "HQR": rearms[ref] = rearms.get(ref, 0) + 1
                consumed = rung
            if day >= START and mode == "E" and bull and not open_ and rung < consumed:
                consumed = rung          # 牛市 (收盘>SMA200) 才按 B 重开; 熊市同现行
            if day >= START and mode in "BC" and rung < consumed:
                held_rungs = [t["rung"] for t in open_ if t["ref"] == ref]
                if mode == "B" and not open_:
                    consumed = rung
                elif mode == "C":
                    consumed = max(rung, max(held_rungs, default=0))
            # L/M: 从本轮回撤低点往上算
            lo = S if lo is None else min(lo, S)
            deep = (ref - lo) / ref >= LOW_MIN_DD
            extra = None
            if mode in "LMPQR" and deep:
                if mode == "R":   # 反弹 3% 一笔 + 6% 再一笔 (同一低点各一次)
                    if r_done and lo < r_lo * 0.98: r_done = set()
                    for k, lvl in enumerate((REB, REB2)):
                        if k not in r_done and S >= lo * (1 + lvl):
                            extra = ("R", k); break
                elif mode in "LPQ":
                    if l_done and lo < l_lo * 0.98: l_done = False
                    if not l_done and S >= lo * (1 + REB):
                        extra = "L"
                else:
                    if anchor is None or lo < anchor * 0.98: anchor, up_used = lo, 0
                    step = int(((S / anchor) - 1) * 100 // 2)
                    if step >= 1 and step > up_used and S < ref:
                        extra = ("M", step)
            go = bool(rung and rung > consumed)
            if not go and not extra: continue
            if day < START:          # 起点之前只推进档位
                if go: consumed = rung
                if extra == "L": l_done, l_lo = True, lo
                elif extra and extra[0] == "R": r_done.add(extra[1]); r_lo = lo
                elif extra: up_used = extra[1]
                continue
            sig += 1
            cands = [c for c in (candidate(i, hm, S, d) for d in LADDER) if c]
            if unlimited:
                N = 3          # 不限现金口径: 每信号固定 3 张, 只看每张质量
            else:
                eqnow = cash + sum(mtm(t, i) for t in open_)
                N = max(3, 3 + int((eqnow - 10000) // 5000))
            quota = {d: 0 for d in LADDER}
            for k in range(N): quota[LADDER[k % 3]] += 1
            got = {c["dte"]: 0 for c in cands}
            for rnd in range(max(quota.values())):
                for c in cands:
                    if got[c["dte"]] >= quota[c["dte"]] or got[c["dte"]] < rnd: continue
                    if unlimited or c["cost"] <= cash:
                        cash -= 0 if unlimited else c["cost"]; got[c["dte"]] += 1
                    else:
                        skipped_units += 1
            bought = [dict(c, q=got[c["dte"]], rung=rung, ref=ref) for c in cands if got[c["dte"]]]
            if bought:
                if go: consumed = rung
                open_ += bought
            else:
                sig_zero += 1
            if extra == "L": l_done, l_lo = True, lo
            elif extra and extra[0] == "R": r_done.add(extra[1]); r_lo = lo
            elif extra: up_used = extra[1]
        if not unlimited and day >= START:
            eq = cash + sum(mtm(t, i) for t in open_)
            peak = max(peak, eq); low = min(low, eq); mdd = min(mdd, eq / peak - 1)
    for t in open_:
        closed.append(dict(t, pnl_eff=t["pnl"]))
    if unlimited: eq = None
    return dict(eq=eq, mdd=mdd, low=low, closed=closed, sig=sig, sig_zero=sig_zero, skipped=skipped_units)

NAMES = {"A": "A 现行(只在新高重置)", "B": "B 全部清仓后重开", "C": "C 该档出场后重开", "D": "D 空仓即重买所在档", "E": "E 牛市才按B重开(SMA200)",
         "F": "F 上批全止盈才重开", "G": "G 收盘>SMA50才重开", "H": "H 每个高点只重开1次",
         "L": "L 现行+低点反弹3%买", "M": "M 现行+低点起每涨2%买",
         "P": "P = F + 低点反弹3%买", "Q": "Q = H + 低点反弹3%买", "R": "R = H + 反弹3%一笔+6%再一笔"}
REB2 = float(os.environ.get("REB2", "0.06"))
LOW_MIN_DD = float(os.environ.get("LOW_MIN_DD", "0.04")); REB = float(os.environ.get("REB", "0.03"))
MODES = os.environ.get("MODES", "ABC")
print(f"入场 {START} → {dates[-1]} ({yrs:.2f} 年)  KAPPA={g['KAPPA']:.3f}  今日价位 QQQ {SPOT:.2f}")
print("\n## 每张统计 (不限现金, 每信号按 3 张; 只比较相对差)")
print("规则                     信号/年  张数  胜率%  均值%  中位%  止盈%  亏≥50%占比  每$1净赚")
for m in MODES:
    r = run(m, unlimited=True); ts = [t for t in r["closed"] if t["d"] >= START]
    p = [t["pnl"] * 100 for t in ts]; usd = sum(t["pnl"] * t["cost"] * t["q"] for t in ts); inv = sum(t["cost"] * t["q"] for t in ts)
    print(f"{NAMES[m]:22s} {r['sig']/yrs:7.1f} {sum(t['q'] for t in ts):5d} {sum(x>0 for x in p)/len(p)*100:6.1f} {statistics.mean(p):+6.1f} {statistics.median(p):+6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:6.1f} {sum(x<=-50 for x in p)/len(p)*100:9.1f} {usd/inv:+8.3f}")
print("\n## 组合层: 本金 $10k, 利润留账户, 现行 sizing, 逐日盯市")
print("规则                     情景   年化%   期末$        最低$    盯市最大回撤%  信号  零成交信号  买不起跳过张数")
for stress in (False, True):
    for m in MODES:
        r = run(m, stress=stress)
        print(f"{NAMES[m]:22s} {'压力' if stress else '基准'}  {((r['eq']/10000)**(1/yrs)-1)*100:+7.1f} {r['eq']:>12,.0f} {r['low']:>9,.0f} {r['mdd']*100:12.1f} {r['sig']:5d} {r['sig_zero']:9d} {r['skipped']:10d}")
yrsplit = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0.0]))
for m in MODES:
    for t in run(m)["closed"]:
        if t["d"] >= START: a = yrsplit[m][t["d"][:4]]; a[0] += t["q"]; a[1] += t["pnl_eff"] * t["cost"] * t["q"]
print("\n## 逐年 (组合层基准): 张数 / 已实现$")
for m in MODES:
    print(f"{NAMES[m]:22s} " + "  ".join(f"{y}:{c}/{u:+,.0f}" for y, (c, u) in sorted(yrsplit[m].items())))
