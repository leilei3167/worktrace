export interface CalendarCell {
  date: string
  day: number
  inMonth: boolean
}

const pad = (value: number): string => String(value).padStart(2, '0')

export function toIsoDate(dt: Date): string {
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}`
}

export function todayIso(): string {
  return toIsoDate(new Date())
}

export function monthOf(dateIso: string): string {
  const raw = String(dateIso || '').trim()
  if (/^\d{4}-\d{2}/.test(raw)) return raw.slice(0, 7)
  return todayIso().slice(0, 7)
}

function splitMonth(month: string): [number, number] {
  const [y, m] = monthOf(month).split('-').map(Number)
  return [y, m]
}

export function shiftMonth(month: string, delta: number): string {
  const [y, m] = splitMonth(month)
  const shifted = new Date(y, m - 1 + delta, 1)
  return `${shifted.getFullYear()}-${pad(shifted.getMonth() + 1)}`
}

export function monthLabel(month: string): string {
  const [y, m] = splitMonth(month)
  return `${y} 年 ${m} 月`
}

export function weekRange(dateIso: string): { start: string; end: string } {
  const [y, m, d] = String(dateIso || todayIso())
    .split('-')
    .map(Number)
  const base = new Date(y, (m || 1) - 1, d || 1)
  const weekday = base.getDay() // 0 = 周日
  const offsetToMonday = weekday === 0 ? -6 : 1 - weekday
  const monday = new Date(base.getFullYear(), base.getMonth(), base.getDate() + offsetToMonday)
  const sunday = new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + 6)
  return { start: toIsoDate(monday), end: toIsoDate(sunday) }
}

/** 周一为一周起点，补齐整月网格需要的上下月日期。 */
export function calendarCells(month: string): CalendarCell[] {
  const [year, monthNumber] = splitMonth(month)
  const firstDay = new Date(year, monthNumber - 1, 1)
  const leading = (firstDay.getDay() + 6) % 7
  const daysInMonth = new Date(year, monthNumber, 0).getDate()
  const totalCells = Math.ceil((leading + daysInMonth) / 7) * 7
  const cells: CalendarCell[] = []
  for (let i = 0; i < totalCells; i += 1) {
    const dt = new Date(year, monthNumber - 1, 1 - leading + i)
    cells.push({
      date: toIsoDate(dt),
      day: dt.getDate(),
      inMonth: dt.getMonth() === monthNumber - 1,
    })
  }
  return cells
}
