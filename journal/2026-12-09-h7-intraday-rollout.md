# 2026-12-09 方案 B 改为盘中每小时 (H7) + 定时任务/常驻会话重建 (侧记)

- status: completed
- 用户指示: 「按H7实施」「定时任务和会话都要重新搞」「定时任务参考一下开市时间」; 前置: 「先回测」「前后20分钟不跑」「原有主跑不要了」「自动下单」
- 动作: 改 `scripts/daily.py` + 文档 + 新建 4 个定时任务; **零下单 / 零账本手工改动**

## 代码 (`scripts/daily.py`)
- 新增 `--phase intraday`: 只跑 QQQ LEAP; 只需 QQQ 一只券商实时报价; 不设当日幂等闸 (去重靠方案 B 意图登记);
  写 `state/preclose_status.json` (phase=intraday, 只升不降, 记 intraday_runs) 使 17:45 wrapup 不退化成完整主跑
- 新增**开市时间闸** `intraday_market_gate`: Alpaca 交易日历 (只读) 当日开收盘, 只在 [开盘+20, 收盘−20] 放行; 取不到日历 fail-closed
- pending 模板新增 `intraday` (当日 15:40 收口, 仅 fail-safe 用)
- 测试: 单测 20/20 OK; 干跑 0 anomaly 2.4s; 临时仓库副本实跑: QQQ 651 → no_action / QQQ 638 → 第 4 档 needs_session_chain;
  wrapup 识别标记不退化; 闸: 09:49 拦 · 09:50 放 · 15:40 放 · 15:41 拦 · 半日市 11-27 12:40 放/12:50 拦 · 12-25 休市拦

## 定时任务 (全部唤醒到本会话 session_012UWQbRMttZh4GCQwj34MR9)
| 任务 | cron | id |
|---|---|---|
| QQQ 盘中每小时 | `CRON_TZ=America/New_York 50 9-14 * * 1-5` | trig_01SFBFvgRDs13BsaAsLonnZx |
| QQQ 盘中收口窗 | `CRON_TZ=America/New_York 32 15 * * 1-5` | trig_018HLCFwY6FvWGp13RVW5fgP |
| 晨间核查 | `CRON_TZ=America/New_York 45 10 * * 1-5` | trig_011AZ6tWBmtvndUzptFnGPSF |
| 收盘后收尾+战报 | `CRON_TZ=America/New_York 45 17 * * 1-5` | trig_012a13MY819ZafkU6PsbESTM |

- 旧 `trig_01PqeuvMEsyXbTKJQ7njyVcR` 等与旧常驻会话在当前账户均 not found → 无法也无需停用
- `connectors` 参数本组织仍不可用 (同 2026-09-11); 任务唤醒的是本会话, 本会话已持有 Robinhood MCP 连接器
- 收口窗由回测的 15:40 提前到 15:32 触发: 15:40 触发时 daily.py 实际运行已过 15:40, 会被闸自己挡掉

## 已知风险
- 方案 B 下单前存意图那一串 (snapshot/claim/写回 Main/reconcile) 仍未实盘走过; 首次触发将在多窗口下发生
- 每个盘中窗口都会 push Main (标记 + 观察记录), 提交数会明显增多
