"""Durable execution intents for V2 integration; contains no broker calls.

An intent is not authorization. A caller must check live configuration, market
data, account, funds and risk again before claim. A claimed intent is NEVER
automatically retried: reconcile with the broker after any timeout or crash.
"""
import json
import sqlite3
import uuid
from contextlib import closing, contextmanager

ACCOUNT = '802095265'
TERMINAL = {'filled', 'cancelled', 'rejected'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


@contextmanager
def transaction(path):
    with closing(sqlite3.connect(path, timeout=30)) as con, con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('''CREATE TABLE IF NOT EXISTS v2_intents (
            key TEXT PRIMARY KEY, account TEXT NOT NULL, payload TEXT NOT NULL,
            status TEXT NOT NULL, broker_id TEXT UNIQUE)''')
        con.execute('''CREATE TABLE IF NOT EXISTS v2_executions (
            execution_id TEXT PRIMARY KEY, intent_key TEXT NOT NULL,
            payload TEXT NOT NULL)''')
        yield con


def enqueue(path, key, account, order):
    """Idempotently store one immutable engine order and return stable ref_id.

    key must identify cycle/tier/tenor (or a distinct exit decision). Never key
    solely by OCC: separate tiers may intentionally buy the same contract.
    """
    with transaction(path) as con:
        return enqueue_in_transaction(con, key, account, order)


def enqueue_in_transaction(con, key, account, order):
    if account != ACCOUNT or not isinstance(key, str) or not key.strip():
        raise ValueError('target account and nonempty intent key required')
    payload = canonical(order)
    row = con.execute('SELECT account,payload FROM v2_intents WHERE key=?', (key,)).fetchone()
    if row and row != (account, payload):
        raise ValueError('intent key reused with different order')
    con.execute('INSERT OR IGNORE INTO v2_intents VALUES (?,?,?,\'prepared\',NULL)',
                (key, account, payload))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'qqq-v2:' + account + ':' + key))


def claim(path, key):
    """Claim once before submission. False means reconcile, never resubmit."""
    with transaction(path) as con:
        return con.execute("UPDATE v2_intents SET status='submitting' WHERE key=? AND status='prepared'",
                           (key,)).rowcount == 1


def reconcile(path, key, account, broker_id, status, executions=()):
    """Record broker-observed state and individual immutable executions.

    Execution IDs must come from the broker, never from price/qty hashes.
    Cumulative order quantities must not be passed as incremental executions.
    This journal is not yet an apply adapter for the historical JSON ledger.
    """
    if account != ACCOUNT or not isinstance(broker_id, str) or not broker_id.strip():
        raise ValueError('target account and broker order ID required')
    if status not in TERMINAL | {'open', 'partial'}:
        raise ValueError('unsupported broker status')
    with transaction(path) as con:
        row = con.execute('SELECT status,broker_id,payload FROM v2_intents WHERE key=?', (key,)).fetchone()
        if not row or row[0] == 'prepared':
            raise ValueError('intent must be claimed before reconciliation')
        if row[1] and row[1] != broker_id:
            raise ValueError('broker order ID conflict')
        if row[0] in TERMINAL and row[0] != status:
            raise ValueError('terminal order state conflict')
        for execution in executions:
            eid = execution.get('execution_id')
            qty, price = execution.get('qty'), execution.get('price')
            if not isinstance(eid, str) or not eid.strip():
                raise ValueError('broker execution ID required')
            if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                raise ValueError('positive integer execution quantity required')
            if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
                raise ValueError('positive execution price required')
            payload = canonical(execution)
            old = con.execute('SELECT intent_key,payload FROM v2_executions WHERE execution_id=?', (eid,)).fetchone()
            if old and old != (key, payload):
                raise ValueError('execution ID conflict')
            con.execute('INSERT OR IGNORE INTO v2_executions VALUES (?,?,?)', (eid, key, payload))
        order = json.loads(row[2])
        if 'contracts' in order:
            filled_qty = sum(json.loads(p)['qty'] for (p,) in con.execute(
                'SELECT payload FROM v2_executions WHERE intent_key=?', (key,)))
            if filled_qty > order['contracts'] or (status == 'filled' and filled_qty != order['contracts']):
                raise ValueError('executions disagree with intended contract quantity')
        con.execute('UPDATE v2_intents SET status=?,broker_id=? WHERE key=?', (status, broker_id, key))


def pending(path):
    """Include uncertain submissions after restart; do not reset their state."""
    with transaction(path) as con:
        return [dict(key=k, account=a, order=json.loads(p), status=s, broker_id=b)
                for k, a, p, s, b in con.execute(
                    "SELECT * FROM v2_intents WHERE status NOT IN ('filled','cancelled','rejected') ORDER BY rowid")]
