# Claudeaqos — 每日自动交易系统

通过 Robinhood MCP 接口每日自主交易的系统。策略为 **RSI(2) 均值回归 + 200日均线趋势过滤**,
候选池 = **8 只低价孪生 ETF** (QQQM / IWM / XLK / XLF / XLE / SOXQ / GLDM / TLT) + **100 只个股**
(`screen.py` 周度筛选, 防御层强制: 财报回避 / 异动过滤 / 行业上限; 2026-07-21 起并入实盘);
同时纳管账户存量持仓 (保护性止损 + 弱势轮动换仓)。

实盘账户 **802095265** (`mode=live`), 唯一允许操作的账户 (CLAUDE.md 红线 1)。

## 架构

```
定时调度 (claude.ai Routine)      决策 (本仓库, 确定性)              执行
每交易日唤醒常驻会话         →   scripts/daily.py 调各引擎      →   会话 + Robinhood MCP
  10:45 / 15:20 / 17:45 ET        signals / weekly_calls /          review → place → 回写 state
  周一另有 13:00 (刷股票池)        momentum / overnight ...          journal git 提交, 全程可审计
```

- **买卖信号 100% 由确定性代码产生**, AI 只负责取数、执行、记录 (CLAUDE.md 红线 2)。
- **拆分式双段跑** (2026-09-10 起): 15:20 ET 收盘前关键路径出信号+出场+买入; 17:45 ET 收尾跑
  纸面轨道+行情核对+journal+战报。收盘前若挂掉, 17:45 自动 fail-safe 退化为完整主跑。

## 每日节奏

| 时刻 (ET) | 窗口 | 干什么 |
|---|---|---|
| 10:45 | 晨间核查 | **条件式**: 残单回收 + T+1 官方收盘核对; 无事静默 |
| 13:00 (周一) | 周度股票池刷新 | 刷 `universe.json` 100 只, **必须在 15:20 前 finalize** |
| **15:20** | **收盘前主跑** | 信号 → 出场卖单即时成交 → **买单即时成交** |
| 17:45 | 收盘后收尾 + 战报 | 纸面轨道 + 行情核对 + journal 回写 + 发当日战报 |

详细唤醒词见 `strategy/routines.md`; 执行契约见 `strategy/playbook.md`。

## 策略规则 (现行值, 以 `strategy/config.json` 为准)

| 环节 | 规则 |
|---|---|
| 入场 | 收盘 > SMA200 且 RSI(2) < 10, 按 RSI 从低到高选 |
| 出场 | 收盘 > SMA5 或 RSI(2) ≥ 65; **止损 −7%** (2026-08-07 由 −5% 上调, 1013 笔扫描依据); 持仓 ≥10 交易日强平 |
| 仓位 | **单仓 = 净值 10%**, 槽数与每日新开数**均不限** (现金即节流阀, 2026-08-06); `min_cash_reserve_usd` $5 |
| 加仓 | 已持仓收盘 ≤ 加权均价 ×(1−3%) → 补一档, **每票最多 2 档 = 单票敞口上限 20%** (2026-08-07) |
| 存量持仓 | 跌破纳管价 −7% 保护性止损; 盈利且反弹到位止盈; 需要资金时按最弱者轮出 / 加速清理 (每日≤3只) |
| 防御层 | 财报黑窗 7 日 · 近20日单日异动 ≥8% 跳过 (财报上涨跳空豁免) · **同行业持仓上限 3 只** · ETF 池豁免 |
| 宏观 | VIX ≥ 30 暂停**新开仓** (止损/出场任何时候照常) |
| 熔断 | 净值从高水位回撤 ≥10% → 全面停止, 等用户人工决定 |

## 下单协议 (CLAUDE.md 红线 9)

**`execution.mode = auto_buys`** (2026-10-12 起, 取代 2026-07-20 起的 `semi_auto`):

| 订单类型 | 无人值守会话 |
|---|---|
| 出场 / 止损 / 兜底卖单 | ✅ 自动 review → place (一贯如此) |
| **正股新买入 + 加仓** | ✅ **自动 review → place** (2026-10-12 用户「以后不用我回复执行了, 你直接执行」) |
| 换仓 / 加速清理卖单 | ✅ 自动 review → place |
| **期权开仓 (buy_to_open)** | ✅ **自动 review → place** (2026-10-12 用户应用 `autoMode` 改动后实测放行; **仅单腿**) |
| 期权出场 (sell_to_close) | ✅ 自动 (同上) |

