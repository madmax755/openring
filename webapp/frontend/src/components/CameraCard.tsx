import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { Battery, BatteryFull, BatteryLow, BatteryMedium, KeyRound, Loader2, Maximize2, Play, Square, VideoOff, Volume2, VolumeX, Wifi, WifiLow, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import TalkButton from '@/components/TalkButton'
import { useBackToClose } from '@/hooks/useBackToClose'
import { useModal } from '@/hooks/useModal'
import { RingLive, type LiveMic } from '@/lib/ringLive'
import { reportAspect, useAspect } from '@/lib/aspect'
import { formatAbsoluteTime, formatRelativeTime, useDocumentVisible, useNow } from '@/lib/time'
import type { Camera, DeviceState, RingEvent, SnapshotInfo } from '@/types'

interface Props {
  camera: Camera
  deviceState?: DeviceState
  /** Latest snapshot announced over the events socket, if any. */
  snapshot?: SnapshotInfo
  /**
   * Changes (to a new non-zero value) when the user asked for this camera's
   * large live view from elsewhere — tapping a doorbell notification.
   */
  expandRequest?: number
  /**
   * Changes (to a new non-zero value) when the dashboard wants this camera's
   * live view running: it has just been shown and starts live views by
   * itself (Settings → Start live view automatically).
   */
  autoStart?: number
  /** The dashboard starts live views by itself; closing the large view then
   *  leaves this one playing in the card. */
  autoStartEnabled?: boolean
  /** This camera's most recent event, for the "Rang 4 min ago" line. */
  lastEvent?: RingEvent
  /** Opens the Ring sign-in for go2rtc that the live view needs. */
  onSetUpLive?: () => void
  /** The live view failed in a way a fresh camera list may explain (sign-in). */
  onLiveFailed?: () => void
}

// Until the first frame: a spinner, then a hint once it is clearly taking a
// while, then a way out. go2rtc answers only once Ring's session is up, which
// for a battery doorbell can take 25 s or more.
const WAKING_HINT_AFTER_MS = 3_000
const GIVE_UP_AFTER_MS = 60_000

// A live view keeps a battery doorbell awake for as long as it runs. Nobody
// watches a hidden tab, and a visible one is asked now and then whether
// anyone is still there.
const HIDDEN_STOP_AFTER_MS = 30_000
const STILL_WATCHING_AFTER_MS = 5 * 60_000
const STILL_WATCHING_GRACE_MS = 60_000

type StreamPhase = 'connecting' | 'waking' | 'failed'

/**
 * The live view: go2rtc's Ring connection (lib/ringLive.ts), one WebRTC
 * connection for the picture, the doorbell's audio and, once Talk is pressed,
 * the microphone.
 */
function VideoPlayer({ streamName, label, snapshotUrl, onPictureChange, onTalkLink, onFailed }: {
  streamName: string
  label: string
  /** Told when the first frame is on screen, and when a new attempt starts over. */
  onPictureChange?: (hasPicture: boolean) => void
  /** Shown behind the waiting state, so the wait is not spent looking at black. */
  snapshotUrl?: string | null
  /** The connection, for talking on it; null when there is none. */
  onTalkLink?: (link: LiveMic | null) => void
  /** The live view failed; `code` is "setup" when a Ring sign-in would fix it. */
  onFailed?: (code?: string) => void
}) {
  const [stage, setStage] = useState<0 | 1 | 2>(0)
  const [attempt, setAttempt] = useState(0)
  const [hasPicture, setHasPicture] = useState(false)
  const [phase, setPhase] = useState<StreamPhase>('connecting')
  const [reason, setReason] = useState<string | null>(null)
  const [muted, setMuted] = useState(true)
  const [startedAt, setStartedAt] = useState(() => Date.now())
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const onFailedRef = useRef(onFailed)
  onFailedRef.current = onFailed

  // Gave up without a picture. The connection is closed in this state, so a
  // card left on "The camera did not respond" no longer keeps a Ring session
  // (and a battery doorbell) busy.
  const failed = phase === 'failed'

  // Every new connection starts without a picture.
  useEffect(() => {
    setHasPicture(false)
    setPhase('connecting')
    setReason(null)
    setStartedAt(Date.now())
    setStage(0)
  }, [streamName, attempt])

  // go2rtc no longer had the Ring client the backend registered the stream
  // with (go2rtc restarted): the backend has noticed, and a new attempt rolls
  // the sign-in over. Done once without bothering the viewer.
  const retried = useRef(false)

  const fail = useCallback((why: string, code?: string) => {
    if (code === 'retry' && !retried.current) {
      retried.current = true
      console.info(`Live view of ${label}: ${why}; trying again`)
      setAttempt(n => n + 1)
      return
    }
    console.warn(`Live view of ${label}: ${why}`)
    setReason(why)
    setHasPicture(false)
    setPhase('failed')
    onFailedRef.current?.(code)
  }, [label])

  useEffect(() => {
    const video = videoRef.current
    if (failed || !video) return
    const live = new RingLive(streamName, video, {
      onStage: s => setStage(current => (s > current ? s : current)),
      onFail: fail,
    })
    onTalkLink?.(live)
    return () => {
      onTalkLink?.(null)
      live.close()
    }
  }, [streamName, attempt, failed, fail, onTalkLink])

  // The waiting timers only run until the first frame; a stream that is
  // playing must not be declared failed a minute in.
  useEffect(() => {
    if (hasPicture || failed) return
    const hint = setTimeout(() => setPhase(p => (p === 'connecting' ? 'waking' : p)),
      WAKING_HINT_AFTER_MS)
    const giveUp = setTimeout(() => fail('The camera did not respond.'), GIVE_UP_AFTER_MS)
    return () => { clearTimeout(hint); clearTimeout(giveUp) }
  }, [streamName, attempt, hasPicture, failed, fail])

  // The live picture is the authority on the camera's shape ('resize' also
  // fires when a camera switches resolution mid-stream) and ends the waiting
  // state.
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const update = () => reportAspect(streamName, video.videoWidth, video.videoHeight)
    const picture = () => { if (video.videoWidth > 0) setHasPicture(true) }
    const sound = () => setMuted(video.muted)
    update()
    picture()
    sound()
    video.addEventListener('resize', update)
    video.addEventListener('loadedmetadata', update)
    video.addEventListener('playing', picture)
    video.addEventListener('loadeddata', picture)
    video.addEventListener('volumechange', sound)
    return () => {
      video.removeEventListener('resize', update)
      video.removeEventListener('loadedmetadata', update)
      video.removeEventListener('playing', picture)
      video.removeEventListener('loadeddata', picture)
      video.removeEventListener('volumechange', sound)
    }
  }, [streamName, attempt, failed])

  const toggleSound = () => {
    const video = videoRef.current
    if (!video) return
    video.muted = !video.muted
    // Unmuting is a user gesture, which is what lets a muted autoplay start
    // its sound; resume in case the browser paused it on the way.
    if (!video.muted) video.play().catch(() => { /* still playing muted */ })
  }

  useEffect(() => { onPictureChange?.(hasPicture) }, [hasPicture, onPictureChange])

  const waiting = !hasPicture && (
    <StreamStatus phase={phase} stage={stage} reason={reason} startedAt={startedAt}
      snapshotUrl={snapshotUrl} onRetry={() => setAttempt(n => n + 1)} />
  )

  if (failed && !hasPicture) {
    return <div className="relative w-full h-full">{waiting}</div>
  }

  return (
    <div className="relative w-full h-full">
      <video
        key={attempt}
        ref={videoRef}
        aria-label={`Live video: ${label}`}
        playsInline
        autoPlay
        style={{ width: '100%', height: '100%', display: 'block' }}
      />
      {waiting}
      {hasPicture && (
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
      )}
    </div>
  )
}

