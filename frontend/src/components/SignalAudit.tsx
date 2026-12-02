import { useState } from 'react'
import { formatNumber, formatPercent } from '../api'
import { tr } from '../i18n'

const reasons: Record<string, string> = {
  outside_index: '不在当期成分',
  missing_signal_bar: '缺少信号日行情',
  missing_momentum_history: '动量历史不足',
  below_momentum_floor: '未过动量门槛',
  below_sentiment_floor: '未过舆情门槛',
  outside_top_n: '排名未入选',
  selected: '入选',
}

export interface SignalDecision {
  signal_date: string | null; execution_date: string; membership_date: string | null
  mode: 'hold' | 'risk_stop' | 'rebalance'
  with_ai: string[]; neutral: string[]; without_ai: string[]
  candidates: Array<{ symbol: string; momentum: number | null; sentiment: number | null
    model_events: number; reason: string; target_shares?: number }>
}

export interface SignalImpact {
  rebalance_days: number; days_with_model_input: number; days_with_selection_change: number
  days_scores_changed_selection: number; days_with_order_only_change: number; days_empty_with_ai: number
}

export function SignalDecisionTable({ day }: { day: SignalDecision }) {
  return <div className="signal-decision">
    <p><b>{day.signal_date ?? '—'} → {day.execution_date}</b>{day.membership_date && <> · {tr('成分报告日')} {day.membership_date}</>}</p>
    {day.mode === 'hold' ? <p>{tr('未到调仓日，延续持仓，当天不重新选股。')}</p>
      : day.mode === 'risk_stop' ? <p>{tr('回撤熔断优先，策略停止选股。')}</p>
      : <>
        <dl className="signal-picks">
          {([
            ['实际评分', day.with_ai],
            ['评分置零，保留舆情门槛', day.neutral],
            ['完全移除舆情模块', day.without_ai],
          ] as const).map(([label, list]) => <div key={label}><dt>{tr(label)}</dt>
            <dd>{list.length ? list.join(' · ') : tr('无入选')}</dd></div>)}
        </dl>
        <p className="practice-note">{tr('两组对照只比较同一信号时点的入选名单，不等于各自账户的成交或收益。')}</p>
        <div className="table-scroll"><table>
          <thead><tr>{['股票代码', '动量', '舆情评分', '有效评分条数', '筛选结果', '目标（股）'].map(key => <th scope="col" key={key}>{tr(key)}</th>)}</tr></thead>
          <tbody>{day.candidates.map(r => <tr key={r.symbol}>
            <th scope="row">{r.symbol}</th><td>{formatPercent(r.momentum)}</td><td>{formatNumber(r.sentiment, 4)}</td>
            <td>{r.sentiment == null ? '—' : r.model_events}</td><td>{tr(reasons[r.reason] ?? r.reason)}</td>
            <td>{formatNumber(r.target_shares, 0)}</td>
          </tr>)}</tbody>
        </table></div>
      </>}
  </div>
}

export function SignalAudit({ days, impact }: { days?: SignalDecision[]; impact?: SignalImpact }) {
  const [choice, setChoice] = useState('')
  const day = days?.find(row => row.execution_date === choice) ?? days?.at(-1)
  return <details className="signal-audit">
    <summary>{tr('调仓决策与 AI 对照')}</summary>
    {!impact || !days ? <p>{tr('此实验未保存逐次决策。重跑可生成明细，旧记录保持原样。')}</p> : <>
      <div className="result-metrics">
        {([
          ['调仓决策日', impact.rebalance_days],
          ['有有效模型评分', impact.days_with_model_input],
          ['评分改变入选名单', impact.days_scores_changed_selection],
          ['移除舆情模块后名单变化', impact.days_with_selection_change],
          ['仅排序变化（去舆情对照）', impact.days_with_order_only_change],
          ['实际无入选', impact.days_empty_with_ai],
        ] as const).map(([label, count]) => <div key={label}><span>{tr(label)}</span><strong>{count}</strong></div>)}
      </div>
      <p className="practice-note">{tr('有评分不等于改变决策，改变名单也不等于改善收益。熔断清仓和非调仓日不计入这里。')}</p>
      {day && <>
        <label className="field"><span>{tr('查看调仓执行日')}</span><select value={day.execution_date}
          onChange={e => setChoice(e.target.value)}>{days.slice().reverse().map(r =>
            <option key={r.execution_date} value={r.execution_date}>{r.execution_date}</option>)}</select></label>
        <SignalDecisionTable day={day} />
      </>}
    </>}
  </details>
}
