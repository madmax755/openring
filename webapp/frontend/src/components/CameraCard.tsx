import { useDebugMode } from '@/lib/debugReport'
import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { Maximize2, Play, Square, VideoOff, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import LiveControls from '@/components/LiveControls'
import LiveSetupPrompt from '@/components/camera/LiveSetupPrompt'
import VideoPlayer from '@/components/camera/VideoPlayer'
import { BatteryIndicator, LastActivity, SnapshotAge, WifiIndicator } from '@/components/camera/indicators'
import { useBackToClose } from '@/hooks/useBackToClose'
import { useModal } from '@/hooks/useModal'
import { reportAspect, useAspect } from '@/lib/aspect'
import type { LiveMic } from '@/lib/ringLive'
import type { EffectCleanup } from '@/lib/utils'
import { useDocumentVisible } from '@/lib/time'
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

// A live view keeps a battery doorbell awake for as long as it runs. Nobody
// watches a hidden tab, and a visible one is asked now and then whether
// anyone is still there.
const HIDDEN_STOP_AFTER_MS = 30_000
const STILL_WATCHING_AFTER_MS = 5 * 60_000
const STILL_WATCHING_GRACE_MS = 60_000

function CameraCard({
  camera,
  deviceState,
  snapshot,
  expandRequest = 0,
  autoStart = 0,
  autoStartEnabled = false,
  lastEvent,
  onSetUpLive,
  onLiveFailed,
}: Props) {
  const debugging = useDebugMode()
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
  // Adjusted while rendering rather than in an effect: the snapshot shown is
  // simply the latest one seen while the tab was visible.
  const [shown, setShown] = useState(snapshot)
  if (visible && shown !== snapshot) setShown(snapshot)

  // Only request a snapshot the backend actually has cached. Requesting one
  // unconditionally makes every card without a snapshot log a 404 (PR #1).
  // A snapshot message is itself proof that one exists now, whatever
  // /api/cameras said when the page loaded.
  const version = shown?.version ?? camera.snapshot_version ?? null
  const candidateUrl =
    camera.device_id && (camera.has_snapshot || shown)
      ? `/api/snapshot/${encodeURIComponent(camera.device_id)}${version !== null ? `?v=${version}` : ''}`
      : null
  const takenAt = shown?.takenAt ?? null
  // Remembered per URL, so one failed load does not also hide the next snapshot.
  const snapshotUrl = candidateUrl !== failedSnapshot ? candidateUrl : null

  // Battery level is only reported by battery-powered devices. With no state
  // at all, assume battery: asking once too often costs a tap, not a charge.
  const batteryLevel = deviceState?.battery_level ?? null
  const wifiSignal = deviceState?.wifi_signal ?? null
  const batteryPowered = !deviceState || batteryLevel !== null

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
    // oxlint-disable-next-line react/set-state-in-effect -- a request from outside (a notification tap); opening runs after the commit, alongside useModal's and useBackToClose's own effects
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
    // oxlint-disable-next-line react/set-state-in-effect -- a request from the dashboard (shown again); starting runs after the commit, like expandRequest above
    if (autoStart && !active) start()
  })

  // The backend says a Ring sign-in for go2rtc is needed (none yet, or Ring
  // refused it): stop, and let a fresh camera list turn the card into the
  // "Set up live view" prompt.
  const onFailed = useCallback(
    (code?: string) => {
      if (code !== 'setup') return
      stop()
      onLiveFailed?.()
    },
    [stop, onLiveFailed],
  )

  useModal(dialogRef, expanded, collapse)
  // The phone's Back closes the large view rather than leaving the app.
  useBackToClose(expanded, collapse)

  // The page behind the large view must not scroll under a finger.
  useEffect((): EffectCleanup => {
    if (!expanded) return undefined
    const root = document.documentElement
    const previous = root.style.overflow
    root.style.overflow = 'hidden'
    return () => {
      root.style.overflow = previous
    }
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
  useEffect((): EffectCleanup => {
    if (!active) return undefined
    let hiddenAt = document.hidden ? Date.now() : 0
    let timer: ReturnType<typeof setTimeout> | undefined
    // Picture-in-Picture hides the tab while the stream is still being watched.
    const inPip = () => {
      const pip = document.pictureInPictureElement
      return !!pip && !!cardRef.current?.contains(pip)
    }
    const halt = () => {
      if (inPip()) return // re-armed when the PiP window closes
      stop('Stream stopped while this tab was in the background.')
    }
    const arm = () => {
      timer = setTimeout(halt, HIDDEN_STOP_AFTER_MS)
    }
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
  useEffect((): EffectCleanup => {
    if (!active || !batteryPowered) return undefined
    const ask = setTimeout(() => setStillWatching(true), STILL_WATCHING_AFTER_MS)
    return () => clearTimeout(ask)
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- watchSession restarts the countdown when the viewer chooses to keep watching
  }, [active, batteryPowered, watchSession])

  useEffect((): EffectCleanup => {
    if (!stillWatching) return undefined
    const timeout = setTimeout(
      () => stop('Stream stopped to save the camera battery.'),
      STILL_WATCHING_GRACE_MS,
    )
    return () => clearTimeout(timeout)
  }, [stillWatching, stop])

  const keepWatching = () => {
    setStillWatching(false)
    setWatchSession(n => n + 1)
  }

  const liveBadge = (
    <span className="pointer-events-none flex items-center gap-1.5 rounded-full bg-red-600 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider text-white shadow">
      <span className="h-1.5 w-1.5 rounded-full bg-white animate-breathe" />
      Live
    </span>
  )

  return (
    <article
      ref={cardRef}
      className="group relative w-full overflow-hidden rounded-2xl border border-border bg-card shadow-card"
    >
      {/* These two wrappers are always rendered so the player keeps its place
          in the tree; expanded, they become the backdrop and the dialog. No
          transform or filter may sit on them or above them: either would make
          the `fixed` dialog position against the card instead of the screen. */}
      {/* oxlint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- a tap on the backdrop closes the large view; the keyboard has Escape (useModal) */}
      <div
        className={
          expanded
            ? 'fixed inset-0 z-50 flex bg-black animate-fade-in roomy:items-center roomy:justify-center roomy:bg-black/85 roomy:p-6'
            : undefined
        }
        onClick={expanded ? collapse : undefined}
      >
        {/* oxlint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- only stops a tap inside the dialog reaching the backdrop; role="dialog" is set while expanded */}
        <div
          ref={dialogRef}
          role={expanded ? 'dialog' : undefined}
          aria-modal={expanded ? true : undefined}
          aria-label={expanded ? `${camera.name} live view` : undefined}
          tabIndex={expanded ? -1 : undefined}
          className={
            expanded
              ? // Full screen on a phone (either orientation); a framed dialog
                // where there is room around it. --avail-h is the height the
                // picture may use, so a portrait feed never overflows. --ctl-b lifts
                // the controls on the picture clear of the home indicator where the
                // picture reaches the bottom of the screen (a phone in landscape).
                `relative flex h-full w-full flex-col bg-black text-white focus:outline-none
               [--avail-h:calc(100dvh_-_3.5rem_-_var(--safe-top)_-_var(--safe-bottom))]
               short:[--avail-h:100dvh]
               short:[--ctl-b:max(0.75rem,var(--safe-bottom))]
               roomy:h-auto roomy:max-w-6xl roomy:overflow-hidden roomy:rounded-2xl roomy:shadow-pop roomy:ring-1 roomy:ring-white/10 roomy:[--avail-h:calc(100dvh_-_9rem)]`
              : undefined
          }
          onClick={expanded ? e => e.stopPropagation() : undefined}
        >
          {expanded && (
            // Over the picture in landscape on a phone, above it otherwise.
            <div
              className="z-10 flex shrink-0 items-center gap-2 pb-2 pl-[max(0.75rem,var(--safe-left))] pr-[max(0.75rem,var(--safe-right))] pt-[max(0.5rem,var(--safe-top))]
              short:absolute short:inset-x-0 short:top-0 short:bg-gradient-to-b short:from-black/70 short:to-transparent
              roomy:pt-2"
            >
              <span className="min-w-0 truncate pl-1 text-[15px] font-semibold">{camera.name}</span>
              {active && hasPicture && liveBadge}
              <span className="flex-1" />
              {active && (
                <Button size="sm" variant="glass" className="h-11 rounded-full px-4" onClick={() => stop()}>
                  <Square className="h-3.5 w-3.5 fill-current" /> Stop
                </Button>
              )}
              <Button
                size="icon"
                variant="glass"
                className="h-11 w-11 rounded-full"
                data-autofocus
                aria-label="Close large view"
                title="Close"
                onClick={collapse}
              >
                <X className="h-5 w-5" />
              </Button>
            </div>
          )}

          {/* Video area */}
          <div
            className={
              expanded
                ? 'flex min-h-0 flex-1 items-center justify-center pb-[var(--safe-bottom)] roomy:pb-0'
                : undefined
            }
          >
            <div
              className={`relative overflow-hidden bg-black ${
                expanded ? 'mx-auto w-[min(100%,calc(var(--avail-h)_*_var(--aspect)))] max-w-full' : ''
              }`}
              style={{ aspectRatio: aspect, ['--aspect' as string]: aspect }}
            >
              {active ? (
                <VideoPlayer
                  key={debugging ? 'debug' : 'normal'}
                  debugging={debugging}
                  streamName={camera.stream}
                  label={camera.name}
                  snapshotUrl={snapshotUrl}
                  onPictureChange={setHasPicture}
                  onTalkLink={setTalkLink}
                  onFailed={onFailed}
                />
              ) : live !== 'ready' ? (
                <div className="relative h-full w-full">
                  {snapshotUrl ? (
                    <img
                      src={snapshotUrl}
                      alt=""
                      decoding="async"
                      className="absolute inset-0 h-full w-full object-cover opacity-60"
                      onError={() => setFailedSnapshot(snapshotUrl)}
                    />
                  ) : (
                    <span
                      aria-hidden
                      className="absolute inset-0 bg-[radial-gradient(ellipse_at_50%_30%,#2a2c33,#0b0c0e_70%)]"
                    />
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
                      onLoad={e =>
                        reportAspect(
                          camera.stream,
                          e.currentTarget.naturalWidth,
                          e.currentTarget.naturalHeight,
                        )
                      }
                      onError={() => setFailedSnapshot(snapshotUrl)}
                    />
                  ) : (
                    <span
                      aria-hidden
                      className="absolute inset-0 flex items-start justify-center bg-[radial-gradient(ellipse_at_50%_30%,#2a2c33,#0b0c0e_70%)] pt-[12%]"
                    >
                      <VideoOff className="h-8 w-8 text-white/25" />
                    </span>
                  )}
                  <span
                    aria-hidden
                    className="absolute inset-0 bg-gradient-to-t from-black/60 via-transparent to-black/30"
                  />
                  <span className="absolute inset-0 flex flex-col items-center justify-center gap-3">
                    <span className="flex h-16 w-16 items-center justify-center rounded-full bg-white/95 text-neutral-900 shadow-[0_10px_30px_-6px_rgba(0,0,0,0.6)] transition-transform duration-150 group-hover/play:scale-105 group-active/play:scale-95">
                      <Play className="h-7 w-7 translate-x-0.5 fill-current" />
                    </span>
                    <span className="rounded-full bg-black/55 px-3 py-1 text-xs font-medium ring-1 ring-white/10">
                      Watch live
                    </span>
                  </span>
                  {snapshotUrl && takenAt !== null && <SnapshotAge takenAt={takenAt} />}
                  {!snapshotUrl && (
                    <span className="absolute bottom-3 left-3 text-[11px] font-medium text-white/60">
                      No snapshot yet
                    </span>
                  )}
                </button>
              )}

              {!expanded && (
                <div className="absolute right-3 top-3 flex items-center gap-2">
                  {active && (
                    <Button
                      size="sm"
                      variant="glass"
                      className="h-11 rounded-full px-3.5"
                      onClick={() => stop()}
                    >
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

              {!expanded && active && hasPicture && <div className="absolute left-3 top-3">{liveBadge}</div>}

              {/* Only once the picture is up: the microphone is added to that
                connection. Rendered in the card and the large view alike — it
                is the same element, so expanding or collapsing mid-sentence
                keeps talking. */}
              {active && hasPicture && (
                <LiveControls label={camera.name} mediaRoot={dialogRef} link={talkLink} compact={!expanded} />
              )}

              {active && stillWatching && (
                <div
                  role="alertdialog"
                  aria-label="Still watching?"
                  className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/80 px-6 text-center text-white animate-fade-in"
                >
                  <p className="text-base font-semibold">Still watching?</p>
                  <p className="max-w-xs text-sm text-white/70">
                    Live view keeps the camera awake and drains its battery. It stops in a minute unless you
                    keep it.
                  </p>
                  <div className="flex gap-2">
                    <Button className="rounded-full" onClick={keepWatching}>
                      Keep watching
                    </Button>
                    <Button variant="glass" className="rounded-full" onClick={() => stop()}>
                      Stop
                    </Button>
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
          {batteryLevel !== null && <BatteryIndicator level={batteryLevel} />}
          {wifiSignal !== null && <WifiIndicator signal={wifiSignal} />}
        </div>
      </div>
      {notice && !active && (
        <output className="-mt-1 block px-4 pb-3.5 text-xs text-muted-foreground">{notice}</output>
      )}
    </article>
  )
}

// Memoised: the dashboard re-renders on every socket message and toast, and a
// card that has nothing new to show should not be part of that.
export default memo(CameraCard)
