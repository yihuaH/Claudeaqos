#!/usr/bin/env python3
"""QQQ LEAP call 轨道引擎 (实盘) —— 确定性信号/选档/出场, **只出信号不含会话判断** (红线2)。

参数契约: strategy/qqq_leap.json (每字段的回测来源见该文件注释与
strategy/proposals/qqq-leap-call.md §7/§12.6/§15/§16/§17/§18)。

三个子命令, 职责分离:
  window  —— 判当日有无入场信号, 并**告诉会话该去取哪些期权合约的券商报价** (到期区间 +
             行权价区间, 故意取**超集**)。会话只负责取数, **选哪一张由 signal 决定** (红线2)。
  signal  —— 读 config + 日线 + 当日报价 + 链(含 delta) + 账本, 产出 buys/sells/skips。
  apply   —— 按成交回写账本 (positions / trades / round_trips)。

⚠️ 为什么链必须由会话取券商报价而不是 integrations.py chains:
   integrations.py chains 走 Alpaca `feed=indicative` 且**只落盘 {bid, ask}, 没有 delta**;
   本轨道按 delta 选档 (§7.1③), 而券商 get_option_quotes **返回完整 greeks** (delta/IV/theta…,
   2026-10-19 实测确认)。与正股"当日决策价必须走券商"同一条纪律。
"""
import argparse
import hashlib
import json
import math
import os
import sys
from contextlib import contextmanager
from datetime import date as _date
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from tempfile import NamedTemporaryFile, gettempdir

if os.name == "nt":
    import msvcrt
else:
    import fcntl

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from signals import load_json, save_json, parse_historicals, parse_quotes  # noqa: E402
from options_overlay import parse_occ, dte  # noqa: E402

UNDERLYING_DEFAULT = "QQQ"


def _config(a):
    cfg = load_json(a.config)
    if not a.plan_b:
        return cfg
    if a.plan_b_live and not (cfg.get("plan_b_live") is True
                              and cfg.get("enabled") and cfg.get("paper_only") is False):
        raise SystemExit("方案 B 实盘入口尚未在配置中启用")
    if cfg.get("underlying", UNDERLYING_DEFAULT) != "QQQ":
        raise SystemExit("方案 B 仅支持 QQQ")
    cfg["contract"]["delta_band"] = [0.25, 0.35]
    for rung in cfg["contract"]["ladder"]:
        target = rung["target_dte_calendar"]
        if target not in (85, 148, 330):
            raise SystemExit(f"方案 B 不认识原期限档: {target}")
        rung["target_dte_calendar"] = {85: 90, 148: 180, 330: 365}[target]
    cfg["exit"]["take_profit_mult"] = 1.30
    pp = cfg["contract"].get("plan_b_pick") or {}
    if pp.get("priority") == "spread_first":
        cfg["contract"]["_spread_first_bucket_pct"] = float(pp.get("spread_bucket_pct", 0.5))
    return cfg


def _plan_b_key(value):
    return str(Decimal(str(float(value))).normalize())


def _plan_b_flat(led):
    """方案 B 空仓: 账本无持仓且没有未了结的买单意图 (已提交未成交的买单也算在手)。
    卖出意图不看: 仓位清零后, 由 apply 直接回写的 GTC 止盈意图可能仍停在 confirmed (未走 reconcile)。"""
    if led.get("positions"):
        return False
    return not any(k.startswith("buy:") and i.get("status") not in _DEAD_INTENT | {"filled"}
                   for k, i in (led.get("plan_b_order_intents") or {}).items())


def _plan_b_entry(a, led, price, cfg=None):
    """从已保存的参考高点计算回撤，已初始化或成交的档位不补发。

    2026-12-21 用户「加入 H 加反弹」(回测 strategy/proposals/qqq-planb-rearm-after-exit.py 的 Q):
      · H 重开: 同一参考高点下, 空仓且价格回到已用档位上方时, 已用档位**只重开一次**
        (`epoch` 0→1, 新基准 = 重开那一刻所在档); 之后只买比它更深的新档。
      · 反弹: 本轮回撤低点距参考高点 ≥ min_drawdown_pct 后, 价格比低点反弹 ≥ rebound_pct 买一批;
        用过后要再创比上次低点低 new_low_pct 的新低才再给一次。上线时若反弹已经发生, 只建基准不买。
    """
    cfg = cfg or _config(a)
    cc = cfg["contract"]
    rearm_cfg = cc.get("plan_b_rearm") or {}
    reb_cfg = cc.get("plan_b_rebound") or {}
    prior = led.get("plan_b_entry") or {}
    observed = led.get("plan_b_observation") or {}
    rebound = led.get("plan_b_rebound") or {}
    last_date = max(prior.get("date", ""), observed.get("date", ""))
    if last_date > a.date:
        return {"blocked": "plan_b_observation_after_requested_date"}
    highs, closes = {}, {}
    for path in a.historicals:
        for row in load_json(path)["data"]["results"]:
            if row["symbol"] != "QQQ":
                continue
            for bar in row["bars"]:
                day = bar["begins_at"][:10]
                if day < a.date and not bar.get("interpolated") and bar.get("session") in (None, "reg"):
                    highs[day] = bar.get("high", bar.get("high_price"))
                    closes[day] = bar.get("close", bar.get("close_price"))
    days = sorted(highs)
    recent = days[-20:]
    if len(recent) < 20 or any(highs[day] is None for day in recent):
        return {"blocked": "plan_b_requires_20_completed_daily_highs"}
    for day, high in highs.items():
        if high is not None:
            highs[day] = Decimal(str(high))
    spot = Decimal(str(price))
    if not spot.is_finite() or spot <= 0 or any(
        not highs[day].is_finite() or highs[day] <= 0 for day in recent
    ):
        return {"blocked": "plan_b_invalid_price"}
    rolling_high = max(highs[day] for day in recent)
    watermark = max(Decimal(str(state.get("reset_high", 0))) for state in (prior, observed))
    new_high = max(
        (highs[day] for day in days if last_date and day >= last_date
         and highs[day] is not None and highs[day].is_finite()),
        default=rolling_high,
    )
    reset_high = max(watermark, rolling_high, new_high)
    rh = float(reset_high)
    drawdown = (reset_high - spot) * 100 / reset_high
    rung = max(0, int(drawdown // 2))
    same_obs = observed.get("reset_high") == rh
    epoch = int(observed.get("rearm_epoch", 0)) if same_obs else 0
    if epoch:
        baseline = int(observed.get("rearm_baseline_rung", 0))
    else:
        baseline = observed.get("baseline_rung", 0) if same_obs else 0
    filled_rung = (prior.get("rung", 0) if prior.get("reset_high") == rh
                   and int(prior.get("epoch", 0)) == epoch else 0)
    if not watermark:
        baseline = rung
    consumed = max(baseline, filled_rung)
    rearmed = False
    if (rearm_cfg.get("enabled") and watermark and epoch < int(rearm_cfg.get("max_per_reset_high", 1))
            and rung < consumed and _plan_b_flat(led)):
        epoch += 1
        baseline, filled_rung, consumed, rearmed = rung, 0, rung, True
    out = {"date": a.date, "rolling_high": float(rolling_high), "reset_high": rh,
           "drawdown_pct": float(round(drawdown, 6)), "rung": rung, "consumed_rung": consumed,
           "baseline_rung": observed.get("baseline_rung", 0) if same_obs else baseline,
           "rearm_epoch": epoch, "rearm_baseline_rung": baseline if epoch else None,
           "kind": "rung", "signal_key": (f"{_plan_b_key(rh)}:e{epoch}:{rung}" if epoch
                                          else f"{_plan_b_key(rh)}:{rung}")}
    if rearmed:
        out["rearmed_now"] = True
    if not watermark:
        out["baseline_rung"] = rung
        out["blocked"] = "plan_b_initial_baseline"
        return out
    # ---- 反弹买点状态 (本轮低点) ----
    lo = Decimal(str(observed["low"])) if same_obs and observed.get("low") is not None else None
    reset_days = [day for day in days if highs[day] == reset_high]
    if reset_days:
        later = [Decimal(str(closes[day])) for day in days if day > reset_days[-1] and closes.get(day) is not None]
        if later:
            lo = min(later) if lo is None else min(lo, min(later))
    lo = spot if lo is None else min(lo, spot)
    out["episode_low"] = float(lo)
    used = [Decimal(str(x)) for x in (
        observed.get("rebound_used_low") if same_obs else None,
        rebound.get("low") if rebound.get("reset_high") == rh else None) if x is not None]
    used_low = min(used) if used else None
    reb_on = bool(reb_cfg.get("enabled"))
    if reb_on:
        new_low = Decimal(str(reb_cfg.get("new_low_pct", 2))) / 100
        if used_low is not None and lo < used_low * (1 - new_low):
            used_low = None
        deep = (reset_high - lo) * 100 / reset_high >= Decimal(str(reb_cfg.get("min_drawdown_pct", 4)))
        line = lo * (1 + Decimal(str(reb_cfg.get("rebound_pct", 3))) / 100)
        ready = deep and spot >= line
        if ready and used_low is None and same_obs and "low" not in observed:
            used_low = lo          # 上线时反弹已经发生: 只建基准不买 (与「首次观察只建基准」同一纪律)
            out["rebound_initial_baseline"] = True
        out.update(rebound_line=float(line), rebound_used_low=None if used_low is None else float(used_low))
    else:
        ready = False
    if rung and rung > consumed:
        return out
    # 同一信号续买 (用户 2026-12-10「改吧，把剩下两张补上」): 当日该档已成交至少一张后,
    # 只要现价仍在同一档 (同一参考高点), 尚未认领/成交的期限可继续买, 已占用的期限不重复。
    if (rung and rung == filled_rung and filled_rung > baseline and prior.get("date") == a.date):
        open_tenors = sorted(PLAN_B_TENORS - _plan_b_taken_tenors(led, prior.get("filled_tenors"),
                                                                   out["signal_key"]))
        if open_tenors:
            out.update(continuing=True, open_tenors=open_tenors)
            return out
    if reb_on:
        rkey = f"{_plan_b_key(rh)}:L{_plan_b_key(lo)}"
        if ready and used_low is None:
            out.update(kind="rebound", rebound_low=float(lo), signal_key=rkey)
            return out
        if (rebound.get("reset_high") == rh and rebound.get("date") == a.date
                and Decimal(str(rebound.get("low"))) == lo):
            open_tenors = sorted(PLAN_B_TENORS - _plan_b_taken_tenors(led, rebound.get("filled_tenors"), rkey))
            if open_tenors:
                out.update(kind="rebound", rebound_low=float(lo), signal_key=rkey,
                           continuing=True, open_tenors=open_tenors)
                return out
    out["blocked"] = "plan_b_rung_not_new"
    return out


PLAN_B_TENORS = {"dte~90", "dte~180", "dte~365"}
_DEAD_INTENT = {"cancelled", "rejected", "failed", "voided"}


def _plan_b_taken_tenors(led, filled_tenors, signal_key):
    """该信号已占用的期限: 账本记录的已成交期限 + 未失败的下单意图 (键与执行器同构)。"""
    taken = set(filled_tenors or [])
    prefix = f"buy:{signal_key}:"
    for key, intent in (led.get("plan_b_order_intents") or {}).items():
        if not key.startswith(prefix):
            continue
        if intent.get("status") not in _DEAD_INTENT or intent.get("processed_quantity"):
            taken.add(key[len(prefix):])
    return taken


def _gtc_order(occ, pos, multiplier):
    price = Decimal(str(pos["entry_fill_price"])) * Decimal(str(multiplier))
    return {"occ": occ, "contracts": pos["contracts"], "action": "sell_to_close",
            "order_type": "limit", "time_in_force": "gtc", "session": "regular_hours",
            "limit_price": float(price.quantize(Decimal("0.01"), rounding=ROUND_CEILING))}


# ---------- Black-Scholes (仅用于 window 估算行权价取数区间, 不参与任何选档/定价) ----------
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_delta(S, K, T, sig, r=0.04, q=0.005):
    if T <= 0 or sig <= 0 or K <= 0:
        return 1.0 if S > K else 0.0
    d1 = (math.log(S / K) + (r - q + 0.5 * sig * sig) * T) / (sig * math.sqrt(T))
    return math.exp(-q * T) * _ncdf(d1)


def _realized_vol(closes, window):
    if len(closes) < window + 1:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - window, len(closes))]
    m = sum(rets) / len(rets)
    var = sum((x - m) ** 2 for x in rets) / (len(rets) - 1)
    return math.sqrt(var * 252)


