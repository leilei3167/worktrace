import { useCallback, useEffect, useRef, useState } from 'react'
import type { PageProps } from '../shared'
import { apiGet, apiPut } from './api'
import { AiSection } from './sections/AiSection'
import { CollectorsSection } from './sections/CollectorsSection'
import { GeneralSection } from './sections/GeneralSection'
import { McpSection } from './sections/McpSection'
import { PrivacySection } from './sections/PrivacySection'
import { cloneConfig, type AppConfig, type StatusInfo } from './types'

type TabId = 'ai' | 'mcp' | 'collectors' | 'privacy' | 'general'

const TABS: { id: TabId; label: string }[] = [
  { id: 'ai', label: 'AI 与日报' },
  { id: 'mcp', label: 'MCP 接入' },
  { id: 'collectors', label: '采集与工作区' },
  { id: 'privacy', label: '隐私与数据' },
  { id: 'general', label: '常规与更新' },
]

export default function Settings(props: PageProps & { query?: string }) {
  const [tab, setTab] = useState<TabId>('ai')
  useEffect(() => {
    if (props.query === 'general') setTab('general')
  }, [props.query])
  const [draft, setDraft] = useState<AppConfig | null>(null)
  const [saved, setSaved] = useState<AppConfig | null>(null)
  const [status, setStatus] = useState<StatusInfo | null>(null)
  const [loadError, setLoadError] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [savedOnce, setSavedOnce] = useState(false)
  const [redactionText, setRedactionText] = useState('[]')
  const [redactionError, setRedactionError] = useState(false)
  const [snippetToken, setSnippetToken] = useState(0)

  const notifyRef = useRef(props.notify)
  notifyRef.current = props.notify
  const setDirtyRef = useRef(props.setDirty)
  setDirtyRef.current = props.setDirty

  const notify = useCallback((message: string) => notifyRef.current(message), [])

  const load = useCallback(async () => {
    setLoading(true)
    setLoadError('')
    try {
      const cfg = await apiGet<AppConfig>('/api/config')
      setDraft(cfg)
      setSaved(cloneConfig(cfg))
      setRedactionText(JSON.stringify(cfg.privacy.redaction_rules ?? [], null, 2))
      setRedactionError(false)
    } catch (err) {
      setLoadError((err as Error).message || '未知错误')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    let alive = true
    apiGet<StatusInfo>('/api/status')
      .then((st) => {
        if (alive) setStatus(st)
      })
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [])

  const dirty = draft !== null && saved !== null && JSON.stringify(draft) !== JSON.stringify(saved)

  useEffect(() => {
    setDirtyRef.current(dirty)
  }, [dirty])

  useEffect(() => {
    return () => setDirtyRef.current(false)
  }, [])

  const change = useCallback((mutator: (d: AppConfig) => void) => {
    setDraft((prev) => {
      if (!prev) return prev
      const next = cloneConfig(prev)
      mutator(next)
      return next
    })
    setSavedOnce(false)
  }, [])

  const handleRedactionText = useCallback(
    (text: string) => {
      setRedactionText(text)
      const raw = text.trim()
      try {
        const parsed: unknown = raw ? JSON.parse(raw) : []
        if (!Array.isArray(parsed)) throw new Error('redaction rules must be an array')
        setRedactionError(false)
        change((d) => {
          d.privacy.redaction_rules = parsed as AppConfig['privacy']['redaction_rules']
        })
      } catch {
        setRedactionError(true)
      }
    },
    [change],
  )

  async function save() {
    if (!draft || saving) return
    if (redactionError) {
      notify('正则脱敏规则 JSON 格式有误')
      return
    }
    setSaving(true)
    setSaveError('')
    try {
      const res = await apiPut<{ config: AppConfig; applied?: boolean }>('/api/config', draft)
      const next = res.config ?? draft
      setSaved(cloneConfig(next))
      setDraft(cloneConfig(next))
      setRedactionText(JSON.stringify(next.privacy.redaction_rules ?? [], null, 2))
      setRedactionError(false)
      setSavedOnce(true)
      setSnippetToken((n) => n + 1)
      notify(res.applied === false ? '配置已保存，尚未应用到当前运行' : '配置已保存并热重载生效')
      apiGet<StatusInfo>('/api/status')
        .then(setStatus)
        .catch(() => undefined)
    } catch (err) {
      const message = (err as Error).message || '未知错误'
      setSaveError(message)
      notify(`保存配置失败: ${message}`)
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return (
      <div className="wt-settings">
        <p className="muted wt-s-loading">加载配置中...</p>
      </div>
    )
  }

  if (loadError || !draft) {
    return (
      <div className="wt-settings">
        <div className="wt-s-loaderror" role="alert">
          <p>加载配置失败: {loadError || '未返回配置'}</p>
          <button type="button" className="primary" onClick={() => void load()}>
            重试
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="wt-settings">
      <div className="wt-s-toolbar">
        <span className="muted wt-s-toolbar-hint">修改配置后点击保存。</span>
      </div>

      <div className="wt-s-tabs" role="tablist" aria-label="配置中心分类">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            className={`wt-s-tab${tab === t.id ? ' is-active' : ''}`}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div className="wt-s-pane" role="tabpanel">
        {tab === 'ai' ? <AiSection cfg={draft} change={change} notify={notify} status={status} /> : null}
        {tab === 'mcp' ? <McpSection notify={notify} refreshToken={snippetToken} /> : null}
        {tab === 'collectors' ? (
          <CollectorsSection cfg={draft} change={change} notify={notify} />
        ) : null}
        {tab === 'privacy' ? (
          <PrivacySection
            cfg={draft}
            change={change}
            notify={notify}
            redactionText={redactionText}
            redactionError={redactionError}
            onRedactionTextChange={handleRedactionText}
          />
        ) : null}
        {tab === 'general' ? <GeneralSection cfg={draft} change={change} notify={notify} /> : null}
      </div>

      <div className="wt-s-savebar">
        <span className={`wt-s-savestate${dirty ? ' is-dirty' : ''}`}>
          {dirty ? '有未保存的修改' : savedOnce ? '已保存' : '配置已同步'}
        </span>
        {saveError ? <span className="wt-s-error">保存失败: {saveError}</span> : null}
        <button type="button" className="primary" disabled={saving} onClick={() => void save()}>
          {saving ? '保存中...' : '保存配置'}
        </button>
      </div>
    </div>
  )
}
