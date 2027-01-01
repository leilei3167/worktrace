import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

interface EditorPanelProps {
  markdown: string
  badgeText: string
  badgeAuto: boolean
  streaming: boolean
  onMarkdownChange: (value: string) => void
}

export function EditorPanel(props: EditorPanelProps) {
  const hasContent = props.markdown.trim() !== ''
  return (
    <div className="rep-workspace">
      <div className="panel rep-editor">
        <div className="rep-panel-head">
          <h2>Markdown 草稿（可编辑）</h2>
          <span className={props.badgeAuto ? 'rep-active is-auto' : 'rep-active'}>
            {props.badgeText}
          </span>
        </div>
        <textarea
          aria-label="Markdown 草稿"
          rows={20}
          readOnly={props.streaming}
          value={props.markdown}
          placeholder="点击上方「生成日报」或「生成周报」生成内容..."
          onChange={(event) => props.onMarkdownChange(event.target.value)}
        />
      </div>
      <div className="panel rep-preview">
        <div className="rep-panel-head">
          <h2>格式化预览</h2>
        </div>
        <article className="rep-md">
          {hasContent && (
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{props.markdown}</ReactMarkdown>
          )}
          {!hasContent && !props.streaming && <p className="muted">暂无内容</p>}
          {props.streaming && <span className="rep-cursor" aria-hidden="true" />}
        </article>
      </div>
    </div>
  )
}
