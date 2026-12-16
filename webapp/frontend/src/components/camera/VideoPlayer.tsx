import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { Loader2, Volume2, VolumeX } from 'lucide-react'
import MjpegStream from '@/components/camera/MjpegStream'
import StreamStatus, { type StreamPhase } from '@/components/camera/StreamStatus'
import { useLatest } from '@/hooks/useLatest'
import { useVideoRtc } from '@/hooks/useVideoRtc'
import { reportAspect } from '@/lib/aspect'
import { RingLive, type LiveMic } from '@/lib/ringLive'
import type { EffectCleanup } from '@/lib/utils'
import type { StreamStatus as RingStreamStatus } from '@/types'

// Tell TypeScript about the go2rtc custom element
declare global {
  // eslint-disable-next-line @typescript-eslint/no-namespace -- augmenting the global JSX namespace
  namespace JSX {
    interface IntrinsicElements {
      'video-rtc': React.DetailedHTMLProps<React.HTMLAttributes<HTMLElement> & { src?: string }, HTMLElement>
    }
  }
}

/** The parts of go2rtc's VideoRTC element this file touches. */
type VideoRtcElement = HTMLElement & { src?: string; ondisconnect?: () => void }

// Until the first frame: a spinner, then a hint once it is clearly taking a
// while, then a way out. Battery doorbells can need 25 s or more to wake, and
// the backend waits up to STREAM_WAKE_TIMEOUT (60 s) for them — a silent black
// box for that long looked broken.
const WAKING_HINT_AFTER_MS = 3_000
const GIVE_UP_AFTER_MS = 75_000

// go2rtc's Ring source: how long the live view may take before it falls back
// to ring-mqtt. Ring answers once the camera is awake (a battery doorbell can
// take 20 s or more); after that the picture should follow within seconds.
const RING_ANSWER_WITHIN_MS = 35_000
const RING_PICTURE_AFTER_ANSWER_MS = 12_000
// A camera whose ring-source view just failed is played from ring-mqtt for a
// while, rather than making every reopen wait for the same failure again.
const RING_RETRY_AFTER_MS = 10 * 60_000
const ringFailedAt = new Map<string, number>()

/** The <video> that plays: the ring-source player's own, or the one inside video-rtc. */
function playingVideo(
  ring: boolean,
  ringVideo: RefObject<HTMLVideoElement | null>,
  player: RefObject<VideoRtcElement | null>,
): HTMLVideoElement | null {
  return ring ? ringVideo.current : (player.current?.querySelector('video') ?? null)
}

function ringRecentlyFailed(stream: string): boolean {
  const at = ringFailedAt.get(stream)
  return at !== undefined && Date.now() - at < RING_RETRY_AFTER_MS
}

