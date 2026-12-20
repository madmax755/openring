/**
 * The live view: go2rtc's own Ring connection, with the microphone added to
 * the same connection on the first Talk press.
 *
 * One WebSocket (/ws/ring → go2rtc's `<stream>_ring` Ring source) and one
 * RTCPeerConnection that receives the doorbell's video and audio. Pressing
 * Talk renegotiates that connection: the audio transceiver goes from recvonly
 * to sendrecv with the microphone attached, and go2rtc (≥ 1.10.0, its
 * internal/webrtc renegotiate()) matches the new direction to the doorbell's
 * speaker without touching the video. Video, the visitor and the user share
 * one Ring session, and talking starts without a second connection.
 *
 * go2rtc's player (video-rtc.js) is not used here: it closes its WebSocket as
 * soon as WebRTC plays, and go2rtc only accepts a renegotiation on the socket
 * the connection was set up on. It also starts an MSE stream alongside.
 */

import { api } from '@/lib/api'
import { LiveDebug } from '@/lib/liveDebug'
import { isRecord } from '@/lib/guards'

/** go2rtc's player uses the same STUN servers. The backend adds go2rtc's own
 *  reachable address as candidates after each answer, and may also provide
 *  optional TURN relays via /api/webrtc/ice-servers. */
export const DEFAULT_ICE_SERVERS: RTCIceServer[] = [
  { urls: ['stun:stun.cloudflare.com:3478', 'stun:stun.l.google.com:19302'] },
]

export const PC_CONFIG: RTCConfiguration = {
  bundlePolicy: 'max-bundle',
  iceServers: DEFAULT_ICE_SERVERS,
}

const ICE_CACHE_MS = 5 * 60_000
let iceCache: { servers: RTCIceServer[]; expiresAt: number } | null = null
let iceInFlight: Promise<RTCIceServer[]> | null = null

export function clearIceServersCache(): void {
  iceCache = null
  iceInFlight = null
}

/** Fetch STUN + optional TURN servers from the backend, cached briefly in
 *  memory so opening multiple cameras does not repeat the request. Falls back
 *  to default STUN servers on any error so direct WebRTC never breaks. */
export function loadIceServers(): Promise<RTCIceServer[]> {
  if (iceCache && Date.now() < iceCache.expiresAt) return Promise.resolve(iceCache.servers)
  if (iceInFlight) return iceInFlight
  iceInFlight = api
    .get<{ iceServers?: RTCIceServer[] }>('/api/webrtc/ice-servers')
    .then(data => {
      const servers =
        Array.isArray(data.iceServers) && data.iceServers.length > 0 ? data.iceServers : DEFAULT_ICE_SERVERS
      iceCache = { servers, expiresAt: Date.now() + ICE_CACHE_MS }
      return servers
    })
    .catch(() => DEFAULT_ICE_SERVERS)
    .finally(() => {
      iceInFlight = null
    })
  return iceInFlight
}

/** How long go2rtc may take to answer a renegotiation (the Ring session is
 *  already up, so this is a local round trip). */
const RENEGOTIATE_TIMEOUT_MS = 10_000
/** How long a fresh live connection for Talk may take to answer when the
 *  original signalling socket has closed (the Ring session may need to dial). */
const RECONNECT_TIMEOUT_MS = 20_000

/** How long a connected PeerConnection may go without a single video packet
 *  before we assume Ring's upstream session stalled and retry with a fresh one. */
export const NO_MEDIA_TIMEOUT_MS = 8_000

type InboundVideoStat = RTCInboundRtpStreamStats & {
  type: string
  mediaType?: string
}

function hasVideoPackets(report: RTCStatsReport): boolean {
  let received = false
  report.forEach((stat: InboundVideoStat) => {
    if (
      stat.type === 'inbound-rtp' &&
      (stat.kind || stat.mediaType) === 'video' &&
      (stat.packetsReceived ?? 0) > 0
    ) {
      received = true
    }
  })
  return received
}

/** The live view's side of talking. */
export interface LiveMic {
  /** Adds the microphone to the live connection. Renegotiates the first time;
   *  instant afterwards. Rejects if the connection cannot carry it. */
  attach(track: MediaStreamTrack): Promise<void>
  /** Sends `track` to the doorbell, or nothing (null). Needs attach() first. */
  send(track: MediaStreamTrack | null): Promise<void>
}

