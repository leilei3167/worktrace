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

  it('LLM 已配置时渲染日期、日历、提示词和编辑区', async () => {
    const fake = installDefaults()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByRole('button', { name: '生成日报' })).toBeTruthy()
    expect(screen.getByLabelText('报告日期')).toHaveProperty('value', '2027-01-05')
    expect(screen.getByLabelText('生成风格')).toBeTruthy()
    expect(screen.getByRole('heading', { name: '历史日报 / 周报日历' })).toBeTruthy()
    expect(screen.getByRole('heading', { name: '自定义提示词' })).toBeTruthy()
    expect(screen.getByLabelText('Markdown 草稿')).toBeTruthy()
    expect(screen.getByRole('heading', { name: '格式化预览' })).toBeTruthy()

    const calendarCall = fake.callsTo('/api/reports/calendar', 'GET')[0]
    expect(calendarCall.query.month).toBe('2027-01')
    const scopeCall = fake.callsTo('/api/reports', 'GET')[0]
    expect(scopeCall.query).toMatchObject({
      report_type: 'daily',
      start_date: '2027-01-04',
      end_date: '2027-01-10',
    })
  })

  it('未配置 LLM 时给出空态并可跳到设置页', async () => {
    installDefaults({ llmConfigured: false })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByRole('heading', { name: '尚未配置大模型（LLM）' })).toBeTruthy()
    expect(screen.queryByLabelText('Markdown 草稿')).toBeNull()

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
