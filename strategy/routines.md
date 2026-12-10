# Routine 唤醒词 (2026-08-08 精简版 · 2026-08-14 起全部唤醒到常驻对话)

原唤醒词每条 800-1500 字, 且与 `playbook.md` 高度重复 —— 一旦改流程要同时改两处, 界面里的那份
还改不了 (Routine 文本无法在线更新, 只能重建)。现把流程搬进 `scripts/session.py`,
唤醒词只保留「我是谁、跑哪个窗口」。

`session.py brief` 会自己判断时间窗口、检查幂等、读所有账本与待执行文件, 打印这一次的精确清单
(含要调的 MCP 与参数, 以及可直接复制的 `daily.py` 命令行)。**它只调度, 不做任何交易决策** (红线2)。

---

## 会话模式: 全部唤醒到常驻对话 (2026-08-14 用户「所有的主跑 晨间 等全部都推送到这个对话框」)

四条 Routine 已重建为 **persistent_session 自绑定** —— 每次触发唤醒同一个常驻对话
`session_01NYPNGq5j25cGqpoLrWiA7t`, 所有主跑/晨检/战报/周度刷新的过程与产出都出现在该对话里,
所有过程与产出都出现在该对话里。(⚠️ 2026-10-12 起 execution.mode=auto_buys, 正股买单当场成交, **不再需要用户回「执行」**; 只有 4B-failsafe 退回 pending 时才需要。期权开仓仍需用户在 App 手动下单。) 新窗口模式 (2026-08-13) 的四条触发器停用保留。
当前触发器清单:

| Routine | cron (UTC) | trigger ID | 状态 |
|---|---|---|---|
| **收盘前主跑 (15:20 ET)** | `20 19 * * 1-5` | `trig_01PqeuvMEsyXbTKJQ7njyVcR` | ✅ 2026-09-11 创建并挂好连接器 → 常驻对话; 首跑 2026-09-11 15:20 ET |
| 收盘后收尾 wrapup **+ 战报** (17:45 ET) | `45 21 * * 1-5` | `trig_01W1rzTiiZBaRc2taYzV6tKX` | ✅ → 常驻对话 (2026-09-11 吞并 18:45 战报) |
| 晨间核查 (10:45 ET) | `45 14 * * 1-5` | `trig_01CtgM6KvCBKywWzEtAEkNia` | ✅ → 常驻对话 |
| ~~收盘战报 (18:45 ET)~~ | `45 22 * * 1-5` | `trig_01DHhgMt8zbcyfwR9AfwTn85` | ⏸ **2026-09-11 停用, 已并入 17:45** (保留可回退) |
| 周度股票池刷新 (周一 **13:00** ET) | `0 17 * * 1` | `trig_01PvM5Mj89pokXgPwkMECZrd` | ✅ → 常驻对话 (2026-09-11 由 15:00 提前, 避开与 15:20 收盘前主跑只差 20 分钟的相撞) |
| (旧) 主跑 · 每次新窗口 | `45 21 * * 1-5` | `trig_01Y566pgrN57xjs2RXZN3Mad` | ⏸ 2026-08-14 停用 (保留可回退) |
| (旧) 晨间核查 · 每次新窗口 | `45 14 * * 1-5` | `trig_019cdJ9TLSZfZhQDN77bEGrX` | ⏸ 2026-08-14 停用 (保留可回退) |
| (旧) 收盘战报 · 每次新窗口 | `45 22 * * 1-5` | `trig_01LSG22K25Jgqc9SR19YNVef` | ⏸ 2026-08-14 停用 (保留可回退) |
| (旧) 周度股票池刷新 · 每次新窗口 | `0 19 * * 1` | `trig_01W7opsqjExxvDSHGsxUeKYq` | ⏸ 2026-08-14 停用 (保留可回退) |
| (旧) 晨检首跑健康检查 08-14 一次性 | run_once 15:15 UTC | `trig_01FBwEJyR9fQMu1UQWQPtSy6` | ⏸ 2026-08-14 停用 (专查新窗口模式, 切换后会误报) |
| (更旧) 主跑 → 长久会话 session_017Jqv… | `45 21 * * 1-5` | `trig_01JjYFiFewuCPxSEDauXmafN` | ⏸ 2026-08-13 停用 |
| (更旧) 晨检+战报 → 长久会话 session_017Jqv… | `45 14,22 * * 1-5` | `trig_01MieoRch6D7Um9fY65yBGCW` | ⏸ 2026-08-13 停用 |
| (更旧) 周度股票池刷新 → 长久会话 session_017Jqv… | `0 19 * * 1` | `trig_01Mum8dwjyp3khnYeFYtipbw` | ⏸ 2026-08-13 停用 |

