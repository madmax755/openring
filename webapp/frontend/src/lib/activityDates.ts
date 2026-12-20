import { localDay } from '@/lib/time'
import type { TimelineItem } from '@/lib/timeline'

/** Timeline rows arrive newest first. A local day may be 23 or 25 hours long. */
export function itemsOnDay(items: TimelineItem[], time: number): TimelineItem[] {
  const start = localDay(time)
  const end = new Date(start).setHours(24, 0, 0, 0)
  const matches: TimelineItem[] = []
  for (const item of items) {
    if (!item.time || !Number.isFinite(item.time)) continue
    if (item.time < start) break
    if (item.time < end) matches.push(item)
  }
  return matches
}

/** Count visits on each local day and keep months in timeline order. */
export function activityCalendar(items: TimelineItem[]): { counts: Map<number, number>; months: number[] } {
  const counts = new Map<number, number>()
  const months: number[] = []
  for (const { time } of items) {
    if (!time) continue // Missing timestamps become zero in the timeline.
    const day = localDay(time)
    if (!Number.isFinite(day)) continue
    const count = counts.get(day) ?? 0
    counts.set(day, count + 1)
    if (count === 0) {
      const date = new Date(day)
      const month = new Date(date.getFullYear(), date.getMonth(), 1).getTime()
      if (month !== months.at(-1)) months.push(month)
    }
  }
  return { counts, months }
}

export interface DayCounts {
  ding: number
  motion: number
  person: number
}

/** Counts for one local calendar day. Person events count as motion too. */
export function countDay(items: TimelineItem[], day: number): DayCounts {
  const counts = { ding: 0, motion: 0, person: 0 }
  for (const item of itemsOnDay(items, day)) {
    if (item.kind === 'ding') {
      counts.ding++
      if (item.face_detected) counts.person++
    } else {
      counts.motion++
      if (item.kind === 'person') counts.person++
    }
  }
  return counts
}