export interface RingLiveHandlers {
  onDebug?: (text: string) => void
  iceServers?: RTCIceServer[]
  /** Ask the backend to tear down any lingering/unconfirmed Ring producer and
   *  dial fresh (used when retrying after a failed or silent connection). */
  reset?: boolean
  /** 1: the backend is asking Ring (registered, offer sent); 2: Ring answered. */
  onStage(stage: 1 | 2): void
  /**
   * The live view could not start or was lost. `code` is "setup" when a Ring
   * sign-in for go2rtc would fix it (none yet, or Ring no longer accepts it).
   */
  onFail(reason: string, code?: string): void
}

/** Close the media and signalling before the browser can suspend the page. */
export function stopLiveWhenHidden(video: HTMLVideoElement | null, stop: (reason?: string) => void) {
  const listeners = new AbortController()
  const options = { signal: listeners.signal }
  const onVisibility = () => {
    if (document.hidden && (!video || document.pictureInPictureElement !== video))
      stop('Stream stopped while this tab was in the background.')
  }
  document.addEventListener('visibilitychange', onVisibility, options)
  video?.addEventListener('leavepictureinpicture', onVisibility, options)
  window.addEventListener('pagehide', () => stop(), options)
  onVisibility()
  return () => listeners.abort()
}

/** The DTLS fingerprint an SDP declares ("sha-256 AB:CD:…"); '' when there is none.
 *  The same fingerprint in a later answer means the same connection. */
export function fingerprint(sdp: string | undefined): string {
  return /a=fingerprint:(\S+ \S+)/u.exec(sdp ?? '')?.[1] ?? ''
}

export class RingLive implements LiveMic {
  private ws: WebSocket
  private pc: RTCPeerConnection
  private audio: RTCRtpTransceiver
  private media = new MediaStream()
  private debug?: LiveDebug
  private debugListeners?: AbortController
  private closed = false
  private answered = false
  private hasMedia = false
  private noMediaTimer: ReturnType<typeof setTimeout> | undefined
  private pending: { resolve: (sdp: string) => void; reject: (e: Error) => void } | null = null
  private reconnecting: { abort: (e: Error) => void } | null = null
  private attached = false
  private readonly pcConfig: RTCConfiguration
  // Renegotiations and track swaps run one at a time.
  private queue: Promise<unknown> = Promise.resolve()

  constructor(
    private readonly stream: string,
    private readonly video: HTMLVideoElement,
    private readonly handlers: RingLiveHandlers,
  ) {
    this.pcConfig = {
      bundlePolicy: 'max-bundle',
      iceServers: handlers.iceServers ?? DEFAULT_ICE_SERVERS,
    }
    const pc = (this.pc = new RTCPeerConnection(this.pcConfig))
    pc.addTransceiver('video', { direction: 'recvonly' })
    this.audio = pc.addTransceiver('audio', { direction: 'recvonly' })

    this.attachPeerEvents(pc, this.media)

    const trace = this.handlers.onDebug
      ? crypto.getRandomValues(new Uint32Array(1))[0]?.toString(16).padStart(8, '0')
      : undefined
    const ws = (this.ws = new WebSocket(this.socketUrl(trace, Boolean(handlers.reset))))
    this.initDebug(trace)

    const sendOffer = async () => {
      try {
        const offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        this.debug?.event('offer')
        this.post({ type: 'webrtc/offer', value: offer.sdp })
      } catch (e) {
        this.fail(e instanceof Error ? e.message : 'Could not create the offer.')
      }
    }
    ws.addEventListener('open', () => {
      void sendOffer()
    })
    ws.addEventListener('message', ev => {
      if (this.ws === ws) this.onMessage(ev)
    })
    ws.addEventListener('close', ev => {
      if (this.closed || this.ws !== ws) return
      this.debug?.event('socket closed', { code: ev.code })
      this.pending?.reject(new Error('The connection to the backend closed.'))
      this.pending = null
      // Before the answer the live view cannot start; afterwards the picture
      // carries on; Talk reconnects on demand if the microphone is pressed.
      if (!this.answered) this.fail('The backend closed the connection.')
    })
  }

