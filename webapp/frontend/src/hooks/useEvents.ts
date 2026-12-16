import { useEffect, useState } from 'react'
import { useLatest } from '@/hooks/useLatest'
import { isRecord } from '@/lib/guards'
import type { DeviceState, DeviceStates, RingEvent, StreamStatus, StreamStatuses } from '@/types'

export interface EventHandlers {
  onEvent?: (event: RingEvent) => void
  /**
   * A camera published a new snapshot. `takenAt` is null when the time is not
   * known — see snapshotTime() below.
   */
  onSnapshot?: (deviceId: string, version: number, takenAt: number | null) => void
  /** The socket is open again after having been open before. */
  onReconnect?: () => void
  /** A connection attempt was refused outright — possibly the session expired. */
  onConnectFailed?: () => void
}

const RECONNECT_MIN_MS = 3_000
const RECONNECT_MAX_MS = 30_000
// Every open socket is a client the Pi serialises each update for. A tab left
// in the background does not need them; it catches up from the `history` and
// `device_states` messages the server sends on every (re)connect.
const HIDDEN_CLOSE_MS = 60_000
const MAX_EVENTS = 100

const STREAM_STATUSES: ReadonlySet<string> = new Set(['inactive', 'activating', 'active', 'failed'])
const isStreamStatus = (value: unknown): value is StreamStatus =>
  typeof value === 'string' && STREAM_STATUSES.has(value)

// The socket's payloads come from this app's own backend, so beyond what the
// code below relies on (an object, an event's id) their shape is trusted.
const isRingEvent = (value: unknown): value is RingEvent =>
  isRecord(value) && typeof value.id === 'string' && value.id !== ''
const isRingEventList = (value: unknown): value is RingEvent[] => Array.isArray(value)
const isDeviceState = (value: unknown): value is DeviceState => isRecord(value)
const isDeviceStates = (value: unknown): value is DeviceStates => isRecord(value)

/**
 * When a snapshot was taken. The message carries only an opaque version, so:
 * a version that is plainly a Unix timestamp is used as one; otherwise the
 * arrival time counts — except right after connecting, where a server that
 * announces its cached snapshots would make week-old images look brand new.
 */
function snapshotTime(version: number, openedAt: number): number | null {
  if (version > 1e12 && version < 1e14) return version // ms
  if (version > 1e9 && version < 1e11) return version * 1000 // s
  return Date.now() - openedAt > 3_000 ? Date.now() : null
}

