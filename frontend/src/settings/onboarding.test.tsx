import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Settings, { Onboarding } from './index'
import type { PageProps } from '../shared'
import {
  callsTo,
  installFakeServer,
  makeConfig,
  makeStatus,
  makeUpdateStatus,
} from './testUtils'
import type { OnboardingState } from './types'

function onboardingState(overrides: Partial<OnboardingState> = {}): OnboardingState {
  return {
    completed: false,
    skipped: false,
    banner_dismissed: false,
    llm_configured: false,
    should_show_wizard: false,
    show_llm_banner: false,
    ...overrides,
  }
}

function setupRoutes(initialOb: OnboardingState, cfg = makeConfig()) {
  let currentCfg = cfg
  let ob = initialOb
  const server = installFakeServer({
    'GET /api/onboarding': () => ob,
    'POST /api/onboarding': (body) => {
      const patch = body as Partial<OnboardingState>
      if (patch.banner_dismissed) {
        ob = { ...ob, banner_dismissed: true, show_llm_banner: false }
      }
      if (patch.skipped) ob = { ...ob, skipped: true, show_llm_banner: true }
      if (patch.completed) {
        ob = { ...ob, completed: true, skipped: false, llm_configured: true, show_llm_banner: false }
      }
      return ob
    },
    'GET /api/config': () => currentCfg,
    'PUT /api/config': (body) => {
      currentCfg = body as typeof cfg
      return { ok: true, config: currentCfg }
    },
    'GET /api/status': () => makeStatus(),
    'GET /api/update/status': () => makeUpdateStatus(),
    'GET /api/autostart/status': () => ({
      status: 'disabled',
      enabled: false,
      can_auto_repair: false,
      message: '',
    }),
    'POST /api/llm/test': () => ({ ok: true, model: 'gpt-4o-mini' }),
    'POST /api/mcp/auto-setup': () => ({
      ok: true,
      transport: 'http',
      configured: [{ client: 'agy', status: 'updated', path: '/demo/.gemini/mcp.json' }],
      skipped: [{ client: 'codex', path: '/demo/.codex/config.toml', reason: 'not_detected' }],
      errors: [],
    }),
    'GET /api/ai-sources/tools': () => ({ tools: [], discovered: [] }),
    'GET /api/mcp-snippets': () => ({
      http_url: 'http://127.0.0.1:18765/mcp',
      stdio_command: '',
      clients: {},
      lark_mcp: { description: '', config: {} },
    }),
  })
  return { server, getConfig: () => currentCfg, getOb: () => ob }
}

function makeProps(): PageProps {
  return {
    date: '2026-01-01',
    setDate: vi.fn(),
    navigate: vi.fn(),
    refresh: 0,
    notify: vi.fn(),
    setDirty: vi.fn(),
  }
}

let user: ReturnType<typeof userEvent.setup>

