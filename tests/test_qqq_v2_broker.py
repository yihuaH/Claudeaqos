import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from qqq_v2_broker import record_order, take_profit_intent
from qqq_v2_outbox import ACCOUNT, claim, enqueue, pending


class BrokerReceiptTest(unittest.TestCase):
    def test_gtc_target_rounds_up_and_requires_unencumbered_inventory(self):
        position = dict(contracts=2, entry_fill_price='2.301')
        ticks = dict(cutoff_price='3', below_tick='0.01', above_tick='0.05')
        occ = 'QQQ270319C00675000'
        order = take_profit_intent(occ, position, ticks, broker_contracts=2, active_sell_orders=[])
        self.assertEqual(Decimal(order['limit_price']), Decimal('3.00'))
        self.assertEqual(order['time_in_force'], 'gtc')
        self.assertEqual(order['contracts'], 2)
        with self.assertRaisesRegex(ValueError, 'holdings'):
            take_profit_intent(occ, position, ticks, broker_contracts=1, active_sell_orders=[])
        with self.assertRaisesRegex(ValueError, 'existing sell'):
            take_profit_intent(occ, position, ticks, broker_contracts=2, active_sell_orders=[order])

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