  private socketUrl(trace?: string, reset = false): string {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const resetParam = reset ? '&reset=1' : ''
    return `${proto}//${location.host}/ws/ring?src=${encodeURIComponent(this.stream)}${resetParam}${trace ? '&report=1&trace=' + trace : ''}`
  }

  private markMedia() {
    if (this.hasMedia || this.closed) return
    this.hasMedia = true
    clearTimeout(this.noMediaTimer)
    this.noMediaTimer = undefined
    this.post({ type: 'ringoff/playing' })
  }

  private armNoMediaCheck(pc: RTCPeerConnection) {
    if (this.closed || this.hasMedia || this.noMediaTimer !== undefined) return
    this.noMediaTimer = setTimeout(() => {
      this.noMediaTimer = undefined
      void this.verifyMediaArrived(pc)
    }, NO_MEDIA_TIMEOUT_MS)
  }

  private hasReceivedMedia(): boolean {
    return this.hasMedia
  }

  private async verifyMediaArrived(pc: RTCPeerConnection): Promise<void> {
    if (this.isClosed() || this.hasReceivedMedia() || this.pc !== pc) return
    if (this.video.videoWidth > 0) {
      this.markMedia()
      return
    }
    if (typeof pc.getStats === 'function') {
      try {
        const report = await pc.getStats()
        if (this.isClosed() || this.hasReceivedMedia() || this.pc !== pc) return
        if (hasVideoPackets(report)) {
          this.markMedia()
          return
        }
      } catch {
        /* fall through to retry if no video has appeared */
      }
    }
    if (this.isClosed() || this.hasReceivedMedia() || this.pc !== pc) return
    this.debug?.event('no media after connect')
    this.fail('No video arrived from the camera.', 'retry')
  }

  private attachPeerEvents(pc: RTCPeerConnection, media: MediaStream) {
    pc.addEventListener('track', ev => {
      if (this.closed || this.pc !== pc) return
      media.addTrack(ev.track)
      if (ev.track.kind === 'video') {
        ev.track.addEventListener(
          'unmute',
          () => {
            if (!this.closed && this.pc === pc) this.markMedia()
          },
          { once: true },
        )
      }
      if (this.video.srcObject !== media) {
        this.video.srcObject = media
        void this.play()
      }
    })
    pc.addEventListener('icecandidate', ev => {
      if (this.closed || this.pc !== pc) return
      if (this.debug && ev.candidate) this.debug.local++
      this.post({ type: 'webrtc/candidate', value: ev.candidate ? ev.candidate.candidate : '' })
    })
    pc.addEventListener('connectionstatechange', () => {
      if (this.closed || this.pc !== pc) return
      if (pc.connectionState === 'failed') this.fail('The connection to the camera was lost.')
      else if (pc.connectionState === 'connected') this.armNoMediaCheck(pc)
      // 'disconnected' often recovers by itself; 'failed' follows if not.
    })
  }

  private initDebug(trace?: string) {
    if (!trace || !this.handlers.onDebug) return
    this.debugListeners?.abort()
    this.debug?.stop()
    const debug = (this.debug = new LiveDebug(trace, this.pc, this.video, this.ws, this.handlers.onDebug))
    this.debugListeners = new AbortController()
    const { signal } = this.debugListeners
    const { video, pc } = this
    for (const name of ['loadedmetadata', 'loadeddata', 'playing', 'waiting', 'pause', 'resize', 'error']) {
      video.addEventListener(
        name,
        () =>
          debug.event('video', {
            name,
            width: video.videoWidth,
            height: video.videoHeight,
            ready: video.readyState,
            paused: video.paused,
            mediaError: video.error?.code ?? 0,
          }),
        { signal },
      )
    }
    document.addEventListener(
      'visibilitychange',
      () => debug.event('visibility', { hidden: document.hidden }),
      { signal },
    )
    pc.addEventListener(
      'iceconnectionstatechange',
      () => {
        if (!this.closed && this.pc === pc) debug.event('ice', { state: pc.iceConnectionState })
      },
      { signal },
    )
    pc.addEventListener(
      'connectionstatechange',
      () => {
        if (!this.closed && this.pc === pc) debug.event('peer', { state: pc.connectionState })
      },
      { signal },
    )
  }

