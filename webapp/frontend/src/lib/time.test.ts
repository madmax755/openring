import { describe, expect, it } from 'vitest'
import { formatDayLabel, formatRelativeTime } from '@/lib/time'
import { minutesUntilMorning } from '@/lib/snooze'

describe('formatRelativeTime', () => {
  const now = new Date(2026, 5, 10, 12, 0).getTime()
  it('rounds to the nearest useful unit', () => {
    expect(formatRelativeTime(now - 20_000, now)).toBe('just now')
    expect(formatRelativeTime(now - 5 * 60_000, now)).toBe('5 min ago')
    expect(formatRelativeTime(now - 3 * 3_600_000, now)).toBe('3 h ago')
    expect(formatRelativeTime(now - 30 * 3_600_000, now)).toBe('yesterday')
  })
  it('never shows a negative time when clocks disagree', () => {
    expect(formatRelativeTime(now + 120_000, now)).toBe('just now')
  })
  it('is empty for an unparseable time', () => {
    expect(formatRelativeTime('not a date', now)).toBe('')
  })
})

describe('formatDayLabel', () => {
  it('names today and yesterday', () => {
    const now = new Date(2026, 5, 10, 12, 0).getTime()
    expect(formatDayLabel(new Date(2026, 5, 10, 1, 0).getTime(), now)).toBe('Today')
    expect(formatDayLabel(new Date(2026, 5, 9, 23, 0).getTime(), now)).toBe('Yesterday')
  })
})

describe('minutesUntilMorning', () => {
  it('counts to 07:00 today before seven, tomorrow after', () => {
    expect(minutesUntilMorning(new Date(2026, 5, 10, 6, 0))).toBe(60)
    expect(minutesUntilMorning(new Date(2026, 5, 10, 22, 0))).toBe(9 * 60)
  })
})
