import { chromium, expect } from '@playwright/test'

const [baseUrl, day, first, last] = process.argv.slice(2)
const browser = await chromium.launch()
try {
  const page = await browser.newPage()
  page.on('dialog', (dialog) => dialog.accept())
  const response = await page.goto(baseUrl)
  expect(response?.ok()).toBe(true)
  await page.getByLabel('总览日期').fill(day)
  await page.getByRole('button', { name: '写报告', exact: true }).click()
  const generate = page.getByRole('button', { name: '生成日报', exact: true })
  await expect(generate).toBeEnabled()
  const editor = page.getByLabel('Markdown 草稿')
  await generate.click()
  await expect(editor).toHaveValue(first)
  await expect(page.getByRole('button', { name: '停止生成', exact: true })).toBeVisible()
  process.stdout.write('first-delta-visible\n')
  await expect(editor).toHaveValue(first + last)
  await expect(page.getByText('日报生成成功并已自动保存', { exact: true })).toBeVisible()
} finally {
  await browser.close()
}
