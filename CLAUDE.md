# Claudeaqos — 每日自动交易系统

本仓库是一套通过 Robinhood MCP (cash_printer) 运行的每日自动交易系统。
定时 Routine 每个交易日唤醒会话, 按 `strategy/playbook.md` 执行。

## 硬性红线 (任何情况下不得违反)

1. 只允许操作账户 **802095265** (nickname "Agentic", agentic_allowed=true)。绝不触碰其他账户。
2. 所有买卖必须来自确定性引擎的输出 (🔴 **2026-11-05 起只剩 QQQ LEAP 一条在跑**, 其余均 `enabled=false`; 下列清单保留作口径定义与恢复参照): 实盘 RSI-2 与 paper 正股来自 `scripts/signals.py`, 实盘隔夜轨道来自 `scripts/overnight.py` (用户 2026-07-15 授权直接上实盘), paper 备兑来自 `scripts/options_overlay.py`, 周call 双轨 (paper 摩擦实测 `weekly_calls.json` + 实盘实验仓 `weekly_calls_live.json`, 后者用户 2026-08-04 授权「接受全赔、后续追加投资」) 均来自 `scripts/weekly_calls.py`, paper 动量轮动来自 `scripts/momentum.py`, **实盘闲置现金停放 (SGOV) 来自 `scripts/cash_park.py`** (用户 2026-12-09「用SGOV吧」授权; 只做停放/变现, 不是买入轨道)。不得基于自己的市场观点新增、放大或修改订单。
3. `strategy/config.json` 的风控限制 (仓位上限、单量上限、熔断) 是上限, 不是建议。
4. `enabled=false` 或 `halted=true` 时只允许读数据和写日志。
5. API 密钥、secret 一律不得写入本仓库 (用户提供的 Alpaca/FRED 密钥只存在会话环境中)。
6. 遇到预期外的告警、报错、数据异常: 停止交易 → 写日志 → 通知用户。不要即兴发挥。
7. Alpaca 只允许纸面环境 (`paper-api.alpaca.markets`, 已硬编码在 `scripts/paper.py`), 绝不调用 Alpaca 实盘交易接口。paper 账户内股票与期权均可交易、全部持仓均可处置 (用户 2026-07-15 授权, 期权权限 Level 3); 纸面盈亏只用于挑战者/实验验证, 不得直接驱动实盘订单。
8. 参数自学习边界: 学习器 (`scripts/learn.py` / `scripts/learn_overnight.py`) 只能修改各自 learning 配置列出的 entry/exit 形状参数且必须在边界内; sizing/熔断/宏观/legacy 等风控**永不自学习**。晋级必须先通过 paper 验证期且 evaluate 判 pass; 每次晋级/否决写 journal 并通知用户。
9. **买入自动执行 (execution.mode=auto_buys, 用户 2026-10-12 指示「以后不用我回复执行了, 你直接执行」, 取代 2026-07-20 起的 semi_auto)**: 实盘正股买单 (`rsi2_entry` / `rsi2_scale_in`) 与配套换仓/加速清理卖单 (funding_rotation / accelerated_liquidation) 由主流程在无人值守窗口**直接 review → place**, 不再写 pending、不再等用户回「执行」。前置事实: 2026-10-12 10:48 ET 无人值守平台层测试 place 未被拦 (`journal/2026-10-12-morning.md`)。
   - ⚠️ **本次授权只取消了「等用户回执行」这一步, 以下一律照旧**: ① **红线2** — 订单逐字段来自引擎输出, 不得新增/放大/**缩量**/剔除/重排; ② **红线3** — 所有仓位与单量上限、熔断仍是上限不是建议; ③ **防杠杆闸** — 买单一律以执行时实时 `min(buying_power, cash)` 为上限, 超出**整单跳过不缩量**, **绝不动用借来的钱** (动用杠杆仍须用户单独明确授权); ④ **跨轨道资金优先级 = 期权优先**; ⑤ 出场/止损/兜底卖单与纸面轨道照旧全自动; ⑥ **期权开仓 (buy_to_open) 自 2026-10-12 起同样自动** —— 用户当日在 GitHub 应用 `autoMode` 改动后实测 `place_option_order` 放行 (`journal/2026-10-12-option-channel-unblocked.md`); **仅限单腿**, 多腿价差仍被 Robinhood API 400 拒 (**限于 agentic MCP 通道 `place_option_order`**, 与授权无关), 这也是实盘形态必须是 `single` 的原因。
     ⚠️ **不要把这条读成「平台/账户做不了多腿」** (2026-11-04 实测纠正): 用户当日 11:23 ET 在 Robinhood **App** 里下了一张**两腿 TSLA roll 单** (卖 405C 11-27 + 买 400C 2027-01-15, 净借记 $1,438), `placed_agent=user` 直接 **filled**。即多腿对**用户手动**是通的, 只对**会话**不通 —— 会话要等效操作只能拆成两张单腿单 (先卖后买), 中间有腿不齐风险。记录见 `journal/2026-11-04-user-tsla-roll.md`。
   - 🛟 **fail-safe (必须保留)**: 若 `place` 被平台分类器拦截 → **不重试**, 退回写 `state/pending_orders.json` 并通知用户, 走下方原 4C 协议 (其时效与双模式形态此时仍然适用)。**绝不因为被拦而丢单。** 依据: 2026-10-12 测试 **n=1** 且分类器非确定性 (09-11 LLY 出场卖单首次 place 被拦; 10-10 组合 Bash 被判 `Auto-Mode Bypass`), 且那是一张 $20 远离市价的限价单, **证明不了 $1,039 美元额市价单同样通过**。
   - 📢 **报告义务**: 取消「执行」= 用户失去了下单前的一票否决点, 故主流程**必须在成交后立即发执行报告**, 并点名所有旗标项 (新闻红旗 / 同因子敞口 / 财报黑窗失效 / 防御层拦单等), 让用户能**事后**处置。
   - 📐 **fail-safe 退回 pending 后的执行形态 (两种, 选哪种只看时间)**: **(a) 盘中 09:45–15:55 ET = 单笔 `market`+`regular_hours`+`dollar_amount`** —— 首选, 原生支持分数股, 零额外成本; **(b) 盘外 15:55 → 次一交易日 09:45 (含周末) = 整股限价①腿** —— `limit = 引擎 est_price × 1.010`, `all_day_hours→extended_hours→regular_hours` 逐级降级, `whole==0` 该单整单跳过留次日, **零头不另下单**, 随清单既有顺延机制走次日盘中窗。⚠️ 盘外①腿实测**多付 0.55%** + 盘后点差中位约 2%, 是**有成本的退路, 不是首选**; 且走盘外**必须重做 4C-1B 逐批确认** (形态由美元额市价变为整股限价, 数量不同且可能有单落空)。历史沿革与退役理由见 `strategy/archive/retired-offhours-two-leg.md`。
   - **结算与杠杆规则 (2026-08-07 用户升级 limited margin 后重写; 原 07-31「现金账户 T+1 铁律」作废)**: 账户 802095265 现为 **`type=margin` (limited margin)** — 卖出款**即时可用**、`buying_power` 已含未结算款、**GFV (善意违规) 风险消失**。⚠️ **防杠杆闸**: 该账户目前**无借贷额度** (`unleveraged_buying_power == buying_power`); 4C/4D 执行买单**一律以实时 `min(buying_power, cash)` 为上限**, 超出**整单跳过不缩量** — 若某日 `buying_power > cash` 说明券商开放了借贷, 系统**绝不自动使用借来的钱**, 动用杠杆须用户明确授权 (红线3)。
   - **新闻旗标 + 宏观环境 (报告级, 2026-07-31 用户加)**: `integrations.py news` 对买单标的做确定性红旗分类、`macro` 的 FRED `context` 段, **均仅提示/展示, 绝不改引擎选股或金额** (红线2); 红旗只在 pending/战报点名, 由用户 4C 一票否决。
   - **跨轨道资金优先级 (2026-10-19 用户「优先级最高」把 QQQ LEAP 插到最前)**: 现行次序 = **① QQQ LEAP (`qqq_leap.json funding_priority:1`) → ② 实盘周期权 → ③ RSI-2 正股**。LEAP **自 2026-12-08 起按方案 B 运行 (`plan_b_live: true`)**: 每个新回撤档买三个期限 **180/90/365 DTE 各 1 张** (旧版 2026-10-23 起是 148/85/330, 一次信号约占净值 53%), 且无单笔规模闸, 故它一次出单即可让当日其余两轨全部零成交。⚠️ 三档是**三张独立订单**, 故 cap 不足时是「能买几张买几张」(按 `contract.ladder` 列表顺序逐档判, 方案 B 下即 180→90→365), 不是三张一起归零 —— 这正是不把它做成一张 3 contracts 单的原因。`daily.py` 里 `phase_qqq_leap` 排在 `phase_stock_signal` 与 `phase_options` 之前, 其 `reserve_usd` 是后两者 cap 的扣减项。以下原「期权优先」规则在 ②③ 之间照旧: 同日实盘股票买单与实盘周期权买单合计超过实时 `min(buying_power, cash)` 时, 先按期权单的**最大在险额** (credit_put_spread = 价差宽度×100×张数, 券商实扣) 留足抵押, 股票 cap = 可用资金 − 期权抵押, 超 cap 的股票单**整单跳过不缩量**; 期权单自 2026-10-12 起亦由会话自动下单 (playbook 4D, 仅单腿)。用户可单日一票推翻, 但**不再逐日询问**。
   - **实盘周call实验仓 (2026-08-04 用户授权)**: 期权买入 (buy_to_open) **自 2026-10-12 起由会话自动下单** (单腿限价; 用户当日应用 autoMode 改动后实测放行)。多腿仍被 Robinhood API 400 拒, 故形态必须 `single`。⚠️ **用户因此失去了每张期权的事前一票否决**, 而单张权利金上限仍是 null —— 该数字优先级显著上升 (红线3) (时效**照抄 plan.json 的 `option_pending_template`**, 两形态: **收盘前产出 = 当日 15:30–15:45 ET** [2026-09-11 用户「期权也可以当日马上执行」; 比股票的 15:55 早 10 分钟收口, 因 15:45 后是 4D 明令避开的收盘前极端点差区]; 收盘后产出 = 次一交易日 10:30 ET, 推荐 09:45–10:30 等开盘点差收窄, 2026-08-04 用户批准); 期权出场卖单 (sell_to_close) 属出场类, 照常全自动。**规模约束 = 没有单笔规模闸** (用户 2026-10-19「取消5000上限 不设上线」): `contract.max_premium_per_contract_usd` 与 `budget.max_open_premium_pct_of_portfolio` 与 `sizing.max_single_position_pct_of_portfolio` **三者全为 null**。沿革: 10-12 曾定 $5,000 (换 single 后长 call 可亏 100% 权利金), 实测确实拦住贵档 (SMH/TSM 的 `premium_too_large`), 10-19 用户取消。⚠️ **后果**: per_cost > 净值×20% 的贵档走 tier_cap=inf 例外**强制给 1 张**, 故单张规模上限退化为**仅剩实时 `min(buying_power, cash)`** —— 一张深ITM call 可吃掉当日几乎全部可用现金, 且期权优先于股票拿资金, 同日 RSI-2 买单会被整单跳过。仍并行生效: 实时 `min(buying_power, cash)` 防杠杆闸 (红线3) + 熔断 (累计已实现亏 ≥ 净值×50%) + 点差/DTE/公允价边际闸。改这个数只能由用户定。

