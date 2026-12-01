import { Download, Play, RefreshCcw, ShieldCheck } from 'lucide-react'
import ReactECharts from 'echarts-for-react'
import { useEffect, useState } from 'react'
import { api, apiUrl, formatNumber, formatPercent } from '../api'
import { PageHeader } from '../components/PageHeader'
import { ErrorPanel, Loading } from '../components/StatePanel'
import { beijingDateInput, formatBeijingDateTime } from '../dateTime'
import { tr } from '../i18n'
import type { ExecutionCoverage, ExecutionPolicy, PracticeRun } from '../practiceTypes'
import { chartPalette, useTheme } from '../theme-context'
import type { ResearchTask, StrategyConfig } from '../types'

const defaultPolicy: ExecutionPolicy = {
  commission_rate: 0.0003, minimum_commission: 5, sell_tax_rate: 0.0005,
  slippage_bps: 5, max_participation: 0.01, max_position_weight: 0.3,
  cash_buffer: 0.05, rebalance_days: 5, max_drawdown: 0.15,
  dividend_withholding_rate: 0.20,
  dividend_tax_mode: 'cn_individual_fifo',
  rights_policy: 'subscribe_if_funded',
}

const nodes = ['data_quality', 'execution', 'ablation', 'stress', 'walk_forward', 'risk_gate', 'evidence_review']
const supportedSymbol = /^(?:000|001|002|003|300|301|600|601|603|605)\d{3}$/
function statusName(status: string) {
  return tr(({ completed: '已完成', blocked: '已阻断', running: '执行中', failed: '失败',
    queued: '排队中', success: '已完成', cancelled: '已取消', skipped: '已跳过',
    unavailable: '未取得', partial: '部分成交', filled: '已成交', rejected: '已拒单',
    buy: '买入', sell: '卖出' } as Record<string, string>)[status] ?? status)
}
const nodeNames: Record<string, string> = {
  data_quality: '数据准入', execution: '成交仿真', ablation: 'AI 消融',
  stress: '双倍成本', risk_gate: '研究门禁', evidence_review: 'AI 证据复核',
  walk_forward: '执行版滚动验证',
}
const reasons: Record<string, string> = {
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

function explain(value: string) {
  const [symbol, code] = value.includes(':') ? value.split(':', 2) : ['', value]
  return `${symbol ? `${symbol} · ` : ''}${tr(reasons[code] ?? code)}`
}

export function Practice() {
  const { theme } = useTheme()
  const chart = chartPalette(theme)
  const [strategy, setStrategy] = useState<StrategyConfig | null>(null)
  const [symbols, setSymbols] = useState('')
  const [excludedSymbols, setExcludedSymbols] = useState<string[]>([])
  const [capital, setCapital] = useState(100_000)
  const [start, setStart] = useState(() => beijingDateInput(-180))
  const [end, setEnd] = useState(() => beijingDateInput(-1))
  const [policy, setPolicy] = useState(defaultPolicy)
  const [aiReview, setAiReview] = useState(false)
  const [walkEnabled, setWalkEnabled] = useState(true)
  const [trainSessions, setTrainSessions] = useState(60)
  const [testSessions, setTestSessions] = useState(20)
  const [momentumGrid, setMomentumGrid] = useState('10, 20, 40')
  const [sentimentModel, setSentimentModel] = useState('')
  const [dataAsOf, setDataAsOf] = useState('')
  const [runs, setRuns] = useState<PracticeRun[]>([])
  const [coverage, setCoverage] = useState<ExecutionCoverage[]>([])
  const [selected, setSelected] = useState<PracticeRun | null>(null)
  const [task, setTask] = useState<ResearchTask | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [cursor, setCursor] = useState(nodes.length)
  const [orderPage, setOrderPage] = useState(0)
  const activeTaskId = task?.id
  const activeTaskStatus = task?.status

  useEffect(() => {
    let active = true
    Promise.all([
      api<StrategyConfig>('/strategy'), api<PracticeRun[]>('/practice/runs'),
      api<ExecutionCoverage[]>('/practice/coverage'), api<ResearchTask[]>('/tasks?limit=100'),
    ]).then(async ([config, history, data, tasks]) => {
      if (!active) return
      setStrategy(config); setSymbols(config.watchlist.filter((symbol) => supportedSymbol.test(symbol)).join(', '))
      setExcludedSymbols(config.watchlist.filter((symbol) => !supportedSymbol.test(symbol)))
      setRuns(history); setCoverage(data)
      const activeTask = tasks.find((item) => ['execution_sync', 'practice_research'].includes(item.task_type)
        && ['queued', 'running'].includes(item.status))
      if (activeTask) setTask(activeTask)
      if (history[0]) {
        const run = await api<PracticeRun>(`/practice/runs/${history[0].id}`)
        if (active) setSelected(run)
      }
    }).catch((err: Error) => { if (active) setError(err.message) })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (!activeTaskId || !activeTaskStatus || !['queued', 'running'].includes(activeTaskStatus)) return
    let cancelled = false
    let timer = 0
    const poll = async () => {
      try {
        const fresh = await api<ResearchTask>(`/tasks/${activeTaskId}`)
        const history = await api<PracticeRun[]>('/practice/runs')
        const current = history.find((item) => item.task_id === fresh.id)
        const detail = current ? await api<PracticeRun>(`/practice/runs/${current.id}`) : null
        if (cancelled) return
        setTask(fresh); setRuns(history)
        if (detail) setSelected(detail)
        if (fresh.status === 'success') {
          const data = await api<ExecutionCoverage[]>('/practice/coverage')
          if (!cancelled) setCoverage(data)
        } else if (fresh.status === 'failed') {
          setError(fresh.error)
        }
        if (['queued', 'running'].includes(fresh.status)) timer = window.setTimeout(poll, 2000)
      } catch (err) {
        if (!cancelled) { setError((err as Error).message); timer = window.setTimeout(poll, 5000) }
      }
    }
    timer = window.setTimeout(poll, 500)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [activeTaskId, activeTaskStatus])

  const submit = async (sync: boolean) => {
    if (!strategy) return
    setSubmitting(true); setError('')
    try {
      const selectedSymbols = symbols.split(/[,，\s]+/).filter(Boolean)
      if (!selectedSymbols.length || selectedSymbols.some((symbol) => !supportedSymbol.test(symbol))) {
        throw new Error(tr('请填写受支持的六位股票代码'))
      }
      const payload = {
        name: tr('实战研究实验'), symbols: selectedSymbols,
        start_date: start, end_date: end, execution: policy, ai_review: aiReview,
        sentiment_model: sentimentModel.trim() || null,
        data_as_of: dataAsOf.trim() || null,
        walk_forward: walkEnabled ? { train_sessions: trainSessions, test_sessions: testSessions,
          momentum_windows: momentumGrid.split(/[,，\s]+/).filter(Boolean).map(Number) } : null,
        parameters: { ...strategy.parameters, initial_capital: capital },
      }
      const fresh = await api<ResearchTask>(`/practice/${sync ? 'sync' : 'runs'}`, {
        method: 'POST', body: JSON.stringify(payload),
      })
      setTask(fresh); setCursor(nodes.length); setOrderPage(0)
    } catch (err) { setError((err as Error).message) }
    finally { setSubmitting(false) }
  }

  const openRun = async (id: number) => {
    try { setSelected(await api<PracticeRun>(`/practice/runs/${id}`)); setCursor(nodes.length); setOrderPage(0) }
    catch (err) { setError((err as Error).message) }
  }

  if (!strategy) return error ? <ErrorPanel message={error} /> : <Loading label={tr('载入实战研究…')} />
  const busy = submitting || !!task && ['queued', 'running'].includes(task.status)
  const result = selected?.result
  const execution = result?.execution
  const gate = result?.evidence?.risk_gate
  const quality = result?.evidence?.data_quality
  const review = result?.review
  const walk = result?.walk_forward
  const visibleEvents = (selected?.events ?? []).slice(0, cursor)
  const orders = execution?.orders ?? []
  const lastLedger = execution?.ledger.at(-1)
  const chartOption = {
    tooltip: { trigger: 'axis' }, legend: { textStyle: { color: chart.text } },
    grid: { left: 65, right: 25, top: 40, bottom: 35 },
    xAxis: { type: 'category', data: execution?.equity_curve.map((row) => row.date), axisLabel: { color: chart.muted } },
    yAxis: { type: 'value', scale: true, axisLabel: { color: chart.muted }, splitLine: { lineStyle: { color: chart.split } } },
    series: [
      { name: tr('成交后净值'), type: 'line', showSymbol: false, data: execution?.equity_curve.map((row) => row.equity), lineStyle: { color: '#37c6e7' } },
      { name: tr('指数基准'), type: 'line', showSymbol: false, data: execution?.equity_curve.map((row) => row.benchmark), lineStyle: { color: '#a989ff', type: 'dashed' } },
    ],
  }

  return <div className="practice-workspace">
    <PageHeader eyebrow="EVIDENCE → EXECUTION → REVIEW" title={tr('实战研究台')}
      description={tr('先验证可成交性，再验证 AI 增量。固定研究工作流，不把模型解读当成交易指令。')}
      actions={<button className="button primary" disabled={busy} onClick={() => submit(false)}>
        {busy ? <RefreshCcw size={16} className="spin" /> : <Play size={16} />}{tr('运行研究工作流')}
      </button>} />
    {error && <div className="inline-alert" role="alert">{error}</div>}
    <div className="practice-principles"><ShieldCheck size={20} /><p>{tr('T 日收盘决策 → T+1 开盘模拟；100 股整手、现金约束、历史成交容量、涨跌停阻断。仅执行仿真，不连接券商。')}</p></div>
    <section className="practice-top-grid">
      <article className="panel practice-config">
        <div className="panel-head"><div><span className="section-kicker">PRE-REGISTERED ASSUMPTIONS</span><h2>{tr('实验与执行假设')}</h2></div></div>
        <label className="field"><span>{tr('股票池（沪深主板 / 创业板）')}</span><input value={symbols} onChange={(event) => setSymbols(event.target.value)} /></label>
        {!!excludedSymbols.length && <p className="practice-note">{tr('未带入执行规则尚未覆盖的品种：')}{excludedSymbols.join(', ')}</p>}
        <div className="field-row">
          <label className="field"><span>{tr('开始日期')}</span><input type="date" value={start} onChange={(event) => setStart(event.target.value)} /></label>
          <label className="field"><span>{tr('结束日期')}</span><input type="date" value={end} onChange={(event) => setEnd(event.target.value)} /></label>
        </div>
        <div className="field-row">
          <label className="field"><span>{tr('初始资金（元）')}</span><input type="number" min={1} value={capital} onChange={(event) => setCapital(Number(event.target.value))} /></label>
          <label className="field"><span>{tr('调仓间隔（交易日）')}</span><input type="number" min={1} max={60} value={policy.rebalance_days} onChange={(event) => setPolicy({ ...policy, rebalance_days: Number(event.target.value) })} /></label>
        </div>
        <div className="practice-policy-grid">
          {([
            ['max_position_weight', '单股上限（%）', 100], ['cash_buffer', '现金预留（%）', 100],
            ['max_participation', '历史成交参与率（%）', 100], ['max_drawdown', '回撤熔断（%）', 100],
            ['commission_rate', '佣金（bps）', 10000], ['minimum_commission', '最低佣金（元）', 1],
            ['sell_tax_rate', '卖出税费（bps）', 10000], ['slippage_bps', '滑点（bps）', 1],
            ['dividend_withholding_rate', '现金股息模拟预扣（%）', 100],
          ] as const).map(([key, label, scale]) => <label className="field" key={key}><span>{tr(label)}</span>
            <input type="number" min={0} step="any" value={Number((policy[key] * scale).toFixed(4))}
              onChange={(event) => setPolicy({ ...policy, [key]: Number(event.target.value) / scale })} />
          </label>)}
        </div>
        <div className="practice-policy-grid">
          <label className="field"><span>{tr('股息税模型')}</span><select value={policy.dividend_tax_mode} onChange={(event) => setPolicy({ ...policy, dividend_tax_mode: event.target.value === 'fixed' ? 'fixed' : 'cn_individual_fifo' })}><option value="cn_individual_fifo">{tr('卖出时按持股期限先进先出')}</option><option value="fixed">{tr('固定比例模拟预扣')}</option></select></label>
          <label className="field"><span>{tr('配股选择')}</span><select value={policy.rights_policy} onChange={(event) => setPolicy({ ...policy, rights_policy: event.target.value === 'skip' ? 'skip' : 'subscribe_if_funded' })}><option value="subscribe_if_funded">{tr('资金足够时全额认购')}</option><option value="skip">{tr('放弃认购')}</option></select></label>
        </div>
        <p className="practice-note">{tr('固定预扣率仅在固定比例模式生效。')}</p>
        <label className="practice-checkbox"><input type="checkbox" checked={walkEnabled} onChange={(event) => setWalkEnabled(event.target.checked)} />{tr('加入执行版滚动样本外验证')}</label>
        {walkEnabled && <div className="practice-policy-grid">
          <label className="field"><span>{tr('训练窗交易日')}</span><input type="number" min={20} max={250} value={trainSessions} onChange={(event) => setTrainSessions(Number(event.target.value))} /></label>
          <label className="field"><span>{tr('测试窗交易日')}</span><input type="number" min={5} max={100} value={testSessions} onChange={(event) => setTestSessions(Number(event.target.value))} /></label>
          <label className="field"><span>{tr('候选动量窗口')}</span><input value={momentumGrid} onChange={(event) => setMomentumGrid(event.target.value)} /></label>
        </div>}
        <details><summary>{tr('固定数据与模型版本（可选）')}</summary>
          <label className="field"><span>{tr('舆情模型名称')}</span><input value={sentimentModel} maxLength={120} placeholder="deepseek-v4-flash" onChange={(event) => setSentimentModel(event.target.value)} /></label>
          <label className="field"><span>{tr('执行行情、指数、日历与公司行为版本截止（带时区）')}</span><input value={dataAsOf} placeholder="2026-12-01T18:00:00+08:00" onChange={(event) => setDataAsOf(event.target.value)} /></label>
        </details>
        <label className="practice-checkbox"><input type="checkbox" checked={aiReview} onChange={(event) => setAiReview(event.target.checked)} />{tr('调用真实模型复核证据（消耗 API 配额）')}</label>
        <p className="practice-note">{tr('因子窗口与阈值沿用策略实验室；执行成本只使用本页假设。该区间是历史研究，不自动标为样本外。')}</p>
        <button className="button secondary" disabled={busy} onClick={() => submit(true)}><RefreshCcw size={15} />{tr('先同步未复权行情与涨跌停')}</button>
        {task && <p className="practice-note" role="status">#{task.id} · {statusName(task.status)} · {String(task.result?.message ?? '')}</p>}
      </article>
      <aside className="panel practice-history">
        <div className="panel-head"><div><span className="section-kicker">EXPERIMENT REGISTRY</span><h2>{tr('研究记录与数据覆盖')}</h2></div></div>
        <div className="practice-coverage">{coverage.length ? coverage.map((row) => <span key={row.symbol}>{row.symbol} · {row.bars} · {row.end_date}</span>) : <p>{tr('尚无独立执行数据。先同步，研究流程会阻断缺失数据，不会填入 Demo。')}</p>}</div>
        <div className="run-list">{runs.map((run) => <button key={run.id} className={selected?.id === run.id ? 'active' : ''} onClick={() => openRun(run.id)}>
          <span>#{run.id}</span><div><strong>{statusName(run.status)}</strong><small>{run.request.start_date} → {run.request.end_date}</small></div>
        </button>)}</div>
      </aside>
    </section>
    {selected && <>
      <section className="panel practice-audit">
        <div className="panel-head"><div><span className="section-kicker">BOUNDED RESEARCH WORKFLOW</span><h2>#{selected.id} · {tr('节点观察与只读回放')}</h2></div>
          <a className="button secondary" href={apiUrl(`/practice/runs/${selected.id}/snapshot`)} download><Download size={15} />{tr('导出冻结快照')}</a>
        </div>
        <p className="practice-note">SHA-256 · <code>{selected.snapshot_hash}</code></p>
        <details><summary>{tr('冻结实验参数')}</summary><pre>{JSON.stringify(selected.request, null, 2)}</pre></details>
        <label className="field"><span>{tr('回放游标（只显示已保存的节点，不重跑模型或工具）')}</span><input type="range" min={0} max={selected.events?.length || 1} value={Math.min(cursor, selected.events?.length ?? 0)} onChange={(event) => setCursor(Number(event.target.value))} /></label>
        <div className="practice-nodes">{nodes.filter((node) => node !== 'walk_forward' || selected.request.walk_forward).map((node) => {
          const event = visibleEvents.find((item) => item.node === node)
          return <div key={node} className={`practice-node ${event?.status ?? ''}`}><strong>{tr(nodeNames[node])}</strong><small>{event ? `${statusName(event.status)} · ${event.duration_ms ?? '…'} ms` : tr('未执行')}</small></div>
        })}</div>
        {visibleEvents.map((event) => <details key={event.seq}><summary>{event.seq}. {tr(nodeNames[event.node] ?? event.node)} · {formatBeijingDateTime(event.started_at)}</summary><pre>{JSON.stringify(event.output ?? { status: event.status, error: event.error }, null, 2)}</pre></details>)}
        <p className="practice-note">{tr('回放仅改变节点证据视图；下方结果始终是该实验的最终快照。')}</p>
      </section>
      {quality && <section className="panel practice-gate">
        <div className="panel-head"><h2>{tr('研究结论')} · {result?.decision ? explain(result.decision) : statusName(selected.status)}</h2><span className="source-chip">{quality.sessions} {tr('交易日')}</span></div>
        {[...quality.problems, ...(gate?.reasons ?? [])].map((reason) => <p key={reason}>• {explain(reason)}</p>)}
        <p className="practice-note">{tr('即使门禁通过，也仅进入前瞻影子验证；不代表实盘批准。当前股票池为手工池，仍存在幸存者偏差。')}</p>
      </section>}
      {execution && <>
        <section className="panel practice-result">
          <div className="panel-head"><h2>{tr('真实约束下的模拟资金曲线')}</h2><span className="source-chip">{execution.engine_version ?? 'daily-open-v1'}</span></div>
          <div className="result-metrics">{([
            ['净收益', formatPercent(Number(execution.metrics.total_return))],
            ['最大回撤', formatPercent(Number(execution.metrics.max_drawdown))],
            ['模拟成交单', String(execution.metrics.filled_orders)],
            ['拒单', String(execution.metrics.rejected_orders)],
            ['佣金与卖出税', formatNumber(Number(execution.metrics.total_commission) + Number(execution.metrics.total_sell_tax))],
            ['期末现金', formatNumber(lastLedger?.cash)],
          ]).map(([label, value]) => <div key={label}><span>{tr(label)}</span><strong>{value}</strong></div>)}</div>
          <ReactECharts key={theme} option={chartOption} style={{ height: 320 }} />
          <div className="practice-comparisons">
            <article><span>{tr('无 AI 对照净收益')}</span><strong>{formatPercent(result?.comparisons?.without_ai.total_return)}</strong></article>
            <article><span>{tr('双倍成本净收益')}</span><strong>{formatPercent(result?.comparisons?.double_cost.total_return)}</strong></article>
            <article><span>{tr('AI 收益差（非因果证明）')}</span><strong>{formatPercent(gate?.ai_return_uplift)}</strong></article>
          </div>
        </section>
        <section className="panel practice-orders">
          <div className="panel-head"><h2>{tr('逐笔订单与拒单原因')}</h2><span>{orders.length} {tr('条')}</span></div>
          <div className="table-scroll"><table><thead><tr>{['信号日期', '执行日期', '代码', '方向', '委托 / 成交', '价格', '佣金 / 税', '状态与原因'].map((label) => <th key={label}>{tr(label)}</th>)}</tr></thead>
            <tbody>{orders.slice(orderPage * 30, orderPage * 30 + 30).map((order) => <tr key={order.id}>
              <td>{order.signal_date}</td><td>{order.date}</td><td>{order.symbol}</td><td>{statusName(order.side)}</td>
              <td>{order.requested} / {order.filled}</td><td>{formatNumber(order.price)}</td>
              <td>{formatNumber(order.commission)} / {formatNumber(order.tax)}</td><td>{statusName(order.status)}{order.reason && ` · ${explain(order.reason)}`}</td>
            </tr>)}</tbody></table></div>
          <div className="practice-pagination"><button className="button secondary" disabled={!orderPage} onClick={() => setOrderPage(orderPage - 1)}>{tr('上一页')}</button><span>{orderPage + 1} / {Math.max(1, Math.ceil(orders.length / 30))}</span><button className="button secondary" disabled={(orderPage + 1) * 30 >= orders.length} onClick={() => setOrderPage(orderPage + 1)}>{tr('下一页')}</button></div>
          <details><summary>{tr('期末持仓账本')}</summary><pre>{JSON.stringify(lastLedger, null, 2)}</pre></details>
          {!!execution.corporate_actions?.length && <details><summary>{tr('公司行为账本')} · {execution.corporate_actions.length}</summary>
            <pre>{JSON.stringify(execution.corporate_actions, null, 2)}</pre></details>}
        </section>
      </>}
      {walk && <section className="panel practice-result">
        <div className="panel-head"><h2>{tr('执行版滚动验证')}</h2>
          <span className="source-chip">{walk.execution ? formatPercent(Number(walk.execution.metrics.total_return)) : tr(walk.status === 'training_budget_exceeded' ? '超出训练次数上限' : '样本不足')}</span></div>
        {walk.execution ? <>
          <p className="practice-note">{tr('只拼接完整测试窗；相邻窗口继承现金、持仓和风控状态，换参按真实仿真费用记账。')}</p>
          <ReactECharts key={theme} option={{ ...chartOption,
            xAxis: { ...chartOption.xAxis, data: walk.execution.equity_curve.map((row) => row.date) },
            series: chartOption.series.map((entry, index) => ({ ...entry,
              data: walk.execution?.equity_curve.map((row) => index ? row.benchmark : row.equity) })),
          }} style={{ height: 300 }} />
          <div className="table-scroll"><table><thead><tr>{['训练区间', '测试区间', '动量窗口', '期初现金', '期初净值', '期末净值', '首日佣金与卖出税'].map((label) => <th key={label}>{tr(label)}</th>)}</tr></thead>
            <tbody>{walk.windows?.map((window) => <tr key={window.test_start}>
              <td>{window.train_start} → {window.train_end}</td><td>{window.test_start} → {window.test_end}</td>
              <td>{window.selected_window}</td><td>{formatNumber(window.starting_cash)}</td>
              <td>{formatNumber(window.starting_equity)}</td><td>{formatNumber(window.ending_equity)}</td>
              <td>{formatNumber(window.first_session_costs)}</td>
            </tr>)}</tbody></table></div>
          {!!walk.unused_tail_sessions && <p className="practice-note">{tr('末尾未组成完整测试窗的交易日')}：{walk.unused_tail_sessions}</p>}
        </> : walk.status === 'training_budget_exceeded'
          ? <p>{tr('缩减候选窗口或扩大测试窗，以减少训练次数')}：{walk.required_fits} / {walk.max_fits}</p>
          : <p>{tr('样本不足')}：{walk.available_sessions} / {walk.required_sessions}</p>}
      </section>}
      {review && <section className="panel practice-review">
        <div className="panel-head"><h2>{tr('AI 证据复核')}</h2><span className="source-chip">{review.model ?? tr('未调用模型')} · {statusName(review.status)}</span></div>
        {review.summary ? <><p>{review.summary}</p>{review.claims?.map((claim, index) => <p key={index}>{claim.text} <small>[{claim.evidence_ids.join(', ')}]</small></p>)}<ul>{review.next_experiments?.map((item) => <li key={item}>{item}</li>)}</ul></> : <p>{tr('模型未调用或调用失败时，只保留确定性实验结果，不生成伪装成 AI 的解读。')}</p>}
      </section>}
    </>}
  </div>
}
