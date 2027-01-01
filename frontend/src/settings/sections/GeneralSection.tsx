import { useCallback, useEffect, useRef, useState } from 'react'
import { apiGet, apiPost } from '../api'
import { openOnboarding } from '../onboardingStore'
import { formatVersion, type AutostartStatus, type UpdateStatus } from '../types'
import { Badge, Field, Grid, Note, NumberField, Panel, SubSection, Toggle } from '../ui'
import type { SectionProps } from './AiSection'

const AUTOSTART_LABELS: Record<string, { text: string; tone: 'on' | 'off' | 'warn' | 'error' }> = {
  enabled: { text: '已启用', tone: 'on' },
  disabled: { text: '未启用', tone: 'off' },
  path_mismatch: { text: '路径不一致', tone: 'warn' },
  missing_target: { text: '目标不存在', tone: 'error' },
  disabled_by_windows: { text: '被系统启动项禁用', tone: 'error' },
  unsupported: { text: '不支持', tone: 'off' },
}

interface ProgressState {
  visible: boolean
  pct: number
  stage: string
  indeterminate?: boolean
  isError?: boolean
}

const HIDDEN_PROGRESS: ProgressState = { visible: false, pct: 0, stage: '' }
const GITHUB_RELEASES_URL = 'https://github.com/leilei3167/worktrace/releases'

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function updateStatusText(info: UpdateStatus | null): string {
  if (!info) return '当前版本: --'
  const cur = formatVersion(info.current_version)
  const latest = formatVersion(info.latest_version)
  if (info.has_update && info.latest_version) {
    return `当前版本 ${cur} · 发现新版本 ${latest}`
  }
  if (info.state === 'checking') return `当前版本 ${cur} · 正在检查更新...`
  if (info.state === 'error' && info.last_error) {
    return `当前版本 ${cur} · 检查失败: ${info.last_error}`
  }
  const checked = info.last_checked_at
    ? `（上次检查: ${String(info.last_checked_at).replace('T', ' ').slice(0, 19)}）`
    : ''
  return `当前已是最新版本 ${cur}${checked}`
}

function progressFromInfo(info: UpdateStatus): ProgressState {
  const latest = formatVersion(info.latest_version)
  const pct = Number(info.progress_pct ?? 0)
  switch (info.state) {
    case 'downloading':
      return { visible: true, pct, stage: `正在下载更新包... ${Math.round(pct)}%` }
    case 'verifying':
      return { visible: true, pct: 100, stage: '正在校验 SHA256 并解压更新包...', indeterminate: true }
    case 'ready_to_install':
      return { visible: true, pct: 100, stage: '更新包已就绪，正在准备安全替换...' }
    case 'quiescing':
    case 'applying':
      return {
        visible: true,
        pct: 100,
        stage: `正在等待后台任务完成、保存数据库并重启至 ${latest}...`,
        indeterminate: true,
      }
    case 'error':
      return {
        visible: true,
        pct,
        stage: `更新失败：${info.last_error || '未知错误'}`,
        isError: true,
      }
    default:
      return HIDDEN_PROGRESS
  }
}

