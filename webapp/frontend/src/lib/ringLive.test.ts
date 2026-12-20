import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  DEFAULT_ICE_SERVERS,
  NO_MEDIA_TIMEOUT_MS,
  RingLive,
  clearIceServersCache,
  fingerprint,
  loadIceServers,
  stopLiveWhenHidden,
} from '@/lib/ringLive'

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

interface FakeMediaStream {
  readonly tracks: MediaStreamTrack[]
  addTrack: (track: MediaStreamTrack) => void
  getTracks: () => MediaStreamTrack[]
}

interface FakeWebSocket extends EventTarget {
  readonly url: string
  readyState: number
  readonly sent: string[]
  send: (data: string) => void
  open: () => void
  receive: (payload: Record<string, unknown>) => void
  close: (code?: number) => void
}

interface FakeTransceiver {
  readonly kind: string
  direction: RTCRtpTransceiverDirection
  readonly sender: {
    track: MediaStreamTrack | null
    replaceTrack: (track: MediaStreamTrack | null) => Promise<void>
  }
}

interface FakePeerConnection extends EventTarget {
  connectionState: RTCPeerConnectionState
  iceConnectionState: RTCIceConnectionState
  signalingState: RTCSignalingState
  remoteDescription: RTCSessionDescriptionInit | null
  closed: boolean
  readonly transceivers: FakeTransceiver[]
  readonly addedCandidates: RTCIceCandidateInit[]
  addTransceiver: (kind: string, init?: RTCRtpTransceiverInit) => FakeTransceiver
  createOffer: () => Promise<RTCSessionDescriptionInit>
  setLocalDescription: (desc: RTCSessionDescriptionInit) => Promise<void>
  setRemoteDescription: (desc: RTCSessionDescriptionInit) => Promise<void>
  addIceCandidate: (candidate: RTCIceCandidateInit) => Promise<void>
  close: () => void
}

let sockets: FakeWebSocket[] = []
let peers: FakePeerConnection[] = []
let peerConfigs: Array<RTCConfiguration | undefined> = []

function FakeMediaStreamCtor(): FakeMediaStream {
  const tracks: MediaStreamTrack[] = []
  return {
    tracks,
    addTrack(track: MediaStreamTrack) {
      tracks.push(track)
    },
    getTracks() {
      return [...tracks]
    },
  }
}

function FakeWebSocketCtor(url: string): FakeWebSocket {
  const target = new EventTarget()
  const ws: FakeWebSocket = Object.assign(target, {
    url,
    readyState: 0,
    sent: [] as string[],
    send(data: string) {
      ws.sent.push(data)
    },
    open() {
      ws.readyState = 1
      ws.dispatchEvent(new Event('open'))
    },
    receive(payload: Record<string, unknown>) {
      ws.dispatchEvent(new MessageEvent('message', { data: JSON.stringify(payload) }))
    },
    close(code = 1000) {
      if (ws.readyState === 3) return
      ws.readyState = 3
      // Vitest's Node worker may not define CloseEvent; the handler only needs `code`.
      const ev: Event & { code: number } = Object.assign(new Event('close'), { code })
      ws.dispatchEvent(ev)
    },
  })
  sockets.push(ws)
  return ws
}
FakeWebSocketCtor.CONNECTING = 0
FakeWebSocketCtor.OPEN = 1
FakeWebSocketCtor.CLOSING = 2
FakeWebSocketCtor.CLOSED = 3

function makeTrack(kind: 'audio' | 'video', id: string): MediaStreamTrack {
  const target = new EventTarget()
  return Object.assign(target, {
    kind,
    id,
    label: id,
    enabled: true,
    muted: false,
    readyState: 'live' as const,
    contentHint: '',
    onended: null,
    onmute: null,
    onunmute: null,
    applyConstraints: () => Promise.resolve(),
    clone: () => makeTrack(kind, `${id}-clone`),
    getCapabilities: () => ({}),
    getConstraints: () => ({}),
    getSettings: () => ({}),
    stop: () => {
      /* noop */
    },
  })
}

