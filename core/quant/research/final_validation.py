"""Small, fixed-definition helpers for the final Strategy One audit.

These are diagnostics and provenance tools, not production trading rules.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from core.quant.contracts import OrderSide
from core.quant.research.exposure_matched_add import period_metrics


def summarize_curve(curve, low, high):
    return period_metrics(curve, low, high)


def align_exposures(curve, exposures):
    """Only the engine's extra pre-session flat NAV row may lack exposure."""
    dates, edates = pd.DatetimeIndex(curve.trade_date), pd.DatetimeIndex(exposures.trade_date)
    if dates.has_duplicates or edates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('diagnostic calendar mismatch')
    if dates.equals(edates):
        return exposures.copy()
    if len(dates)==len(edates)+1 and dates[1:].equals(edates) and 'market_value' in curve and float(curve.iloc[0].market_value)==0.:
        return pd.concat([pd.DataFrame(dict(trade_date=[dates[0]],exposure=[0.])),
                          exposures[['trade_date','exposure']]],ignore_index=True)
    raise ValueError('diagnostic calendar mismatch')


def benchmark_levels(dates, prices):
    dates=pd.DatetimeIndex(dates)
    prices = prices.copy()
    prices.index = pd.DatetimeIndex(prices.index)
    if prices.index.has_duplicates:
        raise ValueError('duplicate benchmark dates')
    # The synthetic initial NAV date may be a weekend. All actual session
    # prices must exist; only its pre-session index level uses the last close.
    if not dates[1:].isin(prices.index).all():
        raise ValueError('benchmark missing session')
    price = prices.reindex(dates,method='ffill')
    if price.isna().any() or not np.isfinite(price).all() or price.le(0).any():
        raise ValueError('benchmark missing or invalid')
    return price


def index_diagnostic(curve, exposures, prices):
    """Lagged-exposure index diagnostic, not an executable ETF backtest."""
    dates = pd.DatetimeIndex(curve.trade_date)
    exposures = align_exposures(curve,exposures)
    price=benchmark_levels(dates,prices)
    exposure = exposures.exposure.to_numpy(float)
    if not np.isfinite(exposure).all() or (exposure < 0).any() or (exposure > 1+1e-8).any():
        raise ValueError('invalid unlevered exposure')
    returns = price.pct_change(fill_method=None).fillna(0.).to_numpy()
    lagged = np.r_[0., exposure[:-1]]
    return pd.DataFrame(dict(trade_date=dates, equity=1e6*np.cumprod(1+lagged*returns)))


def winner_dependence(trades):
    pnl = pd.to_numeric(trades.net_pnl, errors='raise')
    if not np.isfinite(pnl).all():
        raise ValueError('non-finite trade profit')
    winners = pnl[pnl > 0].sort_values(ascending=False)
    net, positive = float(pnl.sum()), float(winners.sum())
    result = dict(net_pnl=net, positive_pnl=positive, closed_trades=len(pnl),
                  fixed_path_not_replayed_account=True)
    for k in (1, 5, 10):
        value = float(winners.head(k).sum())
        result.update({f'top{k}_pnl': value, f'top{k}_share_net': value/net if net else None,
                       f'top{k}_share_positive': value/positive if positive else None,
                       f'net_pnl_without_top{k}_fixed_path': net-value})
    return result


class SkipEntry:
    """Omit one pre-identified entry; later cash/position paths evolve normally."""
    def __init__(self, provider, code, signal_date):
        self.provider, self.code, self.signal_date = provider, code, signal_date

    def __call__(self, day, portfolio, market):
        return [o for o in self.provider(day, portfolio, market)
                if not (day == self.signal_date and o.ts_code == self.code
                        and o.side == OrderSide.BUY and o.reason == 'entry')]


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _timestamp(value=None):
    result = datetime.fromisoformat(value) if value else datetime.now(timezone.utc)
    if result.tzinfo is None:
        raise ValueError('timezone-aware timestamp required')
    return result