export function GeneralSection({ cfg, change, notify }: SectionProps) {
  const [autostart, setAutostart] = useState<AutostartStatus | null>(null)
  const [autostartBusy, setAutostartBusy] = useState(false)
  const [updateInfo, setUpdateInfo] = useState<UpdateStatus | null>(null)
  const [checking, setChecking] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [updateBusy, setUpdateBusy] = useState(false)
  const [reconnecting, setReconnecting] = useState(false)
  const [progress, setProgress] = useState<ProgressState>(HIDDEN_PROGRESS)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const loadAutostart = useCallback(async () => {
    try {
      const st = await apiGet<AutostartStatus>('/api/autostart/status')
      setAutostart(st)
      return st
    } catch {
      return null
    }
  }, [])

  const loadUpdateStatus = useCallback(async (): Promise<UpdateStatus | null> => {
    try {
      const info = await apiGet<UpdateStatus>('/api/update/status')
      if (mountedRef.current) setUpdateInfo(info)
      return info
    } catch {
      return null
    }
  }, [])

  useEffect(() => {
    void loadAutostart()
    void loadUpdateStatus()
  }, [loadAutostart, loadUpdateStatus])

  useEffect(() => {
    if (!modalOpen) return
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape' && !reconnecting) setModalOpen(false)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [modalOpen, reconnecting])

  async function refreshAutostart() {
    setAutostartBusy(true)
    const st = await loadAutostart()
    setAutostartBusy(false)
    if (st) {
      notify(st.message || '已完成开机自启状态校验')
    } else {
      notify('校验开机自启失败')
    }
  }

  async function repairAutostart() {
    setAutostartBusy(true)
    try {
      const res = await apiPost<{
        ok?: boolean
        repaired?: boolean
        error?: string
        status?: AutostartStatus
      }>('/api/autostart/repair')
      if (res.status) setAutostart(res.status)
      if (res.ok && res.repaired) {
        change((d) => void (d.server.auto_start = true))
        notify('已修复 Windows 开机自启路径')
      } else {
        notify(`修复未完成: ${res.status?.message || res.error || '未知原因'}`)
      }
    } catch (err) {
      notify(`修复开机自启失败: ${(err as Error).message}`)
    } finally {
      setAutostartBusy(false)
    }
  }

  async function checkForUpdates() {
    if (checking) return
    setChecking(true)
    try {
      const info = await apiPost<UpdateStatus>('/api/update/check')
      setUpdateInfo(info)
      if (info.state === 'error' && info.last_error) {
        notify(`检查更新失败: ${info.last_error}`)
      } else if (info.has_update) {
        notify(`发现新版本 ${formatVersion(info.latest_version)}`)
      } else {
        notify(`当前已是最新版本 ${formatVersion(info.current_version || '0.3.0')}`)
      }
    } catch (err) {
      notify(`检查更新失败: ${(err as Error).message}`)
    } finally {
      setChecking(false)
    }
  }

  async function openUpdateModal() {
    setModalOpen(true)
    const info = await loadUpdateStatus()
    if (info) setProgress(progressFromInfo(info))
    else notify('获取更新信息失败')
  }

  function closeUpdateModal() {
    if (reconnecting) return
    setModalOpen(false)
  }

  async function waitForServerRestart(targetVersion: string) {
    setReconnecting(true)
    const labelVer = formatVersion(targetVersion || updateInfo?.latest_version || '')
    setProgress({
      visible: true,
      pct: 100,
      stage: `正在等待后台任务完成、保存数据库并重启至 ${labelVer}...`,
      indeterminate: true,
    })
    const targetNorm = String(targetVersion || '').replace(/^v/i, '')
    const startedAt = Date.now()
    const maxWaitMs = 90000
    let sawDisconnect = false

    while (Date.now() - startedAt < maxWaitMs) {
      await sleep(1500)
      try {
        const res = await fetch('/api/status', { cache: 'no-store' })
        if (res.ok) {
          const data = (await res.json()) as {
            version?: string
            update?: { state?: string; last_error?: string }
          }
          const curNorm = String(data?.version || '').replace(/^v/i, '')
          const updState = String(data?.update?.state || '')
          if (targetNorm && curNorm === targetNorm) {
            setReconnecting(false)
            setUpdateBusy(false)
            notify(`已成功更新至 ${formatVersion(targetVersion || data?.version)}`)
            setModalOpen(false)
            setProgress(HIDDEN_PROGRESS)
            return
          }
          if (updState === 'error') {
            let errMsg = String(data?.update?.last_error || '')
            if (!errMsg) {
              const detail = await apiGet<UpdateStatus>('/api/update/status').catch(() => null)
              errMsg = String(detail?.last_error || '')
            }
            setReconnecting(false)
            setUpdateBusy(false)
            setProgress({
              visible: true,
              pct: 100,
              stage: `更新失败：${errMsg || '请查看 logs/updater.log'}`,
              isError: true,
            })
            notify(`更新失败：${errMsg || '请查看日志'}`)
            return
          }
          if (
            sawDisconnect &&
            targetNorm &&
            curNorm &&
            curNorm !== targetNorm &&
            !['quiescing', 'applying', 'ready_to_install'].includes(updState)
          ) {
            setReconnecting(false)
            setUpdateBusy(false)
            setProgress({
              visible: true,
              pct: 100,
              stage: `更新未生效，服务已回滚至 ${formatVersion(curNorm)}，请查看 logs/updater.log。`,
              isError: true,
            })
            notify(`更新未生效，已回滚至 ${formatVersion(curNorm)}`)
            return
          }
          if (sawDisconnect && !targetNorm) {
            setReconnecting(false)
            setUpdateBusy(false)
            notify(`已成功更新至 ${formatVersion(data?.version)}`)
            setModalOpen(false)
            setProgress(HIDDEN_PROGRESS)
            return
          }
        } else {
          sawDisconnect = true
        }
      } catch {
        sawDisconnect = true
      }
    }

    setReconnecting(false)
    setUpdateBusy(false)
    setProgress({
      visible: true,
      pct: 100,
      stage: '等待重启超时，请稍后手动刷新页面确认版本状态。',
      isError: true,
    })
    notify('等待服务重启超时，请稍后手动刷新页面')
  }

  async function startSafeUpdate() {
    if (updateBusy || reconnecting) return
    if (updateInfo?.can_self_update === false) return
    setUpdateBusy(true)

    try {
      const fresh = (await loadUpdateStatus()) ?? updateInfo
      if (fresh?.can_self_update === false) {
        setUpdateBusy(false)
        return
      }
      let info: UpdateStatus = fresh ?? {
        state: 'idle',
        enabled: true,
        current_version: '',
        latest_version: '',
        target_version: '',
        has_update: false,
        can_self_update: true,
        release_url: '',
        release_notes: '',
        last_checked_at: '',
        last_error: '',
        progress_pct: 0,
        busy_tasks: [],
      }

      if (!['ready_to_install', 'quiescing', 'applying'].includes(info.state)) {
        setProgress({ visible: true, pct: 0, stage: '正在启动下载任务...' })
        const dlRes = await apiPost<{ ok?: boolean; error?: string; last_error?: string }>(
          '/api/update/download',
        )
        if (dlRes && dlRes.ok === false) {
          throw new Error(dlRes.error || dlRes.last_error || '启动下载失败')
        }
        for (;;) {
          await sleep(500)
          const stInfo = await apiGet<UpdateStatus>('/api/update/status')
          info = stInfo
          setUpdateInfo(stInfo)
          setProgress(progressFromInfo(stInfo))
          if (['ready_to_install', 'quiescing', 'applying'].includes(stInfo.state)) break
          if (stInfo.state === 'error') {
            throw new Error(stInfo.last_error || '下载或校验更新包失败')
          }
          if (stInfo.state === 'idle' || stInfo.state === 'up_to_date') {
            throw new Error('更新状态异常重置，请重试')
          }
        }
      }

      let targetVersion = info.latest_version || updateInfo?.latest_version || ''
      if (info.state === 'ready_to_install') {
        setProgress({
          visible: true,
          pct: 100,
          stage: `正在等待后台任务完成、保存数据库并重启至 ${formatVersion(targetVersion)}...`,
          indeterminate: true,
        })
        const applyRes = await apiPost<{
          ok?: boolean
          error?: string
          target_version?: string
        }>('/api/update/apply')
        if (applyRes && applyRes.ok === false) {
          throw new Error(applyRes.error || '应用更新失败')
        }
        targetVersion = applyRes?.target_version || targetVersion
      }

      await waitForServerRestart(targetVersion)
    } catch (err) {
      const msg = (err as Error).message || '更新失败'
      setUpdateBusy(false)
      setReconnecting(false)
      setUpdateInfo((prev) =>
        prev ? { ...prev, state: 'error', last_error: msg } : { ...emptyUpdate(), state: 'error', last_error: msg },
      )
      setProgress({ visible: true, pct: 0, stage: `更新失败：${msg}`, isError: true })
      notify(`更新失败: ${msg}`)
    }
  }

  const autostartMeta = AUTOSTART_LABELS[autostart?.status || 'disabled'] || AUTOSTART_LABELS.disabled
  const showAutostartMsg = Boolean(
    autostart?.message && autostart.status !== 'enabled' && autostart.status !== 'disabled',
  )
  const latestVer = formatVersion(updateInfo?.latest_version || updateInfo?.current_version || '')
  const busyTasks = Array.isArray(updateInfo?.busy_tasks) ? updateInfo.busy_tasks : []
  const busyNames = busyTasks
    .map((t) => (typeof t === 'string' ? t : t?.name || t?.label || '后台任务'))
    .join('、')
  const canSelfUpdate = updateInfo?.can_self_update !== false

  let startLabel = '确认并安全更新'
  if (reconnecting) startLabel = '正在重启更新...'
  else if (updateBusy) startLabel = '更新处理中...'
  else if (!canSelfUpdate) startLabel = '源码模式不支持一键更新'
  else if (updateInfo?.state === 'ready_to_install') startLabel = '立即重启并完成更新'
  else if (updateInfo?.state === 'error') startLabel = '重试安全更新'
  const startDisabled = updateBusy || reconnecting || !canSelfUpdate

  const releaseUrl =
    updateInfo?.release_url && /^https?:\/\//i.test(updateInfo.release_url)
      ? updateInfo.release_url
      : GITHUB_RELEASES_URL

  return (
    <div className="wt-s-stack">
      <Panel title="启动与引导">
        <div className="wt-s-btnrow">
          <Toggle
            label="Windows 开机自动启动 WorkTrace（写入当前用户启动项）"
            checked={cfg.server.auto_start}
            onChange={(v) => change((d) => void (d.server.auto_start = v))}
          />
          <Badge tone={autostartMeta.tone}>{autostartMeta.text}</Badge>
          {autostart?.can_auto_repair ? (
            <button type="button" disabled={autostartBusy} onClick={() => void repairAutostart()}>
              一键修复
            </button>
          ) : null}
          <button type="button" disabled={autostartBusy} onClick={() => void refreshAutostart()}>
            重新校验
          </button>
        </div>
        {showAutostartMsg ? <Note tone="warn">{autostart?.message}</Note> : null}
        <hr className="wt-s-divider" />
        <div className="wt-s-btnrow">
          <button type="button" onClick={() => openOnboarding(1)}>
            重新打开新手引导
          </button>
          <Note>重新查看 LLM 配置、MCP 一键接入与工作目录/开机自启向导</Note>
        </div>
      </Panel>

      <Panel title="软件版本与自动更新">
        <div className="wt-s-mono">{updateStatusText(updateInfo)}</div>
        <div className="wt-s-btnrow">
          <button type="button" disabled={checking} onClick={() => void checkForUpdates()}>
            {checking ? '检查中...' : '立即检查更新'}
          </button>
          {updateInfo?.has_update ? (
            <button type="button" className="primary" onClick={() => void openUpdateModal()}>
              查看并更新
            </button>
          ) : null}
        </div>
        <Toggle
          label="自动检查 GitHub Release 新版本"
          checked={cfg.update.enabled}
          onChange={(v) => change((d) => void (d.update.enabled = v))}
        />
        <Grid cols={2}>
          <NumberField
            label="检查间隔（小时）"
            min={1}
            max={168}
            value={cfg.update.check_interval_hours}
            fallback={6}
            placeholder="6"
            onCommit={(v) => change((d) => void (d.update.check_interval_hours = v))}
          />
          <Field label="可选 GitHub 下载加速前缀（留空直连）">
            <input
              type="text"
              value={cfg.update.download_proxy_prefix}
              placeholder="例如 https://mirror.example.com/"
              onChange={(e) =>
                change((d) => void (d.update.download_proxy_prefix = e.target.value.trim()))
              }
            />
          </Field>
        </Grid>
      </Panel>

      {modalOpen ? (
        <div
          className="wt-s-overlay"
          onClick={(e) => {
            if (e.target === e.currentTarget) closeUpdateModal()
          }}
        >
          <div
            className="wt-s-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="wt-update-dialog-title"
          >
            <div className="wt-s-dialog-head">
              <div className="wt-s-btnrow">
                <h2 className="wt-s-dialog-title" id="wt-update-dialog-title">
                  软件更新
                </h2>
                <span className="wt-s-badge wt-s-badge-off wt-s-mono">
                  {formatVersion(updateInfo?.current_version)} → {latestVer}
                </span>
              </div>
              <button type="button" aria-label="关闭" disabled={reconnecting} onClick={closeUpdateModal}>
                关闭
              </button>
            </div>

            {!canSelfUpdate ? (
              <div className="wt-s-sub">
                <div className="wt-s-sub-title">当前为源码运行模式</div>
                <Note>
                  仅打包后的单文件 WorkTrace.exe 支持一键自动替换更新。你可以点击下方链接前往 GitHub
                  手动下载或通过 Git 更新代码。
                </Note>
              </div>
            ) : null}

            {busyTasks.length ? (
              <div className="wt-s-sub">
                <div className="wt-s-sub-title">检测到当前有进行中的后台任务</div>
                <Note>
                  当前正在执行：{busyNames}
                  。点击确认更新后，系统会等待任务平稳完成并保存 SQLite 数据库，再自动重启切换至{' '}
                  {latestVer}。
                </Note>
              </div>
            ) : null}

            <SubSection title="更新说明">
              <div className="wt-s-note wt-s-prewrap">
                {updateInfo?.release_notes?.trim()
                  ? updateInfo.release_notes
                  : '暂无发布说明'}
              </div>
            </SubSection>

            {progress.visible ? (
              <div className="wt-s-stack">
                <div className="wt-s-progress" role="progressbar" aria-label="更新进度">
                  <div
                    className="wt-s-progress-bar"
                    style={{ width: `${progress.indeterminate ? 100 : Math.max(0, Math.min(100, progress.pct))}%` }}
                  />
                </div>
                <Note tone={progress.isError ? 'error' : 'muted'}>{progress.stage}</Note>
              </div>
            ) : null}

            <div className="wt-s-dialog-footer">
              <a href={releaseUrl} target="_blank" rel="noopener noreferrer">
                前往 GitHub 手动下载
              </a>
              <div className="wt-s-spacer" />
              <button type="button" disabled={reconnecting} onClick={closeUpdateModal}>
                取消
              </button>
              <button
                type="button"
                className="primary"
                disabled={startDisabled}
                onClick={() => void startSafeUpdate()}
              >
                {startLabel}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
}

function emptyUpdate(): UpdateStatus {
  return {
    state: 'idle',
    enabled: true,
    current_version: '',
    latest_version: '',
    target_version: '',
    has_update: false,
    can_self_update: true,
    release_url: '',
    release_notes: '',
    last_checked_at: '',
    last_error: '',
    progress_pct: 0,
    busy_tasks: [],
  }
}
