"""Reproducible RESEARCH ONLY comparison; NEVER imports a broker executor.

Underlying OHLCV is observed. All option chains, Greeks, quotes and fills are
synthetic Black-Scholes scenarios, NOT historical options or actual executions.
Run from anywhere: python <this file> [--signals-only].
"""
import argparse
import contextlib
import copy
import csv
import hashlib
import io
import json
import math
import pathlib
import statistics
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
from statistics import NormalDist
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from qqq_drawdown_v2 import observe, research_config
from qqq_leap import cmd_signal, cmd_apply
import qqq_leap as engine

START = '2017-01-03'
INITIAL = 10000.0
RATE, DIVIDEND = .04, .005  # assumed constants, not observed historical curves
FEE = .65  # assumed per-contract per-side friction, not a broker fee quote


def write_json(path, obj, compact=False):
    pathlib.Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=None if compact else 2,
                                          allow_nan=False), encoding='utf-8')


def read_json(path):
    return json.loads(pathlib.Path(path).read_text(encoding='utf-8'))


def csv_out(path, rows):
    if not rows:
        return
    with open(path, 'w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def load_data():
    raw = read_json(HERE / 'data/alpaca_qqq_daily.json')
    bars = [dict(b, date=b['timestamp'][:10]) for b in raw['bars']['QQQ']]
    dates = [b['date'] for b in bars]
    expected = [b['date'] for b in read_json(HERE / 'data/alpaca_calendar.json')['calendar']]
    assert dates == sorted(set(dates)) == expected, 'calendar gap or duplicate'
    assert all(0 < b['low'] <= min(b['open'], b['close']) <= max(b['open'], b['close']) <= b['high']
               and b['volume'] > 0 for b in bars), 'invalid OHLCV'
    return bars


def signals(bars, start=START):
    """Use actual V2 observe() with close observations and completed high bars."""
    results = []
    calendar={r['date']:r['close'] for r in read_json(HERE/'data/alpaca_calendar.json')['calendar']}
    with tempfile.TemporaryDirectory() as folder:
        db = str(pathlib.Path(folder) / 'signals.sqlite')
        for i, b in enumerate(bars):
            if b['date'] < start:
                continue
            history = [dict(date=x['date'], high=x['high'], volume=x['volume'],
                            interpolated=False, session='reg') for x in bars[i-20:i]]
            closing=datetime.fromisoformat(calendar.get(b['date'],b['date']+'T16:00:00')).replace(tzinfo=ZoneInfo('America/New_York'))
            state = observe(db, history, closing.isoformat(), b['close'],
                            'Alpaca SIP daily OHLCV; daily-close observation', session_high=b['high'])
            old = int(Decimal(str(b['close'])) <= Decimal(str(bars[i-1]['close'])) * Decimal('.98'))
            results.append(dict(date=b['date'], original_events=old,
                v2_events=len(state['new_events']),
                v2_tiers=';'.join(str(x['tier']) for x in state['new_events']),
                cycle=state['state']['cycle'], reference=state['state']['reference'],
                close=b['close'], drawdown_pct=(1-b['close']/state['state']['reference'])*100))
    return results


def option(spot, strike, days, sigma):
    if days <= 0:
        return max(spot-strike, 0.0), float(spot > strike)
    t = days/365
    v = sigma*math.sqrt(t)
    d1 = (math.log(spot/strike)+(RATE-DIVIDEND+.5*sigma*sigma)*t)/v
    nd = lambda x: .5*(1+math.erf(x/math.sqrt(2)))
    return (max(0.0, spot*math.exp(-DIVIDEND*t)*nd(d1)-strike*math.exp(-RATE*t)*nd(d1-v)),
            math.exp(-DIVIDEND*t)*nd(d1))


def monthly_expiries(day):
    for offset in range(2, 15):
        m0 = day.year*12+day.month-1+offset
        year, month = divmod(m0, 12)
        first = date(year, month+1, 1)
        yield first + timedelta(days=(4-first.weekday()) % 7+14)


def make_chain(spot, day, sigma, positions, spread_scale, candidates=True):
    """Hypothetical monthly contracts; historical listing/strikes unverified."""
    contracts = {}
    for expiry in (monthly_expiries(day) if candidates else []):
        days = (expiry-day).days
        if not 60 <= days <= 400:
            continue
        t = days/365
        # Include every $5 strike in/bordering the union of both delta bands.
        ks = [spot*math.exp((RATE-DIVIDEND+.5*sigma*sigma)*t
                           - NormalDist().inv_cdf(delta*math.exp(DIVIDEND*t))*sigma*math.sqrt(t))
              for delta in (.24, .41)]
        for k in range(max(5, int(min(ks)//5)*5-5), int(max(ks)//5)*5+11, 5):
            occ = f'QQQ{expiry:%y%m%d}C{k*1000:08d}'
            contracts[occ] = (expiry, float(k))
    for occ, pos in positions.items():
        contracts[occ] = (date.fromisoformat(pos['expiry']), float(pos['strike']))
    chain = {}
    for occ, (expiry, strike) in contracts.items():
        days = (expiry-day).days
        mid, delta = option(spot, strike, days, sigma)
        half = (.034 if days >= 250 else .009)*spread_scale
        chain[occ] = dict(bid=round(mid*(1-half), 4), ask=round(mid*(1+half), 4), delta=delta)
    return chain


def volatility(bars, multiplier):
    closes = [b['close'] for b in bars]
    ret = [0.0]+[math.log(closes[i]/closes[i-1]) for i in range(1,len(closes))]
    return [None if i < 60 else max(.08, min(1.20, multiplier*.5*(
        statistics.stdev(ret[i-19:i+1])+statistics.stdev(ret[i-59:i+1]))*math.sqrt(252)))
        for i in range(len(bars))]


def simulate(bars, observations, strategy, iv_multiplier=1.2, spread_scale=1.0, start=START,
             take_profit_pct=None, tp_fill_mode='observed_bid', fast_io=False,
             stop_on_unsupported_path=False):
    snapshot = HERE / 'data/strategy_original.json'
    cfg = read_json(snapshot if snapshot.exists() else ROOT / 'strategy/qqq_leap.json')
    if strategy == 'v2':
        cfg = research_config(cfg)
    if take_profit_pct is not None:
        if not math.isfinite(take_profit_pct) or take_profit_pct <= 0:
            raise ValueError('finite positive take-profit percentage required')
        cfg['exit']['take_profit_mult'] = 1+take_profit_pct/100
    if tp_fill_mode not in ('observed_bid','target_cap'):
        raise ValueError('unsupported take-profit fill mode')
    cfg.update(enabled=True, paper_only=True)
    obs = {r['date']: r for r in observations}
    vols = volatility(bars, iv_multiplier)
    cash, total_fees = INITIAL, 0.0
    equity, fills_log, skips, roundtrips = [], [], Counter(), []
    ledger = dict(positions={}, trades=[], round_trips=[])
    events_total, accepted, max_contracts, halted_date = 0, 0, 0, None
    unsupported_reason=unsupported_stop_date=None
    with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()), contextlib.ExitStack() as stack:
        temp = pathlib.Path(folder)
        # In-memory IO bridge keeps original engine selection/exit/apply code.
        # Default reads copy. fast_io shares immutable market inputs/outputs;
        # apply still receives a ledger copy and each saved ledger is copied.
        # A real placeholder is needed for cmd_apply's ledger-existence check.
        (temp/'ledger').write_text('{}',encoding='utf-8')
        memory={}
        applying=False
        def store(path,value):
            memory[str(path)]=copy.deepcopy(value) if not fast_io or path_name(path)=='ledger' else value
        def load(path):
            value=memory[str(path)]
            return copy.deepcopy(value) if not fast_io or (applying and path_name(path)=='ledger') else value
        def path_name(path): return pathlib.Path(path).name
        def series(paths,underlying):
            return [(x['begins_at'],x['close_price']) for x in load(paths[0])['data']['results'][0]['bars']]
        stack.enter_context(patch.object(engine,'load_json',new=load))
        stack.enter_context(patch.object(engine,'save_json',new=store))
        stack.enter_context(patch.object(engine,'_series',new=series))
        stack.enter_context(patch.object(engine,'parse_quotes',new=load))
        stack.enter_context(patch.object(engine,'_emit',new=lambda obj,path:store(path,obj)))
        for name, val in [('config',cfg), ('ledger',ledger)]:
            store(temp/name, val)
        for i,b in enumerate(bars):
            if b['date'] < start:
                continue
            if stop_on_unsupported_path and any(p['expiry']<b['date'] for p in ledger['positions'].values()):
                unsupported_reason='unmodeled_expiration_with_open_inventory'
                unsupported_stop_date=b['date']
                break  # never value expired options using later underlying prices
            today = date.fromisoformat(b['date'])
            events = obs[b['date']]['original_events' if strategy=='original' else 'v2_events']
            chain = make_chain(b['close'], today, vols[i], ledger['positions'], spread_scale, bool(events))
            cash_before = cash
            nav = cash+sum(p['contracts']*chain[o]['bid']*100 for o,p in ledger['positions'].items())
            history = {'data':{'results':[{'symbol':'QQQ','bars':[
                dict(begins_at=x['date'], close_price=x['close'], session='reg') for x in bars[max(0,i-260):i]]}]}}
            for name,val in [('hist',history), ('quote',{'QQQ':b['close']}), ('chain',chain)]:
                store(temp/name, val)
            args = SimpleNamespace(config=str(temp/'config'),ledger=str(temp/'ledger'),
                historicals=[str(temp/'hist')], quotes=str(temp/'quote'), chain=str(temp/'chain'),
                date=b['date'], portfolio_value=max(nav,.01), buying_power=max(0,cash_before),
                cash=max(0,cash_before), reserved_usd=0, out=str(temp/'orders'))
            events_total += events
            # Exit decision first, entry decisions after. Same-day sell proceeds
            # are excluded from entry budget, just as a pre-fill cash snapshot is.
            cmd_signal(args, entry_override=(False,['research_exit_pass']))
            orders = load(temp/'orders')
            if orders.get('halted'):
                ledger['halted'] = True
                halted_date = halted_date or b['date']
                store(temp/'ledger',ledger)
            else:
                def apply(orders_to_fill, context, side):
                    nonlocal cash, cash_before, total_fees, ledger, accepted, applying, unsupported_reason, unsupported_stop_date
                    fs = []
                    for index,o in enumerate(orders_to_fill):
                        price = chain[o['occ']]['ask' if side=='buy' else 'bid']
                        if side=='sell' and o.get('reason')=='take_profit' and tp_fill_mode=='target_cap':
                            cap=math.floor(o['entry_fill_price']*cfg['exit']['take_profit_mult']*10000+1e-9)/10000
                            price = min(price, cap)
                        quantity = o['contracts']
                        if price <= 0:
                            skips['zero_model_quote'] += 1
                            if stop_on_unsupported_path and side=='sell':
                                unsupported_reason='unmodeled_zero_bid_exit'
                                unsupported_stop_date=b['date']
                            continue
                        cost, fee = price*100*quantity, FEE*quantity
                        if side=='buy' and cost+fee > cash+1e-8:
                            skips['fee_or_cash_shortfall'] += 1
                            continue
                        if side=='buy':
                            cash -= cost+fee
                            cash_before -= cost+fee
                            accepted += quantity
                        else:
                            cash += cost-fee
                        total_fees += fee
                        fill = dict(symbol=o['occ'],side=side,qty=quantity,price=price,
                                    execution_id=f'research:{strategy}:{b["date"]}:{side}:{len(fills_log)}')
                        fs.append(fill)
                        fills_log.append(dict(date=b['date'], side=side, occ=o['occ'], qty=quantity,
                            price=price, fee=fee, reason=o.get('reason','entry'), rung=o.get('rung',''),
                            cash_after=cash))
                    if fs:
                        store(temp/'fills',{'fills':fs})
                        store(temp/'context',context)
                        applying=True
                        try:
                            cmd_apply(SimpleNamespace(ledger=str(temp/'ledger'), fills=str(temp/'fills'),
                                context=str(temp/'context'),config=str(temp/'config'),date=b['date']))
                        finally:
                            applying=False
                        ledger = load(temp/'ledger')
                apply(orders['sells'], orders, 'sell')
                for event_index in range(events):
                    # Fee reserve avoids ordering against premium-only cash.
                    args.cash = args.buying_power = max(0, min(cash,cash_before))
                    args.reserved_usd = 3*FEE
                    cmd_signal(args, entry_override=(True,['research_event']))
                    orders = load(temp/'orders')
                    for item in orders.get('skips',[]):
                        if item.get('stage')=='entry':
                            skips[item['reason'].split('(')[0]] += 1
                    apply(orders['buys'], orders, 'buy')
            nav = cash+sum(p['contracts']*chain[o]['bid']*100 for o,p in ledger['positions'].items())
            assert cash >= -1e-6, 'borrowed funds'
            max_contracts = max(max_contracts,sum(p['contracts'] for p in ledger['positions'].values()))
            equity.append(dict(date=b['date'],equity=nav,cash=cash,
                contracts=sum(p['contracts'] for p in ledger['positions'].values()),
                exposure_pct=(nav-cash)/nav*100 if nav>0 else 0))
            if stop_on_unsupported_path and unsupported_reason:
                break
    roundtrips = ledger['round_trips']
    peak, mdd = INITIAL, 0.0
    for row in equity:
        peak = max(peak,row['equity'])
        row['drawdown_pct'] = (row['equity']/peak-1)*100
        mdd = min(mdd,row['drawdown_pct'])
    days = (date.fromisoformat(equity[-1]['date'])-date.fromisoformat(equity[0]['date'])).days
    ending = equity[-1]['equity']
    realized = sum(r['pnl_usd'] for r in roundtrips)
    pnl = ending-INITIAL
    assert abs(pnl-(realized+sum((chain[o]['bid']-p['entry_fill_price'])*p['contracts']*100
                               for o,p in ledger['positions'].items())-total_fees)) < .1
    closed_contracts = sum(r['contracts'] for r in roundtrips)
    wins = sum(r['contracts'] for r in roundtrips if r['pnl_usd'] > 0)
    annual = []
    prior = INITIAL
    groups = defaultdict(list)
    for row in equity: groups[row['date'][:4]].append(row)
    for year,rows in groups.items():
        annual.append(dict(year=year,return_pct=(rows[-1]['equity']/prior-1)*100,
                           end_equity=rows[-1]['equity']))
        prior = rows[-1]['equity']
    summary = dict(strategy=strategy,iv_multiplier=iv_multiplier,spread_scale=spread_scale,
        take_profit_pct=round((cfg['exit']['take_profit_mult']-1)*100,8),tp_fill_mode=tp_fill_mode,
        start=equity[0]['date'],end=equity[-1]['date'],initial=INITIAL,ending_equity=ending,
        total_return_pct=(ending/INITIAL-1)*100,cagr_pct=((ending/INITIAL)**(365.25/days)-1)*100,
        max_drawdown_pct=mdd,signal_events=events_total,bought_contracts=accepted,
        closed_contracts=closed_contracts,round_trips=len(roundtrips),
        closed_contract_win_pct=wins/closed_contracts*100 if closed_contracts else None,
        max_contracts=max_contracts,total_fees=total_fees,halted_date=halted_date,
        open_contracts=equity[-1]['contracts'],skips=dict(skips),
        unsupported_reason=unsupported_reason,unsupported_stop_date=unsupported_stop_date,
        exit_counts=dict(Counter(r['reason'] for r in roundtrips)),
        realized_gross=realized,unrealized_gross=pnl-realized+total_fees)
    return dict(summary=summary,equity=equity,fills=fills_log,round_trips=roundtrips,annual=annual)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--signals-only',action='store_true')
    args=parser.parse_args()
    bars=load_data()
    rows=signals(bars)
    (HERE/'results').mkdir(exist_ok=True)
    csv_out(HERE/'results/signals.csv',rows)
    per_year=[]
    for year in sorted({r['date'][:4] for r in rows}):
        group=[r for r in rows if r['date'].startswith(year)]
        per_year.append(dict(year=year,trading_days=len(group),
            original_events=sum(r['original_events'] for r in group),
            v2_events=sum(r['v2_events'] for r in group),
            v2_signal_days=sum(r['v2_events']>0 for r in group)))
    csv_out(HERE/'results/signals_by_year.csv',per_year)
    write_json(HERE/'results/data_checks.json',dict(rows=len(bars),start=bars[0]['date'],end=bars[-1]['date'],
        missing_sessions=0,duplicate_dates=0,invalid_ohlcv=0,
        hash_encoding='UTF-8 normalized to LF line endings',
        files={p.name:hashlib.sha256(p.read_bytes().replace(b'\r\n',b'\n')).hexdigest() for p in (HERE/'data').glob('*.json')},
        provenance='Connected Alpaca get_stock_bars SIP and get_calendar; unverified corporate-action adjustment metadata'))
    print('Observed daily signals:',json.dumps(per_year))
    if args.signals_only:
        return
    results=[]
    scenarios=[('base',1.2,1.0),('iv_low',1.0,1.0),('iv_high',1.5,1.0),('spread_tight',1.2,.5),('spread_wide',1.2,1.4)]
    for scenario,mult,spread in scenarios:
        for strategy in ['original','v2']:
            result=simulate(bars,rows,strategy,mult,spread)
            result['summary']['scenario']=scenario
            tag=scenario+'_'+strategy
            write_json(HERE/f'results/{tag}.json',result,compact=True)
            csv_out(HERE/f'results/{tag}_equity.csv',result['equity'])
            csv_out(HERE/f'results/{tag}_fills.csv',result['fills'])
            results.append(result['summary'])
            print(json.dumps(result['summary']),flush=True)
    write_json(HERE/'results/summary.json',results)
    csv_out(HERE/'results/summary.csv',[{**r,'skips':json.dumps(r['skips']),'exit_counts':json.dumps(r['exit_counts'])} for r in results])


if __name__=='__main__':
    main()
