"""Render the already-computed research results; no market or account access."""
import csv
import html
import json
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.ticker as mtick

HERE=Path(__file__).resolve().parent
RESULTS=HERE/'results'
plt.rcParams.update({'font.family':'Microsoft YaHei','axes.unicode_minus':False,'font.size':11})
LABELS={'original':'原策略：单日跌幅≥2%','v2':'V2：高点回撤每新增2%'}
COLORS={'original':'#2864c8','v2':'#c55720'}


def read(path): return json.loads(Path(path).read_text(encoding='utf-8'))
def pct(n): return f'{n:+.2f}%'
def money(n): return f'${n:,.0f}'
def table(headers,rows):
    return '<table><thead><tr>'+''.join(f'<th>{html.escape(str(x))}</th>' for x in headers)+'</tr></thead><tbody>'+''.join(
        '<tr>'+''.join(f'<td>{html.escape(str(x))}</td>' for x in r)+'</tr>' for r in rows)+'</tbody></table>'


def main():
    summary=read(RESULTS/'summary.json')
    base={s:read(RESULTS/f'base_{s}.json') for s in LABELS}
    with open(RESULTS/'signals_by_year.csv',encoding='utf-8-sig') as stream:
        years=list(csv.DictReader(stream))
    fig,axes=plt.subplots(3,1,figsize=(13,12),gridspec_kw={'height_ratios':[1.2,1,1]},layout='constrained')
    fig.suptitle('QQQ 两策略研究对比｜期权收益为模型估算',fontsize=18,fontweight='bold')
    for strategy,result in base.items():
        dates=[datetime.fromisoformat(r['date']) for r in result['equity']]
        axes[0].plot(dates,[r['equity'] for r in result['equity']],label=LABELS[strategy],color=COLORS[strategy],linewidth=1.5)
        axes[1].plot(dates,[r['drawdown_pct'] for r in result['equity']],label=LABELS[strategy],color=COLORS[strategy],linewidth=1.2)
    axes[0].set_title('基准模型账户权益（美元；起始 $10,000；未平仓按模型 bid 估值）',loc='left')
    axes[0].yaxis.set_major_formatter(mtick.StrMethodFormatter('${x:,.0f}'))
    axes[0].legend(loc='upper left',frameon=False)
    axes[1].set_title('基准模型最大回撤路径',loc='left')
    axes[1].yaxis.set_major_formatter(mtick.PercentFormatter())
    for ax in axes[:2]:
        ax.set_xlim(datetime(2017,1,1),datetime(2026,12,7))
    xs=list(range(len(years)))
    axes[2].bar([x-.19 for x in xs],[int(y['original_events']) for y in years],width=.38,label='原策略触发日',color=COLORS['original'])
    axes[2].bar([x+.19 for x in xs],[int(y['v2_events']) for y in years],width=.38,label='V2 新跨越档位',color=COLORS['v2'])
    axes[2].set_xticks(xs,[y['year']+('*' if y['year']=='2026' else '') for y in years])
    axes[2].set_title('真实 QQQ 日线上的触发记录（不是成交数；2026 为截至12月7日）',loc='left')
    axes[2].legend(frameon=False)
    for ax in axes:
        ax.grid(axis='y',alpha=.2)
        ax.spines[['top','right']].set_visible(False)
    fig.savefig(HERE/'comparison.png',dpi=150)
    plt.close(fig)

    totals={s:sum(int(y['original_events' if s=='original' else 'v2_events']) for y in years) for s in LABELS}
    main_rows=[]
    for s,result in base.items():
        r=result['summary']
        main_rows.append([LABELS[s],money(r['ending_equity']),pct(r['total_return_pct']),pct(r['cagr_pct']),
            f"{abs(r['max_drawdown_pct']):.2f}%",r['bought_contracts'],
            f"{r['closed_contract_win_pct']:.1f}%" if r['closed_contract_win_pct'] is not None else '不适用',
            r['max_contracts'],r['halted_date'] or '未触发'])
    scenario_rows=[]
    cases={'base':'基准：IV=1.2×RV，常规点差','iv_low':'IV=1.0×RV','iv_high':'IV=1.5×RV',
           'spread_tight':'点差减半','spread_wide':'点差放大40%（仍执行点差上限）'}
    for scenario,label in cases.items():
        ss={r['strategy']:r for r in summary if r['scenario']==scenario}
        scenario_rows.append([label,pct(ss['original']['total_return_pct']),pct(ss['v2']['total_return_pct']),
            f"{abs(ss['original']['max_drawdown_pct']):.2f}%",f"{abs(ss['v2']['max_drawdown_pct']):.2f}%"])
    annual_rows=[]
    for a,b,y in zip(base['original']['annual'],base['v2']['annual'],years):
        annual_rows.append([a['year']+('（截至12月7日）' if a['year']=='2026' else ''),
            pct(a['return_pct']),pct(b['return_pct']),y['original_events'],y['v2_events'],y['v2_signal_days']])
    status=[]
    for strategy,result in base.items():
        r=result['summary']
        status.append(f"{LABELS[strategy]}：已平仓{r['closed_contracts']}张、期末未平仓{r['open_contracts']}张；"
            f"累计假设费用 {money(r['total_fees'])}；退出原因（合并仓位笔数）{r['exit_counts']}；"
            f"跳过原因（候选档位数）{r['skips']}。")
    bullets=[
        '这些收益不能当作真实历史期权收益，也不能据此承诺未来收益或证明 V2 优于原策略。真实期权买卖价、当时 Delta、合约上市范围仍缺失。',
        '使用 Black–Scholes 欧式模型近似 QQQ 美式 Call；IV 为截至当日的20日与60日实现波动率均值乘固定系数，未用样本末端数据倒推历史参数。未建模波动率微笑、期限结构和真实供需。',
        '假设年利率4%、股息率0.5%；中短期单边半点差0.9%、≥250天长期3.4%；每张每边费用$0.65。以上均为研究假设，不是历史观测或券商报价。',
        '合约池是假设的标准月度到期日与$5行权价步长；没有证明历史上这些合约全部上市、活跃或可成交。原引擎按Delta偏差优先排序，实际选择的DTE未必最接近目标。',
        '日线收盘判信号，并假设在同一时点以模型ask买入、bid卖出；不能验证收盘前是否已满足条件，也未模拟限价不成交、延迟和盘中反复跨档。V2仅观察每日一次，可能漏掉盘中先跌后涨的触发。',
        '初始资金两套均$10,000、无入金、现金不计息、无借贷；同日卖出回款不计入当次入场预算；每档独立1张，保留原选档、点差、合并成本、时间退出和熔断规则。费用另扣；不是无限资金逐笔均值。',
        '触发数量不等于成交数量。V2首次启动不补发历史档位、反弹不重复触发、创新高重开周期；2023年无V2新信号不等于策略漏跑。',
        'V2的新高重开周期，以及90/180/365天的具体到期带宽，属于当前开发实现的研究假设，尚未作为实盘版本部署。',
        '原引擎熔断条件为累计已实现净亏损达到当时净值50%，触发后连退出也停止；模型保留这一行为，若存在残留仓位，会继续按模型报价估值。期末仓位未强制平仓。',
        '胜率按已平仓合约张数加权、费前盈利判断；同一OCC多笔买入合并，不能把合并仓位笔数直接当独立交易数。模型权益与已实现、未实现损益和费用逐项勾稽。',
        '2016年仅预热，正式区间2017-01-03至2026-12-07；2026不是完整年度。行情源未返回明确复权标记，已核对OHLC一致性和交易日历，但未独立重建公司行动调整。',
        '这是已知历史上的样本内回放，没有独立样本外验证。敏感性情景不是统计置信区间，也不能排除利率、IV曲面、真实合约流动性和执行延迟改变排序。']
    interpretation='V2 的回撤档位不会在持续低于参考高点时反复补发，因此在2022年触发较少，2023年也可能长期不交易。这降低了部分下跌阶段的买入频率，也可能错过没有创新高的反弹。两方案同时改变了入场、到期区间和Delta范围，差异不能只归因于入场条件。是否改善真实收益，需要历史期权链验证。'
    report='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>QQQ 原策略与 V2 回测研究</title><style>body{font:16px/1.75 system-ui,"Microsoft YaHei",sans-serif;color:#18263a;background:#f2f5fa;margin:0}main{max-width:1140px;margin:auto;padding:40px 28px;background:white}h1{font-size:32px;line-height:1.3}h2{font-size:22px;margin-top:36px}.tag{color:#8a3416;background:#fff0df;border-left:5px solid #c55720;padding:16px 20px}.muted{color:#536074}table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:10px 12px;border-bottom:1px solid #dce3ee;text-align:right}th:first-child,td:first-child{text-align:left}th{background:#edf2fa}img{width:100%;height:auto}section{overflow:auto}a{color:#245dbb}li{margin:10px 0}code{font-size:13px}footer{margin-top:30px;border-top:1px solid #dce3ee;padding-top:16px}</style><main>
