import React, { useMemo } from 'react';
import { QUANT_FACTORS, ZG_EXIT_RULES } from '../../pages/quant/quantData';

function Slider({ label, value, min, max, step = 1, suffix = '', onChange, hint }) {
  const progress = ((value - min) / (max - min)) * 100;
  return (
    <label className="quant-slider">
      <span><b>{label}</b><output>{value}{suffix}</output></span>
      <input type="range" value={value} min={min} max={max} step={step} onChange={event => onChange(Number(event.target.value))} style={{ '--range-progress': `${progress}%` }} />
      {hint && <small>{hint}</small>}
    </label>
  );
}

function Toggle({ checked, label, description, onChange, color }) {
  return (
    <button type="button" className={`quant-rule-toggle ${checked ? 'is-active' : ''}`} onClick={() => onChange(!checked)}>
      <i style={checked && color ? { background: color } : undefined}>{checked ? '✓' : ''}</i>
      <span><strong>{label}</strong><small>{description}</small></span>
    </button>
  );
}

export default function QuantStrategyBuilder({ draft, onChange, dirty, onReset }) {
  const enabledFactors = useMemo(() => new Set(draft.factors), [draft.factors]);
  const enabledExits = useMemo(() => new Set(draft.exitRules), [draft.exitRules]);
  const weightTotal = draft.factors.reduce((sum, id) => sum + Number(draft.weights[id] || 0), 0);
  const update = (section, key, value) => onChange({ ...draft, [section]: { ...draft[section], [key]: value } });

  const toggleFactor = id => {
    const factors = enabledFactors.has(id) ? draft.factors.filter(item => item !== id) : [...draft.factors, id];
    if (factors.length) {
      const evenWeight = Math.floor(100 / factors.length);
      const weights = { ...draft.weights };
      factors.forEach((factorId, index) => { weights[factorId] = evenWeight + (index === 0 ? 100 - evenWeight * factors.length : 0); });
      onChange({ ...draft, factors, weights });
    }
  };
  const toggleExit = id => {
    const exitRules = enabledExits.has(id) ? draft.exitRules.filter(item => item !== id) : [...draft.exitRules, id];
    onChange({ ...draft, exitRules });
  };

  return (
    <div className="quant-builder">
      <div className="quant-builder-head">
        <div><span>STRATEGY DRAFT</span><strong>策略结构与参数</strong></div>
        <div><span className={dirty ? 'is-draft' : 'is-published'}>{dirty ? '实验草案' : '发布版本'}</span>{dirty && <button type="button" onClick={onReset}>恢复默认</button>}</div>
      </div>

      <details open className="quant-builder-section">
        <summary><span>01</span><div><strong>买入条件</strong><small>选择参与组合的因子和组合方式</small></div></summary>
        <div className="quant-builder-body">
          <div className="quant-rule-grid">
            {QUANT_FACTORS.map(factor => <Toggle key={factor.id} checked={enabledFactors.has(factor.id)} label={factor.name} description={factor.description} color={factor.color} onChange={() => toggleFactor(factor.id)} />)}
          </div>
          <label className="quant-builder-select"><span>条件组合方式</span><select value={draft.combination} onChange={event => onChange({ ...draft, combination: event.target.value })}><option value="score">加权评分达到门槛</option><option value="all">所有已选条件同时满足（AND）</option><option value="any">任一已选条件满足（OR）</option></select></label>
          {draft.combination === 'score' && <div className="quant-slider-grid">
            <Slider label="最低综合分" value={draft.minimumScore} min={40} max={90} suffix=" 分" onChange={value => onChange({ ...draft, minimumScore: value })} hint="低于门槛不生成买入信号" />
            {QUANT_FACTORS.filter(item => enabledFactors.has(item.id)).map(factor => <Slider key={factor.id} label={`${factor.name}权重`} value={draft.weights[factor.id]} min={0} max={100} suffix="%" onChange={value => update('weights', factor.id, value)} />)}
            <p className={`quant-weight-total ${weightTotal === 100 ? 'is-valid' : 'is-invalid'}`}>权重合计 <strong>{weightTotal}%</strong>{weightTotal !== 100 && <span>需调整为 100%</span>}</p>
          </div>}
        </div>
      </details>

      <details className="quant-builder-section">
        <summary><span>02</span><div><strong>买入参数微调</strong><small>只调整大策略允许开放的参数</small></div></summary>
        <div className="quant-builder-body quant-slider-grid">
          {enabledFactors.has('b1') && <><Slider label="B1 · J 值阈值" value={draft.buyParams.b1JThreshold} min={5} max={30} onChange={value => update('buyParams', 'b1JThreshold', value)} /><Slider label="B1 · 倍量阈值" value={draft.buyParams.b1VolumeSpike} min={1} max={4} step={0.1} suffix="×" onChange={value => update('buyParams', 'b1VolumeSpike', value)} /><p className="quant-mandatory-risk"><i>锁定</i>B1 的白线、J 值、黄线位置和近期倍量四项必须全部满足。</p></>}
          {enabledFactors.has('brick') && <Slider label="砖型 · 强度阈值" value={draft.buyParams.brickStrength} min={0.4} max={1.2} step={0.01} onChange={value => update('buyParams', 'brickStrength', value)} />}
          {enabledFactors.has('doubleFive') && <><Slider label="双上五 · 上穿回看" value={draft.buyParams.doubleFiveLookback} min={1} max={10} suffix=" 日" onChange={value => update('buyParams', 'doubleFiveLookback', value)} /><Slider label="双上五 · 量比封顶" value={draft.buyParams.doubleFiveVolumeCap} min={1.2} max={4} step={0.1} suffix="×" onChange={value => update('buyParams', 'doubleFiveVolumeCap', value)} /></>}
        </div>
      </details>

      <details open className="quant-builder-section quant-builder-section--sell">
        <summary><span>03</span><div><strong>卖出条件 · Z 哥体系</strong><small>任一启用信号触发即生成风险退出</small></div></summary>
        <div className="quant-builder-body">
          <div className="quant-rule-grid quant-rule-grid--sell">{ZG_EXIT_RULES.map(rule => <Toggle key={rule.id} checked={enabledExits.has(rule.id)} label={rule.name} description={rule.description} onChange={() => toggleExit(rule.id)} />)}</div>
          <div className="quant-slider-grid">
            <Slider label="S1 大阴线跌幅" value={draft.sellParams.s1Decline} min={2} max={8} step={0.5} suffix="%" onChange={value => update('sellParams', 's1Decline', value)} />
            <Slider label="S1 放量倍数" value={draft.sellParams.s1VolumeRatio} min={1.1} max={3} step={0.1} suffix="×" onChange={value => update('sellParams', 's1VolumeRatio', value)} />
            <Slider label="BBI 破位确认" value={draft.sellParams.bbiBreakDays} min={1} max={3} suffix=" 日" onChange={value => update('sellParams', 'bbiBreakDays', value)} />
            <Slider label="4 日脱离成本涨幅" value={draft.sellParams.failedEscapeRunup} min={1} max={8} step={0.5} suffix="%" onChange={value => update('sellParams', 'failedEscapeRunup', value)} />
          </div>
        </div>
      </details>

      <details className="quant-builder-section">
        <summary><span>04</span><div><strong>风险兜底</strong><small>信号 K 线止损与放飞后动态保护</small></div></summary>
        <div className="quant-builder-body quant-slider-grid">
          <Slider label="信号 K 线止损缓冲" value={draft.risk.signalStopBuffer} min={0} max={3} step={0.5} suffix="%" onChange={value => update('risk', 'signalStopBuffer', value)} />
          <Slider label="放飞管理启动" value={draft.risk.escapeProfit} min={3} max={15} suffix="%" onChange={value => update('risk', 'escapeProfit', value)} />
          <Slider label="未脱离成本最长观察" value={draft.risk.failedEscapeDays} min={2} max={8} suffix=" 日" onChange={value => update('risk', 'failedEscapeDays', value)} />
          <p className="quant-mandatory-risk"><i>锁定</i>进入 ST 区间、退市风险或数据质量阻断时始终触发风险退出，不能通过滑块关闭。</p>
        </div>
      </details>
    </div>
  );
}
