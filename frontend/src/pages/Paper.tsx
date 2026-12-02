import { RiskLedger, TurnoverInput, type RiskRow } from '../components/UniverseRisk'
import { SignalDecisionTable, type SignalDecision } from '../components/SignalAudit'
import { useEffect, useState } from 'react'
import ReactECharts from '../components/Chart'
import { api, formatNumber } from '../api'
import { PageHeader } from '../components/PageHeader'
import { formatBeijingDateTime } from '../dateTime'
import { PaperAudit, type BookAudit, type Observation } from '../components/PaperAudit'
import { chartPalette, useTheme } from '../theme-context'
import { tr } from '../i18n'
import type { ResearchTask } from '../types'

interface Portfolio {
  id: number; name: string; active: boolean; start_date: string
  config: { symbols: string[]; parameters: { initial_capital: number } }
}
interface SessionRow {
  date: string; frozen_at: string; benchmark_equity: number
  signal: { rebalance: boolean; execution_date: string; targets: Record<string, number>; input_hash: string
    decision_audit?: SignalDecision }
  ledger: Partial<RiskRow> & { cash: number; equity: number; positions: Record<string, number> }
  orders: Array<{ filled: number }>
  corporate_actions: Array<Record<string, unknown>>
}
interface Detail extends Portfolio {
  observation: Observation; audit: BookAudit | null
  sessions: SessionRow[]
  last_task?: { id: number; status: string; error: string; outcome?: string }
}
interface Comparison {
  status: string; observed_sessions?: number; paper_ending_equity?: number
  restated_ending_equity?: number; paper_filled?: number; restated_filled?: number
  problems?: string[]
  curve?: Array<{ date: string; paper: number; restated: number }>
}

