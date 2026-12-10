#!/usr/bin/env python3
"""方案 B 仓位随净值放大 (sizing) 研究 —— 仅研究用, 不产生订单 (红线2)。用户 2026-12-09「怎么让收益越来越大」;
2026-12-10 补「10k起步, 每多5k多买一张」两种读法 (每档+1张 / 每信号共+1张轮流)。
比较: 现行每档 1 张 / 每档张数 = 账面净值÷$20k / ÷$15k / ÷$10k / ÷$5k (≥1, 每档独立能买几张买几张) / 每信号投账面净值 1/4 或 1/3 (三档轮流加张)。
本金 $10k、利润留在账户、逐日按模型 bid 盯市; 压力 = 未止盈单出场按 ≤−70%。期末金额受模型偏乐观+复利放大且忽略流动性, 只看回撤与相对次序。
用法: START=2023-12-08 python3 -I strategy/proposals/qqq-planb-sizing-scale.py <数据目录> <KAPPA, 0=校准>
"""
import pathlib
HERE = pathlib.Path(__file__).resolve().parent
import sys
sys.argv=["x", sys.argv[1], "none"] + sys.argv[2:]
src=open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
g={"__name__":"m"}; exec(compile(src,"sweep","exec"),g)
dates=g["dates"]; closes=g["closes"]; n=g["n"]; bs=g["bs_call"]; iv=g["iv"]; rate=g["rate"]; Q=g["Q"]; HALFX=g["HALFX"]; yrs=g["yrs"]
from datetime import date as _D
g["_set"](TP=1.30,MAXHOLD=20,MODE="rung",REFWIN=None)
sigs=g["run"]([180,90,365],.30)
byday={}
for (i,hm),grp in sigs: byday.setdefault(i,[]).append(grp)
def go(rule, stress):
    cash=10000.0; open_=[]; low=1e18; peak=10000; mdd=0; maxc=0
    for j in range(min(byday), n):
        for t in [x for x in open_ if x["xi"]<j]:
            p=min(t["pnl"],-.7) if (stress and t["why"]!="take_profit") else t["pnl"]
            cash+=t["cost"]*t["q"]*(1+p); open_.remove(t)
        for grp in byday.get(j,[]):
            book=cash+sum(t["cost"]*t["q"] for t in open_)   # 账面净值 (成本口径)
            q=rule(book, cash, grp)
            budget=cash if q is None else cash
            if q is None:   # 现行: 每档 1 张
                for t in grp:
                    if t["cost"]<=cash: cash-=t["cost"]; open_.append(dict(t,q=1))
            elif isinstance(q,tuple) and q[0]=="extra":  # ("extra", 期限, k): 三档各 1 张, 多出的 k 张全加在该期限
                for t in grp:
                    if t["cost"]<=cash: cash-=t["cost"]; open_.append(dict(t,q=1))
                for t in grp:
                    if t["dte"]==q[1]:
                        k=min(q[2],int(cash//t["cost"]))
                        if k>0: cash-=t["cost"]*k; open_.append(dict(t,q=k))
            elif isinstance(q,tuple):  # ("total", N): 本信号共 N 张, 按 180→90→365 轮流加, 买不起的档跳过继续
                N=q[1]; cnt={id(t):0 for t in grp}; got=0; moved=True
                while got<N and moved:
                    moved=False
                    for t in grp:
                        if got<N and t["cost"]<=cash: cnt[id(t)]+=1; cash-=t["cost"]; got+=1; moved=True
                for t in grp:
                    if cnt[id(t)]: open_.append(dict(t,q=cnt[id(t)]))
            elif isinstance(q,int):
                for t in grp:
                    k=min(q,int(cash//t["cost"]))   # 每档独立, 能买几张买几张 (不超过 q)
                    if k>0: cash-=t["cost"]*k; open_.append(dict(t,q=k))
            else:  # 按金额: 投 q 美元, 三档轮流加张
                b=min(q,cash); cnt={id(t):0 for t in grp}; moved=True
                while moved:
                    moved=False
                    for t in grp:
                        if t["cost"]<=b: cnt[id(t)]+=1; b-=t["cost"]; moved=True
                for t in grp:
                    if cnt[id(t)]: cash-=t["cost"]*cnt[id(t)]; open_.append(dict(t,q=cnt[id(t)]))
        mv=0
        for t in open_:
            cd=(_D.fromisoformat(dates[j])-_D.fromisoformat(t["d"])).days
            v=bs(closes[j],t["K"],max(0,(t["dte"]-cd)/365),rate(dates[j]),Q,iv(j) or iv(t["i"]))*(1-HALFX.get((t["i"],t["hm"],t["dte"]),.02))/t["ask"]
            mv+=t["cost"]*t["q"]*v
        eq=cash+mv; low=min(low,eq); peak=max(peak,eq); mdd=min(mdd,eq/peak-1); maxc=max(maxc,sum(t["q"] for t in open_))
    return eq, low, mdd, maxc
R=[("现行: 每档1张",lambda b,c,g_:None),
   ("每档张数=净值/$20k(≥1)",lambda b,c,g_:max(1,int(b//20000))),
   ("每档张数=净值/$15k(≥1)",lambda b,c,g_:max(1,int(b//15000))),
   ("每档张数=净值/$10k(≥1)",lambda b,c,g_:max(1,int(b//10000))),
   ("每档张数=净值/$5k(≥1)",lambda b,c,g_:max(1,int(b//5000))),
   ("10k起每+5k每档+1张",lambda b,c,g_:1+max(0,int((b-10000)//5000))),
   ("10k起每+5k共+1张(轮流)",lambda b,c,g_:("total",3+max(0,int((b-10000)//5000)))),
   ("10k起每+5k只加90天",lambda b,c,g_:("extra",90,max(0,int((b-10000)//5000)))),
   ("10k起每+5k只加180天",lambda b,c,g_:("extra",180,max(0,int((b-10000)//5000)))),
   ("每信号投净值1/4",lambda b,c,g_:b/4),
   ("每信号投净值1/3",lambda b,c,g_:b/3)]
for st in (False,True):
    print(" 压力(未止盈≤−70%)" if st else " 基准")
    for name,r in R:
        eq,low,mdd,mx=go(r,st)
        print(f"   {name:22s} 年化 {((eq/10000)**(1/yrs)-1)*100:+7.1f}%  期末 ${eq:>12,.0f}  最低 ${low:>8,.0f}  盯市最大回撤 {mdd*100:6.1f}%  最多同持 {mx} 张")
