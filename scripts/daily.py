#!/usr/bin/env python3
"""
Claudeaqos 每日主跑驱动器 — 把 playbook 中所有"可脚本化"的步骤合并成一条命令。

  python3 scripts/daily.py --date 2026-08-06 \
      --portfolio-value 6171.42 --buying-power 1485.31 \
      --positions <MCP持仓映射.json> --earnings <MCP财报.json> \
      --workdir <scratchpad> --out <plan.json>

会话侧只剩三件必须走 MCP 的事 (本脚本碰不到, 也不应碰):
  1. 跑本脚本**前**: get_portfolio / get_equity_positions / 财报 → 存成 --positions/--earnings 输入;
  2. 跑本脚本**后**: 按 plan.json 的 place_now (4A 卖单 + 4D 期权出场) 逐单 review→place;
     plan.json 的 to_pending (买单) 写 pending 文件待用户「执行」(红线9, 绝不无人值守下单);
  3. 写 journal (用 plan.json 的 journal_facts) + commit/push。

本脚本**只调用各确定性引擎, 绝不重新实现任何决策逻辑** (红线2):
  signals.py / weekly_calls.py / momentum.py / overnight.py / learn.py / paper.py / integrations.py
每条命令与其输出摘要都记入 plan.json 的 command_log, 可审计、可复现。

任何预期外错误 → 立即停止该阶段, 记入 plan.json 的 anomalies, 不吞异常 (红线6)。
纸面轨道 (paper) 失败不影响实盘阶段的产出。
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import date as _date, datetime, timedelta, timezone
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        if default is not None:
            return default
        raise


def save(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.write("\n")


class Runner:
    """跑子命令并记录审计日志; 失败按 critical 决定是否中止本阶段。"""

    def __init__(self):
        self.log = []
        self.anomalies = []
        self.t0 = time.monotonic()

    def elapsed(self):
        return round(time.monotonic() - self.t0, 1)

    def run(self, args, label, critical=True, timeout=900):
        cmd = [PY] + args if args[0].endswith(".py") else args
        _t = time.monotonic()
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO, timeout=timeout)
        # 逐步耗时 (2026-09-11 加): 收盘前关键路径的真实用时是当初退役的核心未知数,
        # 也是用户跳过影子验证后唯一没有数据的一项 —— 让它首日自动产出, 不靠人掐表。
        entry = {"label": label, "cmd": " ".join(args), "rc": r.returncode,
                 "seconds": round(time.monotonic() - _t, 1),
                 "at_seconds": round(_t - self.t0, 1)}
        if r.returncode != 0:
            entry["stderr"] = (r.stderr or "")[-800:]
            self.log.append(entry)
            msg = f"{label} 失败 (rc={r.returncode}): {(r.stderr or '')[-300:]}"
            self.anomalies.append(msg)
            if critical:
                raise RuntimeError(msg)
            return None
        out = (r.stdout or "").strip()
        entry["stdout_tail"] = out[-400:] if out else ""
        self.log.append(entry)
        return out


def parse_json_out(text):
    """引擎多为 stdout 打印 JSON; 取最后一个完整 JSON 对象。"""
    if not text:
        return None
    s = text.strip()
    i = s.find("{")
    if i < 0:
        return None
    try:
        return json.loads(s[i:])
    except ValueError:
        for line in reversed(s.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except ValueError:
                    continue
    return None


# ---------- 符号收集 ----------

def collect_symbols(cfg, uni, plan):
    """一次性收齐所有引擎需要的标的 — 含持仓中已被剔出股池者 (2026-08-05 教训)。

    ⚡ **2026-11-05 性能修**: `etf` 与 `stock_pool` 原先**无条件**并入, 于是 RSI-2 轨道
    `enabled=false` 后仍要为 108 只已无人读的标的取报价 —— 实测 allsyms 126 只, 而唯一在跑的
    QQQ LEAP 只需要 1 只。会话每个窗口要分 7 批调 `get_equity_quotes`, `bars` 也拉 126 只 (13.4s)。
    现按 `config.json enabled` 门控这两组。

    📐 **为什么安全**: 这两组是**入场候选池**, 只被 `signals.py` 的选股循环读; `enabled=false` 时
    该循环本就不产出订单。**持仓是另外几组且一律无条件并入** (`live_holdings` / `overnight_holdings`
    / 各轨道账本), 所以**出场永远有报价**, 不会出现「轨道关了但持仓卖不掉」(红线6)。
    ⚠️ 推论: 把 `enabled` 置回 true, 这两组自动回来, 无需再改代码。
    """
    groups = {}
    rsi2_on = bool(cfg.get("enabled"))
    groups["etf"] = list(cfg.get("etf_universe", [])) if rsi2_on else []
    groups["stock_pool"] = list(uni.get("symbols", [])) if rsi2_on else []
    live = load(f"{REPO}/state/positions.json", {})
    groups["live_holdings"] = sorted(set(live.get("strategy_positions", {}))
                                     | set(live.get("legacy_positions", {})))
    paper = load(f"{REPO}/state/paper_positions.json", {})
    groups["paper_holdings"] = sorted(paper.get("strategy_positions", {}))
    mom = load(f"{REPO}/strategy/momentum.json", {})
    groups["momentum"] = list(mom.get("universe", [])) if mom.get("enabled") else []
    ov = load(f"{REPO}/state/overnight_positions.json", {})
    groups["overnight_holdings"] = sorted(ov.get("strategy_positions", {}))

    opt = []
    for c in ("weekly_calls.json", "weekly_calls_live.json"):
        wc = load(f"{REPO}/strategy/{c}", {})
        if wc.get("enabled"):
            opt += list(wc.get("universe", []))
    for led in ("weekly_call_positions.json", "weekly_call_live_positions.json"):
        L = load(f"{REPO}/state/{led}", {})
        opt += [p["underlying"] for p in (L.get("positions") or {}).values()]
    groups["option"] = sorted(set(opt))
    # SQQQ 短期看跌轨道 (paper, 2026-10-23): 它的标的必须进 allsyms, 否则 bars 与 quotes
    # 都拿不到 SQQQ, 引擎只会报 no_bars/no_quote 空转。持仓也并进来 (出场要报价)。
    sq = load(f"{REPO}/strategy/sqqq_short.json", {})
    sqled = load(f"{REPO}/state/sqqq_short_positions.json", {})
    groups["sqqq_short"] = (sorted(set(sq.get("universe", []))
                                   | set(sqled.get("strategy_positions") or {}))
                            if sq.get("enabled") else [])

    # LEAP 轨道 (实盘, 可多条): underlying 与账本持仓都必须进 allsyms, 否则 qqq_leap.py 的
    # `_derive` 会 SystemExit ("日线里没有 X" / "当日报价里没有 X: 本轨道拒跑")。
    # ⚠️ 不能依赖 GOOGL 恰好在 100 股池里 —— 周度刷池可能把它刷出去, 那会让本轨道在
    #    有持仓的情况下整条挂掉, 止盈/时间止损静默失效 (红线6)。故显式并进来。
    leap = []
    for cname, lname in (("qqq_leap.json", "qqq_leap_positions.json"),
                         ("googl_leap.json", "googl_leap_positions.json")):
        lc = load(f"{REPO}/strategy/{cname}", {})
        if not lc.get("enabled"):
            continue
        if lc.get("underlying"):
            leap.append(lc["underlying"])
        L = load(f"{REPO}/state/{lname}", {})
        leap += [p["underlying"] for p in (L.get("positions") or {}).values()
                 if p.get("underlying")]
    groups["leap"] = sorted(set(leap))

    allsyms = sorted({s for g in groups.values() for s in g})
    plan["symbol_groups"] = {k: len(v) for k, v in groups.items()}
    plan["symbols_total"] = len(allsyms)
    return allsyms, groups


# ---------- 阶段 ----------

def normalize_quotes(path):
    """把券商 get_equity_quotes 原始输出归一成 {"SYM": price} —— 口径与 signals.parse_quotes 一致
    (取 quote.last_trade_price, 只收 state=active)。momentum/options_overlay/price_check 只认简单
    映射, 故在驱动器这一层统一归一, 下游引擎一行都不用改。"""
    raw = load(path)
    if "data" in raw:
        return {r["quote"]["symbol"]: float(r["quote"]["last_trade_price"])
                for r in raw["data"]["results"]
                if r["quote"].get("state") == "active"
                and r["quote"].get("last_trade_price") is not None}
    return {k: float(v) for k, v in raw.items()}


PRECLOSE_MARKER = "state/preclose_status.json"

# 协议常量集中在驱动器里, **由会话照抄, 不得凭记忆composing** —— 2026-09-10 事故:
# 4C 换代当晚主跑会话 fetch 到新代码但沿用对话记忆里的旧口径, 把 valid_until 写成已退役的
# 09:25 ET (commit 79a49ad 事后修正)。散文契约靠会话自觉, 机器可抄的字段才靠得住。
PENDING_TEMPLATES = {
    # 收盘前阶段: 清单当日 15:30-15:55 为**首选窗**; 未执行则**顺延**至次一交易日 09:45-15:55
    # (2026-09-11 用户选「顺延」)。起因: 收盘前窗仅 25 分钟, 当日用户回复落在窗外导致 4 单全部
    # 过期 0 成交 (journal/2026-09-11-preclose.md §7)。顺延不缩短任何东西, 只给漏掉的清单一条
    # 退路, 且次日窗口本就是 2026-09-10 已验证的协议。
    "preclose": {
        "valid_until": "当日 15:55 ET; 未执行则**顺延**至次一交易日 15:55 ET "
                       "(执行窗: 当日 15:30-15:55 → 次日 09:45-15:55; 2026-09-11 用户选「顺延」)",
        "order_valid_until": "same_session_1555_et_then_next_session_1555_et",
        "exec_window_et": "当日 15:30-15:55 → 次日 09:45-15:55",
        "exec_day": "same_day_then_next_session",
        "funding_note": "出场卖单已在本阶段即时成交, 回款即时可用 (limited margin); "
                        "执行时仍取实时 min(buying_power, cash) 为上限, 超出整单跳过不缩量。"
                        "⚠️ 顺延到次日执行时, 实时资金已与生成时不同 —— 必须重取, 不得用 "
                        "buying_power_at_generation",
        "carryover_note": "顺延期内清单保持 status=awaiting_execution, 不标 expired。"
                          "**次一交易日收盘前主跑产出新清单时自动取代本清单** (会话覆写 "
                          "pending_orders.json), 故不存在两份清单并存/重复买入的风险。"
                          "次日 15:55 仍未执行 → status 改 expired, 引擎当晚重算。"
                          "⚠️ 顺延执行的是**生成日的信号与金额** (逐字段引擎输出, 红线2 不得改), "
                          "标的可能已不在当日最优之列 —— 用户可一票否决任一单。",
    },
    # 盘中每小时窗口 (2026-12-09 用户「按H7实施」): 只有 QQQ LEAP 在跑, 不产出股票 pending;
    # 仅为 fail-safe 留一个当日口径, 避免回落到「次日」模板。
    "intraday": {
        "valid_until": "当日收盘前 30 分钟 (常规日 15:30 ET; 盘中窗口产出; 未执行则由下一个盘中窗口按新数据重算, 不顺延)",
        "order_valid_until": "same_session_close_minus_30m",
        "exec_window_et": "产出时刻 → 当日收盘前 30 分钟",
        "exec_day": "same_day",
        "funding_note": "执行时取实时 min(buying_power, cash), 超出整单跳过不缩量",
    },
    # 收盘后阶段 (含 wrapup 回退): 清单次日有效, 必须在 09:30 开盘之后执行
    "full": {
        "valid_until": "次一交易日 15:55 ET (执行窗 09:45-15:55, 推荐锚 10:45 晨检)",
        "order_valid_until": "next_session_1555_et",
        "exec_window_et": "09:45-15:55",
        "exec_day": "next_session",
        "funding_note": "**必须在 09:30 开盘之后执行** —— 出场回款次日开盘才到账; "
                        "执行时取实时 min(buying_power, cash), 不得用 buying_power_at_generation",
    },
}


# 期权待执行清单的时效 —— 与股票分开, 因为期权有自己的点差纪律 (playbook 4D:
# 避开开盘头 15 分钟与**收盘前 15 分钟**的极端点差), 且开仓走手动通道 (agentic 不支持多腿 place)。
OPTION_PENDING_TEMPLATES = {
    # 收盘前产出 (2026-09-11 用户「期权也可以当日马上执行」): 当日执行, 但窗口比股票**更早收口** ——
    # 15:45 后是 4D 明令避开的收盘前极端点差区, 不因为求快就破这条纪律。
    "preclose": {
        "valid_until": "当日 15:45 ET (执行窗 15:30-15:45, 收盘前主跑产出)",
        "order_valid_until": "same_session_1545_et",
        "exec_window_et": "15:30-15:45",
        "exec_day": "same_day",
        "channel_note": "开仓仍走**手动通道** (agentic 暂不支持多腿 place, playbook 4D 注记): "
                        "会话在对话给出 App 参数, 用户手动下单。窗口仅 15 分钟, 会话须"
                        "**先发期权参数再发股票清单** (期权窗口更窄)",
        "spread_note": "15:45 后不得下单 —— 收盘前 15 分钟点差极端 (4D 既有纪律)。"
                       "窗口内未成交 → 次日主跑以新数据重评, 绝不追价 (红线2)",
    },
    # 盘中每小时窗口产出 (2026-12-09 H7): 当日有效, 收盘前 30 分钟收口 (首尾各 30 分钟不跑, 用户指示)
    "intraday": {
        "valid_until": "当日收盘前 30 分钟 (常规日 15:30 ET; 盘中窗口产出; 未执行则由下一个盘中窗口按新数据重算)",
        "order_valid_until": "same_session_close_minus_30m",
        "exec_window_et": "产出时刻 → 当日收盘前 30 分钟",
        "exec_day": "same_day",
        "channel_note": "仅当 place 被平台拦截时才写 pending (红线9 fail-safe), 正常自动下单",
        "spread_note": "开盘后 20 分钟与收盘前 20 分钟不下单 (用户 2026-12-09); 未成交撤单不追价",
    },
    # 收盘后产出 (含 wrapup 回退): 沿用 2026-08-04 用户批准的次日 10:30 窗口
    "full": {
        "valid_until": "次一交易日 10:30 ET (推荐执行窗 09:45-10:30, 等开盘点差收窄)",
        "order_valid_until": "next_session_1030_et",
        "exec_window_et": "09:45-10:30",
        "exec_day": "next_session",
        "channel_note": "开仓走手动通道 (同上)",
        "spread_note": "避开开盘头 15 分钟的极端点差; 未成交按 4D 处置 (撤单, 绝不改限价追单)",
    },
}


def option_pending_template(eff_phase):
    """会话写 pending_option_orders.json 时逐字段照抄 (playbook 4D)。"""
    if eff_phase == "wrapup":
        return {"applicable": False,
                "valid_until": "不适用 — 本阶段不产出期权 pending",
                "exec_window_et": "不适用", "exec_day": "不适用",
                "_note": "当日期权清单由 --phase preclose 产出"}
    t = dict(OPTION_PENDING_TEMPLATES[eff_phase if eff_phase in ("preclose", "intraday") else "full"])
    t["_note"] = "由 daily.py 按 effective_phase 产出, 会话**照抄不改写**"
    return t


def pending_template(eff_phase):
    """会话写 pending_orders.json 时必须逐字段照抄本模板 (playbook 4B)。"""
    if eff_phase == "wrapup":
        # 正常 wrapup 不产出任何 pending (当日清单已由 preclose 产出并可能已执行);
        # 这里**不能**回落到次日模板, 否则会话会误以为要再写一份 (2026-09-10 09:25 事故同型)
        return {"applicable": False,
                "valid_until": "不适用 — 本阶段不产出 pending",
                "exec_window_et": "不适用",
                "exec_day": "不适用",
                "_note": "当日 pending 由 --phase preclose 产出; wrapup 只跑纸面轨道与行情核对。"
                         "若本阶段 fail-safe 退化为 full, effective_phase 会是 full 并给出次日模板"}
    t = dict(PENDING_TEMPLATES[eff_phase if eff_phase in ("preclose", "intraday") else "full"])
    t["_note"] = ("由 daily.py 按 effective_phase 产出, 会话**照抄不改写**; "
                  "隔夜轨道买单另有 same_day_1555_et, 见 playbook 4B")
    return t


def phase_preflight(a, R, plan):
    out = R.run(["scripts/integrations.py", "status"], "integrations.status")
    st = parse_json_out(out) or {}
    plan["data_sources"] = st
    if not st.get("all_ok"):
        R.anomalies.append(f"数据源自诊断未全 ok: {json.dumps(st, ensure_ascii=False)}")
        if not a.force:
            raise RuntimeError("数据源不可用, 按红线6 停止 (--force 可强制继续)")
    plan["macro_vix"] = (st.get("fred") or {}).get("vix")
    # 幂等判定 (2026-09-10 二次修正)。两个独立缺陷:
    #   ① 假阳性 (09-03): 原为对整个文件做子串匹配, 晨检段落误写主跑标记就把当晚主跑判成已跑过
    #      → 改为**锚定行首**, 只认独立成行的 `status: completed`;
    #   ② 假阴性 (09-10 发现): 原只查 `journal/<date>.md`, 但当日哪个窗口先跑就先占这个文件名,
    #      后到的窗口写 `<date>-main.md` 等后缀文件。09-10 主跑的标记就在 `-main.md` 里,
    #      固定文件名的闸门**完全看不到**, 等于主跑幂等一直是失效的 (Routine 重复触发会跑两遍)
    #      → 改为扫当日**全部** `journal/<date>*.md`。
    # 晨检用的是另一个键 `morning_check: completed`, 与本闸互不干扰 (键不同正是为此)。
    # 每个阶段守自己的标记 —— 否则收盘前写完 `status: completed`, 同日 17:45 的 wrapup 会被自己挡住。
    #   --phase preclose      → 认 `preclose: completed`
    #   --phase wrapup / full → 认 `status: completed` (= 当日收尾完成)
    # 晨检的 `morning_check: completed` 与两者都不冲突。
    if a.phase == "intraday":
        # 盘中每小时窗口一天跑 7 次, 不设「当日已完成」闸 —— 重复下单由方案 B 的意图登记
        # (plan_b_order_intents + 确定性 ref_id, scripts/qqq_plan_b_execution.py claim) 去重。
        plan["idempotency"] = {"phase": "intraday", "marker_key": None,
                               "note": "盘中窗口不设当日幂等闸; 订单去重靠方案 B 意图登记"}
        _key = None
    else:
        _key = "preclose" if a.phase == "preclose" else "status"
    jrs = [] if _key is None else sorted(glob.glob(f"{REPO}/journal/{a.date}*.md"))
    _done_in = [os.path.basename(f) for f in jrs
                if re.search(rf"^\s*{_key}:\s*completed\s*$", open(f).read(), re.M)]
    if _key is not None:
        plan["idempotency"] = {"phase": a.phase, "marker_key": f"{_key}: completed",
                               "scanned": [os.path.basename(f) for f in jrs],
                               "completed_in": _done_in}
    jr = f"{REPO}/journal/{a.date}.md"
    if _done_in and not a.force:
        plan["idempotent_skip"] = True
        raise SystemExit(json.dumps(
            {"idempotent_skip": True,
             "note": f"本阶段 ({a.phase}) 当日已完成 "
                     f"({_key}: completed 见 {', '.join(_done_in)}), 幂等结束",
             "scanned": plan["idempotency"]["scanned"]}, ensure_ascii=False))

    # 持仓一致性闸 (2026-08-11 用户「做」批准, 起因 MNST 2:1 拆股):
    # 引擎日线是拆股调整后的 (integrations.py adjustment=split), 账本 entry_price 不是 —
    # 两者不同步时引擎会算出巨额假回撤并触发止损, 而出场卖单在任何制度下都是全自动的,
    # 会在无人干预下卖掉实际没亏的仓位。故放在 preflight 末尾: 早于昂贵的 bars 阶段就停住。
    # 复用主跑已有的 --positions 输入, 不额外调 MCP。
    if a.positions:
        _extra = []
        if os.path.exists(f"{REPO}/state/cash_park_positions.json"):
            # SGOV 闲置现金停放 (2026-12-09): 它的持仓记在独立账本, 不并进来会被判 broker_only 停跑
            _extra = ["--state", f"{REPO}/state/cash_park_positions.json"]
        out = R.run(["scripts/position_check.py", "--broker", a.positions,
                     "--state", f"{REPO}/state/positions.json"] + _extra +
                    ["--out", f"{a.workdir}/position_check.json"],
                    "position_check", critical=False)
        pk = parse_json_out(out) or {}
        plan["position_check"] = {k: pk.get(k) for k in
                                  ("verdict", "compared", "matched", "mismatched",
                                   "kinds", "note")}
        plan["position_check"]["anomalies"] = pk.get("anomalies", [])
        # ⚠️ 闸门"瞎掉但不拦"必须看得见 (2026-10-15 加)。critical=False 意味着本脚本
        #   **崩溃**时只记 anomaly、verdict 留 None —— 一个 null 看起来跟"没事"一样,
        #   而会话是照 plan.json 写战报的。崩溃当晚 (wrapup) 无单可下所以无害, 但同样的崩溃
        #   发生在 15:20 收盘前窗, 主跑会在闸门**从未真正跑过**的情况下继续下单。
        #   这里只把状态写明 (verdict=error / not_run), **不改"拦不拦"的行为** ——
        #   让崩溃变成硬停会反过来挡住出场/止损单 (那是用户的保护), 属用户决定, 不自行改。
        if out is None or not pk:
            plan["position_check"]["verdict"] = "error"
            plan["position_check"]["note"] = (
                "position_check 未产出可解析结果 (崩溃或输入格式不对) → **本次持仓一致性闸实际没有跑**。"
                "主跑按现行设计仍会继续 (critical=False), 故会话必须自行判断是否停手。")
        if pk.get("verdict") == "fail":
            R.anomalies.append(f"券商持仓与账本不一致: {pk.get('note')} "
                               f"明细 {json.dumps(pk.get('anomalies'), ensure_ascii=False)}")
            if not a.force:
                raise RuntimeError("券商持仓与账本不一致, 按红线6 停止 (--force 可强制继续)")
    else:
        # 2026-10-13 我漏传 --positions, 当时这里只写 verdict=skipped 且**不记 anomaly** ——
        # 整整一轮主跑在闸门从未跑过的情况下下了单, 事后才发现。记成 anomaly 后,
        # plan.json 的 anomalies 非空会直接触发会话的红线6 检查, 不再需要靠人留意一个字段。
        plan["position_check"] = {
            "verdict": "not_run",
            "note": "未提供 --positions → **持仓一致性闸本次没有跑**。拆股/漏回写导致的假回撤"
                    "不会被拦住, 而出场卖单是全自动的。",
            "anomalies": []}
        R.anomalies.append(
            "持仓一致性闸未运行 (未提供 --positions) —— 拆股或漏回写造成的假回撤无人把关, "
            "而出场/止损卖单全自动。查明并补跑 position_check.py 后再交易 (红线6)")


INTRADAY_EDGE_MIN = 30   # 用户 2026-12-09: 先定「前后20分钟不跑」, 同日改为前后各 30 分钟 (以便单任务 10:02..15:02 覆盖)


def intraday_market_gate(a, plan):
    """盘中窗口的开市时间闸 (用户 2026-12-09「定时任务参考一下开市时间」)。

    cron 只认钟点, 不认休市日与半日市 (如感恩节次日 13:00 收盘)。这里按 Alpaca 交易日历
    (paper-api /v2/calendar, 只读, 非交易接口 —— 红线7 不涉及) 取**当天真实**的开收盘时刻,
    只在 [开盘+20分, 收盘−20分] 之间放行。取不到日历 → fail-closed 不跑 (红线6)。
    返回 None = 放行; 否则返回跳过原因 (字符串)。"""
    from zoneinfo import ZoneInfo
    import urllib.request
    et = ZoneInfo("America/New_York")
    now = (datetime.fromisoformat(f"{a.date}T{a.intraday_now}").replace(tzinfo=et)
           if a.intraday_now else datetime.now(et))
    if now.date().isoformat() != a.date:
        return f"--date {a.date} 不是 ET 当天 ({now.date()}), 盘中窗口只跑当天"
    try:
        req = urllib.request.Request(
            f"https://paper-api.alpaca.markets/v2/calendar?start={a.date}&end={a.date}",
            headers={"APCA-API-KEY-ID": os.environ["ALPACA_API_KEY_ID"],
                     "APCA-API-SECRET-KEY": os.environ["ALPACA_API_SECRET_KEY"]})
        with urllib.request.urlopen(req, timeout=15) as r:
            cal = json.load(r)
    except Exception as e:
        raise RuntimeError(f"盘中开市时间闸: 取 Alpaca 交易日历失败 ({e}) → 本窗口不跑 (fail-closed)")
    day = next((c for c in cal if c.get("date") == a.date), None)
    g = {"now_et": now.strftime("%H:%M"), "edge_min": INTRADAY_EDGE_MIN}
    plan["intraday_gate"] = g
    if not day:
        g["session"] = None
        return f"{a.date} 休市 (交易日历无当日)"
    op = datetime.fromisoformat(f"{a.date}T{day['open']}").replace(tzinfo=et)
    cl = datetime.fromisoformat(f"{a.date}T{day['close']}").replace(tzinfo=et)
    lo, hi = op + timedelta(minutes=INTRADAY_EDGE_MIN), cl - timedelta(minutes=INTRADAY_EDGE_MIN)
    g.update({"session": f"{day['open']}-{day['close']}", "allowed": f"{lo:%H:%M}-{hi:%H:%M}",
              "early_close": day["close"] != "16:00"})
    if not (lo <= now <= hi):
        return f"{now:%H:%M} ET 不在允许区间 {lo:%H:%M}-{hi:%H:%M} (当日 {day['open']}-{day['close']}, 首尾各 {INTRADAY_EDGE_MIN} 分钟不跑)"
    return None


def phase_data(a, R, plan, allsyms):
    W = a.workdir
    R.run(["scripts/integrations.py", "macro", "--out", f"{W}/macro.json"], "macro")
    start = (_date.fromisoformat(a.date) - timedelta(days=a.bars_days)).isoformat()
    save(f"{W}/allsyms.json", {"symbols": allsyms})
    R.run(["scripts/integrations.py", "bars", "--symbols-file", f"{W}/allsyms.json",
           "--start", start, "--out", f"{W}/bars.json"], "bars", timeout=1800)
    got = load(f"{W}/bars.json", {})
    nres = len((got.get("data") or {}).get("results", []))
    plan["bars_symbols"] = nres
    if nres < len(allsyms) * 0.9:
        R.anomalies.append(f"bars 覆盖不足: {nres}/{len(allsyms)}")
    # 当日报价。--quotes 给了就**完全取代** integrations.py quotes —— 绝不混用, 否则会悄悄
    # 掺进延迟 15 分钟的价 (收盘前阶段的信号就错了)。缺的标的宁可让 signals.py warn 出来。
    if a.quotes:
        qall = normalize_quotes(a.quotes)
        plan["quotes_source"] = {"mode": "override", "file": a.quotes, "symbols": len(qall),
                                 "note": "券商实时报价 (get_equity_quotes.last_trade_price), "
                                         "未调用 integrations.py quotes"}
        R.log.append({"label": "quotes[override]", "cmd": f"(read {a.quotes})", "rc": 0,
                      "seconds": 0.0, "at_seconds": R.elapsed(),
                      "stdout_tail": f"{len(qall)} symbols from broker quotes"})
    else:
        if a.phase in ("preclose", "intraday"):
            R.anomalies.append(
                "收盘前/盘中阶段未传 --quotes: 会退回 integrations.py quotes (delayed_sip 延迟 15 分钟), "
                "当日价失真 → 按红线6 停跑, 补券商实时报价后重跑")
            raise RuntimeError("收盘前阶段必须传 --quotes (券商实时报价)")
        qall = {}
        for i in range(0, len(allsyms), 100):
            chunk = allsyms[i:i + 100]
            p = f"{W}/quotes_{i}.json"
            R.run(["scripts/integrations.py", "quotes", "--symbols", ",".join(chunk), "--out", p],
                  f"quotes[{i}]")
            qall.update(load(p, {}))
        plan["quotes_source"] = {"mode": "integrations", "symbols": len(qall),
                                 "note": "Alpaca delayed_sip; 收盘后阶段用当日收盘价, 延迟无影响"}
    save(f"{W}/quotes.json", qall)
    plan["quotes_symbols"] = len(qall)
    missing = [s for s in allsyms if s not in qall]
    if missing:
        R.anomalies.append(f"无报价标的 {len(missing)}: {missing[:10]}")
    # 收盘前阶段的覆盖率闸: 缺口 >10% 说明报价没取全, 大面积用昨收算信号 = 信号失真 (红线6)
    if a.quotes and len(qall) < len(allsyms) * 0.9:
        R.anomalies.append(
            f"实时报价覆盖不足: {len(qall)}/{len(allsyms)} (<90%) —— 缺的标的会用昨日收盘价算信号, "
            f"当日信号失真, 按红线6 停跑")
        if a.phase in ("preclose", "intraday"):
            raise RuntimeError(f"收盘前/盘中实时报价覆盖不足 {len(qall)}/{len(allsyms)}")

    # 行情管道交叉核对 (2026-08-08 用户批准): 引擎用的 Alpaca SIP 收盘 vs 券商官方收盘。
    # 两者同源 (Robinhood close.source = sip-list-exchange-close), 应完全一致;
    # 持续偏差 = 管道异常 (口径被改回 iex / 数据源故障 / 分割调整不一致), 必须在下单前发现。
    # --broker-closes 由会话经 MCP 取回后落盘; 未提供则跳过 (不阻断主跑)。
    if a.phase in ("preclose", "intraday"):
        plan["price_check"] = {"verdict": "skipped",
                               "note": "收盘前/盘中阶段无券商官方收盘, 交叉核对留到 wrapup 阶段"}
    elif a.broker_closes:
        out = R.run(["scripts/price_check.py", "--bars", f"{W}/bars.json",
                     "--quotes", f"{W}/quotes.json", "--broker", a.broker_closes,
                     "--date", a.date, "--out", f"{W}/price_check.json"],
                    "price_check", critical=False)
        pc = parse_json_out(out) or {}
        plan["price_check"] = {k: pc.get(k) for k in
                               ("verdict", "compared", "exact_match", "exact_pct",
                                "mean_abs_dev_bp", "max_abs_dev_bp", "note")}
        plan["price_check"]["warnings"] = pc.get("warnings", [])
        if pc.get("verdict") == "fail":
            R.anomalies.append(f"行情管道交叉核对失败: {pc.get('note')} "
                               f"明细 {json.dumps(pc.get('anomalies'), ensure_ascii=False)}")
        elif pc.get("verdict") == "warn":
            plan.setdefault("soft_warnings", []).append(f"行情核对: {pc.get('note')}")
    else:
        plan["price_check"] = {"verdict": "skipped",
                               "note": "未提供 --broker-closes, 本次未做券商侧交叉核对"}


def phase_stock_signal(a, R, plan):
    W = a.workdir
    args = ["scripts/signals.py", "signal",
            "--config", "strategy/config.json", "--state", "state/positions.json",
            "--historicals", f"{W}/bars.json", "--quotes", f"{W}/quotes.json",
            "--macro", f"{W}/macro.json", "--date", a.date,
            "--portfolio-value", str(a.portfolio_value), "--buying-power", str(a.buying_power),
            "--out", f"{W}/orders.json"]
    if a.positions:
        args += ["--positions", a.positions]
    if a.earnings:
        args += ["--earnings", a.earnings]
    R.run(args, "signals.signal")
    o = load(f"{W}/orders.json")
    _w_keep = [w for w in o.get("warnings", []) if "无实时报价" not in w]
    _cands = sorted(
        [(round(v["rsi2"], 2), sy) for sy, v in (o.get("indicators") or {}).items()
         if v.get("rsi2") is not None and v.get("sma200") and v.get("close")
         and v["rsi2"] < 10 and v["close"] > v["sma200"]])
    plan["stock"] = {
        "halted": o.get("halted"), "circuit_breaker": o.get("circuit_breaker_triggered"),
        "drawdown_pct": o.get("drawdown_pct"), "high_water_mark": o.get("high_water_mark"),
        "note": o.get("note"),
        # ⚠️ 截断必须可见: 原先硬切 [:12] 且不留痕, 2026-10-15 实跑 17 条被悄悄丢掉 5 条,
        #   而会话的战报/执行记录是照 plan.json 写的 → 直接漏报了 SOXQ 加仓信号与 TT/JCI/FTNT/PANW
        #   四条入场信号 (全部"有信号但资金不足")。订单不受影响 (买卖来自 place_now/to_pending,
        #   读的是引擎完整输出), 但用户定的报告义务被破坏。故: 上限放宽, 并把总数与截断标记一起写出,
        #   让会话**不可能再看不见**有东西被截掉。
        "warnings": _w_keep[:60],
        "warnings_total": len(_w_keep),
        "warnings_truncated": max(0, len(_w_keep) - 60),
        # 同上: 原先硬切 [:15] 不留痕 (2026-10-15 实为 23 条, 被悄悄丢 8 条)。
        "candidates": _cands[:30],
        "candidates_total": len(_cands),
        "candidates_truncated": max(0, len(_cands) - 30),
    }
    exitish = {"funding_rotation", "accelerated_liquidation"}
    # ⚠️ 必须 update 不能整体赋值: QQQ LEAP 轨道 (funding_priority=1) 跑在本阶段**之前**,
    #    它已经往 place_now 写了 leap_option_sells / leap_option_buys —— 整体赋值会把它们悄悄清掉
    #    (2026-10-19 接线时实测踩到: plan 里 leap 订单桶凭空消失)。
    plan["place_now"].update({"equity_sells": [s for s in o.get("sells", [])
                                               if s.get("reason") not in exitish]})
    plan["to_pending"].update({"equity_buys": o.get("buys", []),
                               "equity_rotation_sells": [s for s in o.get("sells", [])
                                                         if s.get("reason") in exitish]})
    return o


def phase_spread_probe(a, R, plan):
    """期权点差/IV 采样 —— **纯取数留痕, 不参与任何交易判定** (红线2)。

    为什么在 wrapup 而不在 preclose: 本步对交易**零影响**, 但 preclose 是关键路径
    (25 分钟执行窗), 不该为一件纯研究的事承担任何风险。wrapup 不限时, 失败也只是少一天样本。

    为什么要它: 2026-10-22 的 DTE 扫描发现 §16.1 的点差拟合 (n=3, 只在一年期档标定) 把
    30 日档往返点差**高估 17 倍**; 换实测点差后 91~273 日档全部显著优于现行 365 日。
    但那个结论挂在 **n=5 单时点**测量上, 太薄不足以改 `dte_target_calendar`。本步就是去攒样本。

    ⚠️ **两段式**: 这里只跑 `plan` (纯本地), 取报价仍归会话 (MCP 驱动器碰不到) ——
    与 LEAP 取链、正股"当日决策价必须走券商"同一条纪律。
    """
    W = a.workdir
    out = R.run(["scripts/spread_probe.py", "plan",
                 "--store", "state/option_spread_samples.json",
                 "--date", a.date, "--underlying", "QQQ",
                 "--quotes", f"{W}/quotes.json", "--historicals", f"{W}/bars.json",
                 "--out", f"{W}/spread_probe_plan.json"],
                "spread_probe.plan", critical=False)
    if out is None:
        plan["spread_probe"] = {"error": "plan 失败 (见 anomalies); 纯取数步骤, 对交易无影响"}
        return
    pl = load(f"{W}/spread_probe_plan.json", {})
    if pl.get("skipped"):
        plan["spread_probe"] = {"skipped": pl["skipped"]}
        return
    plan["spread_probe"] = {
        "spot": pl.get("spot"), "spot_source": pl.get("spot_source"),
        "need": pl.get("need"),
        "session_action_required": {
            "step1": ("每个 dte_bucket 取 expiry_candidates 里**第一个存在的**到期: "
                      "get_option_instruments(chain_symbol=QQQ, type=call, "
                      "expiration_dates=<候选逗号分隔>, strike_price=<逐个>) —— "
                      "返回哪个到期就是哪个挂了 (QQQ 并不挂满每个标准月)"),
            "step2": "对全部 option_id 调 get_option_quotes (**必须含 delta**)",
            "step3": ("python3 scripts/spread_probe.py record "
                      "--store state/option_spread_samples.json "
                      "--quotes <get_option_quotes 原始输出> "
                      "--instruments <get_option_instruments 原始输出> "
                      f"--spot <QQQ现价> --day-return-pct <当日%> --date {a.date} --window wrapup"),
            "_cost": "每档 1 张 × 4 档 = 约 2 次 MCP 调用/日",
            "_no_trade": ("⚠️ 纯取数。产出 state/option_spread_samples.json **不被任何交易判定读取** "
                          "(qqq_leap.py / signals.py / weekly_calls.py 都不读它)。"
                          "漏做只是少一天样本, 不影响任何订单。"),
        },
    }


def phase_qqq_leap(a, R, plan, cfg_name="qqq_leap.json",
                   led_name="qqq_leap_positions.json", key="qqq_leap",
                   label="QQQ LEAP", chain_attr="leap_chain"):
    """LEAP call 轨道 (实盘)。**可被多条轨道复用** —— 引擎 `scripts/qqq_leap.py` 的
    underlying 由 config 驱动, 出场逻辑 (止盈/时间止损/force_exit_dte) 完全通用,
    只读账本 + 链, 零 QQQ 特定代码。2026-10-28 为 GOOGL 梯子参数化, 默认实参与改动前
    逐字相同 → **QQQ 轨道行为完全不变**。

    **两段式, 这是设计而不是将就**:
      · `window` **永远跑** —— 纯本地无网络, 判当日有无入场信号 + 列出需要取报价的合约区间。
      · `signal` **只在会话已把链取好并用 `--leap-chain` 传进来时跑** —— 选档要**券商 delta**
        (`integrations.py chains` 只落 {bid, ask}, 没有 delta), 而 MCP 取数只有会话能做。
        取数归会话、**选哪一张仍归引擎** (红线2)。

    绝大多数交易日 (无持仓且无信号) `window` 一跑就结束, 不给会话加任何活。
    """
    W = a.workdir
    chain = getattr(a, chain_attr, None)
    cfg = load(f"{REPO}/strategy/{cfg_name}", {})
    if not cfg.get("enabled"):
        plan[key] = {"skipped": f"{cfg_name} enabled=false"}
        return
    led_path = f"state/{led_name}"
    led = load(f"{REPO}/{led_path}", {})
    # --plan-only: 与周call 同约定 —— 信号产出改写 workdir, 绝不碰 state/ (干跑不留痕)
    leap_ctx = (f"{W}/{key}_last_orders.json" if a.plan_only
                else f"state/{key}_last_orders.json")
    plan_b_live = key == "qqq_leap" and cfg.get("plan_b_live") is True
    mode = ["--plan-b-live"] if plan_b_live else []
    base = ["--config", f"strategy/{cfg_name}", "--ledger", led_path,
            "--historicals", f"{W}/bars.json", "--quotes", f"{W}/quotes.json",
            "--date", a.date] + mode
    observe = ["--record-plan-b-observation"] if plan_b_live and not a.plan_only else []
    out = R.run(["scripts/qqq_leap.py", "window"] + base + observe + ["--out", f"{W}/{key}_window.json"],
                f"{key}.window", critical=False)
    if out is None:
        plan[key] = {"error": "window 失败, 见 anomalies; 本轨道今日不出单"}
        return
    win = load(f"{W}/{key}_window.json", {})
    held = win.get("held_occs") or []
    ql = {"funding_priority": cfg.get("funding_priority"), "halted": bool(led.get("halted")),
          "entry_signal": win.get("entry_signal"),
          "entry_block_reasons": win.get("entry_block_reasons"),
          "spot": win.get("price"), "day_return_pct": win.get("day_return_pct"),
          "sma200": win.get("sma200"), "above_sma200": win.get("above_sma200"),
          "held_occs": held, "need_chain": win.get("need_chain")}
    if plan_b_live:
        ql["plan_b"] = win.get("plan_b")
        cf = _check_frequency(cfg, win.get("plan_b") or {}, win.get("price"))
        if cf:
            ql["check_frequency"] = cf

    if not chain and not (held or win.get("entry_signal")):
        ql["resolved"] = "no_action"
        ql["_note"] = "无持仓且无入场信号 → 既不需要取链也不需要出单 (本轨道今日彻底无事)"
        plan[key] = ql
        return

    if not chain:
        ql["resolved"] = "needs_session_chain"
        ql["session_action_required"] = {
            "step1": ("会话取**券商**期权报价 (get_option_instruments → get_option_quotes, "
                      "**必须含 delta**): 持仓合约 " + (", ".join(held) or "(无)") +
                      ("; 入场候选见 need_chain 区间" if win.get("entry_signal") else "")),
            "step2": (f'原样落盘为 {{"{cfg.get("underlying", "QQQ")}": {{OCC: {{bid, ask, delta, ...}}}}}} 后跑: '
                      f"python3 scripts/qqq_leap.py signal {' '.join(mode)} --config strategy/{cfg_name} "
                      f"--ledger {led_path} --chain <该文件> "
                      "--historicals <bars> --quotes <quotes> --date " + a.date +
                      " --portfolio-value <PV> --buying-power <BP> --cash <CASH> "
                      f"--out {leap_ctx}"),
            "step3": ("按输出 place: sells (出场类, 全自动) 与 buys (单腿开仓, 2026-10-12 起自动) "
                      "均直接 review → place; 成交后 qqq_leap.py apply --context "
                      "state/qqq_leap_last_orders.json 回写"),
            "_why_not_automatic": ("选档要券商 delta, 而 MCP 取数驱动器碰不到 —— 与正股"
                                   "「当日决策价必须走券商」同一条纪律"),
        }
        if key == "qqq_leap" and (plan.get("cash_park") or {}).get("parked_value_haircut"):
            cpf = plan["cash_park"]
            ql["session_action_required"]["step2_funds"] = (
                f"⚠️ 停放在 SGOV 的钱要算进去: --buying-power 用 实时buying_power + "
                f"{cpf['parked_value_haircut']} , --cash 用 实时cash + {cpf['parked_value_haircut']} "
                "(SGOV 市值 × haircut)。signal 出了 buys 后跑 cash_park.py plan --leap-orders "
                "<signal 输出> 取 SGOV 卖单, **先卖 SGOV 并确认成交、实时 min(bp,cash) 够了再下期权单**")
        if plan_b_live:
            ql["session_action_required"]["step3"] = (
                "方案 B 按 README 的 GTC 对账流程处理。保留稳定的成交 fill_id，"
                "并使用 apply --plan-b-live 回写；当前模式先补齐实时报价与现金。")
        if held:
            ql["warning"] = ("⚠️ 有持仓但本次没传 --leap-chain → **本轨道的止盈/时间止损本次没有判定**。"
                             "缺报价会让时间止损静默失效 (红线6), 必须补链重跑 signal。")
            R.anomalies.append(
                f"{label} 轨道有 {len(held)} 个持仓但未提供 --{chain_attr.replace('_', '-')}: "
                "本次未判定止盈/时间止损, 补券商期权报价后跑 qqq_leap.py signal")
        plan[key] = ql
        return

    args = ["scripts/qqq_leap.py", "signal"] + base + [
        "--chain", chain, "--portfolio-value", str(a.portfolio_value),
        "--buying-power", str(_eff(plan, key, "buying_power", a.buying_power)), "--out", leap_ctx]
    if a.cash is not None:
        args += ["--cash", str(_eff(plan, key, "cash", a.cash))]
    if R.run(args, f"{key}.signal", critical=False) is None:
        ql["resolved"] = "signal_failed"
        plan[key] = ql
        return
    o = load(os.path.join(REPO, leap_ctx), {})
    # 独立订单桶: 与周call 不共用 —— 两条轨道的 apply 引擎与账本都不同 (§7.3 同理)
    plan["place_now"][f"{key}_option_sells"] = o.get("sells", [])
    plan["place_now"][f"{key}_option_buys"] = o.get("buys", [])
    ql.update({"resolved": "signaled",
               "buys": len(o.get("buys", [])), "sells": len(o.get("sells", [])),
               "skips": o.get("skips", []), "warnings": o.get("warnings", []),
               "chain_diag": o.get("chain_diag"), "funding_gate": o.get("funding_gate"),
               "reserve_usd": round(sum(float(b["total_cost_usd"]) for b in o.get("buys", [])), 2),
               "_apply": ("成交后: python3 scripts/qqq_leap.py apply " + " ".join(mode) +
                          f" --config strategy/{cfg_name} --ledger {led_path} "
                          "--fills <fills> --context " + leap_ctx + " --date " + a.date)})
    if plan_b_live:
        ql["gtc_targets"] = o.get("gtc_targets", [])
    for w in o.get("warnings", []):
        R.anomalies.append(f"{label}: {w}")
    plan[key] = ql


def _check_frequency(cfg, pb, spot):
    """检查频率建议 (用户 2026-12-10): 距下一档触发线近 → 启用 15 分钟任务, 远 → 停用。纯报告字段。"""
    cf = cfg.get("check_frequency") or {}
    if not cf or not spot or not pb.get("reset_high"):
        return None
    nxt = max(int(pb.get("rung") or 0), int(pb.get("consumed_rung") or 0)) + 1
    line = float(pb["reset_high"]) * (1 - 0.02 * nxt)
    dist = (float(spot) - line) / float(spot) * 100
    action = ("enable_fast" if dist <= float(cf["near_pct"]) else
              "disable_fast" if dist > float(cf["far_pct"]) else "keep")
    return {"next_rung": nxt, "next_rung_line": round(line, 2), "distance_pct": round(dist, 3),
            "action": action, "fast_triggers": cf.get("fast_triggers", []),
            "near_pct": cf["near_pct"], "far_pct": cf["far_pct"]}


def _eff(plan, key, field, real):
    """方案 B 看到的资金 = 实时值 + SGOV 停放市值 × haircut (仅 QQQ 轨道, 仅 cash_park 启用时)。"""
    cp = plan.get("cash_park") or {}
    if key != "qqq_leap" or not cp.get("parked_value_haircut"):
        return real
    return round(float(real) + float(cp["parked_value_haircut"]), 2)


def _sgov_price(a, sym):
    q = load(f"{a.workdir}/quotes.json", {}) or {}
    v = q.get(sym)
    if isinstance(v, dict):
        v = v.get("price") or v.get("last_trade_price") or v.get("last")
    try:
        return float(v) if v else None
    except (TypeError, ValueError):
        return None


def phase_cash_park_funds(a, R, plan):
    """SGOV 闲置现金停放 (用户 2026-12-09「用SGOV吧」) —— 第一步: 算停放市值, 供方案 B 资金闸使用。"""
    cfg = load(f"{REPO}/strategy/cash_park.json", {})
    if not cfg.get("enabled"):
        plan["cash_park"] = {"skipped": "cash_park.json enabled=false"}
        return
    price = _sgov_price(a, cfg["symbol"])
    cash = a.cash if a.cash is not None else a.buying_power
    args = ["scripts/cash_park.py", "funds", "--date", a.date, "--cash", str(cash),
            "--buying-power", str(a.buying_power), "--out", f"{a.workdir}/cash_park_funds.json"]
    if price:
        args += ["--price", str(price)]
    R.run(args, "cash_park.funds", critical=False)
    f = load(f"{a.workdir}/cash_park_funds.json", {}) or {}
    if f.get("qty") and not price:
        R.anomalies.append(f"持有 {cfg['symbol']} 但本窗口没有它的券商报价 → 停放市值按账本均价估, "
                           f"且本窗口不出 SGOV 买卖单; 下个窗口请把 {cfg['symbol']} 一并取报价")
    plan["cash_park"] = {**f, "quote": price}


def phase_cash_park(a, R, plan):
    """第二步: 方案 B 结果出来后, 决定卖 SGOV (变现) / 买 SGOV (停放) / 不动。"""
    cfg = load(f"{REPO}/strategy/cash_park.json", {})
    cp = plan.setdefault("cash_park", {})
    if not cfg.get("enabled"):
        return
    ql = plan.get("qqq_leap") or {}
    res = ql.get("resolved")
    lo_hi = (plan.get("intraday_gate") or {}).get("allowed")
    mins = None
    if lo_hi:
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
        now = (datetime.fromisoformat(f"{a.date}T{a.intraday_now}").replace(tzinfo=et)
               if a.intraday_now else datetime.now(et))
        hi = datetime.fromisoformat(f"{a.date}T{lo_hi.split('-')[1]}").replace(tzinfo=et)
        mins = round((hi - now).total_seconds() / 60, 1)
    cash = a.cash if a.cash is not None else a.buying_power
    base = ["scripts/cash_park.py", "plan", "--date", a.date, "--cash", str(cash),
            "--buying-power", str(a.buying_power)]
    if cp.get("quote"):
        base += ["--price", str(cp["quote"])]
    if mins is not None:
        base += ["--minutes-to-gate-close", str(mins)]
    cf = ql.get("check_frequency") or {}
    if cf.get("distance_pct") is not None and cf["distance_pct"] > float(cf["far_pct"]):
        # 每小时模式 (最后窗口 15:02) 用 60 分钟门槛; 15 分钟模式沿用 config 的 15 (最后窗口 15:17)
        base += ["--park-threshold-min", str(cfg.get("park_when_minutes_to_gate_close_lt_hourly", 60))]
    cp["park_mode"] = "hourly" if "--park-threshold-min" in base else "fast"
    if res == "signaled":
        leap_ctx = (f"{a.workdir}/qqq_leap_last_orders.json" if a.plan_only
                    else f"{REPO}/state/qqq_leap_last_orders.json")
        base += ["--leap-orders", leap_ctx]
    elif res != "no_action":
        base += ["--leap-unresolved"]
    R.run(base + ["--out", f"{a.workdir}/cash_park_plan.json"], "cash_park.plan", critical=False)
    o = load(f"{a.workdir}/cash_park_plan.json", {}) or {}
    plan["place_now"]["cash_park_sells"] = o.get("sells", [])
    plan["place_now"]["cash_park_buys"] = o.get("buys", [])
    cp.update({"minutes_to_gate_close": mins, "reasons": o.get("reasons"),
               "sells": len(o.get("sells", [])), "buys": len(o.get("buys", []))})
    if o.get("buys") or o.get("sells") or res == "needs_session_chain":
        cp["session_action_required"] = {
            "before_buy": ("停放买单: 先 get_option_orders 确认没有未成交期权买单 (有则不停放), "
                           "再重新取 min(buying_power, cash); dollar_amount 超过它整单跳过不缩量"),
            "sell_first": ("变现卖单: 必须**先于**期权买单下, 确认 filled 并重新取 min(buying_power, cash) "
                           "已覆盖后才下期权单 (按梯子顺序逐张判, 不够的整单跳过)"),
            "needs_chain": ("方案 B 本窗口要补链: 跑完 qqq_leap.py signal 后, 再跑 "
                            "cash_park.py plan --leap-orders <signal 输出> --cash <实时> --buying-power <实时> "
                            f"--price <SGOV 报价> --date {a.date} 取 SGOV 卖单 (若有)"),
            "apply": ("成交后: python3 scripts/cash_park.py apply --date " + a.date +
                      " --fills <[{order_id, side, symbol, qty, price}]>; 回写后与 Main 一起提交"),
        }


def phase_options(a, R, plan):
    W = a.workdir
    live_cfg = load(f"{REPO}/strategy/weekly_calls_live.json", {})
    paper_cfg = load(f"{REPO}/strategy/weekly_calls.json", {})
    unis = []
    for c in (live_cfg, paper_cfg):
        if c.get("enabled"):
            unis += c.get("universe", [])
    for led in ("weekly_call_positions.json", "weekly_call_live_positions.json"):
        L = load(f"{REPO}/state/{led}", {})
        unis += [p["underlying"] for p in (L.get("positions") or {}).values()]
    unis = sorted(set(unis))
    if not unis:
        plan["options"] = {"skipped": "两轨均 disabled"}
        return
    dte_max = max(int(c.get("contract", {}).get("max_dte_calendar", 17))
                  for c in (live_cfg, paper_cfg) if c.get("enabled"))
    # 收盘前阶段期权窗只有 15 分钟 (15:30-15:45), 链拉取在关键路径上 —— 原 900s 超时比整个窗口还长,
    # 拖到 15:45 后期权单等于作废, 还顺带挤掉股票的时间。收盘前收紧到 240s, 超时就当日跳过期权轨道
    # (phase_options 在 preclose 下被调用方捕获为 anomaly, 正股不受影响)。
    chains_timeout = 240 if a.phase == "preclose" else 900
    R.run(["scripts/integrations.py", "chains", "--underlyings", ",".join(unis),
           "--date", a.date, "--dte-max", str(dte_max), "--out", f"{W}/chains.json"],
          "option.chains", critical=False, timeout=chains_timeout)
    if not os.path.exists(f"{W}/chains.json"):
        plan["options"] = {"error": f"期权链拉取失败或超时 ({chains_timeout}s), 本日期权轨道跳过"}
        if a.phase == "preclose":
            R.anomalies.append(
                f"收盘前期权链 {chains_timeout}s 内未取回 → 今日期权轨道跳过 (正股不受影响); "
                f"不要为等链而拖过 15:45 期权窗")
        return
    plan["options"] = {}
    # --plan-only: 只算信号, 不碰账本/不排纸面单 (输出改写 workdir)
    po = a.plan_only
    paper_ctx = f"{W}/wc_last_orders.json" if po else "state/weekly_call_last_orders.json"
    live_ctx = f"{W}/wc_live_last_orders.json" if po else "state/weekly_call_live_last_orders.json"

    # paper 轨道: 先回收昨日队列, 再出信号并排队
    if paper_cfg.get("enabled") and not po:
        q = f"{REPO}/state/paper_queued_weekly_calls.json"
        if os.path.exists(q):
            R.run(["scripts/paper.py", "sync", "--queued", q, "--escalate-unfilled-sells",
                   "--fills-out", f"{W}/wc_sync_fills.json", "--prune"],
                  "wc.paper.sync", critical=False)
            if os.path.exists(f"{W}/wc_sync_fills.json"):
                R.run(["scripts/weekly_calls.py", "apply",
                       "--ledger", "state/weekly_call_positions.json",
                       "--fills", f"{W}/wc_sync_fills.json",
                       "--context", "state/weekly_call_last_orders.json", "--date", a.date],
                      "wc.paper.apply_sync", critical=False)
        args = ["scripts/weekly_calls.py", "signal", "--config", "strategy/weekly_calls.json",
                "--ledger", "state/weekly_call_positions.json",
                "--bars", f"{W}/bars.json", "--quotes", f"{W}/quotes.json",
                "--chains", f"{W}/chains.json", "--date", a.date,
                "--out", paper_ctx]
        if a.earnings:
            args += ["--earnings", a.earnings]
        if R.run(args, "wc.paper.signal", critical=False) is not None:
            o = load(paper_ctx if paper_ctx.startswith("/") else f"{REPO}/{paper_ctx}", {})
            plan["options"]["paper"] = {"buys": len(o.get("buys", [])),
                                        "sells": len(o.get("sells", [])),
                                        "skips": o.get("skips", [])}
            if o.get("buys") or o.get("sells"):
                R.run(["scripts/paper.py", "run", "--orders", paper_ctx,
                       "--date", a.date, "--coid-prefix", "cqw",
                       "--fills-out", f"{W}/wc_fills.json", "--allow-queue",
                       "--queued-out", "state/paper_queued_weekly_calls.json"],
                      "wc.paper.run", critical=False)
            fills = f"{W}/wc_fills.json"
            if not os.path.exists(fills):
                save(fills, {"fills": []})
            R.run(["scripts/weekly_calls.py", "apply", "--ledger", "state/weekly_call_positions.json",
                   "--fills", fills, "--context", paper_ctx,
                   "--date", a.date], "wc.paper.apply", critical=False)

    # 实盘轨道: 出场卖单交会话 place; 买单进 pending
    if live_cfg.get("enabled"):
        args = ["scripts/weekly_calls.py", "signal", "--config", "strategy/weekly_calls_live.json",
                "--ledger", "state/weekly_call_live_positions.json",
                "--bars", f"{W}/bars.json", "--quotes", f"{W}/quotes.json",
                "--chains", f"{W}/chains.json", "--date", a.date,
                "--buying-power", str(a.buying_power),
                "--portfolio-value", str(a.portfolio_value),
                "--out", live_ctx]
        if a.earnings:
            args += ["--earnings", a.earnings]
        if R.run(args, "wc.live.signal", critical=False) is not None:
            o = load(live_ctx if live_ctx.startswith("/") else f"{REPO}/{live_ctx}", {})
            plan["place_now"]["option_sells"] = o.get("sells", [])
            plan["to_pending"]["option_buys"] = o.get("buys", [])
            plan["to_pending"]["near_signals"] = o.get("near_signals", [])
            plan["options"]["live"] = {"buys": len(o.get("buys", [])),
                                       "sells": len(o.get("sells", [])),
                                       "skips": o.get("skips", []),
                                       "near_signals": o.get("near_signals", []),
                                       "warnings": o.get("warnings", [])}
            out = R.run(["scripts/weekly_calls.py", "report",
                         "--config", "strategy/weekly_calls_live.json",
                         "--ledger", "state/weekly_call_live_positions.json",
                         "--chains", f"{W}/chains.json", "--date", a.date],
                        "wc.live.report", critical=False)
            plan["options"]["live_report"] = parse_json_out(out)


def phase_sqqq_short(a, R, plan):
    """SQQQ 短期看跌 QQQ 轨道 (**仅 paper**, 红线7)。用户 2026-10-23 选「paper 先跑验证」。

    ⚠️ **为什么排在 preclose 而不是 wrapup** (与其它 paper 轨道不同):
       本轨道口径是「收盘买 → 次日收盘卖」, 必须在**开市中**下单。17:45 的 wrapup 已收盘,
       paper.py 只能 --allow-queue 排到次日开盘, 那就变成「开盘买」—— 1 日持有变成
       开盘→次日收盘, 是另一笔交易, 口径全错。
    ⚠️ 失败绝不能影响实盘关键路径 → 全段 critical=False, 调用点另有 try 包住。
    """
    cfg = load(f"{REPO}/strategy/sqqq_short.json", {})
    if not cfg.get("enabled"):
        return
    if cfg.get("environment") != "paper_only":
        R.anomalies.append("sqqq_short.json 的 environment 不是 paper_only → 本轨道拒跑 (红线7)")
        plan["sqqq_short"] = {"error": "environment_not_paper_only"}
        return
    W = a.workdir
    led = "state/sqqq_short_positions.json"
    st = load(f"{REPO}/{led}", {}) or {}
    sz = cfg.get("sizing", {})
    cap = float(st.get("start_capital", sz.get("start_capital", 10000)))
    pl = plan.setdefault("sqqq_short", {})
    pl["environment"] = "paper_only"
    pl["halted"] = bool(st.get("halted"))
    # --plan-only: 照 phase_options 的模式 —— **仍跑信号** (便于验证接线与看当日是否触发),
    # 但**绝不下纸面单、绝不写账本**。⚠️ R.run 是无条件执行的, --plan-only 不是全局开关,
    # 每个 phase 必须自己挡 (2026-10-23 接线时查出我第一版没挡, 干跑会真下纸面单)。
    po = a.plan_only
    pl["plan_only"] = po

    # 回收上一窗排队单 (只在退化到盘后下过单时才会有)
    q = f"{REPO}/state/paper_queued_sqqq.json"
    if not po and os.path.exists(q):
        if R.run(["scripts/paper.py", "sync", "--queued", q,
                  "--escalate-unfilled-sells", "--date", a.date,
                  "--fills-out", f"{W}/sq_sync.json"], "sq.sync", critical=False) is not None:
            if os.path.exists(f"{W}/sq_sync.json"):
                R.run(["scripts/signals.py", "apply", "--state", led,
                       "--fills", f"{W}/sq_sync.json", "--date", a.date],
                      "sq.apply_sync", critical=False)

    if R.run(["scripts/sqqq_short.py", "signal", "--config", "strategy/sqqq_short.json",
              "--state", led, "--bars", f"{W}/bars.json", "--quotes", f"{W}/quotes.json",
              "--date", a.date, "--portfolio-value", str(cap), "--buying-power", str(cap),
              "--out", f"{W}/sq_orders.json"], "sq.signal", critical=False) is None:
        pl["error"] = "signal 失败, 见 anomalies"
        return
    so = load(f"{W}/sq_orders.json", {})
    pl["signal_ctx"] = so.get("signal_ctx")
    pl["orders"] = {"sells": [x["symbol"] for x in so.get("sells", [])],
                    "buys": [x["symbol"] for x in so.get("buys", [])]}
    pl["skips"] = [x.get("reason") for x in so.get("skips", [])]
    if so.get("warnings"):
        pl["warnings"] = so["warnings"]
    if not (so.get("sells") or so.get("buys")):
        return
    if po:
        pl["skipped_execution"] = "--plan-only: 信号已算出但不下纸面单、不写账本"
        return
    R.run(["scripts/paper.py", "run", "--orders", f"{W}/sq_orders.json",
           "--date", a.date, "--coid-prefix", "sq",
           "--fills-out", f"{W}/sq_fills.json", "--allow-queue",
           "--queued-out", q], "sq.run", critical=False)
    if os.path.exists(f"{W}/sq_fills.json"):
        R.run(["scripts/signals.py", "apply", "--state", led,
               "--fills", f"{W}/sq_fills.json", "--date", a.date,
               "--portfolio-value", str(cap)], "sq.apply", critical=False)
        pl["fills"] = load(f"{W}/sq_fills.json", {}).get("fills")
    if os.path.exists(q):
        pl["queued_warning"] = (
            "⚠️ 有单被排队到次一开盘 → 成交价是**开盘价**而不是收盘价, "
            "该笔样本**偏离回测口径**, 统计摩擦时须剔除或单独标注")


def phase_paper(a, R, plan):
    """挑战者影子验证 + 动量轮动 (全 paper, 失败不影响实盘产出)。"""
    W = a.workdir
    plan["paper"] = {}
    if a.plan_only:
        plan["paper"] = {"skipped": "--plan-only"}
        return
    # --- 挑战者 ---
    lc = load(f"{REPO}/strategy/learning.json", {})
    if lc.get("enabled"):
        try:
            q = f"{REPO}/state/paper_queued_challenger.json"
            if os.path.exists(q):
                R.run(["scripts/paper.py", "sync", "--queued", q, "--escalate-unfilled-sells",
                       "--fills-out", f"{W}/ch_sync.json", "--prune"], "ch.sync", critical=False)
                if os.path.exists(f"{W}/ch_sync.json"):
                    R.run(["scripts/signals.py", "apply", "--state", "state/paper_positions.json",
                           "--fills", f"{W}/ch_sync.json", "--date", a.date],
                          "ch.apply_sync", critical=False)
            R.run(["scripts/learn.py", "challenger-config", "--config", "strategy/config.json",
                   "--state-learn", "state/learning.json", "--out", f"{W}/ch_config.json"],
                  "ch.config", critical=False)
            eq = R.run(["scripts/paper.py", "equity", "--ledger", "state/paper_positions.json",
                        "--quotes", f"{W}/quotes.json"], "ch.equity", critical=False)
            E = parse_json_out(eq) or {}
            pv = E.get("equity_ex_options")
            plan["paper"]["challenger_equity"] = E
            if pv:
                led = load(f"{REPO}/state/paper_positions.json", {})
                pmap = {k: {"qty": v["qty"], "available": v["qty"], "intraday": 0}
                        for k, v in led.get("strategy_positions", {}).items()}
                save(f"{W}/ch_positions.json", pmap)
                args = ["scripts/signals.py", "signal", "--config", f"{W}/ch_config.json",
                        "--state", "state/paper_positions.json",
                        "--historicals", f"{W}/bars.json", "--quotes", f"{W}/quotes.json",
                        "--positions", f"{W}/ch_positions.json", "--macro", f"{W}/macro.json",
                        "--date", a.date, "--portfolio-value", str(pv),
                        "--buying-power", str(E.get("cash", 0)), "--out", f"{W}/ch_orders.json"]
                if a.earnings:
                    args += ["--earnings", a.earnings]
                if R.run(args, "ch.signal", critical=False) is not None:
                    co = load(f"{W}/ch_orders.json", {})
                    plan["paper"]["challenger"] = {
                        "sells": [(s["symbol"], s["reason"]) for s in co.get("sells", [])],
                        "buys": [(b["symbol"], b["dollar_amount"]) for b in co.get("buys", [])]}
                    if co.get("sells") or co.get("buys"):
                        R.run(["scripts/paper.py", "run", "--orders", f"{W}/ch_orders.json",
                               "--date", a.date, "--coid-prefix", "cq",
                               "--fills-out", f"{W}/ch_fills.json", "--allow-queue",
                               "--queued-out", "state/paper_queued_challenger.json"],
                              "ch.run", critical=False)
                R.run(["scripts/learn.py", "record", "--state-learn", "state/learning.json",
                       "--date", a.date, "--live-equity", str(a.portfolio_value),
                       "--paper-equity", str(pv)], "ch.record", critical=False)
                ev = R.run(["scripts/learn.py", "evaluate", "--learning", "strategy/learning.json",
                            "--state-learn", "state/learning.json",
                            "--paper-ledger", "state/paper_positions.json", "--date", a.date],
                           "ch.evaluate", critical=False)
                plan["paper"]["challenger_evaluate"] = parse_json_out(ev)
        except Exception as e:  # paper 失败不影响实盘
            R.anomalies.append(f"挑战者轨道异常 (不影响实盘): {e}")

    # --- 动量轮动 (仅调仓日) ---
    mc = load(f"{REPO}/strategy/momentum.json", {})
    if mc.get("enabled"):
        try:
            ms = load(f"{REPO}/state/momentum_positions.json", {})
            wd = _date.fromisoformat(a.date).weekday()
            last = ms.get("last_rebalance")
            gap = (_date.fromisoformat(a.date) - _date.fromisoformat(last)).days if last else 99
            due = wd == int(mc["rebalance"].get("weekday", 0)) or \
                gap >= int(mc["rebalance"].get("max_days_between", 8))
            plan["paper"]["momentum"] = {"rebalance_due": due, "last_rebalance": last,
                                         "days_since": gap}
            q = f"{REPO}/state/paper_queued_momentum.json"
            if os.path.exists(q):
                R.run(["scripts/paper.py", "sync", "--queued", q, "--escalate-unfilled-sells",
                       "--fills-out", f"{W}/mom_sync.json", "--prune"], "mom.sync", critical=False)
                if os.path.exists(f"{W}/mom_sync.json"):
                    R.run(["scripts/signals.py", "apply", "--state", "state/momentum_positions.json",
                           "--fills", f"{W}/mom_sync.json", "--date", a.date],
                          "mom.apply_sync", critical=False)
            if due:
                if R.run(["scripts/momentum.py", "signal", "--config", "strategy/momentum.json",
                          "--state", "state/momentum_positions.json",
                          "--bars", f"{W}/bars.json", "--quotes", f"{W}/quotes.json",
                          "--date", a.date, "--portfolio-value", str(ms.get("start_capital", 25000)),
                          "--buying-power", str(ms.get("start_capital", 25000)),
                          "--out", f"{W}/mom_orders.json"], "mom.signal", critical=False) is not None:
                    mo = load(f"{W}/mom_orders.json", {})
                    plan["paper"]["momentum"]["orders"] = {
                        "sells": [s["symbol"] for s in mo.get("sells", [])],
                        "buys": [b["symbol"] for b in mo.get("buys", [])]}
                    if mo.get("sells") or mo.get("buys"):
                        R.run(["scripts/paper.py", "run", "--orders", f"{W}/mom_orders.json",
                               "--date", a.date, "--coid-prefix", "mom",
                               "--fills-out", f"{W}/mom_fills.json", "--allow-queue",
                               "--queued-out", "state/paper_queued_momentum.json"],
                              "mom.run", critical=False)
        except Exception as e:
            R.anomalies.append(f"动量轨道异常 (不影响实盘): {e}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--date", required=True, help="交易日 YYYY-MM-DD")
    p.add_argument("--portfolio-value", required=True, type=float, help="get_portfolio total_value")
    p.add_argument("--buying-power", required=True, type=float, help="实时 buying_power (非 cash)")
    p.add_argument("--positions", help="券商持仓映射 JSON (get_equity_positions 整理)")
    p.add_argument("--earnings", help="财报日映射 JSON")
    p.add_argument("--leap-chain",
                   help="QQQ LEAP 轨道的券商期权报价 (**必须含 delta**); 不传则只跑 window, "
                        "有持仓时会记 anomaly 提示补链")
    p.add_argument("--googl-leap-chain",
                   help="GOOGL LEAP 轨道 (strategy/googl_leap.json) 的券商期权报价 "
                        "(**必须含 delta**); 与 --leap-chain 同理。两条轨道的链**必须分开传** —— "
                        "合在一个文件里会让引擎按 underlying 取子字典时拿错标的")
    p.add_argument("--cash", type=float,
                   help="实时现金; 传了则 LEAP 防杠杆闸用 min(buying_power, cash), 缺省同 buying-power")
    p.add_argument("--broker-closes",
                   help='券商官方收盘价 JSON (会话从 get_equity_quotes 的 close 字段整理): '
                        '{"SYM": {"date": "YYYY-MM-DD", "price": 0.0, "source": "..."}}; '
                        '提供则做行情管道交叉核对, 偏差超阈值记 anomaly')
    p.add_argument("--emit-symbols", metavar="PATH",
                   help="只解析并输出驱动器需要报价的全部标的 (纯读本地文件, 无网络), 写 PATH 后立即退出。"
                        "收盘前流程第一步用它拿清单, 再据此调 get_equity_quotes —— 清单含期权白名单与"
                        "各账本持仓, 比「ETF+股池」多出一截, 少取会触发覆盖率闸")
    p.add_argument("--quotes",
                   help='当日实时报价覆盖 (收盘前阶段**必传**): 接受 mcp__cash_printer__get_equity_quotes '
                        '的原始输出, 或简单映射 {"SYM": price}。给了就**完全取代** integrations.py quotes '
                        '(后者走 EQUITY_RT_FEED=delayed_sip 延迟 15 分钟, 盘中决策不可用)。'
                        '归一化后写 <workdir>/quotes.json, 下游引擎无需改动')
    p.add_argument("--workdir", required=True, help="临时数据目录 (scratchpad)")
    p.add_argument("--out", help="计划输出路径 (缺省 <workdir>/plan.json)")
    p.add_argument("--bars-days", type=int, default=450, help="历史K线回溯天数 (SMA200 需 ≥300)")
    p.add_argument("--skip-paper", action="store_true", help="跳过纸面轨道 (调试用)")
    p.add_argument("--force", action="store_true", help="忽略幂等/数据源告警强制跑")
    p.add_argument("--plan-only", action="store_true",
                   help="只算信号不写账本/不排纸面单 (干预览与测试; 输出改写 workdir)")
    p.add_argument("--intraday-now", metavar="HH:MM",
                   help="仅测试: 覆盖盘中开市时间闸的当前 ET 时刻 (正常运行不传, 取真实时间)")
    p.add_argument("--qqq-plan-b-ledger", help="仅模拟 QQQ 方案 B，指定仓库外的模拟账本")
    p.add_argument("--qqq-plan-b-bars", help="QQQ 方案 B 的本地日线 JSON，须含日内 high")
    p.add_argument("--phase", choices=["full", "preclose", "wrapup", "intraday"], default="full",
                   help="拆分式收盘前主跑 (2026-09-10 用户「直接实现」批准): "
                        "preclose = 收盘前关键路径 (preflight→取数→正股信号→期权信号), "
                        "产出当日出场卖单与**当日** pending; "
                        "wrapup = 收盘后收尾 (纸面轨道 + 行情核对); 若当日 preclose 未成功完成, "
                        "wrapup **自动回退跑完整主跑** (fail-safe, 次日 pending); "
                        "full = 原收盘后单跑 (缺省, 未启用收盘前时的行为); "
                        "intraday = 盘中每小时窗口 (2026-12-09: 10:02..15:02 ET, 首尾各 30 分钟不跑), "
                        "只跑 QQQ LEAP, 只需 QQQ 一只券商实时报价, 不设当日幂等闸, "
                        "并写 preclose 标记使 wrapup 不回退")
    a = p.parse_args()

    if a.qqq_plan_b_ledger or a.qqq_plan_b_bars:
        if not all((a.plan_only, a.qqq_plan_b_ledger, a.qqq_plan_b_bars, a.quotes)) or a.emit_symbols:
            p.error("方案 B 需要 --plan-only、--qqq-plan-b-ledger、--qqq-plan-b-bars 和 --quotes")
        workdir = os.path.abspath(a.workdir)
        out = os.path.abspath(a.out or os.path.join(workdir, "qqq_plan_b.json"))
        if Path(out).resolve().is_relative_to(REPO):
            p.error("方案 B 输出必须位于仓库外")
        os.makedirs(workdir, exist_ok=True)
        mode = "signal" if a.leap_chain else "window"
        command = [PY, "scripts/qqq_leap.py", mode, "--plan-b",
                   "--ledger", os.path.abspath(a.qqq_plan_b_ledger),
                   "--historicals", os.path.abspath(a.qqq_plan_b_bars),
                   "--quotes", os.path.abspath(a.quotes), "--date", a.date, "--out", out]
        if a.leap_chain:
            command += ["--chain", os.path.abspath(a.leap_chain),
                        "--portfolio-value", str(a.portfolio_value),
                        "--buying-power", str(a.buying_power)]
            if a.cash is not None:
                command += ["--cash", str(a.cash)]
        return subprocess.run(command, cwd=REPO).returncode

    os.makedirs(a.workdir, exist_ok=True)

    if a.emit_symbols:
        cfg = load(f"{REPO}/strategy/config.json")
        uni = load(f"{REPO}/strategy/universe.json", {})
        _p = {}
        allsyms, _ = collect_symbols(cfg, uni, _p)
        save(a.emit_symbols, {"symbols": allsyms, "count": len(allsyms),
                              "groups": _p.get("symbol_groups"),
                              "_note": "由 daily.py --emit-symbols 产出; 收盘前阶段据此调 "
                                       "get_equity_quotes, 原始输出经 --quotes 传回"})
        print(json.dumps({"symbols_file": a.emit_symbols, "count": len(allsyms),
                          "groups": _p.get("symbol_groups")}, ensure_ascii=False, indent=2))
        return 0

    out_path = a.out or f"{a.workdir}/plan.json"
    R = Runner()
    plan = {"date": a.date, "generated_by": "scripts/daily.py",
            "portfolio_value": a.portfolio_value, "buying_power": a.buying_power,
            "place_now": {}, "to_pending": {}}

    # wrapup 的 fail-safe: 当日 preclose 未成功完成 → 退化成完整主跑 (出场+次日 pending)
    eff = a.phase
    if a.phase == "wrapup":
        pc = load(f"{REPO}/{PRECLOSE_MARKER}", {}) or {}
        done = pc.get("date") == a.date and pc.get("status") == "completed"
        plan["preclose_marker"] = pc or None
        if not done:
            eff = "full"
            plan["wrapup_fallback"] = (
                f"当日 preclose 未完成 (marker={pc.get('status') or 'missing'}/"
                f"{pc.get('date') or 'n/a'}) → 本次退化为完整主跑: 出场卖单照下, "
                f"pending 按次日窗口 (fail-safe, 收盘前跑挂不致当日无出场)")
            R.anomalies.append(plan["wrapup_fallback"])
    plan["phase"] = a.phase
    plan["effective_phase"] = eff

    try:
        phase_preflight(a, R, plan)
        cfg = load(f"{REPO}/strategy/config.json")
        uni = load(f"{REPO}/strategy/universe.json", {})
        allsyms, _ = collect_symbols(cfg, uni, plan)
        if eff == "intraday" and (why := intraday_market_gate(a, plan)):
            plan["intraday_gate"]["skipped"] = why
            plan["stopped"] = f"盘中开市时间闸: {why} —— 本窗口不取数不出单"
        elif eff == "intraday":
            # 盘中每小时窗口: 只跑 QQQ LEAP (2026-11-05 起唯一在跑的买入轨道)。其余轨道全部
            # enabled=false; 若将来恢复 RSI-2 等, 它们需要重新挂回某个窗口 (见 CLAUDE.md 每日节奏)。
            qcfg = load(f"{REPO}/strategy/qqq_leap.json", {})
            allsyms = [qcfg.get("underlying", "QQQ")]
            plan["symbol_groups"] = {"intraday_leap": allsyms}
            cp = load(f"{REPO}/strategy/cash_park.json", {})
            if cp.get("enabled"):
                plan["symbol_groups"]["cash_park"] = [cp["symbol"]]
            phase_data(a, R, plan, allsyms)
            try:
                phase_cash_park_funds(a, R, plan)
            except Exception as e:
                R.anomalies.append(f"SGOV 停放: 资金口径计算失败, 本窗口按实时现金跑方案 B: {e}")
            try:
                phase_qqq_leap(a, R, plan)
            except Exception as e:
                R.anomalies.append(f"QQQ LEAP 轨道失败: {e}")
                plan["qqq_leap"] = {"error": str(e)}
            try:
                phase_cash_park(a, R, plan)
            except Exception as e:
                R.anomalies.append(f"SGOV 停放轨道失败 (不影响方案 B): {e}")
                plan["cash_park"] = {**(plan.get("cash_park") or {}), "error": str(e)}
        elif eff == "wrapup":
            # 正股/期权信号已由当日 preclose 产出并回写, 这里绝不重算 (会看到新持仓重复出单)
            plan["skipped"] = "wrapup: 正股与期权信号已由当日 preclose 完成, 本阶段只跑纸面轨道与行情核对"
            phase_data(a, R, plan, allsyms)
            if not a.skip_paper:
                phase_paper(a, R, plan)
            # 点差采样: 纯取数, 排在最后 —— 它失败绝不能影响上面任何一步 (critical=False)
            phase_spread_probe(a, R, plan)
        else:
            phase_data(a, R, plan, allsyms)
            # QQQ LEAP 轨道排在最前: funding_priority=1 (用户 2026-10-19「优先级最高」),
            # 它的占用是周call 与正股 cap 的扣减项。失败不得拖垮正股 → 整段 try 包住。
            try:
                phase_qqq_leap(a, R, plan)
            except Exception as e:
                R.anomalies.append(f"QQQ LEAP 轨道失败 (正股与周call 不受影响): {e}")
                plan["qqq_leap"] = {"error": str(e)}
            # GOOGL LEAP 轨道 (2026-10-28 用户指示新建; `entries_paused=true` → **只出场**)。
            # 排在 QQQ LEAP 之后、正股之前, 但它 funding_priority=null 且不开仓,
            # 故**不参与资金竞争、不扣减任何 cap** —— 位置只影响报告顺序。
            # 同样整段 try 包住: 它失败绝不能拖垮 QQQ LEAP / 周call / 正股。
            try:
                phase_qqq_leap(a, R, plan, cfg_name="googl_leap.json",
                               led_name="googl_leap_positions.json", key="googl_leap",
                               label="GOOGL LEAP", chain_attr="googl_leap_chain")
            except Exception as e:
                R.anomalies.append(f"GOOGL LEAP 轨道失败 (其余轨道不受影响): {e}")
                plan["googl_leap"] = {"error": str(e)}
            o = phase_stock_signal(a, R, plan)
            if o.get("halted") or o.get("circuit_breaker_triggered"):
                plan["stopped"] = "halted/熔断触发 — 只读结束, 通知用户"
            else:
                # 收盘前阶段: 期权信号非关键 —— 失败不得拖垮正股关键路径 (红线6 记 anomaly 即可),
                # 但它的最大在险额是股票 cap 的扣减项 (2D 期权优先), 故仍在本阶段跑。
                try:
                    phase_options(a, R, plan)
                except Exception as e:
                    if eff != "preclose":
                        raise
                    R.anomalies.append(f"收盘前期权信号失败 (正股不受影响, 期权今日不出单): {e}")
                # SQQQ 短期看跌 (paper): 必须在开市中下单故排 preclose, 但永远排在
                # 实盘各轨道之后, 且失败只记 anomaly (红线7 的纸面轨道不得影响实盘)。
                if not a.skip_paper:
                    try:
                        phase_sqqq_short(a, R, plan)
                    except Exception as e:
                        R.anomalies.append(f"SQQQ 看跌轨道异常 (不影响实盘): {e}")
                        plan.setdefault("sqqq_short", {})["error"] = str(e)
                if eff == "full" and not a.skip_paper:
                    phase_paper(a, R, plan)
                if eff == "full":
                    phase_spread_probe(a, R, plan)
                # preclose 的纸面轨道留到 wrapup (最慢且完全不敏感)
    except SystemExit:
        raise
    except Exception as e:
        plan["fatal"] = str(e)

    plan["to_pending"]["pending_template"] = pending_template(eff)
    plan["to_pending"]["option_pending_template"] = option_pending_template(eff)

    plan["anomalies"] = R.anomalies
    plan["command_log"] = R.log
    _slow = sorted((e for e in R.log if e.get("seconds")),
                   key=lambda e: -e["seconds"])[:5]
    plan["timing"] = {
        "total_seconds": R.elapsed(),
        "slowest": [{"label": e["label"], "seconds": e["seconds"]} for e in _slow],
        "_note": "关键路径耗时。收盘前窗 15:20 起跑、期权 15:45 收口 → "
                 "total_seconds 逼近 900s 就要考虑提前开跑或缩减收盘前阶段",
    }
    if eff == "preclose" and R.elapsed() > 600:
        R.anomalies.append(
            f"收盘前关键路径耗时 {R.elapsed()}s (>10 分钟) —— 15:20 起跑已吃掉期权窗 (15:45 收口), "
            f"下次需提前开跑或缩减收盘前阶段; 本次结果仍有效, 但执行窗可能已所剩无几")
    plan["journal_facts"] = {
        "vix": plan.get("macro_vix"),
        "candidates": (plan.get("stock") or {}).get("candidates"),
        "candidates_total": (plan.get("stock") or {}).get("candidates_total"),
        # warnings 原先根本不在 journal_facts 里 —— 会话只能去 plan["stock"] 捞, 而那里是截断过的。
        # 报告义务要求点名全部旗标项, 故这里把引擎 warnings 与总数一起带出来 (2026-10-15 加)。
        "warnings": (plan.get("stock") or {}).get("warnings"),
        "warnings_total": (plan.get("stock") or {}).get("warnings_total"),
        "warnings_truncated": (plan.get("stock") or {}).get("warnings_truncated"),
        "equity_sells": plan["place_now"].get("equity_sells", []),
        "equity_buys": plan["to_pending"].get("equity_buys", []),
        "option_buys": plan["to_pending"].get("option_buys", []),
        "option_sells": plan["place_now"].get("option_sells", []),
        "near_signals": plan["to_pending"].get("near_signals", []),
        "paper": plan.get("paper"), "options": plan.get("options"),
    }
    save(out_path, plan)

    # preclose 完成标记 —— wrapup 靠它判断要不要 fail-safe 退化成完整主跑
    if eff == "intraday" and not a.plan_only and not (plan.get("intraday_gate") or {}).get("skipped"):
        # 盘中窗口替代了 15:20 收盘前主跑, 故由它写 preclose 标记, 否则每晚 wrapup 都会
        # fail-safe 退化成完整主跑。只升不降: 当日已有 completed 时, 后续失败的窗口不把它改回
        # incomplete (失败已进 anomalies 与 runs 记录, 会话按红线6 报告)。
        ok = not plan.get("fatal") and not plan.get("stopped")
        prev = load(f"{REPO}/{PRECLOSE_MARKER}", {}) or {}
        same_day = prev.get("date") == a.date
        runs = (prev.get("intraday_runs") or []) if same_day else []
        runs.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "ok": ok, "fatal": plan.get("fatal"), "anomalies": len(R.anomalies),
                     "leap_resolved": (plan.get("qqq_leap") or {}).get("resolved")})
        save(f"{REPO}/{PRECLOSE_MARKER}", {
            "date": a.date, "phase": "intraday",
            "status": "completed" if (ok or (same_day and prev.get("status") == "completed")) else "incomplete",
            "generated_at": runs[-1]["at"], "intraday_runs": runs,
            "_note": "由 daily.py --phase intraday 写 (2026-12-09 H7 起替代 15:20 preclose); "
                     "wrapup 读它判断是否 fail-safe 回退完整主跑",
        })
    if eff == "preclose" and not a.plan_only:
        ok = not plan.get("fatal") and not plan.get("stopped")
        save(f"{REPO}/{PRECLOSE_MARKER}", {
            "date": a.date,
            "status": "completed" if ok else "incomplete",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "fatal": plan.get("fatal"), "stopped": plan.get("stopped"),
            "equity_sells_placed_to_session": len(plan["place_now"].get("equity_sells", [])),
            "equity_buys_to_pending": len(plan["to_pending"].get("equity_buys", [])),
            "anomalies": len(R.anomalies),
            "_note": "由 daily.py --phase preclose 写; wrapup 读它判断是否 fail-safe 回退完整主跑",
        })

    print(json.dumps({
        "plan": out_path,
        "phase": a.phase, "effective_phase": eff,
        "wrapup_fallback": plan.get("wrapup_fallback"),
        "pending_valid_until": plan["to_pending"]["pending_template"]["valid_until"],
        "pending_exec_window_et": plan["to_pending"]["pending_template"]["exec_window_et"],
        "option_pending_valid_until": plan["to_pending"]["option_pending_template"]["valid_until"],
        "option_pending_exec_window_et":
            plan["to_pending"]["option_pending_template"]["exec_window_et"],
        "fatal": plan.get("fatal"), "stopped": plan.get("stopped"),
        "anomalies": len(R.anomalies),
        "equity_sells_to_place": len(plan["place_now"].get("equity_sells", [])),
        "option_sells_to_place": len(plan["place_now"].get("option_sells", [])),
        "equity_buys_to_pending": len(plan["to_pending"].get("equity_buys", [])),
        "option_buys_to_pending": len(plan["to_pending"].get("option_buys", [])),
        "near_signals": [n["symbol"] for n in plan["to_pending"].get("near_signals", [])],
    }, ensure_ascii=False, indent=2))
    return 1 if plan.get("fatal") else 0


if __name__ == "__main__":
    sys.exit(main())
