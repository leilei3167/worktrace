import { useEffect, useState } from 'react'
import { apiGet } from '../api'
import { linesToArr, type AiToolsInfo, type GitDefaults } from '../types'
import { Field, Grid, Note, NumberField, Panel, SubSection, Toggle } from '../ui'
import type { SectionProps } from './AiSection'
import { CustomAiSources } from './CustomAiSources'

const AI_AGENT_FLAGS: { key: 'agy' | 'dsh' | 'codex' | 'claude' | 'pi'; label: string }[] = [
  { key: 'agy', label: 'Antigravity (agy)' },
  { key: 'dsh', label: 'DSH' },
  { key: 'codex', label: 'Codex' },
  { key: 'claude', label: 'Claude Code' },
  { key: 'pi', label: 'Pi Agent (pi)' },
]

export function CollectorsSection({ cfg, change, notify }: SectionProps) {
  const c = cfg.collectors
  const ai = c.ai_agents
  const [discovered, setDiscovered] = useState<AiToolsInfo['discovered']>([])
  const [gitDefaults, setGitDefaults] = useState<GitDefaults | null>(null)
  const [scanning, setScanning] = useState(false)

  useEffect(() => {
    let alive = true
    apiGet<AiToolsInfo>('/api/ai-sources/tools')
      .then((data) => {
        if (alive) setDiscovered(Array.isArray(data.discovered) ? data.discovered : [])
      })
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [])

  async function scanGitDefaults() {
    setScanning(true)
    try {
      const data = await apiGet<GitDefaults>('/api/git/defaults')
      setGitDefaults(data)
      notify(`扫描完成：发现 ${(data.detected_repos || []).length} 个 Git 仓库`)
    } catch (err) {
      notify(`扫描本机 Git 配置失败: ${(err as Error).message}`)
    } finally {
      setScanning(false)
    }
  }

  function toggleDiscovered(id: string) {
    change((d) => {
      const exclude = d.collectors.ai_agents.auto_discover_exclude
      const idx = exclude.indexOf(id)
      if (idx >= 0) exclude.splice(idx, 1)
      else exclude.push(id)
    })
    notify('已更新自动发现忽略列表，点击「保存配置」生效')
  }

  function addSuggestedDirs(suggested: string[]) {
    if (!suggested.length) return
    const existing = [...cfg.watched_dirs]
    const seen = new Set(existing.map((p) => p.replace(/[\\/]+$/, '').toLowerCase()))
    let added = 0
    for (const dir of suggested) {
      const trimmed = String(dir || '').trim()
      const norm = trimmed.replace(/[\\/]+$/, '').toLowerCase()
      if (norm && !seen.has(norm)) {
        existing.push(trimmed)
        seen.add(norm)
        added += 1
      }
    }
    change((d) => void (d.watched_dirs = existing))
    notify(
      added > 0 ? `已添加 ${added} 个监听目录，记得点击「保存配置」` : '发现的目录均已在监听列表中',
    )
  }

  const authorPlaceholder = gitDefaults?.detected_author
    ? `留空自动使用本机 git user.name: ${gitDefaults.detected_author}`
    : '留空自动检测本机 git user.name，或填 * 不过滤'

  return (
    <div className="wt-s-stack">
      <Panel title="采集器开关与采样参数">
        <div className="wt-s-grid wt-s-grid-2">
          <div className="wt-s-list">
            <Toggle
              label="窗口切换与 AFK 检测"
              checked={c.window.enabled}
              onChange={(v) => change((d) => void (d.collectors.window.enabled = v))}
            />
            <Toggle
              label="UIA 窗口语义树"
              checked={c.uia_semantic.enabled}
              onChange={(v) => change((d) => void (d.collectors.uia_semantic.enabled = v))}
            />
            <Toggle
              label="内存截屏 OCR（不落盘）"
              checked={c.ram_ocr.enabled}
              onChange={(v) => change((d) => void (d.collectors.ram_ocr.enabled = v))}
            />
            <Toggle
              label="输入框已上屏文本采集（支持中文输入法，密码框自动熔断）"
              checked={c.keyboard_buffer.enabled}
              onChange={(v) => change((d) => void (d.collectors.keyboard_buffer.enabled = v))}
            />
            <Toggle
              label="剪贴板监听"
              checked={c.clipboard.enabled}
              onChange={(v) => change((d) => void (d.collectors.clipboard.enabled = v))}
            />
            <Toggle
              label="飞书桌面端 UIA"
              checked={c.feishu_local.enabled}
              onChange={(v) => change((d) => void (d.collectors.feishu_local.enabled = v))}
            />
          </div>
          <div className="wt-s-list">
            <Toggle
              label="飞书 OpenAPI 同步"
              checked={c.feishu_openapi.enabled}
              onChange={(v) => change((d) => void (d.collectors.feishu_openapi.enabled = v))}
            />
            <Toggle
              label="IMAP 邮箱同步"
              checked={c.imap_mail.enabled}
              onChange={(v) => change((d) => void (d.collectors.imap_mail.enabled = v))}
            />
            <Toggle
              label="Git 提交记录"
              checked={c.git_commits.enabled}
              onChange={(v) => change((d) => void (d.collectors.git_commits.enabled = v))}
            />
            <Toggle
              label="工作区文件变更"
              checked={c.workspace_files.enabled}
              onChange={(v) => change((d) => void (d.collectors.workspace_files.enabled = v))}
            />
            <Toggle
              label="AI Agent 对话采集"
              checked={ai.enabled}
              onChange={(v) => change((d) => void (d.collectors.ai_agents.enabled = v))}
            />
          </div>
        </div>

        <SubSection title="输入框与按键采集选项">
          <Toggle
            label="同时记录原始英文物理按键（默认关闭，中文输入法建议保持关闭）"
            checked={c.keyboard_buffer.capture_raw_keys}
            onChange={(v) => change((d) => void (d.collectors.keyboard_buffer.capture_raw_keys = v))}
          />
        </SubSection>

        <SubSection title="AI Agent 子项开关">
          <div className="wt-s-chips">
            {AI_AGENT_FLAGS.map((flag) => (
              <label className="wt-s-chip" key={flag.key}>
                <input
                  type="checkbox"
                  checked={ai[flag.key] !== false}
                  onChange={(e) =>
                    change((d) => void (d.collectors.ai_agents[flag.key] = e.target.checked))
                  }
                />
                <span>{flag.label}</span>
              </label>
            ))}
          </div>
          <Toggle
            label="自动发现本机其他 AI Agent 对话源（通用扫描标准应用目录下的会话日志，无需手动配置）"
            checked={ai.auto_discover !== false}
            onChange={(v) => change((d) => void (d.collectors.ai_agents.auto_discover = v))}
          />
          {discovered.length ? (
            <div className="wt-s-sub">
              <Note>已自动发现的外部 Agent：</Note>
              <div className="wt-s-chips">
                {discovered.map((item) => {
                  const excluded = ai.auto_discover_exclude.includes(item.id)
                  return (
                    <span className="wt-s-chip" key={item.id} title={item.root_dir || ''}>
                      <span>
                        {item.id} ({Number(item.file_count || 0)})
                      </span>
                      <button
                        type="button"
                        className="ghost"
                        onClick={() => toggleDiscovered(item.id)}
                      >
                        {excluded ? '恢复' : '忽略'}
                      </button>
                    </span>
                  )
                })}
              </div>
            </div>
          ) : null}
        </SubSection>

        <CustomAiSources cfg={cfg} change={change} notify={notify} />

        <details className="wt-s-sub">
          <summary className="wt-s-sub-title">高级设置：采样与轮询间隔</summary>
          <div className="wt-s-sub-body">
            <Grid cols={3}>
              <NumberField
                label="窗口轮询 (秒)"
                step={0.5}
                min={0.5}
                value={c.window.poll_interval_sec}
                fallback={2}
                onCommit={(v) => change((d) => void (d.collectors.window.poll_interval_sec = v))}
              />
              <NumberField
                label="AFK 判定 (秒)"
                min={10}
                value={c.window.afk_threshold_sec}
                fallback={180}
                onCommit={(v) => change((d) => void (d.collectors.window.afk_threshold_sec = v))}
              />
              <NumberField
                label="OCR 轮询 (秒)"
                step={1}
                min={2}
                value={c.ram_ocr.poll_interval_sec}
                fallback={10}
                onCommit={(v) => change((d) => void (d.collectors.ram_ocr.poll_interval_sec = v))}
              />
              <NumberField
                label="输入停顿归档 (秒)"
                step={0.5}
                min={1}
                value={c.keyboard_buffer.idle_flush_sec}
                fallback={4}
                onCommit={(v) => change((d) => void (d.collectors.keyboard_buffer.idle_flush_sec = v))}
              />
              <NumberField
                label="AI 日志轮询 (秒)"
                min={5}
                value={ai.poll_interval_sec}
                fallback={30}
                onCommit={(v) => change((d) => void (d.collectors.ai_agents.poll_interval_sec = v))}
              />
              <NumberField
                label="Git 轮询 (分钟)"
                min={1}
                value={c.git_commits.poll_interval_min}
                fallback={10}
                onCommit={(v) => change((d) => void (d.collectors.git_commits.poll_interval_min = v))}
              />
            </Grid>
          </div>
        </details>
      </Panel>

      <Panel title="工作目录与 AI 日志路径">
        <Field label="监听工作目录（每行一个本地 Git/代码目录路径）">
          <textarea
            rows={4}
            value={cfg.watched_dirs.join('\n')}
            placeholder="C:\Users\me\projects\my-app"
            onChange={(e) => change((d) => void (d.watched_dirs = linesToArr(e.target.value)))}
          />
        </Field>
        <Field label="Git 提交作者过滤（留空则自动使用本机 git user.name，填 * 不过滤）">
          <input
            type="text"
            value={c.git_commits.author_filter}
            placeholder={authorPlaceholder}
            onChange={(e) =>
              change((d) => void (d.collectors.git_commits.author_filter = e.target.value.trim()))
            }
          />
        </Field>
        <Toggle
          label="未手动配置目录时，自动扫描本机常见开发目录中的 Git 仓库"
          checked={c.git_commits.auto_discover_common_dirs !== false}
          onChange={(v) =>
            change((d) => void (d.collectors.git_commits.auto_discover_common_dirs = v))
          }
        />
        <div className="wt-s-btnrow">
          <button type="button" disabled={scanning} onClick={() => void scanGitDefaults()}>
            {scanning ? '扫描中...' : '扫描本机 Git 配置与常见工作区'}
          </button>
          <Note>自动检测本机 user.name 与包含 .git 仓库的常见开发目录</Note>
        </div>
        {gitDefaults ? (
          <div className="wt-s-sub">
            <div className="wt-s-btnrow">
              <span className="wt-s-chip">
                {gitDefaults.detected_author
                  ? gitDefaults.detected_email
                    ? `本机 Git 用户：${gitDefaults.detected_author} <${gitDefaults.detected_email}>`
                    : `本机 Git 用户：${gitDefaults.detected_author}`
                  : '未检测到本机全局 git user.name'}
              </span>
              {gitDefaults.detected_author && !c.git_commits.author_filter.trim() ? (
                <button
                  type="button"
                  onClick={() => {
                    const author = gitDefaults.detected_author.trim()
                    change((d) => void (d.collectors.git_commits.author_filter = author))
                    notify(`已填入本机 Git 用户名：${author}`)
                  }}
                >
                  填入本机用户名
                </button>
              ) : null}
            </div>
            <div className="wt-s-btnrow">
              <Note>
                发现 {gitDefaults.suggested_dirs.length} 个常见工作区目录 · 共检测到{' '}
                {gitDefaults.detected_repos.length} 个 Git 仓库
              </Note>
              {gitDefaults.suggested_dirs.length ? (
                <button
                  type="button"
                  onClick={() => addSuggestedDirs(gitDefaults.suggested_dirs)}
                >
                  一键添加到监听目录
                </button>
              ) : null}
            </div>
            {gitDefaults.suggested_dirs.length ? (
              <ul className="wt-s-note">
                {gitDefaults.suggested_dirs.map((dir) => (
                  <li key={dir}>{dir}</li>
                ))}
              </ul>
            ) : (
              <Note>暂未在常见开发目录发现包含 .git 的工作区</Note>
            )}
          </div>
        ) : null}
        <Field label="自定义 AI 对话日志路径（每行一个目录或文件）">
          <textarea
            rows={3}
            value={ai.custom_paths.join('\n')}
            onChange={(e) =>
              change((d) => void (d.collectors.ai_agents.custom_paths = linesToArr(e.target.value)))
            }
          />
        </Field>
      </Panel>

      <Panel title="飞书 OpenAPI 与 IMAP 邮箱">
        <details className="wt-s-sub">
          <summary className="wt-s-sub-title">高级设置：配置飞书 OpenAPI 凭证与 IMAP 邮箱连接</summary>
          <div className="wt-s-sub-body">
            <Grid cols={2}>
              <Field label="Feishu App ID">
                <input
                  type="text"
                  value={cfg.feishu_openapi.app_id}
                  onChange={(e) =>
                    change((d) => void (d.feishu_openapi.app_id = e.target.value.trim()))
                  }
                />
              </Field>
              <Field label="Feishu App Secret">
                <input
                  type="password"
                  value={cfg.feishu_openapi.app_secret}
                  onChange={(e) =>
                    change((d) => void (d.feishu_openapi.app_secret = e.target.value.trim()))
                  }
                />
              </Field>
            </Grid>
            <Field label="User Access Token（可选）">
              <input
                type="password"
                value={cfg.feishu_openapi.user_access_token}
                onChange={(e) =>
                  change((d) => void (d.feishu_openapi.user_access_token = e.target.value.trim()))
                }
              />
            </Field>
            <div className="wt-s-chips">
              <Toggle
                label="同步飞书消息"
                checked={cfg.feishu_openapi.sync_chats}
                onChange={(v) => change((d) => void (d.feishu_openapi.sync_chats = v))}
              />
              <Toggle
                label="同步飞书邮件"
                checked={cfg.feishu_openapi.sync_mail}
                onChange={(v) => change((d) => void (d.feishu_openapi.sync_mail = v))}
              />
            </div>
            <hr className="wt-s-divider" />
            <Grid cols={3}>
              <Field label="IMAP Host">
                <input
                  type="text"
                  value={cfg.imap.host}
                  placeholder="imap.example.com"
                  onChange={(e) => change((d) => void (d.imap.host = e.target.value.trim()))}
                />
              </Field>
              <NumberField
                label="Port"
                value={cfg.imap.port}
                fallback={993}
                onCommit={(v) => change((d) => void (d.imap.port = v))}
              />
              <Field label="Mailbox">
                <input
                  type="text"
                  value={cfg.imap.mailbox}
                  onChange={(e) =>
                    change((d) => void (d.imap.mailbox = e.target.value.trim() || 'INBOX'))
                  }
                />
              </Field>
            </Grid>
            <Grid cols={2}>
              <Field label="IMAP 用户名">
                <input
                  type="text"
                  value={cfg.imap.username}
                  onChange={(e) => change((d) => void (d.imap.username = e.target.value.trim()))}
                />
              </Field>
              <Field label="IMAP 密码 / 授权码">
                <input
                  type="password"
                  value={cfg.imap.password}
                  onChange={(e) => change((d) => void (d.imap.password = e.target.value))}
                />
              </Field>
            </Grid>
            <Toggle
              label="启用 SSL/TLS"
              checked={cfg.imap.use_ssl}
              onChange={(v) => change((d) => void (d.imap.use_ssl = v))}
            />
          </div>
        </details>
      </Panel>
    </div>
  )
}