**不因 auto_buys 而改变的约束**: 订单逐字段来自引擎输出, 不得增减缩量 (红线2) ·
所有上限仍是上限 (红线3) · **防杠杆闸**: 买单以实时 `min(buying_power, cash)` 为上限,
超出整单跳过不缩量, **绝不动用借来的钱** · 跨轨道资金优先级 = 期权优先。

🛟 **fail-safe**: 买单 `place` 若被平台分类器拦截 → **不重试**, 退回写 `state/pending_orders.json`
并通知用户, 由用户回「执行」按 playbook 4C 消费。**绝不因被拦而丢单。**

📢 **报告义务**: 取消「执行」= 用户失去下单前的一票否决点, 故成交后**必须立即发执行报告**,
并点名所有旗标项 (新闻红旗 / 同因子敞口 / 财报黑窗失效 / 防御层拦单), 让用户能**事后**处置。

### 期权只能用单腿

| 形态 | place | 说明 |
|---|---|---|
| **单腿** | ✅ 通 | 2026-10-12 用户应用 `autoMode` 改动后实测放行 (改完**当场生效**, 不需重启会话) |
| 多腿价差 | ❌ | **Robinhood API 400** — "Multi-leg options orders aren't supported in Robinhood agentic accounts yet" (2026-08-15 / 08-21 两次实测)。这是平台能力限制, 与授权无关 |

⚠️ 期权开仓自动化后用户**失去了每张期权的事前一票否决**, 故 2026-10-12 用户定下
`contract.max_premium_per_contract_usd` = **$5,000** (长 call 可亏 100% 权利金, 这是唯一的单笔规模闸)。
该上限只能由用户改 (红线3)。

## 用户控制

- **急停**: 把 `strategy/config.json` 的 `enabled` 改成 `false`, 或把 `state/positions.json` 的
  `halted` 改成 `true`, 或在 claude.ai 暂停 Routine, 或直接对 agent 说停。
- **调参**: 改 `strategy/config.json` 即可, 次日生效。风控上限 (仓位/单量/熔断) **只能由用户改**,
  会话不得自行调整 (红线3)。
- **一票否决**: auto_buys 下买单当场成交, 否决权从"事前"变为"事后" —— 看完执行报告告知卖出即可。
  期权开仓仍保留**事前**否决 (因为要你在 App 里按)。
- **审计**: 每天的信号、订单、成交、净值都在 `journal/` 里, git 历史即完整交易记录。

## 轨道一览

| 轨道 | 环境 | 状态 |
|---|---|---|
| RSI-2 均值回归 (主策略) | 实盘 | ✅ active |
| 隔夜均值回归 | 实盘 | ⏸ 入场暂停 (2026-07-21), 出场/兜底照常 |
| 周度期权实盘实验仓 | 实盘 | ✅ active·机会主义 (2026-10-12 换 `single` 深ITM 买call) |
| 挑战者影子验证 | paper | ⚠️ 验证中但**口径污染未解**, 指标暂不可用于晋级 |
| 周call 摩擦实测 | paper | ✅ active |
| 周度动量轮动 | paper | ✅ active |
| 备兑开仓 overlay / 个股防御实验 / 隔夜A/B学习 | paper | ⏸ 暂停 |

各轨道开关与完整注记见 CLAUDE.md「轨道状态总览」。

## 数据源集成状态

| 数据源 | 用途 | 状态 |
|---|---|---|
| Robinhood MCP (cash_printer) | **当日实时报价** + 下单 + 官方收盘 | ✅ 使用中 |
| Alpaca paper API | 市场时钟/假期日历 + 历史日线 (SIP) + 纸面执行 | ✅ 使用中 (**仅 paper 环境**, 红线7) |
| FRED API | 宏观: VIX + 收益率曲线/信用利差 (后两者仅展示) | ✅ 使用中 |

⚠️ **行情口径**: 历史日线走 Alpaca `EQUITY_FEED=sip`; **当日决策价必须走券商
`get_equity_quotes`** —— `integrations.py quotes` 是 `delayed_sip` 延迟 15 分钟, 盘中不可用。
期权链仍是 `feed=indicative` (OPRA 需签协议), 点差闸读的不是交易所真实 NBBO。

## 密钥管理

