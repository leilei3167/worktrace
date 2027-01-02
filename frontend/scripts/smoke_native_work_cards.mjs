import { chromium, expect } from '@playwright/test'

const [baseUrl, date, title] = process.argv.slice(2)
const browser = await chromium.launch()
try {
  const page = await browser.newPage({ viewport: { width: 1100, height: 780 } })
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  const timeline = page.getByRole('region', { name: '工作时间轴' })
  const openDay = async () => {
    expect((await page.goto(baseUrl))?.ok()).toBe(true)
    await page.getByText('工作时间轴', { exact: true }).first().click()
    await timeline.getByLabel('日期', { exact: true }).fill(date)
    await expect(timeline.getByRole('heading', { name: `${date} 工作时间轴` })).toBeVisible()
  }
  const waitFor = (method, path) => page.waitForResponse((response) =>
    response.request().method() === method && new URL(response.url()).pathname === path,
  )
  await openDay()
  await timeline.getByRole('button', { name: '手动记录工作' }).click()
  const form = page.getByRole('dialog')
  await form.getByLabel('工作标题').fill(title)
  await form.getByLabel('时间点').fill('13:27')
  const created = waitFor('POST', '/api/work-cards')
  await form.getByRole('button', { name: '保存工作卡片' }).click()
  const response = await created
  expect(response.ok()).toBe(true)
  const { id } = await response.json()
  await openDay()
  const item = timeline.getByLabel(`查看卡片详情：${title}`)
  await expect(item).toBeVisible()
  const detail = waitFor('GET', '/api/item-detail')
  await item.click()
  expect((await detail).ok()).toBe(true)
  await expect(page.getByRole('dialog')).toContainText(title)
  await page.keyboard.press('Escape')

  await timeline.getByLabel(`删除工作卡片：${title}`).click()
  const deleted = waitFor('DELETE', `/api/work-cards/${id}`)
  await page.getByRole('alertdialog').getByRole('button', { name: /删除/ }).click()
  expect((await deleted).ok()).toBe(true)
  await expect(item).toHaveCount(0)
  await openDay()
  await expect(item).toHaveCount(0)
  expect(errors).toEqual([])
} finally {
  await browser.close()
}
