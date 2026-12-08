"""Offline-only Scheme B signal journal. No broker imports or order submission.

Events record signal consumption, NOT fills or execution authorization.
Inputs must be independently verified regular-session observations.
"""
import json
import math
import sqlite3
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, ROUND_FLOOR


def positive(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError('expected finite positive value')
    return value


def observe(db_path, bars, timestamp, price, source, session_high=None):
    """Initialize from 20 completed trading bars; ratchet high, consume tiers.

    New highs start a new cycle. Rebounds below the reference do not rearm.
    Crossing multiple tiers emits each newly crossed tier in ascending order.
    SQLite BEGIN IMMEDIATE serializes competing processes and rolls back errors.
    """
    stamp = datetime.fromisoformat(timestamp)
    if stamp.utcoffset() is None or not source.strip():
        raise ValueError('timezone-aware timestamp and source required')
    day = stamp.date().isoformat()
    price = positive(price)
    high = positive(session_high if session_high is not None else price)
    if high < price:
        raise ValueError('session high below price')
    dates = []
    highs = []
    for b in bars:
        date.fromisoformat(b['date'])
        if b['date'] >= day or b.get('interpolated') is not False or b.get('session') != 'reg':
            raise ValueError('completed real regular-session bars required')
        positive(b['volume'])
        highs.append(positive(b['high']))
        dates.append(b['date'])
    if len(bars) != 20 or dates != sorted(set(dates)):
        raise ValueError('exactly 20 unique ordered trading bars required')
    # Caller must verify dates against an exchange calendar; weekdays are insufficient.
    with closing(sqlite3.connect(db_path, timeout=30)) as con, con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        con.execute('CREATE TABLE IF NOT EXISTS events (cycle INTEGER, tier INTEGER, timestamp TEXT, payload TEXT, PRIMARY KEY(cycle,tier))')
        row = con.execute('SELECT payload FROM state WHERE id=1').fetchone()
        old = json.loads(row[0]) if row else None
        observation = dict(timestamp=timestamp, price=price, source=source, session_high=high, bars=bars)
        if old and stamp <= datetime.fromisoformat(old['timestamp']):
            if observation == old['observation']:
                return dict(state=old, new_events=[], duplicate=True)
            raise ValueError('stale or conflicting observation')
        reference = max(highs + [high]) if old is None else max(old['reference'], high)
        cycle = 1 if old is None else old['cycle'] + int(reference > old['reference'])
        tier = int(((Decimal(str(reference)) - Decimal(str(price))) / Decimal(str(reference)) * 50).to_integral_value(rounding=ROUND_FLOOR))
        baseline = tier if old is None else (0 if cycle != old['cycle'] else old['tier'])
        events = []
        for level in range(baseline + 1, tier + 1):
            event = dict(cycle=cycle, tier=level, drawdown_pct=level * 2,
                         timestamp=timestamp, reference=reference, price=price,
                         source=source, execution_allowed=False, status='signal_only')
            con.execute('INSERT INTO events VALUES (?,?,?,?)', (cycle, level, timestamp, json.dumps(event)))
            events.append(event)
        state = dict(reference=reference, cycle=cycle, tier=max(tier, baseline),
                     timestamp=timestamp, observation=observation)
        con.execute('INSERT OR REPLACE INTO state VALUES (1,?)', (json.dumps(state),))
        return dict(state=state, new_events=events, duplicate=False)


def research_config(original):
    """Isolated config: never write over the production config or authorization."""
    cfg = json.loads(json.dumps(original))
    cfg['enabled'] = False
    cfg['paper_only'] = True
    cfg['contract']['delta_band'] = [0.25, 0.35]
    # Provisional non-overlapping bands; not performance-optimized.
    cfg['contract']['ladder'] = [
        dict(target_dte_calendar=90, dte_band_calendar=[60, 120]),
        dict(target_dte_calendar=180, dte_band_calendar=[150, 210]),
        dict(target_dte_calendar=365, dte_band_calendar=[330, 400], max_spread_pct=10.0),
    ]
    return cfg