- 任何 key/secret 一律不写入仓库 (`.gitignore` 已拦截常见密钥文件; CLAUDE.md 红线5)。
- 代码统一从环境变量读取, 约定名称:
  - `ALPACA_API_KEY_ID` / `ALPACA_API_SECRET_KEY` — Alpaca paper API
  - `FRED_API_KEY` — FRED API
- 注入位置: **Claude Code 云会话** (本系统运行处) → claude.ai/code → 该环境的设置 → Environment variables。

## QQQ V2 方案 B

方案 B 用前 20 个完整交易日的最高价初始化参考高点，并记录首次观察时已达到的回撤档位。
首次观察只建立基准，随后以当日券商报价相对参考高点每回撤 2% 为一档，跨过多档时只选
最深的新档。只有日线创更高点才上调参考高点并重置档位。某档至少成交一张才消耗该档，
允许同一信号的其余期限成交。当日该档首张成交后，只要现价仍在同一档（同一参考高点），引擎输出 `continuing: true`
与 `open_tenors`（未认领、未成交的期限），执行器只认领这些期限；隔日不续买。

**H 重开 + 低点反弹（2026-12-21 用户「加入 H 加反弹」，配置 `contract.plan_b_rearm` / `contract.plan_b_rebound`）**：
同一参考高点下，空仓（账本无持仓、无未了结买单）且价格回到已用档位上方时，已用档位**只重开一次**：
新基准 = 重开那一刻所在档，之后只买更深的新档（意图键 `buy:<高点>:e1:<档>:<期限>`）。另在本轮回撤低点
（参考高点之后的日收盘与各窗口报价的最低值）距参考高点 ≥4% 后，价格比低点反弹 ≥3% 买一批（张数/期限/选档与档位信号相同，
意图键 `buy:<高点>:L<低点>:<期限>`，消耗记在账本 `plan_b_rebound`）；同一低点只给一次，要再创比上次低点低 2% 的新低才再给。
上线时反弹已经发生只建基准不买。档位信号优先于反弹信号。回测见 `journal/2026-12-18-planb-rearm-backtest.md`。

每次信号的三张单分别以 90、180、365 日为期限目标，Delta 目标 0.30，允许范围 [0.25, 0.35]。
保留原有到期带、点差阈值和资金优先级（180 → 90 → 365）。资金不足时逐单整张跳过。

### 离线验证

```sh
python3 -B -m unittest discover -s tests -v
python3 -B scripts/daily.py --plan-only \
  --qqq-plan-b-ledger /tmp/qqq-sim-ledger.json \
  --qqq-plan-b-bars /tmp/qqq-bars.json --quotes /tmp/qqq-quotes.json \
  --leap-chain /tmp/qqq-chain.json --workdir /tmp/qqq-plan-b \
  --date 2026-12-07 --portfolio-value 20000 --buying-power 15000 --cash 10000
```

日线沿用 `integrations.py bars` JSON 结构，须含 `high`。省略 `--leap-chain` 只计算取数窗口。
输出 `qqq_plan_b.json` 标记为模拟。模拟回写使用 `qqq_leap.py apply --plan-b`，账本须在仓库外。
要跨次测试基准恢复，可用 `qqq_leap.py window --plan-b --record-plan-b-observation` 在同一本
模拟账本记录参考高点和首次档位。`daily.py --plan-only` 只读账本。

### 实盘接入

在运行 Routine 的宿主连接 Robinhood `cash_printer`。先用只读能力验证 `get_accounts`、
`get_portfolio`、`get_option_positions`、`get_option_orders` 和含 Delta 的期权报价。
核对账户、现金、逐 OCC 持仓张数及未完成的 GTC，再验证 Alpaca 的 QQQ 日线含最近 20 个完整交易日的
`high`。如有未对齐的持仓或成交，先沿用现有对账流程处理。

通过上述核对后，在 `strategy/qqq_leap.json` 明确设置 `plan_b_live: true`，由 `daily.py` 将
QQQ 阶段切换到方案 B。驱动器继续提供资金占用和回写命令。开仓要求提供实时 `--cash`。
正常运行时 `window` 会将参考高点及首次档位保存到现有账本的 `plan_b_observation`，下次
运行须恢复同一账本。首次切换时核对该字段和日志中的 `plan_b_initial_baseline`。
时间止损仍为 20 个交易日，到期保护仍为剩余 30 个日历日。启用该入口会改变现有 Routine
下一次交易计算，应先核对宿主使用的提交和执行流程。

