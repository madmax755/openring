import { describe, expect, it } from 'vitest'
import { countDay } from '@/lib/activityDates'
import { buildTimeline, clipSeconds, eventKind, faceLabel } from '@/lib/timeline'
import type { Clip, RingEvent } from '@/types'

const event = (id: string, timestamp: string, extra: Partial<RingEvent> = {}): RingEvent => ({
  id,
  device_id: 'cam',
  location_id: 'home',
  kind: 'motion',
  timestamp,
  ...extra,
})

const clip = (name: string, started: string | null, created: string, extra: Partial<Clip> = {}): Clip => ({
  device_id: 'cam',
  filename: name,
  path: `cam/${name}`,
  size: 1,
  created,
  started,
  kind: 'motion',
  ...extra,
})

describe('eventKind', () => {
  it('tells doorbell, person and plain motion apart', () => {
    expect(eventKind(event('a', '2026-01-01T10:00:00Z', { kind: 'ding' }))).toBe('ding')
    expect(eventKind(event('b', '2026-01-01T10:00:00Z', { person_detected: true }))).toBe('person')
    expect(eventKind(event('c', '2026-01-01T10:00:00Z'))).toBe('motion')
  })
})

describe('clipSeconds', () => {
  it('is the gap between start and end', () => {
    expect(clipSeconds(clip('a', '2026-01-01T10:00:00Z', '2026-01-01T10:00:30Z'))).toBe(30)
  })
  it('is unknown for old-style clips without a start', () => {
    expect(clipSeconds(clip('a', null, '2026-01-01T10:00:30Z'))).toBeNull()
  })
})

describe('buildTimeline', () => {
  it('attaches the clip that started shortly after the event', () => {
    const items = buildTimeline(
      [event('e1', '2026-01-01T10:00:00Z')],
      [clip('late.mp4', '2026-01-01T10:00:08Z', '2026-01-01T10:00:40Z')],
    )
    expect(items).toHaveLength(1)
    expect(items[0]?.clips.map(c => c.filename)).toEqual(['late.mp4'])
  })

  it("matches from five seconds before a camera's oldest visit and keeps earlier clips separate", () => {
    const first = clip('first.mp4', '2026-01-01T09:59:55Z', '2026-01-01T10:02:00Z')
    const followUp = clip('next.mp4', '2026-01-01T10:02:01Z', '2026-01-01T10:04:00Z')
    const earlier = clip('earlier.mp4', '2026-01-01T09:59:54.999Z', '2026-01-01T10:00:25Z')
    const items = buildTimeline(
      [
        event('later', '2026-01-01T11:00:00Z'),
        event('garden', '2026-01-01T10:30:00Z', { device_id: 'garden' }),
        event('first', '2026-01-01T10:00:00Z'),
      ],
      [followUp, first, earlier],
    )
    expect(items.find(i => i.key === 'e:first')?.clips).toEqual([first, followUp])
    expect(items.filter(i => !i.event).map(i => i.clips)).toEqual([[earlier]])
  })

  it('skips follow-up checks for archived clips even when another camera has older events', () => {
    let endReads = 0
    const recent = {
      ...clip('recent.mp4', '2026-01-01T10:00:00Z', '2026-01-01T10:00:30Z'),
      get created() {
        endReads++
        return '2026-01-01T10:00:30Z'
      },
    }
    const archive = Array.from({ length: 100 }, (_, i) =>
      clip(`old-${i}.mp4`, '2026-01-01T09:00:00Z', '2026-01-01T09:00:30Z'),
    )
    const items = buildTimeline(
      [
        event('cam', '2026-01-01T10:00:00Z'),
        event('garden', '2026-01-01T08:00:00Z', { device_id: 'garden' }),
      ],
      [recent, ...archive],
    )
    expect(items).toHaveLength(102)
    // Count work directly instead of relying on a timing threshold in CI.
    expect(endReads).toBeLessThanOrEqual(1)
  })

  it('gives a clip to the visit it started closest to, not to both', () => {
    const items = buildTimeline(
      [event('e1', '2026-01-01T10:00:00Z'), event('e2', '2026-01-01T10:01:30Z')],
      [clip('one.mp4', '2026-01-01T10:01:31Z', '2026-01-01T10:02:00Z')],
    )
    expect(items).toHaveLength(2)
    const withClip = items.filter(i => i.clips.length > 0)
    expect(withClip).toHaveLength(1)
    expect(withClip[0]?.event?.id).toBe('e2') // the closer one wins
  })

  it('keeps clips nobody claimed, and ignores other cameras', () => {
    const items = buildTimeline(
      [event('e1', '2026-01-01T10:00:00Z')],
      [
        clip('other.mp4', '2026-01-01T10:00:05Z', '2026-01-01T10:00:30Z', {
          device_id: 'garden',
          path: 'garden/other.mp4',
        }),
      ],
    )
    expect(items).toHaveLength(2)
    expect(items.find(i => i.event)?.clips).toEqual([])
    const loose = items.find(i => !i.event)
    expect(loose?.key).toBe('c:garden/other.mp4')
    expect(loose?.eventIds).toEqual([])
    expect(loose?.clips.map(c => c.filename)).toEqual(['other.mp4'])
  })

  it('lists newest first and drops duplicate events', () => {
    const items = buildTimeline(
      [
        event('old', '2026-01-01T09:00:00Z'),
        event('new', '2026-01-01T11:00:00Z'),
        event('new', '2026-01-01T11:00:00Z'),
      ],
      [],
    )
    expect(items.map(i => i.event?.id)).toEqual(['new', 'old'])
  })
})