// What is known about the wait, in order: the backend is asking Ring; Ring is
// waking the camera (go2rtc has not answered yet); the picture is on its way.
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

function StreamStatus({ phase, stage, reason, startedAt, snapshotUrl, onRetry }: {
  phase: StreamPhase
  /** 0: request sent; 1: the backend is asking Ring; 2: Ring answered. */
  stage: 0 | 1 | 2
  reason: string | null
  startedAt: number
  snapshotUrl?: string | null
  onRetry: () => void
}) {
  return (
    <div
      role="status"
      // Opaque, with the last snapshot on it: the wait passes more easily
      // looking at the front door than at a black box.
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
            <p className="text-sm font-medium leading-snug" title={reason ?? undefined}>
              {stage === 2 ? 'The picture did not arrive.' : 'The camera did not respond.'}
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

const SETUP_TEXT: Record<string, { title: string; body: string; action: string }> = {
  setup: {
    title: 'Set up live view',
    body: 'The live view uses its own Ring sign-in. It takes a minute, once.',
    action: 'Set up live view',
  },
  reauth: {
    title: 'Sign in to Ring again',
    body: 'Ring no longer accepts the live view’s sign-in.',
    action: 'Sign in again',
  },
  missing: {
    title: 'Camera not in the live view’s sign-in',
    body: 'Sign in again with the Ring account this camera belongs to.',
    action: 'Sign in again',
  },
}

/** In place of the Play button while the live view cannot start yet. */
function LiveSetupPrompt({ live, cameraName, onSetUp }: {
  live: string
  cameraName: string
  onSetUp?: () => void
}) {
  if (live === 'unsupported') {
    return (
      <span className="absolute inset-0 flex items-center justify-center px-6 text-center">
        <span className="rounded-full bg-black/55 px-3 py-1 text-xs font-medium text-white ring-1 ring-white/10">
          Live view is only available for Ring cameras
        </span>
      </span>
    )
  }
  const text = SETUP_TEXT[live] ?? SETUP_TEXT.setup
  return (
    <span className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-6 text-center text-white">
      <span className="text-sm font-semibold">{text.title}</span>
      <span className="max-w-xs text-xs text-white/75">{text.body}</span>
      <Button size="sm" className="mt-1 h-11 rounded-full px-4"
        aria-label={`${text.action}: ${cameraName}`} onClick={onSetUp}>
        <KeyRound className="h-4 w-4" /> {text.action}
      </Button>
    </span>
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

function CameraCard({ camera, deviceState, snapshot, expandRequest = 0, autoStart = 0,
  autoStartEnabled = false, lastEvent, onSetUpLive, onLiveFailed }: Props) {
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
  // The live view's connection, which Talk adds the microphone to.
  const [talkLink, setTalkLink] = useState<LiveMic | null>(null)
  // An older backend does not say; it can only have meant "plays".
  const live = camera.live ?? 'ready'
  const canPlay = live === 'ready'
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
    if (!canPlay) return
    setNotice(null)
    setActive(true)
  }, [canPlay])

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
    startedByExpand.current = !active && canPlay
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
    // Opened straight into the large view: closing it ends the stream —
    // unless the dashboard starts live views by itself, which would only
    // start it again. A card that was already live carries on in the grid.
    if (startedByExpand.current && !autoStartEnabled) stop()
    else setExpanded(false)
  }, [stop, autoStartEnabled])

  // The dashboard was opened or shown again and starts this camera by itself.
  // Like expandRequest, compared against the value seen at mount.
  const handledAutoStart = useRef(autoStart)
  useEffect(() => {
    if (autoStart === handledAutoStart.current) return
    handledAutoStart.current = autoStart
    if (autoStart && !active) start()
  })

  // The backend says a Ring sign-in for go2rtc is needed (none yet, or Ring
  // refused it): stop, and let a fresh camera list turn the card into the
  // "Set up live view" prompt.
  const onFailed = useCallback((code?: string) => {
    if (code !== 'setup') return
    stop()
    onLiveFailed?.()
  }, [stop, onLiveFailed])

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

  // Hidden tab: after half a minute the live view is ended for real (the Ring
  // session follows after the backend's linger). Shown again, the dashboard
  // starts it again if it starts live views by itself; otherwise Play does.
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
                snapshotUrl={snapshotUrl} onPictureChange={setHasPicture}
                onTalkLink={setTalkLink} onFailed={onFailed} />
            ) : !canPlay ? (
              <div className="relative h-full w-full">
                {snapshotUrl ? (
                  <img src={snapshotUrl} alt="" decoding="async"
                    className="absolute inset-0 h-full w-full object-cover opacity-60"
                    onError={() => setFailedSnapshot(snapshotUrl)} />
                ) : (
                  <span aria-hidden className="absolute inset-0 bg-[radial-gradient(ellipse_at_50%_30%,#2a2c33,#0b0c0e_70%)]" />
                )}
                <span aria-hidden className="absolute inset-0 bg-black/55" />
                <LiveSetupPrompt live={live} cameraName={camera.name} onSetUp={onSetUpLive} />
              </div>
            ) : (
              <button
                type="button"
                className="group/play relative block h-full w-full text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                aria-label={`Start live stream: ${camera.name}`}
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
                    Watch live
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

            {/* Only once the picture is up: the microphone is added to that
                connection. Rendered in the card and the large view alike — it
                is the same element, so expanding or collapsing mid-sentence
                keeps talking. */}
            {active && hasPicture && (
              <TalkButton label={camera.name} mediaRoot={dialogRef}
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
