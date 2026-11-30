"""Local API for the independent long-term investment page."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from core import long_term, long_term_manager, long_term_hstech


router = APIRouter(prefix="/api/long-term", tags=["long-term-investing"])
Money = Annotated[Decimal, Field(ge=0, le=1_000_000_000_000, decimal_places=2)]
PositiveMoney = Annotated[Decimal, Field(gt=0, le=1_000_000_000_000, decimal_places=2)]
Note = Annotated[str, StringConstraints(max_length=240)]
Period = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]
Key = Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, Money]
    reserve: Money = Decimal(0)
    note: Note = ""


class StrategyValuation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    securities: Money
    cash: Money
    available_cash: Money


class AllocationPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: PositiveMoney
    values: dict[str, Money]


class ContributionGuide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["salary", "bonus"]
    amount: PositiveMoney
    arrival: Annotated[date, Field(ge=date(1900, 1, 1), le=date(2100, 12, 31))]
    batch: int = Field(default=1, ge=1, le=3)
    from_cash: bool = False
    values: dict[str, Money] | None = None
    reserved: dict[str, Money] = Field(default_factory=dict)


class Flow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: date
    kind: Literal["salary", "bonus", "other", "withdrawal"]
    amount: PositiveMoney
    period: Period | None = None
    note: Note = ""
    available_for_planning: bool | None = None


class RecordedFill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    flow_id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")] | None = None
    batch: Annotated[int, Field(ge=1, le=3)] | None = None
    asset: str
    date: date
    amount: PositiveMoney


class PnlObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Annotated[Decimal, Field(ge=-1_000_000_000_000, le=1_000_000_000_000, decimal_places=2)]
    label: Annotated[str, StringConstraints(min_length=1, max_length=80)]


class MarketCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price: Annotated[Decimal, Field(gt=0, le=1_000_000)]
    reference: Annotated[Decimal, Field(gt=0, le=1_000_000)]
    source: Annotated[str, StringConstraints(min_length=1, max_length=240)]
    since_trade_date: date | None = None
    sessions_since_trade: Annotated[int, Field(ge=0)] | None = None


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    salary_amount: Money
    salary_day: int = Field(ge=1, le=31)
    bonus_amount: Money
    bonus_month: int = Field(ge=1, le=12)
    bonus_day: int = Field(ge=1, le=31)


class BonusStep(BaseModel):
    complete: bool


class RefreshOptions(BaseModel):
    refresh_valuation: bool = False


class SaleReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: date
    amount: PositiveMoney


def cents(value):
    return int(value*100)


def check_day(day):
    if day < date(1900, 1, 1) or day > long_term.today():
        raise HTTPException(422, "日期需在 1900 年起至今天之间。")


@router.get("")
def get_state():
    state = long_term.state()
    return {**state, "manager": long_term_manager.view(state)}


@router.post("/manager/refresh")
def refresh_manager(body: RefreshOptions | None = None):
    if body and body.refresh_valuation:
        long_term_hstech.refresh()
    long_term_manager.sync()
    return get_state()


@router.post("/manager/valuation/refresh")
def refresh_manager_valuation():
    long_term_hstech.refresh()
    return get_state()


@router.put('/manager/hstech/sales/{key}')
def record_hstech_sale(key: Key, body: SaleReceipt):
    check_day(body.date)
    try:
        long_term_hstech.sale_receipt(key,body.date,cents(body.amount))
    except ValueError as failure:
        raise HTTPException(409,str(failure)) from failure
    return {'ok':True}


@router.put("/manager/fills/{key}")
def record_fill(key: Key, body: RecordedFill):
    check_day(body.date)
    if body.asset not in long_term.ASSETS or (body.flow_id is None) != (body.batch is None):
        raise HTTPException(422, "请核对资产和成交关联的批次。")
    try:
        long_term_manager.write_fill(key, body.flow_id, body.batch, body.asset, body.date, cents(body.amount))
    except ValueError as failure:
        raise HTTPException(422, str(failure)) from failure
    return {"ok": True}


@router.put("/manager/observations/{asset}/{day}")
def record_observation(asset: str, day: date, body: PnlObservation):
    check_day(day)
    if asset not in long_term.ASSETS:
        raise HTTPException(422, "请选择有效的资产类别。")
    long_term_manager.write_observation(asset, day, cents(body.amount), body.label)
    return {"ok": True}


@router.put("/manager/signals/{asset}/{day}")
def record_market_check(asset: str, day: date, body: MarketCheck):
    check_day(day)
    if asset not in long_term_manager.STOCKS | {"us_dividend"}:
        raise HTTPException(422, "该资产无需价格条件记录。")
    if ((body.since_trade_date is None) != (body.sessions_since_trade is None)
            or (body.since_trade_date and body.since_trade_date > day)):
        raise HTTPException(422, "交易日间隔需从已知成交日期开始计算。")
    signal = body.model_dump(mode="json")
    signal.update(price=float(body.price), reference=float(body.reference))
    long_term_manager.write_signal(asset, day, signal)
    return {"ok": True}


@router.put("/strategy-valuations/{day}")
def put_strategy_valuation(day: date, body: StrategyValuation):
    check_day(day)
    if body.available_cash > body.cash:
        raise HTTPException(422, "可用现金不能超过策略一现金合计。")
    long_term.write_strategy_valuation(day, cents(body.securities), cents(body.cash), cents(body.available_cash))
    return {"ok": True}


@router.put("/asset-valuations/{day}")
def put_asset_valuations(day: date, values: dict[str, Money]):
    check_day(day)
    if not values or "strategy" in values or values.keys() - long_term.ASSETS.keys():
        raise HTTPException(422, "请选择有效的资产类别。策略一估值单独记录。")
    long_term.write_asset_valuations(day, {asset: cents(value) for asset, value in values.items()})
    return {"ok": True}


@router.put("/fund-valuations/{day}")
def put_fund_valuation(day: date, values: dict[str, Money]):
    check_day(day)
    if not values or values.keys() - long_term.ASSETS.keys():
        raise HTTPException(422, "请选择有效的基金归属类别。")
    long_term.write_fund_account_valuation(day, {asset:cents(value) for asset,value in values.items()})
    return {"ok": True}


@router.put("/snapshots/{day}")
def put_snapshot(day: date, body: Snapshot):
    check_day(day)
    if not body.values or set(body.values) - long_term.ASSETS.keys():
        raise HTTPException(422, "请选择有效的持仓类别。")
    long_term.write_snapshot(day, {key:cents(value) for key,value in body.values.items()},
                             cents(body.reserve), body.note)
    return {"ok": True}


@router.delete("/snapshots/{day}")
def remove_snapshot(day: date):
    if not long_term.delete_snapshot(day):
        raise HTTPException(404, "找不到这份快照。")
    return {"ok": True}


@router.put("/flows/{key}")
def put_flow(key: Key, body: Flow):
    check_day(body.date)
    if body.available_for_planning and body.kind not in {"salary", "bonus"}:
        raise HTTPException(422, "只有已到账且可用的工资和奖金进入自动计划。")
    try:
        long_term.write_flow(key, body.date, body.kind, cents(body.amount),
                             body.period or body.date.isoformat()[:7], body.note, body.available_for_planning)
    except ValueError as failure:
        raise HTTPException(409, str(failure)) from failure
    return {"ok": True}


@router.delete("/flows/{key}")
def remove_flow(key: Key):
    try:
        if not long_term.delete_flow(key):
            raise HTTPException(404, "找不到这笔记录。")
    except ValueError as failure:
        raise HTTPException(409, str(failure)) from failure
    return {"ok": True}


@router.put("/flows/{key}/batches/{batch}")
def put_bonus_step(key: Key, batch: Annotated[int, Path(ge=1, le=3)], body: BonusStep):
    if not long_term.write_bonus_step(key,batch,body.complete):
        raise HTTPException(404, "找不到对应的奖金记录。")
    return {"ok": True}


@router.put("/settings")
def put_settings(body: Settings):
    long_term.write_settings({key:cents(value) if key.endswith("_amount") else value
                              for key,value in body.model_dump().items()})
    return {"ok": True}


@router.get("/allocation")
def allocation(amount: Annotated[PositiveMoney, Query()]):
    result = long_term.allocation(cents(amount))
    if result is None:
        raise HTTPException(409, "请先记录当前持仓，再试算再平衡。")
    return result


@router.post("/allocation/preview")
def preview_allocation(body: AllocationPreview):
    if not body.values or body.values.keys() - long_term.ASSETS.keys():
        raise HTTPException(422, "请提供有效的试算资产类别。")
    return long_term.allocation_from_values(cents(body.amount), {key: cents(value) for key, value in body.values.items()})


@router.post("/allocation/guide")
def contribution_guide(body: ContributionGuide):
    if body.kind == "salary" and body.batch != 1:
        raise HTTPException(422, "工资按本月一次计划处理。")
    if body.reserved.keys() - (long_term.ASSETS.keys() - {"cash", "other_cn"}):
        raise HTTPException(422, "请选择可预留的目标资产。")
    scenario = body.values is not None
    if scenario:
        if not body.values or body.values.keys() - long_term.ASSETS.keys():
            raise HTTPException(422, "请提供有效的试算资产类别。")
        day, values = None, {key: cents(value) for key, value in body.values.items()}
    else:
        snapshot = long_term.latest_snapshot()
        if snapshot is None:
            raise HTTPException(409, "请先补齐组合快照，或选择按已录入持仓做情景试算。")
        day, values = snapshot
    reserved = {key: cents(value) for key, value in body.reserved.items()}
    try:
        guide = long_term.contribution_guide(values, reserved, cents(body.amount), kind=body.kind,
                                            arrival=body.arrival, batch=body.batch, from_cash=body.from_cash)
    except ValueError as failure:
        raise HTTPException(422, str(failure)) from failure
    return {"date": day, "scenario": scenario, **guide}


@router.get("/research")
def get_research():
    try:
        return {**long_term.research(),'current_hstech':long_term_hstech.research()}
    except FileNotFoundError:
        raise HTTPException(404, "工作区暂时没有已归档的长期策略回测。") from None
