import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { installFakeWorkTrace, pageProps, reportDetail, reportMeta } from './fakeWorkTrace'
import Reports from './index'

function installHistory() {
  const daily = reportDetail({
    id: 11,
    report_date: '2027-01-05',
    source: 'manual',
    markdown: '## 今日进展\n- 完成报告工作区迁移',
  })
  const auto = reportDetail({
    id: 12,
    report_date: '2027-01-06',
    source: 'auto',
    markdown: '自动生成的日报内容',
  })
  const weekly = reportDetail({
    id: 13,
    report_date: '2027-01-08',
    report_type: 'weekly',
    start_date: '2027-01-04',
    end_date: '2027-01-10',
    source: 'manual',
    markdown: '## 本周总结\n- 迁移完成',
  })
  return installFakeWorkTrace({
    days: {
      '2027-01-05': [reportMeta({ id: 11, report_date: '2027-01-05', preview: '今日进展...' })],
      '2027-01-06': [
        reportMeta({ id: 12, report_date: '2027-01-06', source: 'auto', preview: '自动生成...' }),
      ],
      '2027-01-08': [
        reportMeta({
          id: 13,
          report_date: '2027-01-08',
          report_type: 'weekly',
          start_date: '2027-01-04',
          end_date: '2027-01-10',
          preview: '本周总结...',
        }),
      ],
    },
    details: { 11: daily, 12: auto, 13: weekly },
  })
}

