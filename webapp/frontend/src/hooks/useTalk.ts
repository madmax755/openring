import { useCallback, useEffect, useRef, useState } from 'react'
import { useLatest } from '@/hooks/useLatest'
import type { LiveMic } from '@/lib/ringLive'

/**
 * Two-way talk: the browser's microphone, sent to the doorbell's speaker.
 *
 * The microphone is added to the live view's own connection (`link`, go2rtc's
 * Ring source, lib/ringLive.ts) on the first press: one renegotiation, no
 * second connection, so talking starts at once and the visitor is heard
 * through the live view that is already playing. Later presses only switch
 * the track on and off; between presses nothing is sent.
 *
 * The microphone itself stays open between presses and is released after
 * TALK_IDLE_CLOSE_MS (the browser's recording indicator goes off).
 */

export type TalkPhase = 'idle' | 'starting' | 'connecting' | 'live' | 'error'

export type TalkProblem = 'insecure' | 'unsupported' | 'denied' | 'no-mic' | 'failed'

/** The microphone stays open this long after the button is let go: answering
 *  a visitor is a few short turns. */
export const TALK_IDLE_CLOSE_MS = 20_000
/** One press may transmit this long before it is released for the user. */
export const TALK_MAX_TRANSMIT_MS = 60_000
/** One microphone session never outlasts this. */
export const TALK_MAX_SESSION_MS = 4 * 60_000

/** Optional in practice, whatever lib.dom says: older browsers lack both. */
function mediaDevices(): Partial<MediaDevices> | undefined {
  return navigator.mediaDevices
}

export function micAvailability(): TalkProblem | null {
  if (typeof window === 'undefined') return 'unsupported'
  // Browsers only offer the microphone to secure pages (HTTPS or localhost).
  if (!window.isSecureContext) return 'insecure'
  if (!mediaDevices()?.getUserMedia || typeof RTCPeerConnection === 'undefined') {
    return 'unsupported'
  }
  return null
}

export const PROBLEM_TEXT: Record<TalkProblem, string> = {
  insecure:
    'Talking needs a secure connection. Open openring over HTTPS (for example through tailscale serve) to use the microphone.',
  unsupported: 'This browser cannot send microphone audio.',
  denied: 'Microphone access was blocked. Allow it for this site in the browser settings, then try again.',
  'no-mic': 'No microphone was found on this device.',
  failed: 'Could not connect to the doorbell speaker.',
}

interface Session {
  track: MediaStreamTrack
  timers: ReturnType<typeof setTimeout>[]
}