⚠️ **连接器注意** (2026-08-13 实测, 2026-08-14 依旧): 经 API 建的触发器**带不上 Robinhood
(cash-printer) 连接器** (平台限制: 连接器只能从持有可传递授权的会话或 Routines 界面带入;
本次四条新触发器创建时平台同样警告 no passable connector grants)。**用户需在 claude.ai
Routines 界面为四条新 Routine 手工添加 Robinhood 工具** (老流程, 用户 2026-08-13「我可以
自己加 robinhood 工具」)。常驻对话本身持有 cash-printer, 触发唤醒时连接器是否随会话自带
待 08-14 首跑实测; 唤醒词均已内置缺连接器时的安全行为: 主跑不交易只通知 / 晨检不动单只通知 /
战报照发但注明「券商侧未核对」/ 周度刷新不刷新只通知。

**仓库源**: 常驻对话已绑定仓库 `yihuaH/Claudeaqos` (本会话即在其中工作), 新窗口模式的
缺仓库问题理论上消失; 四条唤醒词仍保留 `add_repo` 自举兜底 (容器重建后仓库源丢失时自救)。

注: cron 为 UTC, 按夏令时 (ET=UTC−4) 换算; 冬令时 (ET=UTC−5) 需整体 +1 小时重调。

---

## 通用约定 (三个 Routine 都一样)

```
cd /home/user/Claudeaqos && git fetch origin Main && git checkout -B Main origin/Main \
  && python3 scripts/session.py brief --window <窗口> --workdir <scratchpad>
```

照它输出的清单执行。规则以 `CLAUDE.md` 硬性红线 + `strategy/playbook.md` 为准。
回写一律 push origin Main; 若被拒则 push 工作分支再开 PR 合并回 Main (CLAUDE.md 分支约定)。

下方 ①②③ 为 2026-08-13 新窗口版唤醒词存档; 2026-08-14 常驻对话版仅措辞微调
(「新窗口缺 Robinhood 连接器」→「本会话缺 Robinhood 连接器」+ 各自的 add_repo 自举兜底),
流程完全一致, 以触发器内实际文本为准。

---

## ① 收盘后主跑 (~17:45 ET / 21:45 UTC, 交易日) — 已部署唤醒词

```
Claudeaqos 每日主跑 (收盘后单跑窗口)。先执行: cd /home/user/Claudeaqos && git fetch origin Main
&& git checkout -B Main origin/Main && python3 scripts/session.py brief --window main_run
--workdir <sp> (<sp>=本会话的 scratchpad 临时目录)。照输出的清单逐步执行; 规则以 CLAUDE.md
硬性红线 + strategy/playbook.md 为准。清单里的 MCP 取数必须会话亲自做 (驱动器碰不到),
其余走 scripts/daily.py。回写提交 push origin Main; 若 push Main 被拒 → push 到工作分支并开 PR
合并回 Main, 并在通知用户时说明。若本会话没有 mcp__cash_printer__* 工具 → 按红线6 不交易、
写日志、通知用户「新窗口缺 Robinhood 连接器, 请在 Routines 界面为本 Routine 添加」。
```

## ② 晨间核查 (~10:45 ET / 14:45 UTC, 交易日) — 已部署唤醒词

```
Claudeaqos 晨间核查。先执行: cd /home/user/Claudeaqos && git fetch origin Main && git checkout
-B Main origin/Main && python3 scripts/session.py brief --window morning --workdir <sp>
(<sp>=本会话的 scratchpad 临时目录)。照输出的清单执行; 规则以 CLAUDE.md 硬性红线 +
strategy/playbook.md 为准。休市或无动作无异常 → 静默结束不打扰用户。有回写则 push origin Main;
若被拒 → push 到工作分支并开 PR 合并回 Main。若本会话没有 mcp__cash_printer__* 工具 →
不做任何交易/撤单动作, 通知用户「新窗口缺 Robinhood 连接器, 请在 Routines 界面为本 Routine
添加」后结束。
```

## ③ 收盘战报 (~18:45 ET / 22:45 UTC, 交易日) — 已部署唤醒词

