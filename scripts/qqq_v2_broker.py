"""Translate broker option-order records into V2's execution journal."""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING

from options_overlay import parse_occ
from qqq_v2_outbox import ACCOUNT, reconcile

STATES = {
    'queued': 'open', 'confirmed': 'open', 'pending_cancelled': 'open',
    'partially_filled': 'partial', 'filled': 'filled',
    'rejected': 'rejected', 'cancelled': 'cancelled',
}
DIRECTIONS = {'buy_to_open': ('buy', 'open'), 'sell_to_close': ('sell', 'close')}


def take_profit_intent(occ, position, min_ticks, *, broker_contracts, active_sell_orders):
    """Price a GTC exit from reconciled inventory and instrument tick rules.

    The caller supplies fresh, account-scoped inventory and all working sell
    orders for this contract. An existing sell requires reconciliation before
    another order can be prepared.
    """
    contract = parse_occ(occ)
    if not contract or contract['underlying'] != 'QQQ' or contract['type'] != 'C':
        raise ValueError('expected a QQQ call')
    contracts = quantity(position['contracts'])
    if not contracts or quantity(broker_contracts) != contracts:
        raise ValueError('broker holdings and V2 ledger quantity differ')
    if active_sell_orders:
        raise ValueError('reconcile existing sell before preparing another exit')
    raw_limit = Decimal(str(position['entry_fill_price'])) * Decimal('1.30')
    cutoff = Decimal(str(min_ticks['cutoff_price']))
    below = Decimal(str(min_ticks['below_tick']))
    above = Decimal(str(min_ticks['above_tick']))
    if not all(value.is_finite() and value > 0 for value in (raw_limit, cutoff, below, above)):
        raise ValueError('invalid cost or price increments')
    tick = below if raw_limit < cutoff else above
    limit = (raw_limit / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    if raw_limit < cutoff <= limit:
        limit = (cutoff / above).to_integral_value(rounding=ROUND_CEILING) * above
    return dict(occ=occ, action='sell_to_close', reason='take_profit', contracts=contracts,
                limit_price=format(limit, 'f'), order_type='limit',
                time_in_force='gtc', market_hours='regular_hours')


def quantity(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError('invalid contract quantity') from error
    if not number.is_finite() or number < 0 or number != number.to_integral_value():
        raise ValueError('invalid contract quantity')
    return int(number)


def record_order(db, intent, broker_order, *, account, option_id, ref_id):
    """Persist a scoped, freshly read broker order without inferring missing fills."""
    if account != ACCOUNT or intent['account'] != account:
        raise ValueError('order account mismatch')
    if broker_order.get('ref_id') != ref_id:
        raise ValueError('broker reference mismatch')
    planned = intent['order']
    legs = broker_order.get('legs') or []
    if len(legs) != 1 or broker_order.get('chain_symbol') != 'QQQ':
        raise ValueError('expected a single-leg QQQ order')
    leg = legs[0]
    if (leg.get('option_id') != option_id or leg.get('option_type') != 'call'
            or (leg.get('side'), leg.get('position_effect')) != DIRECTIONS.get(planned['action'])
            or quantity(leg.get('ratio_quantity')) != 1
            or quantity(broker_order['quantity']) != planned['contracts']):
        raise ValueError('broker contract, action or quantity mismatch')
    status = STATES.get(broker_order.get('state'))
    if status is None:
        raise ValueError('broker state requires reconciliation before continuing')
    fills = []
    for fill in leg.get('executions') or []:
        fills.append(dict(execution_id=fill['id'], qty=quantity(fill['quantity']),
                          price=float(fill['price']), date=date.fromisoformat(fill['trade_date']).isoformat()))
    if len({fill['execution_id'] for fill in fills}) != len(fills):
        raise ValueError('broker returned duplicate executions in one response')
    if sum(fill['qty'] for fill in fills) != quantity(broker_order['processed_quantity']):
        raise ValueError('broker execution details do not match filled quantity')
    reconcile(db, intent['key'], account, broker_order['id'], status, fills)