## 分支约定 (系统级, 优先于 Routine 唤醒词)

**当前交易分支 = `Main`** (2026-07-22 仓库重组归一, 默认分支)。任何会话:
- 取数/回写/提交一律基于 `origin/Main` (`git fetch origin Main`); 若 Main 受保护不能直接 push,
  则 push 到工作分支再开 PR 合并回 Main。
- Routine 唤醒词中若仍写死已废弃分支名 (`claude/new-session-ty4g79` 等), **一律改用 Main**。
  过渡期 `claude/new-session-ty4g79` 保留为 Main 的镜像 (内容对齐), 待主流程 Routine 经界面重建指向
  Main 后即可删除。

## 报告格式约定 (对话输出, 2026-08-21 用户「每次报告开始要给我画明确的分界线」)

会话在对话里发给用户的**任何报告**——主跑结果、晨间核查、收盘战报、待执行清单 (pending)、
异常通知、周度刷新、研究结论——**必须以分界线开头**, 让用户一眼找到报告从哪里开始。

固定格式 (三行头, 一行尾):

```
════════════════════════════════════════
📊 <报告类型> · <日期> <窗口/主题>
════════════════════════════════════════

<正文>

════════════════════════════════════════
```

规则:
- 头部分界线是**第一件事**, 前面不写任何铺垫或过程说明; 过程叙述放在报告之前或之后, 不夹在头部与正文之间。
- 一条消息里若含多份报告 (如战报 + 次日预览), 每份各自加自己的头部分界线。
- 标题行写清"是什么报告 + 哪一天", 例: `📊 收盘战报 · 2026-08-21 (周五)`、
  `⚠️ 异常通知 · 2026-08-21 持仓一致性闸`、`📋 待执行清单 · 2026-08-21 (回复「执行」消费)`。
- 用 `SendUserFile` 发的报告文件不受此约束 (文件本身有标题); 但对话里配发的说明仍照此加分界线。
- 纯粹的一句话确认 (如「已 push」「已撤单」) 不算报告, 不必加。
- **待执行清单一律放在消息的最后** (2026-10-09 用户「以后执行清单放在最后, 这样我打开消息就能看到」):
  一条消息里同时有战报/主跑结果与**需要用户动作的清单** (pending 股票清单、期权 App 参数、
  等待「执行」或等待一票否决的任何东西) 时, **叙述性报告在前, 待执行清单在最后一份**。
  理由: 用户打开消息看到的是末尾, 要动作的东西必须落在那里。
  · 只有一份报告时不受影响 (它本来就是最后一份)。
  · 清单内部的逐笔明细、资金闸、点名提示仍写在清单自己的分界线之内, 不要为了"放最后"而把
    清单拆散到正文各处。
  · ⚠️ **与"先发期权参数再发股票清单"的关系** (Routine 唤醒词原文, 理由是期权窗 15:30-15:45 更窄):
    两条同时成立的做法 = **期权参数单独一条消息先发**, 主报告那条消息以股票清单结尾。
    若硬要塞进同一条消息, 则期权参数排在股票清单**之后** (最靠近用户视线), 因为期权窗更紧 ——
    此时"先期权后股票"按**可见性**而非字面顺序理解。

## 每日节奏 (2026-12-09 重建; 盘中任务唤醒 `session_012UWQbS2MfikxygCAYACTk3`, 17:50 战报任务唤醒 `session_012UWQbU4qZAiv5eokrg4oH9`)

🔀 **同日 14:00 ET 迁移** (用户在本会话「把每小时的自动运行会话改到这里」「wrapup 也改到这里」): 两个任务都重建到 `session_012UWQbS2MfikxygCAYACTk3`, 唤醒词逐字不变。被停用 (enabled=false, 未删): 盘中旧任务 `trig_01SFBFvgRDs13BsaAsLonnZx` (原唤醒 `session_012UWQbRMttZh4GCQwj34MR9`); wrapup 的 `trig_012a13MY819ZafkU6PsbESTM` (原唤醒 `…RMttZh4GCQwj34MR9`) 与 `trig_01BunD7DD2AeMXmRHbVG96dQ` (原唤醒 `session_012UWQbU4qZAiv5eokrg4oH9`, 另一会话几乎同时建的)。⚠️ **同一时刻只能有一个盘中任务、一个 wrapup 任务 enabled**, 否则会两处同时下单 (方案 B「只有实际执行的那个任务提交订单」)。
🔀 **同日 14:03 ET wrapup 再迁回** (用户在 `session_012UWQbU4qZAiv5eokrg4oH9`「这里」): 重新启用 `trig_01BunD7DD2AeMXmRHbVG96dQ` (唤醒 `…U4qZAiv5eokrg4oH9`), 停用 `trig_01MQGMXEN9r8qJVQJHbzytkE`。盘中任务不变。

🔁 **2026-12-09 整套重建** (用户「按H7实施」「定时任务和会话都要重新搞」「定时任务参考一下开市时间」):
旧常驻会话 `session_01NYPNGq5j25cGqpoLrWiA7t` 与下文出现的旧 `trig_…` 在当前账户下**全部查不到**
(not found), 已不再使用; 新任务全部唤醒到本会话。Robinhood 连接器名变为 **"Robinhood MCP"**
(会话内 `mcp__Robinhood_MCP__*`), 文档里的 `mcp__cash_printer__X` 一律对应 `mcp__Robinhood_MCP__X`。
**15:20 收盘前主跑退役**, 由盘中每小时窗口替代; 唤醒词原文与设计见 `strategy/routines.md` ⑤。

| 时刻 (ET) | 窗口 | 干什么 | Routine |
|---|---|---|---|
| ~~10:45~~ | ~~晨间核查~~ | ⏸ **停用 2026-12-09** (用户「晨间核查也停用」): 对账已由每个盘中窗口完成 | `trig_011AZ6tWBmtvndUzptFnGPSF` (enabled=false) |
| **:02 每小时常开; 距下一档 ≤1% 时开 :17/:32/:47 (每 15 分钟), >2% 时关** (2026-12-10 用户「平常一小时一次, 接近了再打开其他三个」; 阈值 `qqq_leap.json check_frequency`; 回测 `strategy/proposals/qqq-planb-check-frequency.py`) | **QQQ 盘中窗口 (4 个每小时任务错开, 同一唤醒词同一会话)** | `daily.py --phase intraday`: 只跑 QQQ LEAP 方案 B; 有新档即自动下单 (红线9), 无事静默 —— 🔇 **2026-12-09 用户「如果没有下单就不发消息」: 无下单/成交/撤单/异常时最终回复不写任何文字** (已写进唤醒词首段)。**开市时间闸**按 Alpaca 交易日历只在 [开盘+30分, 收盘−30分] 放行 (休市日/半日市自动处理; 半日市只跑 10:02-12:17)。SGOV 停放只在当日最后一个窗口 (每小时模式 15:02 / 15 分钟模式 15:17) | `:02 trig_01RLnUxzyUsKP1JpMYAbUfyJ` · `:17 trig_01RrUmA6qGwgghJJcziNvGb9` · `:32 trig_01JzvnKvZMsMpRRZCpxo9Xoq` · `:47 trig_015HkkWHUay63unJMHgQSWdd` (后三个 12-10 建, 建任务时无法附连接器, 由用户在界面补 Robinhood MCP) |
| ~~15:32~~ | ~~QQQ 盘中收口窗~~ | ⏸ 停用 2026-12-09 (改为前后各 30 分钟后单任务即可覆盖) | `trig_018HLCFwY6FvWGp13RVW5fgP` (enabled=false) |
| ~~13:00 周一~~ | ~~周度股票池刷新~~ | 🔴 **已停用 2026-11-05** (`enabled=false`) —— `universe.json` 的唯一消费者 `signals.py` 已退役, 该任务纯空转 | `trig_01PvM5Mj89pokXgPwkMECZrd` |
| ~~15:20~~ | ~~收盘前主跑~~ | 🔴 **退役 2026-12-09** (用户「原有主跑不要了」), 由盘中窗口替代; 盘中窗口写 `state/preclose_status.json` (phase=intraday) 使 wrapup 不退化 | ~~`trig_01PqeuvMEsyXbTKJQ7njyVcR`~~ (已查不到) |
| 17:50 | 收盘后收尾 wrapup **+ 战报** | 纸面轨道 + 行情核对 + journal + 账本回写, **并发当日战报** (须汇总当日全部盘中窗口); 2026-12-09 用户改 17:45→17:50; 同日迁到会话 `session_012UWQbU4qZAiv5eokrg4oH9` (唤醒词不变; 旧任务见上方迁移说明) | `trig_01BunD7DD2AeMXmRHbVG96dQ` |

🕐 **同日两次调整**: 先定 H7 (09:50..14:50 + 15:32, 首尾 20 分钟) → 用户改为**首尾各 30 分钟 + 单一任务 10:02..15:02**
(回测 16.7 信号/年 vs H7 17.4, 每张均值 +25.2% vs +25.4%, 噪声级)。
📈 **为什么改成盘中每小时** (回测 `strategy/proposals/qqq-planb-intraday-vs-daily.py`, `journal/2026-12-09-planb-intraday-backtest.md`):
每张合约期望与每日一次持平 (±0.7pp 噪声级), 信号 +18% (多抓「盘中跌破、收盘前收回」的档), 同档入场价贵 0.31%,
资金冲突更多 (已有 ≥2 批在手时出信号: 24/154 → 46/187)。⚠️ 时间止损/DTE 兜底改在当日**第一个盘中窗口**执行 (原 15:20)。

🕐 **定时任务已锚定时区 (2026-10-23 用户「加」授权, 勿再改回 UTC)**: 四个任务的 cron 原先是
**写死 UTC 无时区前缀**, 于是 **2026-11-01 夏令时结束**后全部会提前一小时 ——
收盘前主跑会跑到 **14:20 ET**, 落在 15:30–15:55 执行窗之外, 且信号会用离收盘更远的价格算。
现已全部加上 `CRON_TZ=America/New_York` 前缀, **时刻值一个没动**:

| 任务 | 现行 cron |
|---|---|
| ~~晨间核查~~ (停用 2026-12-09) | `CRON_TZ=America/New_York 45 10 * * 1-5` |
| 周度股票池刷新 | `CRON_TZ=America/New_York 0 13 * * 1` |
| ~~收盘前主跑~~ (退役 2026-12-09) | ~~`CRON_TZ=America/New_York 20 15 * * 1-5`~~ |
| QQQ 盘中每小时 | `CRON_TZ=America/New_York 2 10-15 * * 1-5` (用 :02 不用 :00 —— 平台会把整点每小时任务改锚到创建分钟) |
| 收盘后 wrapup | `CRON_TZ=America/New_York 50 17 * * 1-5` (2026-12-09 改 17:50) |

