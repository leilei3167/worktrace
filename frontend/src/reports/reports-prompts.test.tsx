import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { installFakeWorkTrace, pageProps } from './fakeWorkTrace'
import Reports from './index'

const BASE_CONFIG = {
  llm: { model: 'deepseek-chat', report_prompt: '默认日报提示词', weekly_report_prompt: '默认周报提示词' },
  server: { port: 8787 },
}

function installPrompts(overrides: Parameters<typeof installFakeWorkTrace>[0] = {}) {
  return installFakeWorkTrace({
    dailyPrompt: '默认日报提示词',
    weeklyPrompt: '默认周报提示词',
    config: BASE_CONFIG,
    streamEvents: [
      { type: 'delta', content: '## 生成中' },
      { type: 'done', markdown: '## 生成中' },
    ],
    ...overrides,
  })
}

async function openPromptDialog() {
  const trigger = await screen.findByRole('button', { name: '自定义提示词' })
  await userEvent.click(trigger)
  return screen.findByRole('dialog', { name: '自定义提示词' })
}

describe('提示词编辑与每日记忆', () => {
  beforeEach(() => {
    localStorage.clear()
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('提示词抽屉按日报/周报分标签展示服务端默认值', async () => {
    installPrompts()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await openPromptDialog()
    const dailyTextarea = (await screen.findByLabelText('日报提示词')) as HTMLTextAreaElement
    await waitFor(() => expect(dailyTextarea.value).toBe('默认日报提示词'))
    expect(screen.getByRole('button', { name: '保存日报提示词' })).toBeTruthy()
    expect(screen.getByText('保存后将作为默认日报提示词持久化到配置中心')).toBeTruthy()

    await userEvent.click(screen.getByRole('button', { name: '周报提示词' }))

    const weeklyTextarea = screen.getByLabelText('周报提示词') as HTMLTextAreaElement
    expect(weeklyTextarea.value).toBe('默认周报提示词')
    expect(screen.getByRole('button', { name: '保存周报提示词' })).toBeTruthy()
    expect(screen.getByText('周报提示词留空时默认沿用日报提示词或内置周报结构')).toBeTruthy()
  })

  it('预设按钮填充对应提示词并切换标签', async () => {
    installPrompts()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await openPromptDialog()
    const textarea = (await screen.findByLabelText('日报提示词')) as HTMLTextAreaElement
    await waitFor(() => expect(textarea.value).toBe('默认日报提示词'))

    await userEvent.click(screen.getByRole('button', { name: '成果导向周报' }))
    expect(screen.getByLabelText('周报提示词')).toBeTruthy()
    expect((screen.getByLabelText('周报提示词') as HTMLTextAreaElement).value).toContain('本周核心交付与量化成果')
    expect(holder.messages).toContain('已填充「成果导向周报」提示词')

    await userEvent.click(screen.getByRole('button', { name: '标准研发日报' }))
    expect((screen.getByLabelText('日报提示词') as HTMLTextAreaElement).value).toContain('今日核心进展')
    expect(holder.messages).toContain('已填充「标准研发日报」提示词')

    await userEvent.click(screen.getByRole('button', { name: '极简三点式' }))
    expect((screen.getByLabelText('日报提示词') as HTMLTextAreaElement).value).toContain('已完成')
  })

  it('保存日报提示词合并写入配置且不覆盖其他设置', async () => {
    const fake = installPrompts()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await openPromptDialog()
    const textarea = await screen.findByLabelText('日报提示词')
    await waitFor(() => expect(textarea).toHaveProperty('value', '默认日报提示词'))
    await userEvent.clear(textarea)
    await userEvent.type(textarea, '按项目分组输出')
    await userEvent.click(screen.getByRole('button', { name: '保存日报提示词' }))

    await waitFor(() => expect(fake.callsTo('/api/config', 'PUT')).toHaveLength(1))
    expect(fake.callsTo('/api/config', 'PUT')[0].body).toMatchObject({
      llm: {
        model: 'deepseek-chat',
        report_prompt: '按项目分组输出',
        weekly_report_prompt: '默认周报提示词',
      },
      server: { port: 8787 },
    })
    expect(holder.messages).toContain('默认日报提示词已保存')
  })

  it('保存周报提示词只改周报字段并提示', async () => {
    const fake = installPrompts()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await openPromptDialog()
    await screen.findByLabelText('日报提示词')
    await userEvent.click(screen.getByRole('button', { name: '周报提示词' }))
    const textarea = screen.getByLabelText('周报提示词')
    await userEvent.clear(textarea)
    await userEvent.type(textarea, '按目标完成度输出')
    await userEvent.click(screen.getByRole('button', { name: '保存周报提示词' }))

    await waitFor(() => expect(fake.callsTo('/api/config', 'PUT')).toHaveLength(1))
    expect(fake.callsTo('/api/config', 'PUT')[0].body).toMatchObject({
      llm: { report_prompt: '默认日报提示词', weekly_report_prompt: '按目标完成度输出' },
    })
    expect(holder.messages).toContain('默认周报提示词已保存')
  })

  it('保存提示词失败时保留输入并提示', async () => {
    const fake = installPrompts({ failRoutes: ['PUT /api/config'] })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await openPromptDialog()
    const textarea = await screen.findByLabelText('日报提示词')
    await waitFor(() => expect(textarea).toHaveProperty('value', '默认日报提示词'))
    await userEvent.type(textarea, '补充要求')
    await userEvent.click(screen.getByRole('button', { name: '保存日报提示词' }))

    await waitFor(() => expect(holder.messages.some((m) => m.includes('保存提示词失败'))).toBe(true))
    expect(fake.callsTo('/api/config', 'PUT')).toHaveLength(1)
    expect(fake.state.config.llm?.report_prompt).toBe('默认日报提示词')
    expect(textarea).toHaveProperty('value', '默认日报提示词补充要求')
  })

  it('提示词抽屉支持 Esc 与关闭按钮关闭，且保留未保存内容', async () => {
    installPrompts()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await openPromptDialog()
    const textarea = await screen.findByLabelText('日报提示词')
    await waitFor(() => expect(textarea).toHaveProperty('value', '默认日报提示词'))
    await userEvent.type(textarea, ' 保留草稿')
    expect(holder.dirty).toBe(true)

    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(holder.dirty).toBe(true)

    await openPromptDialog()
    expect(screen.getByLabelText('日报提示词')).toHaveProperty('value', '默认日报提示词 保留草稿')
    await userEvent.click(screen.getByRole('button', { name: '关闭提示词' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(holder.dirty).toBe(true)
  })

  it('未保存的提示词在离开页面后保留', async () => {
    installPrompts()
    const first = pageProps({ date: '2027-01-05' })
    const view = render(<Reports {...first.props} />)

    await openPromptDialog()
    const textarea = await screen.findByLabelText('日报提示词')
    await waitFor(() => expect(textarea).toHaveProperty('value', '默认日报提示词'))
    await userEvent.type(textarea, ' 注意量化')
    await waitFor(() => expect(first.holder.dirty).toBe(true))
    view.unmount()

    const second = pageProps({ date: '2027-01-05' })
    render(<Reports {...second.props} />)
    await openPromptDialog()
    const restored = await screen.findByLabelText('日报提示词')
    expect(restored).toHaveProperty('value', '默认日报提示词 注意量化')
    expect(second.holder.dirty).toBe(true)
  })

  it('生成报告时带上当前编辑中的提示词', async () => {
    const fake = installPrompts()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await openPromptDialog()
    const textarea = await screen.findByLabelText('日报提示词')
    await waitFor(() => expect(textarea).toHaveProperty('value', '默认日报提示词'))
    await userEvent.clear(textarea)
    await userEvent.type(textarea, '只写关键产出')
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    vi.spyOn(window, 'confirm').mockReturnValue(true)

    await userEvent.click(screen.getByRole('button', { name: '生成周报' }))

    await waitFor(() =>
      expect(fake.callsTo('/api/report/generate-llm-stream', 'POST')).toHaveLength(1),
    )
    expect(fake.callsTo('/api/report/generate-llm-stream', 'POST')[0].body).toMatchObject({
      report_type: 'weekly',
      custom_prompt: '默认周报提示词',
    })
  })

  it('写入每日记忆调用后端接口并提示路径', async () => {
    const fake = installPrompts({ memoryPath: 'C:/WorkTrace/memory/2027-01-05.md' })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '写入每日记忆 Markdown' }))

    await waitFor(() => expect(fake.callsTo('/api/memory/write', 'POST')).toHaveLength(1))
    expect(fake.callsTo('/api/memory/write', 'POST')[0].body).toEqual({ date: '2027-01-05' })
    expect(holder.messages).toContain('已写入每日记忆: C:/WorkTrace/memory/2027-01-05.md')
  })

  it('写入每日记忆失败时提示原因', async () => {
    installPrompts({ failRoutes: ['POST /api/memory/write'] })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '写入每日记忆 Markdown' }))

    await waitFor(() =>
      expect(holder.messages.some((m) => m.includes('写入每日记忆失败'))).toBe(true),
    )
  })
})
