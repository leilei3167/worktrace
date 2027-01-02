import { useCallback, useEffect, useState } from 'react'
import { apiGet, apiPost, apiPut } from './api'
import { FocusScope } from '@radix-ui/react-focus-scope'
import { subscribeOnboarding } from './onboardingStore'
import {
  cloneConfig,
  linesToArr,
  type AppConfig,
  type AutostartStatus,
  type LlmTestResult,
  type McpSetupResult,
  type McpSnippets,
  type OnboardingState,
} from './types'
import { Badge, Field, Note, Toggle } from './ui'

const AUTOSTART_LABELS: Record<string, { text: string; tone: 'on' | 'off' | 'warn' | 'error' }> = {
  enabled: { text: '已启用', tone: 'on' },
  disabled: { text: '未启用', tone: 'off' },
  path_mismatch: { text: '路径不一致', tone: 'warn' },
  missing_target: { text: '目标不存在', tone: 'error' },
  disabled_by_windows: { text: '被系统启动项禁用', tone: 'error' },
  unsupported: { text: '不支持', tone: 'off' },
}

const STEP_LABELS = ['1. 配置 LLM', '2. 接入 MCP', '3. 工作区与自启']

export function Onboarding({onSaved}: {onSaved?:()=>void}) {
  const [ob, setOb] = useState<OnboardingState | null>(null)
  const [open, setOpen] = useState(false)
  const [step, setStep] = useState(1)
  const [config, setConfig] = useState<AppConfig | null>(null)
  const [llmUrl, setLlmUrl] = useState('')
  const [llmModel, setLlmModel] = useState('')
  const [llmKey, setLlmKey] = useState('')
  const [llmStatus, setLlmStatus] = useState('')
  const [llmBusy, setLlmBusy] = useState(false)
  const [watchedText, setWatchedText] = useState('')
  const [autoStart, setAutoStart] = useState(false)
  const [autostart, setAutostart] = useState<AutostartStatus | null>(null)
  const [autostartBusy, setAutostartBusy] = useState(false)
  const [autostartNote, setAutostartNote] = useState('')
  const [mcpResult, setMcpResult] = useState<McpSetupResult | null>(null)
  const [mcpSnippets, setMcpSnippets] = useState<McpSnippets | null>(null)
  const [mcpSnippetsFailed, setMcpSnippetsFailed] = useState(false)
  const [mcpBusy, setMcpBusy] = useState(false)
  const [dialogError, setDialogError] = useState('')
  const [doneMessage, setDoneMessage] = useState('')

  const loadConfigIntoWizard = useCallback(async (cfg: AppConfig) => {
    setConfig(cfg)
    setLlmUrl(cfg.llm?.base_url || '')
    setLlmModel(cfg.llm?.model || '')
    setLlmKey(cfg.llm?.api_key || '')
    setWatchedText((cfg.watched_dirs || []).join('\n'))
    setAutoStart(Boolean(cfg.server?.auto_start))
  }, [])

  const openWizard = useCallback(
    async (targetStep = 1) => {
      setStep(Math.max(1, Math.min(3, Number(targetStep) || 1)))
      setOpen(true)
      setLlmStatus('')
      setMcpResult(null)
      setMcpSnippets(null)
      setMcpSnippetsFailed(false)
      setDialogError('')
      setAutostartNote('')
      try {
        const cfg = await apiGet<AppConfig>('/api/config')
        await loadConfigIntoWizard(cfg)
      } catch (err) {
        setDialogError(`加载引导配置失败: ${(err as Error).message}`)
      }
      apiGet<AutostartStatus>('/api/autostart/status')
        .then(setAutostart)
        .catch(() => undefined)
    },
    [loadConfigIntoWizard],
  )

  useEffect(() => {
    let alive = true
    apiGet<OnboardingState>('/api/onboarding')
      .then((state) => {
        if (!alive) return
        setOb(state)
        if (state.should_show_wizard) void openWizard(1)
      })
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [openWizard])

  useEffect(() => subscribeOnboarding((targetStep) => void openWizard(targetStep)), [openWizard])

  useEffect(() => {
    if (!open || step !== 2) return
    let alive = true
    apiGet<McpSnippets>('/api/mcp-snippets')
      .then((value) => {
        if (!alive) return
        setMcpSnippets(value)
        setMcpSnippetsFailed(false)
      })
      .catch(() => {
        if (alive) setMcpSnippetsFailed(true)
      })
    return () => { alive = false }
  }, [open, step])

  useEffect(() => {
    if (!open) return
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') void skipOnboarding()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  })

  async function saveLlmIfEntered() {
    if (!config) return
    const url = llmUrl.trim()
    const model = llmModel.trim()
    if (!url && !model && !llmKey) return
    const unchanged =
      url === (config.llm.base_url || '') &&
      model === (config.llm.model || '') &&
      llmKey === (config.llm.api_key || '')
    if (unchanged) return
    const cfg = cloneConfig(config)
    cfg.llm.base_url = url
    cfg.llm.model = model
    cfg.llm.api_key = llmKey
    if (url || llmKey) {
      cfg.llm.enabled = true
      cfg.llm.assist_extraction = true
    }
    const res = await apiPut<{ config: AppConfig }>('/api/config', cfg)
    setConfig(res.config ?? cfg)
    onSaved?.()
  }

  async function testLlm() {
    setLlmBusy(true)
    setLlmStatus('正在保存并测试连通性...')
    try {
      await saveLlmIfEntered()
      const res = await apiPost<LlmTestResult>('/api/llm/test')
      setLlmStatus(
        res.ok
          ? `连接成功 (${res.model || ''})`
          : `连接失败: ${res.message || res.error || '连接失败'}`,
      )
    } catch (err) {
      setLlmStatus(`测试失败: ${(err as Error).message}`)
    } finally {
      setLlmBusy(false)
    }
  }

  async function runMcpSetup() {
    if (!mcpSnippets || mcpSnippets.auto_setup_available === false) return
    setMcpBusy(true)
    try {
      const res = await apiPost<McpSetupResult>('/api/mcp/auto-setup', {
        client: 'all',
        transport: 'http',
        dry_run: false,
      })
      setMcpResult(res)
    } catch (err) {
      setDialogError(`MCP 自动接入失败: ${(err as Error).message}`)
    } finally {
      setMcpBusy(false)
    }
  }

  async function repairOnboardingAutostart() {
    setAutostartBusy(true)
    try {
      const res = await apiPost<{
        ok?: boolean
        repaired?: boolean
        error?: string
        status?: AutostartStatus
      }>('/api/autostart/repair')
      if (res.status) setAutostart(res.status)
      else {
        const fresh = await apiGet<AutostartStatus>('/api/autostart/status').catch(() => null)
        if (fresh) setAutostart(fresh)
      }
      if (res.ok && res.repaired) {
        // keep the checkbox in step with the repaired registry entry so
        // "完成引导" does not write auto_start=false back to the config
        setAutoStart(true)
        setAutostartNote('开机自启已修复')
      } else {
        setAutostartNote(res.status?.message || res.error || '修复失败')
      }
    } catch (err) {
      setAutostartNote(`修复失败: ${(err as Error).message}`)
    } finally {
      setAutostartBusy(false)
    }
  }

  async function nextStep() {
    if (step === 1) {
      try {
        await saveLlmIfEntered()
        setDialogError('')
      } catch (err) {
        setDialogError(`保存 LLM 配置失败: ${(err as Error).message}`)
      }
    }
    setStep((s) => Math.min(3, s + 1))
  }

  async function skipOnboarding() {
    setOpen(false)
    try {
      const res = await apiPost<OnboardingState>('/api/onboarding', { skipped: true })
      setOb(res)
    } catch {
      // dismissing is best-effort when the server is momentarily offline
    }
  }

  async function finishOnboarding() {
    setDialogError('')
    try {
      if (config) {
        const cfg = cloneConfig(config)
        cfg.watched_dirs = linesToArr(watchedText)
        cfg.server.auto_start = autoStart
        const saved = await apiPut<{ config: AppConfig }>('/api/config', cfg)
        setConfig(saved.config ?? cfg)
        onSaved?.()
      }
      const res = await apiPost<OnboardingState>('/api/onboarding', {
        completed: true,
        skipped: false,
      })
      setOb(res)
      setOpen(false)
      setDoneMessage('新手引导已完成')
    } catch (err) {
      setDialogError(`保存引导设置失败: ${(err as Error).message}`)
    }
  }

  async function dismissBanner() {
    try {
      const res = await apiPost<OnboardingState>('/api/onboarding', { banner_dismissed: true })
      setOb(res)
    } catch {
      // keep the banner on transient failure
    }
  }

  const autostartMeta = AUTOSTART_LABELS[autostart?.status || 'disabled'] || AUTOSTART_LABELS.disabled

  return (
    <div className="wt-settings">
      {ob?.show_llm_banner ? (
        <div className="wt-s-banner" role="status" aria-live="polite">
          <div>
            <strong>尚未配置 LLM：</strong>
            不配置 LLM 生成 AI 工作卡片，日报/周报总结效果会明显下降。
          </div>
          <div className="wt-s-btnrow">
            <button type="button" className="primary" onClick={() => void openWizard(1)}>
              去配置 LLM
            </button>
            <button type="button" className="ghost" onClick={() => void dismissBanner()}>
              忽略
            </button>
          </div>
        </div>
      ) : null}

      {doneMessage ? (
        <div className="wt-s-banner" role="status">
          {doneMessage}
          <button type="button" className="ghost" onClick={()=>setDoneMessage('')}>关闭</button>
        </div>
      ) : null}

      {open ? (
        <div
          className="wt-s-overlay"
          onClick={(e) => {
            if (e.target === e.currentTarget) void skipOnboarding()
          }}
        >
          <FocusScope trapped loop
            className="wt-s-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="wt-ob-title"
          >
            <div className="wt-s-dialog-head">
              <div className="wt-s-stack">
                <h2 className="wt-s-dialog-title" id="wt-ob-title">
                  欢迎使用 WorkTrace · 快速上手引导
                </h2>
                <div className="wt-s-stepper">
                  {STEP_LABELS.map((label, idx) => (
                    <span
                      key={label}
                      className={`wt-s-step-pill${step === idx + 1 ? ' is-active' : ''}${
                        idx + 1 < step ? ' is-done' : ''
                      }`}
                    >
                      {label}
                    </span>
                  ))}
                </div>
              </div>
              <button
                type="button"
                className="ghost"
                aria-label="关闭引导"
                onClick={() => void skipOnboarding()}
              >
                跳过
              </button>
            </div>

            {dialogError ? <Note tone="error">{dialogError}</Note> : null}

            {step === 1 ? (
              <div className="wt-s-stack">
                <div className="wt-s-sub">
                  <div className="wt-s-sub-title">强烈建议先配置大模型（LLM）</div>
                  <Note>
                    不配置 LLM 生成 AI 工作卡片，日报/周报总结效果会明显下降。支持 OpenAI、DeepSeek、本地
                    Ollama 等任意 OpenAI 兼容接口。
                  </Note>
                </div>
                <div className="wt-s-grid wt-s-grid-2">
                  <Field label="Base URL">
                    <input
                      type="text"
                      value={llmUrl}
                      placeholder="https://api.openai.com/v1"
                      onChange={(e) => setLlmUrl(e.target.value)}
                    />
                  </Field>
                  <Field label="Model">
                    <input
                      type="text"
                      value={llmModel}
                      placeholder="gpt-4o-mini"
                      onChange={(e) => setLlmModel(e.target.value)}
                    />
                  </Field>
                </div>
                <Field label="API Key（本地 Ollama 可留空）">
                  <input
                    type="password"
                    value={llmKey}
                    placeholder="sk-..."
                    onChange={(e) => setLlmKey(e.target.value)}
                  />
                </Field>
                <div className="wt-s-btnrow">
                  <button type="button" disabled={llmBusy} onClick={() => void testLlm()}>
                    {llmBusy ? '测试中...' : '保存并测试连通性'}
                  </button>
                  {llmStatus ? <Note>{llmStatus}</Note> : null}
                </div>
              </div>
            ) : null}

            {step === 2 ? (
              <div className="wt-s-stack">
                {mcpSnippets?.auto_setup_available === false ? (
                  <Note>
                    候选版不会改写本机客户端配置。当前 MCP 地址：<code>{mcpSnippets.http_url}</code>。
                    可在「配置中心 → MCP 接入」中查看接入片段。
                  </Note>
                ) : mcpSnippetsFailed ? (
                  <Note tone="warn">无法读取 MCP 接入配置，可先跳过并在配置中心重试。</Note>
                ) : mcpSnippets ? (
                  <Note>
                    自动检测本机已安装的 Antigravity / Codex / Claude / Cursor 等 AI
                    客户端并写入 WorkTrace MCP 配置（原配置自动备份为 .bak）。你也可以跳过此步，稍后在「配置中心
                    → MCP 接入」中手动配置。
                  </Note>
                ) : null}
                <div className="wt-s-btnrow">
                  <button
                    type="button"
                    className="primary"
                    disabled={mcpBusy || !mcpSnippets || mcpSnippets.auto_setup_available === false}
                    onClick={() => void runMcpSetup()}
                  >
                    {mcpBusy ? '接入中...' : '一键检测并接入本机 MCP 客户端'}
                  </button>
                </div>
                {mcpResult ? (
                  <div className="wt-s-sub">
                    <ul className="wt-s-note">
                      {(mcpResult.configured || []).map((item, i) => (
                        <li key={`c-${i}`}>
                          {item.client}: {item.status}
                        </li>
                      ))}
                      {(mcpResult.skipped || []).map((item, i) => (
                        <li key={`s-${i}`}>{item.client}: 未检测到，已跳过</li>
                      ))}
                      {(mcpResult.errors || []).map((item, i) => (
                        <li key={`e-${i}`}>
                          {item.client}: {item.error}
                        </li>
                      ))}
                      {!mcpResult.configured?.length &&
                      !mcpResult.skipped?.length &&
                      !mcpResult.errors?.length ? (
                        <li>未检测到可自动配置的 AI 客户端。</li>
                      ) : null}
                    </ul>
                  </div>
                ) : null}
              </div>
            ) : null}

            {step === 3 ? (
              <div className="wt-s-stack">
                <Field label="监听工作目录（每行一个本地 Git / 代码目录路径）">
                  <textarea
                    rows={4}
                    value={watchedText}
                    placeholder="留空则在启动时自动扫描本机常见开发目录中的 Git 仓库"
                    onChange={(e) => setWatchedText(e.target.value)}
                  />
                </Field>
                <div className="wt-s-sub">
                  <div className="wt-s-btnrow">
                    <Toggle
                      label="Windows 开机自动启动 WorkTrace"
                      checked={autoStart}
                      onChange={setAutoStart}
                    />
                    <Badge tone={autostartMeta.tone}>{autostartMeta.text}</Badge>
                    {autostart?.can_auto_repair ? (
                      <button
                        type="button"
                        disabled={autostartBusy}
                        onClick={() => void repairOnboardingAutostart()}
                      >
                        一键修复
                      </button>
                    ) : null}
                  </div>
                  {autostartNote ? <Note tone="warn">{autostartNote}</Note> : null}
                </div>
              </div>
            ) : null}

            <div className="wt-s-dialog-footer">
              <button type="button" className="ghost" onClick={() => void skipOnboarding()}>
                跳过引导
              </button>
              <div className="wt-s-spacer" />
              {step > 1 ? (
                <button type="button" onClick={() => setStep((s) => Math.max(1, s - 1))}>
                  上一步
                </button>
              ) : null}
              {step < 3 ? (
                <button
                  type="button"
                  className={step === 2 ? '' : 'primary'}
                  onClick={() => void nextStep()}
                >
                  下一步
                </button>
              ) : (
                <button type="button" className="primary" onClick={() => void finishOnboarding()}>
                  完成引导
                </button>
              )}
            </div>
          </FocusScope>
        </div>
      ) : null}
    </div>
  )
}
