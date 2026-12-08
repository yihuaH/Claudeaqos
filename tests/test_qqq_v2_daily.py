import contextlib
import io
import json
import pathlib
import sys
import tempfile
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from qqq_leap import cmd_apply
from qqq_v2_daily import plan, apply_reconciled
from qqq_v2_outbox import ACCOUNT, pending, claim, reconcile


class DailyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.db = str(self.root / 'shadow.sqlite')
        self.bars = [dict(date=f'2026-11-{d:02}', high=100, volume=100,
                          interpolated=False, session='reg') for d in range(1, 21)]
        self.observation = dict(bars=self.bars, timestamp='2026-12-08T10:00:00-05:00',
                                price=100, source='synthetic-test')
        hist = {'data': {'results': [{'symbol': 'QQQ', 'bars': [
            dict(begins_at=b['date'], close_price=100, session='reg') for b in self.bars]}]}}
        self.occs = ['QQQ270319C00100000', 'QQQ270618C00100000', 'QQQ271217C00100000']
        for name, value in [('hist', hist), ('quote', {'QQQ': 96}),
                            ('chain', {o: dict(bid=5, ask=5.1, delta=.3) for o in self.occs}),
                            ('ledger', {'positions': {}, 'trades': [], 'round_trips': []})]:
            self.write(name, value)
        self.args = SimpleNamespace(config=str(ROOT / 'strategy/qqq_leap.json'),
            historicals=[str(self.root / 'hist')], quotes=str(self.root / 'quote'),
            chain=str(self.root / 'chain'), ledger=str(self.root / 'ledger'),
            date='2026-12-08', portfolio_value=10000, buying_power=10000, cash=1600, reserved_usd=0)

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding='utf-8')

    def cross(self):
        return dict(self.observation, timestamp='2026-12-08T10:01:00-05:00', price=96)

    def test_multitier_reservation_and_restart(self):
        before = (self.root / 'ledger').read_bytes()
        plan(self.args, self.db, self.observation)
        result = plan(self.args, self.db, self.cross())
        self.assertEqual(len(pending(self.db)), 3)  # not six: tier 2 has no funds left
        self.assertEqual(result['reserve_usd'], 1530)
        self.assertEqual(result['place_now'], {})
        self.assertFalse(result['execution_allowed'])
        self.assertEqual(plan(self.args, self.db, self.cross()), result)
        self.assertEqual((self.root / 'ledger').read_bytes(), before)

    def test_failed_planning_recovers_persisted_signal(self):
        plan(self.args, self.db, self.observation)
        with patch('qqq_v2_daily.evaluate', side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError): plan(self.args, self.db, self.cross())
        self.assertFalse(pending(self.db))
        self.assertEqual(len(plan(self.args, self.db, self.cross())['plans']), 3)
        self.assertEqual(len(pending(self.db)), 3)

    def test_intraday_take_profit_is_rechecked_without_duplicate_exit(self):
        occ = self.occs[0]
        self.write('ledger', {'positions': {occ: dict(
            contracts=1, entry_date='2026-12-07', entry_fill_price=5)}})
        self.write('chain', {occ: dict(bid=6.49, ask=6.55, delta=.3)})
        plan(self.args, self.db, self.observation)
        self.assertFalse(pending(self.db))

        self.write('chain', {occ: dict(bid=6.50, ask=6.55, delta=.3)})
        next_observation = dict(self.observation, timestamp='2026-12-08T11:00:00-05:00')
        result = plan(self.args, self.db, next_observation)
        self.assertEqual(result['plans'][0]['intents'][0]['order']['reason'], 'take_profit')
        self.assertEqual(plan(self.args, self.db, next_observation), result)
        plan(self.args, self.db, dict(self.observation, timestamp='2026-12-08T12:00:00-05:00'))
        self.assertEqual(len(pending(self.db)), 1)

    def test_unplanned_stale_event_rejected(self):
        plan(self.args, self.db, self.observation)
        with patch('qqq_v2_daily.evaluate', side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError): plan(self.args, self.db, self.cross())
        self.args.date = '2026-12-09'
        tomorrow = dict(self.cross(), timestamp='2026-12-09T10:01:00-05:00')
        with self.assertRaises(ValueError): plan(self.args, self.db, tomorrow)
        self.assertFalse(pending(self.db))

    def apply_args(self):
        self.write('fills', {'fills': [dict(execution_id='e1', symbol=self.occs[0], side='buy', qty=1, price=5)]})
        self.write('context', {'buys': [dict(occ=self.occs[0], delta=.3, dte=101)]})
        return SimpleNamespace(ledger=str(self.root / 'ledger'), fills=str(self.root / 'fills'),
            context=str(self.root / 'context'), config=self.args.config, date=self.args.date, execution_ids=True)

    def test_fill_replay_and_concurrent_writers(self):
        a = self.apply_args()
        with contextlib.redirect_stdout(io.StringIO()), ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: cmd_apply(a), range(2)))
        led = json.loads((self.root / 'ledger').read_text(encoding='utf-8'))
        self.assertEqual(led['positions'][self.occs[0]]['contracts'], 1)
        self.assertEqual(len(led['trades']), 1)

    def test_crash_before_replace_retry(self):
        a = self.apply_args()
        before = (self.root / 'ledger').read_bytes()
        with patch('qqq_leap.os.replace', side_effect=OSError('disk failure')):
            with self.assertRaises(OSError): cmd_apply(a)
        self.assertEqual((self.root / 'ledger').read_bytes(), before)
        with contextlib.redirect_stdout(io.StringIO()): cmd_apply(a)
        self.assertEqual(len(json.loads((self.root / 'ledger').read_text(encoding='utf-8'))['trades']), 1)

    def test_conflicting_execution_keeps_ledger(self):
        a = self.apply_args()
        with contextlib.redirect_stdout(io.StringIO()): cmd_apply(a)
        before = (self.root / 'ledger').read_bytes()
        self.write('fills', {'fills': [dict(execution_id='e1', symbol=self.occs[0], side='buy', qty=1, price=6)]})
        with self.assertRaises(ValueError): cmd_apply(a)
        self.assertEqual((self.root / 'ledger').read_bytes(), before)

    def test_sell_replay_does_not_sell_twice(self):
        a = self.apply_args()
        with contextlib.redirect_stdout(io.StringIO()): cmd_apply(a)
        self.write('fills', {'fills': [dict(execution_id='e2', symbol=self.occs[0], side='sell', qty=1, price=6)]})
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_apply(a)
            cmd_apply(a)
        led = json.loads((self.root / 'ledger').read_text(encoding='utf-8'))
        self.assertFalse(led['positions'])
        self.assertEqual(len(led['round_trips']), 1)

    def test_reconciled_execution_to_ledger_replay(self):
        plan(self.args, self.db, self.observation)
        plan(self.args, self.db, self.cross())
        item = pending(self.db)[0]
        claim(self.db, item['key'])
        reconcile(self.db, item['key'], ACCOUNT, 'broker-order', 'filled',
                  [dict(execution_id='broker-fill', qty=1, price=5, date=self.args.date)])
        for _ in range(2): apply_reconciled(self.db, self.args.ledger, self.args.config)
        led = json.loads((self.root / 'ledger').read_text(encoding='utf-8'))
        self.assertEqual(len(led['trades']), 1)
        self.assertEqual(led['positions'][item['order']['occ']]['entry_dte'], item['order']['dte'])

    def test_daily_cli_shadow_and_guard(self):
        bundle = dict(ledger=self.args.ledger, historicals=self.args.historicals,
                      quotes=self.args.quotes, chain=self.args.chain, observation=self.observation)
        self.write('input.json', bundle)
        argv = [sys.executable, str(ROOT / 'scripts/daily.py'), '--date', self.args.date,
                '--portfolio-value', '10000', '--buying-power', '10000', '--cash', '1600',
                '--workdir', str(self.root / 'daily'), '--v2-shadow-input', str(self.root / 'input.json')]
        blocked = subprocess.run(argv, capture_output=True)
        self.assertNotEqual(blocked.returncode, 0)
        good = subprocess.run(argv + ['--plan-only'], capture_output=True)
        self.assertEqual(good.returncode, 0, good.stderr.decode(errors='replace'))
        result = json.loads((self.root / 'daily/plan.json').read_text(encoding='utf-8'))
        self.assertEqual(result['place_now'], {})
        self.assertFalse(result['execution_allowed'])

    def test_legacy_writer_cannot_modify_v2_ledger(self):
        a = self.apply_args()
        with contextlib.redirect_stdout(io.StringIO()): cmd_apply(a)
        before = (self.root / 'ledger').read_bytes()
        a.execution_ids = False
        with self.assertRaises(ValueError): cmd_apply(a)
        self.assertEqual((self.root / 'ledger').read_bytes(), before)

    def test_execution_quantity_mismatch_rolls_back(self):
        plan(self.args, self.db, self.observation)
        plan(self.args, self.db, self.cross())
        item = pending(self.db)[0]
        claim(self.db, item['key'])
        with self.assertRaises(ValueError):
            reconcile(self.db, item['key'], ACCOUNT, 'order', 'filled',
                      [dict(execution_id='bad-fill', qty=2, price=5, date=self.args.date)])
        self.assertEqual(pending(self.db)[0]['status'], 'submitting')


if __name__ == '__main__':
    unittest.main()