```
Claudeaqos 收盘战报。先执行: cd /home/user/Claudeaqos && git fetch origin Main && git checkout
-B Main origin/Main && python3 scripts/session.py brief --window report --workdir <sp>
(<sp>=本会话的 scratchpad 临时目录)。照输出的清单执行; 规则以 CLAUDE.md 硬性红线 +
strategy/playbook.md 为准。本窗口只读, 绝不自行代跑下单; 例外: 用户在本窗口明确说「执行」时按
playbook §4C/§4D 执行 pending 清单。有回写则 push origin Main; 若被拒 → push 到工作分支并开 PR
合并回 Main。若本会话没有 mcp__cash_printer__* 工具 → 仍发战报但注明「券商侧未核对 (缺
Robinhood 连接器, 请在 Routines 界面为本 Routine 添加)」。
```

---

## 为什么保留 `--window` 而不全靠自动判断

`session.py` 能按 ET 时刻自动判窗口, 但 Routine 可能因平台排队而延迟触发 (实测有过 worker 重启导致
迟到)。显式指定窗口可以避免「主跑迟到 40 分钟被判成战报窗口」这类错配。自动判断保留给人工调用
(`python3 scripts/session.py brief`)。

## 常驻对话模式的注意点 (2026-08-14 起)

- **用户回复「执行」(2026-10-12 后只剩两种场合)**: ① **4B-failsafe** —— 正股买单 place 被平台
  分类器拦截后退回了 pending 清单; ② **期权开仓** —— 会话根本下不了单 (平台限制), 参数发在对话里
  2026-10-12 起期权也由会话自动下单 (仅单腿), 故正常日**两轨都无需用户回复**; 只有 place 被拦
  退回 pending 时才需要。
  清单存在 Main 上、与会话无关, 在常驻对话或任意有人值守会话里说「执行」皆可, 按 playbook 4C/4D 消费。
- **跨会话 context**: 虽然常驻对话有连续记忆, 但一切仍以 Main 上的账本/journal/pending 文件
  为准 (既定原则, 对话可能被平台压缩/摘要, `state/weekly_call_*_last_orders.json` 等回收
  context 文件继续存在)。
- **长对话风险**: 所有窗口挤同一对话, 会话上下文会持续变长被摘要; 各窗口本就设计成
  幂等 + 以 Main 文件为准, 摘要丢细节不影响正确性。
- **旧会话**: 新窗口模式的历史会话与更早的 session_017Jqv… 均保留可查, 只是不再被唤醒。

## 维护约定

- **流程变更只改 `scripts/session.py` 的 `CHECKLIST` + `playbook.md`**, 唤醒词不动。
- Routine 的**会话绑定方式** (常驻对话 vs 每次新窗口) 无法在线修改, 只能删掉重建;
  经 API 重建后需在界面补挂 Robinhood 连接器 (见上)。
- 唤醒词里若仍残留旧的分支名或 confirm 闸门描述, 一律以 `CLAUDE.md` 与 `playbook.md` 为准
  (CLAUDE.md「分支约定」已有同款声明)。
- `session.py` 输出的清单是**摘要**, 细则 (4A/4C/4D 的逐步协议) 仍在 `playbook.md`;
  两者冲突以 playbook 为准。


---

## ④ 收盘前主跑 (~15:20 ET / 19:20 UTC, 交易日) — 2026-09-11 已创建 `trig_01PqeuvMEsyXbTKJQ7njyVcR`

> ### ⚠️ 2026-10-19 起 `daily.py` 多了两个参数, **唤醒词原文里没有, 别照抄漏掉**
>
> QQQ LEAP 轨道接线 (`phase_qqq_leap`, `funding_priority:1`) 引入:
>
> | 参数 | 什么时候要传 | 漏传的后果 |
> |---|---|---|
> | `--cash <实时 cash>` | **每次都传** | 不传则 LEAP 的防杠杆闸退化为只看 `buying_power`。当前账户 `buying_power == cash` 所以看不出差别, **一旦券商开放借贷就会变成"可以动用借来的钱"** (红线3 明令禁止) |
> | `--leap-chain <含 delta 的券商期权报价>` | 只在 `leap.window` 说需要时 (有持仓 或 当日有入场信号) | 有持仓却不传 → `qqq_leap.resolved=needs_session_chain` 并升 anomaly, **当日止盈/时间止损没判定**。驱动器会明确报出来, 不会静默 |
>
> 即正常日 (无持仓无信号) 只需补 `--cash`; `--leap-chain` 由 `plan.json` 的
> `qqq_leap.session_action_required` 逐步告诉你怎么取、取完跑什么。