  private post(msg: unknown) {
    if (this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(msg))
  }

  private onMessage(ev: MessageEvent) {
    if (this.closed || typeof ev.data !== 'string') return
    let msg: unknown
    try {
      msg = JSON.parse(ev.data)
    } catch {
      return
    }
    if (!isRecord(msg)) return
    const type = typeof msg.type === 'string' ? msg.type : ''
    const value = typeof msg.value === 'string' ? msg.value : undefined
    const code = typeof msg.code === 'string' ? msg.code : undefined
    switch (type) {
      case 'ringoff/debug':
        this.debug?.server(value, msg.elapsedMs)
        break
      case 'ringoff/stage':
        this.handlers.onStage(1)
        break
      case 'webrtc/answer':
        if (!value) break
        if (this.pending) {
          this.pending.resolve(value)
          this.pending = null
        } else if (!this.answered) {
          this.debug?.event('answer received')
          this.answered = true
          this.handlers.onStage(2)
          this.pc
            .setRemoteDescription({ type: 'answer', sdp: value })
            .catch((e: unknown) => this.fail(e instanceof Error ? e.message : 'The answer was not accepted.'))
        }
        break
      case 'webrtc/candidate':
        if (value) {
          if (this.debug) this.debug.remote++
          this.pc.addIceCandidate({ candidate: value, sdpMid: '0' }).catch((error: unknown) => {
            if (this.debug && !this.closed) {
              this.debug.rejected++
              this.debug.event('candidate rejected', {
                name: error instanceof DOMException ? error.name : 'error',
                beforeAnswer: !this.pc.remoteDescription,
              })
            }
          })
        }
        break
      case 'error':
        if (this.pending) {
          // A refused renegotiation leaves the live view as it was.
          this.pending.reject(new Error(value ?? 'go2rtc refused the microphone.'))
          this.pending = null
        } else if (!this.answered) {
          this.fail(value ?? 'go2rtc reported an error.', code)
        }
        break
    }
  }

  private async play(retryMuted = true): Promise<void> {
    if (this.debug) this.debug.play = 'pending'
    try {
      await this.video.play()
      if (this.debug) this.debug.play = 'playing'
    } catch (e) {
      if (this.debug && !this.closed) {
        this.debug.play = e instanceof Error ? e.name : 'error'
        this.debug.event('play rejected', { name: this.debug.play, muted: this.video.muted })
      }
      if (retryMuted && !this.video.muted && e instanceof DOMException && e.name === 'NotAllowedError') {
        if (this.debug) this.debug.blocked++
        this.video.muted = true
        await this.play(false)
      }
    }
  }

  private fail(reason: string, code?: string) {
    if (this.closed) return
    this.debug?.event('connection failed')
    this.debug?.publish()
    this.close()
    this.handlers.onFail(reason, code)
  }

  private serial<T>(job: () => Promise<T>): Promise<T> {
    const next = this.queue.then(job, job)
    this.queue = next.catch(() => {
      /* a failed job is its caller's to handle; the queue carries on */
    })
    return next
  }

  private isClosed(): boolean {
    return this.closed
  }

  private isSocketOpen(): boolean {
    return this.ws.readyState === WebSocket.OPEN
  }

