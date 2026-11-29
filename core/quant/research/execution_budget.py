"""D48 research-only close-time cash reservations and linked broker journal."""
from dataclasses import asdict, replace
import math
from core.quant.contracts import OrderSide
from core.quant.research.startup_risk_policy import RiskPolicyEngine

MODES = ('baseline', 'weight9', 'priority', 'proportional')
BUFFER = .002  # fixed before outcomes; inherited from D46, not optimized here


def reserve(quantity, close, costs):
    if quantity == 0:
        return 0.
    price = costs.fill_price(OrderSide.BUY, float(close))
    return price * quantity * (1 + BUFFER) + costs.costs(OrderSide.BUY, price, quantity).total


class ExecutionBudget:
    """Only shrink the provider's original buys; never price off tomorrow's open."""
    def __init__(self, provider, mode, costs):
        if mode not in MODES:
            raise ValueError('unknown budget mode')
        self.provider, self.mode, self.costs = provider, mode, costs
        self.requests, self.batches, self.exposures, self.source_orders = [], [], [], []
        self.last_prices = {}

    def __call__(self, day, portfolio, market):
        orders = self.provider(day, portfolio, market)
        self.source_orders.extend(asdict(o) for o in orders)
        prices = market.close_prices(day, 'close')
        self.last_prices.update({k: v for k, v in prices.items() if math.isfinite(v) and v > 0})
        value = portfolio.market_value(self.last_prices)
        equity = portfolio.equity(self.last_prices)
        self.exposures.append(dict(trade_date=day, cash=portfolio.cash, market_value=value,
            equity=equity, exposure=value/equity if equity > 0 else 0.))
        buys = [o for o in orders if o.side == OrderSide.BUY]
        if len({o.ts_code for o in buys}) != len(buys) or len({o.order_id for o in orders}) != len(orders):
            raise ValueError('duplicate budget order')
        for o in buys:
            if (o.quantity <= 0 or o.quantity % self.costs.lot_size or o.persistent
                    or o.price_field != 'open' or o.signal_date != day):
                raise ValueError('unsupported buy for close-time budgeting')
            close = prices.get(o.ts_code, float('nan'))
            if not math.isfinite(close) or close <= 0:
                raise ValueError('invalid current close for budget')
        if not buys:
            return orders
        total = sum(reserve(o.quantity, prices[o.ts_code], self.costs) for o in buys)
        available = float(portfolio.cash)
        if available < -1e-6:
            raise ValueError('negative free cash')
        available = max(0., available)
        scale = min(1., available/total) if self.mode == 'proportional' else 1.
        if self.mode == 'proportional':
            def batch_reserve(factor):
                return sum(reserve(int(o.quantity*factor // self.costs.lot_size)*self.costs.lot_size,
                    prices[o.ts_code], self.costs) for o in buys)
            if batch_reserve(scale) > available+1e-9:
                lo, hi = 0., scale
                for _ in range(60):
                    mid = (lo+hi)/2
                    if batch_reserve(mid) <= available+1e-9:
                        lo = mid
                    else:
                        hi = mid
                scale = lo
        rows, output = [], []
        for order in orders:
            if order.side == OrderSide.SELL:
                output.append(order)
                continue
            close = prices[order.ts_code]
            q = order.quantity
            if self.mode == 'proportional':
                q = int(q*scale // self.costs.lot_size)*self.costs.lot_size
            if self.mode == 'priority':
                # Bisection on lots handles rounded fees/minimum commission exactly.
                lo, hi = 0, q//self.costs.lot_size
                while lo < hi:
                    mid = (lo+hi+1)//2
                    if reserve(mid*self.costs.lot_size, close, self.costs) <= available+1e-9:
                        lo = mid
                    else:
                        hi = mid-1
                q = lo*self.costs.lot_size
            debit = reserve(q, close, self.costs)
            row = dict(order_id=order.order_id, ts_code=order.ts_code, signal_date=day,
                original_quantity=order.quantity, quantity=q, close=close, batch_cash=portfolio.cash,
                original_batch_reserve=total, scale=scale, budget_before=available, reserve=debit,
                original_reserve=reserve(order.quantity, close, self.costs), mode=self.mode)
            available -= debit
            row['budget_after'] = available
            rows.append(row)
            if q:
                output.append(order if q == order.quantity else replace(order, quantity=q))
        if self.mode in ('priority', 'proportional') and available < -1e-6:
            raise ValueError('batch budget exceeded')
        self.requests.extend(rows)
        self.batches.append(dict(trade_date=day, cash=portfolio.cash, original_reserve=total,
            final_reserve=sum(row['reserve'] for row in rows), orders=len(buys),
            adjusted=sum(row['quantity'] < row['original_quantity'] for row in rows),
            zero_lot=sum(row['quantity'] == 0 for row in rows)))
        return output


class BudgetAuditEngine(RiskPolicyEngine):
    """Identical broker decisions, recorded with the original order and free cash."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.attempts = []

    def _process_orders(self, orders, day, portfolio, result):
        remaining = []
        for order in orders:
            before, count = portfolio.cash, len(result.decisions)
            pending = super()._process_orders([order], day, portfolio, result)
            remaining.extend(pending)
            if len(result.decisions) != count+1:
                raise ValueError('D48 unexpected cancelled or unlinked decision')
            decision = result.decisions[-1]
            bar = self.market.bar(day, order.ts_code)
            price = float(bar[order.price_field]) if bar is not None else None
            capacity = (int(float(bar.volume_shares)*self.cost_model.max_volume_participation
                // self.cost_model.lot_size)*self.cost_model.lot_size) if bar is not None else 0
            quantity = min(order.quantity, capacity)
            estimated_debit = None
            if order.side == OrderSide.BUY and price is not None:
                fill_price = self.cost_model.fill_price(order.side, price)
                estimated_debit = quantity*fill_price + self.cost_model.costs(order.side, fill_price, quantity).total
            self.attempts.append(dict(order_id=order.order_id, ts_code=order.ts_code, side=order.side.value,
                trade_date=day, signal_date=order.signal_date, quantity=order.quantity,
                executable_capacity_quantity=quantity, reference_price=price, cash_before=before,
                cash_after=portfolio.cash, estimated_debit=estimated_debit,
                status=decision.status.value, reject_reason=decision.reject_reason.value if decision.reject_reason else '',
                filled_quantity=decision.fill.quantity if decision.fill else 0, persistent=order.persistent,
                remaining_quantity=decision.remaining_quantity))
        return remaining