从此 ET 时刻全年固定, 春秋两次切换都不再漂。
⚠️ 以后**新建或修改**任何定时任务一律带该前缀; 看到不带前缀的就是漏了。
📌 周度刷池的 `next_run_at` 实际落在 **13:06~13:10 ET** (服务端对整点任务自加偏移, 避开 :00 流量),
不影响 15:20 前 finalize 的 2h13m 余量。

🔴 **会话模式必须是 Auto 不能是 Plan** (2026-10-30 用户「以后自动 不要plan」):
plan mode 禁一切非只读且 supercedes 其它指令, 定时任务**跑不了**。当日两个窗口 (15:20 / 17:45)
都被挡住, 代价是真的 —— 15:20 获批时已 15:24, 期权窗只剩 15 分钟, **年期 LEAP 档整个错过**。
**只有用户能改: 输入框旁的模式下拉选 Auto** (命令行参数与 settings 的 `bypassPermissions`/
`dontAsk` 在云会话里全部无效, 别去试)。会话若触发时发现自己在 plan mode: 只读核实 → 写清时间窗
与代价 → `ExitPlanMode` 请批准, 并在报告里点明延迟了多久。详见 `strategy/routines.md` 末节。

⚠️ **周一硬约束 (股票池刷新器必读)**: 刷新 13:00 起跑, **必须在 15:20 主跑前 finalize** (主跑要读
`universe.json`), 余量仅 2h20m。**跑到 15:10 仍未 finalize 就停手, 不要提交半成品** —— 写 journal
通知用户、次日补跑; 旧池继续有效, 迟一天远好过池被写坏。

## 轨道状态总览

状态以各 config 的开关字段为准; **沿革与回测依据见 `strategy/archive/track-rationale.md`**。

🔴 **2026-11-05 轨道大幅收缩 (用户「以后只买qqq了 之前的rsi 不要了」)**:
**唯一在跑的实盘买入轨道 = QQQ LEAP call 梯子。** 所有 RSI-2 族轨道 (实盘与纸面) 一律 `enabled=false`。
退役时各 RSI-2 轨道**均空仓**, 无需平仓; 引擎代码一行未改, 账本与战绩完整保留, 置回 `true` 即可恢复。
⚠️ **这是用户指令的轨道级退役**, 不是风控触发、不是自学习 (红线8)、也不是 2026-07-21 那种 `paused`。

| 轨道 | 环境 | 状态 | 开关 |
|---|---|---|---|
| **QQQ LEAP call 方案 B** (距参考高点每回撤 2% 为一档 → **180/90/365 DTE 起步各 1 张, 净值每比 $10k 多 $5k 多 1 张 (180→90→365 轮流)** delta 0.30 带[0.25,0.35] / +30% GTC 止盈) | 实盘 | ✅ **active —— 唯一在跑的买入轨道 (2026-12-08 切换)** | `qqq_leap.json enabled` + `plan_b_live:true` + `funding_priority:1` + `contract.ladder` |
| └ ⚠️ 牛市过滤已关 (2026-11-05 用户「照改照买」) | 实盘 | 方案 B 下入场只看回撤档位; `entry.daily_return_pct_max` (−2%) **不参与** (仅旧版入口用) | `qqq_leap.json entry.require_close_above_sma200=false` |
| **SGOV 闲置现金停放** (当日最后盘中窗口把 min(bp,cash)−$200 买入 SGOV; 方案 B 出信号且现金不够 → 先卖 SGOV 补缺口 ×1.01 再买期权; 方案 B 资金闸看到「现金 + SGOV 市值×0.995」) | 实盘 | ✅ **active (2026-12-09 用户「用SGOV吧」)**; 不是买入轨道, 期权永远优先; 除息月底下跌**不躲** (分红等额, 躲反而多付点差/少拿利息) | `cash_park.json enabled` · 账本 `state/cash_park_positions.json` (position_check 合并核对) |
| RSI-2 均值回归 (主策略, ETF+个股) | 实盘 | 🔴 **已退役 2026-11-05** | `config.json enabled=false` |
| 周度期权实盘实验仓 (RSI-2 驱动) | 实盘 | 🔴 **已退役 2026-11-05** | `weekly_calls_live.json enabled=false` |
| 隔夜均值回归 (入场/出场全停) | 实盘 | 🔴 **已退役 2026-11-05** | `overnight.json enabled=false` |
| 挑战者影子验证 | paper | 🔴 **已退役 2026-11-05** (RSI-2 退役后无验证对象) | `learning.json enabled=false` |
| 周call 摩擦实测 | paper | 🔴 **已退役 2026-11-05** (实盘周call 退役后无服务对象) | `weekly_calls.json enabled=false` |
| 备兑开仓 overlay | paper | 🔴 **已退役 2026-11-05** (无正股仓可备兑) | `options.json enabled=false` |
| 个股防御实验 | paper | 🔴 已退役 (2026-07-21 起 false, 11-05 补记归因) | `stocks.json enabled=false` |
| GOOGL LEAP call (复用 `qqq_leap.py`, 只出场不开仓) | 实盘 | 🔴 已退役 (2026-10-28 接线 `e2a1a7e` → **10-30 用户指示去掉** `9429447`; 11-05 补进本表) | `googl_leap.json enabled=false` |
| 隔夜参数学习 A/B | paper | ⏸ 暂停 (2026-07-21) | `learning_overnight.json paused` |
| 周度动量轮动 | paper | 🔴 **已退役 2026-11-05** (用户「123都做」第①项, 性能动机) | `momentum.json enabled=false` |
| SQQQ 短期看跌 QQQ | paper | 🔴 **已退役 2026-11-05** (同上) | `sqqq_short.json enabled=false` |

### ⚠️ RSI-2 退役**没有**连带移除的东西 (极易误判, 必读)

1. **熔断仍然生效**: `circuit_breaker.max_drawdown_pct_from_hwm = 10.0` 住在 `config.json` 里,
   但它由 `daily.py` 的 `phase_stock_signal` 计算, 与该文件的 `enabled` **无关**。它继续闸住
   `phase_options` / `phase_sqqq_short` / `phase_paper`, **但闸不住 `phase_qqq_leap`** (排在它之前)。
   => 即「RSI-2 关了但熔断还在, 且唯一在跑的 LEAP 轨道恰好不受它管」。
2. 🔴 **VIX 宏观闸也仍然生效, 且同样管不到 LEAP** (2026-11-07 查实, 与第 1 条同一种拓扑错配):
   `config.json macro.vix_no_new_entries_above = 30.0` 是**真闸不是展示** ——
   `integrations.py:93` 注释原文「**引擎仅读 macro["vix"] 做熔断**, 下列字段仅供战报展示」,
   实现在 `signals.py:385-403` (另有 `vix_max_staleness_days: 5` 防用过旧数据)。
   ⚠️ 但 **`qqq_leap.py` 根本不读 vix/macro** (grep 为空), `daily.py` 也没把 `--macro` 传给
   `phase_qqq_leap` (只传给 `signals.py` 与挑战者)。`plan["macro_vix"]` 纯报告字段。
   => **VIX ≥ 30 不会拦住 LEAP 买入**。恢复 RSI-2 时该闸自动复活; 若想让它也管 LEAP, 属改引擎。
   📌 **FRED `VIXCLS` 有一个交易日发布滞后** (2026-11-05/06 两日实测坐实: 11-05 那个 QQQ −6.39%
   的日子里字段是 **16.61** = 11-04 的值, 次日才变成 **28.18** = 11-05 的值)。
   故**战报里不要把当日 `macro_vix` 当当日恐慌读数**; `vix_max_staleness_days: 5` 容得下这个滞后。
3. **`execution.mode = auto_buys` (红线9) 仍然生效** —— 它是全系统的下单模式声明, 不属 RSI-2。
4. ✅ **周一 13:00 刷池 Routine 已停用** (2026-11-05 用户「123都做」第③项,
   `trig_01PvM5Mj89pokXgPwkMECZrd enabled=false`)。⚠️ **恢复 RSI-2 时必须一并启用它**, 否则
   `universe.json` 会越来越旧 (最后一次刷新 2026-11-02)。
5. ✅ **每窗口补财报日的 oneshot 已标 done** (同上第②项)。理由不是「放弃一道风控」, 是
   「该风控保护的轨道已不在跑」—— 两道闸只在 `signals.py` / `weekly_calls.py` 里起作用, 而 QQQ 是 ETF 无财报日。
   ⚠️⚠️ **恢复 RSI-2 或周call 时必须把 `earnings-input-every-run-2026-10` 与
   `pool-entrant-earnings-2026-10` 两条 oneshot 都改回 `pending`**, 否则财报黑窗回到 2026-10-08 DAL /
   10-09 TSM 那种静默 fail-open。`state/earnings_cache.json` 不删, 147 个标的键原样留存。

### ⚡ 每窗口开销 (2026-11-05 性能精简后)

| 项 | 精简前 | 现在 |
|---|---|---|
| `allsyms` 标的数 | 126 | **9** |
| 券商报价批次 (≤20/批) | 7 | **1** |
| `daily.py` 全程 | 18.4s | **约 5s** |
| └ `bars` | 13.4s | 1.7s |
| `integrations.py chains` (期权链) | 最长 240s 预算 | **不再执行** (两条周call 轨道已关 → `phase_options` 提前返回) |
| 每窗口 `get_earnings_results` | 若干次 | **0 次** |

📐 改动只有一处代码: `collect_symbols` 里 `etf` 与 `stock_pool` 两组按 `config.json enabled` 门控
(原先无条件并入)。**持仓派生的组一律仍无条件并入** —— 出场永远有报价, 不会「轨道关了但持仓卖不掉」(红线6)。
⚠️ 现存 9 只里有 8 只 (`paper_holdings` 7 + `option` 1) 来自**已退役轨道的账本持仓**, 是持仓派生组故保留;
反正 9 ≤ 20 仍是 1 批, 零边际成本。
🔁 `config.json enabled` 置回 `true` → 标的数自动回到 126, **无需改代码** (已验证)。

### 会改变当日操作的告警 (必读)

