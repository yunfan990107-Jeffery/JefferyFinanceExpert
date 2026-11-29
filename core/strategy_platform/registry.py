"""Allowlisted plugins and immutable, content-addressed declarative experiments."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re

from core.quant.strategy.loader import load_strategy, parse_strategy
from core.quant.factors.registry import resolve
from core.quant.errors import QuantError
from core.quant.factors.base import resolve_params
from .storage import digest, read_json

ROOT = Path(__file__).resolve().parents[2]
FREEZE = ROOT / 'research/backtests/2026-10-19-d56-final-validation/paper_freeze.json'
ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,95}$')


def validate_spec(payload):
    try:
        spec = parse_strategy(payload)
    except QuantError as error:
        raise ValueError(str(error)) from error
    if not spec.portfolio or not (spec.exit or spec.exit_profile):
        raise ValueError('策略必须包含仓位和卖出规则')
    if spec.portfolio.max_positions * spec.portfolio.target_weight > 1.0000001:
        raise ValueError('不允许目标仓位超过总资产')
    if any(x != 'next_open' for x in (spec.execution.effective_entry_fill_at, spec.execution.effective_exit_fill_at)):
        raise ValueError('平台仅允许收盘确认、次日开盘成交')
    # Pin otherwise implicit latest factor versions when saving a definition.
    for factor in spec.factors:
        try:
            definition = resolve(factor.name, factor.version)
            factor.version = definition.version
            factor.params = resolve_params(definition,factor.params)
        except QuantError as error:
            raise ValueError(str(error)) from error
    return spec.model_dump(mode='json', by_alias=True, exclude_none=True)


def identify(row):
    result = deepcopy(row)
    result['definition_hash'] = digest(row)
    return result


class StrategyRegistry:
    def __init__(self, root):
        self.root = Path(root)

    def _builtins(self):
        frozen = read_json(FREEZE)['config']
        common = dict(version='d56-v2', plugin='strategy_one', status='frozen_research',
                      capabilities=['screen', 'backtest', 'compare'], spec=None,
                      description='冻结研究候选，未获实盘授权；新回测独立空仓起步，不接续旧账户。',
                      modules=dict(universe='主板、历史近似非ST、无市值门槛',
                                   signal='双上五v1＋公告前可用现金流＋同行业账面收益率前20%',
                                   market='低位宽度修复，或中低位强扩散',
                                   ranking='80%技术分百分位＋20%MA5/MA20负向深度百分位',
                                   portfolio='常规10仓，强扩散日/近期批次亏损限制5仓',
                                   exit='含费用成本收盘亏损7%或持有20交易日，次日开盘退出'),
                      frozen_config=frozen)
        rows = []
        for key, name, mode in [('strategy-one-d23', '策略一 · D23原版', 'D23'),
                                ('strategy-one-ma', '策略一 · MA金叉分批对照', 'MA5_20')]:
            row = dict(common, id=key, name=name, mode=mode)
            if mode == 'MA5_20':
                row['modules'] = dict(common['modules'], portfolio='5%底仓＋符合冻结条件的MA5/20金叉加5%；不重置持有时钟')
            rows.append(identify(row))
        spec = validate_spec(load_strategy(ROOT / 'config/quant/strategies/double_up_five_only_v2.json').model_dump(mode='json', by_alias=True, exclude_none=True))
        rows.append(identify(dict(id='double-five-template', version='2.0.0', name='双上五 · 声明式模板',
            plugin='declarative', status='research_template', capabilities=['screen', 'backtest', 'compare'],
            description='已有双上五v1因子＋标准退出模板；不是完整策略一，尚未证明有效。', spec=spec,
            modules=dict(universe=spec['universe'], signal='已注册因子条件树', market='无额外市场门槛',
                         ranking='entry_score', portfolio='10仓，每只10%', exit=spec['exit_profile']))))
        return {row['id']: row for row in rows}

    def list(self):
        rows = list(self._builtins().values())
        for path in sorted((self.root / 'definitions').glob('experiment-*.json')):
            rows.append(self.get(path.stem))
        return rows

    def get(self, key):
        if not ID.fullmatch(key):
            raise KeyError(key)
        builtin = self._builtins().get(key)
        if builtin:
            return builtin
        path = self.root / 'definitions' / f'{key}.json'
        if not key.startswith('experiment-') or not path.is_file():
            raise KeyError(key)
        row = read_json(path)
        claimed = row.pop('definition_hash', None)
        if digest(row) != claimed or row.get('id') != key:
            raise ValueError('experiment identity mismatch')
        validate_spec(row['spec'])
        return dict(row, definition_hash=claimed)

    def create_experiment(self, parent_id, name, payload):
        parent = self.get(parent_id)
        if parent['plugin'] != 'declarative':
            raise ValueError('冻结策略一必须使用独立插件，不可用声明式草案覆盖')
        name = name.strip()
        if not 1 <= len(name) <= 80:
            raise ValueError('实验名称长度必须为1至80')
        spec = validate_spec(payload)
        content = dict(parent_id=parent_id, parent_hash=parent['definition_hash'], name=name, spec=spec)
        key = 'experiment-' + digest(content)[:24]
        row = identify(dict(content, id=key, version='1.0.0', plugin='declarative', status='experiment',
                            capabilities=['screen', 'backtest', 'compare'],
                            description='未验证实验；不覆盖父版本。', modules=dict(parent['modules'],
                                signal='实验条件树，详情以spec为准', ranking=spec.get('ranking'),
                                portfolio=spec['portfolio'], exit=spec.get('exit_profile') or spec.get('exit'))))
        path = self.root / 'definitions' / f'{key}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open('x', encoding='utf-8') as stream:
                json.dump(row, stream, ensure_ascii=False, indent=2)
        except FileExistsError:
            if self.get(key) != row:
                raise ValueError('immutable experiment conflict')
        return row