方案 B 使用 `Main` 上的 `state/qqq_leap_positions.json`。每轮以远端最新账本为准。仅从实际
执行订阅的任务提交券商订单。提交前，先在同一本账本保存本次意图及固定的 `ref_id`，并确认
GitHub 已接受更新。入场意图按参考高点、回撤档位和期限去重。用当前文件 SHA 更新，或从当前
`Main` 提交并正常快进推送。若并发更新或无法确认保存成功，先重新读取并对账，当轮不发新单。
公开账本只记录策略状态、订单意图、必要的券商订单标识及成交，不写账户凭据、账户号或现金余额。

若订单提交结果不明，保留原意图及 `ref_id`，先查券商订单和成交。出现相同合约、相同方向的
存续订单时先核实。无法确认状态时停止该合约的新增操作。成交回写及 GTC 更新均以券商确认的
状态为准。

每轮在临时目录以远端账本副本运行 `scripts/qqq_plan_b_execution.py`。生成订单前用
`--ledger <副本> claim --plan <signal.json> --snapshot <对账快照> --instrument <选中合约> --role <角色> --index <序号>`。
角色是 `buy`、`take_profit` 或 `protective`，序号从 0 开始。快照使用同一已验证账户，包含
`account_number`、`observed_at`、`plan_quote_at`、`session_date`、`regular_session`、以 OCC 为键的
`positions`、含券商订单 `id`、`option_id` 和 `side` 的 `working_orders`、`cash`、`unleveraged_buying_power`、
`reserved_buy_premium` 和 `order_fee_reserve`。现金和报价快照仅在临时目录使用。
优先使用同一脚本的 `snapshot --raw <原始响应文件> --out <对账快照>` 生成快照。原始文件含
`account_number`、`clock`、`quote`、`portfolio`、`positions`、`orders`、`instruments`。
`clock` 是 Alpaca 交易时钟响应，其他数据来自所选 Robinhood 账户的工具响应。`positions`
和 `orders` 是从第一页开始的全部响应页数组，不能按标的过滤未结订单，否则会漏算资金占用。
`instruments` 是当前非零 QQQ 持仓的合约详情响应。没有 QQQ 持仓时用 `{"data":{"instruments":[]}}`。
快照检查交易时段、报价时间、分页完整性，并从各未结借记单派生资金预留。

收到 `claim` 后，先以当前 GitHub 文件 SHA 更新正式账本，再使用其中的 `broker_order`。
提交回执或随后查到的订单交给 `--ledger <副本> reconcile --key <意图键> --receipt <回执>`。
回执包含同一券商账户的 `account_number` 和原始 `order`。仅对本轮直接收到的同一笔提交
响应加 `--submission-response`。查询、预检和成交回写继续使用券商的原始订单及成交 ID。
对账后的账本仍以当前文件 SHA 写回。成交落账后重新生成当前计划，再认领 +30% GTC 止盈。
同一合约已有一个已对账的有效 GTC 止盈时，新的买入档仍可买入。新增买入成交后，先对账旧止盈单并确认撤单，
再按合并后的实际加权成本和可卖张数挂新的 GTC。同日较早档位的已认领买单晚成交时，成交照常记账，已消耗档位不回退。

实盘回写使用 `qqq_leap.py apply --plan-b-live`。开仓成交使用当日信号上下文，每笔成交须带有
可重复取得的 `fill_id`。使用券商成交唯一标识，不能每次对账重新生成 ID。GTC 成交按实际价格
回写并记录 `reason: take_profit`。同一 OCC 的卖单仍按整仓准备。部分成交时逐笔记入已卖张数，
保留剩余持仓及未结订单，后续下单以券商确认的状态为准。

`gtc_targets` 表示目标挂单。成交回写后，按实际成交价（同一 OCC 合并时按加权均价）
乘 1.30，再向上取整到分，为对应数量维护常规交易时段的限价 GTC。每个窗口先核对券商挂单和
成交，避免重复挂单。保护性出场标记 `requires_gtc_reconciliation` 时，先处理已成交记录，并确认
原 GTC 已解除占用及当前可平数量，再处理剩余仓位。若保护性卖单未成交，按最新仓位恢复止盈 GTC。
订单管理由已认证的券商会话执行，Python 引擎负责计算和回写。

## 风险声明

历史规律不保证未来收益, 本系统可能亏损。这是用户自有账户上的自动化工具, 不构成投资建议。
