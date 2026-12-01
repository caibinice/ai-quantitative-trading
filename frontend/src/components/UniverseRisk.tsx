import { useEffect, useRef, useState } from 'react'
import { api, formatNumber, formatPercent } from '../api'
import { tr } from '../i18n'
import { formatBeijingDateTime } from '../dateTime'

export type UniverseMode = 'manual' | 'csi300_previous_month'
interface Preview {
  signal_day: string; report_month: string
  report: { date: string; total_members: number; observed_at: string } | null
  candidates: { symbol: string; member: boolean | null; sector: string | null }[]
}

export function UniverseInput({ mode, setMode, symbols, start, cutoff, busy, applySeed, seeded, prepare }: {
  mode: UniverseMode; setMode: (v: UniverseMode) => void; symbols: string; start: string; cutoff: string; busy: boolean
  applySeed: (symbols: string[]) => void; seeded: boolean
  prepare: () => void
}) {
  const [override, setOverride] = useState('')
  const day = override || start
  const [reading, setReading] = useState(false)
  const [note, setNote] = useState<{ key: string; text: string }>()
  const seedKey = start + '|' + cutoff
  const context = [seedKey, mode, symbols].join('|')
  const active = useRef(context)
  useEffect(() => { active.current = context; return () => { active.current = '' } }, [context])
  async function seed() {
    setReading(true)
    const params = new URLSearchParams({ start_date: start })
    if (cutoff.trim()) params.set('data_as_of', cutoff.trim())
    try {
      const data = await api<{ status: string; signal_day?: string; report_date?: string; members?: { symbol: string }[] }>('/practice/candidate-seed?' + params)
      if (active.current !== context) return
      if (data.status === 'ready' && data.members?.length) {
        applySeed(data.members.map(m => m.symbol))
        setNote({ key: seedKey, text: tr('成分报告日') + ' ' + data.report_date + ' → ' + data.signal_day })
      } else setNote({ key: seedKey, text: tr('起始日历或成分未归档，请先同步当前区间。') })
    } catch (err) { setNote({ key: seedKey, text: (err as Error).message }) }
    finally { setReading(false) }
  }
  const [result, setResult] = useState<{ key: string; value?: Preview; error?: string }>()
  const query = new URLSearchParams({ signal_day: day, symbols: symbols.trim().split(/[,，\s]+/).join(',') })
  if (cutoff.trim()) query.set('data_as_of', cutoff.trim())
  const key = query.toString()
  const current = result?.key === key ? result : undefined
  async function preview() {
    setReading(true)
    try { setResult({ key, value: await api<Preview>('/practice/universe?' + key) }) }
    catch (err) { setResult({ key, error: (err as Error).message }) }
    finally { setReading(false) }
  }
  return <div className="universe-panel">
    <label className="field"><span>{tr('调仓候选范围')}</span><select disabled={busy} value={mode}
      onChange={e => setMode(e.target.value as UniverseMode)}><option value="manual">{tr('仅手工候选池')}</option>
      <option value="csi300_previous_month">{tr('手工候选池 ∩ 沪深300上月末成分')}</option></select></label>
    {mode !== 'manual' && <>
      <p className="practice-note">{tr('按信号日取上个自然月末，不使用当月月底名单。只在上述候选中选股，并非全指数回测。先同步，再预览或运行。')}</p>
      <p className="practice-note">{tr('默认用已归档的修订版还原历史，不代表系统当年已知；要重现一次观察，请填写数据版本截止时间。')}</p>
      <div className="guide-links"><button type="button" className="button" disabled={reading || busy || !start} onClick={prepare}>{tr('仅同步起始成分与日历')}</button>
      <button type="button" className="button" disabled={reading || busy || !start} onClick={seed}>{tr('用起始信号的历史权重前十替换候选')}</button></div>
      {seeded && <p>{tr('已登记起始前十规则；运行前复核日期和名单。替换后请同步新候选的行情。')}</p>}
      {note?.key === seedKey && <p role="status">{note.text}</p>}
      <label className="field"><span>{tr('预览信号日期')}</span><input type="date" value={day} onChange={e => setOverride(e.target.value)} /></label>
      <button type="button" className="button" disabled={reading || !day || !symbols.trim()} onClick={preview}>{tr('预览成分交集')}</button>
      {current?.error && <p role="alert">{current.error}</p>}
      {current?.value && <div role="status">{current.value.report ? <>
        <p>{tr('成分报告日')}：{current.value.report.date} · {current.value.report.total_members} / 300</p>
        <p>{tr('本系统观察到这版的时间')}：{formatBeijingDateTime(current.value.report.observed_at)}</p>
      </> : <p>{current.value.report_month} · {tr('未找到对应版本，不沿用旧月或未来成分。')}</p>}
      <div className="table-scroll"><table><thead><tr>{['股票代码', '成分资格', '申万一级行业'].map(k => <th key={k}>{tr(k)}</th>)}</tr></thead>
        <tbody>{current.value.candidates.map(c => <tr key={c.symbol}><td>{c.symbol}</td><td>{tr(c.member == null ? '未知' : c.member ? '纳入' : '排除')}</td><td>{c.sector || tr('未分类')}</td></tr>)}</tbody></table></div></div>}
    </>}
  </div>
}

