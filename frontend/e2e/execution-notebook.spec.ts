import { expect, test } from '@playwright/test'
import { setUiLanguage } from './language-helper'

test.beforeEach(async ({ page, context, baseURL }) => {
  await setUiLanguage(context, baseURL, 'zh-CN')
  await page.route('**/api/learning/progress', route => route.fulfill({ json: {
    completed: [], quiz_scores: {}, updated_at: null,
  } }))
})

test('reconcile the order scenarios and navigate to a booked account', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('ai-quant-theme', 'light'))
  const portfolio = { id: 1, name: 'Test book', active: true, config: { symbols: ['000001'] } }
  await page.route('**/api/paper', route => route.fulfill({ json: [portfolio] }))
  await page.route('**/api/paper/1', route => route.fulfill({ json: {
    ...portfolio, sessions: [{ date: '2026-04-09', frozen_at: '2026-04-09T11:25:00Z',
      signal: { execution_date: '2026-04-10', targets: {}, rebalance: false },
      ledger: { cash: 5955, equity: 10115 }, orders: [{ filled: 400 }], benchmark_equity: 10000,
    }], observation: { execution_days: 1, booked_closes: 2, review_after: 60 }, audit: {
      as_of: '2026-04-09', target_status: 'rebalance', signal_date: '2026-04-08',
      equity_exposure: 4160 / 10115, drawdown: 0, risk_stop: false, fill_ratio: 2 / 3,
      filled_shares: 400, requested_shares: 600, shortfall_reasons: { cash_lot_or_capacity: 1 },
      positions: [{ symbol: '000001', target: 600, listed: 400, locked: 0, gap: -200 }],
    },
  } }))
  await page.goto('learn')
  await page.getByRole('link', { name: '进入对账练习' }).click()
  const submit = page.getByRole('button', { name: '核对答案' })
  const event = page.getByLabel('收盘时可用的 AI 事件')
  const numbers = page.getByRole('spinbutton')
  await event.selectOption('B')
  for (let i = 0; i < 3; i++) await numbers.nth(i).fill('0')
  await submit.click()
  await expect(page.getByRole('status')).toContainText('15:03')
  for (const [index, values] of [['0', ['-200', '5955', '10115']], ['1', ['-600', '10000', '10000']], ['2', ['-500', '8995', '10035']]] as const) {
    await page.getByLabel('选择成交情景').selectOption(index)
    await event.selectOption('A')
    for (const [i, value] of values.entries()) await numbers.nth(i).fill(value)
    await submit.click()
    await expect(page.getByRole('status')).toContainText('四项都对上了')
  }
  await page.getByRole('link', { name: '查看纸面账本' }).click()
  await expect(page.getByText('1 / 60')).toBeVisible()
  await expect(page.getByRole('row', { name: /000001.*600.*400.*0.*-200/ })).toBeVisible()
  await expect(page.getByText('66.67%')).toBeVisible()
  for (const theme of ['light', 'dark']) {
    if (theme === 'dark') await page.locator('.theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
    const contrast = await page.locator('.audit-metrics strong').first().evaluate(el => {
      const luminance = (css: string) => {
        const [r, g, b] = css.match(/[\d.]+/g)!.slice(0, 3).map(Number).map(channel => {
          const x = channel / 255
          return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4
        })
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
      }
      const fg = luminance(getComputedStyle(el).color)
      const bg = luminance(getComputedStyle(el.parentElement!).backgroundColor)
      return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05)
    })
    expect(contrast).toBeGreaterThanOrEqual(4.5)
  }
  await expect(page.getByText(/现金、整手或容量约束/)).toBeVisible()
  await expect(page.locator('.practice-result canvas').first()).toBeVisible()
  await expect(page.getByRole('textbox', { name: '组合名称' })).toBeHidden()
  await page.getByText('新建纸面组合', { exact: true }).click()
  await expect(page.getByRole('textbox', { name: '组合名称' })).toBeVisible()
})

test('download only the active textbook dictionary, including in-place language changes', async ({ page }) => {
  const requests: string[] = []
  page.on('request', r => requests.push(r.url()))
  await page.goto('learn/market-basics')
  await expect(page.locator('.chapter-hero h1')).toHaveText('股票与 K 线零基础')
  const requested = (language: string) => requests.some(url => url.includes('learning.' + language))
  expect(requested('en') || requested('ja')).toBe(false)
  await page.getByLabel('选择语言').selectOption('ja')
  await expect(page.locator('.chapter-hero h1')).toHaveText('株式とローソク足の基礎')
  expect(requested('ja')).toBe(true)
  expect(requested('en')).toBe(false)
  await page.locator('.language-switcher select').selectOption('en')
  await expect(page.locator('.chapter-hero h1')).toContainText(/stock/i)
  expect(requested('en')).toBe(true)
})

test('compact viewport: keyboard drawer, chapter index and lab fit without horizontal scrolling', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 })
  await page.goto('learn/market-basics')
  const toggle = page.getByRole('button', { name: '展开章节目录' })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.click()
  await expect(page.locator('#chapter-index')).toBeVisible()
  await page.getByRole('button', { name: '收起章节目录' }).click()
  const trigger = page.getByRole('button', { name: '打开菜单' })
  await trigger.click()
  await expect(page.locator('.nav-group')).toHaveCount(4)
  await expect(page.locator('.mobile-close')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(trigger).toBeFocused()
  await page.goto('learn/labs/execution-audit')
  for (const lang of ['zh-CN', 'ja', 'en']) {
    await page.locator('.language-switcher select').selectOption(lang)
    await expect(page.locator('html')).toHaveAttribute('lang', lang)
    await expect(page.locator('.lab-check')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1)
  }
})

test('overview paths remain accessible during a data outage and unknown routes have a way back', async ({ page }) => {
  await page.route('**/api/dashboard/summary', route => route.fulfill({ status: 503, json: { detail: 'summary offline' } }))
  await page.goto('')
  await expect(page.getByText('summary offline')).toBeVisible()
  await page.getByRole('link', { name: /先练习对账/ }).click()
  await expect(page.locator('.lab-record')).toBeVisible()
  await page.goto('unknown-workspace-route')
  await expect(page.getByRole('heading', { name: /404/ })).toBeVisible()
  await page.locator('.field-guide').getByRole('link', { name: '研究总览' }).click()
  await expect(page.locator('.research-paths')).toBeVisible()
})

test('deployed ledger agrees with the live paper detail API', async ({ page, request }) => {
  const id = process.env.PLAYWRIGHT_LIVE_PAPER_ID
  test.skip(!id, 'Set PLAYWRIGHT_LIVE_PAPER_ID to inspect a deployed account read-only.')
  const response = await request.get('api/paper/' + id)
  expect(response.ok()).toBe(true)
  const detail = await response.json()
  expect(detail.observation.execution_days).toBe(Math.max(0, detail.observation.booked_closes - 1))
  const runtimeErrors: string[] = []
  page.on('pageerror', error => runtimeErrors.push(error.message))
  await page.goto('paper')
  await page.getByLabel('组合记录').selectOption(id!)
  await expect(page.getByRole('heading', { name: detail.name })).toBeVisible()
  await expect(page.locator('.observation-head b')).toHaveText(detail.observation.execution_days + ' / 60')
  if (detail.audit) {
    await expect(page.locator('.audit-detail summary')).toContainText(detail.audit.as_of)
    await expect(page.locator('.practice-result canvas').first()).toBeVisible()
  }
  expect(runtimeErrors).toEqual([])
})
