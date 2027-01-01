import { describe, expect, it } from 'vitest'
import { calendarCells, monthLabel, monthOf, shiftMonth, weekRange } from './dates'

describe('日历月份计算', () => {
  it('按周一开头补齐整月网格', () => {
    const cells = calendarCells('2027-01')
    expect(cells).toHaveLength(35)
    expect(cells[0]).toEqual({ date: '2026-12-28', day: 28, inMonth: false })
    expect(cells[3]).toEqual({ date: '2026-12-31', day: 31, inMonth: false })
    expect(cells[4]).toEqual({ date: '2027-01-01', day: 1, inMonth: true })
    expect(cells[34]).toEqual({ date: '2027-01-31', day: 31, inMonth: true })
  })

  it('月末落在周中时补齐下月日期', () => {
    const cells = calendarCells('2026-12')
    expect(cells).toHaveLength(35)
    expect(cells[0]).toEqual({ date: '2026-11-30', day: 30, inMonth: false })
    expect(cells[1]).toEqual({ date: '2026-12-01', day: 1, inMonth: true })
    expect(cells[34]).toEqual({ date: '2027-01-03', day: 3, inMonth: false })
  })

  it('跨年切换月份', () => {
    expect(shiftMonth('2027-01', -1)).toBe('2026-12')
    expect(shiftMonth('2026-12', 1)).toBe('2027-01')
    expect(shiftMonth('2027-03', -1)).toBe('2027-02')
  })

  it('月份标题与日期取月', () => {
    expect(monthLabel('2027-01')).toBe('2027 年 1 月')
    expect(monthLabel('2026-11')).toBe('2026 年 11 月')
    expect(monthOf('2027-01-15')).toBe('2027-01')
  })

  it('周报范围取周一到周日', () => {
    // 2027-01-01 是周五
    expect(weekRange('2027-01-01')).toEqual({ start: '2026-12-28', end: '2027-01-03' })
    // 周日属于当周最后一天
    expect(weekRange('2027-01-03')).toEqual({ start: '2026-12-28', end: '2027-01-03' })
    // 周一是当周第一天
    expect(weekRange('2026-12-28')).toEqual({ start: '2026-12-28', end: '2027-01-03' })
  })
})