export function Paper() {
  const chart = chartPalette(useTheme().theme)
  const [listed, setListed] = useState(false)
  const [items, setItems] = useState<Portfolio[]>([])
  const [id, setId] = useState(0)
  const [detail, setDetail] = useState<Detail>()
  const [comparison, setComparison] = useState<Comparison>()
  const [revision, setRevision] = useState(0)
  const [taskId, setTaskId] = useState(0)
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  const [name, setName] = useState('')
  const [symbols, setSymbols] = useState('000001, 002594, 600519')
  const [cap, setCap] = useState<number | null>(null)
  const [capital, setCapital] = useState(100000)

  useEffect(() => {
    api<Portfolio[]>('/paper').then((rows) => { setItems(rows); setId(rows[0]?.id ?? 0); setListed(true) })
      .catch((error: Error) => setFeedback(error.message))
  }, [])

  useEffect(() => {
    if (!id) return
    const controller = new AbortController()
    api<Detail>(`/paper/${id}`, { signal: controller.signal }).then(setDetail).catch((error: Error) => {
      if (!controller.signal.aborted) setFeedback(error.message)
    })
    return () => controller.abort()
  }, [id, revision])

  useEffect(() => {
    if (!taskId) return
    const controller = new AbortController()
    const timer = window.setInterval(() => {
      api<ResearchTask>(`/tasks/${taskId}`, { signal: controller.signal }).then((item) => {
        if (item.status === 'failed' || item.status === 'cancelled') {
          setFeedback(item.error || tr('任务已取消')); setTaskId(0)
        } else if (item.status === 'success') {
          setFeedback(tr(String(item.result.status ?? '已完成'))); setTaskId(0)
          if (Number(item.result.portfolio_id) === id) {
            setComparison(undefined)
            setRevision(v => v + 1)
          }
        }
      }).catch((error: Error) => { if (!controller.signal.aborted) setFeedback(error.message) })
    }, 2500)
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [taskId, id])

  async function create() {
    setBusy(true); setFeedback('')
    try {
      const result = await api<Portfolio>('/paper', { method: 'POST', body: JSON.stringify({
        name: name.trim() || tr('A 股动量与舆情纸面组合'), symbols: symbols.split(/[\s,，]+/).filter(Boolean),
        parameters: { initial_capital: capital },
        ...(cap !== null ? { execution: { daily_turnover_cap: cap, dividend_tax_mode: 'cn_individual_fifo' } } : {}),
      }) })
      setItems((rows) => [result, ...rows]); setId(result.id); setComparison(undefined)
    } catch (error) { setFeedback((error as Error).message) }
    finally { setBusy(false) }
  }

  async function action(path: 'run' | 'stop' | 'comparison') {
    setBusy(true); setFeedback('')
    try {
      if (path === 'comparison') setComparison(await api<Comparison>(`/paper/${id}/comparison`))
      else if (path === 'run') {
        const task = await api<ResearchTask>(`/paper/${id}/run`, { method: 'POST' })
        setTaskId(task.id); setFeedback(`#${task.id} · ${tr('排队中')}`)
      } else {
        const result = await api<Portfolio>(`/paper/${id}/stop`, { method: 'POST' })
        setItems((rows) => rows.map((item) => item.id === id ? result : item))
        setDetail((item) => item ? { ...item, active: false } : undefined)
      }
    } catch (error) { setFeedback((error as Error).message) }
    finally { setBusy(false) }
  }

  const selected = detail?.id === id ? detail : undefined
  const sessions = selected?.sessions ?? []
  const latest = sessions.at(-1)
  return <div className="practice-workspace">
    <PageHeader eyebrow="FORWARD PAPER TRACKING" title={tr('纸面组合')}
      description={tr('收盘后冻结信号，下一交易日按开盘模型记账。漏冻结不补造信号；不接券商，不产生真实订单。')} />
    {feedback && <p className="inline-alert" role="status">{feedback}</p>}
    <div className="panel portfolio-picker">
      <label className="field"><span>{tr('组合记录')}</span><select value={id} disabled={busy || !items.length}
        onChange={e => { setId(Number(e.target.value)); setFeedback(''); setComparison(undefined) }}>
        {!items.length && <option value={0}>{tr(listed ? '暂无纸面组合' : '正在读取组合')}</option>}
        {items.map(item => <option key={item.id} value={item.id}>#{item.id} · {item.name} · {tr(item.active ? '跟踪中' : '已停止')}</option>)}
      </select></label>
    </div>
    {selected && <section className="panel practice-result">
      <div className="panel-head"><div><h2>{selected.name}</h2><p>{selected.config.symbols.join(' · ')}</p></div></div>
      {selected.last_task?.error && <p className="inline-alert" role="status">{selected.last_task.error}</p>}
      <PaperAudit sample={selected.observation} audit={selected.audit} />
      <RiskLedger rows={sessions.map(s => ({ ...s.ledger, date: s.date }))} />
      <div className="practice-coverage">
        <button className="button secondary" disabled={busy || !!taskId || !selected.active} onClick={() => action('run')}>{tr('排队执行日终任务')}</button>
        <button className="button secondary" disabled={busy} onClick={() => action('comparison')}>{tr('与修订后历史仿真对照')}</button>
        <button className="button secondary" disabled={busy || !selected.active} onClick={() => { if (window.confirm(tr('停止后将不再冻结新信号，已有账本保留。确定停止？'))) void action('stop') }}>{tr('停止后续跟踪')}</button>
      </div>
      {!latest ? <p>{tr('等待首个收盘信号。已有历史行情不会补造纸面业绩。')}</p> : <>
        <div className="result-metrics">{([
          ['期末净值', formatNumber(latest.ledger.equity)], ['期末现金', formatNumber(latest.ledger.cash)],
          ['下次模拟执行日', latest.signal.execution_date], ['最近冻结时间', formatBeijingDateTime(latest.frozen_at)],
        ]).map(([label, value]) => <div key={label}><span>{tr(label)}</span><strong>{value}</strong></div>)}</div>
        <details className="signal-audit"><summary>{tr('下一交易日的冻结依据')}</summary>
          {latest.signal.decision_audit ? <SignalDecisionTable day={latest.signal.decision_audit} /> :
            <p>{tr('这次冻结没有保存决策明细；不会用后来数据补填。')}</p>}
        </details>
        <ReactECharts option={{
          textStyle: { color: chart.text }, tooltip: { trigger: 'axis' }, legend: { bottom: 0, textStyle: { color: chart.text } }, grid: { left: 76, bottom: 52, right: 18 },
          xAxis: { type: 'category', data: sessions.map((row) => row.date) },
          yAxis: { type: 'value', scale: true, splitLine: { lineStyle: { color: chart.split } } },
          series: [
            { type: 'line', name: tr('纸面净值'), data: sessions.map((row) => row.ledger.equity) },
            { type: 'line', name: tr('指数基准'), data: sessions.map((row) => row.benchmark_equity) },
          ],
        }} style={{ height: 280 }} />
        <div className="table-scroll"><table><thead><tr>{['日期', '期末净值', '模拟成交单', '下次模拟执行日', '冻结信号'].map((label) => <th key={label}>{tr(label)}</th>)}</tr></thead>
          <tbody>{sessions.slice().reverse().map((row) => <tr key={row.date}><td>{row.date}</td>
            <td>{formatNumber(row.ledger.equity)}</td><td>{row.orders.filter((order) => order.filled > 0).length}</td>
            <td>{row.signal.execution_date}</td><td><details><summary>{tr(row.signal.rebalance ? '调仓目标' : '保持持仓')}</summary>
              {row.signal.decision_audit && row !== latest && <SignalDecisionTable day={row.signal.decision_audit} />}
              <pre>{JSON.stringify({ targets: row.signal.targets, hash: row.signal.input_hash, orders: row.orders, corporate_actions: row.corporate_actions }, null, 2)}</pre></details></td></tr>)}</tbody></table></div>
      </>}
      {comparison && <div><h3>{tr('修订后历史仿真对照')}</h3>
        {comparison.status === 'completed'
          ? <p>{tr('纸面净值')} {formatNumber(comparison.paper_ending_equity)} · {tr('历史重算净值')} {formatNumber(comparison.restated_ending_equity)} · {tr('成交单数（纸面 / 重算）')} {comparison.paper_filled} / {comparison.restated_filled}</p>
          : <p>{tr(comparison.status)} {comparison.problems?.join(' · ')}</p>}</div>}
    </section>}
    <details className="panel paper-create" key={listed && !items.length ? "empty" : "existing"} open={listed && !items.length || undefined}>
      <summary>{tr("新建纸面组合")}</summary>
      <form className="practice-config" onSubmit={(event) => { event.preventDefault(); void create() }}>

        <label className="field"><span>{tr('组合名称')}</span><input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} /></label>
        <label className="field"><span>{tr('股票池（沪深主板 / 创业板）')}</span><input required value={symbols} onChange={(e) => setSymbols(e.target.value)} /></label>
        <label className="field"><span>{tr('初始资金（元）')}</span><input type="number" min={1} required value={capital} onChange={(e) => setCapital(Number(e.target.value))} /></label>
        <TurnoverInput value={cap} change={setCap} />
        <button className="button primary" disabled={busy}>{tr('创建并启用日终任务')}</button>
      </form>
    </details>
  </div>
}
