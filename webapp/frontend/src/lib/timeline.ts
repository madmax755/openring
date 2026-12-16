import type { Clip, RingEvent } from '@/types'

export type ActivityKind = 'ding' | 'motion' | 'person'

export interface TimelineItem {
  key: string
  kind: ActivityKind
  device_id: string
  /** When it happened (ms): the event, or for a clip on its own, its start. */
  time: number
  event?: RingEvent
  clip?: Clip
}

// A clip belongs to an event when it started within this window around it:
// the recorder needs a moment to react, and a battery camera several seconds
// to wake, so the clip can start up to 90 s late — but never much early.
const MATCH_BEFORE_MS = 5_000
const MATCH_AFTER_MS = 90_000

const parse = (iso: string | null | undefined): number => {
  if (!iso) return NaN
  return new Date(iso).getTime()
}

export const clipStart = (clip: Clip): number => {
  const started = parse(clip.started)
  return Number.isFinite(started) ? started : parse(clip.created)
}

/** Clip length in seconds, when both ends are known. */
export function clipSeconds(clip: Clip): number | null {
  const start = parse(clip.started)
  const end = parse(clip.created)
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null
  return Math.round((end - start) / 1000)
}

export function eventKind(event: RingEvent): ActivityKind {
  if (event.kind === 'ding') return 'ding'
  return event.person_detected ? 'person' : 'motion'
}

/**
 * One list out of two sources: events (from the socket, the last 100) and
 * recordings (from disk, up to the retention period). Each event takes the
 * clip of the same camera whose start is closest to it within the window;
 * pairs are made closest-first, so two events in quick succession do not
 * both claim the same clip. Clips nobody claimed still appear, on their own.
 */
export function buildTimeline(events: RingEvent[], clips: Clip[]): TimelineItem[] {
  const clipsByDevice = new Map<string, { clip: Clip; start: number }[]>()
  for (const clip of clips) {
    const start = parse(clip.started)
    if (!Number.isFinite(start)) continue           // old-style name: cannot be matched
    const list = clipsByDevice.get(clip.device_id) ?? []
    list.push({ clip, start })
    clipsByDevice.set(clip.device_id, list)
  }

  const pairs: { event: RingEvent; clip: Clip; distance: number }[] = []
  for (const event of events) {
    const at = parse(event.timestamp)
    if (!Number.isFinite(at)) continue
    for (const { clip, start } of clipsByDevice.get(event.device_id) ?? []) {
      const delta = start - at
      if (delta >= -MATCH_BEFORE_MS && delta <= MATCH_AFTER_MS) {
        pairs.push({ event, clip, distance: Math.abs(delta) })
      }
    }
  }
  pairs.sort((a, b) => a.distance - b.distance)

  const clipFor = new Map<string, Clip>()   // event id → clip
  const claimed = new Set<string>()         // clip paths
  for (const { event, clip } of pairs) {
    if (clipFor.has(event.id) || claimed.has(clip.path)) continue
    clipFor.set(event.id, clip)
    claimed.add(clip.path)
  }

  const items: TimelineItem[] = []
  const seen = new Set<string>()
  for (const event of events) {
    if (seen.has(event.id)) continue
    seen.add(event.id)
    const time = parse(event.timestamp)
    items.push({
      key: `e:${event.id}`,
      kind: eventKind(event),
      device_id: event.device_id,
      time: Number.isFinite(time) ? time : 0,
      event,
      clip: clipFor.get(event.id),
    })
  }
  for (const clip of clips) {
    if (claimed.has(clip.path)) continue
    items.push({
      key: `c:${clip.path}`,
      kind: clip.kind,
      device_id: clip.device_id,
      time: clipStart(clip) || 0,
      clip,
    })
  }
  return items.sort((a, b) => b.time - a.time)
}

export interface DayCounts { ding: number; motion: number; person: number }

/** Counts for the calendar day containing `now`. Person events count as motion too. */
export function countToday(items: TimelineItem[], now: number): DayCounts {
  const start = new Date(now)
  start.setHours(0, 0, 0, 0)
  const from = start.getTime()
  const counts = { ding: 0, motion: 0, person: 0 }
  for (const item of items) {
    if (item.time < from) break       // sorted newest first
    if (item.kind === 'ding') counts.ding++
    else {
      counts.motion++
      if (item.kind === 'person') counts.person++
    }
  }
  return counts
}