  /**
   * When /ws/ring closed while WebRTC video kept playing (e.g. a proxy 1012
   * restart), go2rtc cannot renegotiate the old PeerConnection on a new socket.
   * Establish a fresh socket + PeerConnection with the microphone already in
   * the initial offer, then swap it in once answered; on failure the existing
   * live view carries on untouched.
   */
  private async reconnectWithTrack(track: MediaStreamTrack): Promise<void> {
    if (this.isClosed()) throw new Error('The live view has ended.')
    this.debug?.event('talk reconnect')

    const nextPc = new RTCPeerConnection(this.pcConfig)
    nextPc.addTransceiver('video', { direction: 'recvonly' })
    const nextAudio = nextPc.addTransceiver('audio', { direction: 'sendrecv' })
    const nextMedia = new MediaStream()
    const pendingCandidates: string[] = []
    let promoted = false
    let settled = false
    let timer: ReturnType<typeof setTimeout> | undefined

    const trace = this.handlers.onDebug
      ? crypto.getRandomValues(new Uint32Array(1))[0]?.toString(16).padStart(8, '0')
      : undefined
    let nextWs: WebSocket | null = null

    const teardownNext = () => {
      clearTimeout(timer)
      if (this.reconnecting) this.reconnecting = null
      try {
        nextWs?.close()
      } catch {
        /* already closed */
      }
      try {
        nextPc.close()
      } catch {
        /* already closed */
      }
    }

    try {
      await nextAudio.sender.replaceTrack(track)
      if (this.isClosed()) throw new Error('The live view has ended.')

      nextPc.addEventListener('track', ev => {
        if (this.isClosed()) return
        nextMedia.addTrack(ev.track)
        if (promoted && this.pc === nextPc && this.video.srcObject !== nextMedia) {
          this.video.srcObject = nextMedia
          void this.play()
        }
      })
      nextPc.addEventListener('connectionstatechange', () => {
        if (this.isClosed() || !promoted || this.pc !== nextPc) return
        if (nextPc.connectionState === 'failed') this.fail('The connection to the camera was lost.')
      })

      const ws = (nextWs = new WebSocket(this.socketUrl(trace)))
      nextPc.addEventListener('icecandidate', ev => {
        if (this.isClosed() || ws.readyState !== WebSocket.OPEN) return
        if (promoted && this.pc !== nextPc) return
        if (promoted && this.debug && ev.candidate) this.debug.local++
        ws.send(
          JSON.stringify({ type: 'webrtc/candidate', value: ev.candidate ? ev.candidate.candidate : '' }),
        )
      })

      const answer = new Promise<string>((resolve, reject) => {
        const failNext = (err: Error) => {
          if (settled) return
          settled = true
          reject(err)
        }
        const resolveNext = (sdp: string) => {
          if (settled) return
          settled = true
          resolve(sdp)
        }

        this.reconnecting = { abort: failNext }
        timer = setTimeout(
          () => failNext(new Error('go2rtc did not answer the reconnection.')),
          RECONNECT_TIMEOUT_MS,
        )

        const sendOffer = async () => {
          try {
            const offer = await nextPc.createOffer()
            await nextPc.setLocalDescription(offer)
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: 'webrtc/offer', value: offer.sdp }))
            }
          } catch (e) {
            failNext(e instanceof Error ? e : new Error('Could not create the offer.'))
          }
        }

