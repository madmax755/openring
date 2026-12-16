import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Bell, Clock, Footprints, House, Info, Loader2, PersonStanding, RefreshCw, Settings, Video, VideoOff, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Wordmark } from '@/components/Brand'
import CameraCard from '@/components/CameraCard'
import ChimeCard from '@/components/ChimeCard'
import HAPanel from '@/components/HAPanel'
import HealthIndicator from '@/components/HealthIndicator'
import { SnoozeBanner, SnoozeButton } from '@/components/SnoozeControl'
import { ThemeToggle } from '@/components/ThemeToggle'
import Timeline from '@/components/Timeline'
import { useEvents } from '@/hooks/useEvents'
import { api, errorMessage } from '@/lib/api'
import { takeBoot } from '@/lib/boot'
import { findCamera, mergeCameras } from '@/lib/cameras'
import { useDocumentVisible, useMediaQuery } from '@/lib/time'
import { clearRoute, parseRoute, type Route } from '@/lib/route'
import { loadSnooze, useSnooze } from '@/lib/snooze'
import { cn } from '@/lib/utils'
import type { Camera, RingEvent, Settings as AppSettings, SnapshotInfo } from '@/types'

// Most visits never open these, so they are not part of the first download.
// The import functions are kept so the chunks can be warmed up ahead of a tap.
const importSettings = () => import('@/components/SettingsSheet')
const importMobilePanel = () => import('@/components/MobilePanel')
const SettingsSheet = lazy(importSettings)
const MobilePanel = lazy(importMobilePanel)
const LiveSetupSheet = lazy(() => import('@/components/LiveSetupSheet'))

type AsideTab = 'activity' | 'ha'

// Several cameras on a wide screen share the row (auto-fit); min(100%, …)
// keeps a single column from overflowing small phones.
const CAMERA_GRID =
  'grid items-start gap-5 grid-cols-[repeat(auto-fit,minmax(min(100%,360px),1fr))]'

const TOAST_MS = 5000
// A ring at the door is the one notification worth acting on — it offers the
// live view, so it stays long enough to be noticed and tapped.
const DING_TOAST_MS = 20_000
const MAX_TOASTS = 5

// Below the sticky header; the day headings in the phone's page-long
// timeline stick here too.
const HEADER_OFFSET = 'top-[calc(3.5rem+var(--safe-top))]'

/** Runs when the browser has nothing better to do (Safari has no requestIdleCallback). */
function whenIdle(task: () => void): () => void {
  if (typeof window.requestIdleCallback === 'function') {
    const id = window.requestIdleCallback(task, { timeout: 4000 })
    return () => window.cancelIdleCallback(id)
  }
  const id = setTimeout(task, 1500)
  return () => clearTimeout(id)
}

const eventTime = (e: RingEvent) => new Date(e.timestamp).getTime() || 0

interface Props {
  /** The events socket was refused — the app checks whether the session is still valid. */
  onConnectionRefused?: () => void
}

