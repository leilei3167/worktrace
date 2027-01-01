import { useState } from 'react'
import ReactMarkdown, { defaultUrlTransform, type UrlTransform } from 'react-markdown'
import remarkGfm from 'remark-gfm'

type EditorMode = 'edit' | 'preview'

interface EditorPanelProps {
  markdown: string
  badgeText: string
  badgeAuto: boolean
  streaming: boolean
  onMarkdownChange: (value: string) => void
}

function normalizeUrl(raw?: string): string {
  // 去掉空白与控制字符，避免利用换行/制表符绕过协议检测
  const value = String(raw ?? '')
  let out = ''
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i)
    if (code <= 0x20 || code === 0x7f) continue
    out += value[i]
  }
  return out
}

export function isBlockedImageSrc(raw?: string): boolean {
  const normalized = normalizeUrl(raw)
  if (!normalized) return true
  if (normalized.startsWith('//')) return true
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(normalized)) return true
  return false
}

const reportUrlTransform: UrlTransform = (url, key, node) => {
  if (node.tagName === 'img' || key === 'src') {
    return isBlockedImageSrc(url) ? '' : defaultUrlTransform(url)
  }
  return defaultUrlTransform(url)
}

export function EditorPanel(props: EditorPanelProps) {
  const [mode, setMode] = useState<EditorMode>('edit')
  const hasContent = props.markdown.trim() !== ''

  return (
    <div className="panel rep-workspace">
      <div className="rep-panel-head rep-workspace-head">
        <fieldset className="rep-view-switch" aria-label="编辑区视图">
          <button
            type="button"
            className={mode === 'edit' ? 'is-active' : 'ghost'}
            aria-pressed={mode === 'edit'}
            onClick={() => setMode('edit')}
          >
            编辑
          </button>
          <button
            type="button"
            className={mode === 'preview' ? 'is-active' : 'ghost'}
            aria-pressed={mode === 'preview'}
            onClick={() => setMode('preview')}
          >
            预览
          </button>
        </fieldset>
        <span className={props.badgeAuto ? 'rep-active is-auto' : 'rep-active'}>
          {props.badgeText}
        </span>
      </div>
      {mode === 'edit' ? (
        <div className="rep-editor">
          <textarea
            aria-label="Markdown 草稿"
            rows={20}
            readOnly={props.streaming}
            value={props.markdown}
            placeholder="直接输入 Markdown 草稿，或点击上方「生成日报」「生成周报」生成内容..."
            onChange={(event) => props.onMarkdownChange(event.target.value)}
          />
        </div>
      ) : (
        <article className="rep-md">
          {hasContent && (
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              urlTransform={reportUrlTransform}
              components={{
                img: ({ src, alt }) => {
                  const safeSrc = typeof src === 'string' ? src : ''
                  if (isBlockedImageSrc(safeSrc)) {
                    return (
                      <span className="rep-md-blocked-img" role="note">
                        [已禁用远程图片：{alt || '图片'}]
                      </span>
                    )
                  }
                  return <img src={safeSrc} alt={alt ?? ''} />
                },
              }}
            >
              {props.markdown}
            </ReactMarkdown>
          )}
          {!hasContent && !props.streaming && <p className="muted">暂无内容</p>}
          {props.streaming && <span className="rep-cursor" aria-hidden="true" />}
        </article>
      )}
    </div>
  )
}
