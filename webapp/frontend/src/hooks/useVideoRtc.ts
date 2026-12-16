import { useEffect, useState } from 'react'
import type { EffectCleanup } from '@/lib/utils'

let registration: Promise<boolean> | null = null

// Held in a variable, not inlined: the script is served at runtime by the
// backend's go2rtc proxy and does not exist on disk, so a literal specifier
// would fail Vite's static import analysis at build time.
const VIDEO_RTC_URL = '/proxy/go2rtc/video-rtc.js'

/**
 * Loads go2rtc's video-rtc.js and registers its <video-rtc> custom element.
 *
 * go2rtc ships video-rtc.js as a module that only *exports* the VideoRTC class;
 * the customElements.define() call lives in its separate video-stream.js. Just
 * injecting the script therefore left <video-rtc> permanently unregistered, so
 * every player silently fell back to MJPEG and WebRTC never ran at all.
 */
function isElementClass(value: unknown): value is CustomElementConstructor {
  return typeof value === 'function'
}

function registerVideoRtc(): Promise<boolean> {
  registration ??= import(/* @vite-ignore */ VIDEO_RTC_URL)
    .then((mod: Record<string, unknown>) => {
      const VideoRTC = mod.VideoRTC ?? mod.default
      if (!isElementClass(VideoRTC)) throw new Error('video-rtc.js exported no VideoRTC class')
      if (!customElements.get('video-rtc')) customElements.define('video-rtc', VideoRTC)
      return true
    })
    .catch((err: unknown) => {
      console.error('go2rtc video-rtc.js could not be loaded:', err)
      registration = null // allow a retry on the next mount
      return false
    })
  return registration
}

/**
 * Fetches the player ahead of time. It used to be requested on the first click
 * of "start stream", putting a round trip through the go2rtc proxy in front of
 * a start that already waits for a battery camera to wake. A failure here is
 * not final — the next player mount simply tries again.
 */
export function preloadVideoRtc() {
  void registerVideoRtc()
}

export type VideoRtcState = 'loading' | 'ready' | 'failed'

/**
 * 'loading' is a state of its own: callers used to treat "not ready yet" as
 * "unavailable" and start the MJPEG fallback for the split second before the
 * script arrived — and that fallback request outlived the switch to WebRTC.
 */
export function useVideoRtc(): VideoRtcState {
  const [state, setState] = useState<VideoRtcState>(() =>
    typeof customElements !== 'undefined' && customElements.get('video-rtc') !== undefined
      ? 'ready'
      : 'loading',
  )

  useEffect((): EffectCleanup => {
    if (state !== 'loading') return undefined
    let cancelled = false
    const load = async () => {
      const ok = await registerVideoRtc()
      if (!cancelled) setState(ok ? 'ready' : 'failed')
    }
    void load()
    return () => {
      cancelled = true
    }
  }, [state])

  return state
}
