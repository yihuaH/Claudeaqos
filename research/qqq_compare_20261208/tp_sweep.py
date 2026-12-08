"""Research-only take-profit sensitivity; no live configuration or broker IO.

84 cases: 7 targets x 2 strategies x (5 ordinary scenarios + 1 target-cap
stress). Uses a bounded process pool, not threads: the engine's in-memory IO
bridge patches module functions and must never run concurrently in one process.
"""
import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import statistics
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path

import backtest as bt

HERE=Path(__file__).resolve().parent
OUT=HERE/'tp_sweep'
TARGETS=(10,15,20,25,30,40,50)
SCENARIOS={'base':(1.2,1.0),'iv_low':(1.0,1.0),'iv_high':(1.5,1.0),
           'spread_tight':(1.2,.5),'spread_wide':(1.2,1.4)}
_BARS=None
_OBS=None


def research_fingerprint():
    paths=[Path(bt.__file__),Path(__file__),HERE/'data/strategy_original.json',
           HERE/'data/alpaca_qqq_daily.json',HERE/'data/alpaca_calendar.json',
           HERE/'results/signals.csv',bt.ROOT/'scripts/qqq_leap.py',bt.ROOT/'scripts/qqq_drawdown_v2.py']
    parts={p.relative_to(bt.ROOT).as_posix():hashlib.sha256(p.read_bytes().replace(b'\r\n',b'\n')).hexdigest() for p in paths}
    return hashlib.sha256(json.dumps(parts,sort_keys=True).encode()).hexdigest()


def initialize():
    global _BARS,_OBS
    _BARS=bt.load_data()
    with open(HERE/'results/signals.csv',encoding='utf-8-sig') as stream:
        _OBS=[dict(r,original_events=int(r['original_events']),v2_events=int(r['v2_events'])) for r in csv.DictReader(stream)]


def key(case):
    strategy,target,scenario,mode=case
    return f'{strategy}_tp{target}_{scenario}_{mode}'


def read_result(path):
    return json.loads(gzip.decompress(Path(path).read_bytes()))


