"""滚动训练/验证/测试切分（walk-forward 基础）。

按自然年推进：默认 3 年训练、1 年验证、1 年测试，窗口每年向前滚动。
返回的分片按日期划分，保证训练/验证/测试三段互不重叠、时间严格递增，
从而避免用未来数据调参（防前视）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd


@dataclass(frozen=True)
class WalkForwardSplit:
    """一个滚动窗口的三段日期范围。"""

    index: int
    train: pd.DatetimeIndex | pd.Index
    validate: pd.DatetimeIndex | pd.Index
    test: pd.DatetimeIndex | pd.Index

    @property
    def train_start(self) -> date:
        return self.train[0].date() if hasattr(self.train[0], "date") else self.train[0]

    @property
    def test_end(self) -> date:
        return self.test[-1].date() if hasattr(self.test[-1], "date") else self.test[-1]


def split_by_year(
    dates: pd.Series | pd.DatetimeIndex | list[date],
    *,
    train_years: int = 3,
    validate_years: int = 1,
    test_years: int = 1,
) -> list[WalkForwardSplit]:
    """按年份生成滚动切分；每年向前滚动一步，直到测试段越界。

    输入为升序日期序列；日期转为 ``pd.Timestamp`` 后按年份分组。
    """
    index = pd.DatetimeIndex(pd.to_datetime(list(dates), errors="coerce").dropna())
    index = index.sort_values()
    if len(index) == 0:
        return []

    years = index.year.unique().tolist()
    min_year, max_year = years[0], years[-1]
    total_span = train_years + validate_years + test_years

    splits: list[WalkForwardSplit] = []
    for i, start_year in enumerate(range(min_year, max_year - total_span + 2)):
        train_start = start_year
        train_end = start_year + train_years - 1
        validate_start = train_end + 1
        validate_end = validate_start + validate_years - 1
        test_start = validate_end + 1
        test_end = test_start + test_years - 1

        if test_end > max_year:
            break

        train_mask = (index.year >= train_start) & (index.year <= train_end)
        validate_mask = (index.year >= validate_start) & (index.year <= validate_end)
        test_mask = (index.year >= test_start) & (index.year <= test_end)

        splits.append(
            WalkForwardSplit(
                index=i,
                train=index[train_mask],
                validate=index[validate_mask],
                test=index[test_mask],
            )
        )

    return splits