describe('历史日历与已保存报告', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date(2027, 0, 5, 10, 0, 0))
  })
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('日历按来源和周报打标记，并支持切换月份与回到今天', async () => {
    const fake = installHistory()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByText('2027 年 1 月')).toBeTruthy()
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: /2027-01-05（1 份报告：手动生成）/ }),
      ).toBeTruthy(),
    )
    expect(screen.getByRole('button', { name: /2027-01-06（1 份报告：AI 自动生成）/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /2027-01-08（1 份报告：手动生成、周报）/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /2027-01-07（无报告）/ })).toBeTruthy()

    await userEvent.click(screen.getByRole('button', { name: '上个月' }))
    expect(await screen.findByText('2026 年 12 月')).toBeTruthy()
    await waitFor(() =>
      expect(
        fake.callsTo('/api/reports/calendar', 'GET').some((call) => call.query.month === '2026-12'),
      ).toBe(true),
    )

    await userEvent.click(screen.getByRole('button', { name: '今天' }))
    await waitFor(() => expect(screen.getByLabelText('报告日期')).toHaveProperty('value', '2027-01-05'))
  })

  it('点击日期后加载当天首份报告到编辑区和预览', async () => {
    const fake = installHistory()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await screen.findByRole('button', { name: /2027-01-08（1 份报告/ })
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '')

    await userEvent.click(screen.getByRole('button', { name: /2027-01-08（1 份报告/ }))

    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty(
        'value',
        '## 本周总结\n- 迁移完成',
      ),
    )
    await userEvent.click(screen.getByRole('button', { name: '预览' }))
    expect(screen.getByRole('heading', { name: '本周总结' })).toBeTruthy()
    expect(screen.getByText('2027-01-08 周报 · 手动生成')).toBeTruthy()
    expect(await fake.callsTo('/api/reports/13', 'GET')).toBeTruthy()
    expect(props.setDate).toHaveBeenCalledWith('2027-01-08')
    expect(
      screen.getByRole('button', { name: '打开 2027-01-08 周报（手动生成）' }).getAttribute('aria-current'),
    ).toBe('true')
  })

  it('历史侧栏支持收起与展开，且保留月份和编辑内容', async () => {
    installHistory()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await screen.findByRole('heading', { name: '历史日报 / 周报日历' })
    await userEvent.click(screen.getByRole('button', { name: '上个月' }))
    expect(await screen.findByText('2026 年 12 月')).toBeTruthy()

    const editor = screen.getByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 专心写作')

    const collapseBtn = screen.getByRole('button', { name: '收起历史' })
    expect(collapseBtn.getAttribute('aria-expanded')).toBe('true')
    await userEvent.click(collapseBtn)

    expect(screen.queryByRole('heading', { name: '历史日报 / 周报日历' })).toBeNull()
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 专心写作')

    const expandBtn = screen.getByRole('button', { name: '展开历史' })
    expect(expandBtn.getAttribute('aria-expanded')).toBe('false')
    await userEvent.click(expandBtn)

    expect(await screen.findByText('2026 年 12 月')).toBeTruthy()
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 专心写作')
  })

  it('当天列表展示来源、时间与摘要，点击可打开', async () => {
    const fake = installHistory()
    const { props } = pageProps({ date: '2027-01-06' })
    render(<Reports {...props} />)

    const item = await screen.findByRole('button', { name: '打开 2027-01-06 日报（AI 自动生成）' })
    expect(item.textContent).toContain('自动生成...')
    expect(item.textContent).toContain('09:30')

    await userEvent.click(item)
    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '自动生成的日报内容'),
    )
    expect(screen.getByText('2027-01-06 日报 · AI 自动生成')).toBeTruthy()
    expect(fake.callsTo('/api/reports/12', 'GET')).toHaveLength(1)
  })

  it('删除需要确认，取消时不发请求，确认后删除并刷新日历', async () => {
    const fake = installHistory()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const deleteBtn = await screen.findByRole('button', { name: '删除 2027-01-05 日报（手动生成）' })
    await userEvent.click(deleteBtn)
    expect(confirm).toHaveBeenCalledWith('确定要删除这份已保存的报告吗？删除后无法恢复。')
    expect(fake.callsTo('/api/reports/11', 'DELETE')).toHaveLength(0)

    confirm.mockReturnValue(true)
    const calendarCallsBefore = fake.callsTo('/api/reports/calendar', 'GET').length
    await userEvent.click(deleteBtn)

    await waitFor(() => expect(fake.callsTo('/api/reports/11', 'DELETE')).toHaveLength(1))
    await waitFor(() =>
      expect(fake.callsTo('/api/reports/calendar', 'GET').length).toBeGreaterThan(calendarCallsBefore),
    )
    expect(holder.messages).toContain('已删除报告')
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '删除 2027-01-05 日报（手动生成）' })).toBeNull(),
    )
    expect(screen.getByText('当日暂无已保存的日报 / 周报')).toBeTruthy()
  })

  it('删除当前打开的报告后清空编辑区', async () => {
    installHistory()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '打开 2027-01-05 日报（手动生成）' }))
    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty(
        'value',
        '## 今日进展\n- 完成报告工作区迁移',
      ),
    )

    await userEvent.click(screen.getByRole('button', { name: '删除 2027-01-05 日报（手动生成）' }))
    await waitFor(() => expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', ''))
    expect(screen.getByText('未保存日报草稿')).toBeTruthy()
  })

  it('修改日期输入通知壳层并更新周报范围', async () => {
    installHistory()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByText('2027-01-04 ~ 2027-01-10')).toBeTruthy()
    const input = screen.getByLabelText('报告日期')
    fireEvent.change(input, { target: { value: '2027-01-12' } })

    expect(props.setDate).toHaveBeenCalledWith('2027-01-12')
    expect(await screen.findByText('2027-01-11 ~ 2027-01-17')).toBeTruthy()
    expect(await screen.findByText('2027 年 1 月')).toBeTruthy()
  })

  it('当周日报引用优先手动生成并折叠同一天', async () => {
    installFakeWorkTrace({
      days: {
        '2027-01-05': [
          reportMeta({ id: 21, report_date: '2027-01-05', source: 'auto' }),
          reportMeta({ id: 22, report_date: '2027-01-05', source: 'manual' }),
        ],
        '2027-01-07': [reportMeta({ id: 23, report_date: '2027-01-07', source: 'auto' })],
        '2027-01-11': [reportMeta({ id: 24, report_date: '2027-01-11', source: 'manual' })],
      },
    })
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    expect(await screen.findByText(/2 份当周日报/)).toBeTruthy()
    expect(screen.getByTitle('2027-01-05（手动生成）')).toBeTruthy()
    expect(screen.queryByTitle('2027-01-05（AI 自动生成）')).toBeNull()
    expect(screen.getByTitle('2027-01-07（AI 自动生成）')).toBeTruthy()
    expect(screen.queryByTitle('2027-01-11（手动生成）')).toBeNull()
  })
})