export function TurnoverInput({ value, change }: { value?: number | null; change: (v: number | null) => void }) {
  return <label className="field"><span>{tr('单日双边换手上限（%，留空不限）')}</span>
    <input type="number" min="0.01" max="200" step="any" placeholder="—" value={value == null ? '' : Number((value * 100).toFixed(6))}
      onChange={e => change(e.target.value === '' ? null : Number(e.target.value) / 100)} />
    <small>{tr('买卖成交额合计 ÷ 昨收净值。先卖后买共享额度；回撤熔断清仓优先。')}</small></label>
}

export interface RiskRow {
  date: string; gross_turnover?: number | null; gross_traded?: number
  turnover_cap?: number | null; turnover_exempt?: boolean; membership_date?: string | null
  sectors?: { code: string; name: string; weight: number | null; value: number }[]
  sector_source?: { sync: string }
}

export function RiskLedger({ rows }: { rows: RiskRow[] }) {
  const [choice, setChoice] = useState('')
  const row = rows.find(r => r.date === choice) ?? rows.at(-1)
  return <details className="risk-ledger"><summary>{tr('逐日换手与行业暴露')}</summary>
    {!row || row.gross_traded === undefined ? <p>{tr('这笔记录没有冻结风险明细，不用现值倒填。')}</p> : null}
    {rows.length > 0 && <label className="field"><span>{tr('观察账本日期')}</span>
      <select value={row?.date} onChange={e => setChoice(e.target.value)}>{rows.slice().reverse().map(r => <option key={r.date}>{r.date}</option>)}</select></label>}
    {row && row.gross_traded !== undefined && <>
      <p>{tr('双边成交额（元）')}：{formatNumber(row.gross_traded)} · {tr('实际双边换手')}：{formatPercent(row.gross_turnover)} ·
        {' '}{tr('预算上限')}：{row.turnover_cap == null ? tr('不限') : formatPercent(row.turnover_cap)} {row.turnover_exempt && tr('熔断清仓豁免')}</p>
      {row.membership_date && <p>{tr('成分报告日')}：{row.membership_date}</p>}
      {row.sector_source?.sync === 'unavailable' && <p>{tr('行业源本次不可用，持仓保留在未分类项。')}</p>}
      {row.sectors === undefined ? <p>{tr('本次未启用历史行业归因。')}</p> : row.sectors.length === 0 ?
        <p>{tr('本日无股票市值，不显示行业比例。')}</p> :
        <div className="table-scroll"><table><thead><tr>{['申万一级行业', '持仓市值（元）', '占账户净值'].map(k => <th key={k}>{tr(k)}</th>)}</tr></thead>
          <tbody>{row.sectors.map(s => <tr key={s.code}><td>{s.name || tr('未分类')}</td><td>{formatNumber(s.value)}</td><td>{formatPercent(s.weight)}</td></tr>)}</tbody></table></div>}
    </>}
  </details>
}