<p class="muted">研究日期：2026-12-08｜QQQ｜统一起始资金 $10,000</p><h1>原策略与 V2 回撤策略对比</h1>
<p class="tag"><strong>收益为模型估算，不是真实期权历史回测。</strong>真实日线可核实触发频率；缺少历史期权链、买卖价和Delta，收益排序仍待验证。</p>'''
    report+=f'<p>正式区间 <strong>2017-01-03 — 2026-12-07</strong>。原策略触发 <strong>{totals["original"]}</strong> 次；V2 触发 <strong>{totals["v2"]}</strong> 个新回撤档位。</p>'
    report+='<h2>基准模型结果</h2><section>'+table(['策略','期末权益','累计收益','年化收益','最大回撤','买入张数','费前平仓胜率','最多持仓张数','熔断日'],main_rows)+'</section>'
    report+='<p><a href="tp_sweep/report.html">后续研究：10%—50%止盈目标的84组敏感性比较</a>。本页仍是固定20%止盈的原始对比。</p>'
    report+='<h2>对比的具体规则</h2>'+table(['项目','原策略','V2'],[
        ['入场','相对昨收下跌≥2%','从不下调的参考高点每新增回撤2%'],
        ['目标到期天数（执行顺序）','148 / 85 / 330','90 / 180 / 365'],
        ['到期带宽（日历天）','120–190 / 60–110 / 300–400','60–120 / 150–210 / 330–400'],
        ['Delta目标 / 范围','0.30 / 0.25–0.40','0.30 / 0.25–0.35'],
        ['每档数量','三个期限各1张独立订单','每个新回撤档位，三个期限各1张独立订单'],
        ['共同退出规则','盈利20%、20交易日、DTE≤30；无固定价格止损','沿用原规则'],
        ['并仓与计时','同OCC加权成本；加仓不重置持仓时钟','沿用原规则']])
    report+='<img src="comparison.png" alt="模型权益与回撤，以及真实日线触发次数对比">'
    report+='<h2>逐年记录</h2><section>'+table(['年度','原策略模型收益','V2模型收益','原策略触发日','V2新档位','V2触发日'],annual_rows)+'</section>'
    report+='<h2>假设变化是否改变结果</h2><section>'+table(['假设','原策略累计收益','V2累计收益','原策略最大回撤','V2最大回撤'],scenario_rows)+'</section>'
    report+='<p>'+interpretation+'</p><h2>成交与期末头寸</h2>'+''.join('<p>'+html.escape(s)+'</p>' for s in status)
    report+='<h2>会改变结论的假设与缺失证据</h2><ol>'+''.join('<li>'+b+'</li>' for b in bullets)+'</ol>'
    report+='''<h2>数据与复现</h2><p>行情来自已连接 Alpaca 的 SIP 日线与交易日历：2748条日线，2016-01-04至2026-12-07，交易日无缺失、无重复，OHLC与成交量检查通过。历史期权报价REST探测返回401；当前连接工具提供最新期权链，未提供历史链入口。</p>
