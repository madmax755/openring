import { isRecord } from '@/lib/guards'
import type { Clip, EventPart, FaceActivity, RingEvent } from '@/types'

export type ActivityKind = 'ding' | 'motion' | 'person'

/** One row: a visit (one or more events) with its clips, or a clip on its own. */
export interface TimelineItem extends FaceActivity {
  key: string
  kind: ActivityKind
  device_id: string
  /** When it happened (ms): the visit's start, or for a clip on its own, its start. */
  time: number
  /** The visit's event: the one with a picture, if any did. */
  event?: RingEvent
  /** Every event id the row stands for, for deep links. */
  eventIds: string[]
  /** Seconds from the visit's first motion to the ring; null unless motion came first. */
  rangAfter: number | null
  /** Oldest first: the visit's clip and any follow-up clips. */
  clips: Clip[]
}

// One visit: motion as the visitor walks up, the ring seconds later. The
// server merges these into one event (EVENT_MERGE_WINDOW, 60 s from the
// event's start); history stored before that still has them apart, so the
// same rule is applied here.
export const VISIT_WINDOW_MS = 60_000

// A clip belongs to a visit when it started within this window around it:
// the recorder needs a moment to react, and a battery camera several seconds
// to wake, so the clip can start up to 90 s late — but never much early.
const MATCH_BEFORE_MS = 5_000
const MATCH_AFTER_MS = 90_000
// A follow-up clip starts as the previous one ends.
const CHAIN_GAP_MS = 15_000

const RANK: Record<ActivityKind, number> = { motion: 0, person: 1, ding: 2 }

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
  return event.person_detected || event.face_detected ? 'person' : 'motion'
}

export function faceLabel(item: FaceActivity, names: Record<string, string>): string | null {
  const matches = item.face_ids?.map(id => names[id]).filter(Boolean)
  if (matches?.length) return `Looks like ${matches.join(', ')}`
  return item.face_detected ? 'Unrecognized face' : null
}

interface Part {
  kind: ActivityKind
  at: number
}

/** What happened in an event, and when; events from before `parts` count as one. */
function partsOf(event: RingEvent): Part[] {
  const stored: EventPart[] =
    Array.isArray(event.parts) && event.parts.length > 0
      ? event.parts
      : [{ kind: event.kind, timestamp: event.timestamp, person_detected: event.person_detected }]
  const parts: Part[] = []
  for (const p of stored) {
    // The server's JSON: a malformed part is skipped, not trusted.
    if (!isRecord(p)) continue
    const at = parse(p.timestamp)
    if (!Number.isFinite(at)) continue
    parts.push({ kind: p.kind === 'ding' ? 'ding' : p.person_detected ? 'person' : 'motion', at })
  }
  return parts
}

interface TimedClip {
  clip: Clip
  start: number
}

interface Visit {
  device_id: string
  start: number
  /** Never empty: a visit begins with its first event. */
  events: [RingEvent, ...RingEvent[]]
  parts: Part[]
  clips: TimedClip[]
}

/** Events grouped into visits: one camera, within VISIT_WINDOW_MS of the visit's start. */
function groupVisits(events: RingEvent[]): Visit[] {
  const seen = new Set<string>()
  const timed: { event: RingEvent; at: number }[] = []
  for (const event of events) {
    if (seen.has(event.id)) continue
    seen.add(event.id)
    timed.push({ event, at: parse(event.timestamp) })
  }
  timed.sort((a, b) => (a.at || 0) - (b.at || 0))

  const visits: Visit[] = []
  const open = new Map<string, Visit>() // device → its latest visit
  for (const { event, at } of timed) {
    const current = open.get(event.device_id)
    if (Number.isFinite(at) && current && at - current.start <= VISIT_WINDOW_MS) {
      current.events.push(event)
      current.parts.push(...partsOf(event))
      continue
    }
    const visit: Visit = {
      device_id: event.device_id,
      start: Number.isFinite(at) ? at : NaN,
      events: [event],
      parts: partsOf(event),
      clips: [],
    }
    visits.push(visit)
    if (Number.isFinite(at)) open.set(event.device_id, visit)
  }
  for (const visit of visits) visit.parts.sort((a, b) => a.at - b.at)
  return visits
}

/** The most important thing that happened in a visit: ring > person > motion. */
function visitKind(visit: Visit): ActivityKind {
  let kind: ActivityKind = 'motion'
  const consider = (k: ActivityKind) => {
    if (RANK[k] > RANK[kind]) kind = k
  }
  for (const part of visit.parts) consider(part.kind)
  for (const event of visit.events) consider(eventKind(event))
  return kind
}

/** The visit of the clip's camera whose moments (start, motion, ring) the clip started closest to. */
function closestVisit(visits: Visit[], start: number): Visit | null {
  let best: Visit | null = null
  let bestDistance = Infinity
  for (const visit of visits) {
    const last = visit.parts.at(-1)?.at ?? visit.start
    if (start < visit.start - MATCH_BEFORE_MS || start > last + MATCH_AFTER_MS) continue
    let distance = Math.abs(start - visit.start)
    for (const part of visit.parts) distance = Math.min(distance, Math.abs(start - part.at))
    if (distance < bestDistance) {
      best = visit
      bestDistance = distance
    }
  }
  return best
}

