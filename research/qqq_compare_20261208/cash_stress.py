"""Replay V2 with smaller initial balances to stress the original cash gate."""
import backtest as bt
import tp_sweep as tp


def main():
    tp.initialize()
    rows = []
    original_balance = bt.INITIAL
    try:
        for balance in (2500, 5000):
            bt.INITIAL = balance
            for mode in ('observed_bid', 'target_cap'):
                for target in (20, 30, 50):
                    run = bt.simulate(tp._BARS, tp._OBS, 'v2', take_profit_pct=target,
                                      tp_fill_mode=mode, fast_io=True, stop_on_unsupported_path=True)
                    stats = run['summary']
                    assert all(day['cash'] >= -1e-6 for day in run['equity'])
                    rows.append(dict(initial_cash=balance, mode=mode, target=target,
                        end=stats['end'], halted=stats['halted_date'],
                        unsupported=stats['unsupported_reason'],
                        bought=stats['bought_contracts'],
                        cash_skips=sum(stats['skips'].get(key, 0) for key in
                                      ('insufficient_buying_power', 'fee_or_cash_shortfall')),
                        max_drawdown_pct=round(stats['max_drawdown_pct'], 2)))
                    print(rows[-1], flush=True)
    finally:
        bt.INITIAL = original_balance
    bt.csv_out(tp.OUT / 'cash_stress.csv', rows)


if __name__ == '__main__':
    main()