# ---------- 共用: 行情派生量 ----------
def _series(hist_paths, underlying):
    """返回 [(date, close), ...] 升序 (不含当日 —— 日线永远落后一天)。"""
    h = parse_historicals(hist_paths)
    s = h.get(underlying)
    if not s:
        raise SystemExit(f"日线里没有 {underlying}: 检查 --historicals")
    return s


def _derive(cfg, hist_paths, quotes_path, underlying, today):
    """当日价 = 券商实时报价 (日线排除当日, 与 signals.py 同口径)。
    SMA200 口径**逐字段对齐回测** (qqq-leap-backtest.py): 含当日价的 200 点均值。"""
    ser = _series(hist_paths, underlying)
    closes = [c for _d, c in ser]
    dates = [d for d, _c in ser]
    if dates and dates[-1] >= today:
        # 日线已含当日 (收盘后窗口): 砍掉当日, 统一用实时价代表当日
        cut = [i for i, d in enumerate(dates) if d < today]
        closes = [closes[i] for i in cut]
        dates = [dates[i] for i in cut]
    q = parse_quotes(quotes_path)
    if underlying not in q:
        raise SystemExit(f"当日报价里没有 {underlying}: 本轨道拒跑 (不接受用日线代替当日价)")
    px = float(q[underlying])
    prev = closes[-1]
    n = int(cfg["entry"]["sma_period"])
    win = closes[-(n - 1):] + [px]
    sma = sum(win) / len(win) if len(win) == n else None
    rv20, rv60 = _realized_vol(closes + [px], 20), _realized_vol(closes + [px], 60)
    return {"price": px, "prev_close": prev, "prev_close_date": dates[-1],
            "day_return_pct": (px / prev - 1) * 100.0,
            "sma": sma, "sma_points": len(win),
            "above_sma": (sma is not None and px > sma),
            "rv20": rv20, "rv60": rv60,
            "trading_dates": dates}


def _entry_signal(cfg, d):
    """§7.1 入场: 当日跌幅 ≥2% (日收益 ≤ −2.0%) 且 close > SMA200 (牛市过滤)。

    ⚠️ `entries_paused: true` → **恒返回 False**, 本轨道只跑出场 (止盈/时间止损/force_exit_dte)。
    加这个开关的起因是 2026-10-28 的 GOOGL 梯子: 用户要「开仓就买」(手工开仓, 不要入场信号),
    但出场要引擎管。**与 `enabled: false` 的区别是关键** —— 后者按红线4 把**出场也一起关掉**,
    那会让已有持仓失去止盈与时间止损保护。命名与 `overnight.json` 的 `live_entries_paused`
    同族 (沿用仓库既有惯例, 非自创)。
    """
    if cfg.get("entries_paused"):
        return False, ["entries_paused(config)"]
    if "plan_b" in d:
        blocked = d["plan_b"].get("blocked")
        if not blocked and cfg["entry"].get("require_close_above_sma200") and not d["above_sma"]:
            blocked = "below_sma200"
        return (not blocked), ([blocked] if blocked else [])
    e = cfg["entry"]
    reasons = []
    if d["sma"] is None:
        reasons.append(f"sma200_unavailable(points={d['sma_points']})")
    ok_drop = d["day_return_pct"] <= float(e["daily_return_pct_max"])
    if not ok_drop:
        reasons.append(f"drop_too_small({d['day_return_pct']:+.2f}%)")
    ok_bull = (not e.get("require_close_above_sma200")) or d["above_sma"]
    if not ok_bull:
        reasons.append("below_sma200")
    return (not reasons), reasons


