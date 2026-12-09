#!/usr/bin/env python3
"""方案 B 参考高点初始化: 历史最高 (如 763) vs 前 20 / 10 / 5 日最高 —— 历史相似情景事件研究。仅研究用, 不产生订单 (红线2)。

起因: 用户 2026-12-09「回测一下参考高点改成763和695对比」。未来不可回测, 故取历史上与 2026-12-08 上线时
相似的起点 (收盘距历史高点 12~18% 且距 20 日高点 4~9%, 每轮新高后只取第一天): 2018-11-19 / 2020-04-21 /
2022-02-04 / 2025-03-28 / 2026-03-30。在起点用两种口径初始化参考高点, 已到达档位记为基准不买, 之后统一只升不降,
统计起点后 H 个交易日内的入场 (出场可延后); $10k 口径默认利润留在账户 (COMPOUND=0 改为利润提走)。依赖同目录 qqq-planb-param-sweep.py 的模拟器。

用法: python3 -I strategy/proposals/qqq-planb-ref-init-episodes.py <数据目录> <KAPPA, 0=按当日 IV 校准> [H=252]
"""
import pathlib
HERE = pathlib.Path(__file__).resolve().parent
import sys, collections, statistics, os
sys.argv=["x", sys.argv[1], "none"] + sys.argv[2:]
src=open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
# hook: at day index I0 override ref/consumed according to INITMODE
src=src.replace("""        ref, consumed = _ref_update(i, ref, consumed)
        if day not in intra or iv(i) is None: continue""","""        ref, consumed = _ref_update(i, ref, consumed)
        if i == I0:
            ref = max(highs[:i]) if INITMODE == "ath" else max(highs[i - int(INITMODE[:-1]):i])
            consumed = max(0, int(((ref - closes[i - 1]) * 100 / ref) // 2))
        if i > IEND: break
        if day not in intra or iv(i) is None: continue""")
assert "INITMODE" in src
g={"__name__":"m","I0":-1,"IEND":10**9,"INITMODE":"ath"}
os.environ["START"]="2016-03-01"
exec(compile(src,"sweep","exec"),g)
dates=g["dates"]; closes=g["closes"]; highs=g["highs"]
H=int(sys.argv[4]) if len(sys.argv)>4 else 252
MODES=["ath","20d","10d","5d"]
COMPOUND = os.environ.get("COMPOUND", "1") == "1"   # 1 = 利润留在账户 (用户 2026-12-09 指定口径); 0 = 利润提走
print(f"KAPPA={g['KAPPA']:.2f}  窗口 = 起点后 {H} 个交易日内的入场 (出场可延后)")
print("起点        QQQ   历史高点 20日高点 | 模式    参考高点  信号 张数 均值%  止盈% 亏≥50% | 不限现金$  | $10k: 买到 跳过 盈亏$   回撤$")
tot=collections.defaultdict(lambda:[0,0.0,0.0])
for st in ["2018-11-19","2020-04-21","2022-02-04","2025-03-28","2026-03-30"]:
    i0=dates.index(st)
    for mode in MODES:
        g.update(I0=i0, IEND=i0+H, INITMODE=mode, START=st); g["_set"](TP=1.30,MAXHOLD=20,MODE="rung",REFWIN=None)
        sigs=g["run"]([180,90,365],.30); ts=g["_trades"](sigs)
        ref=max(highs[:i0]) if mode=="ath" else max(highs[i0-int(mode[:-1]):i0])
        a=g["_port"](sigs,10000,COMPOUND) if sigs else (0,0,0,0,0)
        yrs=g["yrs"]; usd=sum(t["usd"] for t in ts)
        p=[t["pnl"]*100 for t in ts] or [0]
        tp=sum(t["why"]=="take_profit" for t in ts)/max(len(ts),1)*100; l50=sum(x<=-50 for x in p)/len(p)*100
        lab={"ath":"历史高点(763式)","20d":"20日高(695式)","10d":"双周高","5d":"单周高"}[mode]
        print(f"{st} {closes[i0-1]:7.2f} {max(highs[:i0]):7.2f} {max(highs[i0-20:i0]):7.2f} | {lab:14s} {ref:7.2f} {len(sigs):4d} {len(ts):4d} {statistics.mean(p):+6.1f} {tp:5.0f} {l50:5.1f} | {usd:+10,.0f} | {a[3]:4d} {a[4]:3d} {a[0]*yrs:+8,.0f} {a[1]:+7,.0f}")
        T=tot[lab]; T[0]+=len(ts); T[1]+=usd; T[2]+=a[0]*yrs
for k,v in tot.items(): print(f"合计 {k}: {v[0]} 张, 不限现金 ${v[1]:+,.0f}, $10k ${v[2]:+,.0f}")
