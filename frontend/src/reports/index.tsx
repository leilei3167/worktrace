import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { PageProps } from '../shared'
import './reports.css'
import {
  createSavedReport,
  deleteSavedReport,
  fetchConfig,
  fetchDailyReportsInRange,
  fetchReportCalendar,
  fetchReportContext,
  fetchSavedReport,
  fetchStatus,
  saveConfig,
  startReportStream,
  updateSavedReport,
  writeDailyMemory,
} from './api'
import { calendarCells, monthOf, shiftMonth, todayIso, weekRange } from './dates'
import { clearDraft, isDraftDirty, loadDraft, saveDraft } from './draft'
import { EditorPanel } from './EditorPanel'
import { HistoryPanel } from './HistoryPanel'
import { errorMessage, isAutoSource, pickBestDailyRefs, reportTypeLabel, sourceLabel } from './model'
import { PROMPT_PRESETS } from './presets'
import { PromptPanel } from './PromptPanel'
import { readSseResponse } from './stream'
import { Toolbar } from './Toolbar'
import type {
  PromptPair,
  ReportStyle,
  ReportType,
  SavedReportMeta,
  StreamEvent,
} from './types'

const EMPTY_PROMPTS: PromptPair = { daily: '', weekly: '' }

async function fetchStatusOrNull() {
  try {
    return await fetchStatus()
  } catch {
    return null
  }
}

