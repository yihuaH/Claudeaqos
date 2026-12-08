"""Measure cash available before new entries in the saved V2 model runs."""
import csv
import statistics
from collections import defaultdict

import backtest as bt
import tp_sweep as tp


def main():
    with (bt.HERE / 'results/signals.csv').open(encoding='utf-8-sig') as stream:
        signals = {row['date']: int(row['v2_events']) for row in csv.DictReader(stream)
                   if int(row['v2_events'])}
    summaries, observations = [], []
    for target in (20, 30, 50):
        for scenario, mode in [(name, 'observed_bid') for name in tp.SCENARIOS] + [('base', 'target_cap')]:
            case = ('v2', target, scenario, mode)
            run = tp.read_result(tp.OUT / 'runs' / (tp.key(case) + '.json.gz'))
            stats = run['summary']
            assert stats['model_status'] == 'complete_model_scenario'
            buys = defaultdict(int)
            premium_and_fees = defaultdict(float)
            for fill in run['fills']:
                if fill['side'] == 'buy':
                    buys[fill['date']] += fill['qty']
                    premium_and_fees[fill['date']] += fill['price'] * fill['qty'] * 100 + fill['fee']
            rows = []
            previous = dict(cash=bt.INITIAL, equity=bt.INITIAL, contracts=0)
            for day in run['equity']:
                if day['date'] in signals:
                    # The simulator excludes same-day sale proceeds from entry budget.
                    rows.append(dict(target=target, scenario=scenario, mode=mode, date=day['date'],
                        new_tiers=signals[day['date']], cash_before=previous['cash'],
                        cash_pct_prior_equity=100 * previous['cash'] / previous['equity'],
                        carried_contracts=previous['contracts'], bought=buys[day['date']],
                        buy_spend=premium_and_fees[day['date']]))
                    assert premium_and_fees[day['date']] <= previous['cash'] + .001
                previous = day
            assert sum(row['new_tiers'] for row in rows) == stats['signal_events']
            assert sum(row['bought'] for row in rows) == stats['bought_contracts']
            summary = dict(target=target, scenario=scenario, mode=mode, signal_days=len(rows),
                days_with_carried_positions=sum(row['carried_contracts'] > 0 for row in rows),
                median_cash_before=round(statistics.median(row['cash_before'] for row in rows), 2),
                median_cash_pct=round(statistics.median(row['cash_pct_prior_equity'] for row in rows), 2),
                minimum_cash_pct=round(min(row['cash_pct_prior_equity'] for row in rows), 2),
                bought_contracts=stats['bought_contracts'],
                insufficient_cash_skips=sum(stats['skips'].get(k, 0) for k in
                    ('insufficient_buying_power', 'fee_or_cash_shortfall')),
                other_skips=sum(v for k, v in stats['skips'].items() if k not in
                    ('insufficient_buying_power', 'fee_or_cash_shortfall')))
            summaries.append(summary)
            observations.extend(rows)
            print(summary)
    bt.csv_out(tp.OUT / 'cash_summary.csv', summaries)
    bt.csv_out(tp.OUT / 'cash_signal_days.csv', observations)


if __name__ == '__main__':
    main()
