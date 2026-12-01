import { explain } from '../practiceReasons'
import { Link } from 'react-router-dom'
import { formatNumber, formatPercent } from '../api'
import { tr } from '../i18n'

export interface BookAudit {
  as_of: string
  target_status: 'first_freeze' | 'hold' | 'missing_baseline' | 'rebalance'
  signal_date: string | null
  equity_exposure: number | null; drawdown: number | null; risk_stop: boolean
  requested_shares: number; filled_shares: number; fill_ratio: number | null
  shortfall_reasons: Record<string, number>
  positions: Array<{ symbol: string; target: number | null; listed: number; locked: number; gap: number | null }>
}
export interface Observation { booked_closes: number; execution_days: number; review_after: number }

const captions = {
  first_freeze: '首次收盘只冻结下一交易日的信号，没有当日目标可核对。',
  hold: '上一交易日的指令是保持持仓，没有新目标。偏离留空。',
  missing_baseline: '缺少对应日期的冻结信号，跳过目标比较。',
  rebalance: '偏离 = 已上市持仓 + 锁定股份 − 上一交易日冻结的目标。公司行为也会改变股数。',
}

export function PaperAudit({ audit, sample }: { audit: BookAudit | null; sample: Observation }) {
  return <section className="audit-strip" aria-label={tr('前瞻观察与执行偏离')}>
    <div className="observation-head"><div><span className="section-kicker">FORWARD OBSERVATION</span>
      <h3>{tr('已记账的模拟执行日')} <b>{sample.execution_days} / {sample.review_after}</b></h3></div>
      <Link className="lab-inline-link" to="/learn/labs/execution-audit">{tr('练习怎样对账')} →</Link></div>
    <progress aria-label={tr('前瞻观察样本')} max={sample.review_after} value={Math.min(sample.execution_days, sample.review_after)} />
    <p>{tr('收盘记录')} {sample.booked_closes} · {tr('首次冻结不计入执行日。满 60 日只表示可以开始复核，不代表策略通过。')}</p>
    {audit && <>
      <div className="result-metrics audit-metrics">{[
        ['股票市值 / 净值', formatPercent(audit.equity_exposure)],
        ['距历史峰值的回撤', formatPercent(audit.drawdown)],
        ['委托股数成交率', formatPercent(audit.fill_ratio)],
        ['回撤熔断', tr(audit.risk_stop ? '已触发' : '未触发')],
      ].map(([label, value]) => <div key={label}><span>{tr(label)}</span><strong>{value}</strong></div>)}</div>
      <details className="audit-detail" open={audit.target_status === 'rebalance' || undefined}>
        <summary>{tr('当日持仓与冻结目标')} · {audit.as_of}</summary>
        <p>{audit.signal_date && <b>{audit.signal_date} → {audit.as_of} · </b>}{tr(captions[audit.target_status])}</p>
        <div className="table-scroll"><table><thead><tr>{['股票代码', '冻结目标（股）', '已上市持仓', '锁定股份', '偏离（股）'].map(key => <th key={key}>{tr(key)}</th>)}</tr></thead>
          <tbody>{audit.positions.map(row => <tr key={row.symbol}><th>{row.symbol}</th>
            {[row.target, row.listed, row.locked, row.gap].map((value, i) => <td key={i}>{formatNumber(value, 0)}</td>)}</tr>)}</tbody></table></div>
        <p>{tr('实际成交 / 委托（股）')}：{formatNumber(audit.filled_shares)} / {formatNumber(audit.requested_shares)} · {tr('没有委托时，成交率留空。')}</p>
        {Object.entries(audit.shortfall_reasons).map(([reason, count]) => <p key={reason}>{explain(reason)} × {count}</p>)}
      </details>
    </>}
  </section>
}