<p><a href="https://docs.alpaca.markets/us/docs/historical-option-data">Alpaca历史期权数据说明</a>区分OPRA真实报价与indicative衍生报价；本研究没有将indicative或模型报价称为历史真实报价。</p>
<p>复现：<code>python research/qqq_compare_20261208/backtest.py</code>，然后 <code>python research/qqq_compare_20261208/render.py</code>。回测使用标准库；制图另需matplotlib。输入、逐笔记录、权益曲线、年度汇总、数据哈希均保存在同目录。</p>
<footer>本报告不启用任何策略、不访问券商账户、不提交订单。项目云端代码位于 <a href="https://github.com/yihuaH/Claudeaqos/tree/codex/qqq-v2-offline/research/qqq_compare_20261208">GitHub研究目录</a>；开发PR尚未合并生产。</footer></main></html>'''
    (HERE/'report.html').write_text(report,encoding='utf-8')
    lines=['QQQ 原策略与 V2 回测研究 — 2026-12-08','收益为模型估算，不是真实期权历史回测。',
           '区间2017-01-03至2026-12-07；统一初始资金$10,000。',
           '请打开 report.html，或直接查看 comparison.png；逐笔与汇总数据见 results/。','',
           '止盈参数扩展：tp_sweep/report.html（10%—50%，84组模型情景）。','',
           '基准模型：']
    lines += [f'{r[0]}：期末权益{r[1]}，累计收益{r[2]}，年化{r[3]}，最大回撤{r[4]}。' for r in main_rows]
    lines += ['',f'真实日线触发次数：原策略{totals["original"]}次；V2 {totals["v2"]}个新档位。','',interpretation,'',
              '复现（无需券商凭据）：',
              'python research/qqq_compare_20261208/backtest.py',
              'python research/qqq_compare_20261208/audit.py',
              'pip install -r research/qqq_compare_20261208/requirements.txt',
              'python research/qqq_compare_20261208/render.py','',
              '冻结的原策略配置见 data/strategy_original.json；V2参数由同目录回测代码调用研究适配器生成。',
              '原引擎版本：a582c24；新研究代码随本次Git提交冻结。','',
              '关键假设与局限：']+bullets
    (HERE/'README.txt').write_text('\n'.join(lines),encoding='utf-8')
    print('Rendered report.html and comparison.png')


if __name__=='__main__': main()
