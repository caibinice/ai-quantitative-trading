import { tr } from './i18n'

const reasons: Record<string, string> = {
  candidate_seed_mismatch: '起始日历、成分版本或权重前十与候选不符，请重新生成候选',
  daily_turnover_budget: '达到单日双边换手预算', missing_prior_month_membership: '缺少信号日上月末的沪深300成分',
  stock_bonus_tax_basis_unverified: '送股的计税面值缺少公告依据',
  rights_halt_conflicts_with_traded_bar: '配股停牌记录与实际行情冲突',
  dividend_tax_policy_period_unsupported: '持有期差别计税仅覆盖 2015-09-08 起的规则',
  incomplete_calendar: '交易日历不完整，请先同步执行数据',
  synthetic_calendar: '检测到合成交易日历',
  fewer_than_20_sessions: '至少需要 20 个交易日才能执行实验',
  fewer_than_60_validation_sessions: '样本少于 60 个交易日，继续积累验证数据',
  incomplete_real_index_benchmark: '真实指数基准覆盖不足',
  invalid_sentiment: '舆情数值不符合规范',
  execution_coverage_below_95pct: '执行行情覆盖不足 95%',
  insufficient_warmup: '信号预热行情不足',
  corporate_action_requires_cash_share_ledger: '复权因子变动没有对应的公司行为记录',
  corporate_action_incomplete: '公司行为缺少可核对的登记、除权、派息或上市日期',
  corporate_action_factor_mismatch: '派息或送转无法解释复权变化，可能涉及其他公司行为',
  corporate_action_conflicting_source: '同一除权日存在冲突的实施记录',
  corporate_action_overlapping_share_entitlements: '送转股份尚未上市，又遇到下一次登记',
  execution_walk_forward_not_requested: '尚未执行滚动样本外验证',
  execution_walk_forward_not_validated: '执行版滚动验证样本不足、未盈利或触发熔断',
  invalid_price_or_factor: '价格或复权因子异常',
  non_raw_or_untrusted_source: '执行价格不是可信的未复权数据',
  invalid_ohlc: '开高低收关系异常', invalid_liquidity: '流动性数据异常',
  ohlc_outside_price_limits: '行情超出权威涨跌停范围',
  missing_price_limits: '缺少权威涨跌停价格',
  no_filled_orders: '没有模拟成交，检查资金、整手门槛和信号',
  stale_final_position_marks: '期末持仓缺少当日行情，估值需人工核验',
  drawdown_circuit_breaker_triggered: '触发最大回撤熔断，下一交易日起尝试清仓',
  double_cost_not_profitable: '双倍成本下未盈利',
  ai_incremental_value_not_demonstrated: 'AI 增量尚未证实：有效历史事件不足或收益未超越无 AI 对照',
  suspended_or_missing_bar: '停牌或行情缺失', open_at_price_limit: '开盘触及买卖方向涨跌停',
  insufficient_liquidity_history: '历史流动性不足', slippage_outside_bar: '滑点价格超出可成交区间',
  cash_lot_or_capacity: '现金、整手或容量约束',
  forward_shadow_validation: '进入前瞻影子验证', revise_hypothesis: '修订研究假设',
  repair_data_first: '先修复数据再研究',
}

export function explain(value: string) {
  const [symbol, code] = value.includes(':') ? value.split(':', 2) : ['', value]
  return `${symbol ? `${symbol} · ` : ''}${tr(reasons[code] ?? code)}`
}
