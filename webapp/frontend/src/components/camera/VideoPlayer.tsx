import { useCallback, useEffect, useRef, useState } from 'react'
import { Volume2, VolumeX } from 'lucide-react'
import StreamStatus, { type StreamPhase } from '@/components/camera/StreamStatus'
import { useLatest } from '@/hooks/useLatest'
import { reportAspect } from '@/lib/aspect'
import { RingLive, loadIceServers, stopLiveWhenHidden, type LiveMic } from '@/lib/ringLive'
import type { EffectCleanup } from '@/lib/utils'

// Until the first frame: a spinner, then a hint once it is clearly taking a
// while, then a way out. go2rtc answers only once Ring's session is up, which
// for a battery doorbell can take 25 s or more.
const WAKING_HINT_AFTER_MS = 3_000
const GIVE_UP_AFTER_MS = 60_000

/**
 * The live view: go2rtc's Ring connection (lib/ringLive.ts), one WebRTC
 * connection for the picture, the doorbell's audio and, once Talk is pressed,
 * the microphone.
 */
export default function VideoPlayer({
  debugging,
  streamName,
  label,
  snapshotUrl,
  onPictureChange,
  onTalkLink,
  onFailed,
  onStop,
}: {
  debugging: boolean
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
  onStop: (reason?: string) => void
}) {
  const [debug, setDebug] = useState('')
  const [stage, setStage] = useState<0 | 1 | 2>(0)
  const [attempt, setAttempt] = useState(0)
  const [hasPicture, setHasPicture] = useState(false)
  const [phase, setPhase] = useState<StreamPhase>('connecting')
  const [reason, setReason] = useState<string | null>(null)
  const [muted, setMuted] = useState(true)
  const [startedAt, setStartedAt] = useState(() => Date.now())
  const liveRef = useRef<RingLive | null>(null)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const onFailedRef = useLatest(onFailed)

  // Gave up without a picture. The connection is closed in this state, so a
  // card left on "The camera did not respond" no longer keeps a Ring session
  // (and a battery doorbell) busy.
  const failed = phase === 'failed'

  // Every new connection starts without a picture. Reset after the commit
  // that starts it: the effects below rely on running in that order.
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- resets with each new connection; deriving it in render would move the reset relative to the player's own effects
    setHasPicture(false)
    setPhase('connecting')
    setReason(null)
    setStartedAt(Date.now())
    setStage(0)
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- streamName and attempt mark a new connection, which is what this resets for
  }, [streamName, attempt])

  // Automatic retries for recoverable failures: go2rtc lost its cached Ring
  // client after a restart, or Ring connected without sending any video
  // packets (in which case the retry resets the Ring stream on the backend).
  const autoRetries = useRef(0)
  const prevStream = useRef(streamName)

  useEffect(() => {
    if (prevStream.current !== streamName) {
      prevStream.current = streamName
      autoRetries.current = 0
    }
  }, [streamName])

  useEffect(() => {
    if (hasPicture) autoRetries.current = 0
  }, [hasPicture])

  const fail = useCallback(
    (why: string, code?: string) => {
      if (code === 'retry' && autoRetries.current < 2) {
        autoRetries.current += 1
        console.warn(`Live view of ${label}: ${why}; trying again`)
        setAttempt(n => n + 1)
        return
      }
      console.warn(`Live view of ${label}: ${why}`)
      setReason(why)
      setHasPicture(false)
      setPhase('failed')
      onFailedRef.current?.(code)
    },
    [label, onFailedRef],
  )

  useEffect((): EffectCleanup => {
    const video = videoRef.current
    let cancelled = false
    let live: RingLive | null = null
    async function start() {
      const iceServers = await loadIceServers()
      if (cancelled || !video) return
      live = new RingLive(streamName, video, {
        iceServers,
        reset: attempt > 0,
        onDebug: debugging ? setDebug : undefined,
        onStage: s => setStage(current => (s > current ? s : current)),
        onFail: fail,
      })
      liveRef.current = live
      onTalkLink?.(live)
    }
    const stopWatching = stopLiveWhenHidden(video, stopReason => {
      if (cancelled) return
      cancelled = true
      live?.close()
      onStop(stopReason)
    })
    if (!failed && video) void start()
    return () => {
      stopWatching()
      cancelled = true
      onTalkLink?.(null)
      liveRef.current = null
      live?.close()
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- a retry (attempt) mounts a new <video> and needs a new connection
  }, [streamName, attempt, failed, fail, onTalkLink, onStop, debugging])

  // The waiting timers only run until the first frame; a stream that is
  // playing must not be declared failed a minute in.
  useEffect((): EffectCleanup => {
    if (hasPicture || failed) return undefined
    const hint = setTimeout(() => setPhase(p => (p === 'connecting' ? 'waking' : p)), WAKING_HINT_AFTER_MS)
    const giveUp = setTimeout(() => {
      liveRef.current?.timeout()
      fail('The camera did not respond.')
    }, GIVE_UP_AFTER_MS)
    return () => {
      clearTimeout(hint)
      clearTimeout(giveUp)
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- a new connection (stream, attempt) restarts the waiting timers
  }, [streamName, attempt, hasPicture, failed, fail])

  // The live picture is the authority on the camera's shape ('resize' also
  // fires when a camera switches resolution mid-stream) and ends the waiting
  // state.
  useEffect((): EffectCleanup => {
    const video = videoRef.current
    if (!video) return undefined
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
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- attempt and failed decide whether (and which) <video> is mounted
  }, [streamName, attempt, failed])

  const toggleSound = () => {
    const video = videoRef.current
    if (!video) return
    video.muted = !video.muted
    // Unmuting is a user gesture, which is what lets a muted autoplay start
    // its sound; resume in case the browser paused it on the way.
    if (!video.muted)
      video.play().catch(() => {
        /* still playing muted */
      })
  }

  useEffect(() => {
    onPictureChange?.(hasPicture)
  }, [hasPicture, onPictureChange])

  const waiting = !hasPicture && (
    <StreamStatus
      debug={debug}
      phase={phase}
      stage={stage}
      reason={reason}
      startedAt={startedAt}
      snapshotUrl={snapshotUrl}
      onRetry={() => {
        autoRetries.current = 0
        setAttempt(n => n + 1)
      }}
    />
  )

  if (failed && !hasPicture) {
    return <div className="relative w-full h-full">{waiting}</div>
  }

  return (
    <div className="relative w-full h-full">
      {/* oxlint-disable-next-line jsx-a11y/media-has-caption -- a live camera feed has no captions to offer */}
      <video
        key={attempt}
        ref={videoRef}
        aria-label={`Live video: ${label}`}
        playsInline
        autoPlay
        style={{ width: '100%', height: '100%', display: 'block' }}
      />
      {waiting}
      {hasPicture && debug && (
        <pre className="pointer-events-none absolute inset-x-0 top-1/2 -translate-y-1/2 bg-black/75 text-center text-[10px] leading-tight text-white">
          {debug}
        </pre>
      )}
      {hasPicture && (
        <button
          type="button"
          className="absolute bottom-(--ctl-b,0.75rem) left-3 z-10 flex h-11 w-11 items-center justify-center rounded-full bg-black/55 text-white/90 ring-1 ring-white/10 transition-colors hover:bg-black/70 hover:text-white focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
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
