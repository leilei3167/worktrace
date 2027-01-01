import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { saveDraft } from './draft'
import { installFakeWorkTrace, pageProps, reportMeta } from './fakeWorkTrace'
import Reports from './index'

describe('工作区联动与边界', () => {
  beforeEach(() => {
    localStorage.clear()
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('只改提示词时打开报告不弹确认，提示词改动保留', async () => {
    const fake = installFakeWorkTrace({
      days: { '2027-01-05': [reportMeta({ id: 71, report_date: '2027-01-05' })] },
      details: {
        71: {
          ...reportMeta({ id: 71, report_date: '2027-01-05' }),
          markdown: '## 已保存日报',
        },
      },
    })
    const confirm = vi.spyOn(window, 'confirm')
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '自定义提示词' }))
    const prompt = await screen.findByLabelText('日报提示词')
    await waitFor(() => expect(prompt).toHaveProperty('value', '默认日报提示词'))
    await userEvent.type(prompt, ' 补充')
    expect(holder.dirty).toBe(true)
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    await userEvent.click(screen.getByRole('button', { name: '打开 2027-01-05 日报（手动生成）' }))

    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 已保存日报'),
    )
    expect(confirm).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: '自定义提示词' }))
    expect(await screen.findByLabelText('日报提示词')).toHaveProperty('value', '默认日报提示词 补充')
    expect(holder.dirty).toBe(true)
    expect(fake.callsTo('/api/reports/71', 'GET')).toHaveLength(1)
  })

  it('壳层刷新信号触发重新加载状态与日历', async () => {
    const fake = installFakeWorkTrace()
    const { props } = pageProps({ date: '2027-01-05' })
    const view = render(<Reports {...props} />)
    await screen.findByRole('button', { name: '生成日报' })
    const reportCalls = fake.callsTo('/api/report', 'GET').length
    const calendarCalls = fake.callsTo('/api/reports/calendar', 'GET').length

    view.rerender(<Reports {...props} refresh={1} />)

    await waitFor(() => expect(fake.callsTo('/api/report', 'GET').length).toBeGreaterThan(reportCalls))
    await waitFor(() =>
      expect(fake.callsTo('/api/reports/calendar', 'GET').length).toBeGreaterThan(calendarCalls),
    )
  })

  it('风格选择传给报告上下文请求并写入新保存的报告', async () => {
    const fake = installFakeWorkTrace()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.selectOptions(await screen.findByLabelText('生成风格'), 'detailed')
    await waitFor(() =>
      expect(
        fake.callsTo('/api/report', 'GET').some((call) => call.query.style === 'detailed'),
      ).toBe(true),
    )

    const editor = screen.getByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 详细日报')
    await userEvent.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(fake.callsTo('/api/reports', 'POST')).toHaveLength(1))
    expect(fake.callsTo('/api/reports', 'POST')[0].body).toMatchObject({ style: 'detailed' })
  })

  it('中途停止的周报按周一到周日范围保存', async () => {
    const fake = installFakeWorkTrace({ streamEvents: [], streamHold: true })
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '生成周报' }))
    await waitFor(() => expect(fake.held.length).toBe(1))
    fake.held[0].push({ type: 'delta', content: '## 周报半成品' })
    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 周报半成品'),
    )
    await userEvent.click(screen.getByRole('button', { name: '停止生成' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: '停止生成' })).toBeNull())

    await userEvent.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(fake.callsTo('/api/reports', 'POST')).toHaveLength(1))
    expect(fake.callsTo('/api/reports', 'POST')[0].body).toMatchObject({
      report_type: 'weekly',
      date: '2027-01-05',
      start_date: '2027-01-04',
      end_date: '2027-01-10',
      markdown: '## 周报半成品',
    })
  })

  it('草稿里没有提示词改动时仍用服务端默认提示词', async () => {
    installFakeWorkTrace({ dailyPrompt: '服务端日报提示词', weeklyPrompt: '服务端周报提示词' })
    saveDraft({
      markdown: '## 只有正文草稿',
      baseline: '',
      activeId: null,
      activeMeta: null,
      reportType: 'daily',
      style: 'concise',
      selectedDate: '2027-01-05',
      promptTab: 'daily',
      prompts: { daily: '', weekly: '' },
      promptBaseline: { daily: '', weekly: '' },
    })

    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByLabelText('Markdown 草稿')).toHaveProperty('value', '## 只有正文草稿')
    await userEvent.click(screen.getByRole('button', { name: '自定义提示词' }))
    const textarea = await screen.findByLabelText('日报提示词')
    await waitFor(() => expect(textarea).toHaveProperty('value', '服务端日报提示词'))
  })

  it('恢复草稿时把壳层日期对齐到草稿所在日期', async () => {
    installFakeWorkTrace({
      days: {
        '2027-01-08': [
          reportMeta({ id: 61, report_date: '2027-01-08', report_type: 'weekly', source: 'auto' }),
        ],
      },
    })
    saveDraft({
      markdown: '## 上次没写完的周报',
      baseline: '## 上一次保存的周报',
      activeId: 61,
      activeMeta: reportMeta({
        id: 61,
        report_date: '2027-01-08',
        report_type: 'weekly',
        source: 'auto',
      }),
      reportType: 'weekly',
      style: 'detailed',
      selectedDate: '2027-01-08',
      promptTab: 'weekly',
      prompts: { daily: '日报草稿', weekly: '周报草稿' },
      promptBaseline: { daily: '默认日报提示词', weekly: '默认周报提示词' },
    })

    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    expect(editor).toHaveProperty('value', '## 上次没写完的周报')
    expect(props.setDate).toHaveBeenCalledWith('2027-01-08')
    expect(screen.getByLabelText('报告日期')).toHaveProperty('value', '2027-01-08')
    expect(screen.getByLabelText('生成风格')).toHaveProperty('value', 'detailed')
    expect(screen.getByText('2027-01-08 周报 · AI 自动生成')).toBeTruthy()
    expect(screen.getByText('2027 年 1 月')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: '自定义提示词' }))
    expect(await screen.findByLabelText('周报提示词')).toHaveProperty('value', '周报草稿')
  })
})
