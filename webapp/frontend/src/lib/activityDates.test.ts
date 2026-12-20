import { afterEach, describe, expect, it, vi } from 'vitest'
import { activityCalendar, itemsOnDay } from '@/lib/activityDates'
import { localDay } from '@/lib/time'
import type { TimelineItem } from '@/lib/timeline'

const row = (time: number): TimelineItem => ({
  time,
  key: String(time),
  kind: 'motion',
  device_id: 'cam',
  eventIds: [],
  rangAfter: null,
  clips: [],
})

describe('activity dates', () => {
  afterEach(() => vi.unstubAllEnvs())

  it.each([
    [23, 2, 8],
    [25, 10, 1],
  ])('includes exactly one %i-hour day when the clocks change', (hours, month, day) => {
    vi.stubEnv('TZ', 'America/New_York')
    const start = new Date(2026, month, day).getTime()
    const noon = new Date(2026, month, day, 12).getTime()
    const end = new Date(2026, month, day + 1).getTime()
    expect(end - start).toBe(hours * 3_600_000)
    expect(localDay(noon)).toBe(start)
    const items = [end, end - 1, noon, start, start - 1].map(time => row(time))
    expect(itemsOnDay(items, noon)).toEqual(items.slice(1, 4))
    expect(activityCalendar(items).counts.get(start)).toBe(3)
  })

  it('counts rows per day and lists only months with activity, newest first', () => {
    const jan = new Date(2026, 0, 1).getTime()
    const nov = new Date(2025, 10, 1).getTime()
    const last = new Date(2025, 10, 30).getTime()
    const items = [jan + 1000, jan, last, nov].map(time => row(time))
    const { counts, months } = activityCalendar(items)
    expect([...counts]).toEqual([
      [jan, 2],
      [last, 1],
      [nov, 1],
    ])
    expect(months).toEqual([jan, nov])
    expect(itemsOnDay(items, jan - 1)).toEqual([])
  })

  it('keeps missing and invalid timestamps out of both the picker and results', () => {
    const items = [Infinity, NaN, 0, -Infinity].map(time => row(time))
    expect(activityCalendar(items)).toEqual({ counts: new Map(), months: [] })
    expect(itemsOnDay(items, 0)).toEqual([])
  })
})
