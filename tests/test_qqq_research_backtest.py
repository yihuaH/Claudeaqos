"""Mechanical checks only; passing tests do not validate model option prices."""
import importlib.util
import math
import pathlib
import unittest
from datetime import date, timedelta
from unittest.mock import patch

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'research/qqq_compare_20261208/backtest.py'
spec = importlib.util.spec_from_file_location('qqq_research', SOURCE)
bt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bt)


class ResearchTests(unittest.TestCase):
    def fixture(self, prices):
        return [dict(date=(date(2016,1,1)+timedelta(days=i)).isoformat(),
                     close=p,open=p,high=max(100,p),low=min(100,p),volume=100)
                for i,p in enumerate(prices)]

    def test_model_delta_matches_price_derivative_and_bounds(self):
        for spot in (80,100,130):
            price,delta=bt.option(spot,100,180,.25)
            derivative=(bt.option(spot+.001,100,180,.25)[0]-bt.option(spot-.001,100,180,.25)[0])/.002
            self.assertAlmostEqual(derivative,delta,places=6)
            self.assertGreaterEqual(price,max(0,spot*math.exp(-bt.DIVIDEND*180/365)-100*math.exp(-bt.RATE*180/365)))
            self.assertLessEqual(price,spot)

    def test_initial_drawdown_is_not_backfilled(self):
        bars=self.fixture([100]*200+[94,92,98,92])
        rows=bt.signals(bars,bars[200]['date'])
        self.assertEqual([r['v2_events'] for r in rows],[0,1,0,0])

    def test_model_is_causal_and_cash_constrained(self):
        bars=self.fixture([100]*200+[98,96,94]+[95+i*.15 for i in range(24)])
        start=bars[200]['date']
        rows=bt.signals(bars,start)
        short=bt.simulate(bars[:212],rows,'v2',start=start)
        longer=bt.simulate(bars,rows,'v2',start=start)
        self.assertEqual(short['equity'],longer['equity'][:12])
        self.assertTrue(longer['fills'])
        self.assertTrue(all(r['cash']>=0 for r in longer['equity']))
        self.assertLessEqual(longer['summary']['max_contracts'],15)

    def test_take_profit_cap_removes_overshoot_without_changing_entry(self):
        bars=self.fixture([100]*200+[96,104]+[104]*5)
        start=bars[200]['date']
        rows=bt.signals(bars,start)
        observed=bt.simulate(bars,rows,'original',start=start,take_profit_pct=20)
        capped=bt.simulate(bars,rows,'original',start=start,take_profit_pct=20,tp_fill_mode='target_cap')
        observed_buys=[f for f in observed['fills'] if f['side']=='buy']
        capped_buys=[f for f in capped['fills'] if f['side']=='buy']
        self.assertTrue(observed_buys)
        self.assertEqual(observed_buys,capped_buys)
        take_profits=[r for r in capped['round_trips'] if r['reason']=='take_profit']
        self.assertTrue(take_profits)
        self.assertTrue(all(r['pnl_pct']<=20.01 for r in take_profits))
        self.assertLess(capped['summary']['ending_equity'],observed['summary']['ending_equity'])

    def test_take_profit_override_and_mode_validate(self):
        bars=self.fixture([100]*205)
        for value in (0,-1,float('nan'),float('inf')):
            with self.assertRaises(ValueError): bt.simulate(bars,[],'v2',take_profit_pct=value)
        with self.assertRaises(ValueError): bt.simulate(bars,[],'v2',tp_fill_mode='unknown')

    def test_fast_io_matches_copying_bridge_across_targets_and_fill_modes(self):
        bars=self.fixture([100]*200+[96,104,98,96]+[97+i*.2 for i in range(22)])
        start=bars[200]['date']
        rows=bt.signals(bars,start)
        for target in (10,20,50):
            for mode in ('observed_bid','target_cap'):
                normal=bt.simulate(bars,rows,'original',start=start,take_profit_pct=target,tp_fill_mode=mode)
                fast=bt.simulate(bars,rows,'original',start=start,take_profit_pct=target,tp_fill_mode=mode,fast_io=True)
                self.assertEqual(normal,fast)

    def test_halted_inventory_stops_before_post_expiry_valuation(self):
        bars=self.fixture([100]*200+[96]*140)
        start=bars[200]['date']
        rows=bt.signals(bars,start)
        real_signal=bt.cmd_signal
        def halted_after_entry(args,entry_override=None):
            if args.date>start:
                bt.engine._emit(dict(halted=True,sells=[],buys=[],skips=[]),args.out)
                return 0
            return real_signal(args,entry_override=entry_override)
        with patch.object(bt,'cmd_signal',new=halted_after_entry):
            result=bt.simulate(bars,rows,'original',start=start,fast_io=True,stop_on_unsupported_path=True)
        self.assertTrue(result['fills'])
        first_expiry=min(bt.engine.parse_occ(f['occ'])['expiry'] for f in result['fills'] if f['side']=='buy')
        self.assertEqual(result['summary']['unsupported_reason'],'unmodeled_expiration_with_open_inventory')
        self.assertLessEqual(result['summary']['end'],first_expiry)
        self.assertGreater(result['summary']['unsupported_stop_date'],first_expiry)


if __name__=='__main__':
    unittest.main()
