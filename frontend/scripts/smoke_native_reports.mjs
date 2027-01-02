import { chromium, expect } from '@playwright/test'

const [baseUrl, day, markdown] = process.argv.slice(2)
const browser = await chromium.launch()
try {
  const page = await browser.newPage()
  const response = await page.goto(baseUrl)
  expect(response?.ok()).toBe(true)
  await page.getByLabel('总览日期').fill(day)
  await page.getByRole('button', { name: '写报告', exact: true }).click()
  await page.getByLabel('Markdown 草稿').fill(markdown)
  const saved = page.waitForResponse(
    (result) => result.url().endsWith('/api/reports') && result.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '保存修改', exact: true }).click()
  const result = await saved
  expect(result.ok()).toBe(true)
  const body = await result.json()
  expect(body.report.markdown).toBe(markdown)
  expect(body.report.report_date).toBe(day)
} finally {
  await browser.close()
}
