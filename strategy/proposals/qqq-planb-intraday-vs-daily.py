#!/usr/bin/env python3
"""QQQ 方案 B 入场时点回测: 每日 15:20 一次 vs 盘中每小时 —— **仅研究用, 不是引擎, 不产生任何订单**。

⛔ 不被 daily.py / session.py 调用 (红线2)。起因: 用户 2026-12-09「先回测一下吧 / 前后20分钟不跑」。
口径: Alpaca SIP 5 分钟 bar (常规时段) + 日线; BS 模型定价, IV 代理 = KAPPA × (rv20+rv60)/2 (只用到昨日);
三期限 180/90/365 · Δ0.30 带[0.25,0.35] · 止盈 ×1.30 (常驻 GTC, 用盘中最高价判触及) · 20 交易日时间止损 ·
DTE≤30 兜底; 参考高点 = 完整交易日最高价的运行最大值, 每回撤 2% 一档, 跨档只买最深, 首次观察只建基准。
局限: 模型价不是成交价, 绝对收益严重偏乐观 (胜率 ~93%); **只看方案之间的相对差**。

用法: python3 -I strategy/proposals/qqq-planb-intraday-vs-daily.py <含 qqq_1d.json/qqq_5m.json 的目录> [KAPPA]
数据: Alpaca /v2/stocks/QQQ/bars timeframe=1Day 与 5Min, adjustment=split, feed=sip (见 journal/2026-12-09-planb-intraday-backtest.md)
"""
import json, math, statistics, sys, collections
from datetime import datetime, date as _D, timedelta
from zoneinfo import ZoneInfo
D = sys.argv[1]; KAPPA_ARG = float(sys.argv[2]) if len(sys.argv) > 2 else None
ET = ZoneInfo("America/New_York")
d1 = json.load(open(D + "/qqq_1d.json")); m5 = json.load(open(D + "/qqq_5m.json"))
dates = [b["t"][:10] for b in d1]; closes = [b["c"] for b in d1]; highs = [b["h"] for b in d1]
n = len(dates); idx = {d: i for i, d in enumerate(dates)}
# 5 分钟: 只留常规时段, 按日分组 (ET 的 HH:MM 为 bar 起点)
intra = collections.defaultdict(list)
for b in m5:
    t = datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(ET)
    hm = t.strftime("%H:%M")
    if "09:30" <= hm < "16:00":
        intra[t.strftime("%Y-%m-%d")].append((hm, b["o"], b["h"], b["c"]))
def px_at(day, hhmm):
    """hh:mm 时点的价格 = 起点 < hh:mm 的最后一根 5 分钟 bar 的收盘"""
    last = None
    for hm, o, h, c in intra.get(day, []):
        if hm < hhmm: last = c
        else: break
    return last
def high_after(day, hhmm):
    hs = [h for hm, o, h, c in intra.get(day, []) if hm >= hhmm]
    return max(hs) if hs else None
# ---------- BS ----------
def _nd(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))
def bs_call(S, K, T, r, q, s):
    if T <= 0: return max(S - K, 0.0)
    v = s * math.sqrt(T); d = (math.log(S / K) + (r - q + .5 * s * s) * T) / v
    return S * math.exp(-q * T) * _nd(d) - K * math.exp(-r * T) * _nd(d - v)
def bs_delta(S, K, T, r, q, s):
    v = s * math.sqrt(T); return math.exp(-q * T) * _nd((math.log(S / K) + (r - q + .5 * s * s) * T) / v)
lr = [None] + [math.log(closes[i] / closes[i - 1]) for i in range(1, n)]
def rv(i, w): return None if i < w else statistics.stdev(lr[i - w + 1:i + 1]) * math.sqrt(252)
raw = [None if (rv(i, 20) is None or rv(i, 60) is None) else .5 * rv(i, 20) + .5 * rv(i, 60) for i in range(n)]
KAPPA = KAPPA_ARG or 0.232 / raw[n - 1]   # 2026-12-09 实测 180 档 IV 23.2%
def iv(i):  # 盘中只能用到昨日收盘为止的波动率
    r = raw[i - 1] if i >= 1 else None
    return None if r is None else max(.08, min(.8, KAPPA * r))
