"""Compare V2 cash reservation against no reservation using synthetic option quotes."""
import copy
from collections import Counter
from unittest.mock import patch

import backtest as bt
import tp_sweep as tp


def replay(balance, mode, reserve):
    engine_signal = bt.cmd_signal
    counts = Counter()

    def plan(args, entry_override=None):
        if not entry_override or not entry_override[0]:
            return engine_signal(args, entry_override)
        engine_signal(args, entry_override)
        baseline = bt.engine.load_json(args.out)
        counts['funding_skips'] += sum(
            item['reason'].startswith('insufficient_buying_power')
            for item in baseline['skips'])
        if reserve and not baseline.get('halted'):
            # Estimate a full future ladder with today's quotes and fees.
            probe = copy.copy(args)
            probe.cash = probe.buying_power = 1e9
            probe.reserved_usd = 0
            engine_signal(probe, entry_override)
            candidates = bt.engine.load_json(args.out)['buys']
            # A full ladder cannot be priced when a tenor has no eligible quote.
            # In that case retain the budget implied by the available tenors.
            counts['incomplete_reserve_quotes'] += len(candidates) < 3
            args.reserved_usd += sum(
                max(order['total_cost_usd'], 100 * order['limit_price'] * order['contracts'])
                + bt.FEE * order['contracts'] for order in candidates)
            engine_signal(args, entry_override)
            actual = bt.engine.load_json(args.out)
            counts['intentionally_skipped'] += len(baseline['buys']) - len(actual['buys'])
        return 0

    bt.INITIAL = balance
    with patch.object(bt, 'cmd_signal', plan):
        result = bt.simulate(tp._BARS, tp._OBS, 'v2', take_profit_pct=30, tp_fill_mode=mode,
                             fast_io=True, stop_on_unsupported_path=True)
    summary = result['summary']
    assert summary['end'] == '2026-12-07' and not summary['halted_date']
    assert all(row['cash'] >= -1e-6 for row in result['equity'])
    assert counts['funding_skips'] + counts['intentionally_skipped'] == summary['skips'].get('insufficient_buying_power', 0)
    return dict(balance=balance, mode=mode, reserve=reserve,
                bought=summary['bought_contracts'], funding_skips=counts['funding_skips'],
                intentionally_skipped=counts['intentionally_skipped'],
                incomplete_reserve_quotes=counts['incomplete_reserve_quotes'],
                ending_equity=round(summary['ending_equity'], 2),
                max_drawdown_pct=round(summary['max_drawdown_pct'], 2))


def main():
    tp.initialize()
    initial = bt.INITIAL
    rows = []
    try:
        for balance in (2500, 5000, 10000):
            for mode in ('observed_bid', 'target_cap'):
                for reserve in (False, True):
                    row = replay(balance, mode, reserve)
                    rows.append(row)
                    print(row, flush=True)
    finally:
        bt.INITIAL = initial
    bt.csv_out(tp.OUT / 'cash_reserve_comparison.csv', rows)


if __name__ == '__main__':
    main()
