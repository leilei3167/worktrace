import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Settings from './index'
import type { PageProps } from '../shared'

const pageReload = vi.hoisted(() => vi.fn())
vi.mock('./serverRestart', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./serverRestart')>()
  return { ...actual, reloadPage: pageReload }
})
import {
  callsTo,
  installFakeServer,
  makeConfig,
  makeStatus,
  makeUpdateStatus,
} from './testUtils'

function makeProps(overrides: Partial<PageProps> = {}): PageProps {
  return {
    date: '2026-01-01',
    setDate: vi.fn(),
    navigate: vi.fn(),
    refresh: 0,
    notify: vi.fn(),
    setDirty: vi.fn(),
    ...overrides,
  }
}

function baseRoutes(cfg = makeConfig(), saveMeta: { applied?: boolean } = {}) {
  let current = cfg
  const server = installFakeServer({
    'GET /api/config': () => current,
    'PUT /api/config': (body) => {
      current = body as typeof cfg
      return { config: current, ...saveMeta }
    },
    'GET /api/status': () => makeStatus(),
    'GET /api/update/status': () => makeUpdateStatus(),
    'GET /api/autostart/status': () => ({
      status: 'disabled',
      enabled: false,
      can_auto_repair: false,
      message: '',
    }),
    'GET /api/ai-sources/tools': () => ({ tools: [], discovered: [] }),
    'GET /api/mcp-snippets': () => ({
      http_url: 'http://127.0.0.1:18765/mcp',
      stdio_command: '"WorkTrace.exe" --mcp-stdio',
      clients: {},
      lark_mcp: { description: '', config: {} },
    }),
  })
  return { server, getCurrent: () => current }
}

async function renderSettings(props: PageProps = makeProps()) {
  const view = render(<Settings {...props} />)
  await waitFor(() => expect(screen.getByRole('tab', { name: 'AI 与日报' })).toBeTruthy())
  await waitFor(() => expect(screen.queryByText('加载配置中...')).toBeNull())
  return view
}

let user: ReturnType<typeof userEvent.setup>

beforeEach(() => {
  user = userEvent.setup()
})

