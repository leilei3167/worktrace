import { useState } from 'react'
import { apiPost } from '../api'
import {
  linesToArr,
  normalizeSlug,
  type AiSourcePreview,
  type CustomAgentSource,
} from '../types'
import { Field, Grid, Note, SubSection, Toggle } from '../ui'
import type { SectionProps } from './AiSection'

const DEFAULT_INCLUDE = ['**/*.jsonl', '**/*.jsonl.zst', '**/*.jsonl.zstd']
const DEFAULT_EXCLUDE = ['**/cache/**', '**/Cache/**', '**/logs/**', '**/node_modules/**']

const PARSER_OPTIONS: { value: string; label: string }[] = [
  { value: 'auto', label: '自动识别（推荐）' },
  { value: 'codex', label: 'Codex Rollout JSONL' },
  { value: 'claude', label: 'Claude Code JSONL' },
  { value: 'pi', label: 'Pi Agent JSONL' },
  { value: 'agy', label: 'Antigravity Transcript JSONL' },
  { value: 'dsh', label: 'DSH JSONL / Zstd' },
  { value: 'generic_jsonl', label: '通用 JSONL（支持字段映射）' },
  { value: 'generic_json', label: '单文件 JSON（支持字段映射）' },
]

interface EditorState {
  index: number
  name: string
  id: string
  pathsText: string
  parser: string
  includeText: string
  excludeText: string
  fmMessages: string
  fmTs: string
  fmRole: string
  fmContent: string
}

interface PreviewState {
  tone: 'ok' | 'warn'
  text?: string
  data?: AiSourcePreview
}

function editorFromSource(index: number, src?: CustomAgentSource): EditorState {
  return {
    index,
    name: src?.name || '',
    id: src?.id || '',
    pathsText: (src?.paths || []).join('\n'),
    parser: src?.parser || 'auto',
    includeText: (src?.include_globs || DEFAULT_INCLUDE).join('\n'),
    excludeText: (src?.exclude_globs || DEFAULT_EXCLUDE).join('\n'),
    fmMessages: src?.field_map?.messages_path || '',
    fmTs: src?.field_map?.timestamp_path || '',
    fmRole: src?.field_map?.role_path || '',
    fmContent: src?.field_map?.content_path || '',
  }
}

function payloadFromEditor(
  editor: EditorState,
  existing: CustomAgentSource | undefined,
): CustomAgentSource {
  const rawId = editor.id.trim() || editor.name.trim()
  const slug = normalizeSlug(rawId)
  return {
    id: slug,
    name: editor.name.trim() || slug,
    enabled: existing?.enabled !== false,
    parser: editor.parser || 'auto',
    paths: linesToArr(editor.pathsText),
    include_globs: linesToArr(editor.includeText),
    exclude_globs: linesToArr(editor.excludeText),
    max_file_size_mb: existing?.max_file_size_mb ?? 50,
    field_map: {
      ...(existing?.field_map || {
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
      }),
      messages_path: editor.fmMessages.trim(),
      timestamp_path: editor.fmTs.trim(),
      role_path: editor.fmRole.trim(),
      content_path: editor.fmContent.trim(),
    },
  }
}

