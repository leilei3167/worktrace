import { describe, expect, it } from 'vitest'
import { dayMarkers, errorMessage, isAutoSource, previewOf, updatedTimeOf } from './model'
import type { SavedReportMeta } from './types'
import { reportMeta } from './fakeWorkTrace'

describe('报告展示规则', () => {
  it('识别自动来源', () => {
    expect(isAutoSource('auto')).toBe(true)
    expect(isAutoSource('AI_AUTO')).toBe(true)
    expect(isAutoSource('scheduled')).toBe(true)
    expect(isAutoSource('manual')).toBe(false)
    expect(isAutoSource(undefined)).toBe(false)
  })

  it('摘要压成单行并截断到 88 字', () => {
    expect(previewOf(reportMeta({ id: 1, preview: ' 第一行\n\n  第二行  ' }))).toBe('第一行 第二行')
    expect(previewOf(reportMeta({ id: 1, preview: '字'.repeat(120) }))).toHaveLength(88)
    expect(previewOf(reportMeta({ id: 1, preview: undefined }))).toBe('')
  })

  it('更新时间取到分钟，缺失时留空', () => {
    expect(updatedTimeOf('2027-01-05T09:30:15+08:00')).toBe('09:30')
    expect(updatedTimeOf('')).toBe('')
    expect(updatedTimeOf(undefined)).toBe('')
  })

  it('日历标记按手动、自动、周报顺序去重', () => {
    const items: SavedReportMeta[] = [
      reportMeta({ id: 1, source: 'auto', report_type: 'daily' }),
      reportMeta({ id: 2, source: 'manual', report_type: 'weekly' }),
      reportMeta({ id: 3, source: 'manual', report_type: 'daily' }),
    ]
    expect(dayMarkers(items)).toEqual(['手动生成', 'AI 自动生成', '周报'])
    expect(dayMarkers([])).toEqual([])
  })

  it('错误信息兼容非 Error 抛出值', () => {
    expect(errorMessage(new Error('出错了'))).toBe('出错了')
    expect(errorMessage('字符串错误')).toBe('字符串错误')
  })
})
