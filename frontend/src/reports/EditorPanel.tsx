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

function isClosingFence(line: string, fenceChar: string, fenceLen: number): boolean {
  const match = line.match(/^ {0,3}(`{3,}|~{3,})[ \t]*$/)
  return Boolean(match && match[1][0] === fenceChar && match[1].length >= fenceLen)
}

function stripIndent(line: string, indent: number): string {
  let removed = 0
  while (removed < indent && line[removed] === ' ') removed += 1
  return removed === 0 ? line : line.slice(removed)
}

function unwrapMarkdownFence(raw: string): string {
  const lines = raw.split(/\r\n|\r|\n/)
  const start = lines.findIndex((line) => line.trim() !== '')
  if (start === -1) return raw

  const openMatch = lines[start].match(/^( {0,3})(`{3,}|~{3,})[ \t]*([^\s]+)[ \t]*$/)
  const lang = openMatch?.[3].toLowerCase()
  if (!openMatch || (lang !== 'markdown' && lang !== 'md')) return raw

  let end = lines.length - 1
  while (end > start && lines[end].trim() === '') end -= 1
  const fenceChar = openMatch[2][0]
  const fenceLen = openMatch[2].length
  if (end <= start + 1 || !isClosingFence(lines[end], fenceChar, fenceLen)) return raw

  // 若中间已出现可闭合外层围栏的行，说明存在多个块或围栏外正文，保留原文。
  const innerLines = lines.slice(start + 1, end)
  if (innerLines.some((line) => isClosingFence(line, fenceChar, fenceLen))) return raw

  const indent = openMatch[1].length
  return innerLines.map((line) => stripIndent(line, indent)).join('\n')
}

export function EditorPanel(props: EditorPanelProps) {
  const [mode, setMode] = useState<EditorMode>('edit')
  const hasContent = props.markdown.trim() !== ''
  const previewMarkdown = mode === 'preview' ? unwrapMarkdownFence(props.markdown) : props.markdown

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
              {previewMarkdown}
            </ReactMarkdown>
          )}
          {!hasContent && !props.streaming && <p className="muted">暂无内容</p>}
          {props.streaming && <span className="rep-cursor" aria-hidden="true" />}
        </article>
      )}
    </div>
  )
}