**背景**: 4C 执行协议 2026-09-10 换代后, 实测收益全在「不跨夜进场」这一项 (+0.42 pp/笔,
研究见 `journal/2026-09-10-preclose-research.md`)。故把**时间敏感的关键路径**移到收盘前,
纸面轨道/行情核对/journal 留在 17:45 的 `--phase wrapup`。

```
Claudeaqos 收盘前主跑 (关键路径)。先执行: cd /home/user/Claudeaqos && git fetch origin Main
&& git checkout -B Main origin/Main && python3 scripts/session.py brief --window preclose
--workdir <sp> (<sp>=本会话的 scratchpad 临时目录)。照输出的清单逐步执行; 规则以 CLAUDE.md
硬性红线 + strategy/playbook.md 为准。⚠️ 本窗口时间敏感: 若现在已过 15:40 ET 就**不要开跑**,
写日志说明并结束 (17:45 的 wrapup 会 fail-safe 退化为完整主跑, 出场照下)。⚠️ 当日实时价必须用
mcp__cash_printer__get_equity_quotes 的原始输出传 --quotes, 绝不可用 integrations.py quotes
(延迟 15 分钟)。

✅ **2026-10-14 已在线更新** (用户当日授权会话调 `update_trigger`)。上方是旧存档文本, 其中
「买单只写 pending 绝不 place」与「期权走手动 App 通道」均已过期。新文本的改动:
- 买单/加仓单 → **auto_buys 直接 review → place**, 不再写 pending 不再等「执行」
- 单腿期权开仓 → **同样自动 place** (多腿被 Robinhood API 400 拒, 故形态必须 single)
- 🛟 fail-safe 明确写了 **「被拦」≠「停止下单」**: 只有被拦那张退回 pending, 其余未尝试过的
  仍须逐张 place (2026-10-13 曾把两者混为一谈, 漏掉一张本可成交的买单)
- 新增**三个必传输入**: `--quotes` (券商实时价) · `--positions` (否则 position_check 静默
  降级成 skipped, 10-13 踩过) · `--earnings state/earnings_cache.json`
- journal 标记强调**裸行** `preclose: completed` (带 bullet 会让幂等闸匹配不上)
- 报告格式: ════ 分界线开头, **需要用户动作的清单放最后**
- 删掉了已失效的「首次跑请额外记录」观察项段落
- 开头加了一句 **「仓库 > 唤醒词」**, 以后再出现冲突判据仍然清楚

⚠️ 更新后已核对: 连接器 `cash-printer` 仍在、cron `20 19 * * 1-5` 未变、
`persistent_session_id` 仍指向常驻对话、`next_run_at` 2026-10-14T19:20:00Z 正常。
**三条其余 Routine (10:45 晨检 / 17:45 收尾 / 周一 13:00 刷池) 本次未改**, 它们的文案没有过期内容。
**建议改法** (需用户批准后由 update_trigger 应用): 把那句换成
「正股买单按 playbook 4B-auto 直接 review→place; 被分类器拦则退回 4B-failsafe 写 pending 不重试。
成交后必须立即发执行报告并点名旗标项。期权开仓仍只写 pending_option_orders.json + 发 App 参数
(今日 15:30-15:45 ET 窗), 会话下不了期权单」。回写 push origin Main; 被拒则 push 工作分支开 PR。若本会话没有
mcp__cash_printer__* 工具 → 按红线6 不交易、写日志、通知用户。
```

**与 17:45 窗口的关系**: 17:45 的唤醒词不变 (仍 `--window main_run`), 但 `session.py` 现在会
按 `state/preclose_status.json` 提示该跑 `--phase wrapup`, 且 `daily.py` 自己会在当日
preclose 未完成时 **fail-safe 退化为完整主跑**。**部署收盘前 Routine 后无需改 17:45 的唤醒词。**

