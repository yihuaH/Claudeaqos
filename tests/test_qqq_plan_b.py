import json
import subprocess
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]


class PlanBTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.today = date(2026, 12, 7)
        self.ledger = self.root / "ledger.json"
        self.output = self.root / "signal.json"
        self.bars = self.root / "bars.json"
        self.quotes = self.root / "quotes.json"
        self.chain = self.root / "chain.json"
        self.fills = self.root / "fills.json"
        self.occs = [
            f"QQQ{self.today + timedelta(days=d):%y%m%d}C00600000"
            for d in (180, 90, 365)
        ]
        chain = {occ: {"bid": 10, "ask": 10.05, "delta": delta}
                 for occ, delta in zip(self.occs, (0.30, 0.25, 0.35))}
        chain[self.occs[0].replace("QQQ", "SPY")] = {"bid": 10, "ask": 10, "delta": 0.30}
        chain[self.occs[2][:-8] + "00610000"] = {"bid": 10, "ask": 10, "delta": 0.36}
        self.write(self.chain, chain)
        self.market(self.today, 98)

    def write(self, path, value):
        path.write_text(json.dumps(value))

    def market(self, day, spot, high=100, omit_high=False):
        self.today = day
        bars = [
            {"begins_at": current.isoformat(), "close_price": 99, "high": high}
            for i in reversed(range(1, 65))
            if (current := day - timedelta(days=i)).weekday() < 5
        ]
        if omit_high:
            del bars[-1]["high"]
        bars.append({"begins_at": day.isoformat(), "close_price": 200, "high": 250})
        self.write(self.bars, {"data": {"results": [{"symbol": "QQQ", "bars": bars}]}})
        self.write(self.quotes, {"QQQ": spot})

    def run_cli(self, script, *args, ok=True):
        result = subprocess.run(
            [sys.executable, "-B", f"scripts/{script}.py", *map(str, args)],
            cwd=REPO, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr or result.stdout)
        return result.stdout

    def signal(self, cash=10000, driver=False):
        if driver:
            args = ["--plan-only", "--qqq-plan-b-ledger", self.ledger, "--qqq-plan-b-bars", self.bars,
                    "--workdir", self.root, "--leap-chain", self.chain]
        else:
            args = ["signal", "--plan-b", "--ledger", self.ledger, "--historicals", self.bars,
                    "--chain", self.chain]
        if cash is not None:
            args += ["--cash", cash]
        self.run_cli("daily" if driver else "qqq_leap", *args, "--quotes", self.quotes,
                     "--date", self.today, "--portfolio-value", 20000, "--buying-power", 15000,
                     "--out", self.output)
        return json.loads(self.output.read_text())

    def apply(self, fills, *, ok=True):
        self.write(self.fills, {"fills": fills})
        output = self.run_cli("qqq_leap", "apply", "--plan-b", "--ledger", self.ledger,
                              "--fills", self.fills, "--context", self.output,
                              "--date", self.today, ok=ok)
        return json.loads(output) if ok else None

    def buy(self, index=0):
        return {"fill_id": f"example-{index}", "side": "buy", "qty": 1, "price": 10.01,
                "symbol": self.occs[index]}

    def test_daily_preview_picks_one_call_per_dte(self):
        result = self.signal(driver=True)
        self.assertTrue(result["simulation_only"])
        self.assertNotIn("place_now", result)
        self.assertEqual(result["plan_b"]["drawdown_pct"], 2)
        self.assertEqual([b["rung"] for b in result["buys"]], ["dte~180", "dte~90", "dte~365"])
        self.assertEqual([b["occ"] for b in result["buys"]], self.occs)
        self.assertTrue(all(b["contracts"] == 1 for b in result["buys"]))
        self.assertFalse(self.ledger.exists())

    def test_crossing_replay_rolling_window_and_reset(self):
        self.market(self.today, 93)
        result = self.signal()
        self.assertEqual(result["plan_b"]["rung"], 3)
        self.assertEqual(len(result["buys"]), 3)
        self.apply([self.buy()])
        self.apply([self.buy(1), self.buy(2)])
        self.assertEqual(self.signal()["buys"], [])

        day = self.today + timedelta(days=1)
        self.market(day, 83, high=90)
        self.assertEqual(self.signal()["buys"], [])
        self.market(day, 105, high=110)
        result = self.signal()
        self.assertEqual(result["plan_b"]["consumed_rung"], 0)
        self.assertEqual(result["plan_b"]["rung"], 2)
        self.assertEqual(len(result["buys"]), 3)

    def test_boundary_cash_and_missing_high(self):
        self.market(self.today, 98.01)
        self.assertFalse(self.signal()["entry_signal"])
        self.market(self.today, 98)
        self.assertEqual(self.signal(cash=None)["skips"][-1]["reason"], "cash_required")
        self.assertEqual(len(self.signal(cash=1005)["buys"]), 1)
        self.market(self.today, 98, omit_high=True)
        self.assertEqual(self.signal()["plan_b"]["blocked"], "plan_b_requires_20_completed_daily_highs")

    def test_actual_fill_gtc_and_idempotence(self):
        self.signal()
        fill = self.buy()
        first = self.apply([fill])
        self.assertEqual(first["gtc_targets"][0]["limit_price"], 13.02)
        self.assertEqual(first["gtc_targets"][0]["time_in_force"], "gtc")
        before = self.ledger.read_bytes()
        self.assertEqual(self.apply([fill]), first)
        self.apply([dict(fill, price=10.02)], ok=False)
        self.assertEqual(self.ledger.read_bytes(), before)

        self.signal()
        self.assertEqual(self.apply([dict(fill, fill_id="gtc-1", side="sell", price=13.02,
                                          reason="take_profit")])["round_trips"], 1)
        self.assertEqual(self.signal()["buys"], [])

    def test_protective_exits_supersede_gtc_targets(self):
        self.signal()
        self.apply([self.buy()])
        day = self.today + timedelta(days=31)
        self.market(day, 100)
        result = self.signal()
        self.assertEqual(result["sells"][0]["reason"], "time_stop")
        self.assertTrue(result["sells"][0]["requires_gtc_reconciliation"])
        self.assertEqual(result["gtc_targets"], [])

        day = date(2027, 5, 15)
        ledger = json.loads(self.ledger.read_text())
        ledger["positions"][self.occs[0]]["entry_date"] = day.isoformat()
        self.write(self.ledger, ledger)
        self.market(day, 100)
        result = self.signal()
        self.assertEqual(result["sells"][0]["reason"], "force_exit_dte")
        self.assertEqual(result["gtc_targets"], [])

    def test_repository_ledger_is_rejected(self):
        self.run_cli("qqq_leap", "apply", "--plan-b", "--ledger",
                     REPO / "state/qqq_leap_positions.json", "--fills", self.fills,
                     "--date", self.today, ok=False)

    def test_live_engine_requires_explicit_configuration(self):
        path = self.root / "config.json"
        cfg = json.loads((REPO / "strategy/qqq_leap.json").read_text())
        cfg.pop("plan_b_live", None)
        args = ("signal", "--plan-b-live", "--ledger", self.ledger, "--config", path,
                "--historicals", self.bars, "--quotes", self.quotes, "--chain", self.chain,
                "--date", self.today, "--portfolio-value", 20000, "--buying-power", 15000,
                "--cash", 10000, "--out", self.output)
        self.write(path, cfg)
        self.run_cli("qqq_leap", *args, ok=False)
        cfg["plan_b_live"] = True
        self.write(path, cfg)
        self.run_cli("qqq_leap", *args)
        result = json.loads(self.output.read_text())
        self.assertFalse(result["simulation_only"])
        self.assertEqual(len(result["buys"]), 3)
        self.write(self.fills, {"fills": [self.buy()]})
        self.run_cli("qqq_leap", "apply", "--ledger", self.ledger, "--fills", self.fills,
                     "--context", self.output, "--date", self.today, ok=False)
        result = json.loads(self.run_cli(
            "qqq_leap", "apply", "--plan-b-live", "--config", path, "--ledger", self.ledger,
            "--fills", self.fills, "--context", self.output, "--date", self.today,
        ))
        self.assertFalse(result["simulation_only"])
        self.assertEqual(result["gtc_targets"][0]["limit_price"], 13.02)


if __name__ == "__main__":
    unittest.main()