/** @param link The live view's connection; null while there is none. */
export function useTalk(link: LiveMic | null) {
  const [phase, setPhase] = useState<TalkPhase>('idle')
  const [transmitting, setTransmitting] = useState(false)
  const [problem, setProblem] = useState<TalkProblem | null>(() => micAvailability())
  const [detail, setDetail] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const session = useRef<Session | null>(null)
  const starting = useRef<Promise<Session | null> | null>(null)
  const wantTransmit = useRef(false)
  const idleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const transmitTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const playbackGen = useRef(0)
  const [playing, setPlaying] = useState(false)
  const mounted = useRef(true)
  const linkRef = useLatest(link)

  const end = useCallback(
    (reason?: string) => {
      clearTimeout(idleTimer.current)
      clearTimeout(transmitTimer.current)
      playbackGen.current += 1
      wantTransmit.current = false
      const s = session.current
      session.current = null
      starting.current = null
      if (s) {
        s.timers.forEach(clearTimeout)
        s.track.stop() // the browser's mic indicator goes off
      }
      linkRef.current?.send(null).catch(() => {
        /* the live view has ended */
      })
      if (!mounted.current) return
      setPlaying(false)
      setTransmitting(false)
      setPhase(p => (p === 'error' ? p : 'idle'))
      if (reason) setNotice(reason)
    },
    [linkRef],
  )

  const fail = useCallback(
    (kind: TalkProblem, message?: string) => {
      end()
      if (!mounted.current) return
      setProblem(kind)
      setDetail(message ?? null)
      setPhase('error')
    },
    [end],
  )

  const applyTransmit = useCallback(() => {
    const s = session.current
    const on = wantTransmit.current && !!s
    if (s) {
      s.track.enabled = on
      linkRef.current?.send(on ? s.track : null).catch(() => {
        /* the live view has ended */
      })
    }
    setTransmitting(on)
  }, [linkRef])

  const open = useCallback(async (): Promise<Session | null> => {
    const unavailable = micAvailability()
    if (unavailable) {
      fail(unavailable)
      return null
    }
    const live = linkRef.current
    if (!live) {
      fail('failed', 'The live view is not connected.')
      return null
    }

    setPhase('starting')
    setProblem(null)
    setDetail(null)
    setNotice(null)
    let media: MediaStream
    try {
      media = await navigator.mediaDevices.getUserMedia({
        // The phone's speaker plays the visitor while its microphone listens:
        // without echo cancellation the doorbell would hear itself.
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
    } catch (e) {
      const name = e instanceof DOMException ? e.name : ''
      fail(
        name === 'NotAllowedError' || name === 'SecurityError'
          ? 'denied'
          : name === 'NotFoundError' || name === 'OverconstrainedError'
            ? 'no-mic'
            : 'failed',
        e instanceof Error ? e.message : undefined,
      )
      return null
    }
    const track = media.getAudioTracks()[0]
    if (!track) {
      fail('no-mic')
      return null
    }
    // Muted until the button is held: the session is opened by the first
    // press, but nothing is sent between presses.
    track.enabled = false
    // Unmounted, or ended meanwhile (end() clears `starting`). A function, as
    // both refs can change during every await above.
    const abandoned = () => !mounted.current || !starting.current
    if (abandoned()) {
      track.stop()
      return null
    }

    setPhase('connecting')
    try {
      await live.attach(track)
    } catch (e) {
      track.stop()
      fail('failed', e instanceof Error ? e.message : undefined)
      return null
    }
    if (abandoned()) {
      track.stop()
      return null
    }
    const s: Session = { track, timers: [] }
    session.current = s
    s.timers.push(
      setTimeout(() => {
        if (session.current === s) end('Talk ended after 4 minutes. Press again to keep talking.')
      }, TALK_MAX_SESSION_MS),
    )
    setPhase('live')
    return s
  }, [fail, end, linkRef])

  const scheduleIdleClose = useCallback(() => {
    clearTimeout(idleTimer.current)
    idleTimer.current = setTimeout(() => end(), TALK_IDLE_CLOSE_MS)
  }, [end])

  const stopPlayback = useCallback(() => {
    playbackGen.current += 1
    setPlaying(false)
    if (!wantTransmit.current) {
      linkRef.current?.send(null).catch(() => {
        /* the live view has ended */
      })
    }
  }, [linkRef])

  /** Send a pre-recorded clip through the doorbell. Stops the microphone first. */
  const playTrack = useCallback(
    async (track: MediaStreamTrack) => {
      const live = linkRef.current
      if (!live) throw new Error('The live view is not connected.')
      playbackGen.current += 1
      const gen = playbackGen.current
      wantTransmit.current = false
      clearTimeout(transmitTimer.current)
      applyTransmit()
      setNotice(null)
      setProblem(null)
      setPlaying(true)
      try {
        await live.attach(track)
        if (gen !== playbackGen.current) return
        await live.send(track)
      } catch (e) {
        if (gen === playbackGen.current) setPlaying(false)
        throw e
      }
    },
    [applyTransmit, linkRef],
  )

  /** Start transmitting, opening the session first if needed. */
  const press = useCallback(() => {
    if (micAvailability()) {
      setProblem(micAvailability())
      setPhase('error')
      return
    }
    playbackGen.current += 1
    setPlaying(false)
    clearTimeout(idleTimer.current)
    wantTransmit.current = true
    clearTimeout(transmitTimer.current)
    transmitTimer.current = setTimeout(() => {
      wantTransmit.current = false
      applyTransmit()
      setNotice('Microphone released after a minute. Press again to keep talking.')
      scheduleIdleClose()
    }, TALK_MAX_TRANSMIT_MS)
    if (session.current) {
      applyTransmit()
      return
    }
    if (!starting.current) {
      const pending = open()
      starting.current = pending
      const transmitOnceOpen = async () => {
        const s = await pending
        if (s && starting.current === pending) applyTransmit()
      }
      void transmitOnceOpen()
    }
  }, [open, applyTransmit, scheduleIdleClose])

  /** Stop transmitting; the microphone is released after TALK_IDLE_CLOSE_MS. */
  const release = useCallback(() => {
    if (!wantTransmit.current) return
    wantTransmit.current = false
    clearTimeout(transmitTimer.current)
    applyTransmit()
    if (session.current || starting.current) scheduleIdleClose()
  }, [applyTransmit, scheduleIdleClose])

  const toggle = useCallback(() => {
    if (wantTransmit.current) release()
    else press()
  }, [press, release])

  const reset = useCallback(() => {
    end()
    setProblem(micAvailability())
    setDetail(null)
    setPhase('idle')
  }, [end])

  // Closing the view, switching camera, a new live connection or leaving the
  // page ends the session.
  useEffect(() => {
    mounted.current = true
    const onHide = () => end()
    window.addEventListener('pagehide', onHide)
    return () => {
      window.removeEventListener('pagehide', onHide)
      mounted.current = false
      end()
    }
    // `link` is deliberate: a new live connection ends the session (the cleanup).
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- see above
  }, [link, end])

  return {
    phase,
    transmitting,
    playing,
    problem,
    detail,
    notice,
    press,
    release,
    toggle,
    end,
    reset,
    playTrack,
    stopPlayback,
  }
}

export type TalkHandle = ReturnType<typeof useTalk>
