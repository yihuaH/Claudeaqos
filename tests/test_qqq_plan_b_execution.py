import json
import subprocess
import sys
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from qqq_plan_b_execution import broker_snapshot, claim, reconcile


ACCOUNT = "test-agentic-account"
OPTION = "a55a92e0-d62a-4cb6-9912-c05afca44b7e"
ORDER = "80413a9b-1c9e-4880-83c0-f26de7acd57c"
FILL = "88eddc56-2fef-48e2-b36f-f9463eda810a"
OCC = "QQQ270319C00700000"
DAY = "2026-12-08"
NOW = datetime(2026, 12, 8, 19, 20, tzinfo=timezone.utc)


class PlanBExecutionTests(unittest.TestCase):
    def setUp(self):
        entry = {"date": DAY, "rung": 4, "consumed_rung": 3, "reset_high": 695.57}
        self.plan = {"enabled": True, "halted": False, "simulation_only": False,
                     "date": DAY, "entry_signal": True, "plan_b": entry, "gtc_targets": [], "sells": [],
                     "buys": [{"occ": OCC, "action": "buy_to_open", "rung": "dte~90", "contracts": 1,
                               "order_type": "limit", "time_in_force": "gfd", "limit_price": 10.05}]}
        self.ledger = {"positions": {}, "trades": [], "round_trips": []}
        self.snapshot = {"observed_at": NOW.isoformat(), "plan_quote_at": NOW.isoformat(),
                         "session_date": DAY, "regular_session": True, "account_number": ACCOUNT,
                         "positions": {}, "working_orders": [], "cash": "2000", "unleveraged_buying_power": "5000",
                         "reserved_buy_premium": "0", "order_fee_reserve": "1"}
        self.instrument = {"id": OPTION, "chain_symbol": "QQQ", "expiration_date": "2027-03-19",
                           "strike_price": "700", "type": "call", "trade_value_multiplier": "100",
                           "state": "active", "tradability": "tradable",
                           "min_ticks": {"cutoff_price": "0", "below_tick": "0.01", "above_tick": "0.01"}}

    def claim(self, role="buy"):
        return claim(self.ledger, self.plan, self.snapshot, self.instrument, role, 0, ACCOUNT, NOW)

    def raw_snapshot(self):
        return {"account_number": ACCOUNT, "clock": {"timestamp": NOW.isoformat(), "is_open": True,
                "next_close": (NOW + timedelta(hours=1)).isoformat()},
                "quote": {"data": {"results": [{"symbol": "QQQ", "quote": {"has_traded": True,
                           "state": "active", "last_trade_price": "649.12", "venue_last_trade_time": NOW.isoformat()}}]}},
                "portfolio": {"data": {"currency": "USD", "cash": "2000", "buying_power": {
                              "display_currency": "USD", "unleveraged_buying_power": "1000", "buying_power": "5000"}}},
                "positions": [{"data": {"positions": []}}], "orders": [{"data": {"orders": []}}],
                "instruments": {"data": {"instruments": []}}}

    def receipt(self, payload, *, state="filled", qty=1, price="10.01"):
        leg = dict(payload["legs"][0], option_type="call", ratio_quantity="1", executions=[])
        if state == "filled" or state == "partially_filled":
            leg["executions"] = [{"id": FILL, "timestamp": NOW.isoformat(), "quantity": str(qty), "price": price}]
        return {"id": ORDER, "chain_symbol": "QQQ", "legs": [leg], "state": state,
                "processed_quantity": str(qty if leg["executions"] else 0), "quantity": payload["quantity"],
                "price": payload["price"], "type": "limit", "market_hours": "regular_hours",
                "time_in_force": payload["time_in_force"]}

    def reconcile_cli(self, intent, receipt, *, submission=True):
        with TemporaryDirectory() as path:
            root = Path(path)
            ledger, config, account, broker = (root / name for name in ("ledger", "config", "account", "receipt"))
            for file, data in ((ledger, self.ledger), (config, json.loads(
                    (ROOT / "strategy" / "qqq_leap.json").read_text(encoding="utf-8"))),
                    (account, {"account_number": ACCOUNT}),
                    (broker, {"account_number": ACCOUNT, "order": receipt})):
                file.write_text(json.dumps(data), encoding="utf-8")
            cmd = [sys.executable, "-X", "utf8", "-B", str(ROOT / "scripts" / "qqq_plan_b_execution.py"),
                   "--ledger", str(ledger), "--config", str(config), "--account-config", str(account),
                   "reconcile", "--key", intent["key"], "--receipt", str(broker)]
            if submission:
                cmd.append("--submission-response")
            run = subprocess.run(cmd, capture_output=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            self.ledger = json.loads(ledger.read_bytes())
            return [json.loads(line) for line in run.stdout.splitlines()]

    def test_one_claim_per_rung_and_tenor_after_restart(self):
        first = self.claim()
        self.assertEqual(first["broker_order"]["account_number"], ACCOUNT)
        UUID(first["broker_order"]["ref_id"])
        self.assertNotIn(ACCOUNT, json.dumps(self.ledger))
        self.ledger = json.loads(json.dumps(self.ledger))
        self.assertIsNone(self.claim())
        self.plan["buys"][0]["rung"] = "dte~180"
        with self.assertRaisesRegex(ValueError, "unresolved submission"):
            self.claim()

    def test_guards_cash_signal_age_and_option_identity(self):
        self.snapshot["reserved_buy_premium"] = "1000"
        with self.assertRaisesRegex(ValueError, "insufficient"):
            self.claim()
        self.snapshot["observed_at"] = (NOW - timedelta(minutes=3)).isoformat()
        with self.assertRaisesRegex(ValueError, "stale"):
            self.claim()
        self.snapshot["observed_at"] = NOW.isoformat()
        self.instrument["strike_price"] = "705"
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.claim()

    def test_snapshot_parses_all_working_debits_and_qqq_holdings(self):
        raw = self.raw_snapshot()
        raw["instruments"]["data"]["instruments"] = [self.instrument]
        raw["positions"][0]["data"]["positions"] = [{"chain_symbol": "QQQ", "option_id": OPTION,
                                                     "expiration_date": "2027-03-19", "trade_value_multiplier": "100",
                                                     "type": "long", "quantity": "1"}]
        working = {"id": ORDER, "state": "confirmed", "direction": "debit", "pending_quantity": "2",
                   "type": "limit", "price": "3", "trade_value_multiplier": "100", "chain_symbol": "SPY"}
        raw["orders"] = [{"data": {"orders": [working], "next": "page-2"}},
                         {"data": {"orders": [{"id": FILL, "state": "filled"}]}}]
        snap = broker_snapshot(raw, ACCOUNT, NOW)
        self.assertEqual(snap["positions"], {OCC: 1})
        self.assertEqual(snap["reserved_buy_premium"], "602")
        self.assertEqual(snap["unleveraged_buying_power"], "1000")
        self.assertEqual(snap["plan_quote_at"], NOW.isoformat())
        self.assertEqual(snap["qqq_spot"], "649.12")

    def test_snapshot_rejects_page_gaps_and_closed_market(self):
        raw = self.raw_snapshot()
        raw["orders"][0]["data"]["next"] = "page-2"
        with self.assertRaisesRegex(ValueError, "incomplete broker orders pagination"):
            broker_snapshot(raw, ACCOUNT, NOW)
        raw["orders"][0]["data"].pop("next")
        raw["clock"]["is_open"] = False
        with self.assertRaisesRegex(ValueError, "outside the current regular session"):
            broker_snapshot(raw, ACCOUNT, NOW)

    def test_claim_rejects_different_quote_or_incomplete_holdings(self):
        self.snapshot = broker_snapshot(self.raw_snapshot(), ACCOUNT, NOW)
        self.plan["spot"] = 649.10
        with self.assertRaisesRegex(ValueError, "different QQQ quotes"):
            self.claim()
        self.plan["spot"] = 649.12
        self.snapshot["positions"]["QQQ270319C00710000"] = 1
        with self.assertRaisesRegex(ValueError, "holdings and ledger disagree"):
            self.claim()

    def test_queued_is_not_a_fill_and_confirmed_fill_creates_gtc(self):
        first = self.claim()
        queued = self.receipt(first["broker_order"], state="queued")
        self.reconcile_cli(first, queued)
        self.assertEqual(self.ledger["positions"], {})
        filled = self.receipt(first["broker_order"])
        report = self.reconcile_cli(first, filled, submission=False)
        self.assertEqual(len(self.ledger["trades"]), 1)
        self.assertEqual(report[0]["gtc_targets"][0]["limit_price"], 13.02)
        self.reconcile_cli(first, filled, submission=False)
        self.assertEqual(len(self.ledger["trades"]), 1)

        self.snapshot["positions"][OCC] = 1
        self.plan["gtc_targets"] = report[0]["gtc_targets"]
        self.instrument["min_ticks"]["above_tick"] = "0.05"
        gtc = self.claim(role="take_profit")["broker_order"]
        self.assertEqual((gtc["price"], gtc["time_in_force"], gtc["quantity"]), ("13.05", "gtc", "1"))
        self.assertEqual(gtc["legs"][0]["position_effect"], "close")
        self.assertIsNone(self.claim(role="take_profit"))

    def test_multi_contract_buy_fills_and_gtc_covers_whole_holding(self):
        self.plan["buys"][0].update(contracts=2, quota=2)
        with self.assertRaisesRegex(ValueError, "insufficient for the whole order"):
            self.claim()   # $2,010 + 费用预留 > 现金 $2,000 → 整单拒, 不缩成 1 张
        self.snapshot["cash"] = "3000"
        first = self.claim()
        self.assertEqual(first["broker_order"]["quantity"], "2")
        report = self.reconcile_cli(first, self.receipt(first["broker_order"], qty=2))
        self.assertEqual(self.ledger["positions"][OCC]["contracts"], 2)
        self.snapshot["positions"][OCC] = 2
        self.plan["gtc_targets"] = report[0]["gtc_targets"]
        gtc = self.claim(role="take_profit")["broker_order"]
        self.assertEqual((gtc["quantity"], gtc["price"]), ("2", "13.02"))

    def test_buy_quantity_above_quota_is_refused(self):
        self.plan["buys"][0].update(contracts=2)
        self.snapshot["cash"] = "5000"
        with self.assertRaisesRegex(ValueError, "no valid new Plan B rung"):
            self.claim()

    def test_unknown_submit_and_bad_receipts_require_reconciliation(self):
        intent = self.claim()
        correct = self.receipt(intent["broker_order"])
        with self.assertRaisesRegex(ValueError, "matching reference"):
            reconcile(self.ledger, intent["key"], correct)
        wrong = deepcopy(correct)
        wrong["legs"][0]["side"] = "sell"
        with self.assertRaisesRegex(ValueError, "differs"):
            reconcile(self.ledger, intent["key"], wrong, submission_response=True)
        bad_execution = deepcopy(correct)
        bad_execution["legs"][0]["executions"] = []
        with self.assertRaisesRegex(ValueError, "fills disagree"):
            reconcile(self.ledger, intent["key"], bad_execution, submission_response=True)
        off_limit = deepcopy(correct)
        off_limit["legs"][0]["executions"][0]["price"] = "10.06"
        with self.assertRaisesRegex(ValueError, "violates the claimed limit"):
            reconcile(self.ledger, intent["key"], off_limit, submission_response=True)

    def test_later_rung_can_buy_while_a_reconciled_gtc_is_open(self):
        self.ledger["positions"][OCC] = {"underlying": "QQQ", "contracts": 1, "entry_fill_price": 10,
                                         "entry_cost_usd": 1000, "entry_date": DAY}
        self.snapshot["positions"][OCC] = 1
        self.plan["gtc_targets"] = [{"occ": OCC, "action": "sell_to_close", "contracts": 1,
                                     "order_type": "limit", "time_in_force": "gtc", "limit_price": 13}]
        gtc = self.claim(role="take_profit")
        reconcile(self.ledger, gtc["key"], self.receipt(gtc["broker_order"], state="confirmed"),
                  submission_response=True)
        self.snapshot["working_orders"] = [{"id": ORDER, "option_id": OPTION, "side": "sell"}]
        self.plan["plan_b"].update(rung=5, consumed_rung=4)
        self.assertIsNotNone(self.claim())

    def test_same_rung_continuation_claims_only_open_tenors(self):
        self.plan["plan_b"].update(consumed_rung=4, continuing=True, open_tenors=["dte~90", "dte~365"])
        self.assertIsNotNone(self.claim())
        self.ledger["plan_b_order_intents"].clear()
        self.plan["plan_b"]["open_tenors"] = ["dte~365"]
        with self.assertRaisesRegex(ValueError, "no valid new Plan B rung"):
            self.claim()

    def test_rearm_and_rebound_signals_use_their_own_intent_keys(self):
        # 用户 2026-12-21「加入 H 加反弹」: 重开后的档位与反弹买点不能撞上旧档位的意图键
        self.ledger["plan_b_order_intents"] = {"buy:695.57:4:dte~90": {"occ": "QQQ270219C00690000",
                                                                       "status": "filled", "processed_quantity": 1}}
        self.plan["plan_b"].update(rung=4, consumed_rung=3, rearm_epoch=1, signal_key="695.57:e1:4")
        first = self.claim()
        self.assertEqual(first["key"], "buy:695.57:e1:4:dte~90")
        self.ledger["plan_b_order_intents"][first["key"]]["status"] = "filled"
        self.plan["plan_b"].update(kind="rebound", rung=1, consumed_rung=4, rebound_low=626.01,
                                   signal_key="695.57:L626.01")
        self.assertEqual(self.claim()["key"], "buy:695.57:L626.01:dte~90")
        self.plan["plan_b"].update(kind="rung")
        with self.assertRaisesRegex(ValueError, "no valid new Plan B rung"):
            self.claim()

    def test_working_buy_is_reserved_only_once(self):
        # 2026-12-22 场景: 90 天单 $1,431 在途, 券商 buying_power 已冻结它; 365 天单 $2,332 应可认领
        self.plan["buys"][0]["limit_price"] = 23.32
        self.snapshot.update(cash="3800", unleveraged_buying_power="2368", reserved_buy_premium="1432")
        self.assertIsNotNone(self.claim())
        self.ledger = {"positions": {}, "trades": [], "round_trips": []}
        self.snapshot.update(unleveraged_buying_power="2300")   # 真的不够整张 → 照旧整张拒绝
        with self.assertRaisesRegex(ValueError, "insufficient"):
            self.claim()
        self.snapshot.update(cash="2400", unleveraged_buying_power="5000")   # cash 扣掉在途后不够 → 拒绝
        with self.assertRaisesRegex(ValueError, "insufficient"):
            self.claim()

    def test_submission_receipt_may_carry_broker_reference(self):
        intent = self.claim()
        receipt = self.receipt(intent["broker_order"], state="unconfirmed")
        receipt["ref_id"] = "01a260f5-9a92-76fc-9d85-f53a20fd0728"
        with self.assertRaisesRegex(ValueError, "matching reference|different reference"):
            reconcile(deepcopy(self.ledger), intent["key"], receipt)
        reconcile(self.ledger, intent["key"], receipt, submission_response=True)
        filled = self.receipt(intent["broker_order"])
        filled["ref_id"] = receipt["ref_id"]
        reconcile(self.ledger, intent["key"], filled)
        self.assertEqual(self.ledger["plan_b_order_intents"][intent["key"]]["status"], "filled")

    def test_later_rung_does_not_buy_against_untracked_sell(self):
        self.snapshot["working_orders"] = [{"id": ORDER, "option_id": OPTION, "side": "sell"}]
        with self.assertRaisesRegex(ValueError, "untracked working sell"):
            self.claim()

    def test_delayed_fill_of_claimed_older_rung_preserves_newer_rung(self):
        order = self.claim()
        self.reconcile_cli(order, self.receipt(order["broker_order"], state="confirmed"))
        later = {"date": DAY, "reset_high": 695.57, "rung": 5, "filled_occs": ["QQQ270319C00710000"]}
        self.ledger["plan_b_entry"] = later
        self.reconcile_cli(order, self.receipt(order["broker_order"]), submission=False)
        self.assertEqual(self.ledger["plan_b_entry"], later)
        self.assertEqual(self.ledger["positions"][OCC]["contracts"], 1)

    def test_partial_gtc_keeps_remaining_holding_and_replay_does_not_reduce_it(self):
        self.ledger["positions"][OCC] = {"underlying": "QQQ", "contracts": 2, "entry_fill_price": 10,
                                         "entry_cost_usd": 2000, "entry_date": DAY}
        self.snapshot["positions"][OCC] = 2
        self.plan["gtc_targets"] = [{"occ": OCC, "action": "sell_to_close", "contracts": 2,
                                     "order_type": "limit", "time_in_force": "gtc", "limit_price": 13}]
        exit_order = self.claim(role="take_profit")
        receipt = self.receipt(exit_order["broker_order"], state="partially_filled", price="13.01")
        self.reconcile_cli(exit_order, receipt)
        self.reconcile_cli(exit_order, receipt, submission=False)
        holding = self.ledger["positions"][OCC]
        self.assertEqual((holding["contracts"], holding["entry_cost_usd"]), (1, 1000))
        self.assertEqual([trade["contracts"] for trade in self.ledger["round_trips"]], [1])


if __name__ == "__main__":
    unittest.main()
