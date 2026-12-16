import { describe, expect, it } from 'vitest'
import { fingerprint } from '@/lib/ringLive'

const sdp = (line: string) =>
  ['v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', line, 'm=audio 9 UDP/TLS/RTP/SAVPF 111'].join('\r\n')

describe('fingerprint', () => {
  it("reads the SDP's DTLS fingerprint, hash and value", () => {
    expect(fingerprint(sdp('a=fingerprint:sha-256 AB:CD:EF'))).toBe('sha-256 AB:CD:EF')
  })

  it('is the same for a renegotiated answer on the same connection, and differs for a new one', () => {
    const first = fingerprint(sdp('a=fingerprint:sha-256 AB:CD:EF'))
    expect(fingerprint(sdp('a=fingerprint:sha-256 AB:CD:EF'))).toBe(first)
    expect(fingerprint(sdp('a=fingerprint:sha-256 12:34:56'))).not.toBe(first)
  })

  it('is empty for an empty SDP or one without a fingerprint line', () => {
    expect(fingerprint('')).toBe('')
    expect(fingerprint(sdp('a=setup:actpass'))).toBe('')
  })
})
