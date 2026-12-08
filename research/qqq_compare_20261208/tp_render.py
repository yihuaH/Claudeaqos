"""Render take-profit sensitivities, separating diagnostics from live evidence."""
import base64
import html
import statistics
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.ticker as mtick

import backtest as bt
from tp_sweep import TARGETS, SCENARIOS

HERE=Path(__file__).resolve().parent
OUT=HERE/'tp_sweep'
COLORS={'original':'#2864c8','v2':'#c55720'}
LABELS={'original':'原策略','v2':'V2 回撤策略'}


def valid(row): return row['model_status']=='complete_model_scenario'
def number(x,suffix=''): return '—' if x is None else f'{x:.2f}{suffix}'
def pct(x): return number(x,'%')
def table(headers,rows):
    body=''
    for row in rows:
        cls=' class="reference"' if str(row[0])=='20%' else ''
        body+='<tr'+cls+'>'+''.join('<td>'+html.escape(str(x))+'</td>' for x in row)+'</tr>'
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+body+'</tbody></table></div>'


def main():
    summaries=bt.read_json(OUT/'summary.json')
    assert len(summaries)==84
    index={(r['strategy'],r['take_profit_pct'],r['scenario'],r['tp_fill_mode']):r for r in summaries}
    def get(strategy,t,scenario='base',mode='observed_bid'): return index[(strategy,t,scenario,mode)]
    def values(strategy,metric,scenario='base',mode='observed_bid'):
        return [get(strategy,t,scenario,mode)[metric] if valid(get(strategy,t,scenario,mode)) else float('nan') for t in TARGETS]

    fig,axs=plt.subplots(2,2,figsize=(14,9),layout='constrained')
    plt.rcParams['axes.unicode_minus']=False
    for ax in axs.flat:
        for item in ax.get_xticklabels()+ax.get_yticklabels(): item.set_fontfamily('Microsoft YaHei')
    fig.suptitle('QQQ 止盈参数比较｜所有期权收益均为模型估算',fontfamily='Microsoft YaHei',fontsize=18,fontweight='bold')
    plt.rcParams['font.family']='Microsoft YaHei'
    for strategy in LABELS:
        color=COLORS[strategy]
        axs[0,0].plot(TARGETS,values(strategy,'cagr_pct'),'-o',color=color,label=LABELS[strategy]+'：日末模型bid')
        axs[0,0].plot(TARGETS,values(strategy,'cagr_pct',mode='target_cap'),'--s',color=color,label=LABELS[strategy]+'：削去止盈超额')
        axs[0,1].plot(TARGETS,[-x for x in values(strategy,'max_drawdown_pct')],'-o',color=color)
        axs[0,1].plot(TARGETS,[-x for x in values(strategy,'max_drawdown_pct',mode='target_cap')],'--s',color=color)
        lower,upper,med=[],[],[]
        for t in TARGETS:
            rs=[get(strategy,t,c) for c in SCENARIOS if valid(get(strategy,t,c))]
            xs=[r['cagr_pct'] for r in rs]
            lower.append(min(xs) if xs else float('nan'))
            upper.append(max(xs) if xs else float('nan'))
            med.append(statistics.median(xs) if xs else float('nan'))
        axs[1,0].fill_between(TARGETS,lower,upper,color=color,alpha=.13)
        axs[1,0].plot(TARGETS,med,'-o',color=color,label=LABELS[strategy])
        axs[1,1].plot(TARGETS,values(strategy,'avg_held_trading_days'),'-o',color=color)
    for ax,title,ylabel in [
        (axs[0,0],'年化收益：基准与削去超额诊断','模型年化收益'),
        (axs[0,1],'最大回撤：基准与削去超额诊断','模型最大回撤'),
        (axs[1,0],'5组情景中有效路径的年化范围与中位数','模型年化收益'),
        (axs[1,1],'基准模型：合并仓位的平均持仓计时','交易日')]:
        ax.set_title(title,fontfamily='Microsoft YaHei',loc='left',fontsize=12)
        ax.set_ylabel(ylabel,fontfamily='Microsoft YaHei')
        ax.set_xlabel('止盈目标',fontfamily='Microsoft YaHei')
        ax.set_xticks(TARGETS,[str(t)+'%' for t in TARGETS])
        ax.axvline(20,color='#4e5665',linewidth=.8,alpha=.6)
        ax.grid(axis='y',alpha=.2)
        ax.spines[['top','right']].set_visible(False)
    for ax in (axs[0,0],axs[0,1],axs[1,0]): ax.yaxis.set_major_formatter(mtick.PercentFormatter())
    axs[0,0].legend(prop={'family':'Microsoft YaHei','size':9},frameon=False)
    axs[1,0].legend(prop={'family':'Microsoft YaHei','size':10},frameon=False)
    fig.savefig(OUT/'take_profit_comparison.png',dpi=150)
    plt.close(fig)

    report='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>QQQ 止盈20%敏感性研究</title>