- 🟢 **QQQ V2 方案 B (现行, 2026-12-08 起 `plan_b_live: true`)** —— 完整协议见 README「QQQ V2 方案 B」, 以下是会话必须记住的要点:
  - **参数从哪来**: `qqq_leap.json` 里的 `contract.ladder` (148/85/330)、`delta_band` [0.25,0.40]、
    `exit.take_profit_mult` 1.2 **仍是旧版数值**; 方案 B 由 `qqq_leap.py:_config` 在运行时覆盖为
    **期限 85→90 / 148→180 / 330→365、delta 带 [0.25,0.35]、止盈 ×1.30**。⚠️ **读 config 原值会读错**,
    以引擎输出为准; 也不要为了「对齐」去改 config 里那几个数 (`_config` 遇到不认识的原期限会拒跑)。
  - **入场**: 用前 20 个完整交易日最高价初始化参考高点; 当日券商报价相对参考高点**每回撤 2% 为一档**,
    跨多档只买最深的新档。首次观察只建基准不买 (`plan_b_initial_baseline`)。日线创新高才上调参考高点并重置档位。
    某档至少成交一张才算消耗, 同一信号其余期限可继续成交。**不再看单日跌幅** (`daily_return_pct_max` 不参与)。
    基准存在账本 `plan_b_observation` (2026-12-08 初始化: 参考高点 695.57, 首档 3)。日线必须含 `high`。
  - **出场**: 止盈 = 实际成交价 (同 OCC 合并则加权均价) × **1.30** 向上取整到分, 由常驻 GTC 执行 ——
    引擎**不再自己出 take_profit 卖单**, 改输出 `gtc_targets`。时间止损 20 交易日、`force_exit_dte_lte` 30 照旧;
    这类保护性卖单带 `requires_gtc_reconciliation`, 须先对账并确认原 GTC 已解除占用再下。
  - **下单前先存意图**: 每轮在临时目录用远端 `Main` 账本副本跑 `scripts/qqq_plan_b_execution.py`
    (`snapshot` → `claim` → 用当前文件 SHA 把意图写回 GitHub 并确认 → 才提交券商 → `reconcile`)。
    并发冲突或保存结果不明 → 重新读取对账, **当轮不发新单**。提交结果不明 → 保留 `ref_id` 先查券商, 不重下。
    成交回写用 `apply --plan-b-live` + **券商稳定成交 ID** (不得每次重新生成)。
  - **张数随净值放大 (2026-12-10 用户「10k起步，每多5k多买一张」「$15k 时 180 天买 2 张，$20k 时 180 和 90 各两张，$25k 90 180 365 各两张」)**:
    每信号总张数 N = 3 + floor((净值 − $10k) / $5k) (最少 3), 按 180→90→365 轮流分成各期限配额
    (`qqq_leap.json contract.plan_b_sizing`; 引擎输出 `plan_b_sizing` 与每单 `quota`)。资金闸**按张逐轮**判
    (第 1 轮各 1 张, 第 2 轮再各 1 张…, 买不起的那张跳过、后面的继续), 各期限合成**一张订单** (`contracts` = 分到的张数);
    执行时实时现金不够整单 → **整单跳过不缩量** (执行器 `current cash is insufficient for the whole order`)。
    执行器资金闸 = `min(现金 − 在途买单, buying_power)` (2026-12-24 用户「修一下吧」: 原写法把券商已冻结的在途买单又扣一遍, 12-22 第 2 档 365 天单因此被误判买不起约 2 分钟)。
    执行器只接受 `contracts ≤ quota`; 回写按 `plan_b_entry.filled_qty` 逐合约累计, 超计划张数拒写。同 OCC 多张 → 一张 GTC 覆盖全部张数。
    ⚠️ 这是**用户知情选择的 sizing 放大** (不是自学习, 红线8); 回测 `strategy/proposals/qqq-planb-sizing-scale.py`
    「10k起每+5k共+1张(轮流)」: 近 3 年年化约 +164%~+271% vs 现行 +76%~+106%, 盯市最大回撤约 −62%~−67% vs −24%~−40%。
  - **现金不够时浮动选档 (2026-12-11 用户「现金不够可以根据天数和delta浮动 买入」, 当日三选: delta 最低 0.20 / 天数只在本档范围内 / 先降天数再降 delta)**:
    某期限标准选档的**第一张**买不起时, 引擎在**本档 `dte_band_calendar` 内**、delta ∈ [0.20, 0.35] 里换一张买得起的更便宜合约:
    按 |delta − 0.30| 以 0.01 分桶, 桶内取天数最接近目标的 (= 先降天数), 该桶没有买得起的才退到下一桶 (= 再降 delta)。
    点差/min_bid 闸照旧, **张数配额不变不放大**; 0.20 以下或档外一律不买, 仍按原规则跳过。
    该买单带 `cash_fallback` 字段 (原合约/原 delta/原天数), **战报与执行报告须点名**。配置 `qqq_leap.json contract.plan_b_cash_fallback`, 引擎 `_pick_affordable`。
  - **选档点差优先 (2026-12-18 用户「在 delta 范围内优先挑点差最小的合约, 365天也不写死, 附近几天都可以」)**:
    方案 B 标准选档在本档天数带 (90→60~110 / 180→120~190 / 365→300~400 日) 与 delta 带 [0.25,0.35] 内,
    **先比点差** (每 0.5 个百分点一档), 同档再比 delta 接近 0.30 → 标准月度 → 天数接近目标 (`qqq_leap.json contract.plan_b_pick`)。
    起因: 365 天实测点差 6.4%~7.4%, 买入按卖价成交每张比中间价多付约 $80~$90。现金不够时的浮动选档口径不变。
  - **H 重开 + 低点反弹 3% (2026-12-21 用户「加入 H 加反弹」, 回测 `journal/2026-12-18-planb-rearm-backtest.md` 模式 Q)**:
    ① **H 重开**: 同一参考高点下, **空仓** (账本 positions 为空且无未了结 `buy:` 意图) 且价格回到已用档位上方时,
    已用档位**只重开一次** —— 新基准 = 重开那一刻所在档, 之后只买比它更深的新档 (`plan_b.rearm_epoch` 0→1,
    状态记在 `plan_b_observation.rearm_epoch/rearm_baseline_rung`, 意图键 `buy:<高点>:e1:<档>:<期限>`, 账本 `plan_b_entry.epoch`); 创新高后清零。
    ② **低点反弹**: 本轮回撤低点 (参考高点之后的日收盘与各窗口报价的最低值, 记在 `plan_b_observation.low`) 距参考高点 ≥4% 后,
    价格比低点反弹 ≥3% 买一批 (`plan_b.kind="rebound"`, 张数/期限/选档/资金闸同档位信号, 意图键 `buy:<高点>:L<低点>:<期限>`,
    消耗记在账本 `plan_b_rebound`); **同一低点只给一次, 涨到 6% 不追加**; 要再创比上次低点低 2% 的新低才再给。
    上线时反弹已发生 → 只建基准不买 (`rebound_initial_baseline`)。档位信号优先。配置 `contract.plan_b_rearm` / `contract.plan_b_rebound`。
    ⚠️ 上线时 (12-21) 实测: 已重开 (基准第 1 档 → 下一次买入第 2 档 667.76); 本轮低点 608.45 的反弹已发生, 只建基准。
    回测代价 (用户知情): 10 年最大回撤 −46% → −61%; 压力情景年化 +107% → +157%。
  - **同档续买 + 先买后挂 (2026-12-10 用户「改吧，把剩下两张补上」「执行的时候先把3张买的先买了，然后再挂3张止盈单」)**:
    首张成交后引擎会把该档记为已消耗, 但当日现价仍在同一档时输出 `plan_b.continuing=true` + `open_tenors`,
    只补未认领/未成交的期限 (隔日不续买)。执行顺序: **同一信号的买单逐张 claim→写回→下单→对账全部做完, 再统一挂各张 ×1.30 GTC 止盈**。
    券商回执 ref_id 与提交值不同属正常 (按 approval id 下单), 执行器对本轮提交回执/已绑定订单 ID 已放行。
  - **只有实际执行的那个任务提交订单**; 其他窗口只核对 QQQ 仓位和订单并报告, 避免多处提交。
  - **公开账本不写**账户号、现金余额、凭据。
  - ⚠️ `scripts/tp_reachability.py` 直接读 config 的 `take_profit_mult` (1.2), **没有方案 B 覆盖** ——
    方案 B 下它算出的止盈距离偏近, 战报引用时须注明或按 1.30 手算。
  - 下方「旧版常驻 GTC 规则」里的**查询陷阱** (勿用 `created_at_gte` 找 GTC 成交、判成交只看
    `state`/`processed_quantity`) 与 **GTC 锁合约** (`closableQuantity: 0`) 两条是券商行为, **方案 B 下照样适用**;
    止盈倍数、在手单列表等则以本条为准。

