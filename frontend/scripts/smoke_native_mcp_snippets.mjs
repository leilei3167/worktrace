import { chromium, expect } from '@playwright/test'

const [baseUrl] = process.argv.slice(2)
const browser = await chromium.launch()
try {
  const page = await browser.newPage({ viewport: { width: 1100, height: 780 } })
  const errors = []
  let autoSetupPosts = 0
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/mcp/auto-setup') autoSetupPosts += 1
  })
  expect((await page.goto(baseUrl))?.ok()).toBe(true)
  await page.getByRole('button', { name: '配置中心' }).click()
  const loaded = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/mcp-snippets')
  await page.getByRole('tab', { name: 'MCP 接入' }).click()
  const response = await loaded
  expect(response.ok()).toBe(true)
  const snippets = await response.json()
  const pane = page.getByRole('tabpanel')
  const worktrace = pane.locator('pre').first()
  const feishu = pane.locator('pre').last()
  const endpoint = new URL('mcp', baseUrl).href
  await expect(pane.getByText(endpoint, { exact: true })).toBeVisible()
  await expect(worktrace).toContainText(endpoint)
  await expect(pane.getByText('候选版不会扫描或写入本机客户端配置。')).toBeVisible()
  await expect(pane.getByRole('button', { name: '一键自动配置本机 AI 客户端' })).toBeDisabled()
  await expect(feishu).toContainText('<FEISHU_APP_ID>')
  await expect(feishu).toContainText('<FEISHU_APP_SECRET>')
  await expect(pane).not.toContainText('synthetic-redaction-canary-for-mcp')

  await pane.getByRole('button', { name: 'stdio 本地进程' }).click()
  await pane.getByLabel('选择 MCP 客户端').selectOption('dsh')
  await expect(worktrace).toContainText('--data-dir')
  expect(JSON.parse(await worktrace.innerText())).toEqual(snippets.clients.dsh.stdio)
  expect(autoSetupPosts).toBe(0)
  expect(errors).toEqual([])
} finally {
  await browser.close()
}
