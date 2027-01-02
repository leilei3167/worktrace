import { useCallback, useEffect, useState } from 'react'
import { apiGet, apiPost } from '../api'
import type { McpSetupResult, McpSnippets, SetupItem } from '../types'
import { Field, Note, Panel, SubSection } from '../ui'

type McpMode = 'streamable_http' | 'stdio'

const CLIENTS: { value: string; label: string }[] = [
  { value: 'agy', label: 'Antigravity (agy)' },
  { value: 'codex', label: 'Codex' },
  { value: 'dsh', label: 'DSH' },
  { value: 'claude_desktop', label: 'Claude Desktop' },
]

function describeConfigured(item: SetupItem): string {
  const backup = item.backup_path ? `，已备份至 ${item.backup_path}` : ''
  return `${item.client}: ${item.status} (${item.path}${backup})`
}

function describeSkipped(item: SetupItem): string {
  return `${item.client}: 未检测到本地目录，已跳过 (${item.path})`
}

function describeError(item: SetupItem): string {
  return `${item.client}: ${item.error} (${item.path})`
}

export function McpSection({
  notify,
  refreshToken,
}: {
  notify: (message: string) => void
  refreshToken: number
}) {
  const [snippets, setSnippets] = useState<McpSnippets | null>(null)
  const [mode, setMode] = useState<McpMode>('streamable_http')
  const [client, setClient] = useState('agy')
  const [setupResult, setSetupResult] = useState<McpSetupResult | null>(null)
  const [setupBusy, setSetupBusy] = useState(false)

  const loadSnippets = useCallback(async () => {
    try {
      const data = await apiGet<McpSnippets>('/api/mcp-snippets')
      setSnippets(data)
    } catch (err) {
      notify(`加载 MCP 配置失败: ${(err as Error).message}`)
    }
  }, [notify])

  useEffect(() => {
    void loadSnippets()
  }, [loadSnippets, refreshToken])

  const entry = snippets?.clients?.[client]
  const snippetObj = (mode === 'stdio' ? entry?.stdio : entry?.streamable_http) ?? null
  const snippetText = snippetObj ? JSON.stringify(snippetObj, null, 2) : '加载中...'
  const larkText = snippets ? JSON.stringify(snippets.lark_mcp?.config ?? {}, null, 2) : '加载中...'
  const setupUnavailable = snippets?.auto_setup_available === false

  async function copyText(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text)
      notify(`已复制${label}`)
    } catch {
      notify('复制失败，请手动选中复制')
    }
  }

  async function runAutoSetup() {
    if (setupUnavailable) return
    setSetupBusy(true)
    const transport = mode === 'stdio' ? 'stdio' : 'http'
    try {
      const res = await apiPost<McpSetupResult>('/api/mcp/auto-setup', {
        client: 'all',
        transport,
        dry_run: false,
      })
      setSetupResult(res)
      const configured = (res.configured || []).length
      const errors = (res.errors || []).length
      notify(
        errors
          ? `自动配置完成，${configured} 个成功，${errors} 个失败`
          : `已自动配置 ${configured} 个 AI 客户端`,
      )
    } catch (err) {
      notify(`自动配置失败: ${(err as Error).message}`)
    } finally {
      setSetupBusy(false)
    }
  }

  return (
    <div className="wt-s-stack">
      <Panel title={setupUnavailable ? 'MCP 接入配置' : 'MCP 一键接入配置（支持 Antigravity / Codex / DSH / Claude / Cursor）'}>
        {setupUnavailable ? (
          <Note>当前 Streamable HTTP 地址：<code>{snippets.http_url}</code></Note>
        ) : (
          <Note>
            单文件 WorkTrace.exe 启动即自动开启内置 Streamable HTTP MCP 服务（默认
            http://127.0.0.1:18765/mcp），也支持通过 WorkTrace.exe --mcp-stdio 以 stdio 模式接入。
          </Note>
        )}
        <div className="wt-s-btnrow">
          <button type="button" className="primary" disabled={setupBusy || setupUnavailable} onClick={() => void runAutoSetup()}>
            {setupBusy ? '配置中...' : '一键自动配置本机 AI 客户端'}
          </button>
          <Note>{setupUnavailable ? '候选版不会扫描或写入本机客户端配置。' : '自动检测已安装的 Antigravity / Codex / Claude / Cursor 并备份原配置（.bak）'}</Note>
        </div>
        {setupResult && !setupUnavailable ? (
          <div className="wt-s-sub">
            <div className="wt-s-sub-title">
              自动配置结果（传输模式: {setupResult.transport}）
            </div>
            <ul className="wt-s-note">
              {(setupResult.configured || []).map((item, i) => (
                <li key={`c-${i}`}>{describeConfigured(item)}</li>
              ))}
              {(setupResult.skipped || []).map((item, i) => (
                <li key={`s-${i}`}>{describeSkipped(item)}</li>
              ))}
              {(setupResult.errors || []).map((item, i) => (
                <li key={`e-${i}`}>{describeError(item)}</li>
              ))}
              {!setupResult.configured?.length &&
              !setupResult.skipped?.length &&
              !setupResult.errors?.length ? (
                <li>未检测到可配置的 AI 客户端。</li>
              ) : null}
            </ul>
          </div>
        ) : null}

        <div className="wt-s-btnrow">
          <div className="wt-s-seg" role="group" aria-label="MCP 传输模式">
            <button
              type="button"
              className={mode === 'streamable_http' ? 'is-active' : ''}
              aria-pressed={mode === 'streamable_http'}
              onClick={() => setMode('streamable_http')}
            >
              Streamable HTTP（推荐）
            </button>
            <button
              type="button"
              className={mode === 'stdio' ? 'is-active' : ''}
              aria-pressed={mode === 'stdio'}
              onClick={() => setMode('stdio')}
            >
              stdio 本地进程
            </button>
          </div>
          <Field label="选择 MCP 客户端">
            <select value={client} onChange={(e) => setClient(e.target.value)}>
              {CLIENTS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
          </Field>
          <button type="button" onClick={() => void copyText(snippetText, ' MCP 配置 JSON')}>
            复制配置 JSON
          </button>
        </div>
        <pre className="wt-s-code">{snippetText}</pre>

        <SubSection title="联合接入飞书官方 MCP（@larksuiteoapi/lark-mcp）">
          <Note>{snippets?.lark_mcp?.description || ''}</Note>
          <pre className="wt-s-code">{larkText}</pre>
          <div>
            <button type="button" onClick={() => void copyText(larkText, '飞书 MCP 配置 JSON')}>
              复制飞书 MCP 配置
            </button>
          </div>
        </SubSection>
      </Panel>
    </div>
  )
}