def save_result(path,value):
    path=Path(path)
    temp=path.with_suffix('.tmp')
    temp.write_bytes(gzip.compress(json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8'),mtime=0))
    os.replace(temp,path)


def period_stats(result,start,end):
    opening=10000.0
    rows=[]
    for row in result['equity']:
        if row['date']<start: opening=row['equity']
        elif row['date']<=end: rows.append(row)
    if not rows: return {}
    peak=opening
    dd=0.0
    for row in rows:
        peak=max(peak,row['equity'])
        dd=min(dd,(row['equity']/peak-1)*100)
    return dict(return_pct=(rows[-1]['equity']/opening-1)*100,max_drawdown_pct=dd)


def enrich(result,case):
    strategy,target,scenario,mode=case
    result['summary'].update(take_profit_pct=target,tp_fill_mode=mode,scenario=scenario)
    r=result['summary']
    closed=result['round_trips']
    qty=sum(x['contracts'] for x in closed)
    tp=[x for x in closed if x['reason']=='take_profit']
    net=[x['pnl_usd']-2*bt.FEE*x['contracts'] for x in closed]
    losses=-sum(x for x in net if x<0)
    r.update(avg_held_trading_days=sum(x['held_trading_days']*x['contracts'] for x in closed)/qty if qty else None,
        tp_contract_share_pct=sum(x['contracts'] for x in tp)/qty*100 if qty else None,
        tp_realized_median_pct=statistics.median(x['pnl_pct'] for x in tp) if tp else None,
        time_stop_contract_share_pct=sum(x['contracts'] for x in closed if x['reason']=='time_stop')/qty*100 if qty else None,
        net_closed_profit_factor=sum(x for x in net if x>0)/losses if losses else None)
    for label,start,end in [('early','2017-01-03','2021-12-31'),('late','2022-01-01','2026-12-07')]:
        for metric,value in period_stats(result,start,end).items(): r[label+'_'+metric]=value
    return result


def audit_result(result,case):
    """Independent cash/cost arithmetic, not validation of option model prices."""
    strategy,target,scenario,mode=case
    r=result['summary']
    assert r['strategy']==strategy and r['take_profit_pct']==target and r['tp_fill_mode']==mode
    assert (r['iv_multiplier'],r['spread_scale'])==SCENARIOS[scenario]
    cash=10000.0
    qty=defaultdict(int)
    basis=defaultdict(float)
    realized=fees=0.0
    buys=0
    for f in result['fills']:
        o,q=f['occ'],f['qty']
        cost=f['price']*100*q
        if f['side']=='buy':
            qty[o]+=q
            basis[o]+=cost
            cash-=cost+f['fee']
            buys+=q
        else:
            assert qty[o]>=q
            used=basis[o]/qty[o]*q
            realized+=cost-used
            basis[o]-=used
            qty[o]-=q
            cash+=cost-f['fee']
        fees+=f['fee']
        assert cash>=-1e-6 and abs(cash-f['cash_after'])<.0001
    assert abs(cash-result['equity'][-1]['cash'])<.0001
    assert buys==r['bought_contracts'] and sum(qty.values())==r['open_contracts']
    assert abs(fees-r['total_fees'])<.0001
    assert abs(realized-r['realized_gross'])<1.0
    assert abs(result['equity'][-1]['equity']-10000-(r['realized_gross']+r['unrealized_gross']-fees))<.1
    peak=10000.0
    dd=0.0
    for row in result['equity']:
        peak=max(peak,row['equity'])
        dd=min(dd,(row['equity']/peak-1)*100)
    assert abs(dd-r['max_drawdown_pct'])<1e-8
    if mode=='target_cap':
        assert all(x['pnl_pct']<=target+.02 for x in result['round_trips'] if x['reason']=='take_profit')
    holdings=defaultdict(int)
    byday=defaultdict(list)
    for f in result['fills']: byday[f['date']].append(f)
    expired_days=0
    for day in result['equity']:
        for f in byday[day['date']]: holdings[f['occ']]+=f['qty']*(1 if f['side']=='buy' else -1)
        if any(q>0 and bt.engine.parse_occ(occ)['expiry']<day['date'] for occ,q in holdings.items()):
            expired_days+=1
    zero_quotes=r['skips'].get('zero_model_quote',0)
    r['zero_model_quote_skips']=zero_quotes
    r['expired_inventory_days']=expired_days
    r['model_status']='complete_model_scenario' if not (expired_days or zero_quotes or r.get('unsupported_reason')) else 'unsupported_zero_quote_or_expiry_path'
    return dict(case=key(case),cash_positions_costs_fees_pnl_drawdown_checked=True,
                zero_model_quote_skips=zero_quotes,expired_inventory_days=expired_days,model_status=r['model_status'],
                unsupported_reason=r.get('unsupported_reason'),unsupported_stop_date=r.get('unsupported_stop_date'))


def run_case(case):
    strategy,target,scenario,mode=case
    mult,spread=SCENARIOS[scenario]
    result=bt.simulate(_BARS,_OBS,strategy,mult,spread,take_profit_pct=target,tp_fill_mode=mode,
                       fast_io=True,stop_on_unsupported_path=True)
    result['_research']=dict(fingerprint=research_fingerprint(),origin='fresh_replay_fast_io')
    if target==20 and mode=='observed_bid':
        old=bt.read_json(HERE/f'results/{scenario}_{strategy}.json')
        assert result['equity']==old['equity'], '20% replay changed from frozen baseline'
        assert result['fills']==old['fills'], '20% fills changed from frozen baseline'
    enrich(result,case)
    check=audit_result(result,case)
    save_result(OUT/'runs'/(key(case)+'.json.gz'),result)
    return result['summary'],check


def all_cases():
    return [(s,t,c,'observed_bid') for s in ('original','v2') for t in TARGETS for c in SCENARIOS]+[
        (s,t,'base','target_cap') for s in ('original','v2') for t in TARGETS]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers',type=int,default=3)
    parser.add_argument('--audit-only',action='store_true')
    args=parser.parse_args()
    if not 1<=args.workers<=3: parser.error('workers must be between 1 and 3')
    (OUT/'runs').mkdir(parents=True,exist_ok=True)
    summaries=[]
    checks=[]
    todo=[]
    cases=all_cases()
    for case in cases:
        path=OUT/'runs'/(key(case)+'.json.gz')
        if path.exists():
            result=read_result(path)
            if result.get('_research',{}).get('fingerprint')!=research_fingerprint():
                if args.audit_only: raise ValueError('cached case fingerprint differs: '+key(case))
                todo.append(case)
                continue
            checks.append(audit_result(result,case))
            summaries.append(result['summary'])
        elif args.audit_only:
            raise FileNotFoundError(path)
        elif case[1]==20 and case[3]=='observed_bid' and case[2]!='base':
            # Reuse eight prior observed-bid runs. Base 20% is rerun for both
            # strategies and must exactly reproduce frozen equity and fills.
            result=bt.read_json(HERE/f'results/{case[2]}_{case[0]}.json')
            reference=HERE/f'results/{case[2]}_{case[0]}.json'
            result['_research']=dict(fingerprint=research_fingerprint(),origin='frozen_20pct_baseline',
                baseline_commit='e997171',reference_sha256_utf8_lf=hashlib.sha256(reference.read_bytes().replace(b'\r\n',b'\n')).hexdigest())
            enrich(result,case)
            checks.append(audit_result(result,case))
            save_result(path,result)
            summaries.append(result['summary'])
        else:
            todo.append(case)
    print(json.dumps(dict(total=len(cases),reused=len(summaries),to_run=len(todo))),flush=True)
    if todo:
        with ProcessPoolExecutor(max_workers=args.workers,initializer=initialize) as pool:
            futures={pool.submit(run_case,c):c for c in todo}
            for future in as_completed(futures):
                result,check=future.result()
                summaries.append(result)
                checks.append(check)
                print(json.dumps(dict(done=len(summaries),case=check['case'],
                    equity=round(result['ending_equity'],2),cagr=round(result['cagr_pct'],2),
                    drawdown=round(result['max_drawdown_pct'],2))),flush=True)
    summaries.sort(key=lambda r:(r['strategy'],r['tp_fill_mode'],r['scenario'],r['take_profit_pct']))
    bt.write_json(OUT/'summary.json',summaries)
    bt.csv_out(OUT/'summary.csv',[{**r,'skips':json.dumps(r['skips']),'exit_counts':json.dumps(r['exit_counts'])} for r in summaries])
    source_paths=[Path(bt.__file__),Path(__file__),HERE/'data/strategy_original.json',
                  bt.ROOT/'scripts/qqq_leap.py',bt.ROOT/'scripts/qqq_drawdown_v2.py',HERE/'data/alpaca_qqq_daily.json']
    bt.write_json(OUT/'audit.json',dict(cases=len(checks),checks=checks,
        scope='Synthetic option model scenarios only; not actual historical option performance.',
        sha256_utf8_lf={p.relative_to(bt.ROOT).as_posix():hashlib.sha256(p.read_bytes().replace(b'\r\n',b'\n')).hexdigest() for p in source_paths}))


if __name__=='__main__':main()