afterEach(() => {
  cleanup()
  pageReload.mockClear()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Settings config round-trip', () => {
  it('loads config from the server and fills the LLM fields', async () => {
    const cfg = makeConfig()
    cfg.llm.base_url = 'https://llm.example.com/v1'
    cfg.llm.model = 'deepseek-chat'
    cfg.llm.enabled = true
    baseRoutes(cfg)
    await renderSettings()

    expect((screen.getByLabelText('Base URL') as HTMLInputElement).value).toBe(
      'https://llm.example.com/v1',
    )
    expect((screen.getByLabelText('Model') as HTMLInputElement).value).toBe('deepseek-chat')
    expect((screen.getByLabelText('启用定时 LLM 工作事件卡片提炼') as HTMLInputElement).checked).toBe(
      true,
    )
  })

  it('saves edits with PUT and keeps config fields the page never rendered', async () => {
    const { server } = baseRoutes()
    const props = makeProps()
    await renderSettings(props)

    const urlInput = screen.getByLabelText('Base URL')
    await user.clear(urlInput)
    await user.type(urlInput, 'https://new.example.com/v1')
    await user.click(screen.getByRole('button', { name: '保存配置' }))

    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.llm.base_url).toBe('https://new.example.com/v1')
    expect(sent.llm.max_stale_interval_min).toBe(45)
    expect(sent.collectors.clipboard.max_length).toBe(4000)
    expect(sent.collectors.window.heartbeat_gap_sec).toBe(30)
    expect(sent.update.repo).toBe('leilei3167/worktrace')
    expect(props.notify).toHaveBeenCalledWith('配置已保存并热重载生效')
  })

  it('reports dirty state while edited and clears it after a successful save', async () => {
    baseRoutes()
    const props = makeProps()
    await renderSettings(props)
    expect(props.setDirty).toHaveBeenLastCalledWith(false)

    await user.type(screen.getByLabelText('Model'), '-x')
    await waitFor(() => expect(props.setDirty).toHaveBeenLastCalledWith(true))
    expect(screen.getByText('有未保存的修改')).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '保存配置' }))
    await waitFor(() => expect(props.setDirty).toHaveBeenLastCalledWith(false))
    expect(screen.getByText('已保存')).toBeTruthy()
  })

  it('does not claim hot reload for a persistence-only response', async () => {
    baseRoutes(makeConfig(), { applied: false })
    const props = makeProps()
    await renderSettings(props)

    await user.type(screen.getByLabelText('Model'), '-saved')
    await user.click(screen.getByRole('button', { name: '保存配置' }))

    await waitFor(() => expect(props.notify).toHaveBeenCalledWith('配置已保存，尚未应用到当前运行'))
    expect(props.notify).not.toHaveBeenCalledWith('配置已保存并热重载生效')
  })

  it('keeps unsaved edits when switching sub-tabs and coming back', async () => {
    baseRoutes()
    await renderSettings()
    await user.type(screen.getByLabelText('Model'), '-draft')

    await user.click(screen.getByRole('tab', { name: '隐私与数据' }))
    expect(screen.getByLabelText('原始数据保留天数（超期自动清理）')).toBeTruthy()
    await user.click(screen.getByRole('tab', { name: 'AI 与日报' }))

    expect((screen.getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini-draft')
  })

  it('blocks saving when custom redaction rules are not valid JSON', async () => {
    const { server } = baseRoutes()
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '隐私与数据' }))

    const rulesBox = screen.getByLabelText('自定义正则脱敏规则（JSON 数组，含 name/pattern/replacement/enabled）')
    await user.clear(rulesBox)
    await user.type(rulesBox, '{{not json')
    expect(screen.getByText(/正则脱敏规则 JSON 格式有误/)).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '保存配置' }))
    expect(props.notify).toHaveBeenCalledWith('正则脱敏规则 JSON 格式有误')
    expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(0)
  })

  it('saves valid custom redaction rules as parsed JSON', async () => {
    const { server } = baseRoutes()
    await renderSettings()
    await user.click(screen.getByRole('tab', { name: '隐私与数据' }))

    const rulesBox = screen.getByLabelText('自定义正则脱敏规则（JSON 数组，含 name/pattern/replacement/enabled）')
    await user.clear(rulesBox)
    await user.paste(
      '[{"name":"token","pattern":"sk-[a-z]+","replacement":"[REDACTED]","enabled":true}]',
    )
    await user.click(screen.getByRole('button', { name: '保存配置' }))

    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.privacy.redaction_rules).toEqual([
      { name: 'token', pattern: 'sk-[a-z]+', replacement: '[REDACTED]', enabled: true },
    ])
  })

  it('asks for confirmation with the affected range before deleting history', async () => {
    const { server } = baseRoutes()
    server.routes['POST /api/data/delete-range'] = () => ({ deleted: { events: 3, ai_turns: 2 } })
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '隐私与数据' }))

    const start = screen.getByLabelText('开始时间') as HTMLInputElement
    const end = screen.getByLabelText('结束时间') as HTMLInputElement
    await user.type(start, '2026-01-01T09:00')
    await user.type(end, '2026-01-02T09:00')
    await user.click(screen.getByRole('button', { name: '清除该时间段数据' }))

    expect(screen.getByText(/此操作不可恢复/)).toBeTruthy()
    expect(callsTo(server, 'POST', '/api/data/delete-range')).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: '确认清除' }))
    await waitFor(() => expect(callsTo(server, 'POST', '/api/data/delete-range')).toHaveLength(1))
    const body = callsTo(server, 'POST', '/api/data/delete-range')[0].body as {
      start_iso: string
      end_iso: string
    }
    expect(new Date(body.start_iso).getTime()).toBe(new Date('2026-01-01T09:00').getTime())
    expect(new Date(body.end_iso).getTime()).toBe(new Date('2026-01-02T09:00').getTime())
    await waitFor(() => expect(props.notify).toHaveBeenCalledWith('已清除 5 条历史记录'))
  })

  it('refuses to delete a range without both timestamps', async () => {
    const { server } = baseRoutes()
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '隐私与数据' }))
    await user.click(screen.getByRole('button', { name: '清除该时间段数据' }))

    expect(props.notify).toHaveBeenCalledWith('请选择完整的开始和结束时间')
    expect(callsTo(server, 'POST', '/api/data/delete-range')).toHaveLength(0)
  })

  it('cleans expired raw data only after confirmation', async () => {
    const { server } = baseRoutes()
    server.routes['POST /api/data/cleanup'] = () => ({ deleted: { events: 7 } })
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '隐私与数据' }))

    await user.click(screen.getByRole('button', { name: '立即清理过期原始数据' }))
    expect(screen.getByText(/超过 30 天保留期/)).toBeTruthy()
    expect(callsTo(server, 'POST', '/api/data/cleanup')).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: '确认清理' }))
    await waitFor(() => expect(callsTo(server, 'POST', '/api/data/cleanup')).toHaveLength(1))
    await waitFor(() => expect(props.notify).toHaveBeenCalledWith('已清理 7 条过期原始数据'))
  })

  it('shows a load failure with retry that recovers', async () => {
    const cfg = makeConfig()
    let fail = true
    installFakeServer({
      'GET /api/config': () => cfg,
      'GET /api/status': () => makeStatus(),
      'GET /api/update/status': () => makeUpdateStatus(),
      'GET /api/onboarding': () => ({
        completed: true,
        skipped: false,
        banner_dismissed: true,
        llm_configured: true,
        should_show_wizard: false,
        show_llm_banner: false,
      }),
      'GET /api/autostart/status': () => ({
        status: 'disabled',
        enabled: false,
        can_auto_repair: false,
        message: '',
      }),
      'GET /api/ai-sources/tools': () => ({ tools: [], discovered: [] }),
      'GET /api/mcp-snippets': () => ({
        http_url: 'http://127.0.0.1:18765/mcp',
        stdio_command: '',
        clients: {},
        lark_mcp: { description: '', config: {} },
      }),
    })
    const originalFetch = globalThis.fetch
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/config' && (init?.method || 'GET') === 'GET' && fail) {
        return { ok: false, status: 500, json: async () => ({ detail: '配置服务不可用' }) } as Response
      }
      return originalFetch(input, init)
    })
    render(<Settings {...makeProps()} />)
    await waitFor(() => expect(screen.getByText(/加载配置失败/)).toBeTruthy())
    fail = false
    await user.click(screen.getByRole('button', { name: '重试' }))
    await waitFor(() =>
      expect((screen.getByLabelText('Model') as HTMLInputElement).value).toBe('gpt-4o-mini'),
    )
  })
})