describe('buildTimeline: visits', () => {
  it('makes one row of a motion and the ring that followed it', () => {
    const items = buildTimeline(
      [event('ring', '2026-01-01T10:00:25Z', { kind: 'ding' }), event('walk', '2026-01-01T10:00:00Z')],
      [],
    )
    expect(items).toHaveLength(1)
    const visit = items[0]!
    expect(visit.kind).toBe('ding')
    expect(visit.key).toBe('e:walk') // the first event's key
    expect(visit.time).toBe(Date.parse('2026-01-01T10:00:00Z'))
    expect(visit.eventIds).toEqual(['walk', 'ring'])
    expect(visit.rangAfter).toBe(25)
  })

  it('has no "motion first" when the ring came first', () => {
    const items = buildTimeline(
      [event('ring', '2026-01-01T10:00:00Z', { kind: 'ding' }), event('after', '2026-01-01T10:00:20Z')],
      [],
    )
    expect(items).toHaveLength(1)
    expect(items[0]?.kind).toBe('ding')
    expect(items[0]?.rangAfter).toBeNull()
  })

  it('measures the window from the start of the visit, not its latest event', () => {
    const items = buildTimeline(
      [
        event('a', '2026-01-01T10:00:00Z'),
        event('b', '2026-01-01T10:00:40Z'),
        event('c', '2026-01-01T10:01:10Z'), // 70 s after the visit began
      ],
      [],
    )
    expect(items.map(i => i.eventIds)).toEqual([['c'], ['a', 'b']])
  })

  it('keeps cameras apart', () => {
    const items = buildTimeline(
      [
        event('front', '2026-01-01T10:00:00Z'),
        event('garden', '2026-01-01T10:00:05Z', { device_id: 'garden' }),
      ],
      [],
    )
    expect(items).toHaveLength(2)
  })

  it('is labelled by the most important part: ring, then person, then motion', () => {
    const items = buildTimeline(
      [event('m', '2026-01-01T10:00:00Z'), event('p', '2026-01-01T10:00:10Z', { person_detected: true })],
      [],
    )
    expect(items).toHaveLength(1)
    expect(items[0]?.kind).toBe('person')
    expect(items[0]?.rangAfter).toBeNull()
  })

  it("reads a merged event's parts", () => {
    const merged = event('v', '2026-01-01T10:00:00Z', {
      kind: 'ding',
      kinds: ['motion', 'ding'],
      parts: [
        { kind: 'motion', timestamp: '2026-01-01T10:00:00Z', person_detected: true },
        { kind: 'ding', timestamp: '2026-01-01T10:00:12Z' },
      ],
    })
    const items = buildTimeline([merged], [])
    expect(items).toHaveLength(1)
    expect(items[0]?.kind).toBe('ding')
    expect(items[0]?.rangAfter).toBe(12)
    expect(items[0]?.eventIds).toEqual(['v'])
  })

  it('skips parts without a usable time', () => {
    const merged = event('v', '2026-01-01T10:00:00Z', {
      parts: [
        { kind: 'ding', timestamp: 'not a time' },
        { kind: 'motion', timestamp: '2026-01-01T10:00:00Z' },
      ],
    })
    const items = buildTimeline([merged], [])
    expect(items[0]?.kind).toBe('motion')
  })

  it("shows the picture taken for the visit's kind", () => {
    const items = buildTimeline(
      [
        event('walk', '2026-01-01T10:00:00Z', { thumbnail: true }),
        event('ring', '2026-01-01T10:00:20Z', { kind: 'ding', thumbnail: true }),
      ],
      [],
    )
    expect(items[0]?.event?.id).toBe('ring')
  })

  it('falls back to any event with a picture, then the first', () => {
    const pictured = buildTimeline(
      [
        event('walk', '2026-01-01T10:00:00Z', { thumbnail: true }),
        event('ring', '2026-01-01T10:00:20Z', { kind: 'ding' }),
      ],
      [],
    )
    expect(pictured[0]?.event?.id).toBe('walk')
    const none = buildTimeline(
      [event('walk', '2026-01-01T10:00:00Z'), event('ring', '2026-01-01T10:00:20Z', { kind: 'ding' })],
      [],
    )
    expect(none[0]?.event?.id).toBe('walk')
  })

  it('gives a clip to the visit whose moment (motion or ring) it started closest to', () => {
    const merged = event('a', '2026-01-01T10:00:00Z', {
      kind: 'ding',
      parts: [
        { kind: 'motion', timestamp: '2026-01-01T10:00:00Z' },
        { kind: 'ding', timestamp: '2026-01-01T10:00:50Z' },
      ],
    })
    const items = buildTimeline(
      [merged, event('b', '2026-01-01T10:01:10Z')],
      [
        clip('ring.mp4', '2026-01-01T10:00:52Z', '2026-01-01T10:01:00Z'), // 2 s after a's ring
        clip('b.mp4', '2026-01-01T10:01:08Z', '2026-01-01T10:01:30Z'), // 2 s before b
      ],
    )
    const byId = (id: string) => items.find(i => i.event?.id === id)
    expect(byId('a')?.clips.map(c => c.filename)).toEqual(['ring.mp4'])
    expect(byId('b')?.clips.map(c => c.filename)).toEqual(['b.mp4'])
  })

  it("adds a follow-up clip that starts as the visit's clip ends, oldest first", () => {
    const items = buildTimeline(
      [event('e1', '2026-01-01T10:00:00Z')],
      [
        // Past the 90 s match window, but right where the first clip ended.
        clip('second.mp4', '2026-01-01T10:02:02Z', '2026-01-01T10:03:00Z'),
        clip('first.mp4', '2026-01-01T10:00:05Z', '2026-01-01T10:02:00Z'),
        // Neither: too late for the visit, and not where a clip ended.
        clip('later.mp4', '2026-01-01T10:10:00Z', '2026-01-01T10:10:30Z'),
      ],
    )
    expect(items).toHaveLength(2)
    expect(items.find(i => i.event)?.clips.map(c => c.filename)).toEqual(['first.mp4', 'second.mp4'])
    expect(items.find(i => !i.event)?.clips.map(c => c.filename)).toEqual(['later.mp4'])
  })

  it('chains follow-ups one after another', () => {
    const items = buildTimeline(
      [event('e1', '2026-01-01T10:00:00Z')],
      [
        clip('1.mp4', '2026-01-01T10:00:05Z', '2026-01-01T10:02:00Z'),
        clip('2.mp4', '2026-01-01T10:02:01Z', '2026-01-01T10:04:00Z'),
        clip('3.mp4', '2026-01-01T10:04:01Z', '2026-01-01T10:05:00Z'),
      ],
    )
    expect(items).toHaveLength(1)
    expect(items[0]?.clips.map(c => c.filename)).toEqual(['1.mp4', '2.mp4', '3.mp4'])
  })

  it('keeps events without a usable time as rows of their own', () => {
    const items = buildTimeline([event('x', 'garbage'), event('y', 'garbage')], [])
    expect(items).toHaveLength(2)
    expect(items.every(i => i.time === 0)).toBe(true)
  })
})

