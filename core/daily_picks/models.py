"""Contract shared by the scheduled researcher, publisher and dashboard."""
from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Source(StrictModel):
    title: str = Field(min_length=1, max_length=250)
    url: HttpUrl
    published_date: date | None = None


class Candidate(StrictModel):
    ts_code: str = Field(pattern=r'^\d{6}\.(SH|SZ)$')
    name: str = Field(min_length=1, max_length=80)
    asset_type: Literal['stock', 'etf']
    industry: str = Field(default='', max_length=100)
    strategy: str = Field(min_length=1, max_length=200)
    reference_date: date
    reference_close: float = Field(gt=0)
    reference_adj_factor: float | None = Field(default=None, gt=0)
    thesis: str = Field(min_length=1, max_length=2500)
    technical: str = Field(min_length=1, max_length=2500)
    fundamentals: str = Field(min_length=1, max_length=2500)
    news_summary: str = Field(min_length=1, max_length=2500)
    entry_condition: str = Field(min_length=1, max_length=1500)
    invalidation: str = Field(min_length=1, max_length=1500)
    exit_condition: str = Field(min_length=1, max_length=1500)
    risks: list[str] = Field(min_length=1, max_length=15)
    sources: list[Source] = Field(min_length=1, max_length=15)

    @model_validator(mode='after')
    def universe(self):
        code, exchange = self.ts_code.split('.')
        if self.asset_type == 'stock':
            valid = (exchange == 'SH' and code.startswith(('600','601','603','605'))) or (
                exchange == 'SZ' and code.startswith(('000','001','002','003')))
        else:
            valid = (exchange == 'SH' and code.startswith(('50','51','56','58'))) or (
                exchange == 'SZ' and code.startswith(('15','16')))
        if not valid:
            raise ValueError('代码不在主板/境内上市 ETF 观察范围')
        return self


class DailyReport(StrictModel):
    schema_version: Literal[1] = 1
    report_date: date
    market_as_of: date
    generated_at: AwareDatetime
    status: Literal['complete', 'blocked']
    market_summary: str = Field(min_length=1, max_length=3000)
    limitations: list[str] = Field(default_factory=list, max_length=20)
    candidates: list[Candidate] = Field(max_length=3)

    @model_validator(mode='after')
    def consistency(self):
        if self.market_as_of > self.report_date:
            raise ValueError('行情时间晚于报告日期')
        if len({p.ts_code for p in self.candidates}) != len(self.candidates):
            raise ValueError('同一批次不能重复推荐同一代码')
        if self.status == 'blocked' and (self.candidates or not self.limitations):
            raise ValueError('阻塞报告必须说明缺口并保持空推荐')
        for pick in self.candidates:
            if pick.reference_date != self.market_as_of:
                raise ValueError('参考价格必须对应报告注明的行情日')
            if any(s.published_date and s.published_date > self.report_date for s in pick.sources):
                raise ValueError('来源披露日不能晚于报告日期')
        return self
