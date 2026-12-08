"""Opt-in daily shadow planner. Never emits executable daily order buckets."""
import copy
import json
import math
import pathlib
import tempfile
import contextlib
import io
from types import SimpleNamespace
from datetime import datetime, timezone

from qqq_drawdown_v2 import observe
from qqq_v2_outbox import ACCOUNT, canonical, enqueue_in_transaction, transaction
from qqq_v2_shadow import evaluate, v2_config


def plan(args, db_path, observation):
    timestamp = datetime.fromisoformat(observation['timestamp'])
    if timestamp.date().isoformat() != args.date:
        raise ValueError('observation date must match planning date')
    observe(db_path, **observation)
    # An observation can commit before planning fails. Read unplanned persisted
    # events, not just new_events, so retrying identical input cannot lose a tier.
    with transaction(db_path) as con:
        con.execute('CREATE TABLE IF NOT EXISTS v2_plans (key TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        (state_payload,) = con.execute('SELECT payload FROM state WHERE id=1').fetchone()
        if datetime.fromisoformat(json.loads(state_payload)['timestamp']) != timestamp:
            raise ValueError('a newer observation superseded this planning run')
        reserved = 0.0
        blocked_exits = set()
        for intent_key, payload, status in con.execute('SELECT key,payload,status FROM v2_intents'):
            order = json.loads(payload)
            unresolved = status not in ('filled', 'cancelled', 'rejected')
            if order.get('action') == 'buy_to_open' and unresolved:
                reserved += float(order['total_cost_usd'])
            if order.get('action') == 'sell_to_close' and (
                unresolved or intent_key.startswith(f'exit/{args.date}/')
            ):
                blocked_exits.add(order['occ'])
        external_reserved = float(args.reserved_usd or 0)
        if not math.isfinite(external_reserved) or external_reserved < 0:
            raise ValueError('negative external reservation')
        results = []
        events = [json.loads(row[0]) for row in con.execute('SELECT payload FROM events ORDER BY cycle,tier')]
        # Each observation gets a fresh exit evaluation. Intent identity stays
        # independent of the quote timestamp so a still-open exit cannot repeat.
        exit_snapshot = 'exit_snapshot/' + timestamp.astimezone(timezone.utc).isoformat()
        tasks = [(exit_snapshot, None)] + [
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
            skips = list(result.get('skips', []))
            for order in orders:
                if event:
                    order_key = f"{key}/{order['rung']}"
                else:
                    occ = order['occ']
                    if occ in blocked_exits:
                        skips.append(dict(occ=occ, reason='existing_exit_intent'))
                        continue
                    order_key = f'exit/{args.date}/{occ}'
                    blocked_exits.add(occ)
                ref = enqueue_in_transaction(con, order_key, ACCOUNT, order)
                intents.append(dict(key=order_key, ref_id=ref, order=order))
                if event:
                    reserved += float(order['total_cost_usd'])
            summary = dict(key=key, intents=intents, skips=skips,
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
