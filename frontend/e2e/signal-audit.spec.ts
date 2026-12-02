import { expect, test } from '@playwright/test'
import { setUiLanguage } from './language-helper'

test.beforeEach(async ({ context, baseURL }) => setUiLanguage(context, baseURL, 'zh-CN'))

test('paper distinguishes previously unrecorded decisions from a newly frozen hold', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const portfolios = [1, 2].map(id => ({ id, name: 'paper ' + id, active: true,
    config: { symbols: ['000001'], parameters: { initial_capital: 10000 } } }))
  const decision = { signal_date: '2026-12-03', execution_date: '2026-12-04', membership_date: null,
    mode: 'hold', with_ai: [], neutral: [], without_ai: [], candidates: [] }
  await page.route('**/api/paper', route => route.fulfill({ json: portfolios }))
  await page.route('**/api/paper/*', route => {
    const id = Number(new URL(route.request().url()).pathname.split('/').at(-1))
    return route.fulfill({ json: { ...portfolios[id - 1], observation: { booked_closes: 1,
      execution_days: 0, review_after: 60 }, audit: null,
    sessions: [{ date: '2026-12-03', benchmark_equity: 10000, frozen_at: '2026-12-03T11:25:00Z',
      ledger: { equity: 10000, cash: 10000, positions: { '000001': 0 } }, orders: [], corporate_actions: [],
      signal: { rebalance: false, execution_date: '2026-12-04', targets: {},
        ...(id === 2 ? { decision_audit: decision } : {}) } }] } })
  })
  await page.goto('paper')
  await page.getByText('下一交易日的冻结依据', { exact: true }).click()
  await expect(page.locator('.signal-audit')).toContainText('这次冻结没有保存决策明细')
  await page.getByLabel('组合记录').selectOption('2')
  await expect(page.getByRole('heading', { name: 'paper 2' })).toBeVisible()
  const panel = page.locator('.signal-audit')
  if (await panel.getAttribute('open') === null) await panel.locator('summary').click()
  await expect(panel.getByText('未到调仓日，延续持仓，当天不重新选股。')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('deployed research exposes signal-day selections and audited score counts', async ({ page, request }) => {
  const id = process.env.PLAYWRIGHT_LIVE_SIGNAL_AUDIT_ID
  test.skip(!id, 'requires a deployed experiment with signal audit')
  const response = await request.get('api/practice/runs/' + id)
  expect(response.ok()).toBeTruthy()
  const result = (await response.json()).result
  const first = result.execution.signal_audit[0]
  expect(first.candidates.length).toBeGreaterThan(1)
  const firstScored = first.candidates.find((r: { model_events: number }) => r.model_events > 0)
  expect(firstScored).toBeTruthy()
  await page.goto('practice')
  await page.locator('.run-list button').filter({ has: page.getByText('#' + id, { exact: true }) }).click()
  const panel = page.locator('.signal-audit')
  await panel.locator('summary').click()
  await panel.getByLabel('查看调仓执行日').selectOption(first.execution_date)
  await expect(panel.getByText(first.signal_date + ' → ' + first.execution_date, { exact: true })).toBeVisible()
  await expect(panel.locator('dd')).toHaveText(
    [first.with_ai, first.neutral, first.without_ai].map((picks: string[]) => picks.join(' · ') || '无入选'),
  )
  await expect(panel.getByRole('row').filter({ has: page.getByRole('rowheader', { name: firstScored.symbol }) })
    .getByRole('cell').nth(2)).toHaveText(String(firstScored.model_events))
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
