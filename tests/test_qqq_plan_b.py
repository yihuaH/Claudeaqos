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
        self.config = None
        self.write(self.ledger, {"plan_b_observation": {
            "date": self.today.isoformat(), "reset_high": 100, "baseline_rung": 0,
        }})

    def write(self, path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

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

    def use_config(self, **contract):
        cfg = json.loads((REPO / "strategy/qqq_leap.json").read_text(encoding="utf-8"))
        cfg["contract"].update(contract)
        self.config = self.root / "config.json"
        self.write(self.config, cfg)

    def run_cli(self, script, *args, ok=True):
        if script == "qqq_leap" and self.config is not None:
            args = (*args, "--config", self.config)
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", f"scripts/{script}.py", *map(str, args)],
            cwd=REPO, encoding="utf-8", capture_output=True,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr or result.stdout)
        return result.stdout

    def signal(self, cash=10000, driver=False, pv=10000):
        if driver:
            args = ["--plan-only", "--qqq-plan-b-ledger", self.ledger, "--qqq-plan-b-bars", self.bars,
                    "--workdir", self.root, "--leap-chain", self.chain]
        else:
            args = ["signal", "--plan-b", "--ledger", self.ledger, "--historicals", self.bars,
                    "--chain", self.chain]
        if cash is not None:
            args += ["--cash", cash]
        self.run_cli("daily" if driver else "qqq_leap", *args, "--quotes", self.quotes,
                     "--date", self.today, "--portfolio-value", pv, "--buying-power", 15000,
                     "--out", self.output)
        return json.loads(self.output.read_text(encoding="utf-8"))

    def observe(self):
        self.run_cli("qqq_leap", "window", "--plan-b", "--record-plan-b-observation",
                     "--ledger", self.ledger, "--historicals", self.bars, "--quotes", self.quotes,
                     "--date", self.today, "--out", self.output)
        return json.loads(self.output.read_text(encoding="utf-8"))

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
        before = self.ledger.read_bytes()
        result = self.signal(driver=True)
        self.assertTrue(result["simulation_only"])
        self.assertNotIn("place_now", result)
        self.assertEqual(result["plan_b"]["drawdown_pct"], 2)
        self.assertEqual([b["rung"] for b in result["buys"]], ["dte~180", "dte~90", "dte~365"])
        self.assertEqual([b["occ"] for b in result["buys"]], self.occs)
        self.assertTrue(all(b["contracts"] == 1 for b in result["buys"]))
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_sizing_scales_with_net_value_round_robin(self):
        # 用户 2026-12-10: $10k 3 张; $15k 180 天 2 张; $20k 180/90 各 2 张; $25k 各 2 张
        for pv, want in ((10571, [1, 1, 1]), (14999, [1, 1, 1]), (15000, [2, 1, 1]),
                         (20000, [2, 2, 1]), (25000, [2, 2, 2]), (30000, [3, 2, 2]), (6000, [1, 1, 1])):
            result = self.signal(pv=pv, cash=100000)
            self.assertEqual([b["rung"] for b in result["buys"]], ["dte~180", "dte~90", "dte~365"], pv)
            self.assertEqual([b["contracts"] for b in result["buys"]], want, pv)
            self.assertEqual(result["plan_b_sizing"]["total_contracts"], sum(want))
            for b in result["buys"]:
                self.assertEqual(b["total_cost_usd"], round(b["contracts"] * b["limit_price"] * 100, 2))

    def test_sizing_cash_gate_is_per_contract_in_rounds(self):
        # 6 张配额, 每张 $1,005; 现金只够 4 张 → 第 1 轮三期限各 1, 第 2 轮只有 180 再加 1
        result = self.signal(pv=25000, cash=4100)
        self.assertEqual([b["contracts"] for b in result["buys"]], [2, 1, 1])
        skipped = [s for s in result["skips"] if s["reason"].startswith("insufficient_buying_power")]
        self.assertEqual([(s["rung"], s["unit"]) for s in skipped], [("dte~90", 2), ("dte~365", 2)])
        # 只够 2 张 → 180 与 90 各 1, 365 跳过
        result = self.signal(pv=25000, cash=2100)
        self.assertEqual([(b["rung"], b["contracts"]) for b in result["buys"]], [("dte~180", 1), ("dte~90", 1)])

    def test_cash_fallback_floats_dte_then_delta_within_band(self):
        # 用户 2026-12-11「现金不够可以根据天数和delta浮动 买入」: delta≥0.20, 只在本档天数内, 先降天数再降 delta
        chain = json.loads(self.chain.read_text(encoding="utf-8"))
        d310 = f"QQQ{self.today + timedelta(days=310):%y%m%d}"
        d360 = f"QQQ{self.today + timedelta(days=360):%y%m%d}"
        chain[self.occs[2]]["delta"] = 0.30                                  # 标准选档: 365 天 delta 0.30
        chain[d310 + "C00650000"] = {"bid": 5, "ask": 5, "delta": 0.31}    # 降天数, delta 基本不变
        chain[d360 + "C00700000"] = {"bid": 3, "ask": 3, "delta": 0.22}    # 不降天数, 降 delta
        chain[d360 + "C00750000"] = {"bid": 1, "ask": 1, "delta": 0.19}    # 低于 0.20 下限
        chain[f"QQQ{self.today + timedelta(days=200):%y%m%d}C00650000"] = {"bid": 2, "ask": 2, "delta": 0.30}  # 档外
        self.write(self.chain, chain)
        # 现金够 180 + 90 + $600: 365 标准选档 ($1,005) 买不起 → 换 310 天 delta 0.31 (先降天数)
        result = self.signal(cash=2010 + 600)
        self.assertEqual([b["occ"] for b in result["buys"]], self.occs[:2] + [d310 + "C00650000"])
        fb = result["buys"][2]["cash_fallback"]
        self.assertEqual(fb["from_occ"], self.occs[2])
        self.assertIsNone(result["buys"][0]["cash_fallback"])
        # 只剩 $350 → 降天数也买不起 → 降 delta 到 0.22 (不碰 0.19 与档外 200 天)
        result = self.signal(cash=2010 + 350)
        self.assertEqual(result["buys"][2]["occ"], d360 + "C00700000")
        # 只剩 $150 → 0.20 以上都买不起 → 照旧跳过, 不买 0.19
        result = self.signal(cash=2010 + 150)
        self.assertEqual(len(result["buys"]), 2)
        self.assertTrue(any(s["rung"] == "dte~365" and s["reason"].startswith("insufficient_buying_power")
                            for s in result["skips"]))
        # 现金充足 → 标准选档不变
        result = self.signal(cash=100000)
        self.assertEqual([b["occ"] for b in result["buys"]], self.occs)

    def test_multi_contract_fill_applies_and_caps_quantity(self):
        self.signal(pv=15000)
        fill = dict(self.buy(0), qty=2)
        self.apply([fill])
        led = json.loads(self.ledger.read_text(encoding="utf-8"))
        self.assertEqual(led["positions"][self.occs[0]]["contracts"], 2)
        self.assertEqual(led["plan_b_entry"]["filled_qty"], {self.occs[0]: 2})
        self.apply([dict(self.buy(0), fill_id="extra", qty=1)], ok=False)

    def test_plan_b_picks_tightest_spread_within_bands(self):
        from datetime import timedelta as td
        chain = json.loads(self.chain.read_text(encoding="utf-8"))
        wide = f"QQQ{self.today + td(days=350):%y%m%d}C00650000"     # delta 正中 0.30 但点差 ~8%
        tight = f"QQQ{self.today + td(days=380):%y%m%d}C00660000"    # delta 0.27, 点差 ~1%
        near = f"QQQ{self.today + td(days=330):%y%m%d}C00670000"     # 点差与 tight 同一 0.5% 桶, delta 更近
        for occ in (self.occs[2], self.occs[2][:-8] + "00610000"):
            chain.pop(occ)
        chain[wide] = {"bid": 9.2, "ask": 10.0, "delta": 0.30}
        chain[tight] = {"bid": 9.95, "ask": 10.05, "delta": 0.27}
        chain[near] = {"bid": 9.97, "ask": 10.05, "delta": 0.29}
        self.write(self.chain, chain)
        result = self.signal()
        picked = {b["rung"]: b["occ"] for b in result["buys"]}
        self.assertEqual(picked["dte~365"], near)   # 窄点差桶内取 delta 更近的, 不取点差 8% 的正中 delta
        chain.pop(near)
        self.write(self.chain, chain)
        picked = {b["rung"]: b["occ"] for b in self.signal()["buys"]}
        self.assertEqual(picked["dte~365"], tight)  # 天数 380 不是 365 也可以

    def test_first_observation_does_not_backfill_crossed_rungs(self):
        self.ledger.unlink()
        self.market(self.today, 93)
        result = self.signal(driver=True)
        self.assertEqual(result["plan_b"]["blocked"], "plan_b_initial_baseline")
        self.assertEqual(result["buys"], [])
        self.assertFalse(self.ledger.exists())

        result = self.observe()
        self.assertFalse(result["entry_signal"])
        self.assertEqual(result["plan_b"]["consumed_rung"], 3)
        self.assertEqual(self.signal()["buys"], [])
        self.market(self.today, 92)
        self.assertEqual(len(self.signal()["buys"]), 3)

    def test_higher_reference_survives_rolling_window_without_fills(self):
        self.market(self.today, 110, high=110)
        self.assertFalse(self.observe()["entry_signal"])
        self.market(self.today + timedelta(days=35), 106, high=108)
        result = self.signal()
        self.assertEqual(result["plan_b"]["rolling_high"], 108)
        self.assertEqual(result["plan_b"]["reset_high"], 110)
        self.assertEqual(result["plan_b"]["rung"], 1)
        self.assertTrue(result["entry_signal"])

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
        result = self.signal()
        self.assertEqual(result["plan_b"]["drawdown_pct"], 17)
        self.assertEqual(result["plan_b"]["rung"], 8)
        self.assertEqual(len(result["buys"]), 3)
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
        # 同一档续买: 已成交的 180 天期限 (即使已止盈平仓) 不重买, 只补其余期限
        rest = self.signal()
        self.assertEqual([b["rung"] for b in rest["buys"]], ["dte~90", "dte~365"])
        self.assertTrue(rest["plan_b"]["continuing"])
        self.apply([self.buy(1), self.buy(2)])
        done = self.signal()
        self.assertEqual(done["buys"], [])
        self.assertEqual(done["plan_b"]["blocked"], "plan_b_rung_not_new")

    def test_same_rung_continuation_is_same_day_only(self):
        self.signal()
        self.apply([self.buy()])
        self.market(self.today + timedelta(days=1), 98)
        nxt = self.signal()
        self.assertEqual(nxt["buys"], [])
        self.assertEqual(nxt["plan_b"]["blocked"], "plan_b_rung_not_new")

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
        ledger = json.loads(self.ledger.read_text(encoding="utf-8"))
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
        cfg = json.loads((REPO / "strategy/qqq_leap.json").read_text(encoding="utf-8"))
        cfg.pop("plan_b_live", None)
        args = ("signal", "--plan-b-live", "--ledger", self.ledger, "--config", path,
                "--historicals", self.bars, "--quotes", self.quotes, "--chain", self.chain,
                "--date", self.today, "--portfolio-value", 10000, "--buying-power", 15000,
                "--cash", 10000, "--out", self.output)
        self.write(path, cfg)
        self.run_cli("qqq_leap", *args, ok=False)
        cfg["plan_b_live"] = True
        self.write(path, cfg)
        self.run_cli("qqq_leap", *args)
        result = json.loads(self.output.read_text(encoding="utf-8"))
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


    def sell(self, index=0, fid=None, price=13.02):
        return {"fill_id": fid or f"tp-{index}", "side": "sell", "qty": 1, "price": price,
                "symbol": self.occs[index], "reason": "take_profit"}

    def test_rearm_reopens_used_rungs_once_when_flat(self):
        # 用户 2026-12-21「加入 H 加反弹」: 空仓后已用档位只重开一次, 新基准 = 重开时所在档
        self.use_config(plan_b_rebound={"enabled": False})
        self.market(self.today, 93)
        self.assertEqual(self.signal()["plan_b"]["rung"], 3)
        self.apply([self.buy(0), self.buy(1), self.buy(2)])
        self.apply([self.sell(0), self.sell(1), self.sell(2)])
        day = self.today + timedelta(days=1)
        self.market(day, 99)
        seen = self.observe()["plan_b"]
        self.assertTrue(seen["rearmed_now"])
        self.assertEqual((seen["rearm_epoch"], seen["consumed_rung"]), (1, 0))
        self.assertEqual(json.loads(self.ledger.read_text(encoding="utf-8"))["plan_b_observation"]["rearm_epoch"], 1)
        self.market(day, 98)
        result = self.signal()
        self.assertEqual(result["plan_b"]["signal_key"], "1E+2:e1:1")
        self.assertEqual(len(result["buys"]), 3)
        self.apply([dict(self.buy(0), fill_id="e1-0")])
        led = json.loads(self.ledger.read_text(encoding="utf-8"))
        self.assertEqual((led["plan_b_entry"]["epoch"], led["plan_b_entry"]["rung"]), (1, 1))
        self.apply([self.sell(0, fid="e1-tp")])
        day = self.today + timedelta(days=1)
        self.market(day, 99)
        self.assertNotIn("rearmed_now", self.observe()["plan_b"])     # 只重开一次
        self.market(day, 98)
        self.assertEqual(self.signal()["plan_b"]["blocked"], "plan_b_rung_not_new")
        self.market(day, 96)                                             # 更深的新档照买
        self.assertEqual(len(self.signal()["buys"]), 3)

    def test_rearm_needs_flat_ledger(self):
        self.use_config(plan_b_rebound={"enabled": False})
        self.market(self.today, 93)
        self.signal()
        self.apply([self.buy(0)])
        self.market(self.today + timedelta(days=1), 99)
        self.assertNotIn("rearmed_now", self.observe()["plan_b"])
        self.market(self.today, 98)
        self.assertEqual(self.signal()["plan_b"]["blocked"], "plan_b_rung_not_new")

    def baseline(self, rung):
        self.write(self.ledger, {"plan_b_observation": {
            "date": self.today.isoformat(), "reset_high": 100, "baseline_rung": rung}})

    def test_rebound_buys_once_per_low_and_rearms_after_lower_low(self):
        self.use_config(plan_b_rearm={"enabled": False})
        self.baseline(2)
        self.market(self.today, 95)
        self.assertEqual(self.observe()["plan_b"]["episode_low"], 95)   # 回撤 5% ≥ 4%, 低点 95
        self.market(self.today, 97.8)                                     # < 95×1.03 = 97.85
        self.assertEqual(self.signal()["plan_b"]["blocked"], "plan_b_rung_not_new")
        self.market(self.today, 97.9)
        result = self.signal()
        self.assertEqual((result["plan_b"]["kind"], result["plan_b"]["signal_key"]), ("rebound", "1E+2:L95"))
        self.assertEqual(len(result["buys"]), 3)
        self.apply([self.buy(0)])
        rest = self.signal()                                              # 同日补其余期限
        self.assertTrue(rest["plan_b"]["continuing"])
        self.assertEqual([b["rung"] for b in rest["buys"]], ["dte~90", "dte~365"])
        day = self.today + timedelta(days=1)
        self.market(day, 100.8)                                           # 比低点涨 6% 以上也不追加
        self.assertEqual(self.signal()["plan_b"]["blocked"], "plan_b_rung_not_new")
        self.market(day, 92.9)                                            # 比 95 低 2% 以上的新低 → 先出档位信号
        low = self.signal()
        self.assertEqual((low["plan_b"]["kind"], low["plan_b"]["rung"]), ("rung", 3))
        self.apply([dict(self.buy(1), fill_id="r3")])
        self.observe()
        self.market(day, 95.7)                                            # 92.9×1.03 = 95.687
        again = self.signal()
        self.assertEqual((again["plan_b"]["kind"], again["plan_b"]["rebound_low"]), ("rebound", 92.9))

    def test_rebound_already_happened_at_go_live_only_sets_baseline(self):
        self.baseline(2)
        bars = json.loads(self.bars.read_text(encoding="utf-8"))
        for bar in bars["data"]["results"][0]["bars"][-4:-1]:
            bar.update(close_price=94, high=97)
        self.write(self.bars, bars)
        self.write(self.quotes, {"QQQ": 98})
        result = self.observe()["plan_b"]
        self.assertTrue(result["rebound_initial_baseline"])
        self.assertEqual(result["blocked"], "plan_b_rung_not_new")
        self.assertEqual(json.loads(self.ledger.read_text(encoding="utf-8"))["plan_b_observation"]["rebound_used_low"], 94)
        self.assertEqual(self.signal()["buys"], [])


if __name__ == "__main__":
    unittest.main()
