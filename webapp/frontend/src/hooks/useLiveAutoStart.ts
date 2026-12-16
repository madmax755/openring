import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '@/lib/api'
import { takeBoot } from '@/lib/boot'
import { autoStartCamera, readyCameraIds } from '@/lib/cameras'
import { useDocumentVisible } from '@/lib/time'
import type { Camera, Settings } from '@/types'

export interface AutoStartRequest {
  cameraId: string
  token: number
}

/**
 * Auto-start: whenever the dashboard is visible — opened, or shown again
 * after the tab was in the background (where the card stops its live view
 * after 30 s) — start ONE live view: the camera a link or notification
 * named, otherwise the first that can play. Each live view is a Ring session
 * that wakes a battery doorbell and keeps it awake, so several cameras are
 * never started at once; the others start with a tap. A deep link waiting
 * for the camera list (`linkPending`) goes first: it opens its own camera large.
 */
export function useLiveAutoStart(cameras: Camera[], camsLoaded: boolean, linkPending: boolean) {
  const visible = useDocumentVisible()
  // Settings → Start live view automatically; null until known, so a live
  // view the user turned off is never started "just in case".
  const [enabled, setEnabled] = useState<boolean | null>(null)
  // "Start this camera's live view", whenever the dashboard is (again) shown.
  const [request, setRequest] = useState<AutoStartRequest | null>(null)
  // The camera the user last asked for by a link or a notification: it is the
  // one started again when they come back, not the first one.
  const preferred = useRef<string | null>(null)
  const prefer = useCallback((cameraId: string) => {
    preferred.current = cameraId
  }, [])

  // Whether to start a live view by itself. Asked for by index.html already;
  // a failure falls back on the default (on).
  useEffect(() => {
    let cancelled = false
    const load = async () => {
      let on = true
      try {
        const settings = await takeBoot('settings', () => api.get<Settings>('/api/settings'))
        on = settings.live_autostart ?? true
      } catch {
        /* the default */
      }
      if (!cancelled) setEnabled(on)
    }
    void load()
    return () => {
      cancelled = true
    }
  }, [])

  // As a string, so a camera list refresh that changes nothing relevant does
  // not count as a reason to start again.
  const readyIds = readyCameraIds(cameras).join('\n')
  useEffect(() => {
    if (!enabled || !visible || !camsLoaded || linkPending) return
    const id = autoStartCamera(readyIds ? readyIds.split('\n') : [], preferred.current)
    if (id !== null) setRequest({ cameraId: id, token: Date.now() })
  }, [enabled, visible, camsLoaded, linkPending, readyIds])

  return { autoStart: request, autoStartEnabled: enabled, setAutoStartEnabled: setEnabled, prefer }
}
