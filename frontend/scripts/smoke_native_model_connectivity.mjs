import { chromium, expect } from '@playwright/test'

const [baseUrl, model] = process.argv.slice(2)
const browser = await chromium.launch()
try {
  const page = await browser.newPage()
  const response = await page.goto(baseUrl)
  expect(response?.ok()).toBe(true)
  await page.getByRole('button', { name: '配置中心', exact: true }).click()
  const result = page.waitForResponse(
    (item) => item.url().endsWith('/api/llm/test') && item.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '测试连通性', exact: true }).click()
  const outcome = await result
  expect(outcome.ok()).toBe(true)
  expect((await outcome.json()).status).toBe('connected')
  await expect(page.getByText(`LLM 连接成功 (${model})`, { exact: true })).toBeVisible()
} finally {
  await browser.close()
}
