"""Canonical, user-confirmed long-term allocations and execution rules."""
from copy import deepcopy
from datetime import date
from functools import lru_cache
import json
from pathlib import Path


POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "long_term_policy.json"
FREQUENCIES = {
    "monthly": "月投", "weekly": "周投", "conditional": "条件买入",
    "signal": "策略信号", "cash": "保留现金", "paused": "暂停追加",
}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def load_policy(path=POLICY_PATH):
    policy = json.loads(Path(path).read_text(encoding="utf-8"))
    rules = policy["asset_rules"]
    if any(type(rule["target"]) is not int or rule["target"] < 0 for rule in rules.values()):
        raise ValueError("资产目标必须使用非负整数百分比。")
    if sum(rule["target"] for rule in rules.values()) != 100:
        raise ValueError("长期目标合计必须为 100%。")
    for rule in rules.values():
        if rule["frequency"] not in FREQUENCIES:
            raise ValueError("无法识别策略执行频率。")
        if rule["frequency"] == "weekly" and not 0 <= rule.get("weekday", -1) <= 6:
            raise ValueError("周投必须指定有效的执行星期。")
    for key in ("configuration_effective_on", "rules_revised_on", "confirmed_on",
                "bank_confirmed_on", "gold_confirmed_on", "hstech_confirmed_on"):
        date.fromisoformat(policy[key])
    for offsets in policy["contribution_release_months"].values():
        if not offsets or offsets[0] != 0 or offsets != sorted(set(offsets)):
            raise ValueError("入金释放月份必须从到账月开始并严格递增。")
    return policy


@lru_cache(maxsize=1)
def current_policy():
    return load_policy()


def asset_rule(asset):
    return current_policy()["asset_rules"][asset]


def plan_rules(assets):
    policy = current_policy()
    rules = policy["asset_rules"]
    return dict(policy_version=policy["version"], policy_source="confirmed",
                execution_rules={asset: deepcopy(rules[asset]) for asset in assets})


def api_policy():
    policy = current_policy()
    rules = policy["asset_rules"]
    gold, hstech = rules["gold"], rules["hstech"]
    return {
        **deepcopy(policy),
        "effective": policy["configuration_effective_on"],
        "cash_target": rules["cash"]["target"], "hstech_target": hstech["target"],
        "entry_pe": hstech["entry_pe"], "exit_pe": hstech["exit_pe"],
        "funding_source": hstech["funding_source"], "hard_cap": hstech["hard_cap"],
        "gold_frequency": gold["frequency"], "gold_weekday": gold.get("weekday"),
        "hstech_frequency": hstech["frequency"], "hstech_weekday": hstech.get("weekday"),
    }


def render_version(policy=None):
    policy = policy or current_policy()
    return (f'正式规则版本 `{policy["version"]}`。配置生效日 {policy["configuration_effective_on"]}，'
            f'本版规则修订日 {policy["rules_revised_on"]}，用户确认日 {policy["confirmed_on"]}。')


def render_rules_table(policy=None):
    policy = policy or current_policy()
    rules = policy["asset_rules"]
    schd, hstech = rules["us_dividend"], rules["hstech"]
    bonus = policy["contribution_release_months"]["bonus"]
    release_days = '、'.join('到账日' if month == 0 else f'{month} 个月后' for month in bonus)
    descriptions = {
        "nasdaq": f"工资按到账预算执行，奖金在{release_days}分 {len(bonus)} 批释放",
        "sp500": "工资与奖金沿用同一释放日程，海外个股计入既有预算",
        "us_dividend": (f'人民币复权价不高于 {schd["lookback_days"]} 日均线，'
                        f'每笔预算等待满 {schd["max_wait_months"]} 个月后复核'),
        "strategy": "按 D23 信号执行，既有股票和主动基金按归组列示",
        "gold": "按目标缺口分配，奖金分批释放后再安排买入，休市顺延",
        "cash": "组合缓冲，已归入专项资金池的现金单独核算",
        "hstech": (f'PE ≤ {hstech["entry_pe"]} 时买入，PE ≥ {hstech["exit_pe"]} 时清仓，'
                   '资金池包括证券及专属待买和回款现金'),
    }
    for key in ("yangtze", policy["bank_asset"]):
        rule = rules[key]
        fractions = ' / '.join(f'{portion}%' for portion in rule["tranche_percentages"])
        descriptions[key] = (f'达到复核后的单基线，按 {fractions} 分批，'
                             f'相邻两批至少间隔 {rule["min_trade_sessions"]} 个该标的交易日，复核整手与费用')
    lines = ["| 类别 | 长期目标 | 执行频率 | 投资方式 |", "|---|---:|---|---|"]
    for key, rule in rules.items():
        if key == "other_cn":
            continue
        frequency = FREQUENCIES[rule["frequency"]]
        if rule["frequency"] == "weekly":
            frequency += f'（{WEEKDAYS[rule["weekday"]]}）'
        lines.append(f'| {rule["label"]} | {rule["target"]}% | {frequency} | {descriptions[key]} |')
    lines.append(f'| 合计 | {sum(rule["target"] for rule in rules.values())}% |  | 无融资或额外名义敞口 |')
    return "\n".join(lines)


def validate_strategy_document(path):
    text = Path(path).read_text(encoding="utf-8")
    if render_version() not in text or render_rules_table() not in text:
        raise ValueError("策略文档的版本或规则表与正式配置不一致。")
