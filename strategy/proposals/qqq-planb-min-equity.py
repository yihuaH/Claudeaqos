#!/usr/bin/env python3
"""方案 B 账户最低净值 (逐日盯市) —— 仅研究用, 不产生订单 (红线2)。用户 2026-12-09「在回测中我账户最少的时候还剩多少钱」。
本金 $10k、利润留在账户、现金闸整单跳过; 每日收盘按模型 bid (BS 价×(1−半点差)) 盯市在手合约, 成本按今日价位折算。
压力: 未止盈的单在出场时按 ≤−70% 计 (盯市路径不变)。依赖同目录 qqq-planb-param-sweep.py。
用法: START=2023-12-08 python3 -I strategy/proposals/qqq-planb-min-equity.py <数据目录> <KAPPA, 0=校准>
"""
import pathlib
HERE = pathlib.Path(__file__).resolve().parent
import sys, os
sys.argv=["x", sys.argv[1], "none"] + sys.argv[2:]
src=open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
g={"__name__":"m"}; exec(compile(src,"sweep","exec"),g)
dates=g["dates"]; closes=g["closes"]; n=g["n"]; bs=g["bs_call"]; iv=g["iv"]; rate=g["rate"]; Q=g["Q"]; HALFX=g["HALFX"]; SPOT=g["SPOT"]
from datetime import date as _D
g["_set"](TP=1.30,MAXHOLD=20,MODE="rung",REFWIN=None)
sigs=g["run"]([180,90,365],.30)
def go(stress):
    eq_cash=10000.0; open_=[]; byday={}
    for (i,hm),grp in sigs: byday.setdefault(i,[]).append(grp)
    low=(1e18,None,0); peak=10000; mdd=(0,None,0,0)
    start=min(byday) if byday else n
    for j in range(start, n):
        # 出场 (xi<j 的在 j 日开始前已平)
        for t in [x for x in open_ if x["xi"]<j]:
            p=min(t["pnl"],-.7) if (stress and t["why"]!="take_profit") else t["pnl"]
            eq_cash+=t["cost"]*(1+p); open_.remove(t)
        for grp in byday.get(j,[]):
            free=eq_cash
            for t in grp:
                if t["cost"]<=free: free-=t["cost"]; eq_cash-=t["cost"]; open_.append(t)
        # 收盘盯市 (按 bid = 模型价×(1−半点差))
        mv=0
        for t in open_:
            cd=(_D.fromisoformat(dates[j])-_D.fromisoformat(t["d"])).days
            T=max(0,(t["dte"]-cd)/365); s=iv(j) or iv(t["i"])
            v=bs(closes[j],t["K"],T,rate(dates[j]),Q,s)*(1-HALFX.get((t["i"],t["hm"],t["dte"]),0.02))/t["ask"]   # 相对入场价
            if stress and t["why"]!="take_profit": v=min(v, 1+min(t["pnl"],-.7)) if j>=t["xi"]-0 else v
            mv+=t["cost"]*v
        eq=eq_cash+mv
        if eq<low[0]: low=(eq,dates[j],len(open_))
        peak=max(peak,eq); dd=eq/peak-1
        if dd<mdd[0]: mdd=(dd,dates[j],peak,eq)
    return eq, low, mdd
for st in (False,True):
    eq,low,mdd=go(st)
    print(f"  {'压力' if st else '基准'}: 最低净值 ${low[0]:,.0f} ({low[1]}, 当时持仓 {low[2]} 张) | 最大回撤 {mdd[0]*100:.1f}% ({mdd[1]}: ${mdd[2]:,.0f}→${mdd[3]:,.0f}) | 期末 ${eq:,.0f}")