describe('Settings collectors and workspace', () => {
  async function openCollectors() {
    await renderSettings()
    await user.click(screen.getByRole('tab', { name: '采集与工作区' }))
  }

  it('saves collector switches and AI agent sub-flags', async () => {
    const { server } = baseRoutes()
    await openCollectors()

    await user.click(screen.getByLabelText('剪贴板监听'))
    await user.click(screen.getByLabelText('同时记录原始英文物理按键（默认关闭，中文输入法建议保持关闭）'))
    await user.click(screen.getByLabelText('Codex'))
    await user.click(screen.getByLabelText('AI Agent 对话采集'))
    await user.click(screen.getByRole('button', { name: '保存配置' }))

    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.collectors.clipboard.enabled).toBe(false)
    expect(sent.collectors.keyboard_buffer.capture_raw_keys).toBe(true)
    expect(sent.collectors.ai_agents.codex).toBe(false)
    expect(sent.collectors.ai_agents.enabled).toBe(false)
    expect(sent.collectors.ai_agents.claude).toBe(true)
  })

  it('adds a custom AI agent source through the editor and saves it', async () => {
    const { server } = baseRoutes()
    await openCollectors()

    await user.click(screen.getByRole('button', { name: '添加自定义 Agent 源' }))
    await user.type(screen.getByLabelText('显示名称'), 'My Agent')
    await user.type(screen.getByLabelText('工具 ID（小写字母/数字/-）'), 'My Agent 01')
    await user.type(
      screen.getByLabelText('日志目录或文件路径（每行一个）'),
      '%LOCALAPPDATA%\\my-agent\\sessions',
    )
    await user.selectOptions(screen.getByLabelText('解析格式'), 'generic_jsonl')
    await user.click(screen.getByRole('button', { name: '保存规则' }))

    expect(screen.getByText(/My Agent/)).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '保存配置' }))
    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    const sources = sent.collectors.ai_agents.custom_sources
    expect(sources).toHaveLength(1)
    expect(sources[0].id).toBe('my-agent-01')
    expect(sources[0].name).toBe('My Agent')
    expect(sources[0].parser).toBe('generic_jsonl')
    expect(sources[0].paths).toEqual(['%LOCALAPPDATA%\\my-agent\\sessions'])
    expect(sources[0].include_globs).toEqual(['**/*.jsonl', '**/*.jsonl.zst', '**/*.jsonl.zstd'])
    expect(sources[0].enabled).toBe(true)
  })

  it('rejects saving a custom AI source without any path', async () => {
    baseRoutes()
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '采集与工作区' }))
    await user.click(screen.getByRole('button', { name: '添加自定义 Agent 源' }))
    await user.type(screen.getByLabelText('显示名称'), 'No Paths')
    await user.click(screen.getByRole('button', { name: '保存规则' }))

    expect(props.notify).toHaveBeenCalledWith('请填写至少一个日志路径')
    expect(screen.queryByText('No Paths', { selector: 'strong' })).toBeNull()
  })

  it('tests a custom AI source and shows the discovery summary', async () => {
    const { server } = baseRoutes()
    server.routes['POST /api/ai-sources/test'] = () => ({
      ok: true,
      tool_id: 'my-agent',
      files_matched: 4,
      detected_formats: ['generic_jsonl'],
      sessions_found: 2,
      turns_found: 9,
      sample_titles: ['修复登录超时'],
      errors: [],
    })
    await openCollectors()

    await user.click(screen.getByRole('button', { name: '添加自定义 Agent 源' }))
    await user.type(screen.getByLabelText('显示名称'), 'My Agent')
    await user.type(screen.getByLabelText('日志目录或文件路径（每行一个）'), 'C:\\logs')
    await user.click(screen.getByRole('button', { name: '测试发现' }))

    await waitFor(() => expect(screen.getByText(/发现成功/)).toBeTruthy())
    expect(screen.getByText(/命中 4 个文件/)).toBeTruthy()
    expect(screen.getByText('修复登录超时')).toBeTruthy()
    const call = callsTo(server, 'POST', '/api/ai-sources/test')[0]
    expect(call.body).toMatchObject({ id: 'my-agent', paths: ['C:\\logs'] })
  })

  it('removes a custom AI source from the saved config', async () => {
    const cfg = makeConfig()
    cfg.collectors.ai_agents.custom_sources = [
      {
        id: 'old-agent',
        name: 'Old Agent',
        enabled: true,
        parser: 'auto',
        paths: ['C:\\old'],
        include_globs: ['**/*.jsonl'],
        exclude_globs: [],
        max_file_size_mb: 50,
        field_map: {
          messages_path: '',
          role_path: '',
          content_path: '',
          user_prompt_path: '',
          assistant_reply_path: '',
          timestamp_path: '',
          workspace_path: '',
          model_path: '',
          session_id_path: '',
          title_path: '',
          user_roles: [],
          assistant_roles: [],
        },
      },
    ]
    const { server } = baseRoutes(cfg)
    await openCollectors()
    expect(screen.getByText(/Old Agent/)).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '删除' }))
    await user.click(screen.getByRole('button', { name: '保存配置' }))
    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.collectors.ai_agents.custom_sources).toEqual([])
  })

  it('toggles ignore for an auto-discovered external agent source', async () => {
    const { server } = baseRoutes()
    server.routes['GET /api/ai-sources/tools'] = () => ({
      tools: [],
      discovered: [{ id: 'cursor', root_dir: 'C:\\Users\\me\\.cursor', file_count: 3 }],
    })
    await openCollectors()

    await waitFor(() => expect(screen.getByText(/cursor \(3\)/)).toBeTruthy())
    await user.click(screen.getByRole('button', { name: '忽略' }))
    expect(screen.getByRole('button', { name: '恢复' })).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '保存配置' }))
    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.collectors.ai_agents.auto_discover_exclude).toEqual(['cursor'])
  })

  it('scans local git defaults, fills the author and adds watched dirs', async () => {
    const { server } = baseRoutes()
    server.routes['GET /api/git/defaults'] = () => ({
      detected_author: 'Zhang San',
      detected_email: 'zhangsan@example.com',
      suggested_dirs: ['D:\\work\\app', 'D:\\work\\site'],
      detected_repos: ['D:\\work\\app', 'D:\\work\\site'],
    })
    await openCollectors()

    await user.click(screen.getByRole('button', { name: '扫描本机 Git 配置与常见工作区' }))
    await waitFor(() => expect(screen.getByText(/本机 Git 用户：Zhang San <zhangsan@example.com>/)).toBeTruthy())
    expect(screen.getByText(/共检测到 2 个 Git 仓库/)).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '填入本机用户名' }))
    await user.click(screen.getByRole('button', { name: '一键添加到监听目录' }))
    await user.click(screen.getByRole('button', { name: '保存配置' }))

    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.collectors.git_commits.author_filter).toBe('Zhang San')
    expect(sent.watched_dirs).toEqual(['D:\\work\\app', 'D:\\work\\site'])
  })

  it('saves Feishu OpenAPI credentials and IMAP connection settings', async () => {
    const { server } = baseRoutes()
    await openCollectors()

    await user.click(screen.getByText('高级设置：配置飞书 OpenAPI 凭证与 IMAP 邮箱连接'))
    await user.type(screen.getByLabelText('Feishu App ID'), 'cli_123')
    await user.type(screen.getByLabelText('Feishu App Secret'), 'secret')
    await user.type(screen.getByLabelText('IMAP Host'), 'imap.example.com')
    await user.type(screen.getByLabelText('IMAP 用户名'), 'me@example.com')
    await user.type(screen.getByLabelText('IMAP 密码 / 授权码'), 'app-password')
    await user.click(screen.getByLabelText('启用 SSL/TLS'))
    await user.click(screen.getByRole('button', { name: '保存配置' }))

    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.feishu_openapi.app_id).toBe('cli_123')
    expect(sent.feishu_openapi.app_secret).toBe('secret')
    expect(sent.imap.host).toBe('imap.example.com')
    expect(sent.imap.username).toBe('me@example.com')
    expect(sent.imap.password).toBe('app-password')
    expect(sent.imap.use_ssl).toBe(false)
    expect(sent.imap.port).toBe(993)
  })
})

