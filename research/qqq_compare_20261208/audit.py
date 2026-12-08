"""Independent arithmetic checks of saved model outputs and observed signals."""
import csv
import hashlib
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

HERE=Path(__file__).resolve().parent


def read(path): return json.loads(Path(path).read_text(encoding='utf-8'))


def main():
    bars=read(HERE/'data/alpaca_qqq_daily.json')['bars']['QQQ']
    with open(HERE/'results/signals.csv',encoding='utf-8-sig') as stream:
        signals=list(csv.DictReader(stream))
    bydate={r['date']:r for r in signals}
    reference=baseline=None
    count=0
    for i,b in enumerate(bars):
        day=b['timestamp'][:10]
        if day not in bydate: continue
        old_reference=reference
        reference=max(x['high'] for x in bars[i-20:i]+[b]) if reference is None else max(reference,b['high'])
        tier=int(((Decimal(str(reference))-Decimal(str(b['close'])))/Decimal(str(reference))*50).to_integral_value(rounding=ROUND_FLOOR))
        if baseline is None: baseline=tier
        elif reference>old_reference: baseline=0
        events=max(0,tier-baseline)
        baseline=max(tier,baseline)
        assert events==int(bydate[day]['v2_events']), (day,'V2 mismatch')
        original=int(Decimal(str(b['close']))<=Decimal(str(bars[i-1]['close']))*Decimal('.98'))
        assert original==int(bydate[day]['original_events']), (day,'original mismatch')
        count+=1
    results=[]
    summaries=read(HERE/'results/summary.json')
    for summary in summaries:
        tag=summary['scenario']+'_'+summary['strategy']
        result=read(HERE/f'results/{tag}.json')
        cash=10000.0
        qty=defaultdict(int)
        costs=defaultdict(float)
        realized_from_fills=0.0
        buys=0
        fees=0.0
        for fill in result['fills']:
            q=fill['qty']
            sign=-1 if fill['side']=='buy' else 1
            if sign<0:
                costs[fill['occ']]+=fill['price']*100*q
                buys+=q
            else:
                basis=costs[fill['occ']]/qty[fill['occ']]*q
                realized_from_fills+=fill['price']*100*q-basis
                costs[fill['occ']]-=basis
            cash+=sign*fill['price']*100*q-fill['fee']
            qty[fill['occ']]-=sign*q
            fees+=fill['fee']
            assert qty[fill['occ']]>=0,'short position'
            assert cash>=-1e-6,'borrowing'
            assert abs(cash-fill['cash_after'])<.0001,'cash mismatch'
        final=result['equity'][-1]
        assert abs(cash-final['cash'])<.0001
        assert sum(qty.values())==summary['open_contracts']
        assert buys==summary['bought_contracts']
        assert abs(fees-summary['total_fees'])<.0001
        realized=sum(r['pnl_usd'] for r in result['round_trips'])
        assert abs(realized-summary['realized_gross'])<.0001
        assert abs(realized_from_fills-realized)<1.0,'weighted cost/realized mismatch beyond rounding allowance'
        assert abs(final['equity']-10000-(realized+summary['unrealized_gross']-fees))<.1
        peak=10000
        drawdown=0
        for row in result['equity']:
            peak=max(peak,row['equity'])
            drawdown=min(drawdown,(row['equity']/peak-1)*100)
        assert abs(drawdown-summary['max_drawdown_pct'])<1e-8
        compounded=1.0
        for row in result['annual']: compounded*=1+row['return_pct']/100
        assert abs(compounded*10000-final['equity'])<.0001
        results.append(dict(run=tag,fills=len(result['fills']),cash_reconciled=True,
                            position_quantity_reconciled=True,pnl_reconciled=True,drawdown_recomputed=True))
    manifest=dict(signal_days_independently_checked=count,runs=results,
        source_code_commit='a582c24 (unchanged production engine used by this study)',
        scope='Mechanical and arithmetic validation only; does NOT validate synthetic option prices or fills.',
        hash_encoding='UTF-8 text normalized to LF line endings for Windows/Linux reproducibility',
        sha256={p.relative_to(HERE).as_posix():hashlib.sha256(p.read_bytes().replace(b'\r\n',b'\n')).hexdigest()
                for p in list((HERE/'data').glob('*.json'))+[HERE/'backtest.py',HERE/'render.py',HERE/'audit.py']})
    (HERE/'results/audit.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(manifest,ensure_ascii=True))


if __name__=='__main__':main()