export default function Reports(props: PageProps) {
  const { date, setDate, navigate, refresh, notify, setDirty } = props

  const toastRef = useRef(notify)
  toastRef.current = notify
  const toast = useCallback((message: string) => toastRef.current(message), [])
  const setDirtyRef = useRef(setDirty)
  setDirtyRef.current = setDirty

  const [restoredDraft] = useState(() => loadDraft())
  const [selectedDate, setSelectedDate] = useState(restoredDraft?.selectedDate || date)
  const [reportType, setReportType] = useState<ReportType>(restoredDraft?.reportType ?? 'daily')
  const [style, setStyle] = useState<ReportStyle>(restoredDraft?.style ?? 'concise')
  const [llmConfigured, setLlmConfigured] = useState<boolean | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reloadToken, setReloadToken] = useState(0)
  const [calMonth, setCalMonth] = useState(() => monthOf(restoredDraft?.selectedDate || date))
  const [calDays, setCalDays] = useState<Record<string, SavedReportMeta[]>>({})
  const [weekRefs, setWeekRefs] = useState<SavedReportMeta[]>([])
  const [markdown, setMarkdown] = useState(restoredDraft?.markdown ?? '')
  const [baseline, setBaseline] = useState(restoredDraft?.baseline ?? '')
  const [activeId, setActiveId] = useState<number | null>(restoredDraft?.activeId ?? null)
  const [activeMeta, setActiveMeta] = useState<SavedReportMeta | null>(
    restoredDraft?.activeMeta ?? null,
  )
  const [promptTab, setPromptTab] = useState<ReportType>(restoredDraft?.promptTab ?? 'daily')
  const [promptOpen, setPromptOpen] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(true)
  const [prompts, setPrompts] = useState<PromptPair>(restoredDraft?.prompts ?? EMPTY_PROMPTS)
  const [promptBaseline, setPromptBaseline] = useState<PromptPair>(
    restoredDraft?.promptBaseline ?? EMPTY_PROMPTS,
  )
  const [saving, setSaving] = useState(false)
  const [promptSaving, setPromptSaving] = useState(false)
  const [memoryWriting, setMemoryWriting] = useState(false)
  const [streamingStage, setStreamingStage] = useState<string | null>(null)
  const [streamError, setStreamError] = useState<string | null>(null)
  const [retryType, setRetryType] = useState<ReportType>('daily')
  const [dataVersion, setDataVersion] = useState(0)

  // 草稿里带着未保存的提示词修改时才跳过服务端默认值
  const restoredPromptEdits = Boolean(
    restoredDraft &&
      (restoredDraft.prompts.daily !== restoredDraft.promptBaseline.daily ||
        restoredDraft.prompts.weekly !== restoredDraft.promptBaseline.weekly),
  )
  const promptsInitializedRef = useRef(restoredPromptEdits)
  const abortRef = useRef<AbortController | null>(null)
  const streaming = streamingStage !== null

  // 壳层日期变化时跟随选中日期与日历月份；挂载时保留草稿里的日期
  const lastShellDateRef = useRef(date)
  useEffect(() => {
    if (lastShellDateRef.current === date) return
    lastShellDateRef.current = date
    setSelectedDate(date)
    setCalMonth(monthOf(date))
  }, [date])

  const restoreDate = useRef(restoredDraft?.selectedDate)
  useEffect(() => {
    if (restoreDate.current && restoreDate.current !== date) setDate(restoreDate.current)
    restoreDate.current = undefined
  }, [date, setDate])

  useEffect(() => {
    let alive = true
    const run = async () => {
      try {
        const [context, status] = await Promise.all([
          fetchReportContext({ reportType, date: selectedDate, style }),
          fetchStatusOrNull(),
        ])
        if (!alive) return
        const configured = Boolean(context.llm_configured ?? status?.llm_configured)
        setLlmConfigured(configured)
        setLoadError(null)
        if (!promptsInitializedRef.current) {
          promptsInitializedRef.current = true
          const nextPrompts: PromptPair = {
            daily: context.report_prompt ?? status?.report_prompt ?? '',
            weekly: context.weekly_report_prompt ?? status?.weekly_report_prompt ?? '',
          }
          setPrompts(nextPrompts)
          setPromptBaseline(nextPrompts)
        }
      } catch (err) {
        if (!alive) return
        const message = errorMessage(err)
        setLoadError(message)
        toast(`加载报表状态失败: ${message}`)
      }
    }
    void run()
    return () => {
      alive = false
    }
  }, [reportType, selectedDate, style, refresh, reloadToken, toast])

  const loadCalendar = useCallback(
    async (month: string): Promise<Record<string, SavedReportMeta[]>> => {
      try {
        const payload = await fetchReportCalendar(month)
        const days = payload?.days ?? {}
        setCalDays(days)
        return days
      } catch (err) {
        toast(`加载报告日历失败: ${errorMessage(err)}`)
        return {}
      }
    },
    [toast],
  )

  useEffect(() => {
    void loadCalendar(calMonth)
  }, [calMonth, refresh, dataVersion, loadCalendar])

  const scope = useMemo(() => weekRange(selectedDate), [selectedDate])

  useEffect(() => {
    let alive = true
    const run = async () => {
      try {
        const payload = await fetchDailyReportsInRange(scope.start, scope.end)
        if (!alive) return
        setWeekRefs(pickBestDailyRefs(payload?.reports ?? []))
      } catch {
        if (alive) setWeekRefs([])
      }
    }
    void run()
    return () => {
      alive = false
    }
  }, [scope.start, scope.end, refresh, dataVersion])

  const dayItems = useMemo(
    () => calDays[selectedDate] ?? [],
    [calDays, selectedDate],
  )
  const cells = useMemo(() => calendarCells(calMonth), [calMonth])
  const markdownDirty = markdown !== baseline
  const dirty = isDraftDirty({ markdown, baseline, prompts, promptBaseline })

  useEffect(() => {
    setDirtyRef.current(dirty)
  }, [dirty])

  useEffect(() => {
    // 离开页面时由壳层决定是否保留草稿，这里只解除本页的未保存标记
    return () => setDirtyRef.current(false)
  }, [])

  useEffect(() => {
    if (!dirty) {
      clearDraft()
      return
    }
    saveDraft({
      markdown,
      baseline,
      activeId,
      activeMeta,
      reportType,
      style,
      selectedDate,
      promptTab,
      prompts,
      promptBaseline,
    })
  }, [
    dirty,
    markdown,
    baseline,
    activeId,
    activeMeta,
    reportType,
    style,
    selectedDate,
    promptTab,
    prompts,
    promptBaseline,
  ])

  const applyReport = useCallback(
    (report: Partial<SavedReportMeta> & { markdown?: string }) => {
      const content = String(report.markdown ?? '')
      setMarkdown(content)
      setBaseline(content)
      setActiveId(typeof report.id === 'number' ? report.id : null)
      setActiveMeta(typeof report.id === 'number' ? (report as SavedReportMeta) : null)
      if (report.report_type) setReportType(report.report_type)
      if (report.style === 'concise' || report.style === 'detailed') setStyle(report.style)
      if (report.report_date) {
        setSelectedDate(report.report_date)
        setDate(report.report_date)
        setCalMonth(monthOf(report.report_date))
      }
    },
    [setDate],
  )

  const clearActiveReport = useCallback(() => {
    setActiveId(null)
    setActiveMeta(null)
    setMarkdown('')
    setBaseline('')
  }, [])

  const selection = useRef(0)
  const openSavedReport = useCallback(
    async (id: number, confirmed = false) => {
      if (saving || streaming) return
      if (
        !confirmed && markdownDirty &&
        !window.confirm('当前草稿有未保存修改，打开已保存报告将丢弃这些修改。是否继续？')
      ) {
        return
      }
      try {
        const current = ++selection.current
        const report = await fetchSavedReport(id)
        if (current !== selection.current) return
        if (!report) {
          toast('未找到该报告记录')
          return
        }
        applyReport(report)
      } catch (err) {
        toast(`读取报告失败: ${errorMessage(err)}`)
      }
    },
    [applyReport, markdownDirty, toast, saving, streaming],
  )

  const selectCalendarDate = useCallback(
    async (nextDate: string) => {
      if (saving || streaming) return
      if (markdownDirty && !window.confirm('切换报告日期将丢弃未保存的正文，是否继续？')) return
      const current = ++selection.current
      clearActiveReport()
      setSelectedDate(nextDate)
      setDate(nextDate)
      const month = monthOf(nextDate)
      let days = calDays
      if (month !== calMonth) {
        // 先拿到目标月份的数据才能决定是否自动打开当天首份报告；
        // 月份变化后上面的日历 effect 会再刷新一次，保证状态最新。
        setCalMonth(month)
        days = await loadCalendar(month)
      }
      const items = days[nextDate] ?? []
      if (current === selection.current && items.length > 0) {
        await openSavedReport(items[0].id, true)
      }
    },
    [
      calDays,
      calMonth,
      clearActiveReport,
      loadCalendar,
      markdownDirty,
      openSavedReport,
      saving,
      streaming,
      setDate,
    ],
  )

  const removeReport = useCallback(
    async (id: number) => {
      if (!window.confirm('确定要删除这份已保存的报告吗？删除后无法恢复。')) return
      try {
        await deleteSavedReport(id)
        if (activeId === id) clearActiveReport()
        setDataVersion((v) => v + 1)
        toast('已删除报告')
      } catch (err) {
        toast(`删除报告失败: ${errorMessage(err)}`)
      }
    },
    [activeId, clearActiveReport, toast],
  )

  const saveReportDraft = useCallback(async () => {
    if (!markdown.trim()) {
      toast('报告内容为空，请先生成或输入内容')
      return
    }
    setSaving(true)
    try {
      if (activeId !== null && activeMeta?.report_date === selectedDate) {
        const result = await updateSavedReport(activeId, { markdown })
        if (result?.report) setActiveMeta(result.report)
      } else {
        const range =
          reportType === 'weekly' ? weekRange(selectedDate) : { start: selectedDate, end: selectedDate }
        const result = await createSavedReport({
          reportType,
          date: selectedDate,
          startDate: range.start,
          endDate: range.end,
          markdown,
          style,
        })
        const meta = result?.report
        const savedId = typeof result?.id === 'number' ? result.id : (meta?.id ?? null)
        setActiveId(savedId)
        if (meta) {
          setActiveMeta(meta)
        } else if (savedId !== null) {
          setActiveMeta({
            id: savedId,
            report_type: reportType,
            report_date: selectedDate,
            start_date: range.start,
            end_date: range.end,
            source: 'manual',
            style,
          })
        }
      }
      setBaseline(markdown)
      setDataVersion((v) => v + 1)
      toast('报告修改已保存')
    } catch (err) {
      toast(`保存报告失败: ${errorMessage(err)}`)
    } finally {
      setSaving(false)
    }
  }, [activeId, activeMeta, markdown, reportType, selectedDate, style, toast])

  const copyMarkdown = useCallback(async () => {
    try {
      if (!navigator.clipboard?.writeText) throw new Error('剪贴板不可用')
      await navigator.clipboard.writeText(markdown)
      toast('报告内容已复制到剪贴板')
    } catch {
      toast('复制失败，请手动选择文本后复制')
    }
  }, [markdown, toast])

  const writeMemory = useCallback(async () => {
    setMemoryWriting(true)
    try {
      const result = await writeDailyMemory(selectedDate)
      toast(`已写入每日记忆: ${result?.memory_path ?? ''}`)
    } catch (err) {
      toast(`写入每日记忆失败: ${errorMessage(err)}`)
    } finally {
      setMemoryWriting(false)
    }
  }, [selectedDate, toast])

  const savePrompt = useCallback(async () => {
    const tab = promptTab
    const value = prompts[tab]
    setPromptSaving(true)
    try {
      const config = await fetchConfig()
      const llm = {
        ...config.llm,
        ...(tab === 'weekly' ? { weekly_report_prompt: value } : { report_prompt: value }),
      }
      await saveConfig({ ...config, llm })
      setPromptBaseline((current) => ({ ...current, [tab]: value }))
      toast(tab === 'weekly' ? '默认周报提示词已保存' : '默认日报提示词已保存')
    } catch (err) {
      toast(`保存提示词失败: ${errorMessage(err)}`)
    } finally {
      setPromptSaving(false)
    }
  }, [promptTab, prompts, toast])

  const applyPreset = useCallback(
    (presetKey: string) => {
      const preset = PROMPT_PRESETS.find((item) => item.key === presetKey)
      if (!preset) return
      const targetTab = preset.tab ?? promptTab
      setPromptTab(targetTab)
      setPrompts((current) => ({ ...current, [targetTab]: preset.text }))
      toast(`已填充「${preset.label}」提示词`)
    },
    [promptTab, toast],
  )

  const stopStream = useCallback(() => {
    abortRef.current?.abort()
  }, [])

  const generateReport = useCallback(
    async (targetType: ReportType, options?: { skipConfirm?: boolean }) => {
      if (!llmConfigured || abortRef.current) return
      const type: ReportType = targetType === 'weekly' ? 'weekly' : 'daily'
      const hasUnsavedEdits = markdown.trim() !== '' && markdown !== baseline
      if (
        !options?.skipConfirm &&
        hasUnsavedEdits &&
        !window.confirm('生成新报告会替换当前未保存的草稿，是否继续？')
      ) {
        return
      }

      const controller = new AbortController()
      abortRef.current = controller
      const backup = markdown
      setRetryType(type)
      setReportType(type)
      setStreamError(null)
      setStreamingStage(
        type === 'weekly' ? '正在汇总本周工作轨迹与当周已保存日报...' : '正在汇总当日工作轨迹...',
      )
      setMarkdown('')

      let full = ''
      let eventError: string | null = null
      let doneEvent: StreamEvent | null = null

      const onEvent = (raw: unknown): void => {
        if (!raw || typeof raw !== 'object') return
        const event = raw as StreamEvent
        if (event.type === 'stage' || event.type === 'status') {
          const message = event.message || event.stage
          if (message) setStreamingStage(message)
        } else if (event.type === 'delta') {
          const chunk = String(event.content ?? '')
          if (chunk) {
            full += chunk
            setMarkdown(full)
            setStreamingStage(`大模型流式生成中 · 已输出 ${full.length} 字`)
          }
        } else if (event.type === 'error') {
          eventError = event.message || '生成失败'
        } else if (event.type === 'done') {
          doneEvent = event
          if (typeof event.markdown === 'string' && event.markdown.length >= full.length) {
            full = event.markdown
            setMarkdown(full)
          }
        }
      }

      try {
        const response = await startReportStream(
          {
            reportType: type,
            date: selectedDate,
            style,
            customPrompt: type === 'weekly' ? prompts.weekly : prompts.daily,
          },
          controller.signal,
        )
        if (!response.ok) {
          const detail = await response.text()
          throw new Error(`${response.status} ${detail}`.trim())
        }
        await readSseResponse(response, onEvent)
        if (eventError) throw new Error(eventError)

        const done = doneEvent as StreamEvent | null
        const savedId = done?.saved_report_id
        if (typeof savedId === 'number') {
          const reportDate = done?.report_date || selectedDate
          setActiveId(savedId)
          setActiveMeta({
            id: savedId,
            report_type: done?.report_type === 'weekly' ? 'weekly' : type,
            report_date: reportDate,
            start_date: reportDate,
            end_date: reportDate,
            source: String(done?.source ?? 'manual'),
            style,
          })
          setBaseline(full)
          setDataVersion((v) => v + 1)
          const refCount = Number(done?.referenced_daily_count ?? 0)
          if (type === 'weekly' && refCount > 0) {
            toast(`周报生成成功并已自动保存（已参考当周 ${refCount} 份日报）`)
          } else {
            toast(`${reportTypeLabel(type)}生成成功并已自动保存`)
          }
        } else {
          toast(`${reportTypeLabel(type)}生成成功`)
        }
      } catch (err) {
        if ((err as Error | null)?.name === 'AbortError') {
          if (!full.trim()) setMarkdown(backup)
          toast(`已停止生成，保留已输出的 ${full.length} 字`)
        } else {
          const message = errorMessage(err)
          setStreamError(message)
          setMarkdown(backup)
          toast(`LLM 生成报告失败: ${message}`)
        }
      } finally {
        abortRef.current = null
        setStreamingStage(null)
      }
    },
    [baseline, llmConfigured, markdown, prompts, selectedDate, style, toast],
  )

  const badgeText =
    activeId !== null && activeMeta
      ? `${activeMeta.report_date || selectedDate} ${reportTypeLabel(activeMeta.report_type)} · ${sourceLabel(activeMeta.source)}`
      : `未保存${reportTypeLabel(reportType)}草稿`
  const badgeAuto = Boolean(activeMeta && isAutoSource(activeMeta.source))

  const promptDirty =
    prompts.daily !== promptBaseline.daily || prompts.weekly !== promptBaseline.weekly

  if (llmConfigured === null) {
    return (
      <section className="reports-page">
        {loadError ? (
          <div className="panel rep-message" role="alert">
            <p>加载报表状态失败：{loadError}</p>
            <button type="button" onClick={() => setReloadToken((v) => v + 1)}>
              重试
            </button>
          </div>
        ) : (
          <div className="panel rep-message" role="status">
            正在加载报告工作区...
          </div>
        )}
      </section>
    )
  }

  return (
    <section className="reports-page">
      <Toolbar
        selectedDate={selectedDate}
        style={style}
        reportType={reportType}
        llmConfigured={llmConfigured}
        historyOpen={historyOpen}
        promptDirty={promptDirty}
        streaming={streaming}
        saving={saving}
        memoryWriting={memoryWriting}
        weekStart={scope.start}
        weekEnd={scope.end}
        weekRefs={weekRefs}
        onDateChange={(next) => void selectCalendarDate(next || todayIso())}
        onStyleChange={setStyle}
        onToggleHistory={() => setHistoryOpen((open) => !open)}
        onOpenPrompts={() => setPromptOpen(true)}
        onOpenSettings={() => navigate('settings')}
        onGenerate={(type) => void generateReport(type)}
        onWriteMemory={() => void writeMemory()}
        onSave={() => void saveReportDraft()}
        onCopy={() => void copyMarkdown()}
      />

      <div className={historyOpen ? 'rep-layout' : 'rep-layout is-history-collapsed'}>
        {historyOpen && (
          <HistoryPanel
            calMonth={calMonth}
            cells={cells}
            calDays={calDays}
            selectedDate={selectedDate}
            dayItems={dayItems}
            activeId={activeId}
            onShiftMonth={(delta) => setCalMonth((current) => shiftMonth(current, delta))}
            onToday={() => void selectCalendarDate(todayIso())}
            onSelectDate={(next) => void selectCalendarDate(next)}
            onOpen={(id) => void openSavedReport(id)}
            onDelete={(id) => void removeReport(id)}
          />
        )}

        <div className="rep-main">
          {streaming && (
            <div className="rep-stream" role="status">
              <span className="rep-stream-dot" aria-hidden="true" />
              <span className="rep-stream-stage">{streamingStage}</span>
              <button type="button" className="ghost" onClick={stopStream}>
                停止生成
              </button>
              <div className="rep-stream-track" aria-hidden="true">
                <div className="rep-stream-bar" />
              </div>
            </div>
          )}

          {streamError && (
            <div className="panel rep-stream-error" role="alert">
              <span>生成失败：{streamError}</span>
              <button
                type="button"
                onClick={() => void generateReport(retryType, { skipConfirm: true })}
              >
                重试
              </button>
            </div>
          )}

          <EditorPanel
            markdown={markdown}
            badgeText={badgeText}
            badgeAuto={badgeAuto}
            streaming={streaming}
            onMarkdownChange={(value) => { selection.current++; setMarkdown(value) }}
          />
        </div>
      </div>

      <PromptPanel
        open={promptOpen}
        promptTab={promptTab}
        prompts={prompts}
        saving={promptSaving}
        onOpenChange={setPromptOpen}
        onTabChange={setPromptTab}
        onPreset={applyPreset}
        onPromptChange={(value) => setPrompts((current) => ({ ...current, [promptTab]: value }))}
        onSave={() => void savePrompt()}
      />
    </section>
  )
}
