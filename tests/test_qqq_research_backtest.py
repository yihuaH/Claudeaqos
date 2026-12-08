"""Mechanical checks only; passing tests do not validate model option prices."""
import importlib.util
import math
import pathlib
import unittest
from datetime import date, timedelta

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


if __name__=='__main__':
    unittest.main()
