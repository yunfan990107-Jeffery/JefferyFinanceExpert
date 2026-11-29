"""One report envelope for all strategy plugins."""
from dataclasses import asdict

from core.quant.analytics.metrics import compute_metrics
from core.quant.analytics.report import build_report
from .storage import clean


def account_report(definition, result, costs, start, end):
    metrics = compute_metrics(result.equity_curve, result.fills,
        decisions=result.decisions, corporate_actions=result.corporate_actions)
    report = build_report(run_id='', strategy_id=definition['id'],
        strategy_hash=definition['definition_hash'], data_version='', engine_version='platform-adapter-v1',
        seed=0, cost_model=costs.to_dict(), metrics=metrics, reject_reasons=result.reject_counts,
        sample_start=str(start), sample_end=str(end))
    report.update(orders=[asdict(x) for x in result.orders], trades=[asdict(x) for x in result.fills],
        corporate_actions=[asdict(x) for x in result.corporate_actions],
        equity_curve=result.equity_curve.rename(columns={'equity':'nav'}).to_dict('records'),
        sample_start=str(start), sample_end=str(end),
        warning='历史回放，非未触碰样本外、非前瞻模拟；账户独立空仓起步。区间结束不强平，仍持仓计入净值。')
    return clean(report)
