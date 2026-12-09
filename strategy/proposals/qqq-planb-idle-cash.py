#!/usr/bin/env python3
"""方案 B 闲置现金停放研究 —— 仅研究用, 不产生订单 (红线2)。用户 2026-12-09「大多数时间会资金空闲, 有没有办法可以让资金充分利用起来」。
闲置现金三种处理: 不动 / 短期国债 (按当年利率逐日计息, SGOV 类) / QQQ 正股 (逐日按收盘涨跌) / SQQQ (≈−3×QQQ 日收益, 全部或部分); 信号日按收盘价变现买期权 (limited margin 卖出款即时可用)。
可叠加「每 $20k 净值每档 1 张」。本金 $10k、利润留在账户、逐日按模型 bid 盯市。依赖同目录 qqq-planb-param-sweep.py。
用法: START=2023-12-08 python3 -I strategy/proposals/qqq-planb-idle-cash.py <数据目录> <KAPPA, 0=校准>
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
j0=min(byday)
def go(park, per20k=False):
    cash=10000.0; open_=[]; low=1e18; peak=10000; mdd=0; util=[]
    for j in range(j0, n):
        if j>j0:  # 闲置现金的当日收益
            if park=="qqq": cash*=closes[j]/closes[j-1]
            elif park=="bill": cash*=1+rate(dates[j])/252
            elif park.startswith("sqqq"):   # SQQQ ≈ −3×QQQ 日收益 − 费率 0.95%/年 (每日再平衡; 未计借券/互换融资成本, 偏乐观)
                r=-3*(closes[j]/closes[j-1]-1)-0.0095/252
                f={"sqqq":1.0,"sqqq_half":.5,"sqqq_third":1/3}[park]
                cash*=1+f*r+(1-f)*rate(dates[j])/252
        for t in [x for x in open_ if x["xi"]<j]:
            cash+=t["cost"]*t["q"]*(1+t["pnl"]); open_.remove(t)
        for grp in byday.get(j,[]):
            book=cash+sum(t["cost"]*t["q"] for t in open_)
            q=max(1,int(book//20000)) if per20k else 1
            for t in grp:
                k=min(q,int(cash//t["cost"]))
                if k>0: cash-=t["cost"]*k; open_.append(dict(t,q=k))
        mv=0
        for t in open_:
            cd=(_D.fromisoformat(dates[j])-_D.fromisoformat(t["d"])).days
            v=bs(closes[j],t["K"],max(0,(t["dte"]-cd)/365),rate(dates[j]),Q,iv(j) or iv(t["i"]))*(1-HALFX.get((t["i"],t["hm"],t["dte"]),.02))/t["ask"]
            mv+=t["cost"]*t["q"]*v
        eq=cash+mv; util.append(mv/eq if eq>0 else 0); low=min(low,eq); peak=max(peak,eq); mdd=min(mdd,eq/peak-1)
    import statistics
    return eq, low, mdd, statistics.mean(util)*100
qqq_bh=(closes[-1]/closes[j0-1])**(1/yrs)-1
print(f"  (对照: 同期 QQQ 买入持有年化 {qqq_bh*100:+.1f}%)")
for name,park,s in [("现行: 闲置现金不动","none",False),("闲置现金买短期国债(SGOV类)","bill",False),("闲置现金买 QQQ 正股","qqq",False),
                    ("闲置现金全买 SQQQ","sqqq",False),("闲置 1/2 SQQQ + 1/2 国债","sqqq_half",False),("闲置 1/3 SQQQ + 2/3 国债","sqqq_third",False),
                    ("每$20k一张 + 闲置买国债","bill",True),("每$20k一张 + 闲置买QQQ","qqq",True)]:
    eq,low,mdd,u=go(park,s)
    print(f"  {name:26s} 年化 {((eq/10000)**(1/yrs)-1)*100:+7.1f}%  期末 ${eq:>12,.0f}  最低 ${low:>8,.0f}  盯市最大回撤 {mdd*100:6.1f}%  期权平均占净值 {u:4.1f}%")
