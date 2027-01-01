import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { installFakeWorkTrace, pageProps, reportDetail, reportMeta } from './fakeWorkTrace'
import Reports from './index'

const FINAL_MARKDOWN = '## 今日进展\n- 完成报告页流式生成'

function streamingEvents() {
  return [
    {
      type: 'stage',
      stage: 'aggregating',
      message: '正在汇总本地工作轨迹、AI 对话与飞书记录...',
    },
    { type: 'delta', content: '## 今日进展\n' },
    { type: 'delta', content: '- 完成报告页流式生成' },
    {
      type: 'done',
      markdown: FINAL_MARKDOWN,
      saved_report_id: 55,
      source: 'manual',
      report_date: '2027-01-05',
      report_type: 'daily',
      char_count: FINAL_MARKDOWN.length,
    },
  ]
}

describe('报告流式生成', () => {
  beforeEach(() => {
    localStorage.clear()
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('流式输出写入草稿和预览，完成后自动保存并刷新日历', async () => {
    const fake = installFakeWorkTrace({ streamEvents: streamingEvents() })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const dailyBtn = await screen.findByRole('button', { name: '生成日报' })
    await userEvent.click(dailyBtn)

    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', FINAL_MARKDOWN),
    )
    const request = fake.callsTo('/api/report/generate-llm-stream', 'POST')[0]
    expect(request.body).toMatchObject({
      report_type: 'daily',
      date: '2027-01-05',
      style: 'concise',
      custom_prompt: '默认日报提示词',
      save_prompt: false,
    })

    expect(await screen.findByText('2027-01-05 日报 · 手动生成')).toBeTruthy()
    await userEvent.click(screen.getByRole('button', { name: '预览' }))
    expect(screen.getByRole('heading', { name: '今日进展' })).toBeTruthy()
    expect(holder.messages).toContain('日报生成成功并已自动保存')
    await waitFor(() => expect(screen.queryByText('正在汇总本地工作轨迹、AI 对话与飞书记录...')).toBeNull())
    await waitFor(() =>
      expect(fake.callsTo('/api/reports/calendar', 'GET').some((call) => call.query.month === '2027-01')).toBe(
        true,
      ),
    )
    expect(screen.getByRole('button', { name: /2027-01-05（1 份报告/ })).toBeTruthy()
  })

  it('流式期间显示阶段与字数并禁用生成按钮', async () => {
    const fake = installFakeWorkTrace({ streamEvents: streamingEvents(), streamHold: true })
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const dailyBtn = await screen.findByRole('button', { name: '生成日报' })
    await userEvent.click(dailyBtn)

    await waitFor(() => expect(fake.held.length).toBe(1))
    expect((screen.getByRole('button', { name: '生成周报' }) as HTMLButtonElement).disabled).toBe(true)

    fake.held[0].push({ type: 'stage', stage: 'generating', message: '正在调用模型流式生成日报...' })

    expect(await screen.findByText('正在调用模型流式生成日报...')).toBeTruthy()
    expect(screen.getByRole('button', { name: /生成日报/ }).textContent).toContain('正在生成日报')

    fake.held[0].push({ type: 'delta', content: '## 半成品' })

    await waitFor(() =>
      expect(
        screen.getByText(`大模型流式生成中 · 已输出 ${'## 半成品'.length} 字`),
      ).toBeTruthy(),
    )
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 半成品')
  })

  it('停止生成时保留已输出内容', async () => {
    const fake = installFakeWorkTrace({ streamEvents: streamingEvents(), streamHold: true })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '生成日报' }))
    await waitFor(() => expect(fake.held.length).toBe(1))
    fake.held[0].push({ type: 'delta', content: '## 已输出片段' })
    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 已输出片段'),
    )

    await userEvent.click(screen.getByRole('button', { name: '停止生成' }))

    await waitFor(() =>
      expect(holder.messages).toContain(`已停止生成，保留已输出的 ${'## 已输出片段'.length} 字`),
    )
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 已输出片段')
    expect(screen.queryByRole('button', { name: '停止生成' })).toBeNull()
    expect((screen.getByRole('button', { name: '生成日报' }) as HTMLButtonElement).disabled).toBe(false)
  })

  it('生成失败时保留原有草稿并允许重试', async () => {
    const fake = installFakeWorkTrace({
      streamEvents: [
        { type: 'stage', message: '正在调用模型流式生成日报...' },
        { type: 'error', message: '模型连接超时' },
      ],
      days: { '2027-01-05': [reportMeta({ id: 41, report_date: '2027-01-05' })] },
      details: { 41: reportDetail({ id: 41, report_date: '2027-01-05', markdown: '## 原草稿\n- 保留我' }) },
    })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '保存修改' }))
    expect(holder.messages).toContain('报告内容为空，请先生成或输入内容')

    await userEvent.click(screen.getByRole('button', { name: '生成日报' }))

    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.getByText(/模型连接超时/)).toBeTruthy()
    expect(holder.messages.some((m) => m.includes('LLM 生成报告失败'))).toBe(true)
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '')

    fake.state.streamEvents = streamingEvents()
    await userEvent.click(screen.getByRole('button', { name: '重试' }))

    await waitFor(() =>
      expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', FINAL_MARKDOWN),
    )
    expect(screen.queryByRole('alert')).toBeNull()
    expect(holder.messages).toContain('日报生成成功并已自动保存')
  })

  it('生成失败后恢复生成前的未保存草稿', async () => {
    installFakeWorkTrace({
      streamEvents: [
        { type: 'stage', message: '正在调用模型流式生成日报...' },
        { type: 'error', message: '网络中断' },
      ],
    })
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 手写草稿')
    await userEvent.click(screen.getByRole('button', { name: '生成日报' }))

    expect(await screen.findByRole('alert')).toBeTruthy()
    await waitFor(() => expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 手写草稿'))
  })

  it('有未保存草稿时生成需确认，取消则不发请求', async () => {
    const fake = installFakeWorkTrace({ streamEvents: streamingEvents() })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 未保存')
    await userEvent.click(screen.getByRole('button', { name: '生成周报' }))

    expect(confirm).toHaveBeenCalledWith('生成新报告会替换当前未保存的草稿，是否继续？')
    expect(fake.callsTo('/api/report/generate-llm-stream', 'POST')).toHaveLength(0)
    expect(editor).toHaveProperty('value', '## 未保存')
  })

  it('周报生成成功提示参考了当周日报数量', async () => {
    const fake = installFakeWorkTrace({ streamEvents: streamingEvents() })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '生成周报' }))

    await waitFor(() =>
      expect(holder.messages).toContain('周报生成成功并已自动保存'),
    )
    expect(fake.callsTo('/api/report/generate-llm-stream', 'POST')[0].body).toMatchObject({
      report_type: 'weekly',
    })

    fake.state.streamEvents = [
      { type: 'stage', message: '正在生成周报...' },
      { type: 'delta', content: '## 周报' },
      {
        type: 'done',
        markdown: '## 周报',
        saved_report_id: 56,
        source: 'manual',
        report_date: '2027-01-10',
        report_type: 'weekly',
        referenced_daily_count: 3,
      },
    ]
    await userEvent.click(screen.getByRole('button', { name: '生成周报' }))
    await waitFor(() =>
      expect(holder.messages).toContain('周报生成成功并已自动保存（已参考当周 3 份日报）'),
    )
  })

  it('生成接口返回错误状态时保留草稿并提示', async () => {
    installFakeWorkTrace({ streamStatus: 500, streamRawBody: '模型网关错误' })
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 保留内容')
    vi.spyOn(window, 'confirm').mockReturnValue(true)

    await userEvent.click(screen.getByRole('button', { name: '生成日报' }))

    expect(await screen.findByRole('alert')).toBeTruthy()
    expect(screen.getByText(/模型网关错误/)).toBeTruthy()
    expect(holder.messages.some((m) => m.includes('LLM 生成报告失败'))).toBe(true)
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 保留内容')
  })
})
