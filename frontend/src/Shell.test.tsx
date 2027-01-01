import { afterEach, expect, test, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Shell from './Shell'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

test('发现更新后能直达常规与更新', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json({
        version: '1',
        privacy_paused: false,
        update: { has_update: true, latest_version: '2.0' },
      }),
    ),
  )
  render(
    <Shell>
      {(p) => (
        <span>
          {p.page} {p.query}
        </span>
      )}
    </Shell>,
  )
  await userEvent.click(await screen.findByRole('button', { name: /发现新版本 2.0/ }))
  expect(screen.getByText('settings general')).toBeTruthy()
})

test('从命令面板跳转到搜索并保护未保存内容', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json({ version: '1', privacy_paused: false })),
  )
  const user = userEvent.setup()
  render(
    <Shell>
      {(p) => (
        <button onClick={() => p.setDirty(true)}>
          编辑 {p.page} {p.query}
        </button>
      )}
    </Shell>,
  )
  await user.keyboard('{Control>}k{/Control}')
  await user.type(screen.getByRole('searchbox'), '调试{Enter}')
  await user.click(screen.getByText('编辑 records 调试'))
  vi.spyOn(window, 'confirm').mockReturnValue(false)
  await user.click(screen.getByRole('button', { name: '工作总览' }))
  expect(screen.getByText('编辑 records 调试')).toBeTruthy()
})
