"""Replay only the recorded forward sessions through the frozen D23 broker."""
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp

import pandas as pd

from core.paper_trading.account import INITIAL, OPEN, ROOT, SLIPPAGE_BP, TZ, read_json
from core.quant.contracts import OrderSide
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.research.final_validation import _digest
from core.quant.research.strategy_one_paper import build_daily_inputs, clean, r
from core.quant.research.strategy_one_d23 import strategy_for_d23_variant
from core.quant.research.strategy_one_d48 import build_provider
from core.quant.research.execution_budget import BudgetAuditEngine


def runtime_hashes():
    paths = list((ROOT/'core/quant').rglob('*.py')) + list(Path(__file__).parent.glob('*.py'))
    paths += [ROOT/'config/quant/defaults.json']
    return {str(p.relative_to(ROOT)): r._sha256(p) for p in sorted(paths)}


def replay(bars, ranked, strong, actions):
    spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
    costs = replace(CostModel.load_defaults(), slippage_rate=SLIPPAGE_BP/10000)
    book = CorporateActionBook(actions)
    provider, _ = build_provider((spec, bars, ranked, None, strong, book), 'baseline', costs)
    engine = BudgetAuditEngine(bars, INITIAL, costs, valuation_field='close', corporate_actions=book, cancelled=set())
    rows = {}
    peak, halted = INITIAL, False

    def close_session(day, portfolio, market):
        nonlocal peak, halted
        orders = provider(day, portfolio, market)
        prices = provider.last_prices
        nav = portfolio.equity(prices)
        peak = max(peak, nav)
        halted |= 1-nav/peak >= .25  # original paper-only protection; never blocks exits
        if halted:
            orders = [o for o in orders if o.side == OrderSide.SELL]
        positions = []
        for code, position in sorted(portfolio.positions.items()):
            if position.total_shares <= 0:
                continue
            price = prices[code]
            value = price*position.total_shares
            positions.append(dict(ts_code=code, shares=position.total_shares,
                                  average_cost=position.average_cost, price=price, market_value=value,
                                  unrealized_pnl=value-position.cost_amount,
                                  entry_date=position.last_buy_date, quote_carried=code not in market.close_prices(day,'close')))
        orders_today = [{k: v for k,v in asdict(o).items() if k != 'target_date'} for o in orders]
        remaining = [dict(order_id=a['order_id'], ts_code=a['ts_code'], side='sell',
                          signal_date=a['signal_date'], quantity=a['remaining_quantity'], reason='pending_exit')
                     for a in engine.attempts if a['trade_date'] == day and a['persistent'] and a['remaining_quantity'] > 0]
        rows[day] = clean(dict(positions=positions, cash=portfolio.cash, nav=nav,
                               cash_receivable=portfolio.cash_receivable, market_value=portfolio.market_value(prices),
                               orders=orders_today+remaining, risk_halted=halted, drawdown=1-nav/peak))
        return orders

    r._reset_order_counter()
    result = engine.run(close_session)
    by_order = {o.order_id: o for o in result.orders}
    for row in rows.values():
        row.update(fills=[], decisions=[])
    for fill in result.fills:
        order = by_order[r.original_order_id(fill.order_id)]
        if fill.trade_date <= order.signal_date:
            raise ValueError('fill did not follow its recorded instruction')
        rows[fill.trade_date]['fills'].append(clean(dict(**asdict(fill), signal_date=order.signal_date)))
    for attempt in engine.attempts:
        rows[attempt['trade_date']]['decisions'].append(clean(attempt))
    return rows


def snapshot_and_commit(journal, settings, day, following, frozen, records):
    inputs = journal.folder/'inputs'
    inputs.mkdir(exist_ok=True)
    target = inputs/str(day)
    if not target.exists():
        staging = Path(mkdtemp(prefix='.staging-', dir=inputs))
        build_daily_inputs(settings, day, staging)
        staging.rename(target)
    paths = [inputs/x['payload']['signal_date'] for x in records] + [target]
    bars, ranked, actions, strong, hashes = [], [], [], set(), {}
    for directory in paths:
        manifest = directory/'inputs.json'
        hashes[directory.name] = r._sha256(manifest)
        for name, digest in read_json(manifest)['hashes'].items():
            if r._sha256(directory/name) != digest:
                raise ValueError('daily snapshot hash changed')
        context = read_json(directory/'context.json')
        if context['strong_only']:
            strong.add(datetime.fromisoformat(context['signal_date']).date())
        bars.append(pd.read_parquet(directory/'bars.parquet'))
        ranked.append(pd.read_parquet(directory/'ranked.parquet'))
        actions.append(pd.read_parquet(directory/'actions.parquet'))
    action_frame = pd.concat(actions, ignore_index=True).drop_duplicates(['ts_code','record_date','ex_date'], keep='last')
    ranking = pd.concat(ranked, ignore_index=True)
    rows = replay(pd.concat(bars, ignore_index=True), ranking, strong, action_frame)
    for record in records:
        old = record['payload']
        result = rows[datetime.fromisoformat(old['signal_date']).date()]
        if any(hashes.get(k) != v for k,v in old['input_hashes'].items()) or any(
                _digest(value) != _digest(old[key]) for key,value in result.items()):
            raise ValueError('previously committed simulation changed; account paused')
    if frozen['config']['runtime_hashes'] != runtime_hashes():
        raise ValueError('frozen trading code changed during execution')
    deadline = datetime.combine(following, OPEN, TZ).isoformat()
    if read_json(target/'context.json')['next_open'] != deadline:
        raise ValueError('recording deadline differs from frozen input')
    journal.commit(dict(signal_date=str(day), next_open=deadline, input_hashes=hashes, status='complete',
                        signals=clean(ranking.loc[ranking.trade_date.eq(day)&ranking.entry_hit,
                                                 ['ts_code','rank_score']].to_dict('records')), **rows[day]))
