import copy
import json
import pathlib
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from qqq_drawdown_v2 import observe, research_config
from qqq_leap import _pick, _time_stop_limit
from qqq_v2_shadow import evaluate


class DrawdownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(pathlib.Path(self.tmp.name) / 'research.sqlite')
        self.bars = [dict(date=f'2026-11-{d:02}', high=100, volume=100,
                          interpolated=False, session='reg') for d in range(1, 21)]
        # Synthetic fixtures verify mechanics only; not historical market data.

    def run_at(self, price, minute=0, **kw):
        return observe(self.db, kw.pop('bars', self.bars), f'2026-12-08T10:{minute:02}:00-05:00',
                       price, 'synthetic-test', **kw)

    def test_initialization_no_backfill(self):
        r = self.run_at(93)
        self.assertEqual(r['state']['tier'], 3)
        self.assertEqual(r['new_events'], [])

    def test_exact_boundary(self):
        self.run_at(100)
        self.assertEqual([e['tier'] for e in self.run_at(98, 1)['new_events']], [1])

    def test_gap_all_tiers(self):
        self.run_at(100)
        self.assertEqual([e['tier'] for e in self.run_at(91, 1)['new_events']], [1, 2, 3, 4])

    def test_rebound_no_rearm(self):
        self.run_at(100)
        self.run_at(94, 1)
        self.run_at(99, 2)
        self.assertFalse(self.run_at(94, 3)['new_events'])

    def test_high_never_rolls_down(self):
        self.run_at(100)
        bars = [dict(b, high=90) for b in self.bars]
        self.assertEqual(self.run_at(90, 1, bars=bars)['state']['reference'], 100)

    def test_new_high_new_cycle(self):
        self.run_at(94)
        self.assertEqual(self.run_at(110, 1)['state']['cycle'], 2)
        self.assertEqual(len(self.run_at(107.8, 2)['new_events']), 1)

    def test_duplicate(self):
        self.run_at(100)
        self.assertTrue(self.run_at(100)['duplicate'])

    def test_conflict_rejected(self):
        self.run_at(100)
        with self.assertRaises(ValueError): self.run_at(99)

    def test_restart(self):
        self.run_at(100)
        self.run_at(98, 1)
        self.assertFalse(self.run_at(98, 2)['new_events'])

    def test_concurrency(self):
        self.run_at(100)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.run_at(96, 1), range(2)))
        self.assertEqual(sum(len(r['new_events']) for r in results), 2)

    def test_invalid_prices(self):
        for value in [0, -1, float('nan'), float('inf')]:
            with self.assertRaises(ValueError): self.run_at(value)

    def test_invalid_history(self):
        for field, value in [('interpolated', True), ('volume', 0), ('session', 'post')]:
            bars = copy.deepcopy(self.bars)
            bars[0][field] = value
            with self.assertRaises(ValueError): self.run_at(100, bars=bars)

    def test_incomplete_history(self):
        with self.assertRaises(ValueError): self.run_at(100, bars=self.bars[:19])

    def test_config_isolated_and_exit_inherited(self):
        original = json.loads((ROOT / 'strategy/qqq_leap.json').read_text(encoding='utf-8'))
        before = copy.deepcopy(original)
        cfg = research_config(original)
        self.assertEqual(original, before)
        self.assertFalse(cfg['enabled'])
        for key in ['exit', 'sizing', 'guards', 'circuit_breaker']:
            self.assertEqual(cfg[key], original[key])
        self.assertEqual(_time_stop_limit(cfg['exit'], {}), 20)

    def test_original_selector_delta_and_spread(self):
        cfg = research_config(json.loads((ROOT / 'strategy/qqq_leap.json').read_text(encoding='utf-8')))
        chain = {'QQQ270319C00100000': dict(bid=5, ask=5.1, delta=.30)}
        pick, _, _ = _pick(chain, cfg, 100, '2026-12-08', cfg['contract']['ladder'][0])
        self.assertIsNotNone(pick)
        chain['QQQ270319C00100000']['delta'] = .36
        self.assertIsNone(_pick(chain, cfg, 100, '2026-12-08', cfg['contract']['ladder'][0])[0])

    def test_shadow_integration_cash_and_three_tenors(self):
        root = pathlib.Path(self.tmp.name)
        hist = {'data': {'results': [{'symbol': 'QQQ', 'bars': [
            dict(begins_at=b['date'], close_price=100, session='reg') for b in self.bars]}]}}
        chain = {occ: dict(bid=5, ask=5.1, delta=.3) for occ in [
            'QQQ270319C00100000', 'QQQ270618C00100000', 'QQQ271217C00100000']}
        for name, obj in [('hist', hist), ('quote', {'QQQ': 96}), ('chain', chain),
                          ('ledger', {'positions': {}, 'round_trips': []})]:
            (root / name).write_text(json.dumps(obj))
        args = SimpleNamespace(config=str(ROOT / 'strategy/qqq_leap.json'),
            historicals=[str(root / 'hist')], quotes=str(root / 'quote'),
            chain=str(root / 'chain'), ledger=str(root / 'ledger'), date='2026-12-08',
            portfolio_value=10000, buying_power=10000, cash=1600, reserved_usd=0)
        result = evaluate(args, {'tier': 1})
        self.assertFalse(result['execution_allowed'])
        self.assertEqual(len(result['candidates']['buys']), 3)
        args.cash = 600
        self.assertEqual(len(evaluate(args, {'tier': 1})['candidates']['buys']), 1)
        self.assertFalse(evaluate(args)['candidates']['buys'])
        self.assertEqual(json.loads((root / 'ledger').read_text()),
                         {'positions': {}, 'round_trips': []})
        for expiry, entry_date, bid, reason in [
            ('2027-03-19', '2026-12-07', 6.1, 'take_profit'),
            ('2027-03-19', '2026-10-01', 4, 'time_stop'),
            ('2026-12-18', '2026-12-07', 4, 'force_exit_dte')]:
            occ = 'QQQ' + expiry[2:].replace('-', '') + 'C00100000'
            ledger = {'positions': {occ: dict(contracts=1, entry_date=entry_date,
                       entry_fill_price=5)}, 'round_trips': []}
            (root / 'ledger').write_text(json.dumps(ledger))
            (root / 'chain').write_text(json.dumps({occ: dict(bid=bid, ask=bid+.1, delta=.3)}))
            result = evaluate(args)
            self.assertEqual(result['candidates']['sells'][0]['reason'], reason)
            self.assertEqual(json.loads((root / 'ledger').read_text()), ledger)
        (root / 'ledger').write_text(json.dumps({'positions': {}, 'round_trips': [{'pnl_usd': -5000}]}))
        self.assertTrue(evaluate(args, {'tier': 1})['candidates']['halted'])


if __name__ == '__main__':
    unittest.main()
