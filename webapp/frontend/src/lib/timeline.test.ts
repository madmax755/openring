import { describe, expect, it } from 'vitest'
import { buildTimeline, clipSeconds, countToday, eventKind } from '@/lib/timeline'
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
    expect(items[0]?.clip?.filename).toBe('late.mp4')
  })

  it('does not give one clip to two events', () => {
    const items = buildTimeline(
      [event('e1', '2026-01-01T10:00:00Z'), event('e2', '2026-01-01T10:00:20Z')],
      [clip('one.mp4', '2026-01-01T10:00:21Z', '2026-01-01T10:00:50Z')],
    )
    const withClip = items.filter(i => i.clip)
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
    expect(items.find(i => i.event)?.clip).toBeUndefined()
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

describe('countToday', () => {
  it('counts only today, and person events as motion too', () => {
    const now = new Date(2026, 0, 2, 12, 0).getTime()
    const items = buildTimeline(
      [
        event('d', new Date(2026, 0, 2, 11, 0).toISOString(), { kind: 'ding' }),
        event('p', new Date(2026, 0, 2, 10, 0).toISOString(), { person_detected: true }),
        event('m', new Date(2026, 0, 2, 9, 0).toISOString()),
        event('y', new Date(2026, 0, 1, 23, 0).toISOString()),
      ],
      [],
    )
    expect(countToday(items, now)).toEqual({ ding: 1, motion: 2, person: 1 })
  })
})
