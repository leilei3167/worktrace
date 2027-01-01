import { beforeEach, describe, expect, it } from 'vitest'
import { clearDraft, isDraftDirty, loadDraft, saveDraft, type DraftSnapshot } from './draft'

const snapshot: DraftSnapshot = {
  markdown: '## 草稿',
  baseline: '## 已保存',
  activeId: 7,
  activeMeta: {
    id: 7,
    report_type: 'weekly',
    report_date: '2027-01-08',
    start_date: '2027-01-04',
    end_date: '2027-01-10',
    source: 'auto',
    style: 'detailed',
  },
  reportType: 'weekly',
  style: 'detailed',
  selectedDate: '2027-01-08',
  promptTab: 'weekly',
  prompts: { daily: '日报', weekly: '周报' },
  promptBaseline: { daily: '日报', weekly: '旧周报' },
}

describe('草稿存档', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('保存后完整恢复', () => {
    saveDraft(snapshot)
    expect(loadDraft()).toEqual(snapshot)
  })

  it('清除后不再恢复', () => {
    saveDraft(snapshot)
    clearDraft()
    expect(loadDraft()).toBeNull()
  })

  it('存档损坏时当作没有草稿', () => {
    localStorage.setItem('worktrace.reports.draft.v1', '{不是合法 JSON')
    expect(loadDraft()).toBeNull()
  })

  it('缺少提示词字段时丢弃存档', () => {
    localStorage.setItem(
      'worktrace.reports.draft.v1',
      JSON.stringify({ markdown: '半截内容', prompts: { daily: '只有日报' } }),
    )
    expect(loadDraft()).toBeNull()
  })

  it('非法枚举值回退到默认值', () => {
    localStorage.setItem(
      'worktrace.reports.draft.v1',
      JSON.stringify({
        markdown: '内容',
        reportType: 'monthly',
        style: 'fancy',
        promptTab: 'yearly',
        selectedDate: 42,
        prompts: { daily: 'a', weekly: 'b' },
        promptBaseline: { daily: 'a', weekly: 'b' },
      }),
    )
    const draft = loadDraft()
    expect(draft).toMatchObject({
      markdown: '内容',
      baseline: '',
      reportType: 'daily',
      style: 'concise',
      promptTab: 'daily',
      selectedDate: '',
      activeId: null,
      activeMeta: null,
    })
  })

  it('内容或提示词与服务端基线不一致即视为未保存', () => {
    expect(isDraftDirty({ ...snapshot, markdown: snapshot.baseline, prompts: snapshot.promptBaseline })).toBe(false)
    expect(isDraftDirty({ ...snapshot, markdown: '改动', prompts: snapshot.promptBaseline })).toBe(true)
    expect(
      isDraftDirty({ ...snapshot, markdown: snapshot.baseline, prompts: { daily: '日报', weekly: '改过' } }),
    ).toBe(true)
  })
})