export function useEvents(handlers: EventHandlers = {}) {
  const [events, setEvents] = useState<RingEvent[]>([])
  const [deviceStates, setDeviceStates] = useState<DeviceStates>({})
  const [streamStatuses, setStreamStatuses] = useState<StreamStatuses>({})
  // The server's event history has arrived at least once: from then on, an
  // event id that is not in the list really is unknown (deep links).
  const [historyLoaded, setHistoryLoaded] = useState(false)
  const [connected, setConnected] = useState(false)
  // Read through a ref so the socket is not torn down whenever the caller
  // re-renders with new closures.
  const handlersRef = useLatest(handlers)

  useEffect(() => {
    let ws: WebSocket | null = null
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined
    let hiddenTimer: ReturnType<typeof setTimeout> | undefined
    let retryDelay = RECONNECT_MIN_MS
    let everOpened = false
    let hiddenSince = 0
    // onclose fires *after* the cleanup below has already cleared the timer, so
    // without this flag every unmount leaves an orphan reconnect behind — one
    // zombie socket per unmount, and two on every StrictMode double-mount.
    let closed = false

    function handleMessage(raw: unknown, openedAt: number) {
      let payload: unknown
      try {
        payload = JSON.parse(String(raw))
      } catch {
        return
      }
      if (!isRecord(payload)) return
      const msg = payload

      if (msg.type === 'history') {
        if (isRingEventList(msg.data)) {
          setEvents(msg.data)
          setHistoryLoaded(true)
        }
      } else if (msg.type === 'event') {
        const event = msg.data
        if (!isRingEvent(event)) return
        // De-duplicated: an event can arrive both live and in the `history`
        // of a reconnect that raced it.
        setEvents(prev => [event, ...prev.filter(e => e.id !== event.id)].slice(0, MAX_EVENTS))
        handlersRef.current.onEvent?.(event)
      } else if (msg.type === 'event_update') {
        // The same event, now with more to it: its thumbnail, or a later part
        // of the visit (the ring after the motion). Replaced in place; an
        // event this page never saw is not added — it is either older than
        // the list or arrives with the next history.
        const event = msg.data
        if (!isRingEvent(event)) return
        setEvents(prev => {
          const index = prev.findIndex(e => e.id === event.id)
          if (index === -1) return prev
          const next = prev.slice()
          next[index] = { ...prev[index], ...event }
          return next
        })
        // The visit became more important (motion → ring): as much news as
        // a new event, so the toast and the clip re-reads follow it.
        if (msg.escalated === true) handlersRef.current.onEvent?.(event)
      } else if (msg.type === 'device_states') {
        if (isDeviceStates(msg.data)) setDeviceStates(msg.data)
      } else if (msg.type === 'device_state') {
        const state = msg.data
        if (typeof msg.device_id !== 'string' || !isDeviceState(state)) return
        const id = msg.device_id
        setDeviceStates(prev => ({ ...prev, [id]: state }))
      } else if (msg.type === 'stream_statuses') {
        if (!msg.data || typeof msg.data !== 'object') return
        const next: StreamStatuses = {}
        for (const [id, status] of Object.entries(msg.data)) {
          if (isStreamStatus(status)) next[id] = status
        }
        setStreamStatuses(next)
      } else if (msg.type === 'stream_status') {
        if (typeof msg.device_id !== 'string' || !isStreamStatus(msg.status)) return
        const id = msg.device_id
        const status = msg.status
        setStreamStatuses(prev => (prev[id] === status ? prev : { ...prev, [id]: status }))
      } else if (msg.type === 'snapshot') {
        if (typeof msg.device_id !== 'string' || !msg.device_id) return
        const parsed = Number(msg.version)
        // Without a usable version the URL still has to change, or the image
        // element would keep showing what it already has.
        const version = Number.isFinite(parsed) ? parsed : Date.now()
        handlersRef.current.onSnapshot?.(
          msg.device_id,
          version,
          Number.isFinite(parsed) ? snapshotTime(parsed, openedAt) : null,
        )
      }
    }

    // Hidden for long enough that the socket is (to be) closed on purpose.
    // The elapsed-time test covers background tabs whose timer never fired.
    let parkedByTimer = false
    const parked = () =>
      document.hidden && (parkedByTimer || (hiddenSince > 0 && Date.now() - hiddenSince >= HIDDEN_CLOSE_MS))

    function connect() {
      clearTimeout(reconnectTimer)
      if (closed || ws || parked()) return
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
      const socket = new WebSocket(`${proto}//${location.host}/ws/events`)
      ws = socket
      let opened = false
      let openedAt = 0

      // Every handler ignores a socket that is no longer `ws`: one dropped as
      // stale (see onVisibility) still closes, but must not touch the state.
      socket.addEventListener('open', () => {
        if (ws !== socket) return
        opened = true
        openedAt = Date.now()
        retryDelay = RECONNECT_MIN_MS
        setConnected(true)
        if (everOpened) handlersRef.current.onReconnect?.()
        everOpened = true
      })
      socket.addEventListener('message', e => {
        if (ws === socket) handleMessage(e.data, openedAt)
      })

      const ping = setInterval(() => {
        if (socket.readyState === WebSocket.OPEN) socket.send('ping')
      }, 30000)

      socket.addEventListener('close', () => {
        clearInterval(ping)
        if (ws !== socket) return // replaced by a newer socket; nothing to do
        ws = null
        if (closed) return
        setConnected(false)
        // Unknown from here on. A stale `active` would promise an instant
        // start ("Live now") that may no longer be true.
        setStreamStatuses({})
        // The server refuses the handshake when the session is no longer
        // valid. Let the app check, instead of retrying forever behind an
        // "Offline" label nobody can act on.
        if (!opened) handlersRef.current.onConnectFailed?.()
        // Closed for being hidden: the visibility handler reconnects.
        if (parked()) return
        reconnectTimer = setTimeout(connect, retryDelay)
        // Back off: a Pi that is rebooting does not need a knock every 3 s
        // from every open tab.
        retryDelay = Math.min(retryDelay * 2, RECONNECT_MAX_MS)
      })
    }

    function onVisibility() {
      clearTimeout(hiddenTimer)
      if (document.hidden) {
        hiddenSince = Date.now()
        hiddenTimer = setTimeout(() => {
          parkedByTimer = true
          ws?.close()
        }, HIDDEN_CLOSE_MS)
        return
      }
      parkedByTimer = false
      const away = hiddenSince ? Date.now() - hiddenSince : 0
      hiddenSince = 0
      if (away >= HIDDEN_CLOSE_MS && ws) {
        // Background timers are throttled or frozen, so the close above may
        // never have run — and a socket that slept through a phone's standby
        // is often dead without having noticed. Start clean.
        // Its handlers go quiet as soon as it is no longer `ws`.
        const stale = ws
        ws = null
        stale.close()
        setConnected(false)
        setStreamStatuses({})
      }
      if (!ws) {
        retryDelay = RECONNECT_MIN_MS
        connect()
      }
    }

    // Back on the network: do not sit out the rest of a 30 s back-off.
    function onOnline() {
      if (!ws && !document.hidden) {
        retryDelay = RECONNECT_MIN_MS
        connect()
      }
    }

    connect()
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('online', onOnline)
    return () => {
      closed = true
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('online', onOnline)
      clearTimeout(reconnectTimer)
      clearTimeout(hiddenTimer)
      ws?.close()
    }
  }, [handlersRef])

  return { events, deviceStates, streamStatuses, connected, historyLoaded }
}
