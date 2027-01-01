import { describe, expect, it } from 'vitest'
import {
  cardText,
  cardTimeLabel,
  categoryLabel,
  detailExtraText,
  detailSections,
  filterCards,
  isManualCard,
  normalizeKeyOutputs,
} from './cardModel'
import type { WorkCard } from './types'

const base: WorkCard = {
  id: 1,
  date: '2026-05-08',
  title: '评审接口方案',
  project: 'WorkTrace',
  category: 'coding',
  summary: '评审了接口',
  key_outputs: ['接口草案'],
}

describe('normalizeKeyOutputs', () => {
  it('接受数组并去掉空项', () => {
    expect(normalizeKeyOutputs(['  接口草案 ', '', null, '字段清单'])).toEqual([
      '接口草案',
      '字段清单',
    ])
  })

  it('解析 JSON 数组字符串', () => {
    expect(normalizeKeyOutputs('["a","b"]')).toEqual(['a', 'b'])
  })

  it('按行拆分并去掉列表符号', () => {
    expect(normalizeKeyOutputs('- 第一项\n* 第二项\n• 第三项\n\n第四项')).toEqual([
      '第一项',
      '第二项',
      '第三项',
      '第四项',
    ])
  })

  it('空值返回空数组', () => {
    expect(normalizeKeyOutputs(undefined)).toEqual([])
    expect(normalizeKeyOutputs('   ')).toEqual([])
  })
})

describe('cardTimeLabel', () => {
  it('优先使用 time_point', () => {
    expect(cardTimeLabel({ ...base, time_point: '09:30' })).toBe('09:30')
  })

  it('从时间戳里取 HH:MM，缺时间时给出占位', () => {
    expect(cardTimeLabel({ ...base, end_time: '2026-05-08T10:15:00' })).toBe('10:15')
    expect(cardTimeLabel(base)).toBe('--:--')
  })
})

describe('categoryLabel / isManualCard', () => {
  it('把分类代码翻成中文，未知分类原样返回', () => {
    expect(categoryLabel('coding')).toBe('研发/编码')
    expect(categoryLabel('ops')).toBe('运维/发布')
    expect(categoryLabel('custom')).toBe('custom')
    expect(categoryLabel('')).toBe('')
  })

  it('识别手动卡片', () => {
    expect(isManualCard({ ...base, is_manual: true })).toBe(true)
    expect(isManualCard({ ...base, generated_by: 'manual' })).toBe(true)
    expect(isManualCard({ ...base, generated_by: 'rule' })).toBe(false)
  })
})

describe('filterCards', () => {
  const cards: WorkCard[] = [
    base,
    { ...base, id: 2, title: '站会同步', category: 'meeting', project: '', summary: '同步进度', key_outputs: ['进度'] },
  ]

  it('关键词匹配标题、摘要、项目、分类名和产出', () => {
    expect(filterCards(cards, { query: '站会' }).map((c) => c.id)).toEqual([2])
    expect(filterCards(cards, { query: 'worktrace' }).map((c) => c.id)).toEqual([1])
    expect(filterCards(cards, { query: '会议' }).map((c) => c.id)).toEqual([2])
    expect(filterCards(cards, { query: '接口草案' }).map((c) => c.id)).toEqual([1])
  })

  it('按分类代码过滤，条件可以叠加', () => {
    expect(filterCards(cards, { category: 'meeting' }).map((c) => c.id)).toEqual([2])
    expect(filterCards(cards, { category: 'meeting', query: '接口' })).toEqual([])
    expect(filterCards(cards, {})).toHaveLength(2)
  })
})

describe('cardText', () => {
  it('拼出标题、摘要和关键产出，供复制与检索使用', () => {
    const text = cardText({ ...base, key_outputs: ['接口草案', '字段清单'] })
    expect(text).toBe('评审接口方案\n\n评审了接口\n\n关键产出:\n- 接口草案\n- 字段清单')
  })
})

describe('detailSections', () => {
  it('AI 轮次按用户提问与助手答复分段', () => {
    const sections = detailSections(
      { source_type: 'ai_turn', user_prompt: '补齐字段', assistant_reply: '已补齐' },
      'ai_turn',
    )
    expect(sections).toEqual([
      { heading: '用户提问', text: '补齐字段' },
      { heading: '助手答复', text: '已补齐' },
    ])
  })

  it('AI 会话把每个轮次展开', () => {
    const sections = detailSections({
      source_type: 'ai_session',
      turns: [
        { turn_index: 1, timestamp: '2026-05-08T09:00:00', user_prompt: '问题一', assistant_reply: '答复一' },
        { turn_index: 2, timestamp: '2026-05-08T09:05:00', user_prompt: '问题二' },
      ],
    })
    expect(sections).toHaveLength(2)
    expect(sections[0]).toEqual({ heading: '轮次 #1 · 2026-05-08 09:00:00', text: '问题一\n\n助手：答复一' })
    expect(sections[1]).toEqual({ heading: '轮次 #2 · 2026-05-08 09:05:00', text: '问题二' })
  })

  it('普通记录取正文，并附带关键产出', () => {
    const sections = detailSections({
      source_type: 'window',
      window_title: 'DESIGN.md - Visual Studio Code',
      process_name: 'Code.exe',
      full_text: '编辑了设计规范',
      key_outputs: ['规范更新'],
    })
    expect(sections).toEqual([
      { heading: '', text: '编辑了设计规范' },
      { heading: '关键产出', text: '- 规范更新' },
    ])
  })

  it('窗口记录没有正文时用窗口标题兜底', () => {
    const sections = detailSections({
      source_type: 'window',
      window_title: 'DESIGN.md - Visual Studio Code',
      process_name: 'Code.exe',
    })
    expect(sections).toHaveLength(1)
    expect(sections[0].text).toContain('DESIGN.md - Visual Studio Code')
  })
})

describe('detailExtraText', () => {
  it('返回与卡片摘要不同的完整正文', () => {
    expect(
      detailExtraText({ summary: '评审了接口', full_detail: '逐条核对字段' }, '评审了接口'),
    ).toBe('逐条核对字段')
    expect(detailExtraText({ summary: '评审了接口', full_detail: '评审了接口' }, '评审了接口')).toBe('')
    expect(detailExtraText({}, '评审了接口')).toBe('')
  })
})