- 🔔 **旧版 QQQ LEAP 常驻 GTC 规则（`plan_b_live` 关闭时适用）**:
  会话一天只醒 3 次、盲区 4h35m, 且 `evaluate_at` 本来就是「收盘前窗口一次不是盘中触价」,
  故止盈改由券商撮合连续监控。形态 `sell`+`close`+qty 1+`limit`+`gtc`+`regular_hours`。
  - ⚠️ **本段止盈倍数 ×1.20 与下列在手单均为旧版历史记录**: 截至 2026-12-08 账本 `positions` 为空,
    下列五张已不在手; 方案 B 用 ×1.30 (见上一条)。
  - (旧版) **限价档 = 成交价 × 1.20 向上取整到 0.01, 与引擎线一致 (单一止盈线)**。
    当时在手五张 (2026-11-23 02:27 ET 盘前重挂):
    **685C 20.84** (`6b03ecf8`) / **665C 16.71** (`6b03ecfc`) / **715C 20.66** (`6b03ed01`) /
    **755C 18.90** (`6b03ed05`) / **735C 14.66** (`6b03ed0a`)。五张全成交 +$1,536。
  - 📜 **沿革 (11-21 曾短暂改成 ×1.10, 11-23 改回)**: 11-21 用户「止盈还是20%, 我的意思是
    这次例外给这几个 option 下 10% 的止盈单」→ 挂了一批 ×1.10 (19.10/15.32/18.94/17.33/13.44);
    11-23 用户在问清「限价卖单是**这个价或更好**, 开盘更高就按更高的价成交」之后说「改成20%吧」
    → 盘前撤掉那五张、按 ×1.20 重挂。**期间从未在盘中无保护** (两次换单都在休市时段完成)。
    ⚠️ 由此 **GTC 线与引擎线重新重合**, 不再有「两条止盈线」的混记风险;
    `exit.take_profit_mult` **全程是 1.2 没动过** (11-21 我一度误改成 1.1 并推了 `13c5add`,
    用户澄清后当场改回)。
  - 📌 **价格来自引擎 (红线2), 形态来自用户**: 引擎自己触发止盈时下的是 `bid × 0.97` + `gfd`
    (认 3% 滑点换必成); 这些常驻单是 `止盈线` + `gtc` (价更好, 可能永不成交)。**别混记。**
  - 📐 **限价卖单 = 「该价或更好」, 不是「只按该价」** (2026-11-23 用户问「如果开盘价格比
    那个价格高怎么办」): 开盘 bid 若已在限价之上, 按**当时市场价**成交, 落袋比表上的数**更多**;
    故表里那些金额是**地板不是天花板**。但成交看 **bid** 且开盘点差常张开 (11-20 实测 685C
    盘中 $0.72 → 盘后 $1.81), **下限有保障、上面停在哪不保证吃到尖峰**。
    这些单是 `regular_hours`, **盘前盘后不参与**, 隔夜跳空一律等 09:30 结算。
  - 🔴 **每个窗口 (10:45 / 15:20 / 17:45) 必须查 `get_option_orders` + `get_option_positions`**:
    GTC 可能在两个窗口之间成交 → 账本会与券商不一致。发现成交就用 `qqq_leap.py apply`
    按**实际成交价**回写 round_trip (**不得手工改账本仓位数据**)。
    ⚠️⚠️ **查询陷阱 (2026-11-09 差点因此漏掉一笔真成交)**: **绝不可用 `created_at_gte=今天`
    去找 GTC 成交** —— GTC 的 `created_at` 是**挂单那天**, 成交只改 `updated_at`。
    当日 725C 止盈成交 (order `6aecbcc0`, 挂于 11-05、成交于 11-09 09:56 ET), 用
    `created_at_gte=2026-11-07` 查**完全看不到它**, 是靠「持仓少了一张 + 现金正好多 $1,935」
    反推才发现的。
    📐 **正确做法**: ① 用 `get_option_positions nonzero=true` 与账本**逐张比对张数** (最可靠);
    ② 或 `get_option_orders state=filled` (不带 created_at_gte); ③ 或按已知 order_id 逐张查
    (`order_id=<id>`)。**判成交只看 `state` / `processed_quantity`, 不看 `updated_at`**
    —— 券商每个交易时段开盘会把常驻 GTC 的 `updated_at` 刷成当日 08:30 ET (那是重新确认, 不是成交)。
  - ⚠️ **代价是口径偏移, 用户知情**: 回测是逐日收盘循环, GTC 会在回测没测过的时点成交;
    且同段注释写着 `+20% 不是 edge 的承重墙` (§18.4), 即抓盘中尖峰大概不是钱的来源。
  - 🔴🔴 **常驻 GTC 会锁住合约, 挡掉引擎自己的出场 —— 2026-11-05 当晚 review 实测证实, 必须按下方协议处置**:
    券商对「已有 GTC 挂着的合约再下卖单」直接返回
    `alertType: OPTION_NOT_ENOUGH_CONTRACTS_TO_CLOSE` / **`closableQuantity: "0"`** /
    `pendingOrderQuantity: "1"` / `canCancelPendingOrders: true`。
    即**时间止损 / `force_exit_dte` / 用户手动卖出全都会被「数量不足」拒掉**。
    ⚠️ **而 `qqq_leap.py` 根本不知道有这张 GTC** —— 它会照常出 `time_stop` 卖单, 会话去 place
    被拒, 按红线6 停手报告, **那天的时间止损就没执行**; 更糟的是容易被误判成「分类器拦单」
    而写进 pending (真因完全不同, 撕掉 GTC 就能下)。
    📐 **协议 (每个窗口执行出场前必做)**: ① 先 `get_option_orders state=confirmed` 列出常驻 GTC;
    ② 引擎若对某合约出了**任何**出场单 (take_profit / time_stop / force_exit_dte), **先
    `cancel_option_order` 撕掉该合约的 GTC, 再下引擎那张出场单**; ③ 出场单成交后不要重挂 GTC
    (仓位已平); ④ 若出场单最终没成交而仓位还在, 才按本条重挂止盈 GTC。
    📅 **已知到期日 (按 20 交易日时间止损)**: 755C/735C ≈ **2026-11-30**;
    725C/710C/770C ≈ **2026-12-04**; 另 735C 的 `force_exit_dte_lte: 30` 约 12 月中触发。
  - 📐 **「到价位但止盈变少」不会发生, 但「到不了价位」会** (2026-11-05 用户提问后算实):
    限价是**固定美元价**不是百分比, 故成交即落袋 755C +$315 / 735C +$245 / 725C +$323 /
    710C +$277 / 770C +$498 = **五张全成交 +$1,658**, 明天成交与 16 个交易日后成交**完全相同**;
    向上取整的方向使实得比精确 +20% **多** $0.40~$0.80, 从不少。
    真正恶化的是**达成难度**: theta 每日吃权利金 (−0.090 ~ −0.155/张), 到各自时间止损日光靠
    时间就要多涨 2.0~4.3 点, 粗估需 QQQ 走到 687~691 (725C/710C/770C) 或 **735~752
    (755C/735C, 且只剩 16 个交易日)** —— 故后两张的 +20% 近乎不可达, **时间止损几乎必然先到**。
  - 🔴🔴 **口径纪律 (2026-11-16 用户纠正, 必须遵守)**: 用户原话「这个判断要看 qqq 要涨的百分比」。
    **报止盈/止损可达性时必须给标的需要变动的百分比**; 权利金涨幅可以附带, **但不得单独作为
    「可达/不可达」的依据**。原因: delta < 1 使权利金涨幅对标的涨幅有**巨大放大** ——
    2026-11-16 实测 755C **18.0×** / 735C **34.0×** / 725C 5.4×, 即「权利金 +275%」
    其实只是「QQQ +8.0%」。会话此前据此写的「彻底不可达」**在定性上是错的**, 正确说法是
    低概率 (11-16 实测 755C 2.8%/4.3% · 735C 1.8%/2.8%), 而新仓 725C 更是被严重说小 ——
    它只需 QQQ **+3.58% / 20 交易日**, 历史频率 **36.9%(收盘) / 52.2%(盘中触及)**。
    ⚠️ **频率要分两种口径**: **收盘对收盘** = 引擎 15:20 自检; **期间最高价触及** = 常驻 GTC
    (盘中限价) —— 两者差 1.3~1.5 倍, 不可混用。
    🔧 **每个窗口照跑 `scripts/tp_reachability.py` 并把那一列放进战报** (用户 2026-11-17「可以」批准):
    ```
    python3 scripts/tp_reachability.py --ledger state/qqq_leap_positions.json \
      --config strategy/qqq_leap.json --chain <当日链文件> --spot <券商 last_trade_price> \
      --date <今天> --bars <QQQ 日线> --markdown
    ```
    `--markdown` 直接产出可贴进战报的表格 (含「距止盈需 QQQ」与历史频率两列)。
    📌 它**复用 `qqq_leap.py` 的 `parse_occ` / `dte` / `_held_trading_days`**, 故交易日数与
    时间止损日与引擎逐字一致 (11-16 实测 9/20/9 · 11-30 与 12-15, 与引擎输出对齐)。
    ⚠️ 账本**不存** `held_trading_days` (引擎运行时算), 故**必须传 `--bars`** 才有止损日那一列。
    🔴🔴 **日线必须是当日新拉的, 工具已加硬闸 (2026-11-18 实测踩到)**: 复用引擎的
    `_held_trading_days` 只保证算法不漂移, **它的输入 `trading_dates` 来自 `--bars` 文件** ——
    喂过期文件会**静默少数交易日**, 剩余交易日偏大、时间止损日往后错。当日用 11-16 拉的文件
    跑 11-18, 算出剩 **8/19/8** 日、止损日 **12-01/12-16/12-01**; 换当日文件后是
    **7/18/7 日、11-30/12-15/11-30** (与引擎一致)。**1 天误差正落在出场那一天。**
    现已在 `load_bars` 加 `SystemExit` 硬闸 (不给"警告后继续"), 已双向验证: 过期被拒 / 当日通过。
    => **每个窗口先 `integrations.py bars` 重新拉再跑本工具**, 不要复用上个窗口的文件。
    ⚠️ 报告里要带它的局限: IV 与点差恒定 (上涨时 IV 通常回落 → 真实更难, 本估计**偏乐观**);
    历史频率是**无条件**频率不是条件概率; `_HOLIDAYS` 是静态表, 过期会少算日历日 (同样偏乐观)。
    完整推导见 `journal/2026-11-17-tp-reachability.md`。
    📌 连带修正: 撕 GTC 的理由应是「期望值仅约 $17 (755C 4.3%×$315 + 735C 2.8%×$245)
    vs 11-30 挡住时间止损的已知操作风险」, **不是**「反正不可能成交」。
  - 沿革: 11-02 用户曾把 LEAP **排除**在 20% GTC 规则之外并自己撕单 (「是我撕的 —— 别重挂」);
    11-05 这条是**用户主动改立场、范围正好覆盖 LEAP**, 不是重挂那批。详见
    `journal/2026-11-05-gtc-takeprofit.md` 与 `journal/2026-11-05-gtc-blocks-exit.md`。

- 🏦 **券商会自动平掉临到期的长期权 —— `placed_agent: expiring_option`** (2026-11-06 实测记录):
  到期日 `sellout_datetime` (实测 = 15:30 ET) 一到, Robinhood **自己**给在手的长期权挂一张
  `sell`+`close`+限价 **0.01** 的单。实测三张 SQQQ put 的三种结局:
  ① 46P **成交** → 收回 $1 (成本 $117); ② 45.5P 挂出但**无人接 → `cancelled`** → 归零;
  ③ 34P **连单都没挂** (bid 已是 0.00) → 归零。
  ⚠️ **读单必须认得出它**: 这种单是 `placed_agent: "expiring_option"` + `agent_initiated: false`,
  **既不是用户手动下的、也不是会话下的**。晨检/wrapup 扫残单时**不要**把它误记成用户交易或
  会话交易, 也不要当成异常。
  📐 **对 LEAP 轨道的意义**: 理论上碰不到 (`exit.force_exit_dte_lte = 30` 会在 DTE≤30 先平),
  但若那道兜底因故没执行, 最终接盘的是券商这个机制 —— 而它的价格是 **0.01, 不是公允价**。
  即「兜底失效」的代价是整张权利金, 不是一点滑点。

- 🛟 **双段跑 fail-safe**: (2026-12-09 起该标记由盘中窗口写, 只升不降; 当日盘中窗口全部失败才会触发) 当日无 `state/preclose_status.json` 的 completed 标记 → 17:45 wrapup
  **自动退化为完整主跑** (出场照下, 买单按 fail-safe 形态)。故收盘前挂掉最坏只退回改动前行为。
- 🔴 **期权实盘仓**: 2026-10-12 换 `single` (深ITM 买 call, moneyness 0.90), **同日起开仓/平仓均由会话
  自动下单** (单腿限价; 用户应用 autoMode 改动后实测放行)。多腿仍被 Robinhood API 400 拒 →
  形态必须是 `single`。**长 put 做不到** (引擎只认 call 且信号单向看多)。
  **单笔规模无闸** (用户 2026-10-19「取消5000上限 不设上线」把 10-12 定的 $5,000 置回 null; budget 总额与单仓 pct 本来也是 null) → 单张上限 = 实时可用现金; 并行生效实时
  `min(buying_power, cash)` + 熔断。长 call 可亏 100% 权利金, 而**现在没有任何闸按金额拦单** —— 唯一拦得住的是钱不够 (`insufficient_buying_power`)。
  当前账户规模下该形态**仍近乎零出单** (深ITM call 每张数千美元 vs 千元级可用现金), 即取消 $5,000 这一步**当下不改变出单与否**, 改变的是「一旦现金够, 单笔可以有多大」。
  前形态 credit_put_spread 战绩 8 回合 8 胜 / +$573.00, 参数留档在 `contract._retired_credit_put_spread`, 一键可回退。
  🧪 **该形态期望为负, 用户 2026-11-03 知情下选择「当作实验」—— 不再反复询问**:
  `moneyness = 0.9` **不是回测优化出来的**, 是 10-12 用户「期权也只买单腿吧」后从 paper 轨道**逐字段照抄**的
  (`contract._single_params_note` 原文「未自行发明数值」)。而 2026-10-30 的 delta 回测 (2,982 笔) 实测:
  深ITM 0.90 **均值 −1.82%** / 中位 +2.42% / 胜率 56.8% / **去掉最好 5% 后 −4.30%**;
  对比 delta 0.50 均值 +3.85%、实盘正股 (109 笔) 均值 +0.168% 且**去掉最好 5% 仍为正**。
  当日原文结论: 「三种期权形态**全部**在去掉最好 5% 后转负, 正股轨道不然」(`journal/2026-10-30-research-rsi2-delta30.md`)。
  会话 11-03 给出三选 (换 delta 0.50 档 / `enabled=false` / 照旧当实验), **用户选「当作实验吧」**。
  => **`moneyness` 与 `enabled` 一个都不改** (红线3); 出单照旧按报告义务点名, 但**不要再就「换档还是关掉」征询**。
  摩擦与战绩继续累积在账本 `trades`/`round_trips`/`skip_log`, 用户将来想复评时现成可用。
  📌 首单: 2026-11-03 PLTR261113C00157500 ×1 @20.25 = $2,025 (净值 19.2%); 是 11-02 月度复核收编 PLTR 的直接结果 —— 
  在此之前该轨道**自 2026-09-29 起无新开仓**, 因为深ITM call 每张数千美元而现金千元级。
