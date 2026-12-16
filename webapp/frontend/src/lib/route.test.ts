import { describe, expect, it } from 'vitest'
import { parseRoute } from '@/lib/route'

describe('parseRoute', () => {
  it('reads the deep links notifications open', () => {
    expect(parseRoute('#/live/abc123')).toEqual({ type: 'live', id: 'abc123' })
    expect(parseRoute('#/event/e%2F1')).toEqual({ type: 'event', id: 'e/1' })
    expect(parseRoute('#/activity')).toEqual({ type: 'activity' })
  })

  it('ignores anything else', () => {
    expect(parseRoute('')).toBeNull()
    expect(parseRoute('#/live')).toBeNull()
    expect(parseRoute('#/settings')).toBeNull()
    expect(parseRoute('#/live/%E0%A4%A')).toBeNull()   // malformed escape
  })
})
