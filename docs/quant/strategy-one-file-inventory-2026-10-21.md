# 策略一文件盘点明细

后续已执行前两批清理，当前状态和恢复方式见[清理完成记录](strategy-one-cleanup-completed-2026-10-21.md)。本表仍是清理前统计，不与当前磁盘占用混用。

日期：2026-10-21。只读统计快照；数值为本轮报告生成前的文件逻辑长度。判定与前提以[保留与清理建议](strategy-one-file-retention-audit-2026-10-21.md)为准，本表不是删除脚本。

A＝必须保留；B＝历史证据保留/冷归档；C＝符合前提后可清理；D＝备份与重建验证后才可处理；E＝共享或需单独确认。`tracked` 不等于已推送，`ignored` 不等于已备份。

## 1. 全部 78 个研究目录

路径前缀为 `research/backtests/`。按原目录保留，未进行移动。

| 目录 | 文件 | 逻辑体积 | Git：跟踪/未跟踪/忽略 | 建议 |
|---|---:|---:|---:|---|
| `2026-08-29-p0-next-open-matrix` | 58 | 28.654 MB | 58/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-08-29-ten-year-strategy-matrix` | 58 | 33.538 MB | 58/0/0 | B：失效旧口径，保留失效说明与来源 |
| `2026-08-30-3221-b2-event-study` | 81 | 1.279 GB | 51/0/30 | B：保留研究证据，明细可冷归档 |
| `2026-08-30-full-signal-event-study` | 62 | 1.271 GB | 40/0/22 | B：保留研究证据，明细可冷归档 |
| `2026-09-02-b1v3-double5v2-event-study` | 42 | 328.746 MB | 24/0/18 | B：保留研究证据，明细可冷归档 |
| `2026-09-03-double5-v1-exit-comparison` | 67 | 221.636 MB | 11/0/56 | B：保留研究证据，明细可冷归档 |
| `2026-09-03-entry-signal-forward-return-study` | 58 | 1.055 GB | 10/0/48 | B：保留研究证据，明细可冷归档 |
| `2026-09-05-double5-market-industry-context` | 11 | 1.775 MB | 11/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-09-factor-attribution-d0-d1` | 15 | 2.384 MB | 15/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-15-d2-context-factors` | 12 | 0.163 MB | 12/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-18-d3-signal-quality` | 15 | 0.378 MB | 15/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-18-d4-breadth-neutral-alpha` | 10 | 0.070 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-18-d5-base-signal-attribution` | 10 | 0.209 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-18-d6-factor-census` | 10 | 4.300 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d10-financial-factor-census` | 10 | 6.951 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d11-valuation-factor-census` | 10 | 3.436 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d11b-book-yield-transfer` | 9 | 12.255 MB | 9/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d12a-book-yield-portfolio` | 9 | 0.188 MB | 9/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d12b-forecast-factor-census` | 10 | 0.487 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d13-value-trap-filter-census` | 7 | 3.682 MB | 7/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d13b-cash-value-transfer` | 6 | 11.838 MB | 6/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d13c-cash-value-portfolio` | 6 | 0.200 MB | 6/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d14-cash-breadth-reversal-portfolio` | 17 | 2.298 MB | 17/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d14b-cash-breadth-fixed20-portfolio` | 17 | 0.975 MB | 17/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d14c-cash-breadth-fixed20-stop7` | 17 | 1.060 MB | 17/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d15-cash-value-breadth-rebound` | 20 | 1.262 MB | 20/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d16a-breadth-rebound-5slot` | 8 | 0.184 MB | 8/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d16b-breadth-rebound-3slot` | 8 | 0.176 MB | 8/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d17-breadth-rebound-technical-rank` | 12 | 0.235 MB | 12/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d7-core-reversal-filter` | 9 | 17.643 MB | 9/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d8-factor-transfer-matrix` | 9 | 42.320 MB | 9/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-19-d9-moneyflow-factor-census` | 10 | 6.304 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-20-d18-strategy-one-optimization` | 49 | 2.193 MB | 49/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-20-d19-strategy-one-market-exit` | 28 | 1.626 MB | 28/0/0 | A/B：关键依赖，原路径保留 |
| `2026-09-22-d20-death-cross-cash-buffer` | 16 | 0.708 MB | 16/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-22-d21-double5-ranking` | 19 | 0.927 MB | 19/0/0 | A/B：关键依赖，原路径保留 |
| `2026-09-22-d22-loss-feedback-budget` | 17 | 0.691 MB | 17/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-22-d23-recent-cohort-risk` | 17 | 0.704 MB | 17/0/0 | A/B：关键依赖，原路径保留 |
| `2026-09-23-d24-staged-exit` | 25 | 0.948 MB | 25/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-23-d25-exit-signal-census` | 8 | 0.154 MB | 8/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-23-d26-contextual-exit` | 8 | 0.048 MB | 8/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-23-d27-strategy-robustness` | 8 | 0.082 MB | 8/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-28-strategy-one-selection-ablation` | 10 | 0.683 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-28-strategy-one-selection-attribution` | 31 | 10.304 MB | 31/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-28-strategy-one-unlimited-signals` | 6 | 2.431 MB | 6/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-29-strategy-one-industry-rank` | 8 | 0.460 MB | 8/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-29-strategy-one-split-add` | 10 | 0.695 MB | 10/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-30-strategy-one-forward-shadow` | 3 | 0.002 MB | 3/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-09-30-strategy-one-tail-repair` | 18 | 0.700 MB | 18/0/0 | A/B：关键依赖，原路径保留 |
| `2026-10-01-d28-neutral-rank` | 11 | 0.037 MB | 11/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-01-d29-broad-deep-challenger` | 4 | 0.005 MB | 4/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-04-d30-risk-pressure` | 11 | 0.139 MB | 11/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-09-d31-top3-add-exit` | 127 | 10.727 MB | 127/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-09-d32-broad-mining` | 595 | 56.125 MB | 595/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d33-executable-labels` | 65 | 30.819 MB | 65/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d34-industry-screen` | 37 | 3.355 MB | 37/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d35-holding-state` | 34 | 20.030 MB | 34/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d36-staged-exit` | 46 | 35.894 MB | 46/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d37-entry-aligned-exit` | 92 | 4.610 MB | 92/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d38-legacy-ridge-correction` | 44 | 1.743 MB | 44/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d39-legacy-tree-correction` | 60 | 2.656 MB | 60/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-10-d40-executable-exit-paths` | 15 | 4.160 MB | 15/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-11-d41-conditional-continuation` | 65 | 3.735 MB | 65/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-15-d42-expanded-exits` | 577 | 25.724 MB | 577/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-15-d43-startup-attribution` | 247 | 11.628 MB | 247/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-17-d44-startup-risk-policy` | 111 | 11.889 MB | 111/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-17-d45-signal-reliability` | 14 | 17.004 MB | 14/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-17-d46-budgeted-add` | 224 | 24.968 MB | 224/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-17-d47-exit-authorization` | 27 | 0.560 MB | 27/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-18-d48-execution-budget` | 264 | 27.508 MB | 264/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-18-d49-exposure-matched-add` | 105 | 48.571 MB | 105/0/0 | A/B：关键依赖，原路径保留 |
| `2026-10-18-d50-scaling-catalog` | 384 | 109.226 MB | 384/0/0 | A/B：关键依赖，原路径保留 |
| `2026-10-18-d51-indicator-add` | 275 | 178.770 MB | 275/0/0 | A/B：关键依赖，原路径保留 |
| `2026-10-18-d52-sector-cycle` | 45 | 63.295 MB | 45/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-18-d53-sector-prelaunch` | 31 | 59.950 MB | 31/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-19-d54-double5-sector` | 31 | 51.516 MB | 31/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-19-d55-restart-structure` | 17 | 19.172 MB | 17/0/0 | B：保留研究证据，明细可冷归档 |
| `2026-10-19-d56-final-validation` | 253 | 623.830 MB | 0/253/0 | A：最终封存完整保留 |

## 2. data/quant 各类目录与根部数据库

以下全部被 Git 忽略，不能认为可以从 Git 恢复。

| 路径 | 文件 | 逻辑体积 | 建议 |
|---|---:|---:|---|
| `data/quant/quant.duckdb` | 1 | 3.547 GB | A：原始库/模拟/复现证明保留 |
| `data/quant/_smoke-b1v3-double5v2` | 42 | 8.935 MB | C：旧烟测，停任务后处理 |
| `data/quant/d18-rerun` | 46 | 2.161 MB | C：46文件SHA256完全重复 |
| `data/quant/d18-smoke` | 46 | 0.052 MB | C：旧烟测，停任务后处理 |
| `data/quant/d56-offline-reproduction-final` | 85 | 7.383 MB | A：原始库/模拟/复现证明保留 |
| `data/quant/factor_cache` | 49 | 6.608 GB | D：版本化缓存，先备份和验证重建 |
| `data/quant/paper` | 28 | 3.616 MB | A：原始库/模拟/复现证明保留 |
| `data/quant/research_cache` | 307 | 4.404 GB | A/D：两个输入组保护，其余逐实验处理 |
| `data/quant/runs` | 18 | 1.818 MB | E：逐运行确认 |

## 3. 缓存按因子/研究类型展开

本节是上表的子集，不重复加总。

| 路径 | 文件 | 逻辑体积 | 建议 |
|---|---:|---:|---|
| `data/quant/factor_cache/price_volume_double_up_five_v1.0.0` | 21 | 3.122 GB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/factor-census` | 33 | 2.430 GB | D：冷归档/固定来源后验证重建 |
| `data/quant/factor_cache/price_volume_double_up_five_v2.0.0` | 5 | 1.287 GB | D：冷归档/固定来源后验证重建 |
| `data/quant/factor_cache/zg_b1_v2.0.0` | 8 | 646.857 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/factor_cache/zg_b1_v3.0.1` | 5 | 517.362 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/factor_cache/zg_brick_v1.0.0` | 4 | 501.819 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/d54-double5-sector` | 24 | 402.649 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/core-reversal-filter` | 24 | 354.409 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/factor_cache/zg_b2_v1.0.0` | 2 | 309.126 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/d42-features` | 2 | 291.669 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/attribution` | 35 | 283.470 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/cash-breadth-reversal` | 4 | 227.599 MB | A：有实际输入引用，先保留整组 |
| `data/quant/factor_cache/zg_b1_v1.0.0` | 3 | 203.165 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/d32-broad` | 4 | 116.888 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/signal-quality` | 22 | 107.986 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/breadth-neutral` | 11 | 62.063 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/strategy-one-forward` | 13 | 55.546 MB | A：有实际输入引用，先保留整组 |
| `data/quant/research_cache/d2-context` | 33 | 39.401 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/base-signal-attribution` | 12 | 27.376 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/factor_cache/zg_b1_v3.0.0` | 1 | 19.713 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/d30-risk-pressure` | 1 | 2.489 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/financial-factor-census` | 22 | 0.877 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/moneyflow-factor-census` | 22 | 0.780 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/valuation-factor-census` | 22 | 0.495 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/forecast-factor-census` | 22 | 0.155 MB | D：冷归档/固定来源后验证重建 |
| `data/quant/research_cache/d6-smoke` | 1 | 0.055 MB | D：冷归档/固定来源后验证重建 |

## 4. 平台已完成任务

此处为 `jobs/` 的全部三个子目录，不包含锁文件与截图。任务完整性和链接须一起处理。

| ID | 日期 | 类型 | 逻辑体积 | 建议 |
|---|---|---|---:|---|
| `2ff96a0b92ab4aa7a9fe6e9e0819871e` | 2026-07-31—2026-07-31 | screen / done | 4.640 MB | A/E：保留小型验证样例，用户运行需单独确认 |
| `5afdada7f78f4658b3eec450f93c69bb` | 2026-09-28—2026-09-28 | screen / done | 918.409 MB | C（条件）：UI脚本默认引用，先替换/传入有效任务再归档整job |
| `e8a88a9e6ef745c8bf307be0d0e4844d` | 2026-09-01—2026-09-29 | backtest / done | 5.924 MB | A/E：保留小型验证样例，用户运行需单独确认 |

## 5. 无效尝试明细

以下仅因路径明确表示失效尝试才列入；名称含failed的策略配置不自动属于无效结果。

| 路径 | 文件 | 逻辑体积 | 建议 |
|---|---:|---:|---|
| `research/backtests/2026-10-17-d46-budgeted-add/invalid-pre-exit-latch` | 55 | 6.818 MB | B：留纠错说明，原数据冷归档 |
| `research/backtests/2026-10-18-d48-execution-budget/invalid-numpy-rounding` | 126 | 12.931 MB | B：留纠错说明，原数据冷归档 |
| `research/backtests/2026-10-18-d52-sector-cycle/invalid_attempts` | 17 | 30.352 MB | B：留纠错说明，原数据冷归档 |
| `research/backtests/2026-10-18-d53-sector-prelaunch/invalid_attempts` | 14 | 29.922 MB | B：留纠错说明，原数据冷归档 |
| `research/backtests/2026-10-19-d54-double5-sector/invalid_attempts` | 9 | 18.067 MB | B：留纠错说明，原数据冷归档 |

## 6. 当前不能据此删除的边界

- A/B关键依赖表是已发现引用，不是完整最小依赖闭包；其他B目录未列为可直接删。
- 大JSON与CSV没有做语义等价证明；同名/同大小不代表重复。
- 冻结的203文件路径和112文件静态导入闭包，保存在本轮依赖JSON快照。
- 没有执行备份、压缩、缓存重建、删除或远端Git同步。
