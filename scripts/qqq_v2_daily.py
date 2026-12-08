"""Opt-in daily shadow planner. Never emits executable daily order buckets."""
import copy
import json
import math
import pathlib
import tempfile
import contextlib
import io
from types import SimpleNamespace
from datetime import datetime

from qqq_drawdown_v2 import observe
from qqq_v2_outbox import ACCOUNT, canonical, enqueue_in_transaction, transaction
from qqq_v2_shadow import evaluate, v2_config


def plan(args, db_path, observation):
    if datetime.fromisoformat(observation['timestamp']).date().isoformat() != args.date:
        raise ValueError('observation date must match planning date')
    observe(db_path, **observation)
    # An observation can commit before planning fails. Read unplanned persisted
    # events, not just new_events, so retrying identical input cannot lose a tier.
    with transaction(db_path) as con:
        con.execute('CREATE TABLE IF NOT EXISTS v2_plans (key TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        reserved = 0.0
        for (payload,) in con.execute("SELECT payload FROM v2_intents WHERE status NOT IN ('filled','cancelled','rejected')"):
            order = json.loads(payload)
            if order.get('action') == 'buy_to_open':
                reserved += float(order['total_cost_usd'])
        external_reserved = float(args.reserved_usd or 0)
        if not math.isfinite(external_reserved) or external_reserved < 0:
            raise ValueError('negative external reservation')
        results = []
        events = [json.loads(row[0]) for row in con.execute('SELECT payload FROM events ORDER BY cycle,tier')]
        # Exits are evaluated once per daily input date, independently of entries.
        tasks = [('exit/' + args.date, None)] + [
            (f"entry/{e['cycle']}/{e['tier']}", e) for e in events]
        for key, event in tasks:
            previous = con.execute('SELECT payload FROM v2_plans WHERE key=?', (key,)).fetchone()
            if previous:
                results.append(json.loads(previous[0]))
                continue
            if event and datetime.fromisoformat(event['timestamp']).date().isoformat() != args.date:
                raise ValueError('unplanned old signal requires explicit reconciliation; no stale entry replay')
            local = copy.copy(args)
            local.reserved_usd = external_reserved + reserved
            result = evaluate(local, event)['candidates']
            orders = result.get('buys', []) if event else result.get('sells', [])
            intents = []
            for order in orders:
                order_key = key + '/' + (order.get('rung') if event else order['occ'])
                ref = enqueue_in_transaction(con, order_key, ACCOUNT, order)
                intents.append(dict(key=order_key, ref_id=ref, order=order))
                if event:
                    reserved += float(order['total_cost_usd'])
            summary = dict(key=key, intents=intents, skips=result.get('skips', []),
                           warnings=result.get('warnings', []), halted=result.get('halted', False))
            con.execute('INSERT INTO v2_plans VALUES (?,?)', (key, canonical(summary)))
            results.append(summary)
        return dict(execution_allowed=False, research_only=True, plans=results,
                    reserve_usd=round(reserved, 2), place_now={},
                    note='Shadow queue only; broker adapter and live market-data validation remain required.')


def apply_reconciled(db_path, ledger, config):
    """Replay broker executions into an isolated V2 ledger using atomic ID apply.

    All writers must use --execution-ids. Never mix with the legacy writer.
    A partial sell remains a hard reconciliation stop in the inherited engine.
    """
    from qqq_leap import cmd_apply
    with transaction(db_path) as con:
        rows = con.execute('''SELECT i.account,i.payload,e.execution_id,e.payload
            FROM v2_executions e JOIN v2_intents i ON i.key=e.intent_key
            ORDER BY e.rowid''').fetchall()
        for account, order_json, eid, execution_json in rows:
            if account != ACCOUNT:
                raise ValueError('account mismatch')
            order, execution = json.loads(order_json), json.loads(execution_json)
            day = execution['date']  # actual broker trading date, never today's date
            if order['action'] not in ('buy_to_open', 'sell_to_close'):
                raise ValueError('unexpected order action')
            side = 'buy' if order['action'] == 'buy_to_open' else 'sell'
            fill = dict(execution_id=eid, symbol=order['occ'], side=side,
                        qty=execution['qty'], price=execution['price'], date=day)
            with tempfile.TemporaryDirectory() as folder:
                root = pathlib.Path(folder)
                (root / 'fills.json').write_text(canonical({'fills': [fill]}), encoding='utf-8')
                ctx = {'buys' if side == 'buy' else 'sells': [order]}
                (root / 'context.json').write_text(canonical(ctx), encoding='utf-8')
                config_path = root / 'config.json'
                config_path.write_text(canonical(v2_config(config)), encoding='utf-8')
                args = SimpleNamespace(ledger=ledger, config=str(config_path), date=day,
                    fills=str(root / 'fills.json'), context=str(root / 'context.json'), execution_ids=True)
                with contextlib.redirect_stdout(io.StringIO()):
                    cmd_apply(args)