- ⚠️ **挑战者 edge 仍不可用于晋级** (红线8), 但**不是**原先写的"分母按 3.8×账本 start_capital"
  —— evaluate 用的是 TWR, 分母已与各自 sizing 基准一致 (2026-10-14 查实)。真正的不可比是
  **实盘现金部署率远低于纸面** (受 cap 整单跳过) + **纸面整股向下取整**, 详见「已知未修的问题」第 5 条。
- ⚠️ **期权链是 `feed=indicative`** (OPRA 需签协议): 点差闸读的不是交易所真实 NBBO。

## 结构

详细设计依据与沿革见 `strategy/archive/track-rationale.md` 与 `journal/`。

### 契约与参数 (用户可改)

| 文件 | 内容 |
|---|---|
| `strategy/playbook.md` | **每日必读的执行契约**: 前置检查 / §4 下单协议 4A-4D / 回写 / 次日预览 / 异常原则 |
| `strategy/config.json` | 主策略与风控参数 (入场/出场/仓位/加仓/防御/宏观/熔断/`execution`) |
| `strategy/screen.json` + `universe.json` | 个股池筛选标准 + 筛选产出的当前 100 股池 |
| `strategy/weekly_calls.json` / `weekly_calls_live.json` | 周期权 paper 摩擦实测 / 实盘实验仓 |
| `strategy/qqq_leap.json` | **QQQ LEAP call 轨道 (实盘)**。⚠️ `plan_b_live:true` 时期限/delta 带/止盈倍数由引擎覆盖为方案 B 值 (180/90/365 · [0.25,0.35] · ×1.30), 下列为文件原值 = 旧版口径: 入场跌≥2%+牛市过滤 / **三档梯子 `contract.ladder` = 148/85/330 DTE 各 1 张** (列表顺序即资金优先级, 用户可重排; 空则回落单档) / delta 0.30 带[0.25,0.40] / 止盈 +20% (bid ≥ 入场ask×1.20) / 20 交易日时间止损 / 不设价格止损 / 不设并持上限 / `funding_priority:1`。每字段的回测来源见文件内注释与 `strategy/proposals/qqq-leap-call.md` |
| `strategy/learning.json` / `learning_overnight.json` | 自学习边界、搜索网格、晋级标准 |
| `strategy/sqqq_short.json` | **SQQQ 短期看跌轨道 (仅 paper)**: 入场 QQQ 单日 ≥+2.5% / 无趋势过滤 / 出场持满 **1 交易日无条件平** / `position_pct=10` / `environment:paper_only`。每个字段的回测来源见文件内注释与 `strategy/proposals/sqqq-short-qqq.py` |
| `strategy/momentum.json` / `options.json` / `stocks.json` / `overnight.json` | 各实验轨道参数 |
| `strategy/tracks.md` | 驱动器已接管轨道的**手工回退**完整命令 (平时不用) |
| `strategy/routines.md` | Routine 唤醒词原文与注意点 |
| `strategy/archive/` | 已停用轨道 / 已退役协议 / 轨道沿革 |
| `strategy/proposals/` | **构想中但未实现**的轨道设计稿 —— 无 config、无引擎改动、**无下单能力**。与 `archive/` 的区别: archive 是曾经跑过的, proposals 是**还没跑过的**。当前: `qqq-leap-call.md` —— ⚠️ **该设计稿已于 2026-10-19 实现并上实盘** (用户「20% 加入实盘」), 配置 `strategy/qqq_leap.json` + 引擎 `scripts/qqq_leap.py`; 文档留在 proposals 下作为**回测与参数来源的唯一出处** (§7 出场 / §12.6 阈值 / §15 载体 / §16 delta / §17 并持 / §18 止盈四档), 不再是「未实现」 |

### 脚本 (确定性引擎 + 闸门, 红线2: 只出信号不含会话判断)

| 脚本 | 职责 | 必须知道的 |
|---|---|---|
| `daily.py` | **每日主跑驱动器**, 一条命令跑完所有可脚本化步骤, 产出 `plan.json` | `--phase preclose\|wrapup\|full`; **只调引擎不含决策**; `--plan-only` 干跑; `pending_template` 等协议常量**由会话照抄不得凭记忆组装** (2026-09-10 事故) |
| `session.py` | 会话调度器: 判窗口、查幂等、读账本、打印本次精确清单 | **只调度不做交易决策** |
| `signals.py` | RSI-2 信号引擎 (signal/apply), 含**加仓机制** | 加仓: 收盘 ≤ 加权均价×(1−3%) → 补一档 (净值×10%), 每票≤2档 = 单票上限 20%; **触发价与止损价都比加权均价**; **时间止损时钟不因加仓重置**; 加仓单**排在新开仓单前吃现金, 执行时不得重排** |
| `position_check.py` | **持仓一致性闸**: 券商份额 vs 账本逐只比对 | 不一致即 anomaly 并在 preflight **停跑**; **只报告绝不改账本** |
| `price_check.py` | 行情管道交叉核对: 引擎 SIP 收盘 vs 券商官方收盘 | 单只偏差 >25bp 记 anomaly; 以**券商报出的那个日期**为准比对 (券商收盘滚动有延迟) |
| `screen.py` | 个股池确定性筛选 (pool/rank/finalize) | 只决定"能买什么", 买卖时机仍由引擎定 |
| `integrations.py` | 外部数据源 (Alpaca paper / FRED)、历史日线、宏观、新闻红旗 | ⚠️ **`quotes` 是 `delayed_sip` 延迟 15 分钟, 当日决策价必须走券商 `get_equity_quotes`**; 历史日线 `EQUITY_FEED=sip` |
| `weekly_calls.py` | 周期权引擎, 支持 `single`/`vertical_spread`/`credit_put_spread` | 实盘现行 `single`; **只认 call** (`_pick_contract` 硬过滤 `type != "C"`) |
| `qqq_leap.py` | **QQQ LEAP 轨道引擎** (`window`/`signal`/`apply`) | **两段式**: `window` 纯本地判信号+列出该取哪些合约; `signal` 需会话用 `--leap-chain` 传入**含 delta 的券商期权报价** (`integrations.py chains` 只落 {bid,ask} 无 delta)。**取数归会话、选档归引擎** (红线2)。止盈线在 `apply` 里按**实际成交价**重算。方案 B: `--plan-b`/`--plan-b-live` 开关, 覆盖逻辑在 `_config`, 档位逻辑在 `_plan_b_entry` |
| `qqq_plan_b_execution.py` | **方案 B 订单意图与对账** (`snapshot`/`claim`/`reconcile`) | 不调券商不调 GitHub, 只改临时账本副本; 会话负责用当前文件 SHA 写回 Main 后才下单。快照须含全部分页的 positions/orders, 不得按标的过滤 |
| `cash_park.py` | **SGOV 闲置现金停放** (`funds`/`plan`/`apply`) | 只出单不下单; 变现卖单必须先于期权买单且确认成交后再按实时 min(bp,cash) 判期权单; 停放只在距开市时间闸上限 <60 分钟的窗口; `apply` 按 order_id 幂等。若账户开了 DRIP, 再投资的零碎股要按 buy 回写, 否则持仓一致性闸会停跑 |
| `paper.py` | Alpaca 纸面执行器 (**仅 paper 环境**, 红线7) | 下单被拒逐单捕获**绝不中断整批**; 排队清单 `try/finally` 无论如何落盘; 同日卖+买冲突**保留卖单**; `_clamp_sell_qty` 防转空闸 |
| `overnight.py` / `momentum.py` / `options_overlay.py` | 隔夜 / 动量轮动 / 备兑开仓引擎 | 后两者仅 paper |
| `sqqq_short.py` | **SQQQ 短期看跌 QQQ 引擎** (`signal`) | **仅 paper**: `environment != paper_only` 即拒跑 (红线7 硬闸)。**信号源是 QQQ 不是 SQQQ** (第一版回测就错在这)。持有期 **1 个交易日无条件平**, 无止损无止盈。⚠️ 排在 **preclose** 而非 wrapup —— 口径是收盘买/次日收盘卖, 盘后下单会被排到次日开盘, 口径全错 |
| `learn.py` / `learn_overnight.py` | 参数学习器 (搜索/验证/晋级) | 红线8 边界内才可动 |
| `tp_reachability.py` | **止盈/止损可达性换算 (报告级)** —— 把「权利金要涨多少」换成「标的要涨多少」+ 历史频率 | **不产出订单、不改账本** (红线2)。每个窗口都要跑, 结果进战报 (用户 2026-11-17 批准)。口径复用 `qqq_leap.py` 的 `parse_occ`/`dte`/`_held_trading_days` 以免日历漂移; **必须传 `--bars`** 否则没有止损日那一列。假设 IV/点差恒定 → **偏乐观** |

### 状态账本 (引擎回写, 会话不得手工改仓位数据)

| 文件 | 内容 |
|---|---|
| `state/positions.json` | **实盘**持仓与净值 (`strategy_positions` / `legacy_positions` / `trades` / `high_water_mark` / `halted`) |
| `state/pending_orders.json` | auto_buys 下是**执行记录** (`record_kind=execution_log`); 只有 4B-failsafe 才产出真·待执行清单 |
| `state/pending_option_orders.json` | 期权执行记录 (2026-10-12 起会话自动下单; 被拦才留待执行) |
| `state/preclose_status.json` | 收盘前阶段完成标记, wrapup 据此判是否 fail-safe |
| `state/learning.json` + `paper_positions.json` | 挑战者冠军/挑战者状态 + 纸面账本 |
| `state/weekly_call_*positions.json` | 周期权双轨账本 (`round_trips` / `skip_log` 是摩擦数据, 勿删) |
| `state/qqq_leap_positions.json` | **QQQ LEAP 轨道账本** (`positions` / `trades` / `round_trips` / `skip_log`); 当日信号产出在 `state/qqq_leap_last_orders.json` (`apply --context` 要用它)。方案 B 另有 `plan_b_observation` (参考高点+首档基准) 与 `plan_b_order_intents` (下单意图去重: 键由角色+参考高点/档位/期限或合约等拼成, 每条带确定性 `ref_id`) |
| `state/sqqq_short_positions.json` | **SQQQ 看跌轨道纸面账本** (与其他 paper 轨道同构, 回写复用 `signals.py apply`); `start_capital=10000` 刻意贴近实盘净值让数字可类比。⚠️ 回测是 100% 顺序满仓而本轨道 `position_pct=10`, **权益曲线要 ×10 才能与回测对比** |
| `state/momentum_positions.json` / `overnight_positions.json` / `stock_positions.json` | 各轨道独立账本 |
| `state/oneshot_tasks.json` | 一次性任务队列, `session.py brief` 会高亮 pending 项 |
| `journal/` | 每日运行日志 (git 记录, **即完整审计链**) |

