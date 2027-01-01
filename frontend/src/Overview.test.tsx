import { expect, test, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Overview from './Overview'

test('按所选日期显示工作，打开卡片并用 Esc 返回', async () => {
  const user = userEvent.setup()
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json({
        date: '2026-06-01',
        status: { collectors: {} },
        summary: {
          total_active_sec: 3600,
          total_afk_sec: 0,
          top_apps: [],
          ai_sessions: [],
          git_commits: [],
          im_activities: { total: 7, by_platform: {} },
        },
        work_cards: [
          { id: 1, title: '审阅日报', summary: '检查数据', start_time: '10:00', key_outputs: ['完成校对'] },
        ],
      }),
    ),
  )
  render(<Overview date="2026-06-01" refresh={0} navigate={vi.fn()} setDate={vi.fn()} />)
  const card = await screen.findByRole('button', { name: /审阅日报/ })
  expect(fetch).toHaveBeenCalledWith('/api/dashboard?date=2026-06-01', expect.anything())
  expect(screen.getByText('7')).toBeTruthy()
  await user.click(card)
  expect(screen.getByRole('dialog').textContent).toContain('完成校对')
  await user.keyboard('{Escape}')
  expect(document.activeElement).toBe(card)
})
