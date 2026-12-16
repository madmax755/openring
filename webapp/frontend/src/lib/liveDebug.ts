import { recordDebug, recordServer } from '@/lib/debugReport'
import { isRecord } from '@/lib/guards'

function field(report: RTCStatsReport, id: string, key: string) {
  const entry: unknown = report.get(id)
  return isRecord(entry) && typeof entry[key] === 'string' ? entry[key] : undefined
}

/** Only extract media counters. RTCStatsReport also contains addresses and certificates. */
export function videoStats(report: RTCStatsReport) {
  let inbound: RTCInboundRtpStreamStats | undefined
  let transport: string | undefined
  let candidateType: string | undefined
  // DOM types leave RTCStatsReport entries untyped, including Safari's legacy mediaType.
  type Entry =
    | (RTCInboundRtpStreamStats & { type: 'inbound-rtp'; mediaType?: string })
    | (RTCIceCandidatePairStats & { type: 'candidate-pair' })
  report.forEach((stat: Entry) => {
    if (stat.type === 'inbound-rtp' && (stat.kind || stat.mediaType) === 'video') inbound = stat
    if (stat.type === 'candidate-pair' && stat.nominated && stat.state === 'succeeded') {
      transport = field(report, stat.localCandidateId, 'protocol')
      candidateType = field(report, stat.localCandidateId, 'candidateType')
    }
  })
  if (!inbound) return { stats: 'empty', transport, candidateType }
  const codec = inbound.codecId ? field(report, inbound.codecId, 'mimeType') : undefined
  return {
    stats: 'video',
    transport,
    candidateType,
    codec: typeof codec === 'string' ? codec.split('/')[1]?.toUpperCase() : undefined,
    packets: inbound.packetsReceived,
    lost: inbound.packetsLost,
    bytes: inbound.bytesReceived,
    frames: inbound.framesReceived,
    decoded: inbound.framesDecoded,
  }
}

export class LiveDebug {
  local = 0
  remote = 0
  rejected = 0
  blocked = 0
  play = 'idle'
  private stats: Partial<ReturnType<typeof videoStats>> = { stats: 'pending' }
  private timer?: ReturnType<typeof setInterval>
  private readonly start = performance.now()

  constructor(
    private readonly id: string,
    private readonly pc: Pick<
      RTCPeerConnection,
      'getReceivers' | 'getStats' | 'iceConnectionState' | 'connectionState' | 'signalingState'
    >,
    private readonly video: Pick<
      HTMLVideoElement,
      'paused' | 'muted' | 'error' | 'readyState' | 'videoWidth' | 'videoHeight'
    >,
    private readonly ws: Pick<WebSocket, 'readyState' | 'send'>,
    private readonly display: (text: string) => void,
  ) {
    this.publish()
    this.timer = setInterval(() => {
      void this.refresh()
      if (performance.now() - this.start >= 60_000) this.stop()
    }, 2000)
  }

  event(name: string, details?: object) {
    recordDebug(this.id, name, details)
  }

  server(value: unknown, elapsedMs: unknown) {
    recordServer(this.id, value, elapsedMs)
  }

  publish() {
    const { pc, video, ws, stats } = this
    const track = pc.getReceivers().find(r => r.track.kind === 'video')?.track
    const state = track ? (track.readyState === 'ended' ? 'ended' : track.muted ? 'muted' : 'live') : 'none'
    const seconds = Math.round((performance.now() - this.start) / 1000)
    const sample = {
      ...stats,
      seconds,
      ice: pc.iceConnectionState,
      peer: pc.connectionState,
      signal: pc.signalingState,
      local: this.local,
      remote: this.remote,
      rejected: this.rejected,
      play: this.play,
      blocked: this.blocked,
      track: state,
      width: video.videoWidth,
      height: video.videoHeight,
      ready: video.readyState,
      paused: Number(video.paused),
      muted: Number(video.muted),
      mediaError: video.error?.code ?? 0,
    }
    this.event('sample', sample)
    if (ws.readyState === WebSocket.OPEN) ws.send('live-debug:' + JSON.stringify(sample))
    this.display(
      [
        `#${this.id} +${seconds}s · ICE ${sample.ice} · ${sample.peer}`,
        `ICE out/in/rejected ${this.local}/${this.remote}/${this.rejected} · ${stats.transport ?? '—'}`,
        `${stats.codec ?? stats.stats} · packets ${stats.packets ?? '—'} · decoded ${stats.decoded ?? '—'}`,
        `${state} · ${sample.width}×${sample.height} · ${video.paused ? 'paused' : 'playing'} · ${this.play}`,
      ].join('\n'),
    )
  }

  private async refresh() {
    try {
      this.stats = videoStats(await this.pc.getStats())
    } catch {
      this.stats = { stats: 'unavailable' }
    }
    if (this.timer !== undefined) this.publish()
  }

  stop() {
    clearInterval(this.timer)
    this.timer = undefined
  }
}
