#!/usr/bin/env python3
"""方案 B 取消 365 天、只买 90+180 的研究 —— 仅研究用, 不产生订单 (红线2)。
起因: 用户 2026-12-18「取消360天期权, 每5000买一张90和一张180」。
比较 (都是 $10k 起步、利润留在账户、逐日按模型 bid 盯市; 压力 = 未止盈单出场按 ≤−70%):
  现行: 180/90/365, 共 3 + floor((净值−10k)/5k) 张轮流 (2026-12-10 上线规则)
  90+180 各 1 张 (不随净值)
  90+180, 每 $5k 净值一组 (组数 = max(1, floor(净值/5k)); 用户原话)
  90+180, $10k 起每多 $5k 多一组 (组数 = 1 + floor((净值−10k)/5k), 最少 1)
每组 = 180 一张 + 90 一张; 资金按张轮流 (180→90→180→90 …), 买不起的那张跳过、后面的继续判。
用法: START=2023-12-08 python3 -I strategy/proposals/qqq-planb-two-tenor.py <数据目录> <KAPPA, 0=校准>
依赖同目录 qqq-planb-param-sweep.py。期末金额受模型偏乐观+复利放大且忽略流动性, 只看回撤与相对次序。
"""
import pathlib, sys
from datetime import date as _D
HERE = pathlib.Path(__file__).resolve().parent
sys.argv = ["x", sys.argv[1], "none"] + sys.argv[2:]
src = open(HERE / "qqq-planb-param-sweep.py").read().split("SECTIONS = {")[0]
g = {"__name__": "m"}; exec(compile(src, "sweep", "exec"), g)
dates = g["dates"]; closes = g["closes"]; n = g["n"]; bs = g["bs_call"]; iv = g["iv"]; rate = g["rate"]
Q = g["Q"]; HALFX = g["HALFX"]; yrs = g["yrs"]
g["_set"](TP=1.30, MAXHOLD=20, MODE="rung", REFWIN=None)


def byday(ladder):
    out = {}
    for (i, hm), grp in g["run"](ladder, .30):
        out.setdefault(i, []).append(grp)
    return out


def go(days, total_fn, stress):
    cash = 10000.0; open_ = []; low = 1e18; peak = 10000; mdd = 0; maxc = 0; nbuy = 0; nsig = 0
    for j in range(min(days), n):
        for t in [x for x in open_ if x["xi"] < j]:
            p = min(t["pnl"], -.7) if (stress and t["why"] != "take_profit") else t["pnl"]
            cash += t["cost"] * t["q"] * (1 + p); open_.remove(t)
        for grp in days.get(j, []):
            mv0 = 0
            for t in open_:
                cd = (_D.fromisoformat(dates[j]) - _D.fromisoformat(t["d"])).days
                mv0 += t["cost"] * t["q"] * bs(closes[j], t["K"], max(0, (t["dte"] - cd) / 365), rate(dates[j]), Q,
                                               iv(j) or iv(t["i"])) * (1 - HALFX.get((t["i"], t["hm"], t["dte"]), .02)) / t["ask"]
            nv = cash + mv0                      # 净值 = 现金 + 期权盯市
            N = total_fn(nv); nsig += 1
            cnt = {id(t): 0 for t in grp}; got = 0; moved = True
            while got < N and moved:
                moved = False
                for t in grp:
                    if got < N and t["cost"] <= cash:
                        cnt[id(t)] += 1; cash -= t["cost"]; got += 1; moved = True
            nbuy += got
            for t in grp:
                if cnt[id(t)]:
                    open_.append(dict(t, q=cnt[id(t)]))
        mv = 0
        for t in open_:
            cd = (_D.fromisoformat(dates[j]) - _D.fromisoformat(t["d"])).days
            mv += t["cost"] * t["q"] * bs(closes[j], t["K"], max(0, (t["dte"] - cd) / 365), rate(dates[j]), Q,
                                          iv(j) or iv(t["i"])) * (1 - HALFX.get((t["i"], t["hm"], t["dte"]), .02)) / t["ask"]
        eq = cash + mv; low = min(low, eq); peak = max(peak, eq); mdd = min(mdd, eq / peak - 1)
        maxc = max(maxc, sum(t["q"] for t in open_))
    return eq, low, mdd, maxc, nbuy, nsig


three, two = byday([180, 90, 365]), byday([180, 90])
R = [("现行 180/90/365 共3+每5k+1(轮流)", three, lambda v: 3 + max(0, int((v - 10000) // 5000))),
     ("90+180 各1张 固定", two, lambda v: 2),
     ("90+180 每$5k一组 (用户原话)", two, lambda v: 2 * max(1, int(v // 5000))),
     ("90+180 $10k起每+5k多一组", two, lambda v: 2 * (1 + max(0, int((v - 10000) // 5000))))]
for st in (False, True):
    print(" 压力(未止盈≤−70%)" if st else " 基准")
    for name, days, fn in R:
        eq, low, mdd, mx, nb, ns = go(days, fn, st)
        print(f"   {name:30s} 年化 {((max(eq,1)/10000)**(1/yrs)-1)*100:+8.1f}%  期末 ${eq:>14,.0f}  最低 ${low:>8,.0f}  "
              f"盯市最大回撤 {mdd*100:6.1f}%  最多同持 {mx} 张  买入 {nb} 张/{ns} 信号", flush=True)