### 已知未修的问题 (影响日常, 勿当成新发现)

1. **纸面 stale-fills —— 2026-10-19 实测复现, 原记载的后果与"安全"结论都偏轻, 已更正**:
   `wc.paper.run` 无单可下时不重写 `wc_fills.json` (`daily.py:519` 的
   `if o.get("buys") or o.get("sells")` 不成立 → run 整步跳过), `wc.paper.apply` 重放旧成交。
   **只在 preclose 阶段触发** (wrapup 不跑 `wc.*`)。
   - ⚠️ **后果不止"多一行重复流水"**: 当陈旧成交里含**已平合约的卖出**时,
     `apply` 直接 **rc=1 失败并产出 anomaly**, 一行都没写进去。2026-10-19 实测:
     重放 10-16 的卖 `NVDA261023C00200000`, 而该合约 10-16 已平进 round_trips
     → `卖出无持仓的合约` → 主跑多一条 anomaly。
   - ⚠️ **`daily.py:525` 的兜底无效**: 它是 `if not os.path.exists(fills)`,
     **只防文件缺失, 不防文件陈旧**。scratchpad 未被回收时文件就在, 兜底不触发。
     原文"已有 `{"fills": []}` 兜底, 安全"的说法**不成立**。
   - ✅ **账本不会被污染** (2026-10-19 核对: apply 失败前未写入, `trades` 无新增、
     `round_trips` 与 `positions` 均未变), 故不紧急; 但**每个 preclose 都会复现**。
   - 最小修法仍是 **run 前 `unlink`** (或把兜底改成"陈旧即重写"), 属改引擎, 待用户发话。
2. **`--plan-only` 并非零副作用 (2026-10-19 接线时两次实测确认, 确定性复现)**:
   `weekly_calls.py:_shadow_append` 的落盘路径**由账本路径派生**
   (`..._positions.json` → `..._model_edge.json`), 而账本路径在 `--plan-only` 下**不改写**,
   于是干跑也会往 `state/weekly_call_live_model_edge.json` 追加影子样本。
   其 docstring 写着「路径由账本路径派生, 故无需改 daily.py 或加 CLI 参数」—— 作者是有意派生的,
   但**没考虑 `--plan-only`**。影响: 纯追加的审计数据, **不碰任何账本、不参与任何判定**, 对交易无害;
   但「干跑不留痕」这个预期不成立, 干跑后 `git status` 会脏一个文件。
   修法: `_shadow_append` 增一个 dry-run 开关, 或由 daily.py 在 `--plan-only` 时把路径改到 workdir。**未修。**
3. **`signals.py` 部分卖出不更新 `cost`**: 实盘代码路径共用; `state/momentum_positions.json`
   的 QQQ 已失真 18.46×。
4. **财报黑窗 —— 2026-10-14 起已落地, 保留为纪律条目**: 根因是**取数漏做**而非代码缺陷
   (`daily.py` 拿到 `--earnings` 就会往下传, 401/479/508/566 行)。造成过实际损害:
   DAL 2026-10-08 在财报前 1 日入场、TSM 2026-10-09 在 6 日黑窗内入场。
   现行做法: 财报日缓存持久化在 **`state/earnings_cache.json`** (2026-10-14 建, 起因是 scratchpad
   被容器回收清空、两天累积的 17 只全丢), 每个主跑窗口 `--earnings state/earnings_cache.json`。
   ⚠️ **`next` 日期一过必须重取**, 否则 `days_to_earnings` 返回负数 → 闸门 fail-open 且不报错。
   已验证生效: 10-13 周call skip_log 出现 `TSM earnings_blackout(dte=2)`; 10-14 实盘出场链产出
   `TSM earnings_exit`。
   ✅ **2026-10-21 现状**: universe **100/100 有有效 next, 零 null 零缺失**, 147 个标的键。
   ⚠️ **「过期」= `next` < 运行日, 不是 `<=`** (2026-10-21 固定): `next == 今天` 时 dte=0 仍在黑窗内、
   本就该拦 (它今天发财报); 提前推进到下一季反而会**在财报当天放行**。10-15 的 BNY/TSM 与 10-20 的
   CB/GE 都属真过期 (次日起 dte 转负), 已各自当场重取。
   🔴 **第二种 fail-open: 个股 `next=null` (2026-10-21 查出当日修掉, 零实际损害但只差 4 个交易日)**:
   `signals.py` **分不出**「null = 本无财报 (ETF)」与「null = 窗口外未知 (个股)」—— 两者都让
   `days_to_earnings` 返回 `None` → 黑窗检查 `if ed is not None and ...` **整段跳过**; 且 **null 不带
   到期日**, 所以 `_refresh_policy` 的过期扫描**永远抓不到它**。
   - 怎么埋进去的: 10-19 周度刷新用 `get_earnings_calendar(days=14)` 给 19 只新进池标的取财报日,
     窗口外的 14 只记成 `next=null`, 并自认为「表示窗口外未知而非未取数」是安全的 —— **该判断是错的**。
     其中 **12 只在 100 股池内** (CAH DVN EOG MNST MRSH MTD OXY ROST SU SWKS TJX WAT), 对它们
     财报黑窗闸**整段失效**。
   - 📐 **窗口制从原理上就不够**: 黑窗须在财报**前 7 天**闭合, 该闭合点可能落在窗口**之内**, 故
     「窗口内无财报」**不蕴含**「黑窗期内无需闭合」。实测 11 只里 **8 只**的闭合点落在那个 14 日窗口内;
     真实财报日 SU/SWKS/WAT 11-03、CAH/DVN/EOG/MNST/MTD 11-05 → 最早出事日 **2026-10-27**。
   - ✅ 零实际损害 (10-19→10-21 两个交易日内 12 只均未进 candidates、未成交、不在持仓, 逐只核对过)。
   - 🔒 **已立的规矩**: 新进池标的一律**逐只 `get_earnings_results`** 取 next+past, **禁用
     `get_earnings_calendar`**; 写进 `strategy/screen.json _post_finalize_required`、
     `state/earnings_cache.json` 的 `_new_pool_entrant_rule` / `_null_next_incident` / 重写的
     `_refresh_policy`, 外加 oneshot `pool-entrant-earnings-2026-10` 让 `session.py brief` 每周一高亮。
   **覆盖率 ≠ 新鲜度, 新鲜度 ≠ 非空**: 每个主跑窗口按 `_refresh_policy` 扫三类 —— 缺失、过期([A])、
   **个股 null([B])**。
   ✅ **`past` 覆盖 (2026-10-21 用户授权补齐 17 只池内标的)**: `defense.earnings_gap_up_exempt`
   需要 `past` 才生效, 缺则**静默失效**(方向偏保守, 无风险敞口)。补完后实测过去一年 16 次 ≥8%
   上涨异动里 **10 次命中豁免** (BIIB/CAH×2/MNST/OXY/ROST×3/SBUX/WAT), 每次解锁约 20 个交易日
   → 约 **200 个「标的·日」/年** 的入场资格找回。仍空的 26 个 = ETF 22 (正常) + AMZN/AVGO/MSFT/TSLA
   (非池内, 期权轨道只用 next, 用户选择跳过)。
5. **同因子敞口无闸 —— 用户 2026-10-14 决定「不设」, 已结案**: `defense.max_per_sector=3`
   只数个股行业字段, 盖不住 ETF+个股混合 (AMAT 被数据源归在 Producer Manufacturing,
   SOXQ 是 ETF 不计数), 半导体实际敞口在 39~41% 徘徊而板块闸认为一切正常。
   **用户明确答复不加这道闸** (`config.json defense.same_factor_exposure_cap_pct = null`)。
   => **不再反复询问**; 战报里仍按报告义务**陈述**当日同因子敞口数字, 但不作为待用户动作项。
6. **挑战者 edge 不可用于晋级 —— 但原「口径污染」诊断 2026-10-14 已证明不准**:
   `learn.py` 的 evaluate 实际用的是**时间加权收益 (TWR)**, 对 live 与 paper **各自的真实权益曲线**
   逐段链接并剔除外部现金流 (`equity_history` + `live_flow`), 分母与各自的 sizing 基准**本来就一致**,
   不存在「按 3.8×账本 start_capital 算」那种分母错配。`paper_positions.json` 的
   `start_capital=10218.49` 确实与 Alpaca 真实权益 ($38.4k) 不符, 但 **evaluate 根本不读它**。
   真正残留的不可比是另一回事: ① **现金部署率不对称** —— 实盘受现金约束常整单跳过买单
   (2026-10-13 五张买单因 cap 只能成交一张, 闲置现金 19.5%), 纸面几乎满仓 (闲置 1.6%),
   闲置现金拖累实盘收益; ② **纸面是整股、实盘是零股美元额** (Alpaca 下整股会向下取整, 系统性少部署)。
   两条都使 edge 偏向"纸面更好", 方向与原诊断相反。**结论不变: edge 仍不能用于任何晋级判断 (红线8)**,
   但原因要按这里的说法理解。

7. **`daily.py` 曾静默截断引擎告警 —— 代码 2026-10-15 已修, 但历史报告受影响**:
   `daily.py:409` 原先 `warnings[:12]` / `candidates[:15]` 硬截断且**不留痕**, 而 `journal_facts`
   里根本没有 warnings 字段 —— 会话写战报/执行记录照 plan.json 写, 于是**凡当日告警 >12 条就漏报**。
   2026-10-15 实跑 17 条被丢 5 条 (SOXQ 加仓 + TT/JCI/FTNT/PANW 入场, 全是"有信号但资金不足"),
   candidates 实为 23 条。**订单从未受影响** (买卖读 `place_now`/`to_pending` = 引擎完整输出),
   受损的只有用户 2026-10-12 定的报告义务 —— 而取消下单前一票否决后, 事后点名是用户唯一的处置入口。
   现已放宽上限并输出 `warnings_total` / `candidates_total` / `*_truncated`, 截断不可能再隐身。
   ⚠️ **2026-10-15 之前的 journal/战报, 其"引擎跳过 N 条"可能偏少**, 审计时以当日
   `orders.json` (scratchpad, 可能已被容器回收) 或重跑为准, 不要把 plan.json 当完整记录。

