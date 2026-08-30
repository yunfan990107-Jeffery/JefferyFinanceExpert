# 买入与卖出策略目录

## 买入规则

- B1 v2：原严格四项全部满足，且信号日为实体不超过 3% 的缩量小阳线，此前 10 个交易日没有 S1 放量大阴线。
- 砖型图：绿转红、收盘在黄线上、砖型强度大于 0.67，三项全部满足。
- 双上五：近 5 日发生过向上突破 MA5、当前收盘在 MA5 上、当前成交量大于 5 日均量，三项全部满足。
- 组合策略：各主项必须在同一个交易日同时成立。
- 成交：信号日收盘确认，下一交易日以真实开盘价尝试成交；涨停锁死不假设成交。

## 标准卖出 v2

- 任意条件清仓：信号 K 线止损、黄线破位、盈利回落成本线、滴滴止损、第 4 日最大涨幅仍小于 3%、S2、放飞后连续两日跌破 BBI。
- S1：大阴线且成交量大于前 5 日均量 1.5 倍，强制卖出 50%。
- 放飞：最大浮盈达到 5% 后，连续两根涨幅不低于 3% 的阳线触发卖出 50%，剩余仓位进入 BBI 管理。

## 砖型图超短卖出 v2

- 硬止损规则继续有效。信号次日收绿，或次日仍红但之后首次红转绿，全部卖出。

## 11 组实验

- b1__standard：zg.b1.v2；zg_standard_v2
- brick__standard：zg.brick.v1；zg_standard_v2
- brick__ultrashort：zg.brick.v1；zg_brick_ultrashort_v2
- double5__standard：price_volume.double_up_five.v1；zg_standard_v2
- b1_brick__standard：zg.b1.v2 + zg.brick.v1；zg_standard_v2
- b1_brick__ultrashort：zg.b1.v2 + zg.brick.v1；zg_brick_ultrashort_v2
- b1_double5__standard：zg.b1.v2 + price_volume.double_up_five.v1；zg_standard_v2
- brick_double5__standard：zg.brick.v1 + price_volume.double_up_five.v1；zg_standard_v2
- brick_double5__ultrashort：zg.brick.v1 + price_volume.double_up_five.v1；zg_brick_ultrashort_v2
- b1_brick_double5__standard：zg.b1.v2 + zg.brick.v1 + price_volume.double_up_five.v1；zg_standard_v2
- b1_brick_double5__ultrashort：zg.b1.v2 + zg.brick.v1 + price_volume.double_up_five.v1；zg_brick_ultrashort_v2
