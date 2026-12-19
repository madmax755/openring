import { api, ApiError } from '@/lib/api'
import type { CannedReply } from '@/types'

export const MAX_REPLY_MS = 20_000
export const MAX_REPLY_NAME = 40

const RECORDER_TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus']

export function trimReplyName(name: string): string {
  return name.trim().split(/\s+/u).filter(Boolean).join(' ')
}

export function formatReplyDuration(ms: number): string {
  const seconds = Math.max(0, Math.round(ms / 1000))
  return `${seconds}s`
}

export function pickRecorderMime(isTypeSupported?: (type: string) => boolean): string | undefined {
  const supported =
    isTypeSupported ??
    (typeof MediaRecorder !== 'undefined' ? (type: string) => MediaRecorder.isTypeSupported(type) : undefined)
  if (!supported) return undefined
  return RECORDER_TYPES.find(type => supported(type))
}

export function replyAudioUrl(id: string): string {
  return `/api/replies/${encodeURIComponent(id)}/audio`
}

export function listReplies(): Promise<CannedReply[]> {
  return api.get<CannedReply[]>('/api/replies')
}

export function createReply(name: string, blob: Blob, durationMs: number): Promise<CannedReply> {
  const params = new URLSearchParams({
    name: trimReplyName(name),
    duration_ms: String(Math.max(0, Math.round(durationMs))),
  })
  return api.postBlob<CannedReply>(`/api/replies?${params}`, blob)
}

export function renameReply(id: string, name: string): Promise<CannedReply> {
  return api.patch<CannedReply>(`/api/replies/${encodeURIComponent(id)}`, { name: trimReplyName(name) })
}

export function deleteReply(id: string): Promise<void> {
  return api.delete(`/api/replies/${encodeURIComponent(id)}`)
}

export async function fetchReplyAudio(id: string): Promise<ArrayBuffer> {
  const res = await fetch(replyAudioUrl(id))
  if (!res.ok) {
    throw new ApiError(
      res.status === 404 ? 'That reply is no longer saved.' : 'Could not load that reply.',
      res.status,
    )
  }
  return res.arrayBuffer()
}

export interface PreparedClip {
  track: MediaStreamTrack
  durationMs: number
  start: () => void
  stop: () => void
  onEnded: (handler: () => void) => void
}

/** Decode recorded audio into a WebRTC-ready track. `start()` after `attach`. */
export async function prepareClip(data: ArrayBuffer): Promise<PreparedClip> {
  const ctx = new AudioContext()
  await ctx.resume()
  const buffer = await ctx.decodeAudioData(data.slice(0))
  const dest = ctx.createMediaStreamDestination()
  const source = ctx.createBufferSource()
  source.buffer = buffer
  source.connect(dest)
  const track = dest.stream.getAudioTracks()[0]
  if (!track) {
    await ctx.close()
    throw new Error('Could not play this reply.')
  }
  let started = false
  let closed = false
  const stop = () => {
    if (closed) return
    closed = true
    try {
      if (started) source.stop()
    } catch {
      /* already stopped */
    }
    track.stop()
    void ctx.close()
  }
  return {
    track,
    durationMs: Math.round(buffer.duration * 1000),
    start: () => {
      if (started || closed) return
      started = true
      source.start()
    },
    stop,
    onEnded: handler => {
      source.addEventListener('ended', handler)
    },
  }
}

export interface RecordedReply {
  blob: Blob
  durationMs: number
}

/** Microphone recording for a named doorbell reply. */
export class ReplyRecorder {
  private media: MediaStream | null = null
  private recorder: MediaRecorder | null = null
  private chunks: Blob[] = []
  private startedAt = 0
  private pending: {
    resolve: (result: RecordedReply) => void
    reject: (err: Error) => void
  } | null = null
  private mime: string | undefined

  private onData = (event: BlobEvent) => {
    if (event.data.size > 0) this.chunks.push(event.data)
  }

  private onError = () => {
    this.pending?.reject(new Error('Recording failed.'))
    this.pending = null
    this.teardown()
  }

  private onStop = () => {
    const recorder = this.recorder
    const recordedType = recorder?.mimeType
    const type =
      (recordedType !== '' && recordedType !== undefined ? recordedType : this.mime) ?? 'audio/webm'
    const blob = new Blob(this.chunks, { type })
    const durationMs = Math.min(MAX_REPLY_MS, Math.max(0, Date.now() - this.startedAt))
    this.pending?.resolve({ blob, durationMs })
    this.pending = null
    this.teardown()
  }

  async start(): Promise<void> {
    this.cancel()
    this.mime = pickRecorderMime()
    const media = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    })
    const track = media.getAudioTracks()[0]
    if (!track) {
      media.getTracks().forEach(t => t.stop())
      throw new Error('No microphone was found on this device.')
    }
    this.media = media
    this.chunks = []
    const recorder = this.mime ? new MediaRecorder(media, { mimeType: this.mime }) : new MediaRecorder(media)
    this.recorder = recorder
    recorder.addEventListener('dataavailable', this.onData)
    recorder.addEventListener('error', this.onError)
    recorder.addEventListener('stop', this.onStop)
    this.startedAt = Date.now()
    recorder.start()
  }

  stop(): Promise<RecordedReply> {
    const recorder = this.recorder
    if (!recorder || recorder.state === 'inactive') {
      this.teardown()
      return Promise.reject(new Error('Nothing is being recorded.'))
    }
    return new Promise((resolve, reject) => {
      this.pending = { resolve, reject }
      recorder.stop()
    })
  }

  cancel(): void {
    this.pending?.reject(new Error('Recording cancelled.'))
    this.pending = null
    const recorder = this.recorder
    if (recorder) {
      recorder.removeEventListener('dataavailable', this.onData)
      recorder.removeEventListener('error', this.onError)
      recorder.removeEventListener('stop', this.onStop)
      if (recorder.state !== 'inactive') {
        try {
          recorder.stop()
        } catch {
          /* already stopped */
        }
      }
    }
    this.teardown()
  }

  private teardown(): void {
    this.media?.getTracks().forEach(track => track.stop())
    this.media = null
    this.recorder = null
  }
}