export default function VideoPlayer({
  streamName,
  label,
  status,
  snapshotUrl,
  onPictureChange,
  ringSource = false,
  onTalkLink,
}: {
  streamName: string
  label: string
  /** Told when the first frame is on screen, and when a new attempt starts over. */
  onPictureChange?: (hasPicture: boolean) => void
  status?: RingStreamStatus
  /** Shown behind the waiting state, so the wait is not spent looking at black. */
  snapshotUrl?: string | null
  /** Play through go2rtc's Ring source (one session for video, audio and talk). */
  ringSource?: boolean
  /** The ring-source connection, for talking on it; null when there is none. */
  onTalkLink?: (link: LiveMic | null) => void
}) {
  const rtcState = useVideoRtc()
  const rtcReady = rtcState === 'ready'
  const [mode, setMode] = useState<'webrtc' | 'mjpeg'>('webrtc')
  // 'ring' until it fails once; then ring-mqtt for the rest of this view.
  const [source, setSource] = useState<'ring' | 'mqtt'>(() =>
    ringSource && !ringRecentlyFailed(streamName) ? 'ring' : 'mqtt',
  )
  // Ring-source stages: 1 the backend is asking Ring, 2 Ring answered.
  const [ringStage, setRingStage] = useState<0 | 1 | 2>(0)
  const [attempt, setAttempt] = useState(0)
  const [hasPicture, setHasPicture] = useState(false)
  const [phase, setPhase] = useState<StreamPhase>('connecting')
  const [muted, setMuted] = useState(true)
  const [startedAt, setStartedAt] = useState(() => Date.now())
  const playerRef = useRef<VideoRtcElement | null>(null)
  const ringVideoRef = useRef<HTMLVideoElement | null>(null)
  const statusRef = useLatest(status)
  // `failed` only counts once the status has moved during this attempt: the
  // value present at the start may be left over from an earlier failure.
  const statusAtStart = useRef(status)
  const statusMoved = useRef(false)
  const ring = mode === 'webrtc' && source === 'ring'

  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
  const wsUrl = `${proto}//${location.host}/ws/video?src=${encodeURIComponent(streamName)}`

  // Gave up without ever showing a picture. The player is unmounted in this
  // state: video-rtc reconnects every 15 s for as long as it is in the page,
  // so a card left on "The camera did not respond" kept asking the backend to
  // wake the doorbell, indefinitely, with nothing on screen to show for it.
  const gaveUp = phase === 'failed' && !hasPicture

  // Every new connection starts without a picture. Reset after the commit
  // that starts it, as before: the effects below rely on running in that order.
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- resets with each new connection; deriving it in render would move the reset relative to the player's own effects
    setHasPicture(false)
    setPhase('connecting')
    setStartedAt(Date.now())
    setRingStage(0)
    statusAtStart.current = statusRef.current
    statusMoved.current = false
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- mode, attempt and source mark a new connection, which is what this resets for
  }, [streamName, mode, attempt, source, statusRef])

  // Never without video: anything that goes wrong with the Ring source
  // switches this view to ring-mqtt, and talking to its separate connection.
  const fallBack = useCallback(
    (reason: string) => {
      console.warn(`Live view of ${label}: go2rtc's Ring source failed (${reason}); using ring-mqtt.`)
      ringFailedAt.set(streamName, Date.now())
      setSource('mqtt')
    },
    [label, streamName],
  )

  // The ring-source connection. Its own player, not video-rtc: see lib/ringLive.ts.
  useEffect((): EffectCleanup => {
    const video = ringVideoRef.current
    if (!ring || !video) return undefined
    const live = new RingLive(streamName, video, {
      onStage: stage => setRingStage(s => (stage > s ? stage : s)),
      onFail: fallBack,
    })
    onTalkLink?.(live)
    return () => {
      onTalkLink?.(null)
      live.close()
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- a retry (attempt) mounts a new <video> and needs a new connection
  }, [ring, streamName, attempt, fallBack, onTalkLink])

  // Ring says the stream could not be started: say so now, rather than leave
  // the viewer waiting out the rest of the 75 seconds. (ring-mqtt's state;
  // it says nothing about go2rtc's own Ring session.)
  useEffect(() => {
    if (ring) return
    if (status !== statusAtStart.current) statusMoved.current = true
    if (status === 'failed' && statusMoved.current && !hasPicture) setPhase('failed')
  }, [status, hasPicture, ring])

  // The waiting timers only run until the first frame; a stream that is
  // playing must not be declared failed 75 s in.
  useEffect((): EffectCleanup => {
    if (hasPicture) return undefined
    const hint = setTimeout(() => setPhase(p => (p === 'connecting' ? 'waking' : p)), WAKING_HINT_AFTER_MS)
    const giveUp = ring
      ? setTimeout(
          () => fallBack(ringStage === 2 ? 'no picture after Ring answered' : 'Ring did not answer in time'),
          ringStage === 2 ? RING_PICTURE_AFTER_ANSWER_MS : RING_ANSWER_WITHIN_MS,
        )
      : setTimeout(() => setPhase('failed'), GIVE_UP_AFTER_MS)
    return () => {
      clearTimeout(hint)
      clearTimeout(giveUp)
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- a new connection (stream, mode, attempt) restarts the waiting timers
  }, [streamName, mode, attempt, hasPicture, ring, ringStage, fallBack])

  // `src` must be assigned as a *property*, not a JSX attribute. VideoRTC starts
  // the connection from its `set src()` accessor and defines no
  // attributeChangedCallback, while React 18 writes unknown custom-element props
  // as attributes — so the setter never ran, wsURL stayed undefined, and
  // onconnect() returned early every time, leaving the player permanently black.
  useEffect((): EffectCleanup => {
    const el = playerRef.current
    if (!el || ring) return undefined
    el.src = wsUrl
    return () => {
      // VideoRTC keeps its socket and peer connection for another 5 s after it
      // leaves the DOM (DISCONNECT_TIMEOUT, meant for elements that are being
      // moved). Here it is never coming back, and those 5 s overlapped with
      // whatever replaced it: the MJPEG fallback, or the retry's connection.
      try {
        el.ondisconnect?.()
      } catch {
        /* never connected — nothing to close */
      }
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- these decide whether (and which) <video-rtc> is mounted in playerRef
  }, [wsUrl, rtcReady, mode, attempt, gaveUp, ring])

  // The live picture is the authority on the camera's shape ('resize' also
  // fires when a camera switches resolution mid-stream) and ends the waiting
  // state. video-rtc keeps one <video> whether it plays WebRTC or MSE; the
  // ring-source player is a plain <video>.
  useEffect((): EffectCleanup => {
    const video = playingVideo(ring, ringVideoRef, playerRef)
    if (!video) return undefined
    // video-rtc turns the browser's own controls on. They covered the Talk
    // button and offered play/pause and a seek bar that mean nothing for a
    // live feed; sound has its own button below. Re-applied on every load in
    // case the player resets them when it reconnects.
    const noControls = () => {
      video.controls = false
    }
    noControls()
    video.playsInline = true
    const update = () => reportAspect(streamName, video.videoWidth, video.videoHeight)
    const picture = () => {
      if (video.videoWidth > 0) setHasPicture(true)
    }
    const sound = () => setMuted(video.muted)
    update()
    picture()
    sound()
    video.addEventListener('resize', update)
    video.addEventListener('loadedmetadata', update)
    video.addEventListener('loadedmetadata', noControls)
    video.addEventListener('playing', picture)
    video.addEventListener('loadeddata', picture)
    video.addEventListener('volumechange', sound)
    return () => {
      video.removeEventListener('resize', update)
      video.removeEventListener('loadedmetadata', update)
      video.removeEventListener('loadedmetadata', noControls)
      video.removeEventListener('playing', picture)
      video.removeEventListener('loadeddata', picture)
      video.removeEventListener('volumechange', sound)
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- these decide which player element (and so which <video>) is mounted
  }, [streamName, rtcReady, mode, attempt, gaveUp, ring])

  const toggleSound = () => {
    const video = playingVideo(ring, ringVideoRef, playerRef)
    if (!video) return
    video.muted = !video.muted
    // Unmuting is a user gesture, which is what lets a muted autoplay start
    // its sound; resume in case the browser paused it on the way.
    if (!video.muted)
      video.play().catch(() => {
        /* still playing muted */
      })
  }

  const markPicture = useCallback(() => setHasPicture(true), [])

  useEffect(() => {
    onPictureChange?.(hasPicture)
  }, [hasPicture, onPictureChange])

  const waiting = !hasPicture && (
    <StreamStatus
      phase={phase}
      status={status}
      startedAt={startedAt}
      snapshotUrl={snapshotUrl}
      // ring-mqtt's stream state says nothing about go2rtc's Ring session;
      // there the backend's "dialing" message and Ring's answer mark the stages.
      stage={ring ? ringStage : undefined}
      onRetry={() => setAttempt(n => n + 1)}
    />
  )

  const soundButton = hasPicture && (
    <button
      type="button"
      className="absolute bottom-[var(--ctl-b,0.75rem)] left-3 z-10 flex h-11 w-11 items-center justify-center rounded-full bg-black/55 text-white/90 ring-1 ring-white/10 transition-colors hover:bg-black/70 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      aria-label={muted ? `Turn sound on: ${label}` : `Turn sound off: ${label}`}
      aria-pressed={!muted}
      title={muted ? 'Sound on' : 'Sound off'}
      onClick={toggleSound}
    >
      {muted ? <VolumeX className="h-4 w-4" /> : <Volume2 className="h-4 w-4" />}
    </button>
  )

  if (gaveUp) {
    return <div className="relative w-full h-full">{waiting}</div>
  }

  if (ring) {
    return (
      <div className="relative w-full h-full" data-live-source="ring">
        {/* oxlint-disable-next-line jsx-a11y/media-has-caption -- a live camera feed has no captions to offer */}
        <video
          key={attempt}
          ref={ringVideoRef}
          aria-label={`Live video: ${label}`}
          playsInline
          autoPlay
          style={{ width: '100%', height: '100%', display: 'block' }}
        />
        {waiting}
        {soundButton}
        <TransportSwitch
          label="MJPEG"
          title="Switch to the MJPEG fallback"
          onClick={() => setMode('mjpeg')}
        />
      </div>
    )
  }

  // Exactly one transport is ever mounted: WebRTC, or — when the player script
  // could not be loaded, or on request — MJPEG. While the script is still
  // loading neither is, so the fallback cannot start "just in case".
  if (mode === 'webrtc' && rtcReady) {
    return (
      <div className="relative w-full h-full" data-live-source="ring-mqtt">
        <video-rtc
          key={attempt}
          ref={playerRef}
          aria-label={`Live video: ${label}`}
          style={{ width: '100%', height: '100%', display: 'block' }}
        />
        {waiting}
        {soundButton}
        <TransportSwitch
          label="MJPEG"
          title="Switch to the MJPEG fallback"
          onClick={() => setMode('mjpeg')}
        />
      </div>
    )
  }

  if (mode === 'webrtc' && rtcState === 'loading') {
    return (
      <output className="w-full h-full flex items-center justify-center" aria-label="Loading player">
        <Loader2 className="h-6 w-6 animate-spin text-white/40" />
      </output>
    )
  }

  return (
    <div className="relative w-full h-full">
      <MjpegStream key={attempt} streamName={streamName} label={label} onPicture={markPicture} />
      {waiting}
      {/* Only offered when the user chose MJPEG; if the player script failed
          to load there is nothing to switch back to. */}
      {(rtcReady || source === 'ring') && (
        <TransportSwitch label="WebRTC" title="Switch back to WebRTC" onClick={() => setMode('webrtc')} />
      )}
    </div>
  )
}

function TransportSwitch({ label, title, onClick }: { label: string; title: string; onClick: () => void }) {
  return (
    <button
      type="button"
      // Bottom right: top right holds Stop and the expand button, bottom left
      // the sound button, and the Talk button sits in the middle.
      className="absolute bottom-[var(--ctl-b,0.75rem)] right-3 z-10 rounded-full bg-black/55 px-2.5 py-1 text-[11px] after:absolute after:-inset-x-1 after:-inset-y-[10px] after:content-[''] font-medium text-white/75 ring-1 ring-white/10 transition-colors hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      title={title}
      aria-label={title}
      onClick={onClick}
    >
      {label}
    </button>
  )
}