export function CustomAiSources({ cfg, change, notify }: SectionProps) {
  const sources = cfg.collectors.ai_agents.custom_sources
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [preview, setPreview] = useState<PreviewState | null>(null)
  const [testing, setTesting] = useState(false)

  function patchEditor(patch: Partial<EditorState>) {
    setEditor((prev) => (prev ? { ...prev, ...patch } : prev))
  }

  function openEditor(index: number) {
    const existing = index >= 0 ? sources[index] : undefined
    setEditor(editorFromSource(index, existing))
    setPreview(null)
  }

  function saveRule() {
    if (!editor) return
    const existing = editor.index >= 0 ? sources[editor.index] : undefined
    const payload = payloadFromEditor(editor, existing)
    if (!payload.paths.length) {
      notify('请填写至少一个日志路径')
      return
    }
    change((d) => {
      const list = d.collectors.ai_agents.custom_sources
      if (editor.index >= 0 && editor.index < list.length) list[editor.index] = payload
      else list.push(payload)
    })
    setEditor(null)
    setPreview(null)
    notify('已暂存自定义源，点击「保存配置」持久化并生效')
  }

  async function testPreview() {
    if (!editor) return
    const existing = editor.index >= 0 ? sources[editor.index] : undefined
    const payload = payloadFromEditor(editor, existing)
    if (!payload.paths.length) {
      setPreview({ tone: 'warn', text: '请至少填写一个目录或文件路径。' })
      return
    }
    setTesting(true)
    setPreview({ tone: 'ok', text: '正在扫描与试解析...' })
    try {
      const res = await apiPost<AiSourcePreview>('/api/ai-sources/test', payload)
      setPreview({ tone: res.ok ? 'ok' : 'warn', data: res })
    } catch (err) {
      setPreview({ tone: 'warn', text: `测试失败: ${(err as Error).message}` })
    } finally {
      setTesting(false)
    }
  }

  return (
    <SubSection
      title="自定义 AI Agent 对话源"
      actions={
        <button type="button" onClick={() => openEditor(-1)}>
          添加自定义 Agent 源
        </button>
      }
    >
      <Note>
        可为非标准目录或私有格式的 Agent 配置路径与解析适配器（支持 %LOCALAPPDATA% 与 ~）。
      </Note>

      {sources.length === 0 ? (
        <Note>暂无自定义源（默认已启用自动发现）。</Note>
      ) : (
        <div className="wt-s-list">
          {sources.map((s, idx) => {
            const label = s.name || s.id || 'custom'
            const pathsText = (s.paths || []).join(' ; ')
            return (
              <div className="wt-s-item" key={`${s.id}-${idx}`}>
                <div className="wt-s-item-meta">
                  <strong>
                    {label}
                    <span className="muted">
                      {' '}
                      ({s.id || 'custom'} · {s.parser || 'auto'})
                    </span>
                  </strong>
                  <span className="muted wt-s-ellipsis">{pathsText}</span>
                </div>
                <div className="wt-s-item-actions">
                  <Toggle
                    label="启用"
                    checked={s.enabled !== false}
                    onChange={(checked) =>
                      change((d) => {
                        const target = d.collectors.ai_agents.custom_sources[idx]
                        if (target) target.enabled = checked
                      })
                    }
                  />
                  <button type="button" onClick={() => openEditor(idx)}>
                    编辑
                  </button>
                  <button
                    type="button"
                    className="ghost"
                    onClick={() => {
                      change((d) => {
                        d.collectors.ai_agents.custom_sources.splice(idx, 1)
                      })
                      notify('已移除该自定义源，点击「保存配置」生效')
                    }}
                  >
                    删除
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {editor ? (
        <div className="wt-s-sub">
          <Grid cols={2}>
            <Field label="显示名称">
              <input
                type="text"
                value={editor.name}
                placeholder="例如：My Agent"
                onChange={(e) => patchEditor({ name: e.target.value })}
              />
            </Field>
            <Field label="工具 ID（小写字母/数字/-）">
              <input
                type="text"
                value={editor.id}
                placeholder="例如：my-agent"
                onChange={(e) => patchEditor({ id: e.target.value })}
              />
            </Field>
          </Grid>
          <Field label="日志目录或文件路径（每行一个）">
            <textarea
              rows={2}
              value={editor.pathsText}
              placeholder="%LOCALAPPDATA%\my-agent\sessions"
              onChange={(e) => patchEditor({ pathsText: e.target.value })}
            />
          </Field>
          <Field label="解析格式">
            <select value={editor.parser} onChange={(e) => patchEditor({ parser: e.target.value })}>
              {PARSER_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </Field>
          <details>
            <summary>高级匹配与字段映射</summary>
            <div className="wt-s-stack">
              <Grid cols={2}>
                <Field label="Include Globs（每行一个）">
                  <textarea
                    rows={2}
                    value={editor.includeText}
                    placeholder="**/*.jsonl"
                    onChange={(e) => patchEditor({ includeText: e.target.value })}
                  />
                </Field>
                <Field label="Exclude Globs（每行一个）">
                  <textarea
                    rows={2}
                    value={editor.excludeText}
                    placeholder="**/cache/**"
                    onChange={(e) => patchEditor({ excludeText: e.target.value })}
                  />
                </Field>
              </Grid>
              <Grid cols={2}>
                <Field label="消息列表路径（JSON）">
                  <input
                    type="text"
                    value={editor.fmMessages}
                    placeholder="如 conversation.items"
                    onChange={(e) => patchEditor({ fmMessages: e.target.value })}
                  />
                </Field>
                <Field label="时间戳路径">
                  <input
                    type="text"
                    value={editor.fmTs}
                    placeholder="如 meta.ts"
                    onChange={(e) => patchEditor({ fmTs: e.target.value })}
                  />
                </Field>
                <Field label="角色字段路径">
                  <input
                    type="text"
                    value={editor.fmRole}
                    placeholder="如 sender"
                    onChange={(e) => patchEditor({ fmRole: e.target.value })}
                  />
                </Field>
                <Field label="内容字段路径">
                  <input
                    type="text"
                    value={editor.fmContent}
                    placeholder="如 body.text"
                    onChange={(e) => patchEditor({ fmContent: e.target.value })}
                  />
                </Field>
              </Grid>
            </div>
          </details>
          <div className="wt-s-btnrow">
            <button type="button" disabled={testing} onClick={() => void testPreview()}>
              {testing ? '扫描中...' : '测试发现'}
            </button>
            <button type="button" className="primary" onClick={saveRule}>
              保存规则
            </button>
            <button
              type="button"
              className="ghost"
              onClick={() => {
                setEditor(null)
                setPreview(null)
              }}
            >
              取消
            </button>
          </div>
          {preview?.data ? (
            <div className="wt-s-sub">
              <div>
                <strong>{preview.data.ok ? '发现成功' : '未解析到有效对话'}</strong> · ID:{' '}
                <code>{preview.data.tool_id}</code> · 命中 {preview.data.files_matched} 个文件 · 格式:{' '}
                <code>{(preview.data.detected_formats || []).join(', ') || '无'}</code> · 会话{' '}
                {preview.data.sessions_found} 个 / {preview.data.turns_found} 轮
              </div>
              {(preview.data.sample_titles || []).length ? (
                <ul className="wt-s-note">
                  {preview.data.sample_titles.map((t, i) => (
                    <li key={i}>{t}</li>
                  ))}
                </ul>
              ) : null}
              {(preview.data.errors || []).map((e, i) => (
                <Note key={i}>{e}</Note>
              ))}
            </div>
          ) : preview?.text ? (
            <Note tone={preview.tone === 'warn' ? 'error' : 'muted'}>{preview.text}</Note>
          ) : null}
        </div>
      ) : null}
    </SubSection>
  )
}