describe('countDay', () => {
  it('counts only the selected day, and person events as motion too', () => {
    const now = new Date(2026, 0, 2, 12, 0).getTime()
    const items = buildTimeline(
      [
        event('newer', new Date(2026, 0, 3).toISOString()),
        event('d', new Date(2026, 0, 2, 11, 0).toISOString(), { kind: 'ding' }),
        event('p', new Date(2026, 0, 2, 10, 0).toISOString(), { person_detected: true }),
        event('m', new Date(2026, 0, 2, 9, 0).toISOString()),
        event('y', new Date(2026, 0, 1, 23, 0).toISOString()),
      ],
      [],
    )
    expect(countDay(items, now)).toEqual({ ding: 1, motion: 2, person: 1 })
  })

  it('counts a visit once, by its most important part', () => {
    const now = new Date(2026, 0, 2, 12, 0).getTime()
    const items = buildTimeline(
      [
        event('walk', new Date(2026, 0, 2, 11, 0, 0).toISOString()),
        event('ring', new Date(2026, 0, 2, 11, 0, 20).toISOString(), { kind: 'ding' }),
      ],
      [],
    )
    expect(countDay(items, now)).toEqual({ ding: 1, motion: 0, person: 0 })
  })
})

describe('visit faces', () => {
  const now = new Date(2026, 0, 2, 12).getTime()
  const start = new Date(now - 60_000).toISOString()
  const ring = new Date(now - 50_000).toISOString()
  const known = { face_ids: ['ben'], face_detected: true }

  it('keeps a ring and its clip together with names from each visit part', () => {
    const items = buildTimeline(
      [
        event('motion', start, known),
        event('ding', ring, {
          kind: 'ding',
          thumbnail: true,
          face_detected: true,
          face_ids: ['ben', 'sam'],
          auto_reply: 'sent',
        }),
      ],
      [clip('door.mp4', start, ring, { bookmarked: true })],
    )
    expect(items).toHaveLength(1)
    expect(items[0]?.kind).toBe('ding')
    expect(items[0]?.clips[0]?.bookmarked).toBe(true)
    expect(items[0]?.auto_reply).toBe('sent')
    expect(faceLabel(items[0]!, { ben: 'Ben', sam: 'Sam' })).toBe('Looks like Ben, Sam')
    expect(countDay(items, now)).toEqual({ ding: 1, motion: 0, person: 1 })
  })

  it('shows updated names on standalone recordings and drops forgotten names', () => {
    const [item] = buildTimeline([], [clip('door.mp4', start, ring, known)])
    expect(item?.kind).toBe('person')
    expect(faceLabel(item!, { ben: 'Benjamin' })).toBe('Looks like Benjamin')
    expect(faceLabel(item!, {})).toBe('Unrecognized face')
  })

  it('distinguishes an unknown visitor from a motion event without a face', () => {
    const unknown = event('unknown', start, { face_detected: true, face_ids: [] })
    expect(eventKind(unknown)).toBe('person')
    expect(faceLabel(unknown, {})).toBe('Unrecognized face')
    expect(faceLabel(event('plain', start), {})).toBeNull()
  })
})
