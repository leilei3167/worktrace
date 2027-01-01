import { test, expect } from '@playwright/test'

test.beforeEach(async ({page})=>{
  const response = await page.goto('/')
  expect(response?.headers()['x-worktrace-preview']).toBe('isolated')
  await expect(page.getByRole('heading',{name:'应用耗时'})).toBeVisible()
})

test('七页首屏可用，长标题不挤出窗口',async({page},info)=>{
  const errors:string[]=[]
  page.on('pageerror',error=>errors.push(error.message))
  for(const [name,content] of [['工作总览','应用耗时'],['工作时间轴','手动记录工作'],['原始记录','会话'],['AI 对话','AI 工具'],['飞书与邮件','平台'],['配置中心','AI 与日报'],['日报与周报','生成日报']]){
    await page.getByRole('button',{name,exact:true}).click()
    await expect(page.getByRole('heading',{level:1,name})).toBeVisible()
    await expect(page.getByText(content,{exact:false}).first()).toBeVisible()
    await page.evaluate(()=>document.fonts.ready)
    await page.screenshot({path:info.outputPath(`${name}.png`)})
    expect(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth), name).toBeLessThanOrEqual(1)
  }
  expect(errors).toEqual([])
})

test('查看工作产出，切换空日期并返回',async({page},info)=>{
  const item=page.getByRole('button',{name:/整理发布说明与周报草稿/})
  await item.click()
  await expect(page.getByRole('dialog')).toContainText('周报要点三条')
  await page.keyboard.press('Escape')
  await expect(item).toBeFocused()
  await page.getByLabel('总览日期').fill('2020-01-01')
  await expect(page.getByText('当天没有应用记录')).toBeVisible()
  await page.screenshot({path:info.outputPath('empty.png')})
  await page.getByText('今天',{exact:true}).click()
  await expect(item).toBeVisible()
})

test('报告无需模型也能编辑保存，提示词按日报和周报分开',async({page},info)=>{
  await page.getByText('写报告').click()
  const editor=page.getByLabel('Markdown 草稿')
  await expect(editor).toBeInViewport()
  await expect(page.getByText('生成日报',{exact:true})).toBeDisabled()
  await expect(page.getByText('生成周报',{exact:true})).toBeDisabled()
  await editor.fill('# 隔离验收报告\n\n1. 验证工作台')
  await page.getByRole('button',{name:'预览',exact:true}).click()
  await expect(page.getByRole('heading',{name:'隔离验收报告'})).toBeVisible()
  await page.getByLabel('自定义提示词').click()
  await expect(page.getByLabel('日报提示词')).toBeVisible()
  await page.getByRole('dialog').getByText('周报提示词',{exact:true}).click()
  await expect(page.getByLabel('周报提示词')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.screenshot({path:info.outputPath('editing.png')})
  const saved=page.waitForResponse(r=>r.url().endsWith('/api/reports') && r.request().method()==='POST')
  await page.getByRole('button',{name:'保存修改'}).click()
  expect((await saved).ok()).toBeTruthy()
})

test('活跃时长逐秒更新，暂停后停止计时',async({page})=>{
  let state='active'
  await page.route('**/api/dashboard**',async route=>{
    const body=await (await route.fetch()).json()
    body.summary.live_duration={is_today:true,state}
    body.summary.total_active_sec=120
    await route.fulfill({json:body})
  })
  await page.getByLabel('刷新总览').click()
  await expect(page.getByText('00:02:01',{exact:true})).toBeVisible()
  state='paused'
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  await expect(page.getByText('暂停',{exact:true})).toBeVisible()
  await expect(page.getByText('00:02:00',{exact:true})).toBeVisible()
})

test('总览加载失败后可以重试',async({page},info)=>{
  await page.route('**/api/dashboard**',route=>route.fulfill({status:503}),{times:1})
  await page.getByLabel('刷新总览').click()
  await expect(page.getByRole('alert')).toContainText('加载失败')
  await page.screenshot({path:info.outputPath('error.png')})
  await page.getByText('重试',{exact:true}).click()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('打开轨迹详情并用键盘返回',async({page})=>{
  for(const name of ['AI 对话','飞书与邮件','原始记录']) {
    await page.getByRole('button',{name,exact:true}).click()
    const row=page.getByText('查看详情 →').first()
    await row.click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
  }
})

test('手动记录落库后可从时间轴查看和删除',async({page})=>{
  await page.getByText('工作时间轴',{exact:true}).click()
  await page.getByRole('button',{name:'手动记录工作'}).click()
  await page.getByLabel('工作标题').fill('验收手动工作记录')
  await page.getByRole('button',{name:'保存工作卡片'}).click()
  const item=page.getByLabel('查看卡片详情：验收手动工作记录')
  await expect(item).toBeVisible()
  await item.click()
  await expect(page.getByRole('dialog')).toContainText('验收手动工作记录')
  await page.keyboard.press('Escape')
  await page.getByLabel('删除工作卡片：验收手动工作记录').click()
  await page.getByRole('alertdialog').getByRole('button',{name:/删除/}).click()
  await expect(item).toHaveCount(0)
})

test('配置分区、AI 来源和三步引导可达',async({page})=>{
  await page.getByRole('button',{name:'配置中心'}).click()
  await expect(page.getByRole('tab')).toHaveCount(5)
  await page.getByRole('tab',{name:'采集与工作区'}).click()
  await page.getByText('添加自定义 Agent 源').click()
  await expect(page.getByText('测试发现')).toBeVisible()
  await page.getByRole('button',{name:'取消',exact:true}).click()
  await page.getByRole('tab',{name:'常规与更新'}).click()
  await page.getByText('重新打开新手引导').click()
  const dialog=page.getByRole('dialog')
  await expect(dialog.getByText('保存并测试连通性')).toBeVisible()
  await dialog.getByText('下一步').click()
  await expect(dialog.getByText('一键检测并接入本机 MCP 客户端')).toBeVisible()
  await dialog.getByText('下一步').click()
  await expect(dialog.getByText('完成引导')).toBeVisible()
  await dialog.getByText('跳过引导').click()
  await expect(dialog).toHaveCount(0)
})
