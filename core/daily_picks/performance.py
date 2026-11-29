"""Exchange-session price observations; never simulates fills or triggers."""
import math
from datetime import datetime, timedelta, timezone

HK = timezone(timedelta(hours=8))


def positive(value):
    return isinstance(value, (float, int)) and math.isfinite(value) and value > 0


def _metrics(curve, field, base_day, base_price, sessions, published_day):
    values = [1.0]
    drawdown = 0.0
    for row in curve:
        if row[field] is not None:
            values.append(1 + row[field])
    peak = 1.0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value/peak)
    by_day = {row['day']: row[field] for row in curve}
    following = [day for day in sessions if day > published_day]
    return dict(baseline_date=base_day, baseline_price=base_price,
                latest_return=curve[-1][field] if curve else None,
                max_drawdown=drawdown if len(values) > 1 else None,
                horizons={str(n): by_day.get(following[n-1]) if len(following) >= n else None
                          for n in (5,10,20)},
                horizon_status={str(n): 'not_due' if len(following)<n else
                                'available' if by_day.get(following[n-1]) is not None else 'missing_data'
                                for n in (5,10,20)})


def calculate_performance(pick, bars, sessions, through=None):
    through = through or datetime.now(HK).date().isoformat()
    published_day = datetime.fromisoformat(pick['published_at']).astimezone(HK).date().isoformat()
    reference_day = pick['reference_date']
    sessions = sorted(set(day for day in sessions if day <= through))
    bars = {b['day']: b for b in bars if b['day'] <= through}
    following = [day for day in sessions if day > published_day]
    next_day = following[0] if following else None
    next_bar = bars.get(next_day, {})
    reference_factor = bars.get(reference_day, {}).get('adj_factor') or pick.get('reference_adj_factor')
    reference_base = (pick['reference_close'] * reference_factor
                      if positive(reference_factor) else None)
    next_factor = next_bar.get('adj_factor')
    next_price = next_bar.get('open')
    next_base = next_price * next_factor if positive(next_factor) and positive(next_price) else None
    warnings = []
    observed_reference = bars.get(reference_day, {}).get('close')
    if positive(observed_reference) and not math.isclose(observed_reference,pick['reference_close'],rel_tol=1e-6,abs_tol=.00051):
        warnings.append('发布参考收盘价与行情源不一致，参考价口径暂停计算')
        reference_base = None
    if not reference_base:
        warnings.append('参考日复权因子缺失，参考价收益暂不可计算')
    if next_day and not next_base:
        warnings.append('下一交易日开盘或复权因子缺失；未用后续交易日替代')
    if not next_day:
        warnings.append('等待下一交易日与交易日历更新')
    # A stale report retains its reference point, but never includes pre-publication gains as a path.
    days = sorted({reference_day, *(d for d in sessions if d >= published_day)}) if reference_day <= through else []
    curve = []
    for day in days:
        bar = bars.get(day, {})
        factor, close = bar.get('adj_factor'), bar.get('close')
        adjusted = close * factor if positive(close) and positive(factor) else None
        reference_return = adjusted/reference_base-1 if adjusted and reference_base else None
        if day == reference_day and reference_base:
            reference_return = 0.0
        next_return = adjusted/next_base-1 if adjusted and next_base and day >= next_day else None
        curve.append(dict(day=day, close=close, reference_return=reference_return, next_open_return=next_return))
    if any(row['reference_return'] is None for row in curve):
        warnings.append('部分交易日缺报价或复权因子，曲线留空；未作前值填充')
    return dict(recommendation_id=pick['id'], ts_code=pick['ts_code'], through=through,
                data_through=max(bars, default=None), published_at=pick['published_at'],
                reference=_metrics(curve, 'reference_return', reference_day, pick['reference_close'], sessions, published_day),
                next_open=_metrics(curve, 'next_open_return', next_day, next_price if next_base else None, sessions, published_day),
                curve=curve, warnings=warnings, trigger_status='未核验触发',
                basis='复权价格观察；不含手续费、滑点，不代表入场条件触发或实际成交')
