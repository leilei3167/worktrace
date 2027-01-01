import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { installFakeWorkTrace, pageProps, reportDetail, reportMeta } from './fakeWorkTrace'
import Reports from './index'

function installEditing(overrides: Parameters<typeof installFakeWorkTrace>[0] = {}) {
  const detail = reportDetail({
    id: 31,
    report_date: '2027-01-05',
    source: 'auto',
    markdown: '## 自动日报\n- 已保存内容',
  })
  return installFakeWorkTrace({
    days: { '2027-01-05': [reportMeta({ id: 31, report_date: '2027-01-05', source: 'auto' })] },
    details: { 31: detail },
    ...overrides,
  })
}

describe('草稿编辑与保存', () => {
  beforeEach(() => {
    localStorage.clear()
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('输入草稿后可切换预览查看渲染结果，并把未保存状态告诉壳层', async () => {
    installEditing()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 今日重点\n- 迁移报告页')

    expect(holder.dirty).toBe(true)
    expect(screen.getByText('未保存日报草稿')).toBeTruthy()
    expect(screen.queryByRole('heading', { name: '今日重点' })).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: '预览' }))
    expect(screen.getByRole('heading', { name: '今日重点' })).toBeTruthy()
    expect(screen.getByText('迁移报告页')).toBeTruthy()
    expect(screen.queryByLabelText('Markdown 草稿')).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: '编辑' }))
    expect(screen.getByLabelText('Markdown 草稿')).toHaveProperty('value', '## 今日重点\n- 迁移报告页')
  })

  it('预览时禁用 Markdown 远程与危险协议图片，保留安全本地相对路径', async () => {
    installEditing()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    const content = [
      '![追踪像素](https://evil.example/pixel.png)',
      '![明文外链](http://evil.example/http.png)',
      '![协议相对](//evil.example/proto.png)',
      '![混写协议](  HTTPS://evil.example/mixed.png)',
      '![内联SVG](data:image/svg+xml,<svg></svg>)',
      '![脚本图片](javascript:alert(1))',
      '![本地图示](/assets/chart.png)',
    ].join('\n\n')
    await userEvent.clear(editor)
    await userEvent.click(editor)
    await userEvent.paste(content)

    await userEvent.click(screen.getByRole('button', { name: '预览' }))

    const imgs = document.querySelectorAll('img')
    expect(imgs).toHaveLength(1)
    expect(imgs[0].getAttribute('src')).toBe('/assets/chart.png')
    expect(screen.getByText(/已禁用远程图片：追踪像素/)).toBeTruthy()
    expect(screen.getByText(/已禁用远程图片：明文外链/)).toBeTruthy()
    expect(screen.getByText(/已禁用远程图片：协议相对/)).toBeTruthy()
    expect(screen.getByText(/已禁用远程图片：混写协议/)).toBeTruthy()
    expect(screen.getByText(/已禁用远程图片：内联SVG/)).toBeTruthy()
    expect(screen.getByText(/已禁用远程图片：脚本图片/)).toBeTruthy()
  })

  it('空内容保存被拒绝且不发请求', async () => {
    const fake = installEditing()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(await screen.findByRole('button', { name: '保存修改' }))

    expect(fake.callsTo('/api/reports', 'POST')).toHaveLength(0)
    expect(holder.messages).toContain('报告内容为空，请先生成或输入内容')
  })

  it('新草稿保存为手动报告并刷新日历', async () => {
    const fake = installEditing()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 新日报\n- 完成迁移')
    const calendarCallsBefore = fake.callsTo('/api/reports/calendar', 'GET').length

    await userEvent.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(fake.callsTo('/api/reports', 'POST')).toHaveLength(1))
    expect(fake.callsTo('/api/reports', 'POST')[0].body).toMatchObject({
      report_type: 'daily',
      date: '2027-01-05',
      start_date: '2027-01-05',
      end_date: '2027-01-05',
      markdown: '## 新日报\n- 完成迁移',
      style: 'concise',
      source: 'manual',
    })
    expect(await screen.findByText('2027-01-05 日报 · 手动生成')).toBeTruthy()
    expect(holder.messages).toContain('报告修改已保存')
    expect(holder.dirty).toBe(false)
    await waitFor(() =>
      expect(fake.callsTo('/api/reports/calendar', 'GET').length).toBeGreaterThan(calendarCallsBefore),
    )
    expect(screen.queryByRole('button', { name: /2027-01-05（2 份报告/ })).toBeTruthy()
  })

  it('已保存报告再次保存走更新接口', async () => {
    const fake = installEditing()
    const { props } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(
      await screen.findByRole('button', { name: '打开 2027-01-05 日报（AI 自动生成）' }),
    )
    const editor = await screen.findByLabelText('Markdown 草稿')
    await waitFor(() => expect(editor).toHaveProperty('value', '## 自动日报\n- 已保存内容'))

    await userEvent.type(editor, '\n- 追加一行')
    await userEvent.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() => expect(fake.callsTo('/api/reports/31', 'PUT')).toHaveLength(1))
    expect(fake.callsTo('/api/reports/31', 'PUT')[0].body).toMatchObject({
      markdown: '## 自动日报\n- 已保存内容\n- 追加一行',
      source: 'manual',
    })
    expect(fake.callsTo('/api/reports', 'POST')).toHaveLength(0)
    expect(await screen.findByText('2027-01-05 日报 · 手动生成')).toBeTruthy()
  })

  it('保存失败保留草稿并提示原因', async () => {
    const fake = installEditing()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    await userEvent.click(
      await screen.findByRole('button', { name: '打开 2027-01-05 日报（AI 自动生成）' }),
    )
    const editor = await screen.findByLabelText('Markdown 草稿')
    await waitFor(() => expect(editor).toHaveProperty('value', '## 自动日报\n- 已保存内容'))
    await userEvent.type(editor, '改动')

    fake.fetchImpl.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.startsWith('/api/reports/31')) {
        return new Response('保存接口异常', { status: 500 })
      }
      return new Response(JSON.stringify({ days: {}, month: '2027-01' }), { status: 200 })
    })

    await userEvent.click(screen.getByRole('button', { name: '保存修改' }))

    await waitFor(() =>
      expect(holder.messages.some((m) => m.includes('保存报告失败'))).toBe(true),
    )
    expect(editor).toHaveProperty('value', '## 自动日报\n- 已保存内容改动')
    expect(holder.dirty).toBe(true)
  })

  it('一键复制把草稿写入剪贴板', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    installEditing()
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '复制我')
    await userEvent.click(screen.getByRole('button', { name: '一键复制' }))

    expect(writeText).toHaveBeenCalledWith('复制我')
    expect(holder.messages).toContain('报告内容已复制到剪贴板')
  })

  it('离开页面后重新进入保留未保存的草稿', async () => {
    installEditing()
    const first = pageProps({ date: '2027-01-05' })
    const view = render(<Reports {...first.props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 未保存草稿\n- 不能丢失')
    await waitFor(() => expect(first.holder.dirty).toBe(true))
    view.unmount()

    const second = pageProps({ date: '2027-01-05' })
    render(<Reports {...second.props} />)
    const restored = await screen.findByLabelText('Markdown 草稿')
    expect(restored).toHaveProperty('value', '## 未保存草稿\n- 不能丢失')
    await userEvent.click(screen.getByRole('button', { name: '预览' }))
    expect(await screen.findByRole('heading', { name: '未保存草稿' })).toBeTruthy()
    expect(second.holder.dirty).toBe(true)
  })

  it('保存成功后清除草稿存档', async () => {
    const fake = installEditing()
    const first = pageProps({ date: '2027-01-05' })
    const view = render(<Reports {...first.props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 已保存\n- 内容')
    await userEvent.click(screen.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(fake.callsTo('/api/reports', 'POST')).toHaveLength(1))
    await waitFor(() => expect(localStorage.getItem('worktrace.reports.draft.v1')).toBeNull())
    view.unmount()

    const second = pageProps({ date: '2027-01-05' })
    render(<Reports {...second.props} />)
    const fresh = await screen.findByLabelText('Markdown 草稿')
    expect(fresh).toHaveProperty('value', '')
    expect(second.holder.dirty).toBe(false)
  })

  it('有未保存草稿时打开其他报告需确认，取消则保留当前草稿', async () => {
    installEditing()
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const { props, holder } = pageProps({ date: '2027-01-05' })
    render(<Reports {...props} />)

    const editor = await screen.findByLabelText('Markdown 草稿')
    await userEvent.type(editor, '## 我的草稿')
    await userEvent.click(
      screen.getByRole('button', { name: '打开 2027-01-05 日报（AI 自动生成）' }),
    )

    expect(confirm).toHaveBeenCalledWith(
      '当前草稿有未保存修改，打开已保存报告将丢弃这些修改。是否继续？',
    )
    expect(editor).toHaveProperty('value', '## 我的草稿')

    confirm.mockReturnValue(true)
    await userEvent.click(
      screen.getByRole('button', { name: '打开 2027-01-05 日报（AI 自动生成）' }),
    )
    await waitFor(() => expect(editor).toHaveProperty('value', '## 自动日报\n- 已保存内容'))
    expect(holder.dirty).toBe(false)
  })
})
