import { chromium, expect } from '@playwright/test'

const [baseUrl, day, cardTitle, cardSummary] = process.argv.slice(2)
const browser = await chromium.launch()
try {
  const page = await browser.newPage({ viewport: { width: 1100, height: 780 } })
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  const response = await page.goto(baseUrl)
  expect(response?.ok()).toBe(true)
  await page.getByLabel('总览日期').fill(day)
  await expect(page.getByRole('heading', { name: '应用耗时' })).toBeVisible()
  await page.getByRole('button', { name: new RegExp(cardTitle) }).click()
  await expect(page.getByRole('dialog')).toContainText(cardSummary)
  expect(errors).toEqual([])
} finally {
  await browser.close()
}