function FakePeerConnectionCtor(config?: RTCConfiguration): FakePeerConnection {
  peerConfigs.push(config)
  const target = new EventTarget()
  const props: Omit<FakePeerConnection, keyof EventTarget> = {
    connectionState: 'new',
    iceConnectionState: 'new',
    signalingState: 'stable',
    remoteDescription: null,
    closed: false,
    transceivers: [],
    addedCandidates: [],
    addTransceiver(kind: string, init?: RTCRtpTransceiverInit): FakeTransceiver {
      const transceiver: FakeTransceiver = {
        kind,
        direction: init?.direction ?? 'sendrecv',
        sender: {
          track: null,
          replaceTrack(track: MediaStreamTrack | null): Promise<void> {
            transceiver.sender.track = track
            return Promise.resolve()
          },
        },
      }
      props.transceivers.push(transceiver)
      return transceiver
    },
    createOffer(): Promise<RTCSessionDescriptionInit> {
      return Promise.resolve({ type: 'offer', sdp: sdp('a=fingerprint:sha-256 11:22:33') })
    },
    setLocalDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      pc.signalingState = desc.type === 'rollback' ? 'stable' : 'have-local-offer'
      return Promise.resolve()
    },
    setRemoteDescription(desc: RTCSessionDescriptionInit): Promise<void> {
      pc.remoteDescription = desc
      pc.signalingState = 'stable'
      const ev = Object.assign(new Event('track'), { track: makeTrack('video', 'remote-video') })
      target.dispatchEvent(ev)
      return Promise.resolve()
    },
    addIceCandidate(candidate: RTCIceCandidateInit): Promise<void> {
      pc.addedCandidates.push(candidate)
      return Promise.resolve()
    },
    close() {
      pc.closed = true
      pc.connectionState = 'closed'
    },
  }
  const pc: FakePeerConnection = Object.assign(target, props)
  peers.push(pc)
  return pc
}

function makeVideo(): HTMLVideoElement {
  const play = vi.fn<() => Promise<void>>().mockResolvedValue()
  const stub: Pick<HTMLVideoElement, 'srcObject' | 'muted' | 'paused' | 'play'> = {
    srcObject: null,
    muted: true,
    paused: false,
    play,
  }
  // oxlint-disable-next-line typescript/no-unsafe-type-assertion -- RingLive only touches srcObject, muted and play()
  return stub as HTMLVideoElement
}

async function flushMicrotasks(): Promise<void> {
  await new Promise<void>(resolve => {
    setTimeout(resolve, 0)
  })
}

async function startAnsweredLive(video: HTMLVideoElement): Promise<RingLive> {
  const onStage = vi.fn<(stage: 1 | 2) => void>()
  const onFail = vi.fn<(reason: string, code?: string) => void>()
  const live = new RingLive('front_door', video, { onStage, onFail })
  sockets[0]?.open()
  await flushMicrotasks()
  sockets[0]?.receive({ type: 'webrtc/answer', value: sdp('a=fingerprint:sha-256 AA:BB:CC') })
  await flushMicrotasks()
  return live
}

