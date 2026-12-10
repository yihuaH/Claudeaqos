#!/usr/bin/env python3
"""方案 B 首次观察: 「只记基准不买」(现行) vs 「直接买当前档」—— 滚动起点回测。仅研究用, 不产生订单 (红线2)。

起因: 用户 2026-12-10「回测一下直接买当前档和只记基准对比」。12-08 上线时 QQQ 已在第 3 档, 按现行规则只记基准,
于是在同一参考高点周期内 0~-8% 都不买。本脚本在历史上每 STEP 个交易日取一个「上线日」, 参考高点 = 前 20 日最高
(与实盘初始化相同), 当日 10:02 价格所在档 r0 ≥ 1 的起点才有差别:
  A 只记基准: consumed = r0, 不买;
  B 直接买:   10:02 按 r0 买 180/90/365 各 1 张, consumed = r0。
之后两者规则完全相同 (档位只升不降、创新高清零)。统计起点后 H 个交易日内的入场 (出场可延后)。
不限现金时两者之差 = B 起点那一批的盈亏; $10k 利润留在账户口径下, 起点那批占用现金可能挤掉后续信号, 故两者都跑。
依赖同目录 qqq-planb-param-sweep.py 的模拟器 (BS 定价、IV 代理、固定半点差, 结果偏乐观, 只看相对差)。

用法: python3 -I strategy/proposals/qqq-planb-baseline-vs-buy.py <数据目录> <KAPPA, 0=校准> [H=252] [STEP=5]
"""
import pathlib, sys, os, statistics, collections
HERE = pathlib.Path(__file__).resolve().parent
H = int(sys.argv[3]) if len(sys.argv) > 3 else 252
STEP = int(sys.argv[4]) if len(sys.argv) > 4 else 5
sys.argv = ["x", sys.argv[1], "none", sys.argv[2]]
src = open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
hook_old = """        ref, consumed = _ref_update(i, ref, consumed)
        if day not in intra or iv(i) is None: continue"""
hook_new = """        ref, consumed = _ref_update(i, ref, consumed)
        if i == I0:
            ref = max(highs[i - 20:i])
            S0 = px_at(day, "10:02")
            consumed = max(0, int(((ref - S0) * 100 / ref) // 2)) - (1 if BUYNOW else 0)
        if i > IEND: break
        if day not in intra or iv(i) is None: continue"""
assert hook_old in src
src = src.replace(hook_old, hook_new)
g = {"__name__": "m", "I0": -1, "IEND": 10**9, "BUYNOW": False}
os.environ["START"] = "2016-03-01"
exec(compile(src, "sweep", "exec"), g)
dates, highs, intra = g["dates"], g["highs"], g["intra"]
n = len(dates)
print(f"KAPPA={g['KAPPA']:.2f}  H={H}  STEP={STEP}")

rows = []
cands = [i for i in range(40, n - 20, STEP) if dates[i] >= "2016-06-01" and dates[i] in intra and g["iv"](i) is not None]
for i0 in cands:
    ref = max(highs[i0 - 20:i0]); S0 = g["px_at"](dates[i0], "10:02")
    if S0 is None: continue
    r0 = max(0, int(((ref - S0) * 100 / ref) // 2))
    if r0 < 1: continue
    res = {}
    for bn in (False, True):
        g.update(I0=i0, IEND=min(i0 + H, n - 1), BUYNOW=bn, START=dates[i0])
        g["_set"](TP=1.30, MAXHOLD=20, MODE="rung", REFWIN=None)
        sigs = g["run"]([180, 90, 365], .30)
        ts = g["_trades"](sigs)
        a = g["_port"](sigs, 10000, True) if sigs else (0, 0, 0, 0, 0)
        res[bn] = dict(ts=ts, usd=sum(t["usd"] for t in ts), p10k=a[0] * g["yrs"], dd=a[1], bought=a[3], skip=a[4])
    first = [t for t in res[True]["ts"] if t["i"] == i0 and t["hm"] == "10:02"]
    rows.append(dict(d=dates[i0], r0=r0, ref=ref, S0=S0, first=first, A=res[False], B=res[True]))
    print(f"{dates[i0]} r0={r0} 档 | 起点批 {len(first)}张 均{statistics.mean([t['pnl']*100 for t in first]) if first else 0:+6.1f}% "
          f"${sum(t['usd'] for t in first):+7,.0f} | 不限现金 A ${res[False]['usd']:+8,.0f} B ${res[True]['usd']:+8,.0f} | "
          f"$10k A ${res[False]['p10k']:+8,.0f} B ${res[True]['p10k']:+8,.0f} 跳过 {res[False]['skip']}/{res[True]['skip']}", flush=True)

print("\n==== 汇总 (起点档 r0 ≥ 1 的上线日) ====")
def summ(rs, lab):
    if not rs: return
    fp = [t["pnl"] * 100 for r in rs for t in r["first"]]
    fu = [sum(t["usd"] for t in r["first"]) for r in rs]
    d_unl = [r["B"]["usd"] - r["A"]["usd"] for r in rs]
    d10 = [r["B"]["p10k"] - r["A"]["p10k"] for r in rs]
    tp = sum(t["why"] == "take_profit" for r in rs for t in r["first"]) / max(len(fp), 1) * 100
    print(f"{lab}: 起点 {len(rs)} 个 | 起点批每张 均 {statistics.mean(fp):+.1f}% 中位 {statistics.median(fp):+.1f}% 止盈 {tp:.0f}% "
          f"亏≥50% {sum(x<=-50 for x in fp)/len(fp)*100:.0f}% | 每起点批 ${statistics.mean(fu):+,.0f} (正 {sum(x>0 for x in fu)/len(fu)*100:.0f}%) | "
          f"不限现金 B−A 均 ${statistics.mean(d_unl):+,.0f} | $10k B−A 均 ${statistics.mean(d10):+,.0f} 中位 ${statistics.median(d10):+,.0f} "
          f"B 更好 {sum(x>0 for x in d10)/len(d10)*100:.0f}% | 回撤 A ${statistics.mean(r['A']['dd'] for r in rs):,.0f} B ${statistics.mean(r['B']['dd'] for r in rs):,.0f}")
summ(rows, "全部")
for k in sorted({r["r0"] for r in rows}):
    summ([r for r in rows if r["r0"] == k], f"r0={k}")
for y in sorted({r["d"][:4] for r in rows}):
    summ([r for r in rows if r["d"][:4] == y], y)