def _time_stop_limit(ex, pos):
    """时间止损阈值 (交易日)。两种写法, 二选一:

      · `max_holding_trading_days: 20`   —— 固定值 (QQQ 轨道沿用, 来自回测)
      · `max_holding_pct_of_dte: 0.30`   —— **按入场时 DTE 的比例**, 用户 2026-10-28「DTE的30%」

    比例模式的三个口径选择, 都是有意的:
      ① 用 **`entry_dte`** (入场当时的 DTE) 而不是剩余 DTE —— 后者会让阈值随时间漂移成移动靶。
      ② DTE 是**日历日**, 而本引擎的 `_held_trading_days` 数**交易日**, 故乘 5/7 换算。
         选择在"阈值"侧换算而不是改计数侧, 是为了**全引擎只有一套计数基准** ——
         两套基准混用正是本仓库反复踩过的静默 bug 来源。
      ③ 至少 1 个交易日, 避免极短 DTE 下阈值取整成 0 → 入场当日即被时间止损卖出。

    `entry_dte` 缺失 (老仓位或 apply 时没传 context) 时回落到固定值; 两者都缺则 SystemExit,
    因为"没有时间止损"是静默失效 (红线6), 不能默认放行。
    """
    pct = ex.get("max_holding_pct_of_dte")
    fixed = ex.get("max_holding_trading_days")
    edte = pos.get("entry_dte")
    if pct and edte:
        return max(1, round(float(edte) * float(pct) * 5.0 / 7.0))
    if fixed is not None:
        return int(fixed)
    raise SystemExit(
        f"时间止损阈值无法确定: exit 里既没有可用的 max_holding_pct_of_dte"
        f"(需配合仓位的 entry_dte, 本仓位 entry_dte={edte}) 也没有 max_holding_trading_days。"
        "拒绝在无时间止损的情况下继续 (红线6: 静默失效不可接受)")


def _held_trading_days(trading_dates, entry_date, today):
    """交易日计数 (回测口径 held = j − i, **不是日历日**)。
    trading_dates 不含当日, 故当日单独 +1。入场当日 held=0。"""
    if entry_date >= today:
        return 0
    return sum(1 for d in trading_dates if d > entry_date) + 1


def _mid(q):
    b, a = q.get("bid"), q.get("ask")
    if b is None or a is None or b <= 0 or a <= 0 or a < b:
        return None
    return (b + a) / 2.0


def _spread_pct(q):
    m = _mid(q)
    return None if not m else (q["ask"] - q["bid"]) / m * 100.0


# ---------- window ----------
def cmd_window(a):
    if a.record_plan_b_observation:
        with _lock_ledger(a.ledger):
            return _window(a)
    return _window(a)


def _window(a):
    cfg = _config(a)
    led = load_json(a.ledger) if os.path.exists(a.ledger) else {}
    u = cfg.get("underlying", UNDERLYING_DEFAULT)
    d = _derive(cfg, a.historicals, a.quotes, u, a.date)
    if a.plan_b:
        entry = d["plan_b"] = _plan_b_entry(a, led, d["price"], cfg)
        if a.record_plan_b_observation and not led.get("halted") and "reset_high" in entry:
            observed = {k: entry[k] for k in ("date", "reset_high", "baseline_rung")}
            if entry.get("rearm_epoch"):
                observed.update(rearm_epoch=entry["rearm_epoch"], rearm_baseline_rung=entry["rearm_baseline_rung"])
            if "episode_low" in entry:
                observed["low"] = entry["episode_low"]
            if entry.get("rebound_used_low") is not None:
                observed["rebound_used_low"] = entry["rebound_used_low"]
            if observed != led.get("plan_b_observation"):
                led["plan_b_observation"] = observed
                _save_ledger(a.ledger, led)
    sig_ok, why = _entry_signal(cfg, d)

    cc = cfg["contract"]
    lo_d, hi_d = cc["dte_band_calendar"]
    t0 = _date.fromisoformat(a.date)
    out = {
        "date": a.date, "underlying": u,
        "price": round(d["price"], 4), "prev_close": d["prev_close"],
        "day_return_pct": round(d["day_return_pct"], 3),
        "sma200": None if d["sma"] is None else round(d["sma"], 4),
        "above_sma200": d["above_sma"],
        "entry_signal": sig_ok, "entry_block_reasons": why,
        "held_occs": sorted((led.get("positions") or {}).keys()),
        "_held_note": "持仓 OCC 必须一并取报价 —— 出场 (止盈/时间止损) 要当前 bid, 没报价就判不了",
    }
    if a.plan_b:
        out.update(simulation_only=not a.plan_b_live, plan_b=d["plan_b"])
    if sig_ok:
        # 用 BS 反推 delta∈[0.20,0.50] 的行权价区间 (比 delta_band 更宽), 再夹到 [1.02S, 1.50S]。
        # ⚠️ 这只决定**会话去取哪些合约的报价**, 不决定选哪张; 真正的 delta 过滤在 signal 里
        # 用券商返回的 delta 做。取超集是故意的: 窗口估偏了最坏只是多取几张报价, 不会错选。
        iv = 0.20
        if d["rv20"] and d["rv60"]:
            iv = max(0.08, min(0.80, 0.5 * d["rv20"] + 0.5 * d["rv60"]))
        S = d["price"]
        rungs = cc.get("ladder") or [None]
        needs = []
        for rung in rungs:
            r_lo, r_hi = (rung["dte_band_calendar"] if rung else cc["dte_band_calendar"])
            T = ((r_lo + r_hi) / 2.0) / 365.0
            ks = []
            k = math.floor(S * 1.00 / 5) * 5
            while k <= S * 1.60:
                if k > 0 and 0.20 <= _bs_delta(S, k, T, iv) <= 0.50:
                    ks.append(k)
                k += 5
            k_lo = (max(math.floor(S * 1.02 / 5) * 5, min(ks) - 25) if ks
                    else math.floor(S * 1.05 / 5) * 5)
            k_hi = (min(math.ceil(S * 1.50 / 5) * 5, max(ks) + 25) if ks
                    else math.ceil(S * 1.35 / 5) * 5)
            needs.append({
                "rung": (f"dte~{rung['target_dte_calendar']}" if rung else "single"),
                "type": "call",
                "expiry_date_gte": _date.fromordinal(t0.toordinal() + r_lo).isoformat(),
                "expiry_date_lte": _date.fromordinal(t0.toordinal() + r_hi).isoformat(),
                "strike_min": k_lo, "strike_max": k_hi, "strike_step": 5,
                "iv_used_for_window": round(iv, 4),
            })
        out["need_chain"] = needs if cc.get("ladder") else needs[0]
        out["_need_chain_note"] = (
            "会话取这些区间内**全部** QQQ call 的券商报价 (get_option_instruments → "
            "get_option_quotes, 必须带 delta), 原样落盘给 signal --chain。"
            "区间是超集, 选档由 signal 用券商 delta 确定性决定 (红线2)。"
            + ("\n⚠️ **梯子模式**: need_chain 是**数组**, 每档一个区间, 三档的报价**全部**"
               "落进同一个 chain 文件即可 (signal 自己按各档 dte_band 分开选)。"
               if cc.get("ladder") else "")
        )
    _emit(out, a.out)
    print(json.dumps({k: out[k] for k in
                      ("date", "entry_signal", "day_return_pct", "above_sma200", "held_occs")},
                     ensure_ascii=False))
    return 0


def _emit(obj, path):
    if path:
        save_json(path, obj)


# ---------- signal ----------
def _is_standard_monthly(expiry):
    """标准月度到期 = 当月第三个周五 (§4 实测该档点差明显更紧, 约紧一半)。"""
    y, m, dd = (int(x) for x in expiry.split("-"))
    d = _date(y, m, 1)
    fridays = [x for x in range(1, 32)
               if x <= (_date(y + (m == 12), (m % 12) + 1, 1).toordinal() - d.toordinal())
               and _date(y, m, x).weekday() == 4]
    return len(fridays) >= 3 and dd == fridays[2]