beforeEach(() => {
  user = userEvent.setup()
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Onboarding wizard', () => {
  it('opens the wizard automatically on first run', async () => {
    setupRoutes(onboardingState({ should_show_wizard: true }))
    render(<Onboarding />)

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('欢迎使用 WorkTrace · 快速上手引导')).toBeTruthy()
    expect(within(dialog).getByText('1. 配置 LLM')).toBeTruthy()
    expect(within(dialog).getByText('2. 接入 MCP')).toBeTruthy()
    expect(within(dialog).getByText('3. 工作区与自启')).toBeTruthy()
    await waitFor(() =>
      expect((within(dialog).getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini'),
    )
  })

  it('stays closed when onboarding was already completed', async () => {
    setupRoutes(onboardingState({ completed: true, llm_configured: true }))
    render(<Onboarding />)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.queryByText(/尚未配置 LLM/)).toBeNull()
  })

  it('saves the entered LLM config and reports the connectivity test', async () => {
    const { server } = setupRoutes(onboardingState({ should_show_wizard: true }))
    render(<Onboarding />)
    const dialog = await screen.findByRole('dialog')
    await waitFor(() =>
      expect((within(dialog).getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini'),
    )

    const urlInput = within(dialog).getByLabelText('Base URL')
    await user.clear(urlInput)
    await user.type(urlInput, 'https://llm.example.com/v1')
    await user.type(within(dialog).getByLabelText('API Key（本地 Ollama 可留空）'), 'sk-test')
    await user.click(within(dialog).getByRole('button', { name: '保存并测试连通性' }))

    await waitFor(() => expect(screen.getByText('连接成功 (gpt-4o-mini)')).toBeTruthy())
    expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1)
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.llm.base_url).toBe('https://llm.example.com/v1')
    expect(sent.llm.api_key).toBe('sk-test')
    expect(sent.llm.enabled).toBe(true)
    expect(sent.llm.assist_extraction).toBe(true)
    expect(callsTo(server, 'POST', '/api/llm/test')).toHaveLength(1)
  })

  it('walks through MCP setup and finishes with watched dirs and auto-start', async () => {
    const { server } = setupRoutes(onboardingState({ should_show_wizard: true }))
    render(<Onboarding />)
    const dialog = await screen.findByRole('dialog')
    await waitFor(() =>
      expect((within(dialog).getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini'),
    )

    await user.click(within(dialog).getByRole('button', { name: '下一步' }))
    await user.click(
      await within(dialog).findByRole('button', { name: '一键检测并接入本机 MCP 客户端' }),
    )
    await waitFor(() => expect(within(dialog).getByText('agy: updated')).toBeTruthy())
    expect(within(dialog).getByText('codex: 未检测到，已跳过')).toBeTruthy()
    expect(callsTo(server, 'POST', '/api/mcp/auto-setup')[0].body).toEqual({
      client: 'all',
      transport: 'http',
      dry_run: false,
    })

    await user.click(within(dialog).getByRole('button', { name: '下一步' }))
    await user.type(
      within(dialog).getByLabelText('监听工作目录（每行一个本地 Git / 代码目录路径）'),
      'D:\\work\\app',
    )
    await user.click(within(dialog).getByLabelText('Windows 开机自动启动 WorkTrace'))
    await user.click(within(dialog).getByRole('button', { name: '完成引导' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.watched_dirs).toEqual(['D:\\work\\app'])
    expect(sent.server.auto_start).toBe(true)
    expect(callsTo(server, 'POST', '/api/onboarding')[0].body).toEqual({
      completed: true,
      skipped: false,
    })
    expect(screen.getByText('新手引导已完成')).toBeTruthy()
  })

  it('uses read-only MCP setup in an isolated candidate', async () => {
    const { server } = setupRoutes(onboardingState({ should_show_wizard: true }))
    server.routes['GET /api/mcp-snippets'] = () => ({
      auto_setup_available: false,
      http_url: 'http://127.0.0.1:23456/mcp',
      stdio_command: '',
      clients: {},
    })
    render(<Onboarding />)
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: '下一步' }))
    expect(await within(dialog).findByText('http://127.0.0.1:23456/mcp')).toBeTruthy()
    const action = within(dialog).getByRole<HTMLButtonElement>('button', { name: '一键检测并接入本机 MCP 客户端' })
    expect(action.disabled).toBe(true)
    await user.click(action)
    expect(callsTo(server, 'POST', '/api/mcp/auto-setup')).toHaveLength(0)
  })

  it('repairs the autostart entry inside step 3 and keeps the checkbox in sync', async () => {
    const { server } = setupRoutes(onboardingState({ should_show_wizard: true }))
    server.routes['GET /api/autostart/status'] = () => ({
      status: 'path_mismatch',
      enabled: true,
      can_auto_repair: true,
      message: '注册表路径指向旧的 WorkTrace.exe',
    })
    server.routes['POST /api/autostart/repair'] = () => ({
      ok: true,
      repaired: true,
      status: { status: 'enabled', enabled: true, can_auto_repair: false, message: '' },
    })
    render(<Onboarding />)
    const dialog = await screen.findByRole('dialog')
    await waitFor(() =>
      expect((within(dialog).getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini'),
    )
    await user.click(within(dialog).getByRole('button', { name: '下一步' }))
    await user.click(await within(dialog).findByRole('button', { name: '下一步' }))

    await waitFor(() => expect(within(dialog).getByText('路径不一致')).toBeTruthy())
    await user.click(within(dialog).getByRole('button', { name: '一键修复' }))
    await waitFor(() => expect(within(dialog).getByText('开机自启已修复')).toBeTruthy())
    expect(within(dialog).getByText('已启用')).toBeTruthy()
    expect(
      (within(dialog).getByLabelText('Windows 开机自动启动 WorkTrace') as HTMLInputElement).checked,
    ).toBe(true)

    await user.click(within(dialog).getByRole('button', { name: '完成引导' }))
    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.server.auto_start).toBe(true)
  })

  it('skips the wizard and records the skip', async () => {
    const { server } = setupRoutes(onboardingState({ should_show_wizard: true }))
    render(<Onboarding />)
    const dialog = await screen.findByRole('dialog')
    await waitFor(() =>
      expect((within(dialog).getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini'),
    )

    await user.click(within(dialog).getByRole('button', { name: '跳过引导' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    await waitFor(() => expect(callsTo(server, 'POST', '/api/onboarding')).toHaveLength(1))
    expect(callsTo(server, 'POST', '/api/onboarding')[0].body).toEqual({ skipped: true })
    expect(screen.getByText(/尚未配置 LLM/)).toBeTruthy()
  })

  it('shows the LLM banner after onboarding and lets the user dismiss it', async () => {
    const { server } = setupRoutes(
      onboardingState({ completed: true, show_llm_banner: true, banner_dismissed: false }),
    )
    render(<Onboarding />)

    await waitFor(() => expect(screen.getByText(/不配置 LLM 生成 AI 工作卡片/)).toBeTruthy())
    await user.click(screen.getByRole('button', { name: '忽略' }))
    await waitFor(() => expect(screen.queryByText(/不配置 LLM 生成 AI 工作卡片/)).toBeNull())
    expect(callsTo(server, 'POST', '/api/onboarding')[0].body).toEqual({ banner_dismissed: true })
  })

  it('opens the wizard from the banner action', async () => {
    setupRoutes(onboardingState({ completed: true, show_llm_banner: true }))
    render(<Onboarding />)
    await waitFor(() => expect(screen.getByRole('button', { name: '去配置 LLM' })).toBeTruthy())
    await user.click(screen.getByRole('button', { name: '去配置 LLM' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByLabelText('Base URL')).toBeTruthy()
  })

  it('reopens the wizard from the settings page', async () => {
    setupRoutes(onboardingState({ completed: true, llm_configured: true }))
    render(
      <>
        <Settings {...makeProps()} />
        <Onboarding />
      </>,
    )
    await waitFor(() => expect(screen.getByRole('tab', { name: '常规与更新' })).toBeTruthy())
    await waitFor(() => expect(screen.queryByText('加载配置中...')).toBeNull())
    await user.click(screen.getByRole('tab', { name: '常规与更新' }))
    await user.click(screen.getByRole('button', { name: '重新打开新手引导' }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('欢迎使用 WorkTrace · 快速上手引导')).toBeTruthy()
    await waitFor(() =>
      expect((within(dialog).getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini'),
    )
  })
})
