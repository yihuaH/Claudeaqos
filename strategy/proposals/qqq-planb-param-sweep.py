#!/usr/bin/env python3
"""QQQ 方案 B 参数研究合集 (2026-12-09) —— **仅研究用, 不是引擎, 不产生任何订单**。

⛔ 不被 daily.py / session.py 调用 (红线2)。起因: 用户 2026-12-09 连续追问
「回测现在的策略和 20% 对比 / 20 个交易日是否太短 / delta 0.3 和其他比 / 只买 90 或 180 /
最多同时持有几张 / $10k 怎样最大化 / 全仓 / 越跌越加张或降 delta / 比前一天跌 2% 入场」。
结论汇总见 journal/2026-12-09-planb-param-sweep.md; 用户决定**维持现行** (零配置改动)。

基底: strategy/proposals/qqq-planb-intraday-vs-daily.py 的模拟器, 改动:
  · 检查时点 = 现行盘中任务 10:02..15:02, 时间止损/DTE 兜底在 10:02 执行;
  · START 环境变量限定入场起始日 (之前的日子只推进参考高点与已消耗档位);
  · delta 可变 (TGT/BAND); 半点差**按 0.30 档的美元额固定** (delta 越低点差占比越高; Δ0.30 下与原脚本一致);
  · MODE=rung (现行: 距参考高点每 2% 一档) / drop (较前收跌 ≥DROP%, 每日最多一次);
  · 组合层: 成本按**今日 QQQ 价位**折算 (×SPOT/S), $10k 现金闸, 超额整单跳过; 压力情景 = 未止盈的单按 ≤−70% 计。
局限: BS 模型价不是成交价, 胜率 ~90% 严重偏乐观, **只看方案之间的相对差**; 回撤只算已实现。

用法: START=2023-12-08 python3 -I strategy/proposals/qqq-planb-param-sweep.py <数据目录> <section|all> [KAPPA]
  section: tp_hold | hold_by_dte | delta | by_dte | ladder_vs_180 | concurrency | cash10k | allin | rung_scale | entry_drop | ref_high
  KAPPA: 缺省按 2026-12-09 实测 180 档 IV 23.2% 校准 (~0.63); 1.15 的口径单张成本最接近当日实盘 (~$4.5k/信号)
数据: Alpaca /v2/stocks/QQQ/bars timeframe=1Day 与 5Min, adjustment=split, feed=sip,
      2016-01-01 → 2026-12-09, 存为 <目录>/qqq_1d.json 与 qqq_5m.json (bars 数组原样)
"""
MODE = "rung"; DROP = 2.0
import json, math, statistics, sys, collections
from datetime import datetime, date as _D, timedelta
from zoneinfo import ZoneInfo
D = sys.argv[1]; SECTION = sys.argv[2] if len(sys.argv) > 2 else "all"
KAPPA_ARG = float(sys.argv[3]) if len(sys.argv) > 3 else None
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
REFWIN = None   # None = 现行 (运行最高价只升不降); N = 前 N 个完整交易日最高价 (可下调)
def _ref_update(i, ref, consumed):
    """参考高点更新。现行: 前一完整交易日创新高才上调并清零档位。
    滚动 N 日: 参考高点 = 前 N 日最高价, 可随旧高点滚出窗口而下调; 一旦变动 (任一方向),
    已消耗档位重置为「前收相对新参考高点所在档」—— 只买此后更深的新档, 不因高点下调而立刻补买。"""
    if i <= 20: return ref, consumed
    if REFWIN is None:
        newref = max(ref, highs[i - 1])
        return (newref, 0) if newref > ref else (ref, consumed)
    newref = max(highs[max(0, i - REFWIN):i])
    if newref == ref: return ref, consumed
    if newref > ref: return newref, 0
    return newref, max(0, int(((newref - closes[i - 1]) * 100 / newref) // 2))
def simulate(checks, exit_check):
    """checks: 每日检查时点列表; exit_check: 时间止损/到期兜底执行的时点"""
    trades = []; ref = max(highs[:20]); consumed = int(max(0, (ref - closes[19]) * 100 / ref) // 2)  # 首次观察只建基准
    for i in range(20, n):
        day = dates[i]
        if day < START: 
            ref, consumed = _ref_update(i, ref, consumed)
            # 仍要推进已消耗档位: 用当日收盘近似观察
            if day in intra and iv(i) is not None:
                for hm in checks:
                    S = px_at(day, hm)
                    if S is None: continue
                    rung = max(0, int(((ref - S) * 100 / ref) // 2)); consumed = max(consumed, rung)
            continue
        if highs[i - 1] > ref and i > 20:  # 前一完整交易日创新高 → 上调参考高点, 档位重置
            pass
        ref, consumed = _ref_update(i, ref, consumed)
        if day not in intra or iv(i) is None: continue
        fired = False
        for hm in checks:
            S = px_at(day, hm)
            if S is None: continue
            rung = max(0, int(((ref - S) * 100 / ref) // 2))
            if MODE == "drop":
                go = (not fired) and S <= closes[i - 1] * (1 - DROP / 100)
            else:
                go = rung and rung > consumed
            if go:
                fired = True
                consumed = max(consumed, rung)
                for tdte in LADDER:
                    T0 = tdte / 365; K = pick(S, T0, rate(day), iv(i))
                    if K is None: continue
                    K30 = pick30(S, T0, rate(day), iv(i)); mid = bs_call(S, K, T0, rate(day), Q, iv(i))
                    m30 = bs_call(S, K30, T0, rate(day), Q, iv(i)) if K30 else mid
                    hd = HALF[tdte] * m30
                    HALFX[(i, hm, tdte)] = hd / mid
                    ask = mid + hd
                    trades.append(dict(i=i, d=day, hm=hm, S=S, ref=ref, rung=rung, dte=tdte, K=K, ask=ask,
                                       **exit_path(i, hm, K, tdte, ask, exit_check)))
    return trades
def exit_path(i, hm, K, tdte, ask, exit_check):
    h = HALFX[(i, hm, tdte)]; tpline = ask * TP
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

import os
START=os.environ.get("START","2023-12-08")
CK=["10:02","11:02","12:02","13:02","14:02","15:02"]
HALFX={}
def pick30(S,T,r,s_):
    global TGT,BAND
    o=(TGT,BAND); TGT,BAND=0.30,(0.25,0.35); k=pick(S,T,r,s_); TGT,BAND=o; return k

TP=1.30; MAXHOLD=20; SPOT=closes[-1]
yrs=(_D.fromisoformat(dates[-1])-_D.fromisoformat(START)).days/365.25
def run(ladder, tg):
    global LADDER,TGT,BAND
    LADDER=list(dict.fromkeys(ladder)); TGT=tg; BAND=(tg-.05,tg+.05); HALFX.clear()
    ts=simulate(CK,"10:02"); by=collections.defaultdict(dict)
    for t in ts:
        f=SPOT/t["S"]; t["cost"]=t["ask"]*100*f; t["usd"]=t["pnl"]*t["cost"]; t["xi"]=t["i"]+t["held"]
        by[(t["i"],t["hm"])][t["dte"]]=t
    sigs=[]
    for k in sorted(by):
        g=[by[k][d] for d in ladder if d in by[k]]   # 重复期限 = 多张独立单
        sigs.append((k,g))
    return sigs
# ======================= 各研究段 =======================
def _set(**kw): globals().update(kw)
def _trades(sigs): return [t for _, g in sigs for t in g]

def sec_tp_hold():
    """止盈 ×1.20 vs ×1.30 × 时间止损长度 (三档组合, 按张统计)"""
    print("TP   持有  张数  胜率   均值%  中位%  p10%   最差%  止盈%  均持日  累计$/张(模型价位)")
    for tp in (1.20, 1.30):
        for mh in (10, 13, 20, 30, 40, 60):
            _set(TP=tp, MAXHOLD=mh, LADDER=[180, 90, 365], TGT=.30, BAND=(.25, .35), MODE="rung"); HALFX.clear()
            ts = simulate(CK, "10:02"); p = sorted(t["pnl"] * 100 for t in ts)
            print(f"{tp:.2f} {mh:4d} {len(ts):5d} {sum(x>0 for x in p)/len(p)*100:5.1f} {statistics.mean(p):+7.1f} {statistics.median(p):+6.1f} {p[len(p)//10]:+6.1f} {p[0]:+7.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:5.1f} {statistics.mean(t['held'] for t in ts):6.1f} {sum(t['pnl']*t['ask']*100 for t in ts):+9.0f}")

def sec_hold_by_dte():
    """每个期限单独: 时间止损长度扫描 (TP ×1.30)"""
    print("DTE 持有  张数  胜率  均值%  p10%  最差%  止盈%  均持日  资金效率(盈亏/资金·日×1e4)")
    for d in (90, 180, 365):
        for mh in (13, 20, 30, 40, 60, 80):
            _set(TP=1.30, MAXHOLD=mh, LADDER=[d], TGT=.30, BAND=(.25, .35), MODE="rung"); HALFX.clear()
            ts = simulate(CK, "10:02"); p = sorted(t["pnl"] * 100 for t in ts)
            usd = sum(t["pnl"] * t["ask"] * 100 for t in ts); capd = sum(t["ask"] * 100 * max(t["held"], 1) for t in ts)
            print(f"{d:3d} {mh:4d} {len(ts):5d} {sum(x>0 for x in p)/len(p)*100:5.1f} {statistics.mean(p):+6.1f} {p[len(p)//10]:+6.1f} {p[0]:+6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:5.1f} {statistics.mean(t['held'] for t in ts):6.1f} {usd/capd*1e4:6.1f}")

def sec_delta():
    """delta 目标扫描 (带宽 ±0.05), 三档组合"""
    print("delta 张数  胜率  均值%  p10%  最差%  止盈%  均持日  每信号成本$(模型价位)  资金效率  QQQ涨1%权利金%")
    for tg in (0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80):
        _set(TP=1.30, MAXHOLD=20, LADDER=[180, 90, 365], TGT=tg, BAND=(tg - .05, tg + .05), MODE="rung"); HALFX.clear()
        ts = simulate(CK, "10:02"); p = sorted(t["pnl"] * 100 for t in ts)
        usd = sum(t["pnl"] * t["ask"] * 100 for t in ts); capd = sum(t["ask"] * 100 * max(t["held"], 1) for t in ts)
        sig = len({(t["d"], t["hm"]) for t in ts})
        lev = statistics.mean(bs_delta(t["S"], t["K"], t["dte"] / 365, rate(t["d"]), Q, iv(t["i"])) * t["S"] * .01 / t["ask"] * 100 for t in ts)
        print(f"{tg:.2f} {len(ts):5d} {sum(x>0 for x in p)/len(p)*100:5.1f} {statistics.mean(p):+6.1f} {p[len(p)//10]:+6.1f} {p[0]:+6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:5.1f} {statistics.mean(t['held'] for t in ts):6.1f} {sum(t['ask']*100 for t in ts)/sig:10.0f} {usd/capd*1e4:8.1f} {lev:6.1f}")

def sec_by_dte():
    """只买单一期限: 尾部与每 $1 净赚"""
    _set(TP=1.30, MAXHOLD=20, TGT=.30, BAND=(.25, .35), MODE="rung")
    for d in (90, 180, 365):
        _set(LADDER=[d]); HALFX.clear(); ts = simulate(CK, "10:02"); p = [t["pnl"] * 100 for t in ts]
        usd = [t["pnl"] * t["ask"] * 100 for t in ts]
        loss = -sum(u for u in usd if u < 0); gain = sum(u for u in usd if u > 0)
        print(f" {d}DTE 张{len(ts)} 均值{statistics.mean(p):+.1f}% 亏≥20%:{sum(x<=-20 for x in p)/len(p)*100:.1f}% 亏≥50%:{sum(x<=-50 for x in p)/len(p)*100:.1f}% 亏损/盈利={loss/gain*100:.0f}% 每$1净赚{sum(usd)/sum(t['ask']*100 for t in ts):.3f}")

def _port(sigs, c0, compound, stress=False):
    """组合层现金闸: 返回 (年化$, 最大回撤$, 最大回撤%, 买到张数, 整信号跳过数)"""
    open_ = []; pnl = 0; peak = c0; mdd = 0; mddp = 0; bought = 0; sk = 0
    def p(t): return min(t["pnl"], -.7) if (stress and t["why"] != "take_profit") else t["pnl"]
    for (i, hm), g in sigs:
        for t in [x for x in open_ if x["xi"] < i]:
            pnl += p(t) * t["cost"]; open_.remove(t); peak = max(peak, c0 + pnl); mdd = min(mdd, c0 + pnl - peak); mddp = min(mddp, (c0 + pnl) / peak - 1)
        cap = (c0 + pnl if compound else c0) - sum(t["cost"] for t in open_); k = 0
        for t in g:
            if t["cost"] <= cap: cap -= t["cost"]; open_.append(t); k += 1
        bought += k; sk += (k == 0)
    for t in open_:
        pnl += p(t) * t["cost"]; peak = max(peak, c0 + pnl); mdd = min(mdd, c0 + pnl - peak); mddp = min(mddp, (c0 + pnl) / peak - 1)
    return pnl / yrs, mdd, mddp, bought, sk

def _base(): _set(TP=1.30, MAXHOLD=20, MODE="rung")

def sec_ladder_vs_180():
    """三档 vs 只买 180×1 vs 180×3 (一张 3 contracts 的单, 不够钱整单跳过)"""
    _base(); print("方案              每信号$   不限现金$/年 | $11k 利润提走: 年化$ 跳过 | $25k 利润提走: 年化$ 跳过")
    for name, l, m in [("三档180/90/365", [180, 90, 365], 1), ("只买180×1", [180], 1), ("只买180×3(一单)", [180], 3)]:
        sigs = run(l, .30)
        for _, g in sigs:
            for t in g: t["cost"] *= m; t["usd"] *= m
        per = statistics.mean(sum(t["cost"] for t in g) for _, g in sigs)
        a = _port(sigs, 11000, False); b = _port(sigs, 25000, False)
        print(f"{name:16s} {per:7.0f} {sum(t['usd'] for t in _trades(sigs))/yrs:+12,.0f} | {a[0]:+12,.0f} {a[4]:3d} | {b[0]:+12,.0f} {b[4]:3d}")

def sec_concurrency():
    """不限现金时最多同时持有几张、占资多少 (按今日价位)"""
    _base()
    for name, l in [("三档180/90/365", [180, 90, 365]), ("只买180×1", [180])]:
        ts = _trades(run(l, .30)); cnt = collections.Counter(); best = (0, None, 0)
        for i in range(20, n):
            if dates[i] < START: continue
            held = [t for t in ts if t["i"] <= i < t["xi"]]; c = len(held); cap = sum(t["cost"] for t in held); cnt[c] += 1
            if (c, cap) > (best[0], best[2]): best = (c, dates[i], cap)
        days = sum(cnt.values())
        print(f" {name}: 最多同时 {best[0]} 张 ({best[1]}, 占资 ${best[2]:,.0f}) | 分布: " + ", ".join(f"{k}张 {v/days*100:.1f}%" for k, v in sorted(cnt.items())))

def sec_cash10k():
    """本金 $10k: 各配置的年化与回撤 (利润提走 / 留账户)"""
    _base()
    C = [("现行 180/90/365 Δ.30", [180, 90, 365], .30), ("180/365/90 Δ.30", [180, 365, 90], .30), ("180+365 Δ.30", [180, 365], .30),
         ("180+90 Δ.30", [180, 90], .30), ("180×2 Δ.30", [180, 180], .30), ("180×1 Δ.30", [180], .30), ("365×1 Δ.30", [365], .30),
         ("90×1 Δ.30", [90], .30), ("现行 Δ.20", [180, 90, 365], .20), ("180×3 Δ.20", [180, 180, 180], .20), ("180×1 Δ.20", [180], .20)]
    print("方案                    每信号$  利润提走: 年化$  回撤$  跳过 | 留账户: 年化$  回撤$")
    for name, l, tg in C:
        sigs = run(l, tg); per = statistics.mean(sum(t["cost"] for t in g) for _, g in sigs)
        a = _port(sigs, 10000, False); b = _port(sigs, 10000, True)
        print(f"{name:22s} {per:7.0f} {a[0]:+12,.0f} {a[1]:+8,.0f} {a[4]:4d} | {b[0]:+10,.0f} {b[1]:+8,.0f}")

def sec_allin():
    """本金 $10k 复利: 每档 1 张 vs 每信号投可用现金 1/3、1/2、全部 (按档轮流加张)"""
    _base(); sigs = run([180, 90, 365], .30)
    for stress in (False, True):
        print(" 压力: 未止盈的单按 ≤−70%" if stress else " 基准 (模型原值)")
        for name, frac in [("现行 每档1张", None), ("可用现金 1/3", 1 / 3), ("可用现金 1/2", .5), ("全仓", 1.0)]:
            eq = 10000.0; open_ = []; peak = eq; mdd = 0; sk = 0
            def pp(t): return min(t["pnl"], -.7) if (stress and t["why"] != "take_profit") else t["pnl"]
            for (i, hm), g in sigs:
                for t in [x for x in open_ if x["xi"] < i]:
                    eq += t["c"] * t["n"] * pp(t); open_.remove(t); peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
                free = eq - sum(t["c"] * t["n"] for t in open_); budget = free if frac is None else free * frac
                cnt = {id(t): 0 for t in g}
                if frac is None:
                    for t in g:
                        if t["cost"] <= budget: cnt[id(t)] = 1; budget -= t["cost"]
                else:
                    go = True
                    while go:
                        go = False
                        for t in g:
                            if t["cost"] <= budget: cnt[id(t)] += 1; budget -= t["cost"]; go = True
                k = 0
                for t in g:
                    if cnt[id(t)]: open_.append(dict(c=t["cost"], n=cnt[id(t)], xi=t["xi"], pnl=t["pnl"], why=t["why"])); k += 1
                sk += (k == 0)
            for t in open_: eq += t["c"] * t["n"] * pp(t); peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
            print(f"   {name:14s} 年化 {((max(eq,1)/10000)**(1/yrs)-1)*100:+7.1f}%  最大回撤 {mdd*100:6.1f}%  跳过信号 {sk}  (期末金额受模型偏乐观+复利放大, 无参考价值)")

def sec_rung_scale():
    """越跌越加张 / 越跌越降 delta (本金 $10k, 利润提走)"""
    _base(); R = {tg: run([180, 90, 365], tg) for tg in (.15, .20, .30, .40)}
    def bucket(r): return "1档" if r <= 1 else "2档" if r == 2 else "3档" if r == 3 else "4档+"
    for tg, sigs in R.items():
        b = collections.defaultdict(list)
        for t in _trades(sigs): b[bucket(t["rung"])].append(t)
        print(f" Δ{tg:.2f} " + " | ".join(f"{k}: {statistics.mean(x['pnl'] for x in v)*100:+5.1f}% TP{sum(x['why']=='take_profit' for x in v)/len(v)*100:3.0f}% n{len(v)}" for k, v in sorted(b.items())))
    idx = {tg: dict(sigs) for tg, sigs in R.items()}; keys = [k for k, _ in R[.30]]
    rules = [("现行 Δ.30×1", lambda r: (.30, 1)), ("3档起×2", lambda r: (.30, 1 if r <= 2 else 2)), ("第r档×r(≤3)", lambda r: (.30, min(r, 3))),
             ("3档起Δ.20", lambda r: (.30 if r <= 2 else .20, 1)), ("1-2档.30/3档.20/4+档.15", lambda r: (.30 if r <= 2 else .20 if r == 3 else .15, 1)),
             ("3档起Δ.20×2", lambda r: (.30 if r <= 2 else .20, 1 if r <= 2 else 2))]
    print(" 规则                       年化$   回撤$ | 压力: 年化$  回撤$")
    for name, rule in rules:
        out = []
        for stress in (False, True):
            sigs = []
            for k in keys:
                tg, m = rule(idx[.30][k][0]["rung"]); g = idx[tg].get(k) or idx[.30][k]
                sigs.append((k, [t for _ in range(m) for t in g]))
            out.append(_port(sigs, 10000, False, stress))
        print(f" {name:24s} {out[0][0]:+9,.0f} {out[0][1]:+8,.0f} | {out[1][0]:+9,.0f} {out[1][1]:+8,.0f}")

def sec_entry_drop():
    """入场规则: 现行距高点每 2% 一档 vs 较前收跌 ≥x% (每日最多一次); 本金 $10k 利润留账户"""
    print("入场规则                   信号/年 张数 胜率  均值%  亏≥20% 止盈% | 年化$  回撤% | 压力: 年化$  回撤%")
    SIG = {}
    for name, mode, dr in [("现行: 距高点每2%一档", "rung", 2), ("较前收跌≥2%", "drop", 2), ("较前收跌≥1.5%", "drop", 1.5), ("较前收跌≥3%", "drop", 3)]:
        _set(TP=1.30, MAXHOLD=20, MODE=mode, DROP=dr); sigs = run([180, 90, 365], .30); SIG[name] = sigs
        ts = _trades(sigs); p = [t["pnl"] * 100 for t in ts]
        a = _port(sigs, 10000, True); b = _port(sigs, 10000, True, True)
        print(f"{name:24s} {len(sigs)/yrs:6.1f} {len(ts):4d} {sum(x>0 for x in p)/len(p)*100:5.1f} {statistics.mean(p):+6.1f} {sum(x<=-20 for x in p)/len(p)*100:6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:5.1f} | {a[0]:+9,.0f} {a[2]*100:6.1f} | {b[0]:+9,.0f} {b[2]*100:6.1f}")
    _set(MODE="rung")
    A = {k[0] for k, _ in SIG["现行: 距高点每2%一档"]}; B = {k[0] for k, _ in SIG["较前收跌≥2%"]}
    print(f"信号日重叠: 现行 {len(A)} / 跌2% {len(B)} / 两者 {len(A & B)}")

def sec_ref_high():
    """参考高点口径: 现行运行最高 (只升不降) vs 滚动 N 日最高 (可下调); 本金 $10k 利润留账户"""
    print("参考高点          信号/年 张数 胜率  均值%  亏≥20% 止盈% | 年化$  回撤% | 压力: 年化$  回撤%")
    for name, w in [("现行 只升不降", None), ("滚动 5 日(单周)", 5), ("滚动 10 日(双周)", 10), ("滚动 20 日", 20), ("滚动 60 日", 60), ("滚动 120 日", 120), ("滚动 250 日", 250)]:
        _set(TP=1.30, MAXHOLD=20, MODE="rung", REFWIN=w); sigs = run([180, 90, 365], .30)
        ts = _trades(sigs); p = [t["pnl"] * 100 for t in ts]
        a = _port(sigs, 10000, True); b = _port(sigs, 10000, True, True)
        print(f"{name:16s} {len(sigs)/yrs:6.1f} {len(ts):4d} {sum(x>0 for x in p)/len(p)*100:5.1f} {statistics.mean(p):+6.1f} {sum(x<=-20 for x in p)/len(p)*100:6.1f} {sum(t['why']=='take_profit' for t in ts)/len(ts)*100:5.1f} | {a[0]:+9,.0f} {a[2]*100:6.1f} | {b[0]:+9,.0f} {b[2]*100:6.1f}")
        if w is None or w == 60:
            yr = collections.defaultdict(lambda: [0, 0.0])
            for t in ts: yr[t["d"][:4]][0] += 1; yr[t["d"][:4]][1] += t["pnl"] * t["cost"]
            print("     逐年 张数/$(不限现金): " + "  ".join(f"{y}:{c}/{u:+.0f}" for y, (c, u) in sorted(yr.items())))
    _set(REFWIN=None)

SECTIONS = {k[4:]: v for k, v in list(globals().items()) if k.startswith("sec_")}
print(f"入场 {START} → {dates[-1]}  KAPPA={KAPPA:.3f}  今日价位 QQQ {SPOT:.2f}")
for name in (SECTIONS if SECTION == "all" else [SECTION]):
    print(f"\n### {name}: {SECTIONS[name].__doc__}")
    SECTIONS[name]()