8. **行业上限对「仍持仓但已掉出股票池」的个股失明 (2026-10-20 记录; 按 #5 口径已结案, 只陈述)**:
   `defense.max_per_sector=3` 的计数只认**当前 `universe.json` 的 sectors 映射** (`signals.py:132-133`
   并入, `:487-501` 计数, 查不到映射即当作无行业)。ETF 不计数是已知的; **新增认识是掉出池的在手个股
   也会变成同样的隐形状态** —— CDNS 10-19 掉出池 (未强制卖, 仍持净值 10.08%), 10-12 版映射为
   Technology Services 时**是**计入的 (10-16 的 DT 就因该行业满 3 被挡), 10-19 版无映射后贡献 0,
   10-20 的 NET (Technology Services) 因此畅通。与 #5 (行业字段盖不住 ETF+个股混合) 同方向、不同机制;
   用户 2026-10-14 已决定不加同因子闸 => **不再询问**, 战报里仅陈述数字。

9. **SGOV 停放在「离下一档 1%~2% 且 15 分钟检查关着」时当天不停放 —— 用户 2026-12-24 决定「不修了 影响不大」, 已结案**:
   `daily.py` 停放判定只看距离 (>2% 用 15:02, 否则等 15:17), 而快任务在 1%~2% 区间保持原状; 若当时关着, 15:17 窗口不存在 →
   当天闲置现金不进 SGOV (12-10 发生过一次)。代价只是一晚利息 (约 $5k 时 ≈ $0.55)。=> **不再询问, 战报也不再列为待决项**。

### 已修复 / 已结案 (勿当成未决项)

- ✅ **QQQ LEAP 改为三档梯子 (2026-10-23 用户「以后qqq跌了 买三个期权」)**: 该指令有三种读法
  (3 张同一合约 / 3 个期限各 1 张 / 并持上限 3), 当日问清为**「3 个期限各 1 张」**。
  配置 `contract.ladder` = `[148, 85, 330]` DTE 各一档, 带宽 `[120,190] / [60,110] / [300,400]`
  (互不重叠, 191~299 的空档是故意的)。
  - 📐 **三张独立订单, 不是一张 3 contracts 的单** —— 这是本设计的要点: 红线9 的「整单跳过
    不缩量」按**单笔**判。独立单 → cap 不足时「能买几张买几张」; 合成一张 → 凑不出全额就
    **一张都不买**, 等于把原本成功的买入变成不买。当日现金仅 $293.53 / 净值 $9,816 而三档
    合计约 $5,240 = 53.4%, 这个问题不是理论上的。
  - 📐 **列表顺序 = 资金优先级, 由 config 声明不是引擎自排** (红线2)。148→85→330 的依据是
    10-22 的 `qqq-leap-dte-verdict.py` (148 是唯一在两种实测摩擦下都显著优于 330 的档) 与
    10-23 的 `qqq-leap-tp-85-148.py` (85 档止盈对下行的影响比 148 大 4.5 倍)。**用户可重排。**
  - ⚠️ **本模式下 `sizing.position_pct_of_portfolio` 不参与定量** (每档固定 1 张), 故每信号
    总规模从原先的「净值 20% 目标仓 → 常退化成 1 张」变为「三档单价之和 ≈ 净值 53%」。
    这是**用户知情选择的 sizing 放大**, 不是自学习 (红线8)。
  - 止盈仍是 +20% (10-23 扫描结论: 两档都维持, 往下调有显著证据反对、往上调是噪声形态)。
  - 引擎: `_pick` 加 `rung` 覆盖 target_dte/dte_band; `cmd_window` 的 `need_chain` 变成**数组**
    (每档一个区间, 三档报价落进同一个 chain 文件即可); `cmd_signal` 逐档循环并加
    `duplicate_occ_across_rungs` 守卫 (带宽重叠会让两档选到同一张, 而 apply 的同键合并会把
    「3 个期限各 1 张」静默变成「某期限 2 张」)。`ladder` 空/缺失则完整回落单档模式。
  - 验证 6 组全 PASS: window 出 3 档区间 / 现金充裕出 3 张 ($5,228 = 53.3% 净值, 点差
    148→0.94% · 85→1.10% · 330→7.26%) / **cash $2,000 → 只买 148 一张, 85 与 330 各自记
    insufficient_buying_power (证明不归零)** / cash $293.53 → 0 张 3 档各记原因 /
    去掉 ladder 回落单档 (`ladder:false`) / 带宽重叠时守卫触发。

- ✅ **QQQ LEAP 账本同 OCC 覆写 → 2026-10-22 当日查出当日修掉** (用户同日选方案 C「同键合并」):
  `qqq_leap.py` 的 `apply` 买入分支原先是 `positions[occ] = {...}` **直接赋值**, 既不合并 lot
  也无 collision 守卫。当日实盘第一次撞上同键 (`QQQ270917C00830000` 早 @24.74 + 收盘前 @24.39),
  照跑会把账本**从 2 张变 1 张**并丢掉 $2,474 那个成本基准。当场按红线6 停手未回写, 报告用户后按选择修复。
  - 现行语义: 同键再买 → `contracts` 相加 / `entry_cost_usd` 相加 / `entry_fill_price` 取**加权均价** /
    `take_profit_line` = 加权均价 × `take_profit_mult`; 逐笔留在仓位的 `_lots` 与 `trades[]`。
  - **`entry_date` 与 `entry_delta/dte/spread/spot/day_return` 一律不动** —— 前者使 20 交易日时间止损
    时钟**不因加仓重置** (`exit.holding_clock_resets=false`, 与 RSI-2 轨道同一纪律), 后者是开仓快照。
  - 顺带补了**部分卖出守卫**: 合并后仓位可 >1 张, 「卖的张数 ≠ 持有张数」第一次成为现实风险, 而原代码
    无条件 `pop` 会静默丢掉剩下的张数; 现在不相等即 `SystemExit`。
  - ⚠️ **这是语义改动不是纯 bug 修复**: 止盈基准由「单笔实际成交价」变为「加权均价」。用户知情选择。
  - ✅ 口径获独立验证: 合并算出的均价 24.565 与**券商自己的** `average_price 2456.50` 完全一致。
  - 验证: 5 组 (新键不碰撞 / 同键合并 / 整仓卖出 round_trip 用加权均价 / 部分卖出报错且账本不变 /
    2 张再并 2 张), 全 PASS; 回写后账本 4 张与券商逐张对上。

- ✅ **财报黑窗闸静默拦单 → 2026-10-20 当日查出当日修掉** (用户同日「两条一起补」授权):
  `signals.py` 的 `entry_signal_ok` 财报黑窗分支原先直接 `return False` 不记 warning, 于是
  `warnings_total=0` **并不等于**没有标的被拦。当日 META (rsi2 3.59, next=2026-10-21 dte=1)
  被正确拦下却零痕迹, 只能靠「candidates 有它 / buys 没它」反推才发现 —— 而 auto_buys 取消了
  下单前一票否决后, 事后点名是用户唯一的处置入口。
  - 现已在该分支加 `if not quiet: warnings.append(f"{sym}: 入场信号成立但 {ed} 天后财报, 防御性跳过入场")`,
    写法与加仓分支 (`触发加仓但 N 天后财报`) 对齐, `quiet` 守住出场侧冲突判定不被污染。
  - **验证 (同一输入复跑, 四组)**: ① 带 `--earnings` → 卖 DAL/STT、买 CSCO/NET $983.98×2
    **与当日实际成交逐字节一致**, warnings 新增且仅新增 META 那一行; ② 去掉 `--earnings` →
    买单仍是 CSCO/META/NET 三张 (不变); ③ `allow_unknown_earnings=false` 且无文件 → 买单空、
    告警仍只有原有那一行; ④ **把 `earnings_blackout_days` 调到 400 压力测 quiet 守卫** —— 三个
    原始信号标的各记一行、**零个持仓标的漏进 warnings**, 出场链不受影响。
  - ⚠️ **同时否掉了一个我自己提出的改动**: 原以为 `:258` 的「无 `--earnings` 且不允许未知」分支
    也是静默, 实际 `:142-146` 在进循环前已无条件通报一次 (「防御: 无财报日数据, 今日跳过全部新入场」),
    在分支里再记只会重复且按 universe 规模刷屏。该半已撤回, 并在原处留注释**禁止以后再往这里加**。
  - 沿革: 与 #7 (2026-10-15 修掉的 `daily.py` 硬截断) 同族 —— 都是"引擎拦了但报告里看不见",
    成因不同: #7 是截断, 本条是分支压根不记。两条都已闭合。

- ✅ **同日卖+买冲突 → 现行规则「有卖有买就不卖」** (2026-10-13 发现; 10-14 用户先选「出场优先」,
  同日改为**「有卖有买就不卖」**, 后者为现行):
  同一标的同日既触发出场、又满足入场信号 → **当日零动作**: 不卖, 也不加仓, 原仓位原样持有。
  - 判定口径: `signals.py` 的 **`entry_signal_ok(sym)`** = 入场信号 (close > SMA200 且
    rsi2 < rsi2_max) + **标的级**防御层 (财报黑窗 / 近20日异动 / 财报上涨跳空豁免),
    **不含**槽位、行业上限、现金可用性 —— 那些属分配阶段的"有没有位子", 不代表引擎不想要它。
    出场侧冲突判定与入场候选筛选**共用这一份函数**, 保证两处口径不漂移。
  - **连加仓一起跳过** (`conflict_held` 集合): 用户说的是「不卖」, 不是「买更多」。放任加仓会把
    一只刚跌破 −7% 止损线的票补到单票 20% 敞口, 且加仓把止损基准换成加权均价 (等效止损外移到
    ≈−8.4%), 风险叠加而非持平 —— 那是用户未批准过的组合效果 (红线3)。
  - 作用范围**仅策略仓**。存量仓 (legacy) 保护性止损/止盈/换仓照旧卖出 (它们承担给引擎供血的
    职责; 当前 `legacy_positions` 为空)。
  - ⚠️ **代价必须记住**: 这条规则会让 **−7% 止损在「超卖但仍在 SMA200 之上」的标的上失效** ——
    急跌砸出止损的票往往正好 rsi2 极低, 所以不是边角情形, 2026-10-14 一次就命中两只
    (AMAT −9.75% / SOXQ −4.96%, 两张 stop_loss 全被取消)。`time_stop` 同样会被抵消,
    理论上可出现"持仓天数到期却天天被取消"的长持。**用户已知并选择如此。**
  - ⚠️ 与纸面轨道**不再一致**: `paper.py:_wash_conflicts` 仍是「保留卖单跳过买单 (出场优先)」。
    两条轨道对同一冲突的处置相反, 比较挑战者 edge 时要记得这一项差异。

### journal 完成标记的硬约定 (2026-10-12 查出闸门假阴性后固定)

幂等闸正则 (`daily.py:276` / `session.py:139`) 是 `^\s*(status|preclose):\s*completed\s*$`,
**只认独立裸行**。

- **主跑 journal** (preclose / wrapup / full): 标记必须是**裸行** `status: completed`
  或 `preclose: completed`, **不加 `- ` 列表符号**。
- **侧记 journal** (morning / screen / 研究 / 测试): 一律写成 `- status: completed`,
  它的"匹配不上"**正是我们要的** —— 闸门扫当日全部 `journal/<date>*.md`, 侧记若被匹配上
  会把当晚主跑整天挡掉 (2026-09-03 假阳性事故)。
- ⚠️ 因此**绝不要把正则放宽成允许 bullet**。
- 沿革: 2026-09-21 → 10-09 我把主跑标记写成了 bullet, 闸门假阴性 16 个交易日 (未发生重复下单)。
