import { expect, it, vi } from 'vitest'
import { LiveDebug, videoStats } from '@/lib/liveDebug'

function report(entries: Record<string, unknown>) {
  return new Map(Object.entries(entries)) as RTCStatsReport
}

it('separates video from audio and omits addresses and credentials', () => {
  const stats = videoStats(
    report({
      pair: { type: 'candidate-pair', nominated: true, state: 'succeeded', localCandidateId: 'local' },
      local: { protocol: 'udp', address: 'secret' },
      codec: { mimeType: 'video/H264' },
      video: {
        type: 'inbound-rtp',
        mediaType: 'video',
        codecId: 'codec',
        packetsReceived: 17,
        framesDecoded: 0,
      },
      audio: { type: 'inbound-rtp', kind: 'audio', packetsReceived: 99 },
      certificate: { base64Certificate: 'secret' },
    }),
  )
  expect(stats).toMatchObject({ transport: 'udp', codec: 'H264', packets: 17, decoded: 0 })
  expect(JSON.stringify(stats)).not.toContain('secret')
})

it('does not mistake missing counters for zero', () => {
  expect(videoStats(report({})).stats).toBe('empty')
  expect(videoStats(report({ v: { type: 'inbound-rtp', kind: 'video' } })).decoded).toBeUndefined()
})

it('keeps the final sample visible and stops polling on close', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', { OPEN: 1 })
  try {
    const send = vi.fn<WebSocket['send']>()
    const display = vi.fn<(text: string) => void>()
    const getStats = vi
      .fn<() => Promise<RTCStatsReport>>()
      .mockResolvedValue(report({ v: { type: 'inbound-rtp', kind: 'video', packetsReceived: 42 } }))
    const debug = new LiveDebug(
      'abcd1234',
      {
        getReceivers: () => [],
        getStats,
        iceConnectionState: 'connected',
        connectionState: 'connected',
        signalingState: 'stable',
      },
      { paused: true, muted: true, error: null, readyState: 0, videoWidth: 0, videoHeight: 0 },
      { readyState: 1, send },
      display,
    )
    debug.play = 'NotAllowedError'
    await vi.advanceTimersByTimeAsync(2000)
    debug.stop()
    await vi.advanceTimersByTimeAsync(5000)
    expect(getStats).toHaveBeenCalledTimes(1)
    expect(display).toHaveBeenLastCalledWith(expect.stringContaining('packets 42'))
    expect(send).toHaveBeenLastCalledWith(expect.stringContaining('NotAllowedError'))
  } finally {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})