<style>body{font:16px/1.8 system-ui,"Microsoft YaHei",sans-serif;color:#18263a;background:#f2f5fa;margin:0}main{max-width:1160px;margin:auto;padding:36px 28px;background:white}h1{font-size:32px;line-height:1.35}h2{font-size:23px;margin-top:32px}.muted{color:#536074}.notice{border-left:5px solid #c55720;background:#fff1e2;padding:15px 20px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:10px 12px;text-align:right;border-bottom:1px solid #dce3ee}th{background:#edf2fa}th:first-child,td:first-child{text-align:left}.reference{background:#fff5d9}img{width:100%;height:auto}a{color:#245dbb}li{margin:9px 0}footer{border-top:1px solid #dce3ee;margin-top:32px;padding-top:14px}</style><main>
<p class="muted">2026-12-08｜2017-01-03至2026-12-07｜每个账户初始$10,000</p>
<h1>20%止盈是否值得保留？</h1>
<p class="notice"><strong>这是参数研究，不是实盘最优证明。</strong>84组情景使用相同真实QQQ日线与合成期权链；变化项只有止盈目标、既定IV/点差情景及单独的成交价诊断。实盘配置未修改。</p>'''
    insight=[]
    for strategy in ('v2','original'):
        base=get(strategy,20)
        eligible=[get(strategy,t) for t in TARGETS if valid(get(strategy,t))]
        capped=[get(strategy,t,mode='target_cap') for t in TARGETS if valid(get(strategy,t,mode='target_cap'))]
        if eligible:
            best=max(eligible,key=lambda r:r['cagr_pct'])
            text=f"{LABELS[strategy]}：基准模型收益最高的测试点是{best['take_profit_pct']}%（模型年化{best['cagr_pct']:.2f}%）；20%对应年化{base['cagr_pct']:.2f}%、最大回撤{abs(base['max_drawdown_pct']):.2f}%。"
            if capped:
                bestcap=max(capped,key=lambda r:r['cagr_pct'])
                text+=f"在可覆盖完整区间的削去超额诊断中，收益最高的测试点为{bestcap['take_profit_pct']}%。"
                if len(capped)<len(TARGETS): text+=f"另有{len(TARGETS)-len(capped)}组诊断在未覆盖路径前截断，不能与完整路径直接排名。"
            insight.append(text)
    report+=''.join('<p>'+html.escape(x)+'</p>' for x in insight)
    report+='<p><strong>研究判断：</strong>现有模型不支持把20%称为V2的最优参数；30%和50%可列为后续验证候选。原策略的15%与20%收益接近，较高目标并没有同样的收益—风险改善。</p>'
    report+='<p>“收益最高的测试点”只描述这组已知历史和模型。50%是本次扫描的上边界，不能据此宣称真正最优点已经找到，也没有验证更高目标。应结合回撤与真实成交数据判断，不能机械替换实盘参数。黄色行是现行20%基准。</p>'
    img=base64.b64encode((OUT/'take_profit_comparison.png').read_bytes()).decode()
    report+='<img alt="不同止盈目标的模型收益、回撤及持仓计时" src="data:image/png;base64,'+img+'">'
    for strategy in ('v2','original'):
        rows=[]
        for t in TARGETS:
            r=get(strategy,t)
            if not valid(r):
                rows.append([f'{t}%','模型路径未覆盖','—','—','—','—','—'])
            else:
                rows.append([f'{t}%',f"${r['ending_equity']:,.0f}",pct(r['cagr_pct']),pct(abs(r['max_drawdown_pct'])),
                    number(r['avg_held_trading_days']),pct(r['tp_realized_median_pct']),pct(r['time_stop_contract_share_pct'])])
        report+='<h2>'+LABELS[strategy]+'：固定基准假设</h2>'+table(
            ['止盈目标','期末模型权益','模型年化','最大回撤','平均持仓计时','止盈成交收益中位数','时间退出占平仓张数'],rows)
        report+='<p class="muted">上述账户收益已扣模型费用。止盈收益中位数按合并仓位笔数计算，可能高于目标值；持仓计时沿用首次入场时钟、按张数加权，不代表每笔加仓资金的真实持有时长。</p>'
    for strategy in ('v2','original'):
        rows=[]
        for t in TARGETS:
            rs=[get(strategy,t,c) for c in SCENARIOS if valid(get(strategy,t,c))]
            pairs=[(get(strategy,t,c),get(strategy,20,c)) for c in SCENARIOS
                   if valid(get(strategy,t,c)) and valid(get(strategy,20,c))]
            wins=sum(a['cagr_pct']>b['cagr_pct']+1e-8 for a,b in pairs)
            lowerdd=sum(a['max_drawdown_pct']>b['max_drawdown_pct']+1e-8 for a,b in pairs)
            joint=sum(a['cagr_pct']>=b['cagr_pct']-1e-8 and a['max_drawdown_pct']>=b['max_drawdown_pct']-1e-8
                      and (a['cagr_pct']>b['cagr_pct']+1e-8 or a['max_drawdown_pct']>b['max_drawdown_pct']+1e-8) for a,b in pairs)
            if rs:
                rows.append([f'{t}%',f'{len(rs)}/5',f"{min(r['cagr_pct'] for r in rs):.2f}–{max(r['cagr_pct'] for r in rs):.2f}%",
                    pct(statistics.median(r['cagr_pct'] for r in rs)),
                    f"{min(abs(r['max_drawdown_pct']) for r in rs):.2f}–{max(abs(r['max_drawdown_pct']) for r in rs):.2f}%",
                    '基准' if t==20 else f'{wins}/{len(pairs)}','基准' if t==20 else f'{lowerdd}/{len(pairs)}',
                    '基准' if t==20 else f'{joint}/{len(pairs)}'])
            else: rows.append([f'{t}%','0/5','无有效情景','—','—','—','—','—'])
        report+='<h2>'+LABELS[strategy]+'：在5组假设中是否稳定</h2>'+table(
            ['止盈目标','完整路径数','模型年化范围','年化中位数','最大回撤范围','年化高于20%','回撤小于20%','收益回撤同时改善'],rows)
    report+='<p class="muted">5组为IV系数1.0/1.2/1.5、常规/减半/放大40%点差的既定组合。这些范围是模型情景包络，不是统计置信区间；各组不是独立市场样本。</p>'
    rows=[]
    for t in TARGETS:
        vals=[]
        for strategy in ('original','v2'):
            r=get(strategy,t,mode='target_cap')
            vals.extend([pct(r['cagr_pct']),pct(abs(r['max_drawdown_pct']))] if valid(r) else ['未覆盖的模型路径','—'])
        rows.append([f'{t}%']+vals)
    report+='<h2>削去止盈超额成交收益的诊断</h2>'+table(
        ['止盈目标','原策略模型年化','原策略最大回撤','V2模型年化','V2最大回撤'],rows)
    report+='<p>这组仍在同一日末观察是否触发，只把已触发止盈的卖价限制在目标成本倍数。它不模拟盘中触及后回落，也不改变观察频率；降低回款会改变后续现金、交易与熔断，因此它既不是连续止盈回测，也不是完整账户收益的严格下界。</p>'
    rows=[]
    for t in TARGETS:
        r=get('v2',t)
        rows.append([f'{t}%',pct(r['early_return_pct']),pct(r['late_return_pct']),
                     pct(abs(r['early_max_drawdown_pct'])),pct(abs(r['late_max_drawdown_pct']))] if valid(r)
                    else [f'{t}%','模型路径未覆盖','—','—','—'])
    report+='<h2>V2 前后阶段的回顾性检查</h2>'+table(
        ['止盈目标','2017–2021累计收益','2022–2026累计收益','前段最大回撤','后段最大回撤'],rows)
    report+='<p>分段沿用完整账户的资金与持仓路径，没有在2022年重新注入$10,000；后段截至2026年12月7日。两段都是已知历史，不能称为独立样本外验证。</p>'
    bad=[r for r in summaries if not valid(r)]
    report+='<h2>会影响解释的边界</h2><ul>'
    notes=[
        '历史期权链、历史bid/ask、当时Delta与真实合约上市范围仍缺失。报价、Greeks、成交和合约池全部为合成模型；不能把本研究收益当成真实历史绩效或未来预期。',
        '只改变止盈目标；20个交易日退出、DTE≤30保护、同OCC合并成本和计时、不借贷、资金上限及熔断行为保持原规则。没有按剩余期限分别优化止盈，也没有偷偷加入价格止损。',
        '基准IV是过去20/60日实现波动率均值的1.2倍；利率4%、股息率0.5%、每张每边费用$0.65都是假设。所有情景仍共享同一个定价模型与日末成交假设。',
        '现行20%情景重新回放，要求完整日权益和逐笔成交与此前冻结结果一致；参数扫描本身仍属样本内多重比较，不提供“最优点”的统计保证。',
        '每个研究案例绑定输入、配置、引擎和回测实现的内容指纹。核对现金、持仓、费用、平均成本、收益与回撤，只能验证计算一致性，不能验证期权价格或成交可实现性。',
        f'本次共有{len(bad)}组案例遇到零报价退出或未建模的到期持仓路径；模型在该路径前停止，不用后续现货给过期期权估值。这些截断案例不参与正式参数排序。']
    report+=''.join('<li>'+html.escape(n)+'</li>' for n in notes)+'</ul>'
    if bad:
        report+=table(['策略','止盈','情景','成交诊断','熔断日','模型停止日','停止前最大回撤'],[
            [LABELS[r['strategy']],str(r['take_profit_pct'])+'%',r['scenario'],r['tp_fill_mode'],r.get('halted_date') or '—',r.get('unsupported_stop_date') or '—',pct(abs(r['max_drawdown_pct']))] for r in bad])
        report+='<p>截断情景的亏损与熔断保留在上表；由于未覆盖完整区间，不将它们的年化收益混入完整情景排名。只看有效路径的区间，会漏看这些失败路径，因此必须同时查看完整路径数和本表。</p>'
    report+='''<h2>来源与明细</h2><p><a href="summary.csv">84组汇总</a> · <a href="summary.json">完整指标</a> · <a href="audit.json">计算核对与输入指纹</a> · <a href="../report.html">原始两策略对比与模型假设</a></p>
<p>QQQ日线和交易日历来自先前保存的Alpaca SIP快照（2016-01-04至2026-12-07，2016仅预热）；原配置冻结于data/strategy_original.json。每组完整权益与成交记录保存在runs/*.json.gz，可用Python标准库解压。真实与indicative数据的区别见<a href="https://docs.alpaca.markets/us/docs/historical-option-data">Alpaca历史期权数据说明</a>。</p>
<footer>仅研究，未改实盘止盈。复现：python research/qqq_compare_20261208/tp_sweep.py --workers 3；核对：同命令加 --audit-only；制图：python research/qqq_compare_20261208/tp_render.py。<a href="https://github.com/yihuaH/Claudeaqos/tree/codex/qqq-v2-offline/research/qqq_compare_20261208/tp_sweep">GitHub云端研究目录</a>。</footer></main></html>'''
    (OUT/'report.html').write_text(report,encoding='utf-8')
    text=['QQQ 止盈敏感性研究 — 2026-12-08','所有期权收益为模型估算；未改实盘配置。']+insight+[
        '请打开 report.html 或查看 take_profit_comparison.png。',
        '标准网格：10/15/20/25/30/40/50%，两策略、五组IV/点差情景，共70组。',
        '另有14组削去日末止盈超额的诊断；并非连续监控回测或账户收益下界。',
        f'未覆盖模型路径：{len(bad)}组，不纳入参数排序。',
        '完整压缩案例保存在 runs/，汇总见summary.csv；来源和计算核对见audit.json。']
    (OUT/'README.txt').write_text('\n'.join(text),encoding='utf-8')
    print('Rendered tp_sweep/report.html and take_profit_comparison.png')


if __name__=='__main__':main()
