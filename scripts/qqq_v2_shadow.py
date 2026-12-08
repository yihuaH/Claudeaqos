"""Offline integration adapter. Never called by daily.py or a broker executor.

Pass an event returned by qqq_drawdown_v2.observe and original signal arguments.
Results are research candidates, never placed in daily.py's place_now buckets.
"""
import contextlib
import copy
import io
import math
import json
import pathlib
import tempfile

from qqq_drawdown_v2 import positive, research_config
from qqq_leap import cmd_signal


def v2_config(path):
    cfg = research_config(json.loads(pathlib.Path(path).read_text(encoding='utf-8')))
    cfg['exit']['take_profit_mult'] = 1.30
    return cfg


def evaluate(args, event=None):
    for field in ('cash', 'buying_power', 'portfolio_value'):
        value = getattr(args, field, None)
        if value is None or not math.isfinite(float(value)) or float(value) < 0:
            raise ValueError('explicit nonnegative cash, buying power and portfolio value required')
    positive(args.portfolio_value)
    cfg = v2_config(args.config)
    # Enable calculations only inside a temporary offline simulation config.
    cfg['enabled'] = True
    local = copy.copy(args)
    with tempfile.TemporaryDirectory() as tmp:
        local.config = str(pathlib.Path(tmp) / 'config.json')
        local.out = str(pathlib.Path(tmp) / 'candidates.json')
        pathlib.Path(local.config).write_text(json.dumps(cfg), encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_signal(local, entry_override=(bool(event), ['v2_shadow_only']))
        result = json.loads(pathlib.Path(local.out).read_text(encoding='utf-8'))
    return dict(execution_allowed=False, research_only=True, event=event,
                candidates=result, warnings=[
                    'No broker reconciliation, execution idempotency or live authorization is established.',
                    'For multiple tier events reserve earlier candidates before evaluating the next tier.',
                    'Persisted signal events are not fills; no automatic retry or execution queue is implemented.'])
