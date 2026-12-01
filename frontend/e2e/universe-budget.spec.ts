import { expect, test } from '@playwright/test'
import { setUiLanguage } from './language-helper'

test.beforeEach(async ({ context, baseURL }) => setUiLanguage(context, baseURL, 'zh-CN'))

test('historical candidates: absent data stays unknown and seed uses the experiment start', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.route('**/api/strategy', route => route.fulfill({ json: { watchlist: ['000001', '300176'], parameters: {} } }))
  for (const endpoint of ['practice/runs', 'practice/coverage', 'tasks?limit=100']) {
    await page.route(url => url.pathname.endsWith('/api/' + endpoint.split('?')[0]), route => route.fulfill({ json: [] }))
  }
  const seen: string[] = []
  await page.route('**/api/practice/universe?**', route => {
    const params = new URL(route.request().url()).searchParams
    seen.push(params.get('signal_day')!)
    const missing = params.get('signal_day') === '2025-01-02'
    return route.fulfill({ json: { signal_day: params.get('signal_day'), report_month: '2024-12',
      report: missing ? null : { date: '2024-12-31', total_members: 300, observed_at: '2025-01-08T01:00:00Z' },
      candidates: [{ symbol: '000001', member: missing ? null : true, sector: '银行' },
        { symbol: '300176', member: missing ? null : false, sector: null }] } })
  })
  await page.route('**/api/practice/candidate-seed?**', route => {
    expect(new URL(route.request().url()).searchParams.get('start_date')).toBe('2025-01-08')
    return route.fulfill({ json: { status: 'ready', signal_day: '2025-01-07', report_date: '2024-12-31',
      members: [{ symbol: '600000' }, { symbol: '600519' }] } })
  })
  await page.goto('practice')
  await page.getByLabel('开始日期').fill('2025-01-08')
  await page.getByLabel('调仓候选范围').selectOption('csi300_previous_month')
  await page.getByLabel('预览信号日期').fill('2025-01-02')
  await page.getByRole('button', { name: '预览成分交集' }).click()
  await expect(page.getByRole('row', { name: /300176.*未知/ })).toBeVisible()
  await page.getByLabel('预览信号日期').fill('2025-01-09')
  await page.getByRole('button', { name: '预览成分交集' }).click()
  await expect(page.getByRole('row', { name: /300176.*排除/ })).toBeVisible()
  expect(seen).toEqual(['2025-01-02', '2025-01-09'])
  await page.getByRole('button', { name: '用起始信号的历史权重前十替换候选' }).click()
  await expect(page.getByLabel('股票池（沪深主板 / 创业板）')).toHaveValue('600000, 600519')
  await expect(page.getByText(/已登记起始前十规则/)).toBeVisible()
  await page.getByLabel('单日双边换手上限', { exact: false }).fill('10')
  await expect(page.getByLabel('单日双边换手上限', { exact: false })).toHaveValue('10')
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1)
})

test('daily risk viewer separates unavailable old records from a real zero or unclassified holding', async ({ page }) => {
  const p = { id: 3, name: 'risk ledger', active: true, config: { symbols: ['000001'] } }
  const row = { frozen_at: '2025-02-05T11:25:00Z', signal: { execution_date: '2025-02-06', targets: {} },
    orders: [], corporate_actions: [], benchmark_equity: 10000 }
  await page.route('**/api/paper', route => route.fulfill({ json: [p] }))
  await page.route('**/api/paper/3', route => route.fulfill({ json: { ...p, observation: {
    booked_closes: 2, execution_days: 1, review_after: 60 }, audit: null, sessions: [
    { ...row, date: '2025-02-04', ledger: { cash: 10000, equity: 10000 } },
    { ...row, date: '2025-02-05', ledger: { cash: 9000, equity: 10000, gross_traded: 1000,
      gross_turnover: .1, turnover_cap: .12, sectors: [{ code: 'unclassified', name: '', weight: .1, value: 1000 }] } },
  ] } }))
  await page.goto('paper')
  await page.getByText('逐日换手与行业暴露', { exact: true }).click()
  await expect(page.getByRole('row', { name: /未分类.*1,000.*10.00%/ })).toBeVisible()
  await expect(page.locator('.risk-ledger')).toContainText('12.00%')
  await page.getByLabel('观察账本日期').selectOption('2025-02-04')
  await expect(page.getByText('这笔记录没有冻结风险明细，不用现值倒填。')).toBeVisible()
  await expect(page.getByText('占账户净值', { exact: true })).toBeHidden()
})

test('deployed historical experiment shows the frozen universe and actual turnover on the selected day', async ({ page, request }) => {
  const id = process.env.PLAYWRIGHT_LIVE_PRACTICE_ID
  test.skip(!id, 'requires a completed historical-universe experiment with a turnover budget')
  const response = await request.get('api/practice/runs/' + id)
  expect(response.ok()).toBeTruthy()
  const run = await response.json()
  expect(run.request.universe_mode).toBe('csi300_previous_month')
  const rows = run.result.execution.ledger as Array<{
    date: string; gross_turnover: number; turnover_cap: number; membership_date: string
    sectors: { name: string; value: number }[]
  }>
  const row = rows.find(r => r.gross_turnover > 0 && r.sectors.length > 0)!
  expect(row).toBeTruthy()
  await page.goto('practice')
  await page.locator('.run-list button').filter({ has: page.getByText('#' + id, { exact: true }) }).click()
  await expect(page.locator('.practice-gate')).toContainText('每次调仓只从起始候选中保留上月末指数成分')
  const detail = page.locator('.practice-result .risk-ledger').first()
  await detail.locator('summary').click()
  await detail.getByLabel('观察账本日期').selectOption(row.date)
  await expect(detail).toContainText('实际双边换手：' + (row.gross_turnover * 100).toFixed(2) + '%')
  await expect(detail).toContainText('预算上限：' + (row.turnover_cap * 100).toFixed(2) + '%')
  await expect(detail).toContainText(row.membership_date)
  const sector = row.sectors[0]
  await expect(detail.getByRole('row', { name: new RegExp(sector.name || '未分类') })).toContainText(
    new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(sector.value))
})