def _exclusive_json(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)


class DailyJournal:
    """Exclusive-create, hash-linked records; local timestamps are not notarised.

    Callers must produce the trading payload from the frozen runner and retain
    the inputs. A hash chain detects ordinary alteration, not a malicious
    operator rewriting the entire journal. No future-performance claim follows.
    """
    def __init__(self, folder):
        self.folder = Path(folder)

    def freeze(self, config, *, now=None):
        if config.get('versions') != ['D23', 'MA5_20']:
            if (self.folder/'freeze.json').exists():
                raise FileExistsError('journal already frozen')
            raise ValueError('only two authorised versions')
        self.folder.mkdir(parents=True, exist_ok=True)
        body = dict(config=config, frozen_at=_timestamp(now).isoformat())
        record = dict(body, sha256=_digest(body))
        _exclusive_json(self.folder/'freeze.json', record)
        return record

    def _read(self):
        frozen = json.loads((self.folder/'freeze.json').read_text(encoding='utf-8'))
        if frozen.get('sha256') != _digest({k:v for k,v in frozen.items() if k != 'sha256'}):
            raise ValueError('freeze hash mismatch')
        previous = frozen['sha256']
        records = []
        for path in sorted((self.folder/'records').glob('*.json')):
            record = json.loads(path.read_text(encoding='utf-8'))
            if record.get('sha256') != _digest({k:v for k,v in record.items() if k != 'sha256'}):
                raise ValueError('record hash mismatch: '+path.name)
            if record['previous_sha256'] != previous:
                raise ValueError('record chain hash mismatch')
            records.append(record)
            previous = record['sha256']
        return frozen, records, previous

    def verify(self):
        frozen, records, previous = self._read()
        return dict(records=len(records), freeze_sha256=frozen['sha256'], head_sha256=previous,
                    prospective_records=sum(x['prospective'] for x in records))

    def append(self, version, payload, *, now=None, backfill=False):
        frozen, records, previous = self._read()
        if version not in frozen['config']['versions']:
            raise ValueError('unauthorised version')
        required = {'signal_date','next_open','input_hashes','signals','orders','fills',
                    'positions','nav','cash','status'}
        if not required.issubset(payload):
            raise ValueError('missing daily payload fields')
        same = [r for r in records if r['version'] == version]
        signal = datetime.fromisoformat(payload['signal_date']).date()
        if any(r['payload']['signal_date'] == payload['signal_date'] for r in same):
            raise FileExistsError('daily record already exists')
        if same and signal <= datetime.fromisoformat(same[-1]['payload']['signal_date']).date():
            raise ValueError('daily dates must increase')
        recorded, freeze_time = _timestamp(now), _timestamp(frozen['frozen_at'])
        deadline = _timestamp(payload['next_open'])
        if recorded < freeze_time:
            raise ValueError('record precedes freeze')
        if not backfill and signal < freeze_time.astimezone(deadline.tzinfo).date():
            raise ValueError('signal precedes freeze')
        if not backfill and (recorded >= deadline or signal > recorded.astimezone(deadline.tzinfo).date()):
            raise ValueError('signal recording deadline missed')
        if deadline.date() <= signal:
            raise ValueError('next open must follow signal day')
        if payload['status'] != 'complete' or not payload['input_hashes']:
            raise ValueError('incomplete data must not become no-signal record')
        if not np.isfinite(payload['nav']) or payload['nav'] <= 0:
            raise ValueError('invalid nav')
        if not np.isfinite(payload['cash']) or payload['cash'] < -1e-8:
            raise ValueError('invalid cash')
        body = dict(version=version, payload=payload, recorded_at=recorded.isoformat(),
                    prospective=not backfill, previous_sha256=previous)
        record = dict(body, sha256=_digest(body))
        target = self.folder/'records'
        target.mkdir(exist_ok=True)
        _exclusive_json(target/f'{len(records)+1:06d}_{version}_{signal}.json', record)
        return record