def _pick(chain, cfg, spot, today, rung=None):
    """确定性选档: 只认 call, dte 在带内, **delta 在带内**, 点差/最小买价合规。

    `rung` 非空时用该档自己的 `target_dte_calendar` / `dte_band_calendar` 覆盖全局值
    (梯子模式, 用户 2026-10-23「3 个期限各 1 张」), 并可用该档自己的 `max_spread_pct`
    覆盖全局点差闸 (用户 2026-10-30「买qqq年的期权 点差10都可以接受」—— 只对年期档放宽,
    不连 148/85 一起松; 缺省则沿用全局值); delta 带与 min_bid 仍是全局的。
    排序键 (全部确定性, 无会话判断):
      ① |delta − target| 最小  ② 标准月度优先 (prefer_standard_monthly, §4 点差更紧)
      ③ 点差更窄            ④ dte 更接近目标  ⑤ OCC 字典序 (兜底保证可复现)
    返回 (pick, skip_reason, diag)。"""
    cc = cfg["contract"]
    dlo, dhi = cc["delta_band"]
    tgt = float(cc["delta_target"])
    lo_d, hi_d = (rung["dte_band_calendar"] if rung else cc["dte_band_calendar"])
    dte_tgt = int(rung["target_dte_calendar"] if rung else cc["dte_target_calendar"])
    max_sp = float((rung or {}).get("max_spread_pct") or cc["max_spread_pct"])
    cands, diag = [], {"n_call": 0, "in_dte": 0, "in_delta": 0, "has_quote": 0, "pass_spread": 0}
    best_spread = None
    for occ, q in chain.items():
        meta = parse_occ(occ)
        if (not meta or meta["type"] != "C"
                or meta["underlying"] != cfg.get("underlying", UNDERLYING_DEFAULT)):
            continue
        diag["n_call"] += 1
        d = dte(meta["expiry"], today)
        if not (lo_d <= d <= hi_d):
            continue
        diag["in_dte"] += 1
        dl = q.get("delta")
        if dl is None:
            continue
        dl = float(dl)
        if not (dlo <= dl <= dhi):
            continue
        diag["in_delta"] += 1
        m = _mid(q)
        if m is None or float(q["bid"]) < float(cc["min_bid"]):
            continue
        diag["has_quote"] += 1
        sp = _spread_pct(q)
        best_spread = sp if best_spread is None else min(best_spread, sp)
        if sp > max_sp:
            continue
        diag["pass_spread"] += 1
        monthly_rank = 0 if (cc.get("prefer_standard_monthly")
                             and _is_standard_monthly(meta["expiry"])) else 1
        sb = cc.get("_spread_first_bucket_pct")
        if sb:
            # 方案 B 点差优先 (用户 2026-12-18「在 delta 范围内优先挑点差最小的合约, 365天也不写死,
            # 附近几天都可以」): 本档天数带 + delta 带内, 先比点差 (按 sb 个百分点分桶, 防追噪声),
            # 同桶再比 delta 接近目标 → 标准月度 → 天数接近目标 → OCC。
            cands.append((int(sp // sb), round(abs(dl - tgt), 6), monthly_rank,
                          abs(d - dte_tgt), sp, occ, meta, q, dl, m))
            continue
        cands.append((round(abs(dl - tgt), 6), monthly_rank, sp,
                      abs(d - dte_tgt), occ, meta, q, dl, m))
    if not cands:
        if diag["in_delta"] and best_spread is not None:
            return None, f"spread_too_wide(best={best_spread:.2f}%>{cc['max_spread_pct']}%)", diag
        if diag["in_dte"]:
            return None, "no_contract_in_delta_band", diag
        if diag["n_call"]:
            return None, "no_contract_in_dte_band", diag
        return None, "chain_empty_or_no_calls", diag
    if cc.get("_spread_first_bucket_pct"):
        cands.sort(key=lambda c: c[:6])
        _sb, _dd, _mo, _dr, sp, occ, meta, q, dl, m = cands[0]
    else:
        cands.sort(key=lambda c: c[:5])
        _dd, _mo, sp, _dr, occ, meta, q, dl, m = cands[0]
    return {"occ": occ, "meta": meta, "quote": q, "delta": round(dl, 4), "mid": m,
            "ask": float(q["ask"]), "bid": float(q["bid"]),
            "spread_pct": round(sp, 3), "dte": dte(meta["expiry"], today),
            "per_contract_usd": round(float(q["ask"]) * 100.0, 2)}, None, diag



def _pick_affordable(chain, cfg, today, rung, max_unit_usd, buy_factor, exclude=()):
    """方案 B 现金不够时的浮动选档 (用户 2026-12-11「现金不够可以根据天数和delta浮动 买入」)。

    只在**标准选档买不起**时调用, 且只换成**更便宜**的合约, 不放大规模 (张数配额不变)。
    口径 (用户当日三选): ① delta 下限 `delta_floor` (0.20), 上限沿用 delta_band 上沿 (0.35);
    ② 天数**只在本档 dte_band_calendar 内**浮动 (三个期限仍互不重叠);
    ③ **先降天数再降 delta**: 按 |delta − 目标| 以 `delta_bucket` (0.01) 分桶, 桶内取天数最接近
    目标的; 只有这一桶里没有买得起的, 才退到 delta 更远的下一桶。
    点差闸 / min_bid / 只认 call / 本标的 与 `_pick` 完全相同; 单张限价 (ask×buy_factor×100)
    必须 ≤ max_unit_usd, 否则不考虑。返回与 `_pick` 同形的 pick, 无则 None。"""
    cc = cfg["contract"]
    fb = cc.get("plan_b_cash_fallback") or {}
    if not fb.get("enabled"):
        return None
    floor = float(fb["delta_floor"])
    hi = float(cc["delta_band"][1])
    bucket = float(fb.get("delta_bucket", 0.01))
    tgt = float(cc["delta_target"])
    lo_d, hi_d = rung["dte_band_calendar"]
    dte_tgt = int(rung["target_dte_calendar"])
    max_sp = float(rung.get("max_spread_pct") or cc["max_spread_pct"])
    cands = []
    for occ, q in chain.items():
        if occ in exclude:
            continue
        meta = parse_occ(occ)
        if (not meta or meta["type"] != "C"
                or meta["underlying"] != cfg.get("underlying", UNDERLYING_DEFAULT)):
            continue
        d = dte(meta["expiry"], today)
        if not (lo_d <= d <= hi_d) or q.get("delta") is None:
            continue
        dl = float(q["delta"])
        if not (floor <= dl <= hi):
            continue
        m = _mid(q)
        if m is None or float(q["bid"]) < float(cc["min_bid"]):
            continue
        sp = _spread_pct(q)
        if sp > max_sp:
            continue
        limit_price = round(float(q["ask"]) * buy_factor, 2)
        if limit_price * 100 > max_unit_usd:
            continue
        cands.append((int(round(abs(dl - tgt) / bucket)), abs(d - dte_tgt), sp, occ, meta, q, dl, m))
    if not cands:
        return None
    cands.sort(key=lambda c: c[:4])
    _b, _dr, sp, occ, meta, q, dl, m = cands[0]
    return {"occ": occ, "meta": meta, "quote": q, "delta": round(dl, 4), "mid": m,
            "ask": float(q["ask"]), "bid": float(q["bid"]),
            "spread_pct": round(sp, 3), "dte": dte(meta["expiry"], today),
            "per_contract_usd": round(float(q["ask"]) * 100.0, 2)}


def cmd_signal(a):
    cfg = _config(a)
    led = load_json(a.ledger) if os.path.exists(a.ledger) else {}
    chain_raw = load_json(a.chain) if a.chain else {}
    chain = chain_raw.get(cfg.get("underlying", UNDERLYING_DEFAULT), chain_raw)
    u = cfg.get("underlying", UNDERLYING_DEFAULT)
    today = a.date
    out = {"date": today, "track": "qqq_leap", "underlying": u,
           "enabled": bool(cfg.get("enabled")), "halted": bool(led.get("halted")),
           "funding_priority": cfg.get("funding_priority"),
           "buys": [], "sells": [], "skips": [], "warnings": []}

    d = _derive(cfg, a.historicals, a.quotes, u, today)
    if a.plan_b:
        d["plan_b"] = _plan_b_entry(a, led, d["price"], cfg)
        out.update(simulation_only=not a.plan_b_live, plan_b=d["plan_b"], gtc_targets=[])
    out["spot"] = round(d["price"], 4)
    out["day_return_pct"] = round(d["day_return_pct"], 3)
    out["sma200"] = None if d["sma"] is None else round(d["sma"], 4)
    out["above_sma200"] = d["above_sma"]

    positions = led.get("positions") or {}

    # --- 红线4: enabled=false / halted=true → 只读, 一张单都不出 (出场也不出) ---
    if not cfg.get("enabled") or led.get("halted"):
        out["warnings"].append(
            "enabled=false 或 halted=true → 红线4: 只允许读数据和写日志, 本轨道本次不产出任何订单 "
            f"(enabled={cfg.get('enabled')}, halted={led.get('halted')})")
        _emit(out, a.out)
        print(json.dumps({"buys": 0, "sells": 0, "halted": True}, ensure_ascii=False))
        return 0

    # --- 熔断: 累计已实现亏损 ≥ 净值×pct ---
    cb = (cfg.get("circuit_breaker") or {}).get("halt_on_cumulative_realized_loss_pct_of_portfolio")
    realized = sum(float(r.get("pnl_usd") or 0) for r in (led.get("round_trips") or []))
    if cb is not None and realized < 0 and abs(realized) >= float(a.portfolio_value) * float(cb) / 100.0:
        out["halted"] = True
        out["warnings"].append(
            f"🔴 熔断触发: 累计已实现亏损 ${realized:.2f} ≥ 净值 ${float(a.portfolio_value):.2f}×{cb}% "
            "→ 本次不产出订单, 并应由 apply 把 halted 写进账本 (红线3: 熔断是上限不是建议)")
        _emit(out, a.out)
        print(json.dumps({"buys": 0, "sells": 0, "halted": True}, ensure_ascii=False))
        return 0

    # ---------------- 出场 (全自动, 优先于入场算资金) ----------------
    ex = cfg["exit"]
    sell_factor = float(ex.get("sell_limit_factor", 0.97))
    for occ, pos in sorted(positions.items()):
        q = chain.get(occ) or {}
        meta = parse_occ(occ)
        held = _held_trading_days(d["trading_dates"], pos["entry_date"], today)
        dleft = dte(meta["expiry"], today) if meta else None
        bid = q.get("bid")
        bid = float(bid) if bid is not None else None
        tp_line = round(float(pos["entry_fill_price"]) * float(ex["take_profit_mult"]), 4)
        ts_limit = _time_stop_limit(ex, pos)
        base = {"occ": occ, "contracts": int(pos["contracts"]),
                "entry_date": pos["entry_date"], "entry_fill_price": pos["entry_fill_price"],
                "held_trading_days": held, "dte": dleft,
                "time_stop_limit_trading_days": ts_limit,
                "_time_stop_basis": (
                    f"entry_dte {pos.get('entry_dte')} × {ex.get('max_holding_pct_of_dte')} × 5/7"
                    if ex.get("max_holding_pct_of_dte") and pos.get("entry_dte")
                    else f"固定 {ex.get('max_holding_trading_days')} 交易日"),
                "take_profit_line": tp_line, "current_bid": bid}
        if a.plan_b:
            out["gtc_targets"].append(_gtc_order(occ, pos, ex["take_profit_mult"]))
        if bid is None:
            out["warnings"].append(
                f"{occ}: 链里没有当前 bid → **本次无法判定止盈/时间止损**。"
                f"已持 {held} 个交易日 (上限 {ts_limit})。"
                "必须补该合约的券商报价后重跑 —— 缺报价会让时间止损静默失效 (红线6)")
            out["skips"].append({**base, "reason": "no_bid_cannot_evaluate_exit"})
            continue
        reason = None
        if bid >= tp_line and not a.plan_b:
            reason = "take_profit"
        elif held >= ts_limit:
            reason = "time_stop"
        elif dleft is not None and dleft <= int(ex["force_exit_dte_lte"]):
            reason = "force_exit_dte"
        if reason:
            out["sells"].append({
                **base, "action": "sell_to_close", "reason": reason,
                "order_type": "limit", "time_in_force": "gfd",
                "est_price": round(bid, 2),
                "limit_price": round(bid * sell_factor, 2),
                "_limit_note": f"limit = 当前 bid × {sell_factor} (出场类, 照常全自动)",
                "pnl_pct_est": round((bid / float(pos["entry_fill_price"]) - 1) * 100, 2)})
            if a.plan_b:
                out["sells"][-1]["requires_gtc_reconciliation"] = True
                out["gtc_targets"].pop()
        else:
            out["skips"].append({**base, "reason": "hold",
                                 "_why": f"bid {bid:.2f} < 止盈线 {tp_line:.2f}; "
                                         f"已持 {held}/{ts_limit} 交易日"})

    # ---------------- 入场 ----------------
    sig_ok, why = _entry_signal(cfg, d)
    out["entry_signal"] = sig_ok
    if not sig_ok:
        out["skips"].append({"stage": "entry", "reason": "no_entry_signal", "detail": why})
        _emit(out, a.out)
        print(json.dumps({"buys": len(out["buys"]), "sells": len(out["sells"]),
                          "entry_signal": False}, ensure_ascii=False))
        return 0

    if a.plan_b and a.cash is None:
        out["skips"].append({"stage": "entry", "reason": "cash_required"})
        _emit(out, a.out)
        return 0

    # ---------- 选档 + 定量 + 资金闸 ----------
    # 梯子 (用户 2026-10-23「以后qqq跌了 买三个期权」, 当日澄清为「3 个期限各 1 张」):
    # `contract.ladder` 非空时**每档各选 1 张、各自成一张独立订单**, 按列表顺序逐档过资金闸。
    # ⚠️ **独立订单是这条设计的关键**: 红线9 的「整单跳过不缩量」是按**单笔**判的, 所以 cap
    #    不足时结果是「能买几张买几张」; 若把三张合成一张 3 contracts 的单, 凑不出全额就会
    #    **一张都不买** —— 那等于把原本成功的买入变成不买。
    # ⚠️ 列表顺序 = 资金优先级, **由 config 声明, 不是引擎自己排的** (红线2)。
    rungs = cfg["contract"].get("ladder") or [None]
    laddered = bool(cfg["contract"].get("ladder"))

    bp = float(a.buying_power)
    cash = float(a.cash) if a.cash is not None else bp
    avail0 = min(bp, cash) - float(a.reserved_usd or 0)
    avail = avail0
    out["funding_gate"] = {
        "buying_power": bp, "cash": cash, "reserved_usd": float(a.reserved_usd or 0),
        "available": round(avail0, 2),
        "_note": "cap = min(buying_power, cash) − reserved; **每档单笔**超 cap 则该档整单跳过"
                 "不缩量, 绝不动用借来的钱; 已出单的档会扣减后续档的 cap",
        "_ladder_order_note": ("列表顺序即资金优先级, 由 contract.ladder 声明"
                               if laddered else None),
    }
    pv = float(a.portfolio_value)
    sz = cfg["sizing"]
    buy_factor = float(cfg["contract"].get("buy_limit_factor", 1.0))
    diags, taken = {}, set()

    open_tenors = (d.get("plan_b") or {}).get("open_tenors")
    # 方案 B 张数随净值放大 (用户 2026-12-10「10k起步，每多5k多买一张」「$15k 时 180 天买 2 张，
    # $20k 时 180 和 90 各两张，$25k 90 180 365 各两张」): 本信号总张数
    # N = base_contracts + floor((净值 − base_equity_usd) / step_usd), 最少 base_contracts;
    # 按 ladder 顺序 (180→90→365) 轮流分配为各期限的配额。
    # 资金闸按「张」逐轮判: 第 1 轮每期限 1 张, 第 2 轮再各 1 张 …, 买不起的那一张跳过、后面的继续判;
    # 各期限最终合成**一张订单** (contracts = 分到的张数)。执行时若实时现金不够整单, 整单跳过不缩量。
    psz = cfg["contract"].get("plan_b_sizing") if (a.plan_b and laddered) else None
    quotas = None
    if psz:
        base_n = int(psz["base_contracts"])
        extra = max(0, int((pv - float(psz["base_equity_usd"])) // float(psz["step_usd"])))
        total_n = base_n + extra
        tags_all = [f"dte~{r['target_dte_calendar']}" for r in rungs]
        quotas = {t: total_n // len(tags_all) + (1 if i < total_n % len(tags_all) else 0)
                  for i, t in enumerate(tags_all)}
        out["plan_b_sizing"] = {"portfolio_value": round(pv, 2), "total_contracts": total_n,
                                "quotas": quotas, "rule": psz.get("_note")}
    pending = []
    for rung in rungs:
        tag = (f"dte~{rung['target_dte_calendar']}" if rung else "single")
        if open_tenors is not None and tag not in open_tenors:
            out["skips"].append({"stage": "entry", "rung": tag, "reason": "plan_b_tenor_already_taken",
                                 "_why": "同一档同一参考高点下该期限已认领或已成交, 只补其余期限"})
            continue
        pick, skip, diag = _pick(chain, cfg, d["price"], today, rung)
        diags[tag] = diag
        if pick is None:
            out["skips"].append({"stage": "entry", "rung": tag, "reason": skip,
                                 "chain_diag": diag,
                                 "_why": "有入场信号但该档选不出合规合约; **不放宽带宽** (§7.1③)"})
            continue
        if pick["occ"] in taken:
            # 两档 dte_band 重叠时可能选到同一张。必须拦: apply 的同键合并会把它们并成一仓,
            # 于是「3 个期限各 1 张」静默退化成「某一期限 2 张」—— 与用户要的不是一回事。
            out["skips"].append({"stage": "entry", "rung": tag, "occ": pick["occ"],
                                 "reason": "duplicate_occ_across_rungs",
                                 "_why": "本档选到了前档已取的同一合约 (dte_band 重叠)。跳过, "
                                         "不重复买。要真正并排三个期限, 把 ladder 各档的 "
                                         "dte_band_calendar 调成互不重叠"})
            continue

        per = pick["per_contract_usd"]
        pcap = sz.get("max_premium_per_contract_usd")
        if pcap is not None and per > float(pcap):
            out["skips"].append({"stage": "entry", "rung": tag, "occ": pick["occ"],
                                 "reason": f"premium_too_large({per:.0f}>{pcap})"})
            continue

        tier_note = None
        if laddered:
            # 梯子模式每档固定 1 张 —— 用户要的就是「各 1 张」, 故不走 position_pct 的 floor 逻辑。
            qty = 1
            tier_note = ("梯子模式: 本档固定 1 张 (用户 2026-10-23「3 个期限各 1 张」); "
                         "**sizing.position_pct_of_portfolio 在本模式下不参与定量**")
        else:
            target = pv * float(sz["position_pct_of_portfolio"]) / 100.0
            qty = int(target // per)
            if qty < 1:
                tier = sz.get("max_single_position_pct_of_portfolio", "__UNSET__")
                if tier is None:
                    tier_cap, tier_note = float("inf"), "贵档例外: max_single_position_pct_of_portfolio=null → 不限制, 给 1 张"
                elif tier == "__UNSET__":
                    tier_cap, tier_note = 2 * target, "贵档例外: 字段缺失 → 回落 2×目标仓"
                else:
                    tier_cap = pv * float(tier) / 100.0
                    tier_note = f"贵档例外: 单仓上限 {tier}% 净值 = ${tier_cap:.0f}"
                if per <= tier_cap:
                    qty = 1
                else:
                    out["skips"].append({"stage": "entry", "rung": tag, "occ": pick["occ"],
                                         "reason": f"premium_exceeds_position_cap(per={per:.0f},target={target:.0f})"})
                    continue

        # --- 防杠杆闸 (红线3 / 红线9③): 本档单笔超 cap → 该档整单跳过**不缩量** ---
        limit_price = round(pick["ask"] * buy_factor, 2)
        if quotas is not None:
            pending.append(dict(tag=tag, rung_cfg=rung, pick=pick, per=per, limit_price=limit_price,
                                unit=round(limit_price * 100, 2), quota=quotas[tag], got=0,
                                fallback=None))
            continue
        cost = round(qty * limit_price * 100, 2) if a.plan_b else qty * per
        if cost > avail:
            out["skips"].append({
                "stage": "entry", "rung": tag, "occ": pick["occ"],
                "reason": f"insufficient_buying_power(cost={cost:.0f},avail={avail:.0f})",
                "funding_gate": dict(out["funding_gate"], available_at_this_rung=round(avail, 2)),
                "_why": "红线3/红线9③: 超出本档可用 cap → 整单跳过, **不缩量**。"
                        "梯子模式下后续档仍各自判 cap (能买几张买几张)"})
            continue

        taken.add(pick["occ"])
        avail -= cost
        out["buys"].append({
            "occ": pick["occ"], "action": "buy_to_open", "structure": "single",
            "rung": tag, "contracts": qty, "underlying": u,
            "strike": pick["meta"]["strike"], "expiry": pick["meta"]["expiry"],
            "delta": pick["delta"], "dte": pick["dte"],
            "spread_pct": pick["spread_pct"],
            "bid": pick["bid"], "ask": pick["ask"], "mid": round(pick["mid"], 4),
            "per_contract_usd": per, "total_cost_usd": round(cost, 2),
            "pct_of_portfolio": round(cost / pv * 100, 2),
            "order_type": "limit", "time_in_force": "gfd",
            "est_price": round(pick["ask"], 2),
            "limit_price": limit_price,
            "_limit_note": f"limit = ask × {buy_factor} (单腿; 多腿被 Robinhood API 400 拒)",
            "take_profit_line": round(pick["ask"] * float(ex["take_profit_mult"]), 4),
            "_tp_note": ("止盈判定口径 = **当前 bid ≥ 入场 ask 成交价 × "
                         f"{ex['take_profit_mult']}**, 双边点差已扣的净口径, **不是 mid 对 mid**"),
            "entry_spot": round(d["price"], 4),
            "entry_day_return_pct": round(d["day_return_pct"], 3),
            "sizing_note": tier_note,
            "cap_remaining_after": round(avail, 2),
        })

    if quotas is not None:
        rounds = max((c["quota"] for c in pending), default=0)
        for r in range(rounds):
            for c in pending:
                if c["got"] >= c["quota"]:
                    continue
                if c["unit"] > avail and c["got"] == 0 and c["fallback"] is None:
                    # 现金不够买标准选档的第一张 → 在本档内按「先降天数再降 delta」换更便宜的一张
                    # (用户 2026-12-11)。只在本期限还一张没分到时换, 保证每期限仍是一张订单一个 OCC。
                    others = {o["pick"]["occ"] for o in pending if o is not c} | taken
                    alt = _pick_affordable(chain, cfg, today, c["rung_cfg"], avail, buy_factor, others)
                    if alt is not None:
                        lp = round(alt["ask"] * buy_factor, 2)
                        c["fallback"] = {
                            "from_occ": c["pick"]["occ"], "from_delta": c["pick"]["delta"],
                            "from_dte": c["pick"]["dte"], "from_unit_usd": c["unit"],
                            "available_usd": round(avail, 2),
                            "rule": "现金不够标准选档 → 本档天数内、delta≥floor, 先降天数再降 delta (用户 2026-12-11)"}
                        c.update(pick=alt, per=alt["per_contract_usd"], limit_price=lp,
                                 unit=round(lp * 100, 2))
                if c["unit"] > avail:
                    out["skips"].append({
                        "stage": "entry", "rung": c["tag"], "occ": c["pick"]["occ"], "unit": r + 1,
                        "reason": f"insufficient_buying_power(cost={c['unit']:.0f},avail={avail:.0f})",
                        "funding_gate": dict(out["funding_gate"], available_at_this_rung=round(avail, 2)),
                        "_why": "按张轮流过资金闸: 这一张买不起 → 跳过, 后面的期限/张数仍各自判, 不借钱"})
                    continue
                c["got"] += 1
                avail -= c["unit"]
        for c in pending:
            if not c["got"]:
                continue
            pick, qty = c["pick"], c["got"]
            cost = round(qty * c["limit_price"] * 100, 2)
            out["buys"].append({
                "occ": pick["occ"], "action": "buy_to_open", "structure": "single",
                "rung": c["tag"], "contracts": qty, "underlying": u,
                "strike": pick["meta"]["strike"], "expiry": pick["meta"]["expiry"],
                "delta": pick["delta"], "dte": pick["dte"],
                "spread_pct": pick["spread_pct"],
                "bid": pick["bid"], "ask": pick["ask"], "mid": round(pick["mid"], 4),
                "per_contract_usd": c["per"], "total_cost_usd": cost,
                "pct_of_portfolio": round(cost / pv * 100, 2),
                "order_type": "limit", "time_in_force": "gfd",
                "est_price": round(pick["ask"], 2),
                "limit_price": c["limit_price"],
                "_limit_note": f"limit = ask × {buy_factor} (单腿; 多腿被 Robinhood API 400 拒)",
                "take_profit_line": round(pick["ask"] * float(ex["take_profit_mult"]), 4),
                "entry_spot": round(d["price"], 4),
                "entry_day_return_pct": round(d["day_return_pct"], 3),
                "quota": c["quota"],
                "cash_fallback": c["fallback"],
                "sizing_note": "方案 B 张数随净值放大: 配额见 plan_b_sizing, 按张轮流过资金闸",
                "cap_remaining_after": round(avail, 2),
            })

    out["chain_diag"] = diags if laddered else diags.get("single")
    _emit(out, a.out)
    print(json.dumps({"buys": len(out["buys"]), "sells": len(out["sells"]),
                      "ladder": laddered,
                      "occs": [b["occ"] for b in out["buys"]],
                      "contracts_total": sum(b["contracts"] for b in out["buys"]),
                      "total_cost_usd": round(sum(b["total_cost_usd"] for b in out["buys"]), 2),
                      "cap_left": round(avail, 2),
                      "skips": len(out["skips"])}, ensure_ascii=False))
    return 0


# ---------- apply ----------
@contextmanager
def _lock_ledger(path):
    ledger_key = hashlib.sha256(os.fsencode(os.path.normcase(Path(path).resolve()))).hexdigest()
    lock_path = Path(gettempdir()) / f"qqq-leap-{ledger_key}.lock"
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _save_ledger(path, ledger):
    with NamedTemporaryFile(dir=Path(path).parent, delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        save_json(pending, ledger)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def cmd_apply(a):
    if not a.plan_b:
        return _apply_fills(a)
    with _lock_ledger(a.ledger):
        return _apply_fills(a)


def _apply_fills(a):
    led = load_json(a.ledger) if os.path.exists(a.ledger) else {}
    fills = load_json(a.fills)
    ctx = load_json(a.context) if a.context else {}
    if (a.context and (("plan_b" in ctx) != a.plan_b
                       or (a.plan_b and ctx.get("simulation_only") != (not a.plan_b_live)))):
        raise SystemExit("成交上下文与执行模式不匹配")
    config = _config(a) if a.plan_b else None
    ctx_buys = {o["occ"]: o for o in ctx.get("buys", [])}
    ctx_sells = {o["occ"]: o for o in ctx.get("sells", [])}
    positions = led.setdefault("positions", {})
    trades = led.setdefault("trades", [])
    rts = led.setdefault("round_trips", [])
    today = a.date
    seen = led.get("plan_b_fills", {}).copy() if a.plan_b else {}

    opened = [f["symbol"] for f in fills["fills"] if f.get("side") == "buy"]
    if opened and not a.context:
        raise SystemExit(
            "apply 含开仓成交但未传 --context: " + ", ".join(opened) +
            "\n开仓快照 (delta/dte/spread/entry_spot) 会写成 null, 次日出场判定会缺依据。"
            "\n请补 --context 指向当日 signal 输出 (state/qqq_leap_last_orders.json)。")
    missing = [o for o in opened if o not in ctx_buys]
    if missing:
        raise SystemExit("开仓成交在 --context 里找不到对应买单: " + ", ".join(missing) +
                         "\ncontext 提供的买单: " + (", ".join(sorted(ctx_buys)) or "(空)") +
                         "\n多半是 context 传成了别的交易日。人工核对后重跑。")

    for f in fills["fills"]:
        occ, side = f["symbol"], f["side"]
        qty, price = int(float(f["qty"])), float(f["price"])
        meta = parse_occ(occ)
        if not meta:
            raise SystemExit(f"非期权成交混入 qqq_leap apply: {occ}")
        trade = {"date": today, "symbol": occ, "side": side, "qty": qty,
                 "price": price, "bucket": "qqq_leap",
                 "reason": f.get("reason") if a.plan_b else None}
        if not trade["reason"]:
            trade["reason"] = (ctx_sells.get(occ) or ctx_buys.get(occ) or {}).get("reason", "rsi2_none")
        if a.plan_b:
            fill_id = f.get("fill_id")
            if not isinstance(fill_id, str) or not fill_id.strip():
                raise SystemExit("方案 B 成交必须提供稳定的 fill_id")
            if meta["underlying"] != "QQQ" or meta["type"] != "C" or side not in ("buy", "sell"):
                raise SystemExit(f"无效的方案 B 成交: {occ} {side}")
            if qty <= 0 or qty != float(f["qty"]) or not math.isfinite(price) or price <= 0:
                raise SystemExit(f"无效的成交数量或价格: {occ}")
            fill_details = {key: trade[key] for key in ("date", "symbol", "side", "qty", "price")}
            if fill_id in seen:
                if seen[fill_id] != fill_details:
                    raise SystemExit(f"fill_id 重复且成交内容不同: {fill_id}")
                continue
            if led.get("updated", today) > today:
                raise SystemExit("账本拒绝早于最近回写日期的新成交，请先对账")
            seen[fill_id] = fill_details
            trade["fill_id"] = fill_id
            if side == "buy":
                entry = ctx.get("plan_b") or {}
                if entry.get("date") != today or entry.get("blocked") or qty < 1:
                    raise SystemExit("开仓必须使用当日有效阶梯信号")
                planned = int(ctx_buys[occ].get("contracts", 1))
                tenor = (ctx_buys.get(occ) or {}).get("rung")
                if entry.get("kind") == "rebound":
                    # 反弹买点 (用户 2026-12-21「加入 H 加反弹」): 消耗记在 plan_b_rebound, 不动档位
                    reb = led.get("plan_b_rebound") or {}
                    same = (reb.get("reset_high") == entry["reset_high"]
                            and reb.get("low") == entry["rebound_low"])
                    if same and reb.get("date") != today:
                        raise SystemExit("反弹信号已过期 (该低点的反弹买点已用过)，请先对账")
                    if (not same and reb.get("reset_high") == entry["reset_high"]
                            and reb.get("low") is not None and entry["rebound_low"] >= reb["low"]):
                        raise SystemExit("反弹信号不是更低的新低, 已用过，请先对账")
                    done_qty = dict(reb.get("filled_qty") or {}) if same else {}
                    if done_qty.get(occ, 0) + qty > planned or price > ctx_buys[occ]["limit_price"]:
                        raise SystemExit("开仓超出该合约的计划数量或限价，请先对账")
                    done_qty[occ] = done_qty.get(occ, 0) + qty
                    tenors = reb.get("filled_tenors", []) if same else []
                    led["plan_b_rebound"] = {
                        "reset_high": entry["reset_high"], "low": entry["rebound_low"], "date": today,
                        "filled_qty": done_qty,
                        "filled_tenors": [*tenors, *([tenor] if tenor and tenor not in tenors else [])]}
                else:
                    epoch = int(entry.get("rearm_epoch", 0))
                    key = (entry["reset_high"], epoch, entry["rung"], today)
                    prior = led.get("plan_b_entry") or {}
                    previous = (prior.get("reset_high", 0), int(prior.get("epoch", 0)),
                                prior.get("rung", 0), prior.get("date", ""))
                    older_rung = key < previous
                    if older_rung or (key[:3] == previous[:3] and key[3] != previous[3]):
                        intent_key = getattr(a, "reconciled_intent_key", None)
                        intent = led.get("plan_b_order_intents", {}).get(intent_key, {})
                        reconciled_same_day = (older_rung and key[3] == previous[3] and intent.get("occ") == occ
                                               and intent.get("context") == ctx and intent.get("broker_order_id")
                                               and intent.get("processed_quantity") == qty)
                        if not reconciled_same_day:
                            raise SystemExit("开仓信号已过期或档位已消耗，请先对账")
                    completed = prior.get("filled_occs", []) if key == previous else []
                    done_qty = dict((prior.get("filled_qty") or {o: 1 for o in completed})) if key == previous else {}
                    if done_qty.get(occ, 0) + qty > planned or price > ctx_buys[occ]["limit_price"]:
                        raise SystemExit("开仓超出该合约的计划数量或限价，请先对账")
                    done_qty[occ] = done_qty.get(occ, 0) + qty
                    if not older_rung:
                        tenors = prior.get("filled_tenors", []) if key == previous else []
                        led["plan_b_entry"] = {"reset_high": key[0], "rung": key[2], "date": today,
                                               "filled_occs": [*completed, *([] if occ in completed else [occ])],
                                               "filled_qty": done_qty,
                                               "filled_tenors": [*tenors, *([tenor] if tenor and tenor not in tenors else [])]}
                        if epoch:
                            led["plan_b_entry"]["epoch"] = epoch
        trades.append(trade)
        if side == "buy":
            c = ctx_buys.get(occ, {})
            ex = config["exit"] if a.plan_b else (load_json(a.config)["exit"] if a.config else {})
            tp_mult = float(ex["take_profit_mult"]) if ex else None
            old = positions.get(occ)
            if old is None:
                positions[occ] = {
                    "underlying": meta["underlying"], "strike": meta["strike"],
                    "expiry": meta["expiry"], "contracts": qty,
                    "entry_date": today, "entry_fill_price": price,
                    "entry_cost_usd": round(price * 100.0 * qty, 2),
                    "entry_delta": c.get("delta"), "entry_dte": c.get("dte"),
                    "entry_spread_pct": c.get("spread_pct"),
                    "entry_spot": c.get("entry_spot"),
                    "entry_day_return_pct": c.get("entry_day_return_pct"),
                    "take_profit_line": round(price * tp_mult, 4) if tp_mult else None,
                    "_tp_note": "止盈线按**实际成交价**重算 (不是 signal 里按 ask 估的那个)",
                    "_lots": [{"date": today, "contracts": qty, "fill_price": price}],
                }
            else:
                # 同一 OCC 再次买入 → **合并, 不覆写** (用户 2026-10-22 选方案 C)。
                # 原先这里是 `positions[occ] = {...}` 直接赋值, 既不合并也没守卫:
                # 当日实盘撞上同键 (QQQ270917C00830000 早上 @24.74 + 收盘前 @24.39),
                # 照跑会把账本从 2 张变 1 张并丢掉 $2,474 那个成本基准。
                # 详见 journal/2026-10-22-preclose.md §3。
                # ⚠️ **这是语义改动, 不是纯 bug 修复**: 止盈基准从「单笔实际成交价」
                # 变成「加权均价」。用户 2026-10-22 在知情下选择如此。
                n0, n1 = int(old["contracts"]), qty
                p0 = float(old["entry_fill_price"])
                avg = (p0 * n0 + price * n1) / (n0 + n1)
                old["contracts"] = n0 + n1
                old["entry_fill_price"] = round(avg, 6)
                old["entry_cost_usd"] = round(
                    float(old["entry_cost_usd"]) + price * 100.0 * n1, 2)
                old["take_profit_line"] = round(avg * tp_mult, 4) if tp_mult else None
                old.setdefault(
                    "_lots", [{"date": old["entry_date"], "contracts": n0,
                               "fill_price": p0}]).append(
                    {"date": today, "contracts": n1, "fill_price": price})
                old["_tp_note"] = (
                    "⚠️ 本仓位含多笔成交, 止盈线按**加权均价**算 (用户 2026-10-22 选 C); "
                    "逐笔明细见 _lots 与 trades[]。")
                # entry_date / entry_* 快照一律**不动**:
                #   · entry_date 不动 => 20 交易日时间止损时钟**不因加仓重置**
                #     (config exit.holding_clock_resets=false, 与 RSI-2 轨道同一纪律);
                #     设成 true 才按本次成交日重置。
                #   · entry_delta/dte/spread/spot/day_return 是**开仓时**的快照,
                #     加仓不改写它们; 想看第二笔的那组数去 trades[] 与当日 journal。
                if ex.get("holding_clock_resets"):
                    old["entry_date"] = today
        else:
            pos = positions.get(occ)
            if pos is None:
                raise SystemExit(f"卖出无持仓的合约: {occ} (人工对账)")
            held = int(pos["contracts"])
            if qty > held or (not a.plan_b and qty != held):
                # 合并后仓位可以 >1 张, 于是「卖的张数 != 持有张数」第一次变成现实风险。
                # 原代码无条件 pop, 会让账本静默丢掉剩下那几张。
                raise SystemExit(
                    f"部分卖出未实现: {occ} 持 {held} 张但本次卖 {qty} 张。\n"
                    "引擎出场一律整仓卖 (signal 的 sells 用 contracts=持仓张数), "
                    "故这里不相等就是对账出了问题 —— 人工核对后再跑, "
                    "不要让账本静默丢掉剩下的张数。")
            if qty == held:
                positions.pop(occ)
            else:
                pos["contracts"] = held - qty
                pos["entry_cost_usd"] = round(float(pos["entry_fill_price"]) * 100.0 * pos["contracts"], 2)
            ep = float(pos["entry_fill_price"])
            rts.append({
                "occ": occ, "underlying": pos["underlying"], "structure": "single",
                "entry_date": pos["entry_date"], "exit_date": today,
                "entry_premium": ep, "exit_premium": price,
                "contracts": qty,
                "pnl_pct": round((price / ep - 1) * 100, 2),
                "pnl_usd": round((price - ep) * 100.0 * qty, 2),
                "reason": trade["reason"] if a.plan_b else (ctx_sells.get(occ) or {}).get("reason", "unknown"),
                "held_trading_days": (ctx_sells.get(occ) or {}).get("held_trading_days"),
                "entry_delta": pos.get("entry_delta"),
            })
    summary = {"positions": len(positions), "trades": len(trades), "round_trips": len(rts)}
    if a.plan_b:
        if seen != led.get("plan_b_fills", {}):
            led.update(updated=today, plan_b_fills=seen)
            _save_ledger(a.ledger, led)
        summary.update(simulation_only=not a.plan_b_live, gtc_targets=[
            _gtc_order(occ, pos, config["exit"]["take_profit_mult"])
            for occ, pos in sorted(positions.items())
        ])
    else:
        led["updated"] = today
        save_json(a.ledger, led)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(description="QQQ LEAP call 轨道引擎 (实盘)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("window", help="判信号 + 告诉会话该取哪些合约报价")
    w.add_argument("--record-plan-b-observation", action="store_true", help="保存方案 B 参考高点和初始档位")
    s = sub.add_parser("signal", help="产出 buys/sells/skips")
    for p in (w, s):
        p.add_argument("--config", default="strategy/qqq_leap.json")
        p.add_argument("--ledger")
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--plan-b", action="store_true", help="方案 B 离线模拟")
        mode.add_argument("--plan-b-live", action="store_true", help="已在配置启用的方案 B 实盘信号")
        p.add_argument("--historicals", nargs="+", required=True)
        p.add_argument("--quotes", required=True, help="券商 get_equity_quotes 原始输出或 {SYM: price}")
        p.add_argument("--date", required=True)
        p.add_argument("--out")
    s.add_argument("--chain", required=True,
                   help='券商期权报价 (必须含 delta): {"QQQ": {OCC: {bid, ask, delta, ...}}} 或扁平 {OCC: {...}}')
    s.add_argument("--portfolio-value", type=float, required=True)
    s.add_argument("--buying-power", type=float, required=True)
    s.add_argument("--cash", type=float, help="缺省同 buying-power; 传了则闸用 min(两者)")
    s.add_argument("--reserved-usd", type=float, default=0.0,
                   help="已被更高优先级轨道占用的资金 (本轨道 funding_priority=1 时通常为 0)")

    ap2 = sub.add_parser("apply", help="按成交回写账本")
    ap2.add_argument("--ledger")
    mode = ap2.add_mutually_exclusive_group()
    mode.add_argument("--plan-b", action="store_true", help="只回写仓库外的方案 B 模拟账本")
    mode.add_argument("--plan-b-live", action="store_true", help="已在配置启用的方案 B 实盘回写")
    ap2.add_argument("--fills", required=True)
    ap2.add_argument("--context", help="当日 signal 输出 (开仓成交必传)")
    ap2.add_argument("--config", default="strategy/qqq_leap.json")
    ap2.add_argument("--date", required=True)

    a = ap.parse_args()
    if getattr(a, "record_plan_b_observation", False) and not (a.plan_b or a.plan_b_live):
        ap.error("保存方案 B 高点需要 --plan-b 或 --plan-b-live")
    if a.plan_b:
        checkout = Path(__file__).resolve().parents[1]
        if not a.ledger:
            ap.error("方案 B 必须显式提供仓库外的模拟 --ledger")
        for path in (a.ledger, getattr(a, "out", None)):
            if path and Path(path).resolve().is_relative_to(checkout):
                ap.error("方案 B 模拟账本和输出路径必须位于仓库外")
        if getattr(a, "out", None) and Path(a.out).resolve() == Path(a.ledger).resolve():
            ap.error("--out 不能覆盖模拟账本")
    elif a.ledger is None:
        a.ledger = "state/qqq_leap_positions.json"
    if a.plan_b_live:
        a.plan_b = True
    return {"window": cmd_window, "signal": cmd_signal, "apply": cmd_apply}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
