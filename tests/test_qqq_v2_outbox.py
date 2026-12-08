import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
from qqq_v2_outbox import ACCOUNT, claim, enqueue, pending, reconcile


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(pathlib.Path(self.tmp.name) / 'outbox.sqlite')
        self.order = dict(occ='QQQ270319C00675000', contracts=1, limit_price=5)
        self.ref = enqueue(self.db, '1/1/90', ACCOUNT, self.order)

    def test_immutable_intent(self):
        self.assertEqual(self.ref, enqueue(self.db, '1/1/90', ACCOUNT, self.order))
        with self.assertRaises(ValueError):
            enqueue(self.db, '1/1/90', ACCOUNT, dict(self.order, contracts=2))
        self.assertEqual(len(pending(self.db)), 1)

    def test_distinct_tiers_same_contract(self):
        self.assertNotEqual(self.ref, enqueue(self.db, '1/2/90', ACCOUNT, self.order))

    def test_concurrent_claim_and_crash_restart(self):
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(lambda _: claim(self.db, '1/1/90'), range(2))), 1)
        self.assertEqual(pending(self.db)[0]['status'], 'submitting')
        self.assertFalse(claim(self.db, '1/1/90'))

    def test_account_isolation(self):
        with self.assertRaises(ValueError): enqueue(self.db, 'x', 'other', self.order)
        claim(self.db, '1/1/90')
        with self.assertRaises(ValueError): reconcile(self.db, '1/1/90', 'other', 'o1', 'open')

    def test_execution_replay_and_terminal_state(self):
        claim(self.db, '1/1/90')
        fill = dict(execution_id='e1', qty=1, price=5)
        for _ in range(2): reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'filled', [fill])
        with closing(sqlite3.connect(self.db)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM v2_executions').fetchone()[0], 1)
        self.assertFalse(pending(self.db))
        with self.assertRaises(ValueError): reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'open')

    def test_conflict_rolls_back_whole_batch(self):
        claim(self.db, '1/1/90')
        fill = dict(execution_id='e1', qty=1, price=5)
        reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'partial', [fill])
        with self.assertRaises(ValueError):
            reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'filled',
                      [dict(fill, execution_id='e2'), dict(fill, price=6)])
        with closing(sqlite3.connect(self.db)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM v2_executions').fetchone()[0], 1)
        self.assertEqual(pending(self.db)[0]['status'], 'partial')

    def test_missing_claim_and_order_id_conflict(self):
        with self.assertRaises(ValueError): reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'open')
        claim(self.db, '1/1/90')
        reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'open')
        with self.assertRaises(ValueError): reconcile(self.db, '1/1/90', ACCOUNT, 'o2', 'open')

    def test_partial_execution_then_cancel(self):
        claim(self.db, '1/1/90')
        reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'partial',
                  [dict(execution_id='e1', qty=1, price=5)])
        reconcile(self.db, '1/1/90', ACCOUNT, 'o1', 'cancelled')
        self.assertFalse(claim(self.db, '1/1/90'))
        self.assertFalse(pending(self.db))


if __name__ == '__main__':
    unittest.main()
