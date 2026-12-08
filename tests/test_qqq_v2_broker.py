import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from qqq_v2_broker import record_order
from qqq_v2_outbox import ACCOUNT, claim, enqueue, pending


class BrokerReceiptTest(unittest.TestCase):
    def test_requires_matching_reference_and_complete_fills(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / 'execution.sqlite')
            ref = enqueue(db, 'entry/1/1', ACCOUNT, dict(action='buy_to_open', contracts=1))
            self.assertTrue(claim(db, 'entry/1/1'))
            intent = pending(db)[0]
            leg = dict(option_id='instrument', option_type='call', side='buy',
                       position_effect='open', ratio_quantity=1)
            receipt = dict(id='order', ref_id=ref, chain_symbol='QQQ', state='filled',
                           quantity='1', processed_quantity='1', legs=[leg])

            def record():
                record_order(db, intent, receipt, account=ACCOUNT, option_id='instrument', ref_id=ref)

            with self.assertRaisesRegex(ValueError, 'filled quantity'):
                record()
            receipt['ref_id'] = 'wrong'
            with self.assertRaisesRegex(ValueError, 'reference'):
                record()
            self.assertFalse(claim(db, intent['key']))
            receipt['ref_id'] = ref
            leg['executions'] = [dict(id='fill', price='5.25', quantity='1', trade_date='2026-12-08')]
            record()
            record()
            self.assertFalse(pending(db))