export default function Dashboard({ onConnectionRefused }: Props) {
  const [cameras, setCameras] = useState<Camera[]>([])
  const [camsLoaded, setCamsLoaded] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [camError, setCamError] = useState<string | null>(null)
  const [snapshots, setSnapshots] = useState<Record<string, SnapshotInfo>>({})
  const [settingsOpen, setSettingsOpen] = useState(false)
  // Lazy panels are mounted on first use and then kept, so closing and
  // reopening does not go through Suspense again.
  const [settingsUsed, setSettingsUsed] = useState(false)
  const [haSheetUsed, setHaSheetUsed] = useState(false)
  const [haSheetOpen, setHaSheetOpen] = useState(false)
  const [asideTab, setAsideTab] = useState<AsideTab>('activity')
  const [toasts, setToasts] = useState<RingEvent[]>([])
  // Time of the latest motion/ding: tells the timeline a clip is coming.
  const [lastEventAt, setLastEventAt] = useState(0)
  // "Open this camera's large live view", from a tapped doorbell toast.
  const [expandRequest, setExpandRequest] = useState<{ cameraId: string; token: number } | null>(null)
  const [everConnected, setEverConnected] = useState(false)
  // A deep link waiting for what it needs (cameras, event history) to arrive.
  const [route, setRoute] = useState<Route | null>(() => parseRoute(location.hash))
  // "Show this event in the timeline", from #/event/<id>.
  const [focusEvent, setFocusEvent] = useState<{ id: string; token: number } | null>(null)
  // Short informational toasts ("That event is no longer available").
  const [notices, setNotices] = useState<{ id: number; text: string }[]>([])
  const snooze = useSnooze()
  // Which section of the phone's single page is in view, for the bottom bar.
  const [inActivity, setInActivity] = useState(false)
  // Phones get one long page; wider screens a side column. Rendered for one
  // or the other, never both, so the timeline fetches once.
  const isDesktop = useMediaQuery('(min-width: 1024px)')
  const visible = useDocumentVisible()
  // Settings → Start live view automatically; null until known, so a live
  // view the user turned off is never started "just in case".
  const [autoStartEnabled, setAutoStartEnabled] = useState<boolean | null>(null)
  // "Start this camera's live view", whenever the dashboard is (again) shown.
  const [autoStart, setAutoStart] = useState<{ cameraId: string; token: number } | null>(null)
  // The camera the user last asked for by a link or a notification: it is the
  // one started again when they come back, not the first one.
  const preferredLive = useRef<string | null>(null)
  const [liveSetupOpen, setLiveSetupOpen] = useState(false)
  const [liveSetupUsed, setLiveSetupUsed] = useState(false)

  const toastTimers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map())
  const camerasRef = useRef(cameras)
  camerasRef.current = cameras
  // Arrival time of the latest snapshot message per device.
  const snapshotSeen = useRef<Record<string, number>>({})
  const resyncTimer = useRef<ReturnType<typeof setTimeout>>()
  const loadSeq = useRef(0)
  const activityRef = useRef<HTMLElement | null>(null)

  const removeToast = useCallback((id: string) => {
    setToasts(list => list.filter(t => t.id !== id))
    const timer = toastTimers.current.get(id)
    if (timer) { clearTimeout(timer); toastTimers.current.delete(id) }
  }, [])

  // `initial` claims the response index.html already asked for. Later calls
  // keep the current cards on screen while they run: blanking the grid back to
  // skeletons on every refresh also unmounted any stream that was playing.
  const loadCameras = useCallback(async (initial = false) => {
    const seq = ++loadSeq.current
    setRefreshing(true)
    const fetchCameras = () => api.get<Camera[]>('/api/cameras')
    try {
      const list = await (initial ? takeBoot('cameras', fetchCameras) : fetchCameras())
      if (seq !== loadSeq.current) return   // a newer load has taken over
      setCameras(prev => mergeCameras(prev, Array.isArray(list) ? list : []))
      setCamError(null)
    } catch (err) {
      if (seq !== loadSeq.current) return
      setCamError(`Could not load the cameras: ${errorMessage(err, 'unknown error')}`)
    } finally {
      if (seq === loadSeq.current) {
        setRefreshing(false)
        setCamsLoaded(true)
      }
    }
  }, [])

  useEffect(() => { loadCameras(true) }, [loadCameras])

  /**
   * Re-fetches thumbnails whose update may have been missed. `since`: skip the
   * cameras that announced a snapshot after that time — they are current.
   */
  const refreshSnapshots = useCallback((since = Infinity) => {
    const stamp = `r${Date.now()}`
    setSnapshots(prev => {
      const next = { ...prev }
      let changed = false
      for (const cam of camerasRef.current) {
        const id = cam.device_id
        if (!id || !(cam.has_snapshot || prev[id])) continue
        if ((snapshotSeen.current[id] ?? 0) >= since) continue
        next[id] = { version: stamp, takenAt: null }
        changed = true
      }
      return changed ? next : prev
    })
  }, [])

  const { events, deviceStates, connected, historyLoaded } = useEvents({
    onEvent: (ev) => {
      setLastEventAt(Date.now())
      // Only the event is stored; the camera name is looked up when rendering.
      setToasts(list => [ev, ...list.filter(t => t.id !== ev.id)].slice(0, MAX_TOASTS))
      const existing = toastTimers.current.get(ev.id)
      if (existing) clearTimeout(existing)
      toastTimers.current.set(ev.id, setTimeout(() => removeToast(ev.id),
        ev.kind === 'ding' ? DING_TOAST_MS : TOAST_MS))
    },
    onSnapshot: (deviceId, version, takenAt) => {
      snapshotSeen.current[deviceId] = Date.now()
      setSnapshots(prev => ({ ...prev, [deviceId]: { version, takenAt } }))
    },
    onReconnect: () => {
      // Whatever happened while the socket was down was missed: cameras may
      // have been added or renamed, and snapshots replaced. The short wait
      // lets a server that re-announces snapshots on connect go first, so
      // those are not fetched twice.
      const reconnectedAt = Date.now()
      loadCameras()
      clearTimeout(resyncTimer.current)
      resyncTimer.current = setTimeout(() => refreshSnapshots(reconnectedAt), 2000)
    },
    onConnectFailed: onConnectionRefused,
  })

  useEffect(() => { if (connected) setEverConnected(true) }, [connected])

  useEffect(() => {
    const timers = toastTimers.current
    return () => {
      timers.forEach(clearTimeout)
      timers.clear()
      clearTimeout(resyncTimer.current)
    }
  }, [])

  // Once the dashboard is up and idle, fetch what the next tap will need: on
  // phones, the sheet behind the bottom bar.
  useEffect(() => {
    if (!camsLoaded) return
    return whenIdle(() => {
      if (!isDesktop) void importMobilePanel().catch(() => {})
      // Whether alerts are snoozed — shown on the bell. After the first
      // paint: nothing on screen waits for it.
      void loadSnooze()
    })
  }, [camsLoaded, isDesktop])

  // Whether to start a live view by itself. Asked for by index.html already;
  // a failure falls back on the default (on).
  useEffect(() => {
    let cancelled = false
    takeBoot('settings', () => api.get<AppSettings>('/api/settings'))
      .then(s => { if (!cancelled) setAutoStartEnabled(s?.live_autostart ?? true) })
      .catch(() => { if (!cancelled) setAutoStartEnabled(true) })
    return () => { cancelled = true }
  }, [])

  // Auto-start: whenever the dashboard is visible — opened, or shown again
  // after the tab was in the background (where the card stops its live view
  // after 30 s) — start ONE live view: the camera a link or notification
  // named, otherwise the first that can play. Each live view is a Ring session
  // that wakes a battery doorbell and keeps it awake, so several cameras are
  // never started at once; the others start with a tap. A deep link waiting
  // for the camera list goes first: it opens its own camera large.
  const readyIds = cameras.filter(c => (c.live ?? 'ready') === 'ready').map(c => c.id).join('\n')
  const linkPending = route?.type === 'live'
  useEffect(() => {
    if (!autoStartEnabled || !visible || !camsLoaded || linkPending) return
    const ids = readyIds ? readyIds.split('\n') : []
    const id = preferredLive.current && ids.includes(preferredLive.current)
      ? preferredLive.current : ids[0]
    if (id) setAutoStart({ cameraId: id, token: Date.now() })
  }, [autoStartEnabled, visible, camsLoaded, linkPending, readyIds])

  const showNotice = useCallback((text: string) => {
    const id = Date.now() + Math.random()
    setNotices(list => [...list, { id, text }].slice(-3))
    setTimeout(() => setNotices(list => list.filter(n => n.id !== id)), 5000)
  }, [])

  // Deep links: from a notification tap, a home-screen shortcut, or a link.
  useEffect(() => {
    const onHash = () => setRoute(parseRoute(location.hash))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    if (!route) return
    if (route.type === 'activity') {
      clearRoute(); setRoute(null)
      setAsideTab('activity')
      requestAnimationFrame(() => activityRef.current?.scrollIntoView({ block: 'start' }))
    } else if (route.type === 'live') {
      if (!camsLoaded) return     // wait for the camera list
      clearRoute(); setRoute(null)
      const camera = findCamera(cameras, route.id)
      // Opening the live view starts the stream — that is what the tap on
      // "View live" asked for.
      if (camera) {
        preferredLive.current = camera.id
        // A notification tapped while a sheet was open: the live view goes on
        // top, not underneath it (the sheets are later in the page).
        setSettingsOpen(false)
        setHaSheetOpen(false)
        setExpandRequest({ cameraId: camera.id, token: Date.now() })
      }
      else showNotice('That camera is no longer available')
    } else {
      if (!historyLoaded) return  // wait for the event history
      clearRoute(); setRoute(null)
      if (events.some(e => e.id === route.id)) {
        setAsideTab('activity')
        setFocusEvent({ id: route.id, token: Date.now() })
      } else {
        showNotice('That event is no longer available')
      }
    }
  }, [route, camsLoaded, cameras, historyLoaded, events, showNotice])

  // Bottom bar highlight: has the page been scrolled to the activity? On a
  // phone it starts half-way down the first screen, so "on screen" is not
  // enough — its heading has to have reached the top third.
  useEffect(() => {
    if (isDesktop) return
    let frame = 0
    const update = () => {
      frame = 0
      const top = activityRef.current?.getBoundingClientRect().top
      if (top !== undefined) setInActivity(top < window.innerHeight / 3)
    }
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(update) }
    update()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      cancelAnimationFrame(frame)
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
    }
  }, [isDesktop, camsLoaded])

  const refresh = () => {
    loadCameras()
    refreshSnapshots()
  }

  const openSettings = () => {
    setSettingsUsed(true)
    setSettingsOpen(true)
  }
  const warmSettings = () => { void importSettings().catch(() => {}) }

  const openHaSheet = () => {
    setHaSheetUsed(true)
    setHaSheetOpen(true)
  }

  const chimes = useMemo(
    () => Object.values(deviceStates).filter(d => d.type === 'chime'),
    [deviceStates])

  // The newest event per camera, for "Doorbell rang 4 min ago" on its card.
  const lastEventByDevice = useMemo(() => {
    const latest: Record<string, RingEvent> = {}
    for (const ev of events) {
      const known = latest[ev.device_id]
      if (!known || eventTime(ev) > eventTime(known)) latest[ev.device_id] = ev
    }
    return latest
  }, [events])

  const chimeSection = chimes.length > 0 && (
    <section className="mt-8" aria-label="Chimes">
      <SectionHeading title="Chimes" count={chimes.length} />
      <div className="overflow-hidden rounded-2xl border bg-card shadow-card">
        {chimes.map((chime) => (
          <ChimeCard
            key={chime.id}
            deviceState={chime}
            name={`Chime ${chime.id.slice(-4).toUpperCase()}`}
          />
        ))}
      </div>
    </section>
  )

  const openLiveSetup = useCallback(() => {
    setLiveSetupUsed(true)
    setLiveSetupOpen(true)
  }, [])
  const reloadCameras = useCallback(() => { void loadCameras() }, [loadCameras])

  const cards = cameras.map(cam => (
    <CameraCard
      key={cam.id}
      camera={cam}
      deviceState={cam.device_id ? deviceStates[cam.device_id] : undefined}
      snapshot={cam.device_id ? snapshots[cam.device_id] : undefined}
      expandRequest={expandRequest?.cameraId === cam.id ? expandRequest.token : 0}
      autoStart={autoStart?.cameraId === cam.id ? autoStart.token : 0}
      autoStartEnabled={!!autoStartEnabled}
      lastEvent={cam.device_id ? lastEventByDevice[cam.device_id] : undefined}
      onSetUpLive={openLiveSetup}
      onLiveFailed={reloadCameras}
    />
  ))

  return (
    <div className="min-h-[100dvh]">
      <a href="#activity"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-card focus:px-4 focus:py-2 focus:shadow-pop">
        Skip to activity
      </a>

      {/* Header */}
      <header className="sticky top-0 z-30 border-b bg-background/80 pt-[var(--safe-top)] backdrop-blur-md">
        <div className="relative mx-auto flex h-14 max-w-[1600px] items-center gap-1 px-safe">
          <h1><Wordmark /></h1>
          <span className="flex-1" />
          <HealthIndicator connected={connected} everConnected={everConnected} cameraCount={cameras.length} />
          {isDesktop && <SnoozeButton variant="header" />}
          <ThemeToggle className="hidden sm:inline-flex" />
          <Button size="icon" variant="ghost" className="h-11 w-11 rounded-full lg:h-9 lg:w-9" onClick={refresh}
            disabled={refreshing} title="Refresh cameras" aria-label="Refresh cameras">
            <RefreshCw className={cn('h-[18px] w-[18px]', refreshing && camsLoaded && 'animate-spin')} />
          </Button>
          <Button size="icon" variant="ghost" className="hidden h-9 w-9 rounded-full lg:inline-flex" onClick={openSettings}
            onPointerEnter={warmSettings} onFocus={warmSettings}
            title="Settings" aria-label="Settings">
            <Settings className="h-[18px] w-[18px]" />
          </Button>
        </div>
      </header>

      <div className="mx-auto max-w-[1600px] px-safe pb-[calc(6.5rem+var(--safe-bottom))] pt-4
        lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(360px,420px)] lg:gap-8 lg:pb-10 lg:pt-6">

        <main aria-label="Cameras" className="min-w-0">
          <SnoozeBanner />
          {(cameras.length > 1 || isDesktop) && camsLoaded && cameras.length > 0 && (
            <SectionHeading title="Cameras" count={cameras.length} />
          )}

          {/* A failed load used to look exactly like "no cameras". With cards
              already on screen it is a note above them, not a replacement. */}
          {camError && (
            <div role="alert"
              className="mb-4 flex items-center justify-between gap-3 rounded-2xl bg-destructive/10 px-4 py-3 text-sm text-destructive">
              <span>{camError}</span>
              <Button size="sm" variant="outline" className="h-11 shrink-0 rounded-full px-4" disabled={refreshing}
                onClick={() => loadCameras()}>
                Retry
              </Button>
            </div>
          )}

          {!camsLoaded ? (
            <CameraSkeleton />
          ) : cameras.length === 0 ? (
            !camError && (
              <div className="flex flex-col items-center justify-center gap-3 rounded-2xl border border-dashed px-6 py-14 text-center">
                <span className="flex h-14 w-14 items-center justify-center rounded-2xl bg-muted">
                  <VideoOff className="h-6 w-6 text-muted-foreground" />
                </span>
                <p className="text-base font-semibold">No cameras yet</p>
                <p className="max-w-sm text-sm text-muted-foreground">
                  ring-mqtt announces your cameras once it has connected to Ring. That can take a minute — is it running?
                </p>
                <Button variant="outline" className="mt-1 h-11 rounded-full px-5" disabled={refreshing} onClick={() => loadCameras()}>
                  {refreshing && <Loader2 className="h-4 w-4 animate-spin" />}
                  Check again
                </Button>
              </div>
            )
          ) : cameras.length > 1 && !isDesktop ? (
            // Swipe between cameras on a phone; the next one peeks in at the edge.
            <div className="-mx-4 flex snap-x snap-mandatory gap-3 overflow-x-auto overscroll-x-contain px-4 pb-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
              aria-label="Cameras — swipe for more">
              {cards.map(card => (
                <div key={card.key} className="w-[88%] max-w-md shrink-0 snap-center">{card}</div>
              ))}
            </div>
          ) : (
            <div className={CAMERA_GRID}>{cards}</div>
          )}

          {isDesktop && chimeSection}
        </main>

        {/* Activity: one timeline of rings, motion and their recordings */}
        <aside
          id="activity"
          ref={activityRef}
          aria-label="Activity"
          className={cn(
            'mt-8 scroll-mt-[calc(4.5rem+var(--safe-top))] lg:mt-0',
            'lg:sticky lg:top-[calc(3.5rem+1.5rem)] lg:-mr-2 lg:h-[calc(100dvh-3.5rem-3rem)] lg:overscroll-contain lg:overflow-y-auto lg:pr-2')}
        >
          <div className="mb-3 flex items-center justify-between gap-3">
            <h2 className="text-lg font-semibold tracking-tight">
              {asideTab === 'ha' && isDesktop ? 'Home Assistant' : 'Activity'}
            </h2>
            {isDesktop && (
              <div role="tablist" aria-label="Side panel" className="flex rounded-lg bg-muted p-0.5">
                {([['activity', 'Activity'], ['ha', 'Home Assistant']] as const).map(([key, label]) => (
                  <button key={key} type="button" role="tab" aria-selected={asideTab === key}
                    onClick={() => setAsideTab(key)}
                    className={cn('h-8 rounded-md px-3 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                      asideTab === key ? 'bg-card text-foreground shadow-card' : 'text-muted-foreground hover:text-foreground')}>
                    {label}
                  </button>
                ))}
              </div>
            )}
          </div>
          {isDesktop && asideTab === 'ha' ? (
            <div className="overflow-hidden rounded-2xl border bg-card shadow-card"><HAPanel /></div>
          ) : (
            <Timeline events={events} cameras={cameras} lastEventAt={lastEventAt}
              focusEvent={focusEvent}
              stickyClass={isDesktop ? 'top-0' : HEADER_OFFSET} />
          )}
        </aside>

        {/* Phone: chimes are status, not something to act on — below the activity. */}
        {!isDesktop && chimeSection}
      </div>

      {/* Phone: bottom navigation, where the thumb is */}
      {!isDesktop && (
        <nav aria-label="Sections"
          className="fixed inset-x-0 bottom-0 z-30 border-t bg-background/85 pb-[var(--safe-bottom)] backdrop-blur-md">
          <div className={cn('mx-auto grid max-w-md', snooze.supported ? 'grid-cols-5' : 'grid-cols-4')}>
            <NavButton icon={Video} label="Live" active={!inActivity}
              onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })} />
            <NavButton icon={Clock} label="Activity" active={inActivity}
              onClick={() => activityRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })} />
            {snooze.supported && <SnoozeButton variant="nav" />}
            <NavButton icon={House} label="Home" onClick={openHaSheet} />
            <NavButton icon={Settings} label="Settings" onClick={openSettings} onWarm={warmSettings} />
          </div>
        </nav>
      )}

      {!isDesktop && haSheetUsed && (
        <Suspense fallback={null}>
          <MobilePanel title="Home Assistant" open={haSheetOpen} onOpenChange={setHaSheetOpen}>
            <HAPanel />
          </MobilePanel>
        </Suspense>
      )}

      {/* Toasts: above the bottom bar on a phone, bottom-right on a desktop */}
      <div className="pointer-events-none fixed bottom-[calc(5rem+var(--safe-bottom))] left-[max(0.75rem,var(--safe-left))] right-[max(0.75rem,var(--safe-right))] z-40 flex flex-col items-stretch gap-2
        lg:inset-x-auto lg:bottom-6 lg:right-6 lg:w-[380px]"
        role="status" aria-live="polite">
        {notices.map(notice => (
          <div key={notice.id}
            className="pointer-events-auto flex items-center gap-3 rounded-2xl border bg-elevated px-4 py-3 text-sm shadow-pop animate-rise-in">
            <Info className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
            <span className="flex-1">{notice.text}</span>
          </div>
        ))}
        {toasts.map(event => {
          const isPerson = event.kind === 'motion' && event.person_detected
          const camera = findCamera(cameras, event.device_id)
          const tint = event.kind === 'ding' ? 'bg-primary/10 text-primary'
            : isPerson ? 'bg-person/10 text-person' : 'bg-motion/10 text-motion'
          const Icon = event.kind === 'ding' ? Bell : isPerson ? PersonStanding : Footprints
          // Someone is at the door: one tap to the large live view.
          const watch = event.kind === 'ding' && camera
            ? () => {
                preferredLive.current = camera.id
                setExpandRequest({ cameraId: camera.id, token: Date.now() })
                setHaSheetOpen(false)
                setSettingsOpen(false)
                removeToast(event.id)
              }
            : null
          return (
            <div key={event.id}
              className={cn('pointer-events-auto flex items-stretch rounded-2xl border bg-elevated shadow-pop animate-rise-in',
                event.kind === 'ding' && 'border-primary/40')}>
              <button type="button"
                className="flex min-w-0 flex-1 items-center gap-3 rounded-l-2xl py-3 pl-3 pr-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                title={watch ? 'Watch live' : 'Dismiss'}
                onClick={watch ?? (() => removeToast(event.id))}>
                <span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${tint}`}>
                  <Icon className="h-[18px] w-[18px]" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[15px] font-semibold">
                    {event.kind === 'motion' ? isPerson ? 'Person detected' : 'Motion detected' : 'Doorbell rang'}
                  </span>
                  <span className="block truncate text-[13px] text-muted-foreground">
                    {camera?.name ?? event.device_id}
                    {watch && <span className="font-medium text-primary"> · Tap to watch live</span>}
                  </span>
                </span>
              </button>
              <button type="button" aria-label="Dismiss notification" title="Dismiss"
                className="flex w-12 shrink-0 items-center justify-center rounded-r-2xl text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                onClick={() => removeToast(event.id)}>
                <X className="h-4 w-4" />
              </button>
            </div>
          )
        })}
      </div>

      {settingsUsed && (
        <Suspense fallback={null}>
          <SettingsSheet
            open={settingsOpen}
            onOpenChange={setSettingsOpen}
            onCamerasChanged={loadCameras}
            onSaved={saved => {
              if (saved.live_autostart !== undefined) setAutoStartEnabled(saved.live_autostart)
            }}
            cameras={cameras}
          />
        </Suspense>
      )}

      {liveSetupUsed && (
        <Suspense fallback={null}>
          <LiveSetupSheet open={liveSetupOpen} onOpenChange={setLiveSetupOpen}
            onDone={reloadCameras} />
        </Suspense>
      )}
    </div>
  )
}


function SectionHeading({ title, count }: { title: string; count?: number }) {
  return (
    <div className="mb-3 flex items-baseline justify-between">
      <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
      {count != null && <span className="text-sm text-muted-foreground tabular-nums">{count}</span>}
    </div>
  )
}

function CameraSkeleton() {
  return (
    <div className="overflow-hidden rounded-2xl border bg-card shadow-card" role="status" aria-label="Loading cameras">
      <div className="aspect-video animate-pulse bg-muted" />
      <div className="space-y-2 px-4 py-4">
        <div className="h-4 w-32 animate-pulse rounded bg-muted" />
        <div className="h-3 w-48 animate-pulse rounded bg-muted" />
      </div>
    </div>
  )
}

function NavButton({ icon: Icon, label, active = false, onClick, onWarm }: {
  icon: typeof Video
  label: string
  active?: boolean
  onClick: () => void
  onWarm?: () => void
}) {
  return (
    <button type="button" onClick={onClick} onPointerDown={onWarm}
      aria-current={active ? 'true' : undefined}
      className={cn(
        'flex min-h-[56px] flex-col items-center justify-center gap-1 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:text-foreground',
        active ? 'text-primary' : 'text-muted-foreground active:text-foreground')}>
      <Icon className="h-[22px] w-[22px]" strokeWidth={active ? 2.25 : 1.75} />
      {label}
    </button>
  )
}