⚠️ **连接器仍需用户手工挂 (2026-09-11 复验, 老限制未解)**: `create_trigger` 虽已有
`connectors` 参数, 但本组织**不可用** (实测返回 "the connectors parameter is not available
for this organization")。故本 Routine 建成时 `mcp_connections: []`, 创建工具亦明确告警。
**已由用户于 2026-09-11 16:27 UTC 在 claude.ai Routines 界面手工挂上 "cash printer"**
(uuid `30bad367-f2b5-4d4f-bdda-d19719ecc17a`, 与另四条同一连接器; 界面编辑同时补全了
`allowed_tools`)。**今后经 API 新建任何 Routine 仍须重复这一步**, 别忘。
挂之前触发会按红线6 不交易、只写日志通知, 不会造成损害。

**实际部署记录**: 唤醒词在创建时已按 2026-09-11 的最新契约写全 (含 `--emit-symbols` 取清单、
券商实时报价两道硬闸、两个执行窗 15:30-15:45 / 15:30-15:55、`preclose: completed` 标记键、
首日观察项)。与本文下方的存档文本若有出入, **以触发器内实际文本为准**。


---

## ⚠️ 平台限制: 经本工具**改不了别的会话的唤醒词** (2026-09-11 实测)

`mcp__Claude_Code_Remote__update_trigger` 对唤醒到**常驻对话** (非本会话) 的 Routine:

| 字段 | 能否经 API 改 |
|---|---|
| `name` / `cron_expression` / `enabled` | ✅ 可以 (本次已用) |
| **`prompt` (唤醒词正文)** | ❌ **拒绝** — "editing the prompt of a routine whose fires deliver into a session that is not your own is not available via this tool" |

(创建时带 prompt 是可以的 —— 收盘前主跑那条就是这么建的; 只有**事后编辑**被拦。)

**因此流程变更一律走 `scripts/session.py` 的 `CHECKLIST`**, 不碰唤醒词 —— 这本来就是本仓库既定的
维护约定 (见上「维护约定」段), 现在它从"最佳实践"变成了"唯一可行路径"。唤醒词只说
「照 `session.py brief` 输出的清单执行」, 所以改清单等于改流程。

**唤醒词正文确实需要改时, 只能由用户在 claude.ai Routines 界面手工改。** 当前已知两处待改
(都只是措辞, 不影响行为, 不急):
1. **收盘前主跑** (`trig_01PqeuvMEsyXbTKJQ7njyVcR`): 正文里仍写「盘前」, 应为「收盘前」
   (2026-09-11 改名, 见 `journal/2026-09-10-preclose-impl.md` 的改名段)。
2. **周度股票池刷新** (`trig_01PvM5Mj89pokXgPwkMECZrd`): 正文仍写「须在当天 17:45 ET 收盘后主跑
   之前跑完」, 真实死线已是 **15:20**。**缓解措施已就位**: 该唤醒词自带「读 CLAUDE.md」, 而
   CLAUDE.md 的「每日节奏」段已写明周一硬约束与 15:10 停手护栏。

---

## 🔴 会话模式必须是 Auto, 不能是 Plan (2026-10-30 用户「以后自动 不要plan」)

**现象**: 2026-10-30 当天 **两个定时任务都被 plan mode 挡住** —— 15:20 收盘前主跑
(`trig_01PqeuvMEsyXbTKJQ7njyVcR`) 与 17:45 收尾 (`trig_01W1rzTiiZBaRc2taYzV6tKX`) 触发时,
会话处于 plan mode。plan mode 禁止一切非只读操作且明言 supercedes 其它指令, 所以**两次都没能
直接执行**, 只能先只读核实 → 写计划 → 等用户批准。

**实际代价 (不是理论风险)**:
- 15:20 那跑获批时已 15:24, 到 15:30 取 LEAP 期权链时**期权窗 15:30–15:45 只剩 15 分钟**,
  三档梯子做不完 → 当日只在用户额外授权超窗后抢下 148/85 两档, **年期档 (330) 彻底错过**
  (后来查明它本就被点差闸否决, 但那是运气, 不是流程保障)。
- 17:45 那跑同样等批准, 开跑时 17:56。

**用户指示 (2026-10-30)**: 「以后自动 不要plan」。

**怎么改 (只有用户能改, 会话无权)**: 在**输入框旁边的模式下拉**里选 **Auto**
(选项为 Accept edits / Plan / Auto)。
⚠️ **以下都无效, 不要去试也不要建议用户去试**:
- 命令行参数 (`--dangerously-skip-permissions` / `--permission-mode`) 改不了本会话模式
- 云会话**忽略** settings 文件里的 `defaultMode: "bypassPermissions"` 与 `"dontAsk"`
- 云会话不提供 Bypass permissions 选项
(Auto 只在用户组织允许且所选模型支持时出现。云会话在任何模式下都不就文件编辑提问。)

**若只想少被问具体命令** (与本条不同的需求): 往仓库 `.claude/settings.json` 的
`permissions.allow` 加规则并提交 —— 但只有**单仓库**会话会读它。

📌 **会话侧的纪律**: 若定时任务触发时发现自己在 plan mode, **不要硬跑**(跑不了), 也不要假装
跑过。按 2026-10-30 的做法: 只读核实事实 → 把时间窗与代价写清 → `ExitPlanMode` 请用户批准,
并在报告里点明「本窗口因 plan mode 延迟了 N 分钟」。

---

## ⑤ 2026-12-09 重建: 盘中每小时 H7 + 晨检 + 收尾, 全部唤醒到新常驻会话

**起因**: 用户 2026-12-09「按H7实施」「定时任务和会话都要重新搞」。旧常驻会话
`session_01NYPNGq5j25cGqpoLrWiA7t` 与上表全部 `trig_…` 在当前账户下**均查不到** (get_trigger /
get_session 返回 not found, list_triggers 为空), 故不是「停用旧的」, 而是**整套重建**。
- 🔀 **同日 14:00 ET 再迁** (wrapup 随后 14:03 又迁到 `session_012UWQbU4qZAiv5eokrg4oH9`, 见下表): 盘中与 wrapup 两个任务都改唤醒 **`session_012UWQbS2MfikxygCAYACTk3`** (现行, 用户「把每小时的自动运行会话改到这里」「wrapup 也改到这里」); 唤醒词不变。下一行的会话已不再被唤醒。
- **(原) 新常驻会话 = `session_012UWQbRMttZh4GCQwj34MR9`** (当时; Robinhood 连接器由用户当日在
  claude.ai 加为自定义连接器 "Robinhood MCP", 会话内工具前缀 `mcp__Robinhood_MCP__*`)。
- **15:20 收盘前主跑退役** (用户「原有主跑不要了」), 由盘中每小时窗口替代。`daily.py --phase intraday`
  会写 `state/preclose_status.json` (phase=intraday), 故 17:45 wrapup **不会** fail-safe 退化。
- 周一 13:00 刷池维持停用 (2026-11-05 起), 本次不重建。
- 回测依据: `strategy/proposals/qqq-planb-intraday-vs-daily.py` + `journal/2026-12-09-planb-intraday-backtest.md`。

| 任务 | cron | 说明 |
|---|---|---|
| QQQ 盘中 :17 / :32 / :47 (2026-12-10 用户「改成15分钟」) | `CRON_TZ=America/New_York 17 10-15 * * 1-5` · `32 …` · `47 …` | `trig_01RrUmA6qGwgghJJcziNvGb9` / `trig_01JzvnKvZMsMpRRZCpxo9Xoq` / `trig_015HkkWHUay63unJMHgQSWdd` → 同一会话 `session_012UWQbS2MfikxygCAYACTk3`, 唤醒词与 :02 任务逐字相同; 15:32/15:47 由开市时间闸挡掉。建时无法附连接器, 由用户在界面补 Robinhood MCP |
| QQQ 盘中每小时 :02 (原唯一盘中任务) | `CRON_TZ=America/New_York 2 10-15 * * 1-5` | `trig_01RLnUxzyUsKP1JpMYAbUfyJ` → `session_012UWQbS2MfikxygCAYACTk3` (旧 `trig_01SFBFvgRDs13BsaAsLonnZx` 已停用)。10:02 11:02 12:02 13:02 14:02 15:02 (2026-12-09 同日由 `50 9-14` 改来; 开市时间闸改为首尾各 30 分钟) |

🕐 **开市时间闸** (用户「定时任务参考一下开市时间」): cron 不认休市日/半日市, 故 `daily.py --phase intraday`
自己按 Alpaca 交易日历只在 [开盘+20, 收盘−20] 放行 —— 休市日全部静默; 半日市 (13:00 收盘) 只跑到 11:50。
收口窗从回测的 15:40 提前到 **15:32 触发**: 会话从唤醒到跑 daily.py 要几分钟, 15:40 触发会被闸自己挡掉。
| ~~QQQ 盘中收口窗~~ ⏸ 停用 | `CRON_TZ=America/New_York 32 15 * * 1-5` | 15:32 触发, 留 ~8 分钟取数/下单, 决策点落在 15:40 闸限之前 (闸限 = 收盘−20 分) |
| ~~晨间核查~~ ⏸ 停用 (用户 2026-12-09) | `CRON_TZ=America/New_York 45 10 * * 1-5` | 原文沿用 ② |
| 收盘后收尾 + 战报 | `CRON_TZ=America/New_York 50 17 * * 1-5` | 原文沿用 ①; 2026-12-09 用户改 17:45→17:50 ; 现行 = `trig_01BunD7DD2AeMXmRHbVG96dQ` → 会话 `session_012UWQbU4qZAiv5eokrg4oH9` (用户 14:03 ET 定; `trig_012a13MY819ZafkU6PsbESTM` 与 `trig_01MQGMXEN9r8qJVQJHbzytkE` 均已停用) |

⚠️ 工具名: 仓库其他文档/`session.py` 清单里写的 `mcp__cash_printer__<工具>`, 在新会话里一律对应
`mcp__Robinhood_MCP__<同名工具>` (同一 Robinhood agent MCP, 只是连接器名不同)。

### 盘中唤醒词 (:02/:17/:32/:47 四个任务同一正文; 2026-12-09 加 SGOV 4b 段, 2026-12-10 加 4c 频率开关)

```
Claudeaqos · QQQ 方案 B 盘中窗口 (:02 每小时常开; :17/:32/:47 三个任务按距下一档的距离开关, 最密每 15 分钟; 2026-12-09/10 用户批准, 自动下单) + SGOV 闲置现金停放 (2026-12-09 用户「用SGOV吧」)。
🔇 静默规则 (用户 2026-12-09「如果没有下单就不发消息」): 本轮若没有下单、成交、撤单或异常 → 最终回复**完全不写文字** (不写总结、不写「无事」、不写下次时间)。只有下单/成交/撤单/异常/缺工具时才发报告。
仓库 > 唤醒词: 规则以 CLAUDE.md 硬性红线 + README「QQQ V2 方案 B」为准。若会话处于 plan mode: 只读核实后 ExitPlanMode 请批准并报告延迟。
0) cd /home/user/Claudeaqos && git fetch origin Main && git checkout -B Main origin/Main。开市时间以 daily.py 的开市时间闸为准 (Alpaca 交易日历, 开盘后/收盘前各 30 分钟不跑, 自动处理休市日与半日市): plan.json 的 stopped 以「盘中开市时间闸」开头 → 静默结束, 不发报告。
1) 必须有 Robinhood 工具 (mcp__Robinhood_MCP__* 或 mcp__cash_printer__*), 缺 → 不交易, 通知用户后结束。账户只用 802095265。
2) 只读取数: get_portfolio、get_option_positions nonzero=true、get_option_orders state_group=open (另查 state=filled 且 updated_at_gte=今天, 勿用 created_at_gte 找 GTC 成交)、get_equity_positions、get_equity_quotes ["QQQ","SGOV"]。与 state/qqq_leap_positions.json 逐张比对 (SGOV 由 daily.py 的持仓一致性闸对 state/cash_park_positions.json 核对); GTC 已成交 → 用券商稳定成交 ID 按 qqq_leap.py apply --plan-b-live 回写。无法解释的不一致 → 停手、写 journal、通知 (红线6)。
3) 报价存 <sp>/q.json ({"QQQ": last_trade_price, "SGOV": last_trade_price}), 券商正股持仓映射存 <sp>/pos.json, 然后跑:
   python3 scripts/daily.py --phase intraday --date <今天ET> --portfolio-value <total_value> --buying-power <buying_power> --cash <cash> --positions <sp>/pos.json --quotes <sp>/q.json --workdir <sp>/intra-<HHMM> --out <sp>/intra-<HHMM>/plan.json
4) 看 plan.json 的 qqq_leap.resolved:
   · no_action → 方案 B 无事 (仍须看 4b 的 SGOV 停放)。只提交 state/ 的变化 (preclose_status.json 与 plan_b_observation); 4b 也无单 → 不发报告 (按静默规则, 最终回复不写任何文字)。
   · needs_session_chain → 按 need_chain 区间用 get_option_instruments + get_option_quotes 取**含 delta** 的券商报价, 存为 {"QQQ": {OCC: {bid, ask, delta, ...}}}, 加 --leap-chain 重跑第 3 步。
   · signaled → 照 README 方案 B 协议: qqq_plan_b_execution.py snapshot → claim → 用当前文件 SHA 把意图写回 Main 并确认成功 → (若 4b 有 SGOV 卖单, 先执行 4b 的变现) → 才 review→place 单腿限价 (红线9 auto_buys, 不等用户; 提交开仓单时若 ET 时刻已过 plan.intraday_gate.allowed 的上限 → 本轮不发新开仓单, 出场类照下) → reconcile → 成交后 apply --plan-b-live → 按 gtc_targets 挂 ×1.30 GTC。买单以实时 min(buying_power, cash) 为上限, 不够整张跳过不缩量。保护性卖单 (时间止损/DTE 兜底) 先撤该合约 GTC 再下。保存结果不明或并发冲突 → 重新对账, 本轮不发新单; 提交结果不明 → 保留 ref_id 先查券商, 不重下。place 被平台拦截 → 不重试, 写 state/pending_option_orders.json 并通知。
4b) SGOV 闲置现金停放 (strategy/cash_park.json): 看最后一次 plan.json 的 place_now.cash_park_sells / cash_park_buys。
   · cash_park_sells 非空 → **先于任何期权买单**下 SGOV 卖单 (market + regular_hours + 按 quantity, gfd), 确认 filled 后重新 get_portfolio, 以新的实时 min(buying_power, cash) 按梯子顺序逐张判期权买单, 不够的整张跳过不缩量 (绝不借钱)。
   · cash_park_buys 非空 (只在当日最后窗口且方案 B 本轮无开仓时出现) → 先确认 get_option_orders 无未成交期权买单, 再重新取 min(buying_power, cash); dollar_amount ≤ 它才下 (market + regular_hours + dollar_amount, gfd), 否则整单跳过。
   · 成交后 python3 scripts/cash_park.py apply --date <今天> --fills <[{order_id, side, symbol, qty, price, purpose}]> 回写 state/cash_park_positions.json。SGOV 买卖算「下单」, 要报告。
4c) 检查频率 (用户 2026-12-10「平常一小时一次, 接近了再把其他三个定时任务打开」): 看 plan.json 的 qqq_leap.check_frequency.action —— enable_fast → 用 update_trigger 把 fast_triggers 列出的三个任务设 enabled=true (已启用就不动); disable_fast → 设 enabled=false; keep → 不动。只改 enabled, 不改唤醒词与时间, 绝不动 :02 任务与其他任务。开关本身不算下单, 不单独发报告 (静默规则照旧); 有下单报告时顺带写一行当前频率。update_trigger 失败 → 写 journal 并在下一份报告里说明, 不影响交易。
5) 有下单/成交/撤单/异常 → 写侧记 journal/<date>-intraday-<HHMM>.md (完成标记写成带 bullet 的 `- status: completed`), 按 CLAUDE.md 报告格式 (════ 分界线开头) 发执行报告并点名旗标项。
6) commit + push origin Main; 被拒 → push 工作分支并开 PR, 在报告里说明 (push 被拒属异常, 要报告)。公开文件不写账户号与现金余额。
```

### 晨间核查唤醒词 (10:45 ET)

```
Claudeaqos 晨间核查。先执行: cd /home/user/Claudeaqos && git fetch origin Main && git checkout -B Main origin/Main && python3 scripts/session.py brief --window morning --workdir <sp> (<sp>=本会话 scratchpad)。照输出清单执行; 规则以 CLAUDE.md 硬性红线 + strategy/playbook.md 为准。清单里的 mcp__cash_printer__X 一律用 mcp__Robinhood_MCP__X。QQQ LEAP 的 GTC/持仓核对照 CLAUDE.md 方案 B 要点 (勿用 created_at_gte 找 GTC 成交)。本窗口不发新开仓单 (那是盘中每小时窗口的事)。休市或无动作无异常 → 静默结束。有回写则 push origin Main; 被拒 → push 工作分支开 PR。缺 Robinhood 工具 → 不做任何交易/撤单, 通知用户后结束。
```

### 收盘后收尾 + 战报唤醒词 (17:50 ET)

```
Claudeaqos 收盘后收尾 + 当日战报。先执行: cd /home/user/Claudeaqos && git fetch origin Main && git checkout -B Main origin/Main && python3 scripts/session.py brief --window main_run --workdir <sp> (<sp>=本会话 scratchpad)。照输出清单执行 (应为 daily.py --phase wrapup; 盘中窗口已写 state/preclose_status.json); 规则以 CLAUDE.md 硬性红线 + strategy/playbook.md 为准。清单里的 mcp__cash_printer__X 一律用 mcp__Robinhood_MCP__X。战报须汇总当日全部盘中窗口 (state/preclose_status.json 的 intraday_runs 与 journal/<date>-intraday-*.md), 并照跑 tp_reachability.py (有 LEAP 持仓时)。主跑 journal 完成标记写裸行 `status: completed`。push origin Main; 被拒 → push 工作分支开 PR。缺 Robinhood 工具 → 仍发战报但注明「券商侧未核对」。
```
