# 2026-12-21 方案 B 上线「H 重开 + 低点反弹 3%」

- 用户「加入 H 加反弹」(回测模式 Q, `journal/2026-12-18-planb-rearm-backtest.md`)。
- 引擎 `scripts/qqq_leap.py:_plan_b_entry` / `_apply_fills`, 执行器 `scripts/qqq_plan_b_execution.py:claim`, 配置 `strategy/qqq_leap.json contract.plan_b_rearm` / `plan_b_rebound`。
- 规则: 空仓且价格回到已用档位上方 → 已用档位只重开一次 (新基准 = 当时所在档); 本轮低点距参考高点 ≥4% 后反弹 ≥3% 买一批, 同一低点一次, 再创低 2% 的新低才再给; 上线时反弹已发生只建基准。
- 测试 35/35 通过 (新增 4 个引擎测试 + 1 个执行器测试)。
- 用实盘账本副本干跑 (QQQ 674.11): 重开生效, 基准第 1 档 → 下一次买入第 2 档 667.76 (距 −0.94%); 本轮低点 608.45 (参考高点之后最低收盘), 反弹已发生 → 只建基准。
- 下一个盘中窗口起生效。
- status: completed
