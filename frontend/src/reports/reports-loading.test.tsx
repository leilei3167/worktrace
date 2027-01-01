import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { installFakeWorkTrace, pageProps, reportDetail, reportMeta } from './fakeWorkTrace'
import Reports from './index'

function installDefaults(overrides: Parameters<typeof installFakeWorkTrace>[0] = {}) {
  const detail = reportDetail({ id: 11, report_date: '2027-01-05' })
  return installFakeWorkTrace({
    days: { '2027-01-05': [reportMeta({ id: 11, report_date: '2027-01-05' })] },
    details: { 11: detail },
    ...overrides,
  })
}

describe('报告工作区加载', () => {
  beforeEach(() => {
    localStorage.clear()
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('LLM 已配置时渲染紧凑工具栏、可收起历史侧栏、编辑区，并可打开提示词抽屉', async () => {
    const fake = installDefaults()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByRole('button', { name: '生成日报' })).toBeTruthy()
    expect(screen.getByLabelText('报告日期')).toHaveProperty('value', '2027-01-05')
    expect(screen.getByLabelText('生成风格')).toBeTruthy()
    expect(screen.getByRole('heading', { name: '历史日报 / 周报日历' })).toBeTruthy()
    expect(screen.getByLabelText('Markdown 草稿')).toBeTruthy()
    expect(screen.getByRole('button', { name: '编辑' }).getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByRole('button', { name: '预览' }).getAttribute('aria-pressed')).toBe('false')
    expect(screen.queryByRole('dialog')).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: '自定义提示词' }))
    expect(await screen.findByRole('dialog', { name: '自定义提示词' })).toBeTruthy()

    const calendarCall = fake.callsTo('/api/reports/calendar', 'GET')[0]
    expect(calendarCall.query.month).toBe('2027-01')
    const scopeCall = fake.callsTo('/api/reports', 'GET')[0]
    expect(scopeCall.query).toMatchObject({
      report_type: 'daily',
      start_date: '2027-01-04',
      end_date: '2027-01-10',
    })
  })

  it('未配置 LLM 时仍可编辑保存和复制历史，仅禁用生成并提供去配置入口', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    const fake = installDefaults({
      llmConfigured: false,
      details: {
        11: reportDetail({
          id: 11,
          report_date: '2027-01-05',
          markdown: '## 历史日报正文',
        }),
      },
    })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const dailyBtn = (await screen.findByRole('button', { name: '生成日报' })) as HTMLButtonElement
    const weeklyBtn = screen.getByRole('button', { name: '生成周报' }) as HTMLButtonElement
    expect(dailyBtn.disabled).toBe(true)
    expect(weeklyBtn.disabled).toBe(true)
    expect(screen.getByText(/尚未配置大模型（LLM）/)).toBeTruthy()

    await userEvent.click(
      await screen.findByRole('button', { name: '打开 2027-01-05 日报（手动生成）' }),
    )
    const editor = screen.getByLabelText('Markdown 草稿')
    await waitFor(() => expect(editor).toHaveProperty('value', '## 历史日报正文'))

    await userEvent.click(screen.getByRole('button', { name: '一键复制' }))
    expect(writeText).toHaveBeenCalledWith('## 历史日报正文')
    expect(holder.messages).toContain('报告内容已复制到剪贴板')

    await userEvent.type(editor, '\n- 补充内容')
    await userEvent.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(fake.callsTo('/api/reports/11', 'PUT')).toHaveLength(1))
    expect(fake.callsTo('/api/report/generate-llm-stream', 'POST')).toHaveLength(0)

    await userEvent.click(screen.getByRole('button', { name: '前往配置中心设置 LLM' }))
    expect(holder.navigated).toEqual(['settings'])
  })

  it('加载失败时保留布局并给出重试', async () => {
    installDefaults({ failRoutes: ['GET /api/report'] })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(holder.messages.some((m) => m.includes('加载报表状态失败'))).toBe(true)

    vi.unstubAllGlobals()
    installDefaults()
    await userEvent.click(screen.getByRole('button', { name: '重试' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '生成日报' })).toBeTruthy())
  })
})