        ws.addEventListener('open', () => {
          void sendOffer()
        })
        ws.addEventListener('message', ev => {
          if (promoted) {
            if (this.ws === ws) this.onMessage(ev)
            return
          }
          if (this.isClosed() || typeof ev.data !== 'string') return
          let msg: unknown
          try {
            msg = JSON.parse(ev.data)
          } catch {
            return
          }
          if (!isRecord(msg)) return
          const type = typeof msg.type === 'string' ? msg.type : ''
          const value = typeof msg.value === 'string' ? msg.value : undefined
          switch (type) {
            case 'webrtc/answer':
              if (value) resolveNext(value)
              break
            case 'webrtc/candidate':
              if (value) pendingCandidates.push(value)
              break
            case 'error':
              failNext(new Error(value ?? 'go2rtc refused the microphone.'))
              break
          }
        })
        ws.addEventListener('close', ev => {
          if (promoted) {
            if (!this.isClosed() && this.ws === ws) this.debug?.event('socket closed', { code: ev.code })
            return
          }
          failNext(new Error('The connection to the backend closed.'))
        })
      })

      const sdp = await answer
      if (this.isClosed()) throw new Error('The live view has ended.')
      await nextPc.setRemoteDescription({ type: 'answer', sdp })
      if (this.isClosed()) throw new Error('The live view has ended.')

      clearTimeout(timer)
      this.reconnecting = null

      const prevWs = this.ws
      const prevPc = this.pc
      promoted = true
      this.ws = ws
      this.pc = nextPc
      this.audio = nextAudio
      this.media = nextMedia
      this.attached = true
      this.initDebug(trace)

      for (const candidate of pendingCandidates) {
        if (this.debug) this.debug.remote++
        nextPc.addIceCandidate({ candidate, sdpMid: '0' }).catch(() => {
          /* late or incompatible candidate */
        })
      }

      if (nextMedia.getTracks().length > 0 && this.video.srcObject !== nextMedia) {
        this.video.srcObject = nextMedia
        void this.play()
      }

      try {
        prevWs.close()
      } catch {
        /* already closed */
      }
      try {
        prevPc.close()
      } catch {
        /* already closed */
      }
    } catch (e) {
      teardownNext()
      throw e
    }
  }

  attach(track: MediaStreamTrack): Promise<void> {
    return this.serial(async () => {
      if (this.isClosed()) throw new Error('The live view has ended.')
      if (this.attached) {
        await this.audio.sender.replaceTrack(track)
        return
      }
      if (!this.answered) {
        throw new Error('The live connection cannot add the microphone.')
      }
      if (!this.isSocketOpen()) {
        await this.reconnectWithTrack(track)
        return
      }
      const before = fingerprint(this.pc.remoteDescription?.sdp)
      // The track goes in before the offer, so the offer declares it and
      // go2rtc knows the stream it is about to receive.
      await this.audio.sender.replaceTrack(track)
      this.audio.direction = 'sendrecv'
      let timer: ReturnType<typeof setTimeout> | undefined
      try {
        const offer = await this.pc.createOffer()
        await this.pc.setLocalDescription(offer)
        const answer = new Promise<string>((resolve, reject) => {
          this.pending = { resolve, reject }
        })
        const timeout = new Promise<never>((_, reject) => {
          timer = setTimeout(
            () => reject(new Error('go2rtc did not answer the renegotiation.')),
            RENEGOTIATE_TIMEOUT_MS,
          )
        })
        this.post({ type: 'webrtc/offer', value: offer.sdp })
        const sdp = await Promise.race([answer, timeout])
        // A go2rtc without renegotiation answers a second offer with a new
        // connection of its own; applying that would break the live view.
        if (fingerprint(sdp) !== before) throw new Error('go2rtc answered with a new connection.')
        await this.pc.setRemoteDescription({ type: 'answer', sdp })
        this.attached = true
      } catch (e) {
        this.pending = null
        try {
          if (this.pc.signalingState === 'have-local-offer') {
            await this.pc.setLocalDescription({ type: 'rollback' })
          }
        } catch {
          /* nothing to roll back */
        }
        this.audio.direction = 'recvonly'
        await this.audio.sender.replaceTrack(null).catch(() => {
          /* the connection has closed: there is no track to take back */
        })
        // A half-open socket can close only when the renegotiation offer is sent.
        if (!this.isClosed() && !this.isSocketOpen()) {
          await this.reconnectWithTrack(track)
          return
        }
        throw e
      } finally {
        clearTimeout(timer)
      }
    })
  }

  send(track: MediaStreamTrack | null): Promise<void> {
    return this.serial(async () => {
      if (this.closed || !this.attached) return
      // null sends nothing at all, rather than the silence a disabled track
      // sends: with two viewers talking on one camera, only the one who
      // holds the button reaches the doorbell.
      await this.audio.sender.replaceTrack(track)
    })
  }

  timeout() {
    this.debug?.event('first frame timeout')
    this.debug?.publish()
  }

  close() {
    if (this.closed) return
    clearTimeout(this.noMediaTimer)
    this.noMediaTimer = undefined
    this.debugListeners?.abort()
    this.debug?.event('viewer closed')
    this.debug?.stop()
    this.closed = true
    this.pending?.reject(new Error('The live view has ended.'))
    this.pending = null
    this.reconnecting?.abort(new Error('The live view has ended.'))
    this.reconnecting = null
    try {
      this.ws.close()
    } catch {
      /* already closed */
    }
    try {
      this.pc.close()
    } catch {
      /* already closed */
    }
    if (this.video.srcObject === this.media) this.video.srcObject = null
  }
}
