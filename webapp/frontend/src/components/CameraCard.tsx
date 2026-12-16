import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { Battery, BatteryFull, BatteryLow, BatteryMedium, Loader2, Maximize2, Play, Square, VideoOff, Volume2, VolumeX, Wifi, WifiLow, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import TalkButton from '@/components/TalkButton'
import { useBackToClose } from '@/hooks/useBackToClose'
import { useModal } from '@/hooks/useModal'
import { useVideoRtc } from '@/hooks/useVideoRtc'
import { RingLive, type LiveMic } from '@/lib/ringLive'
import { reportAspect, useAspect } from '@/lib/aspect'
import { formatAbsoluteTime, formatRelativeTime, useDocumentVisible, useNow } from '@/lib/time'
import type { Camera, DeviceState, RingEvent, SnapshotInfo, StreamStatus as RingStreamStatus } from '@/types'

// Tell TypeScript about the go2rtc custom element
declare global {
  namespace JSX {
    interface IntrinsicElements {
      'video-rtc': React.DetailedHTMLProps<
        React.HTMLAttributes<HTMLElement> & { src?: string },
        HTMLElement
      >
    }
  }
}

/** The parts of go2rtc's VideoRTC element this file touches. */
type VideoRtcElement = HTMLElement & { src?: string; ondisconnect?: () => void }

interface Props {
  camera: Camera
  deviceState?: DeviceState
  /** Latest snapshot announced over the events socket, if any. */
  snapshot?: SnapshotInfo
  /** ring-mqtt's state of this camera's stream, if the backend reports it. */
  streamStatus?: RingStreamStatus
  /**
   * Changes (to a new non-zero value) when the user asked for this camera's
   * large live view from elsewhere — tapping a doorbell notification.
   */
  expandRequest?: number
  /** This camera's most recent event, for the "Rang 4 min ago" line. */
  lastEvent?: RingEvent
}

// Until the first frame: a spinner, then a hint once it is clearly taking a
// while, then a way out. Battery doorbells can need 25 s or more to wake, and
// the backend waits up to STREAM_WAKE_TIMEOUT (60 s) for them — a silent black
// box for that long looked broken.
const WAKING_HINT_AFTER_MS = 3_000
const GIVE_UP_AFTER_MS = 75_000

// A live view keeps a battery doorbell awake for as long as it runs, and every
// viewer is one more stream the Pi has to serve. Nobody watches a hidden tab,
// and a visible one is asked now and then whether anyone is still there.
const HIDDEN_STOP_AFTER_MS = 30_000
const STILL_WATCHING_AFTER_MS = 5 * 60_000
const STILL_WATCHING_GRACE_MS = 60_000

type StreamPhase = 'connecting' | 'waking' | 'failed'

// go2rtc's Ring source: how long the live view may take before it falls back
// to ring-mqtt. Ring answers once the camera is awake (a battery doorbell can
// take 20 s or more); after that the picture should follow within seconds.
const RING_ANSWER_WITHIN_MS = 35_000
const RING_PICTURE_AFTER_ANSWER_MS = 12_000
// A camera whose ring-source view just failed is played from ring-mqtt for a
// while, rather than making every reopen wait for the same failure again.
const RING_RETRY_AFTER_MS = 10 * 60_000
const ringFailedAt = new Map<string, number>()

function ringRecentlyFailed(stream: string): boolean {
  const at = ringFailedAt.get(stream)
  return at !== undefined && Date.now() - at < RING_RETRY_AFTER_MS
}

function VideoPlayer({ streamName, label, status, snapshotUrl, onPictureChange, ringSource = false, onTalkLink }: {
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
  const [source, setSource] = useState<'ring' | 'mqtt'>(
    () => (ringSource && !ringRecentlyFailed(streamName) ? 'ring' : 'mqtt'))
  const [ringStage, setRingStage] = useState<0 | 1 | 2>(0)
  const [attempt, setAttempt] = useState(0)
  const [hasPicture, setHasPicture] = useState(false)
  const [phase, setPhase] = useState<StreamPhase>('connecting')
  const [muted, setMuted] = useState(true)
  const [startedAt, setStartedAt] = useState(() => Date.now())
  const playerRef = useRef<VideoRtcElement | null>(null)
  const ringVideoRef = useRef<HTMLVideoElement | null>(null)
  const statusRef = useRef(status)
  statusRef.current = status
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

  // Every new connection starts without a picture.
  useEffect(() => {
    setHasPicture(false)
    setPhase('connecting')
    setStartedAt(Date.now())
    setRingStage(0)
    statusAtStart.current = statusRef.current
    statusMoved.current = false
  }, [streamName, mode, attempt, source])

  // Never without video: anything that goes wrong with the Ring source
  // switches this view to ring-mqtt, and talking to its separate connection.
  const fallBack = useCallback((reason: string) => {
    console.warn(`Live view of ${label}: go2rtc's Ring source failed (${reason}); using ring-mqtt.`)
    ringFailedAt.set(streamName, Date.now())
    setSource('mqtt')
  }, [label, streamName])

  // The ring-source connection. Its own player, not video-rtc: see lib/ringLive.ts.
  useEffect(() => {
    const video = ringVideoRef.current
    if (!ring || !video) return
    const live = new RingLive(streamName, video, {
      onStage: stage => setRingStage(s => (stage > s ? stage : s)),
      onFail: fallBack,
    })
    onTalkLink?.(live)
    return () => {
      onTalkLink?.(null)
      live.close()
    }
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
  useEffect(() => {
    if (hasPicture) return
    const hint = setTimeout(() => setPhase(p => (p === 'connecting' ? 'waking' : p)),
      WAKING_HINT_AFTER_MS)
    const giveUp = ring
      ? setTimeout(() => fallBack(ringStage === 2 ? 'no picture after Ring answered' : 'Ring did not answer in time'),
        ringStage === 2 ? RING_PICTURE_AFTER_ANSWER_MS : RING_ANSWER_WITHIN_MS)
      : setTimeout(() => setPhase('failed'), GIVE_UP_AFTER_MS)
    return () => { clearTimeout(hint); clearTimeout(giveUp) }
  }, [streamName, mode, attempt, hasPicture, ring, ringStage, fallBack])

  // `src` must be assigned as a *property*, not a JSX attribute. VideoRTC starts
  // the connection from its `set src()` accessor and defines no
  // attributeChangedCallback, while React 18 writes unknown custom-element props
  // as attributes — so the setter never ran, wsURL stayed undefined, and
  // onconnect() returned early every time, leaving the player permanently black.
  useEffect(() => {
    const el = playerRef.current
    if (!el || ring) return
    el.src = wsUrl
    return () => {
      // VideoRTC keeps its socket and peer connection for another 5 s after it
      // leaves the DOM (DISCONNECT_TIMEOUT, meant for elements that are being
      // moved). Here it is never coming back, and those 5 s overlapped with
      // whatever replaced it: the MJPEG fallback, or the retry's connection.
      try { el.ondisconnect?.() } catch { /* never connected — nothing to close */ }
    }
  }, [wsUrl, rtcReady, mode, attempt, gaveUp, ring])

  // The live picture is the authority on the camera's shape ('resize' also
  // fires when a camera switches resolution mid-stream) and ends the waiting
  // state. video-rtc keeps one <video> whether it plays WebRTC or MSE; the
  // ring-source player is a plain <video>.
  useEffect(() => {
    const video = ring ? ringVideoRef.current : playerRef.current?.querySelector('video')
    if (!video) return
    // video-rtc turns the browser's own controls on. They covered the Talk
    // button and offered play/pause and a seek bar that mean nothing for a
    // live feed; sound has its own button below. Re-applied on every load in
    // case the player resets them when it reconnects.
    const noControls = () => { video.controls = false }
    noControls()
    video.playsInline = true
    const update = () => reportAspect(streamName, video.videoWidth, video.videoHeight)
    const picture = () => { if (video.videoWidth > 0) setHasPicture(true) }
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
  }, [streamName, rtcReady, mode, attempt, gaveUp, ring])

  const toggleSound = () => {
    const video = ring ? ringVideoRef.current : playerRef.current?.querySelector('video')
    if (!video) return
    video.muted = !video.muted
    // Unmuting is a user gesture, which is what lets a muted autoplay start
    // its sound; resume in case the browser paused it on the way.
    if (!video.muted) video.play().catch(() => { /* still playing muted */ })
  }

  const markPicture = useCallback(() => setHasPicture(true), [])

  useEffect(() => { onPictureChange?.(hasPicture) }, [hasPicture, onPictureChange])

  const waiting = !hasPicture && (
    <StreamStatus phase={phase} status={status} startedAt={startedAt} snapshotUrl={snapshotUrl}
      // ring-mqtt's stream state says nothing about go2rtc's Ring session;
      // there the backend's "dialing" message and Ring's answer mark the stages.
      stage={ring ? ringStage : undefined}
      onRetry={() => setAttempt(n => n + 1)} />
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
        <TransportSwitch label="MJPEG" title="Switch to the MJPEG fallback"
          onClick={() => setMode('mjpeg')} />
      </div>
    )
  }

  // Exactly one transport is ever mounted: WebRTC, or — when the player script
  // could not be loaded, or on request — MJPEG. While the script is still
  // loading neither is, so the fallback cannot start "just in case".
  if (mode === 'webrtc' && rtcReady) {
    return (
      <div className="relative w-full h-full" data-live-source="ring-mqtt">
        {/* eslint-disable-next-line @typescript-eslint/ban-ts-comment */}
        {/* @ts-ignore */}
        <video-rtc
          key={attempt}
          ref={playerRef}
          aria-label={`Live video: ${label}`}
          style={{ width: '100%', height: '100%', display: 'block' }}
        />
        {waiting}
        {soundButton}
        <TransportSwitch label="MJPEG" title="Switch to the MJPEG fallback"
          onClick={() => setMode('mjpeg')} />
      </div>
    )
  }

  if (mode === 'webrtc' && rtcState === 'loading') {
    return (
      <div className="w-full h-full flex items-center justify-center" role="status" aria-label="Loading player">
        <Loader2 className="h-6 w-6 animate-spin text-white/40" />
      </div>
    )
  }

  return (
    <div className="relative w-full h-full">
      <MjpegStream key={attempt} streamName={streamName} label={label} onPicture={markPicture} />
      {waiting}
      {/* Only offered when the user chose MJPEG; if the player script failed
          to load there is nothing to switch back to. */}
      {(rtcReady || source === 'ring') && (
        <TransportSwitch label="WebRTC" title="Switch back to WebRTC"
          onClick={() => setMode('webrtc')} />
      )}
    </div>
  )
}

function TransportSwitch({ label, title, onClick }: {
  label: string; title: string; onClick: () => void
}) {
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

// What is known about the wait, in order. The first is ours (the request has
// gone out, Ring has not reacted yet); the other two are ring-mqtt's states.
const STAGES = ['Contacting Ring…', 'Camera waking up…', 'Connecting video…']

/** Seconds since `since`, ticking. Its own component: one text node per second. */
function Elapsed({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    setNow(Date.now())
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [since])
  // Hidden from screen readers — a live region that changes every second is noise.
  return <span aria-hidden className="tabular-nums">{Math.max(0, Math.round((now - since) / 1000))} s</span>
}

function StreamStatus({ phase, status, stage: given, startedAt, snapshotUrl, onRetry }: {
  phase: StreamPhase
  status?: RingStreamStatus
  /** The stage, when it is known otherwise than from ring-mqtt's state. */
  stage?: 0 | 1 | 2
  startedAt: number
  snapshotUrl?: string | null
  onRetry: () => void
}) {
  // With a backend that reports no status, fall back on time: a few seconds
  // in, the camera waking up is the only thing left to be waiting for.
  const stage = given !== undefined ? given
    : status === 'active' ? 2
    : status === 'activating' ? 1
    : status === undefined && phase === 'waking' ? 1
    : 0
  return (
    <div
      role="status"
      // Opaque, with the last snapshot on it: sixteen seconds pass more easily
      // looking at the front door than at a black box, and it hides the empty
      // player's controls until there is something to control.
      className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center bg-black px-4 text-center text-white"
    >
      {snapshotUrl && (
        <img src={snapshotUrl} alt="" decoding="async"
          className="absolute inset-0 h-full w-full object-cover opacity-45" />
      )}
      <div aria-hidden className="absolute inset-0 bg-gradient-to-t from-black/70 via-black/10 to-black/40" />
      {/* Compact: on a phone the card's picture is only ~200 px tall, and the
          Stop and expand buttons share it. */}
      <div className="relative flex w-full max-w-[16rem] flex-col items-center gap-2 rounded-2xl bg-black/55 px-4 py-3 ring-1 ring-white/10 animate-fade-in">
        {phase === 'failed' ? (
          <>
            <span className="flex h-10 w-10 items-center justify-center rounded-full bg-white/10">
              <VideoOff className="h-5 w-5 text-white/80" />
            </span>
            <p className="text-sm font-medium leading-snug">
              {status === 'failed' ? 'Ring could not start the stream.' : 'The camera did not respond.'}
            </p>
            <Button size="sm" className="pointer-events-auto h-11 rounded-full px-4" onClick={onRetry}>
              Try again
            </Button>
          </>
        ) : (
          <>
            <p className="flex items-center gap-2 text-sm font-medium">
              <Loader2 className="h-4 w-4 shrink-0 animate-spin text-white/80" />
              {STAGES[stage]} <span className="text-white/60"><Elapsed since={startedAt} /></span>
            </p>
            <div className="flex w-full gap-1.5" aria-hidden>
              {STAGES.map((name, i) => (
                <span key={name}
                  className={`h-1 flex-1 rounded-full ${
                    i < stage ? 'bg-primary' : i === stage ? 'bg-primary animate-breathe' : 'bg-white/20'
                  }`} />
              ))}
            </div>
            {phase === 'waking' && stage < 2 && (
              <p className="text-[11px] leading-snug text-white/65">Battery cameras can take up to 30 s.</p>
            )}
          </>
        )}
      </div>
    </div>
  )
}

// A 1×1 transparent GIF, used to abort the MJPEG request on unmount.
const BLANK_IMAGE = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='

/**
 * Chrome keeps a multipart/x-mixed-replace image downloading after the <img>
 * leaves the DOM. Each one is an ffmpeg process in the backend holding the Ring
 * livestream open — so "Stop" left the doorbell streaming (and draining its
 * battery). Pointing src elsewhere before unmount aborts the request.
 */
function MjpegStream({ streamName, label, onPicture }: {
  streamName: string
  label: string
  onPicture: () => void
}) {
  const imgRef = useRef<HTMLImageElement | null>(null)

  useEffect(() => {
    const img = imgRef.current
    return () => { if (img) img.src = BLANK_IMAGE }
  }, [streamName])

  // 'load' is not reliably fired for the first part of a multipart stream, so
  // also watch for the first decoded frame giving the image a size.
  useEffect(() => {
    const timer = setInterval(() => {
      const img = imgRef.current
      if (img && img.naturalWidth > 0) {
        clearInterval(timer)
        reportAspect(streamName, img.naturalWidth, img.naturalHeight)
        onPicture()
      }
    }, 500)
    return () => clearInterval(timer)
  }, [streamName, onPicture])

  return (
    <img
      ref={imgRef}
      src={`/stream/${encodeURIComponent(streamName)}`}
      onLoad={onPicture}
      // contain, not cover: the box already has the camera's shape, and until
      // that shape is known cropping would hide part of the picture.
      className="w-full h-full object-contain"
      alt={`Live video: ${label}`}
    />
  )
}

const TONE = {
  good: 'text-success',
  fair: 'text-warning',
  poor: 'text-destructive',
} as const

function Chip({ icon: Icon, tone, title, children }: {
  icon: typeof Battery
  tone: keyof typeof TONE
  title: string
  children: React.ReactNode
}) {
  return (
    <span title={title}
      className="inline-flex h-7 items-center gap-1.5 rounded-full bg-muted px-2.5 text-xs font-medium tabular-nums text-foreground">
      <Icon className={`h-3.5 w-3.5 ${TONE[tone]}`} aria-hidden />
      {children}
    </span>
  )
}

function BatteryIndicator({ level }: { level: number }) {
  const tone = level <= 20 ? 'poor' : level <= 40 ? 'fair' : 'good'
  const icon = level <= 20 ? BatteryLow : level <= 60 ? BatteryMedium : BatteryFull
  return (
    <Chip icon={icon} tone={tone} title={`Battery ${level}%`}>
      <span className="sr-only">Battery </span>{level}%
    </Chip>
  )
}

function WifiIndicator({ signal }: { signal: number }) {
  const tone = signal >= -60 ? 'good' : signal >= -75 ? 'fair' : 'poor'
  const label = tone === 'good' ? 'Strong' : tone === 'fair' ? 'Fair' : 'Weak'
  return (
    <Chip icon={tone === 'good' ? Wifi : WifiLow} tone={tone} title={`Wi-Fi signal ${signal} dBm`}>
      <span className="sr-only">Wi-Fi </span>{label}
    </Chip>
  )
}

/** Its own component so the 30 s clock re-renders this label, not the card. */
function SnapshotAge({ takenAt }: { takenAt: number }) {
  const now = useNow()
  return (
    <span
      className="absolute bottom-3 left-3 rounded-full bg-black/55 px-2.5 py-1 text-[11px] font-medium text-white/90 ring-1 ring-white/10"
      title={formatAbsoluteTime(takenAt)}
    >
      Snapshot · {formatRelativeTime(takenAt, now)}
    </span>
  )
}

const ACTIVITY_VERB: Record<string, string> = {
  ding: 'Doorbell rang',
  person: 'Person seen',
  motion: 'Motion',
}

/** "Doorbell rang 4 min ago" — ticks with the shared clock. */
function LastActivity({ event }: { event?: RingEvent }) {
  const now = useNow()
  if (!event) return <p className="mt-0.5 text-[13px] text-muted-foreground">No activity yet</p>
  const kind = event.kind === 'ding' ? 'ding' : event.person_detected ? 'person' : 'motion'
  return (
    <p className="mt-0.5 truncate text-[13px] text-muted-foreground" title={formatAbsoluteTime(event.timestamp)}>
      {ACTIVITY_VERB[kind]} {formatRelativeTime(event.timestamp, now)}
    </p>
  )
}

function CameraCard({ camera, deviceState, snapshot, streamStatus, expandRequest = 0, lastEvent }: Props) {
  const [active, setActive] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [stillWatching, setStillWatching] = useState(false)
  // Restarts the "still watching?" countdown when the viewer answers yes.
  const [watchSession, setWatchSession] = useState(0)
  // Why the stream ended, when the card ended it rather than the user.
  const [notice, setNotice] = useState<string | null>(null)
  const [failedSnapshot, setFailedSnapshot] = useState<string | null>(null)
  const startedByExpand = useRef(false)
  // "Live" is only claimed once there is a picture, not during the wait for one.
  const [hasPicture, setHasPicture] = useState(false)
  // The ring-source live view's connection, which Talk adds the microphone to.
  const [talkLink, setTalkLink] = useState<LiveMic | null>(null)
  const dialogRef = useRef<HTMLDivElement | null>(null)
  const cardRef = useRef<HTMLElement | null>(null)
  const expandButtonRef = useRef<HTMLButtonElement | null>(null)
  const aspect = useAspect(camera.stream)
  const visible = useDocumentVisible()

  // A snapshot that arrives while the tab is hidden is fetched when the tab is
  // looked at again, not on arrival — only the newest one matters by then.
  const [shown, setShown] = useState(snapshot)
  useEffect(() => { if (visible) setShown(snapshot) }, [visible, snapshot])

  // Only request a snapshot the backend actually has cached. Requesting one
  // unconditionally makes every card without a snapshot log a 404 (PR #1).
  // A snapshot message is itself proof that one exists now, whatever
  // /api/cameras said when the page loaded.
  const version = shown?.version ?? camera.snapshot_version
  const candidateUrl = camera.device_id && (camera.has_snapshot || shown)
    ? `/api/snapshot/${encodeURIComponent(camera.device_id)}${version != null ? `?v=${version}` : ''}`
    : null
  // Remembered per URL, so one failed load does not also hide the next snapshot.
  const snapshotUrl = candidateUrl !== failedSnapshot ? candidateUrl : null

  // Battery level is only reported by battery-powered devices. With no state
  // at all, assume battery: asking once too often costs a tap, not a charge.
  const batteryPowered = !deviceState || deviceState.battery_level != null

  const start = useCallback(() => {
    setNotice(null)
    setActive(true)
  }, [])

  const stop = useCallback((reason?: string) => {
    setActive(false)
    setHasPicture(false)
    setExpanded(false)
    setStillWatching(false)
    setNotice(reason ?? null)
  }, [])

  // Expanding does not start a second player. It used to: the dialog mounted
  // its own <VideoPlayer> for a stream the card behind it was already playing,
  // so the Pi served two connections for one viewer. Now the card's own video
  // area is restyled into the dialog — same element, same connection, and no
  // reconnect when going in or out.
  const expand = () => {
    startedByExpand.current = !active
    if (!active) start()
    setExpanded(true)
  }

  // A tap on a doorbell notification. Compared against the value seen at
  // mount, so a card that mounts later does not act on an old request.
  const handledRequest = useRef(expandRequest)
  useEffect(() => {
    if (expandRequest === handledRequest.current) return
    handledRequest.current = expandRequest
    if (expandRequest && !expanded) expand()
  })
  const collapse = useCallback(() => {
    // Opened straight into the large view: closing it ends the stream, as it
    // always has. A card that was already live carries on in the grid.
    if (startedByExpand.current) stop()
    else setExpanded(false)
  }, [stop])

  useModal(dialogRef, expanded, collapse)
  // The phone's Back closes the large view rather than leaving the app.
  useBackToClose(expanded, collapse)

  // The page behind the large view must not scroll under a finger.
  useEffect(() => {
    if (!expanded) return
    const root = document.documentElement
    const previous = root.style.overflow
    root.style.overflow = 'hidden'
    return () => { root.style.overflow = previous }
  }, [expanded])

  // The expand button is not rendered while expanded, so useModal has nothing
  // to hand the focus back to; without this it fell to <body> on close.
  const wasExpanded = useRef(false)
  useEffect(() => {
    if (wasExpanded.current && !expanded) expandButtonRef.current?.focus({ preventScroll: true })
    wasExpanded.current = expanded
  }, [expanded])

  // Hidden tab: stop. video-rtc pauses itself after 5 s hidden but reconnects
  // — and wakes the camera — the moment the tab is shown again; the MJPEG
  // fallback never stops by itself at all. After half a minute the stream is
  // ended for real and has to be started again on purpose.
  useEffect(() => {
    if (!active) return
    let hiddenAt = document.hidden ? Date.now() : 0
    let timer: ReturnType<typeof setTimeout> | undefined
    // Picture-in-Picture hides the tab while the stream is still being watched.
    const inPip = () => {
      const pip = document.pictureInPictureElement
      return !!pip && !!cardRef.current?.contains(pip)
    }
    const halt = () => {
      if (inPip()) return   // re-armed when the PiP window closes
      stop('Stream stopped while this tab was in the background.')
    }
    const arm = () => { timer = setTimeout(halt, HIDDEN_STOP_AFTER_MS) }
    const onVisibility = () => {
      clearTimeout(timer)
      if (document.hidden) {
        hiddenAt = Date.now()
        arm()
      } else {
        // Background timers are throttled, sometimes frozen: check the clock too.
        if (hiddenAt && Date.now() - hiddenAt >= HIDDEN_STOP_AFTER_MS && !inPip()) halt()
        hiddenAt = 0
      }
    }
    // PiP closed while the tab is still in the background: the viewer has
    // stopped watching now, so the countdown starts from here.
    const onLeavePip = () => {
      if (!document.hidden) return
      clearTimeout(timer)
      hiddenAt = Date.now()
      arm()
    }
    const onPageHide = () => stop()
    const card = cardRef.current
    if (hiddenAt) arm()
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', onPageHide)
    // Fired on the <video>; listened for in the capture phase so it is seen
    // whether or not the event bubbles in this browser.
    card?.addEventListener('leavepictureinpicture', onLeavePip, true)
    return () => {
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('pagehide', onPageHide)
      card?.removeEventListener('leavepictureinpicture', onLeavePip, true)
    }
  }, [active, stop])

  // Visible tab, battery camera: ask after a while, stop if nobody answers.
  // Mains-powered cameras are left alone — a wall tablet showing the front
  // door all day is a fair use of one.
  useEffect(() => {
    if (!active || !batteryPowered) return
    const ask = setTimeout(() => setStillWatching(true), STILL_WATCHING_AFTER_MS)
    return () => clearTimeout(ask)
  }, [active, batteryPowered, watchSession])

  useEffect(() => {
    if (!stillWatching) return
    const timeout = setTimeout(
      () => stop('Stream stopped to save the camera battery.'),
      STILL_WATCHING_GRACE_MS)
    return () => clearTimeout(timeout)
  }, [stillWatching, stop])

  // The stream is already running on the Ring side — a recording after motion
  // or a ring, another viewer, or the backend keeping it warm for a moment
  // after "Stop". Starting now skips the wake-up, and that is worth saying.
  const liveNow = streamStatus === 'active'
  const startLabel = liveNow
    ? <><span className="mr-1.5 inline-block h-2 w-2 rounded-full bg-red-500 align-[1px] animate-breathe" />Live now · starts instantly</>
    : 'Watch live'

  const keepWatching = () => {
    setStillWatching(false)
    setWatchSession(n => n + 1)
  }

  const liveBadge = (
    <span className="pointer-events-none flex items-center gap-1.5 rounded-full bg-red-600 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider text-white shadow">
      <span className="h-1.5 w-1.5 rounded-full bg-white animate-breathe" />Live
    </span>
  )

  return (
    <article ref={cardRef}
      className="group relative w-full overflow-hidden rounded-2xl border border-border bg-card shadow-card">
      {/* These two wrappers are always rendered so the player keeps its place
          in the tree; expanded, they become the backdrop and the dialog. No
          transform or filter may sit on them or above them: either would make
          the `fixed` dialog position against the card instead of the screen. */}
      <div
        className={expanded
          ? 'fixed inset-0 z-50 flex bg-black animate-fade-in roomy:items-center roomy:justify-center roomy:bg-black/85 roomy:p-6'
          : undefined}
        onClick={expanded ? collapse : undefined}
      >
        <div
          ref={dialogRef}
          role={expanded ? 'dialog' : undefined}
          aria-modal={expanded ? true : undefined}
          aria-label={expanded ? `${camera.name} live view` : undefined}
          tabIndex={expanded ? -1 : undefined}
          className={expanded
            // Full screen on a phone (either orientation); a framed dialog
            // where there is room around it. --avail-h is the height the
            // picture may use, so a portrait feed never overflows. --ctl-b lifts
            // the controls on the picture clear of the home indicator where the
            // picture reaches the bottom of the screen (a phone in landscape).
            ? `relative flex h-full w-full flex-col bg-black text-white focus:outline-none
               [--avail-h:calc(100dvh_-_3.5rem_-_var(--safe-top)_-_var(--safe-bottom))]
               short:[--avail-h:100dvh]
               short:[--ctl-b:max(0.75rem,var(--safe-bottom))]
               roomy:h-auto roomy:max-w-6xl roomy:overflow-hidden roomy:rounded-2xl roomy:shadow-pop roomy:ring-1 roomy:ring-white/10 roomy:[--avail-h:calc(100dvh_-_9rem)]`
            : undefined}
          onClick={expanded ? e => e.stopPropagation() : undefined}
        >
          {expanded && (
            // Over the picture in landscape on a phone, above it otherwise.
            <div className="z-10 flex shrink-0 items-center gap-2 pb-2 pl-[max(0.75rem,var(--safe-left))] pr-[max(0.75rem,var(--safe-right))] pt-[max(0.5rem,var(--safe-top))]
              short:absolute short:inset-x-0 short:top-0 short:bg-gradient-to-b short:from-black/70 short:to-transparent
              roomy:pt-2">
              <span className="min-w-0 truncate pl-1 text-[15px] font-semibold">{camera.name}</span>
              {active && hasPicture && liveBadge}
              <span className="flex-1" />
              {active && (
                <Button size="sm" variant="glass" className="h-11 rounded-full px-4" onClick={() => stop()}>
                  <Square className="h-3.5 w-3.5 fill-current" /> Stop
                </Button>
              )}
              <Button size="icon" variant="glass" className="h-11 w-11 rounded-full" data-autofocus
                aria-label="Close large view" title="Close" onClick={collapse}>
                <X className="h-5 w-5" />
              </Button>
            </div>
          )}

          {/* Video area */}
          <div className={expanded ? 'flex min-h-0 flex-1 items-center justify-center pb-[var(--safe-bottom)] roomy:pb-0' : undefined}>
          <div
            className={`relative overflow-hidden bg-black ${expanded
              ? 'mx-auto w-[min(100%,calc(var(--avail-h)_*_var(--aspect)))] max-w-full' : ''}`}
            style={{ aspectRatio: aspect, ['--aspect' as string]: aspect }}
          >
            {active ? (
              <VideoPlayer streamName={camera.stream} label={camera.name}
                status={streamStatus} snapshotUrl={snapshotUrl} onPictureChange={setHasPicture}
                ringSource={camera.live_source === 'ring'} onTalkLink={setTalkLink} />
            ) : (
              <button
                type="button"
                className="group/play relative block h-full w-full text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                aria-label={`Start live stream: ${camera.name}${liveNow ? ' (live now, starts at once)' : ''}`}
                onClick={start}
              >
                {snapshotUrl ? (
                  <img
                    src={snapshotUrl}
                    className="absolute inset-0 h-full w-full object-cover"
                    alt=""
                    decoding="async"
                    onLoad={e => reportAspect(camera.stream,
                      e.currentTarget.naturalWidth, e.currentTarget.naturalHeight)}
                    onError={() => setFailedSnapshot(snapshotUrl)}
                  />
                ) : (
                  <span aria-hidden
                    className="absolute inset-0 flex items-start justify-center bg-[radial-gradient(ellipse_at_50%_30%,#2a2c33,#0b0c0e_70%)] pt-[12%]">
                    <VideoOff className="h-8 w-8 text-white/25" />
                  </span>
                )}
                <span aria-hidden className="absolute inset-0 bg-gradient-to-t from-black/60 via-transparent to-black/30" />
                <span className="absolute inset-0 flex flex-col items-center justify-center gap-3">
                  <span className="flex h-16 w-16 items-center justify-center rounded-full bg-white/95 text-neutral-900 shadow-[0_10px_30px_-6px_rgba(0,0,0,0.6)] transition-transform duration-150 group-hover/play:scale-105 group-active/play:scale-95">
                    <Play className="h-7 w-7 translate-x-0.5 fill-current" />
                  </span>
                  <span className="rounded-full bg-black/55 px-3 py-1 text-xs font-medium ring-1 ring-white/10">
                    {startLabel}
                  </span>
                </span>
                {snapshotUrl && shown?.takenAt != null && <SnapshotAge takenAt={shown.takenAt} />}
                {!snapshotUrl && (
                  <span className="absolute bottom-3 left-3 text-[11px] font-medium text-white/60">No snapshot yet</span>
                )}
              </button>
            )}

            {!expanded && (
              <div className="absolute right-3 top-3 flex items-center gap-2">
                {active && (
                  <Button size="sm" variant="glass" className="h-11 rounded-full px-3.5" onClick={() => stop()}>
                    <Square className="h-3 w-3 fill-current" /> Stop
                  </Button>
                )}
                {/* Visible where there is no hover; on touch screens a hover-only
                    button was invisible, so phones never found the large view. */}
                <Button
                  ref={expandButtonRef}
                  size="icon"
                  variant="glass"
                  className="h-11 w-11 rounded-full opacity-0 transition-opacity group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
                  aria-label={`Open large view: ${camera.name}`}
                  title="Large view"
                  onClick={expand}
                >
                  <Maximize2 className="h-4 w-4" />
                </Button>
              </div>
            )}

            {!expanded && active && hasPicture && (
              <div className="absolute left-3 top-3">{liveBadge}</div>
            )}

            {/* Only once the picture is up: the camera is awake then, so the
                talk session does not start a second wake-up in parallel.
                Rendered in the card and the large view alike — it is the same
                element, so expanding or collapsing mid-sentence keeps talking. */}
            {active && hasPicture && camera.talk && (
              <TalkButton stream={camera.stream} label={camera.name} mediaRoot={dialogRef}
                link={talkLink} compact={!expanded} />
            )}

            {active && stillWatching && (
              <div role="alertdialog" aria-label="Still watching?"
                className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/80 px-6 text-center text-white animate-fade-in">
                <p className="text-base font-semibold">Still watching?</p>
                <p className="max-w-xs text-sm text-white/70">
                  Live view keeps the camera awake and drains its battery. It stops in a minute unless you keep it.
                </p>
                <div className="flex gap-2">
                  <Button className="rounded-full" onClick={keepWatching}>Keep watching</Button>
                  <Button variant="glass" className="rounded-full" onClick={() => stop()}>Stop</Button>
                </div>
              </div>
            )}
          </div>
          </div>
        </div>
      </div>

      {/* Holds the card's shape in the grid while the video area is lifted
          out of the flow into the dialog. */}
      {expanded && <div className="bg-black" style={{ aspectRatio: aspect }} />}

      {/* Wraps the chips onto their own line when the name and the last
          activity would otherwise be cut short (small phones). */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3.5">
        <div className="min-w-[9.5rem] flex-1">
          <h3 className="truncate text-[15px] font-semibold tracking-tight">{camera.name}</h3>
          <LastActivity event={lastEvent} />
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {deviceState?.battery_level != null && <BatteryIndicator level={deviceState.battery_level} />}
          {deviceState?.wifi_signal != null && <WifiIndicator signal={deviceState.wifi_signal} />}
        </div>
      </div>
      {notice && !active && (
        <p className="-mt-1 px-4 pb-3.5 text-xs text-muted-foreground" role="status">{notice}</p>
      )}
    </article>
  )
}

// Memoised: the dashboard re-renders on every socket message and toast, and a
// card that has nothing new to show should not be part of that.
export default memo(CameraCard)