describe('Settings MCP access', () => {
  function mcpRoutes() {
    return baseRoutes()
  }

  function snippetsRoute(
    server: ReturnType<typeof baseRoutes>['server'],
    capabilities: { auto_setup_available?: boolean } = {},
  ) {
    server.routes['GET /api/mcp-snippets'] = () => ({
      http_url: 'http://127.0.0.1:18765/mcp',
      stdio_command: '"WorkTrace.exe" --mcp-stdio',
      clients: {
        agy: {
          label: 'Antigravity (agy)',
          streamable_http: { mcpServers: { worktrace: { type: 'http', url: 'http://127.0.0.1:18765/mcp' } } },
          stdio: { mcpServers: { worktrace: { command: 'WorkTrace.exe', args: ['--mcp-stdio'] } } },
        },
        codex: {
          label: 'Codex',
          streamable_http: { mcpServers: { worktrace: { type: 'http', url: 'http://127.0.0.1:18765/mcp' } } },
          stdio: { mcpServers: { worktrace: { command: 'codex-stdio' } } },
        },
      },
      lark_mcp: {
        description: '飞书官方 MCP 服务',
        config: { mcpServers: { 'lark-mcp': { command: 'npx' } } },
      },
      ...capabilities,
    })
  }

  it('disables client setup only when the server explicitly reports a read-only candidate', async () => {
    const { server } = mcpRoutes()
    snippetsRoute(server, { auto_setup_available: false })
    await renderSettings()
    await user.click(screen.getByRole('tab', { name: 'MCP 接入' }))

    await waitFor(() => expect(screen.getByText('候选版不会扫描或写入本机客户端配置。')).toBeTruthy())
    const setup = screen.getByRole('button', { name: '一键自动配置本机 AI 客户端' }) as HTMLButtonElement
    expect(setup.disabled).toBe(true)
    await user.click(setup)
    expect(callsTo(server, 'POST', '/api/mcp/auto-setup')).toHaveLength(0)
    expect(screen.getByText(/"type": "http"/)).toBeTruthy()
  })

  it('shows the MCP snippet for the selected client and transport', async () => {
    const { server } = mcpRoutes()
    snippetsRoute(server)
    await renderSettings()
    await user.click(screen.getByRole('tab', { name: 'MCP 接入' }))

    await waitFor(() => expect(screen.getByText(/"type": "http"/)).toBeTruthy())
    await user.click(screen.getByRole('button', { name: 'stdio 本地进程' }))
    expect(screen.getByText(/"--mcp-stdio"/)).toBeTruthy()

    await user.selectOptions(screen.getByLabelText('选择 MCP 客户端'), 'codex')
    expect(screen.getByText(/"codex-stdio"/)).toBeTruthy()
  })

  it('copies the selected MCP config JSON to the clipboard', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    const { server } = mcpRoutes()
    snippetsRoute(server)
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: 'MCP 接入' }))
    await waitFor(() => expect(screen.getByText(/"type": "http"/)).toBeTruthy())

    await user.click(screen.getByRole('button', { name: '复制配置 JSON' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1))
    expect(String(writeText.mock.calls[0][0])).toContain('127.0.0.1:18765/mcp')
    expect(props.notify).toHaveBeenCalledWith('已复制 MCP 配置 JSON')

    await user.click(screen.getByRole('button', { name: '复制飞书 MCP 配置' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2))
    expect(String(writeText.mock.calls[1][0])).toContain('lark-mcp')
  })

  it('auto-configures local MCP clients with the chosen transport and lists the outcome', async () => {
    const { server } = mcpRoutes()
    snippetsRoute(server)
    server.routes['POST /api/mcp/auto-setup'] = () => ({
      ok: true,
      transport: 'http',
      configured: [{ client: 'agy', status: 'updated', path: '/demo/.gemini/mcp.json', backup_path: '/demo/.gemini/mcp.json.bak' }],
      skipped: [{ client: 'codex', path: '/demo/.codex/config.toml', reason: 'not_detected' }],
      errors: [],
    })
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: 'MCP 接入' }))
    await waitFor(() => expect(screen.getByText(/"type": "http"/)).toBeTruthy())

    await user.click(screen.getByRole('button', { name: '一键自动配置本机 AI 客户端' }))
    await waitFor(() => expect(callsTo(server, 'POST', '/api/mcp/auto-setup')).toHaveLength(1))
    expect(callsTo(server, 'POST', '/api/mcp/auto-setup')[0].body).toEqual({
      client: 'all',
      transport: 'http',
      dry_run: false,
    })
    await waitFor(() => expect(screen.getByText(/agy: updated/)).toBeTruthy())
    expect(screen.getByText(/已备份至 \/demo\/.gemini\/mcp.json.bak/)).toBeTruthy()
    expect(screen.getByText(/codex: 未检测到本地目录，已跳过/)).toBeTruthy()
    await waitFor(() => expect(props.notify).toHaveBeenCalledWith('已自动配置 1 个 AI 客户端'))
  })

  it('uses the stdio transport for onboarding-style auto setup when selected', async () => {
    const { server } = mcpRoutes()
    snippetsRoute(server)
    server.routes['POST /api/mcp/auto-setup'] = () => ({
      ok: false,
      transport: 'stdio',
      configured: [],
      skipped: [],
      errors: [{ client: 'agy', path: '/x', error: 'PermissionError: denied' }],
    })
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: 'MCP 接入' }))
    await user.click(screen.getByRole('button', { name: 'stdio 本地进程' }))
    await user.click(screen.getByRole('button', { name: '一键自动配置本机 AI 客户端' }))

    await waitFor(() => expect(callsTo(server, 'POST', '/api/mcp/auto-setup')).toHaveLength(1))
    expect(callsTo(server, 'POST', '/api/mcp/auto-setup')[0].body).toMatchObject({
      transport: 'stdio',
    })
    await waitFor(() => expect(screen.getByText(/agy: PermissionError: denied/)).toBeTruthy())
    await waitFor(() =>
      expect(props.notify).toHaveBeenCalledWith('自动配置完成，0 个成功，1 个失败'),
    )
  })
})

