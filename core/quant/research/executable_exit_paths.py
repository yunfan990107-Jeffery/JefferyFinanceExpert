"""Fixed-entry counterfactual labels using the production execution engine.

Future prices are outcomes, never inputs to an entry/ranking decision. This
module does not select a strategy or compute a synthetic portfolio CAGR.
"""
from dataclasses import dataclass
from datetime import date
import math
import pandas as pd

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.matrix import closed_episode_rows


@dataclass(frozen=True)
class EntryEpisode:
    episode_id: str
    ts_code: str
    signal_date: date
    entry_date: date
    quantity: int


class FixedEntryPath:
    def __init__(self, entry, bars, horizon, risk):
        self.entry, self.horizon, self.risk = entry, horizon, risk
        self.ordinals = {d:i for i,d in enumerate(sorted(bars.trade_date.unique()))}
        self.entry_ordinal = self.ordinals[entry.entry_date]
        self.pending_shares = None
        self.requests = []
        self.record_holdings = {}

    def __call__(self, day, portfolio, market):
        entry = self.entry
        position = portfolio.positions.get(entry.ts_code)
        self.record_holdings[day] = position.shares if position else 0
        if day == entry.signal_date:
            return [OrderRequest(entry.episode_id + ':buy', entry.ts_code, OrderSide.BUY,
                day, day, entry.quantity, reason='entry')]
        if position is None or position.shares <= 0:
            self.pending_shares = None
            return []
        if position.shares == self.pending_shares or position.locked_shares > 0:
            return []
        self.pending_shares = None
        bar = market.bar(day, entry.ts_code)
        if bar is None:
            return []
        age = self.ordinals[day] - self.entry_ordinal + 1
        reason = None
        # Same precedence and stock-observation clock as the frozen baseline.
        if self.risk and bar.close <= position.average_cost * .93:
            reason = 'stop_loss'
        elif age >= self.horizon:
            reason = 'max_holding'
        elif self.risk and bool(bar.get('is_st_approx', False)):
            reason = 'st_approx'
        if reason is None:
            return []
        self.requests.append(dict(trade_date=day, age=age, reason=reason))
        self.pending_shares = position.shares
        return [OrderRequest(entry.episode_id + f':sell{len(self.requests)}', entry.ts_code,
            OrderSide.SELL, day, day, position.shares, persistent=True, reason=reason)]


def replay_path(entry, bars, calendar, actions, costs, horizon, risk):
    """Run one episode; retain censored labels rather than mark them as losses.

    Caller supplies a frozen calendar including all exchange dates, even dates
    absent from this symbol's bars (important for record/pay/list dates).
    """
    if horizon < 2 or entry.quantity <= 0 or entry.signal_date >= entry.entry_date:
        raise ValueError('invalid fixed-entry path')
    bars = bars.loc[bars.ts_code.eq(entry.ts_code)].sort_values('trade_date')
    calendar = [d for d in calendar if d >= entry.signal_date]
    actions = actions.loc[actions.ts_code.eq(entry.ts_code)].copy() if not actions.empty else actions
    provider = FixedEntryPath(entry, bars, horizon, risk)
    engine = BacktestEngine(bars, 1e9, costs, corporate_actions=CorporateActionBook(actions))
    engine.market.dates = calendar
    result = engine.run(provider)
    buys = [f for f in result.fills if f.side == OrderSide.BUY]
    if len(buys) != 1 or buys[0].trade_date != entry.entry_date or buys[0].quantity != entry.quantity:
        raise ValueError('fixed original buy was not reproduced: ' + entry.episode_id)
    episodes = closed_episode_rows(result.fills, result.corporate_actions)
    position = result.final_portfolio.positions[entry.ts_code]
    owed_dates = []
    # Capture record-date holdings even on dates with no symbol quote. This
    # preserves post-sale dividends that the legacy closed-episode metric drops.
    for action in engine.corporate_actions._actions:
        if provider.record_holdings.get(action.record_date, 0) > 0:
            owed_dates.extend([action.ex_date, action.pay_date, action.list_date])
    actions_pending = bool(owed_dates and max(owed_dates) > calendar[-1])
    complete = bool(episodes and position.total_shares == 0 and not actions_pending
                    and result.final_portfolio.cash_receivable == 0)
    scenario = f"{'risk7' if risk else 'pure'}_h{horizon}"
    label = dict(episode_id=entry.episode_id, ts_code=entry.ts_code,
        signal_date=entry.signal_date.isoformat(), entry_date=entry.entry_date.isoformat(),
        scenario=scenario, horizon=horizon, risk_stop=risk,
        status='complete' if complete else 'censored',
        censor_reason=None if complete else ('unsettled_action' if actions_pending else 'unclosed_position'),
        exit_date=None, maturity_date=None, net_pnl=math.nan, return_pct=math.nan,
        economic_net_pnl=math.nan, economic_return_pct=math.nan,
        quantity_bought=entry.quantity, quantity_sold=sum(f.quantity for f in result.fills if f.side == OrderSide.SELL),
        age_at_request=provider.requests[0]['age'] if provider.requests else None,
        exit_reason=result.fills[-1].reason if len(result.fills)>1 else None,
        open_shares=position.total_shares, cash_receivable=result.final_portfolio.cash_receivable)
    if complete:
        if len(episodes) != 1:
            raise ValueError('single fixed entry produced multiple closed episodes')
        trade = episodes[0]
        cashflow = sum((1 if f.side == OrderSide.SELL else -1)*f.price*f.quantity
            - f.commission-f.stamp_duty-f.transfer_fee for f in result.fills)
        cashflow += sum(a.cash_amount for a in result.corporate_actions)
        final_sale = max(f.trade_date for f in result.fills if f.side == OrderSide.SELL)
        maturity = max([final_sale, *owed_dates])
        label.update(exit_date=trade['exit_date'], maturity_date=maturity.isoformat(),
            net_pnl=trade['net_pnl'], return_pct=trade['return_pct'],
            economic_net_pnl=round(cashflow,2), economic_return_pct=cashflow/(buys[0].price*entry.quantity)*100)
    result.path_requests = provider.requests
    return label, result


def mature_episode_ids(paths, cutoff, required_scenarios):
    """Purge whole episodes, not just unfinished long-horizon rows."""
    required = set(required_scenarios)
    selected = paths.loc[paths.scenario.isin(required)].copy()
    selected['maturity'] = pd.to_datetime(selected.maturity_date)
    result = set()
    for episode_id, group in selected.groupby('episode_id'):
        if (len(group) == len(required) and set(group.scenario) == required
                and group.status.eq('complete').all() and group.maturity.notna().all()
                and group.maturity.max() < pd.Timestamp(cutoff)):
            result.add(episode_id)
    return result
