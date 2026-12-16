import type { Camera, LiveState } from '@/types'

/**
 * Events and clips name a camera by its Ring device id; older data used the
 * go2rtc stream name. Accept any of them.
 */
export function findCamera(cameras: Camera[], id: string): Camera | undefined {
  return cameras.find(c => c.device_id === id || c.id === id || c.stream === id)
}

export function cameraName(cameras: Camera[], id: string): string {
  return findCamera(cameras, id)?.name ?? id
}

/**
 * Carries over the previous objects for cameras that did not change, so a
 * refresh that brings nothing new does not re-render every (memoised) card.
 */
export function mergeCameras(previous: Camera[], next: Camera[]): Camera[] {
  const byId = new Map(previous.map(c => [c.id, c]))
  const merged = next.map(cam => {
    const old = byId.get(cam.id)
    const same =
      old &&
      old.name === cam.name &&
      old.stream === cam.stream &&
      (old.device_id ?? null) === (cam.device_id ?? null) &&
      Boolean(old.has_snapshot) === Boolean(cam.has_snapshot) &&
      (old.snapshot_version ?? null) === (cam.snapshot_version ?? null) &&
      (old.live ?? null) === (cam.live ?? null)
    return same ? old : cam
  })
  const unchanged = merged.length === previous.length && merged.every((c, i) => c === previous[i])
  return unchanged ? previous : merged
}

/** Where a camera's live view stands. An older backend does not say; it can only have meant "plays". */
export function liveState(camera: Camera): LiveState {
  return camera.live ?? 'ready'
}

/** The cameras whose live view can start, in dashboard order. */
export function readyCameraIds(cameras: Camera[]): string[] {
  return cameras.filter(c => liveState(c) === 'ready').map(c => c.id)
}

/**
 * The camera whose live view the dashboard starts by itself, from those that
 * can play (`readyIds`): the one a link or notification asked for last, if it
 * is among them, otherwise the first.
 */
export function autoStartCamera(readyIds: string[], preferred: string | null): string | null {
  if (preferred !== null && readyIds.includes(preferred)) return preferred
  return readyIds[0] ?? null
}