describe('Settings general, autostart and updates', () => {
  async function openGeneral() {
    await renderSettings()
    await user.click(screen.getByRole('tab', { name: '常规与更新' }))
  }

  it('shows autostart status and repairs it with one click', async () => {
    const { server } = baseRoutes()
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
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '常规与更新' }))

    await waitFor(() => expect(screen.getByText('路径不一致')).toBeTruthy())
    expect(screen.getByText('注册表路径指向旧的 WorkTrace.exe')).toBeTruthy()

    await user.click(screen.getByRole('button', { name: '一键修复' }))
    await waitFor(() => expect(callsTo(server, 'POST', '/api/autostart/repair')).toHaveLength(1))
    await waitFor(() => expect(screen.getByText('已启用')).toBeTruthy())
    expect(props.notify).toHaveBeenCalledWith('已修复 Windows 开机自启路径')
    expect(
      (screen.getByLabelText('Windows 开机自动启动 WorkTrace（写入当前用户启动项）') as HTMLInputElement)
        .checked,
    ).toBe(true)
  })

  it('re-checks autostart status on demand', async () => {
    let status = 'disabled'
    const { server } = baseRoutes()
    server.routes['GET /api/autostart/status'] = () => ({
      status,
      enabled: status === 'enabled',
      can_auto_repair: false,
      message: status === 'enabled' ? '已随系统启动' : '未启用开机自启',
    })
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '常规与更新' }))
    await waitFor(() => expect(screen.getByText('未启用')).toBeTruthy())

    status = 'enabled'
    await user.click(screen.getByRole('button', { name: '重新校验' }))
    await waitFor(() => expect(screen.getByText('已启用')).toBeTruthy())
    expect(props.notify).toHaveBeenCalledWith('已随系统启动')
  })

  it('saves update schedule settings', async () => {
    const { server } = baseRoutes()
    await openGeneral()
    await user.click(screen.getByLabelText('自动检查 GitHub Release 新版本'))
    const interval = screen.getByLabelText('检查间隔（小时）')
    await user.clear(interval)
    await user.type(interval, '12')
    await user.type(screen.getByLabelText('可选 GitHub 下载加速前缀（留空直连）'), 'https://mirror.example.com/')
    await user.click(screen.getByRole('button', { name: '保存配置' }))

    await waitFor(() => expect(callsTo(server, 'PUT', '/api/config')).toHaveLength(1))
    const sent = callsTo(server, 'PUT', '/api/config')[0].body as ReturnType<typeof makeConfig>
    expect(sent.update.enabled).toBe(false)
    expect(sent.update.check_interval_hours).toBe(12)
    expect(sent.update.download_proxy_prefix).toBe('https://mirror.example.com/')
    expect(sent.server.auto_start).toBe(false)
  })

  it('checks for updates and exposes the update entry point', async () => {
    const { server } = baseRoutes()
    server.routes['POST /api/update/check'] = () => ({
      ...makeUpdateStatus(),
      state: 'update_available',
      latest_version: '0.4.0',
      has_update: true,
    })
    const props = makeProps()
    await renderSettings(props)
    await user.click(screen.getByRole('tab', { name: '常规与更新' }))
    await waitFor(() => expect(screen.getByText(/当前已是最新版本 v0.3.0/)).toBeTruthy())

    await user.click(screen.getByRole('button', { name: '立即检查更新' }))
    await waitFor(() => expect(callsTo(server, 'POST', '/api/update/check')).toHaveLength(1))
    await waitFor(() => expect(screen.getByText(/发现新版本 v0.4.0/)).toBeTruthy())
    expect(props.notify).toHaveBeenCalledWith('发现新版本 v0.4.0')
    expect(screen.getByRole('button', { name: '查看并更新' })).toBeTruthy()
  })

  it('opens the update dialog with release notes and explains source-mode limits', async () => {
    const { server } = baseRoutes()
    server.routes['GET /api/update/status'] = () => ({
      ...makeUpdateStatus(),
      state: 'update_available',
      latest_version: '0.4.0',
      has_update: true,
      can_self_update: false,
      release_notes: '- 新增配置中心\n- 修复更新流程',
      busy_tasks: [{ name: 'generate_cards' }],
    })
    await openGeneral()
    await waitFor(() => expect(screen.getByRole('button', { name: '查看并更新' })).toBeTruthy())
    await user.click(screen.getByRole('button', { name: '查看并更新' }))

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toBeTruthy()
    await waitFor(() => expect(screen.getByText('当前为源码运行模式')).toBeTruthy())
    expect(screen.getByText(/当前正在执行：generate_cards/)).toBeTruthy()
    expect(screen.getByText(/新增配置中心/)).toBeTruthy()
    expect(screen.getByText('v0.3.0 → v0.4.0')).toBeTruthy()
    const startBtn = screen.getByRole('button', { name: '源码模式不支持一键更新' }) as HTMLButtonElement
    expect(startBtn.disabled).toBe(true)

    await user.click(screen.getByRole('button', { name: '取消' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it(
    'applies an update end to end and reports success after restart',
    async () => {
      const { server } = baseRoutes()
      let statusCalls = 0
      server.routes['GET /api/update/status'] = () => {
        statusCalls += 1
        if (statusCalls <= 3) {
          return {
            ...makeUpdateStatus(),
            state: 'update_available',
            latest_version: '0.4.0',
            has_update: true,
            release_notes: '改进设置页',
          }
        }
        return {
          ...makeUpdateStatus(),
          state: 'ready_to_install',
          latest_version: '0.4.0',
          has_update: true,
          progress_pct: 100,
        }
      }
      server.routes['POST /api/update/download'] = () => ({ ok: true })
      server.routes['POST /api/update/apply'] = () => ({ ok: true, target_version: '0.4.0' })
      server.routes['GET /api/status'] = () =>
        makeStatus({ version: '0.4.0', update: { state: 'idle', has_update: false } })
      const reload = pageReload
      const props = makeProps()
      await renderSettings(props)
      await user.click(screen.getByRole('tab', { name: '常规与更新' }))
      await waitFor(() => expect(screen.getByRole('button', { name: '查看并更新' })).toBeTruthy())
      await user.click(screen.getByRole('button', { name: '查看并更新' }))
      const dialog = await screen.findByRole('dialog')
      expect(dialog).toBeTruthy()

      await user.click(screen.getByRole('button', { name: '确认并安全更新' }))
      await waitFor(
        () => expect(props.notify).toHaveBeenCalledWith('已成功更新至 v0.4.0'),
        { timeout: 4000 },
      )
      expect(callsTo(server, 'POST', '/api/update/download')).toHaveLength(1)
      expect(callsTo(server, 'POST', '/api/update/apply')).toHaveLength(1)
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1), { timeout: 2000 })
    },
    10000,
  )

  it(
    'reports a rollback when the restarted server still serves the old version',
    async () => {
      const { server } = baseRoutes()
      let statusCalls = 0
      server.routes['GET /api/update/status'] = () => {
        statusCalls += 1
        if (statusCalls <= 3) {
          return {
            ...makeUpdateStatus(),
            state: 'update_available',
            latest_version: '0.4.0',
            has_update: true,
          }
        }
        return {
          ...makeUpdateStatus(),
          state: 'ready_to_install',
          latest_version: '0.4.0',
          has_update: true,
          progress_pct: 100,
        }
      }
      server.routes['POST /api/update/download'] = () => ({ ok: true })
      server.routes['POST /api/update/apply'] = () => ({ ok: true, target_version: '0.4.0' })
      server.routes['GET /api/status'] = () =>
        makeStatus({ version: '0.3.0', update: { state: 'idle', has_update: false } })
      const originalFetch = globalThis.fetch
      let applied = false
      let failedOnce = false
      vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const method = (init?.method || 'GET').toUpperCase()
        if (url === '/api/update/apply' && method === 'POST') applied = true
        if (url === '/api/status' && applied && !failedOnce) {
          failedOnce = true
          return { ok: false, status: 503, json: async () => ({}) } as Response
        }
        return originalFetch(input, init)
      })
      const props = makeProps()
      await renderSettings(props)
      await user.click(screen.getByRole('tab', { name: '常规与更新' }))
      await waitFor(() => expect(screen.getByRole('button', { name: '查看并更新' })).toBeTruthy())
      await user.click(screen.getByRole('button', { name: '查看并更新' }))
      await screen.findByRole('dialog')
      await user.click(screen.getByRole('button', { name: '确认并安全更新' }))

      await waitFor(
        () => expect(props.notify).toHaveBeenCalledWith('更新未生效，已回滚至 v0.3.0'),
        { timeout: 6000 },
      )
      expect(screen.getByText(/已回滚至 v0\.3\.0/)).toBeTruthy()
      expect(failedOnce).toBe(true)
    },
    12000,
  )

  it(
    'reports the updater error detail when the restarted server reports a failed update',
    async () => {
      const { server } = baseRoutes()
      server.routes['POST /api/update/download'] = () => ({ ok: true })
      server.routes['POST /api/update/apply'] = () => ({ ok: true, target_version: '0.4.0' })
      server.routes['GET /api/status'] = () =>
        makeStatus({ version: '0.3.0', update: { state: 'error', last_error: '' } })
      server.routes['GET /api/update/status'] = () =>
        makeUpdateStatus({
          state: 'ready_to_install',
          latest_version: '0.4.0',
          has_update: true,
          last_error: 'replace failed',
        })
      const props = makeProps()
      await renderSettings(props)
      await user.click(screen.getByRole('tab', { name: '常规与更新' }))
      await waitFor(() => expect(screen.getByRole('button', { name: '查看并更新' })).toBeTruthy())
      await user.click(screen.getByRole('button', { name: '查看并更新' }))
      await screen.findByRole('dialog')
      await user.click(screen.getByRole('button', { name: '立即重启并完成更新' }))

      await waitFor(
        () => expect(props.notify).toHaveBeenCalledWith('更新失败：replace failed'),
        { timeout: 6000 },
      )
      expect(screen.getByText(/更新失败：replace failed/)).toBeTruthy()
    },
    12000,
  )

  it(
    'reports a failed update when the updater returns an error',
    async () => {
      const { server } = baseRoutes()
      let polled = false
      server.routes['GET /api/update/status'] = () => {
        if (polled) {
          return {
            ...makeUpdateStatus(),
            state: 'error',
            latest_version: '0.4.0',
            has_update: true,
            last_error: 'checksum mismatch',
          }
        }
        return {
          ...makeUpdateStatus(),
          state: 'update_available',
          latest_version: '0.4.0',
          has_update: true,
        }
      }
      server.routes['POST /api/update/download'] = () => {
        polled = true
        return { ok: true }
      }
      const props = makeProps()
      await renderSettings(props)
      await user.click(screen.getByRole('tab', { name: '常规与更新' }))
      await waitFor(() => expect(screen.getByRole('button', { name: '查看并更新' })).toBeTruthy())
      await user.click(screen.getByRole('button', { name: '查看并更新' }))
      await screen.findByRole('dialog')
      await user.click(screen.getByRole('button', { name: '确认并安全更新' }))

      await waitFor(
        () => expect(props.notify).toHaveBeenCalledWith('更新失败: checksum mismatch'),
        { timeout: 4000 },
      )
      expect(callsTo(server, 'POST', '/api/update/apply')).toHaveLength(0)
    },
    10000,
  )
})
