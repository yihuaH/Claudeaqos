# 2026-12-10 方案 B 张数随净值放大 (用户授权)

- 用户原话: 「10k起步，每多5k多买一张」→ 澄清「$15k 时 180 天买 2 张，$20k 时 180 和 90 各两张，$25k 90 180 365 各两张」。
- 规则: 每信号总张数 N = 3 + floor((净值 − 10000) / 5000), 最少 3; 按 180→90→365 轮流分配配额。
- 资金闸按张逐轮判, 买不起的那张跳过、后面继续; 每个期限一张订单, 执行时现金不够整单跳过不缩量。
- 改动: `scripts/qqq_leap.py` (signal 配额分配 + apply 按合约累计张数), `scripts/qqq_plan_b_execution.py` (允许 contracts ≤ quota, context 带 contracts), `strategy/qqq_leap.json contract.plan_b_sizing`。
- 测试: `tests/` 28 项全过, 新增配额 (净值 10571/14999/15000/20000/25000/30000/6000)、按张资金闸、2 张成交回写与超量拒写、执行器 2 张下单+GTC 2 张、超配额拒单。
- 当前净值约 $10.6k → 仍为每期限 1 张; 净值 ≥ $15k 才开始加张。
- 回测 (`strategy/proposals/qqq-planb-sizing-scale.py`, 近 3 年): 年化 +164%~+271% vs 现行 +76%~+106%; 盯市最大回撤 −62%~−67% vs −24%~−40%。

- status: completed