def rate(d): return {2016:.005,2017:.010,2018:.020,2019:.023,2020:.004,2021:.002,2022:.020,2023:.050,2024:.050,2025:.043,2026:.040}.get(int(d[:4]), .03)
Q = 0.005
LADDER = [180, 90, 365]; HALF = {180: .0085, 90: .009, 365: .034}
TP, MAXHOLD, FORCE = 1.30, 20, 30; BAND = (0.25, 0.35); TGT = 0.30
def pick(S, T, r, s):
    best = None
    for k in range(int(S * .7 / 5) * 5, int(S * 1.6 / 5) * 5 + 1, 5):
        dl = bs_delta(S, k, T, r, Q, s)
        if BAND[0] <= dl <= BAND[1] and (best is None or abs(dl - TGT) < best[1]): best = (k, abs(dl - TGT))
    return best and best[0]
def simulate(checks, exit_check):
    """checks: 每日检查时点列表; exit_check: 时间止损/到期兜底执行的时点"""
    trades = []; ref = max(highs[:20]); consumed = int(max(0, (ref - closes[19]) * 100 / ref) // 2)  # 首次观察只建基准
    for i in range(20, n):
        day = dates[i]
        if highs[i - 1] > ref and i > 20:  # 前一完整交易日创新高 → 上调参考高点, 档位重置
            pass
        newref = max(ref, highs[i - 1]) if i > 20 else ref
        if newref > ref: ref, consumed = newref, 0
        if day not in intra or iv(i) is None: continue
        for hm in checks:
            S = px_at(day, hm)
            if S is None: continue
            rung = max(0, int(((ref - S) * 100 / ref) // 2))
            if rung and rung > consumed:
                consumed = rung
                for tdte in LADDER:
                    T0 = tdte / 365; K = pick(S, T0, rate(day), iv(i))
                    if K is None: continue
                    ask = bs_call(S, K, T0, rate(day), Q, iv(i)) * (1 + HALF[tdte])
                    trades.append(dict(i=i, d=day, hm=hm, S=S, ref=ref, rung=rung, dte=tdte, K=K, ask=ask,
                                       **exit_path(i, hm, K, tdte, ask, exit_check)))
    return trades
def exit_path(i, hm, K, tdte, ask, exit_check):
    h = HALF[tdte]; tpline = ask * TP
    for j in range(i, n):
        dj = dates[j]; cd = (_D.fromisoformat(dj) - _D.fromisoformat(dates[i])).days
        T = max(0.0, (tdte - cd) / 365); s = iv(j) or iv(i); r = rate(dj)
        held = j - i
        if j > i and (held >= MAXHOLD or tdte - cd <= FORCE):   # 引擎出场: 当日第一次检查时执行
            S = px_at(dj, exit_check) or closes[j]
            return dict(pnl=bs_call(S, K, T, r, Q, s) * (1 - h) / ask - 1, why="time_stop" if held >= MAXHOLD else "force_dte", held=held)
        hi = high_after(dj, hm if j == i else "09:30")      # 常驻 GTC: 盘中连续撮合
        if hi is not None and bs_call(hi, K, T, r, Q, s) * (1 - h) >= tpline:
            return dict(pnl=TP - 1, why="take_profit", held=held)
    cd = (_D.fromisoformat(dates[-1]) - _D.fromisoformat(dates[i])).days
    return dict(pnl=bs_call(closes[-1], K, max(0, (tdte - cd) / 365), rate(dates[-1]), Q, iv(n - 1)) * (1 - h) / ask - 1, why="open", held=n - 1 - i)
def stats(ts):
    p = [t["pnl"] * 100 for t in ts]; usd = [t["pnl"] * t["ask"] * 100 for t in ts]
    yrs = (_D.fromisoformat(dates[-1]) - _D.fromisoformat(dates[20])).days / 365.25
    sig = len({(t["d"], t["hm"]) for t in ts})
    return dict(sig=sig, sig_y=sig / yrs, n=len(ts), win=sum(x > 0 for x in p) / len(p) * 100, mean=statistics.mean(p),
                med=statistics.median(p), trim=statistics.mean(sorted(p)[:int(len(p) * .95)]),
                tp=sum(t["why"] == "take_profit" for t in ts) / len(ts) * 100, usd=sum(usd), usd_y=sum(usd) / yrs,
                cost_y=sum(t["ask"] * 100 for t in ts) / yrs)
V = {"D  每日 15:20 一次 (现行)": (["15:20"], "15:20"),
     "H6 每小时 09:50..14:50": (["09:50", "10:50", "11:50", "12:50", "13:50", "14:50"], "09:50"),
     "H7 每小时 09:50..14:50 + 15:40": (["09:50", "10:50", "11:50", "12:50", "13:50", "14:50", "15:40"], "09:50")}
print(f"样本 {dates[20]} → {dates[-1]}  KAPPA={KAPPA:.3f}  三期限 180/90/365 · Δ0.30[0.25,0.35] · 止盈×1.30(GTC盘中) · 20日时间止损 · DTE≤30兜底")
print(f"{'方案':32s} 信号 /年  张数  胜率   均值%  中位%  去顶5%  止盈%   累计$/张   $/年   年投入$")
R = {}
for name, (ck, ex) in V.items():
    ts = simulate(ck, ex); s = stats(ts); R[name] = ts
    print(f"{name:32s} {s['sig']:4d} {s['sig_y']:4.1f} {s['n']:5d} {s['win']:5.1f} {s['mean']:+7.1f} {s['med']:+6.1f} {s['trim']:+7.1f} {s['tp']:5.1f} {s['usd']:+10.0f} {s['usd_y']:+7.0f} {s['cost_y']:8.0f}")
# 逐期限
print("\n逐期限 均值% (张数)")
for name, ts in R.items():
    print(f"  {name:32s} " + "  ".join(f"{d}DTE {statistics.mean([t['pnl']*100 for t in ts if t['dte']==d]):+6.1f}% ({sum(t['dte']==d for t in ts)})" for d in LADDER))
# 盘中额外信号: H6 有而 D 当天没有的
dD = {t["d"] for t in R["D  每日 15:20 一次 (现行)"]}
extra = [t for t in R["H6 每小时 09:50..14:50"] if t["d"] not in dD]
if extra:
    print(f"\nH6 独有的信号日 (D 当天没买): {len({t['d'] for t in extra})} 天, {len(extra)} 张, 均值 {statistics.mean([t['pnl']*100 for t in extra]):+.1f}%, 胜率 {sum(t['pnl']>0 for t in extra)/len(extra)*100:.0f}%")
# 同一回撤档位, 入场价对比
def key(t): return (t["ref"], t["rung"])
mD = {key(t): t["S"] for t in R["D  每日 15:20 一次 (现行)"]}; mH = {key(t): t["S"] for t in R["H6 每小时 09:50..14:50"]}
both = [k for k in mD if k in mH]
if both:
    diff = [(mH[k] / mD[k] - 1) * 100 for k in both]
    print(f"同一 (参考高点,档位) 两方案都买到: {len(both)} 次, H6 入场价相对 D 平均 {statistics.mean(diff):+.2f}% (负=更便宜)")
print(f"只有 D 买到的档: {len([k for k in mD if k not in mH])} · 只有 H6 买到的档: {len([k for k in mH if k not in mD])}")

# (现金约束模拟已删: 2016 年权利金量级远小于今日, 以今日 $10.7k 起步现金永不成为瓶颈, 结论无意义; 改看下方并发批数)
print("\n并发信号数 (同一时刻在手的信号批数; 按今日每批 ~$4.5k, 现金 $10.7k 约容 2 批):")
for name, ts in R.items():
    sigs = {}
    for t in ts:
        k = (t["i"], t["hm"]); sigs[k] = max(sigs.get(k, 0), t["i"] + t["held"])
    cnt = collections.Counter()
    for i in range(20, n):
        c = sum(1 for (si, _), ex in sigs.items() if si <= i < ex)
        if c: cnt[c] += 1
    over = sum(1 for (si, hm), ex in sigs.items() if sum(1 for (sj, h2), e2 in sigs.items() if (sj, h2) < (si, hm) and e2 > si) >= 2)
    print(f"  {name:32s} 在手天数分布 {dict(sorted(cnt.items()))} · 出现时已有≥2批在手的信号 {over}/{len(sigs)}")
