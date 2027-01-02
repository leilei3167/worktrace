import { chromium, expect } from '@playwright/test'

const [baseUrl, date, sample] = process.argv.slice(2)
const browser = await chromium.launch()
try {
  const page = await browser.newPage({ viewport: { width: 1100, height: 780 } })
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  expect((await page.goto(baseUrl))?.ok()).toBe(true)
  await page.getByRole('button', { name: '原始记录', exact: true }).click()
  const records = page.getByRole('region', { name: '原始记录' })
  const timeline = (granularity, sources = null) => page.waitForResponse((response) => {
    const { pathname, searchParams } = new URL(response.url())
    return pathname === '/api/timeline' && searchParams.get('date') === date
      && searchParams.get('granularity') === granularity && searchParams.get('sources') === sources
  })
  const merged = timeline('session')
  await records.getByLabel('日期').fill(date)
  expect((await merged).ok()).toBe(true)
  await expect(records.getByRole('button', { name: /Across midnight/ })).toBeVisible()
  await expect(records.getByText(sample, { exact: false })).toHaveCount(0)

  const raw = timeline('raw')
  await records.getByRole('button', { name: '原始明细' }).click()
  expect((await raw).ok()).toBe(true)
  await expect(records.getByText(sample, { exact: false })).toHaveCount(2)

  const ocr = timeline('raw', 'ocr')
  await records.getByRole('checkbox', { name: '屏幕OCR' }).check()
  expect((await ocr).ok()).toBe(true)
  await expect(records.getByRole('button', { name: /Across midnight/ })).toHaveCount(0)
  await expect(records.getByText(sample, { exact: false })).toHaveCount(2)
  expect(errors).toEqual([])
} finally {
  await browser.close()
}