/** Whether `entry` begins where one of the visit's clips ended. */
function followsOn(visit: Visit, entry: TimedClip): boolean {
  return visit.clips.some(c => {
    const end = parse(c.clip.created)
    return (
      Number.isFinite(end) &&
      entry.start >= c.start &&
      entry.start >= end - CHAIN_GAP_MS &&
      entry.start <= end + CHAIN_GAP_MS
    )
  })
}

/** Seconds from the visit's first motion to its first ring; null unless motion came first. */
function secondsBeforeRing(visit: Visit, kind: ActivityKind): number | null {
  if (kind !== 'ding') return null
  const firstRing = visit.parts.find(p => p.kind === 'ding')
  const firstPart = visit.parts[0]
  if (!firstRing || !firstPart || firstPart.kind === 'ding') return null
  return Math.max(1, Math.round((firstRing.at - firstPart.at) / 1000))
}

/**
 * One list out of two sources: events (from the socket, the last 100) and
 * recordings (from disk, up to the retention period). Events of one visit
 * are one row. Each clip goes to the visit of its camera whose moments
 * (motion, ring) it started closest to, within the window; a clip that
 * starts as a visit's clip ends is its follow-up. Clips nobody claimed still
 * appear, on their own.
 */
export function buildTimeline(events: RingEvent[], clips: Clip[]): TimelineItem[] {
  const visits = groupVisits(events)
  const visitsByDevice = new Map<string, Visit[]>()
  for (const visit of visits) {
    if (!Number.isFinite(visit.start)) continue
    const list = visitsByDevice.get(visit.device_id) ?? []
    list.push(visit)
    visitsByDevice.set(visit.device_id, list)
  }

  const claimed = new Set<string>() // clip paths
  const loose: TimedClip[] = []
  for (const clip of clips) {
    const cameraVisits = visitsByDevice.get(clip.device_id)
    if (!cameraVisits?.[0]) continue
    const start = parse(clip.started)
    if (!Number.isFinite(start)) continue // old-style name: cannot be matched
    // Visits are oldest first. Earlier recordings cannot match or follow a
    // matched clip, so keep them out of both searches and list them below.
    if (start < cameraVisits[0].start - MATCH_BEFORE_MS) continue
    const best = closestVisit(cameraVisits, start)
    if (best) {
      best.clips.push({ clip, start })
      claimed.add(clip.path)
    } else {
      loose.push({ clip, start })
    }
  }

  // Follow-ups: a clip that begins where one of a visit's clips ended.
  loose.sort((a, b) => a.start - b.start)
  for (const entry of loose) {
    const visit = visitsByDevice.get(entry.clip.device_id)?.find(v => followsOn(v, entry))
    if (!visit) continue
    visit.clips.push(entry)
    claimed.add(entry.clip.path)
  }

  const items: TimelineItem[] = []
  for (const visit of visits) {
    const kind = visitKind(visit)
    // The picture: preferably the one taken for the ring.
    const pictured = visit.events.filter(e => e.thumbnail)
    const event = pictured.find(e => eventKind(e) === kind) ?? pictured[0] ?? visit.events[0]
    visit.clips.sort((a, b) => a.start - b.start)
    items.push({
      key: `e:${visit.events[0].id}`,
      kind,
      device_id: visit.device_id,
      time: Number.isFinite(visit.start) ? visit.start : 0,
      event,
      eventIds: visit.events.map(e => e.id),
      face_ids: [...new Set(visit.events.flatMap(e => e.face_ids ?? []))],
      face_detected: visit.events.some(e => e.face_detected),
      auto_reply: visit.events.find(e => e.auto_reply)?.auto_reply,
      rangAfter: secondsBeforeRing(visit, kind),
      clips: visit.clips.map(c => c.clip),
    })
  }
  for (const clip of clips) {
    if (claimed.has(clip.path)) continue
    items.push({
      key: `c:${clip.path}`,
      kind: clip.kind === 'motion' && clip.face_detected ? 'person' : clip.kind,
      face_ids: clip.face_ids,
      face_detected: clip.face_detected,
      device_id: clip.device_id,
      time: clipStart(clip) || 0,
      eventIds: [],
      rangAfter: null,
      clips: [clip],
    })
  }
  items.sort((a, b) => b.time - a.time)
  return items
}

export interface DayCounts {
  ding: number
  motion: number
  person: number
}

/** Counts for the calendar day containing `now`. Person events count as motion too. */
export function countToday(items: TimelineItem[], now: number): DayCounts {
  const start = new Date(now)
  start.setHours(0, 0, 0, 0)
  const from = start.getTime()
  const counts = { ding: 0, motion: 0, person: 0 }
  for (const item of items) {
    if (item.time < from) break // sorted newest first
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