describe('RingLive connection lifecycle', () => {
  beforeEach(() => {
    sockets = []
    peers = []
    peerConfigs = []
    clearIceServersCache()
    vi.stubGlobal('location', { protocol: 'https:', host: 'ring.example.com' })
    vi.stubGlobal('WebSocket', FakeWebSocketCtor)
    vi.stubGlobal('RTCPeerConnection', FakePeerConnectionCtor)
    vi.stubGlobal('MediaStream', FakeMediaStreamCtor)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('closes both live connections during the visibility event', async () => {
    const video = Object.assign(new EventTarget(), makeVideo())
    const doc = Object.assign(new EventTarget(), { hidden: false, pictureInPictureElement: null })
    vi.stubGlobal('document', doc)
    vi.stubGlobal('window', new EventTarget())
    const live = await startAnsweredLive(video)
    const unlisten = stopLiveWhenHidden(video, () => live.close())
    doc.hidden = true
    doc.dispatchEvent(new Event('visibilitychange'))
    expect(sockets[0]?.readyState).toBe(FakeWebSocketCtor.CLOSED)
    expect(peers[0]?.closed).toBe(true)
    unlisten()
  })

  it('keeps the Picture-in-Picture player alive until it closes', () => {
    const video = Object.assign(new EventTarget(), makeVideo())
    const doc: EventTarget & { hidden: boolean; pictureInPictureElement: HTMLVideoElement | null } =
      Object.assign(new EventTarget(), {
        hidden: true,
        pictureInPictureElement: video,
      })
    vi.stubGlobal('document', doc)
    vi.stubGlobal('window', new EventTarget())
    const stop = vi.fn<(reason?: string) => void>()
    const unlisten = stopLiveWhenHidden(video, stop)
    expect(stop).not.toHaveBeenCalled()
    doc.pictureInPictureElement = null
    video.dispatchEvent(new Event('leavepictureinpicture'))
    expect(stop).toHaveBeenCalledOnce()
    unlisten()
  })

  it('reconnects with the microphone attached when /ws/ring closed before Talk', async () => {
    const video = makeVideo()
    const live = await startAnsweredLive(video)
    const firstStream = video.srcObject

    // Proxy / Cloudflare closes /ws/ring (1012) while WebRTC video keeps playing.
    sockets[0]?.close(1012)
    expect(peers[0]?.closed).toBe(false)

    const mic = makeTrack('audio', 'mic-1')
    const attaching = live.attach(mic)
    await flushMicrotasks()

    expect(sockets).toHaveLength(2)
    expect(peers).toHaveLength(2)
    const secondAudio = peers[1]?.transceivers.find(t => t.kind === 'audio')
    expect(secondAudio?.direction).toBe('sendrecv')
    expect(secondAudio?.sender.track).toBe(mic)

    sockets[1]?.open()
    await flushMicrotasks()
    expect(sockets[1]?.sent.some(m => m.includes('"webrtc/offer"'))).toBe(true)

    sockets[1]?.receive({ type: 'webrtc/answer', value: sdp('a=fingerprint:sha-256 DD:EE:FF') })
    sockets[1]?.receive({ type: 'webrtc/candidate', value: 'candidate:ro0u 1 udp 1 1.2.3.4 8555 typ host' })
    await attaching

    expect(peers[0]?.closed).toBe(true)
    expect(peers[1]?.closed).toBe(false)
    expect(video.srcObject).not.toBe(firstStream)
    expect(peers[1]?.addedCandidates).toHaveLength(1)

    // Subsequent send(null) / send(mic) targets the new PeerConnection.
    await live.send(null)
    expect(secondAudio?.sender.track).toBeNull()
    await live.send(mic)
    expect(secondAudio?.sender.track).toBe(mic)

    live.close()
    expect(peers[1]?.closed).toBe(true)
  })

  it('falls back to reconnecting if /ws/ring closes mid-renegotiation', async () => {
    const video = makeVideo()
    const live = await startAnsweredLive(video)
    const mic = makeTrack('audio', 'mic-1')

    const attaching = live.attach(mic)
    await flushMicrotasks()
    // First socket dies while waiting for renegotiation answer.
    sockets[0]?.close(1012)
    await flushMicrotasks()

    expect(sockets).toHaveLength(2)
    sockets[1]?.open()
    await flushMicrotasks()
    sockets[1]?.receive({ type: 'webrtc/answer', value: sdp('a=fingerprint:sha-256 DD:EE:FF') })
    await attaching

    expect(peers[0]?.closed).toBe(true)
    expect(peers[1]?.closed).toBe(false)
    live.close()
  })

  it('keeps the playing live view untouched if the Talk reconnect fails', async () => {
    const video = makeVideo()
    const live = await startAnsweredLive(video)
    const firstStream = video.srcObject

    sockets[0]?.close(1012)

    const attaching = live.attach(makeTrack('audio', 'mic-1'))
    await flushMicrotasks()
    sockets[1]?.open()
    await flushMicrotasks()
    sockets[1]?.receive({ type: 'error', value: 'go2rtc busy' })

    await expect(attaching).rejects.toThrow('go2rtc busy')
    expect(peers[0]?.closed).toBe(false)
    expect(peers[1]?.closed).toBe(true)
    expect(video.srcObject).toBe(firstStream)

    live.close()
  })

  it('aborts an in-flight Talk reconnect when close() is called', async () => {
    const video = makeVideo()
    const live = await startAnsweredLive(video)

    sockets[0]?.close(1012)
    const attaching = live.attach(makeTrack('audio', 'mic-1'))
    await flushMicrotasks()
    expect(sockets).toHaveLength(2)

    live.close()
    await expect(attaching).rejects.toThrow('The live view has ended.')
    expect(peers[0]?.closed).toBe(true)
    expect(peers[1]?.closed).toBe(true)
    expect(sockets[1]?.readyState).toBe(FakeWebSocketCtor.CLOSED)
  })

  it('passes custom TURN iceServers to both initial and Talk reconnect PeerConnections', async () => {
    const turnServers: RTCIceServer[] = [
      ...DEFAULT_ICE_SERVERS,
      { urls: ['turns:turn.example.com:443?transport=tcp'], username: 'u', credential: 'p' },
    ]
    const video = makeVideo()
    const live = new RingLive('front_door', video, {
      iceServers: turnServers,
      onStage: vi.fn<(stage: 1 | 2) => void>(),
      onFail: vi.fn<(reason: string, code?: string) => void>(),
    })
    sockets[0]?.open()
    await flushMicrotasks()
    sockets[0]?.receive({ type: 'webrtc/answer', value: sdp('a=fingerprint:sha-256 AA:BB:CC') })
    await flushMicrotasks()

    expect(peerConfigs[0]?.iceServers).toEqual(turnServers)

    sockets[0]?.close(1012)
    const attaching = live.attach(makeTrack('audio', 'mic-1'))
    await flushMicrotasks()
    expect(peerConfigs[1]?.iceServers).toEqual(turnServers)

    live.close()
    await expect(attaching).rejects.toThrow('The live view has ended.')
  })
})

describe('loadIceServers', () => {
  beforeEach(() => {
    clearIceServersCache()
  })

  afterEach(() => {
    clearIceServersCache()
    vi.unstubAllGlobals()
  })

  it('fetches and caches TURN servers from the backend', async () => {
    const payload = {
      iceServers: [
        ...DEFAULT_ICE_SERVERS,
        { urls: ['turns:turn.example.com:443?transport=tcp'], username: 'u', credential: 'p' },
      ],
    }
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify(payload), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const first = await loadIceServers()
    const second = await loadIceServers()
    expect(first).toEqual(payload.iceServers)
    expect(second).toEqual(payload.iceServers)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('falls back to default STUN servers if the endpoint fails', async () => {
    vi.stubGlobal('fetch', vi.fn<typeof fetch>().mockRejectedValue(new Error('offline')))
    expect(await loadIceServers()).toEqual(DEFAULT_ICE_SERVERS)
  })
})

describe('RingLive no-media recovery', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    sockets = []
    peers = []
    peerConfigs = []
    vi.stubGlobal('location', { protocol: 'https:', host: 'ring.example' })
    vi.stubGlobal('WebSocket', FakeWebSocketCtor)
    vi.stubGlobal('RTCPeerConnection', FakePeerConnectionCtor)
    vi.stubGlobal('MediaStream', FakeMediaStreamCtor)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('triggers a retry when peer connects but no video arrives within NO_MEDIA_TIMEOUT_MS', async () => {
    const onFail = vi.fn<(reason: string, code?: string) => void>()
    const video = makeVideo()
    const live = new RingLive('front_door', video, {
      onStage: vi.fn<(stage: 1 | 2) => void>(),
      onFail,
    })

    sockets[0]?.open()
    await vi.advanceTimersByTimeAsync(0)
    sockets[0]?.receive({ type: 'webrtc/answer', value: sdp('a=fingerprint:sha-256 AA:BB:CC') })
    await vi.advanceTimersByTimeAsync(0)

    const pc = peers[0]!
    pc.connectionState = 'connected'
    pc.dispatchEvent(new Event('connectionstatechange'))

    await vi.advanceTimersByTimeAsync(NO_MEDIA_TIMEOUT_MS)

    expect(onFail).toHaveBeenCalledWith('No video arrived from the camera.', 'retry')
    expect(pc.closed).toBe(true)
    live.close()
  })

  it('does not retry once the video track unmutes and notifies the backend', async () => {
    const onFail = vi.fn<(reason: string, code?: string) => void>()
    const video = makeVideo()
    const live = new RingLive('front_door', video, {
      onStage: vi.fn<(stage: 1 | 2) => void>(),
      onFail,
    })

    sockets[0]?.open()
    await vi.advanceTimersByTimeAsync(0)
    sockets[0]?.receive({ type: 'webrtc/answer', value: sdp('a=fingerprint:sha-256 AA:BB:CC') })
    await vi.advanceTimersByTimeAsync(0)

    const pc = peers[0]!
    const videoTrack = Object.assign(makeTrack('video', 'vid-1'), { muted: true })
    pc.dispatchEvent(Object.assign(new Event('track'), { track: videoTrack }))
    pc.connectionState = 'connected'
    pc.dispatchEvent(new Event('connectionstatechange'))

    videoTrack.dispatchEvent(new Event('unmute'))
    await vi.advanceTimersByTimeAsync(NO_MEDIA_TIMEOUT_MS + 1000)

    expect(onFail).not.toHaveBeenCalled()
    expect(sockets[0]?.sent).toContain(JSON.stringify({ type: 'ringoff/playing' }))
    live.close()
  })

  it('does not retry when getStats reports received video packets', async () => {
    const onFail = vi.fn<(reason: string, code?: string) => void>()
    const video = makeVideo()
    const live = new RingLive('front_door', video, {
      onStage: vi.fn<(stage: 1 | 2) => void>(),
      onFail,
    })

    sockets[0]?.open()
    await vi.advanceTimersByTimeAsync(0)
    sockets[0]?.receive({ type: 'webrtc/answer', value: sdp('a=fingerprint:sha-256 AA:BB:CC') })
    await vi.advanceTimersByTimeAsync(0)

    const stats: RTCStatsReport = new Map([
      ['v', { type: 'inbound-rtp', kind: 'video', packetsReceived: 12 }],
    ])
    const pc = Object.assign(peers[0]!, {
      getStats: () => Promise.resolve(stats),
    })
    pc.connectionState = 'connected'
    pc.dispatchEvent(new Event('connectionstatechange'))

    await vi.advanceTimersByTimeAsync(NO_MEDIA_TIMEOUT_MS)

    expect(onFail).not.toHaveBeenCalled()
    expect(sockets[0]?.sent).toContain(JSON.stringify({ type: 'ringoff/playing' }))
    live.close()
  })

  it('appends reset=1 to the WebSocket URL when retrying', () => {
    const live = new RingLive('front_door', makeVideo(), {
      reset: true,
      onStage: vi.fn<(stage: 1 | 2) => void>(),
      onFail: vi.fn<(reason: string, code?: string) => void>(),
    })
    expect(sockets[0]?.url).toContain('reset=1')
    live.close()
  })
})
