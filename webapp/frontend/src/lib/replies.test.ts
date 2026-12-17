import { describe, expect, it } from 'vitest'
import { formatReplyDuration, pickRecorderMime, replyAudioUrl, trimReplyName } from '@/lib/replies'

describe('trimReplyName', () => {
  it('collapses surrounding and inner whitespace', () => {
    expect(trimReplyName('  Leave   the parcel  ')).toBe('Leave the parcel')
  })

  it('leaves a well-formed name alone', () => {
    expect(trimReplyName("I'll be there")).toBe("I'll be there")
  })
})

describe('formatReplyDuration', () => {
  it('rounds to whole seconds', () => {
    expect(formatReplyDuration(0)).toBe('0s')
    expect(formatReplyDuration(1400)).toBe('1s')
    expect(formatReplyDuration(1600)).toBe('2s')
  })
})

describe('replyAudioUrl', () => {
  it('encodes the id in the audio path', () => {
    expect(replyAudioUrl('abc')).toBe('/api/replies/abc/audio')
    expect(replyAudioUrl('a/b')).toBe('/api/replies/a%2Fb/audio')
  })
})

describe('pickRecorderMime', () => {
  it('picks the first type the browser says it can record', () => {
    expect(pickRecorderMime(type => type === 'audio/mp4')).toBe('audio/mp4')
  })

  it('is undefined when nothing is supported', () => {
    expect(pickRecorderMime(() => false)).toBeUndefined()
  })
})
