import { useCallback, useEffect, useRef, useState } from 'react'
import { isRecord } from '@/lib/guards'
import { PC_CONFIG, type LiveMic } from '@/lib/ringLive'

/**
 * Two-way talk: the browser's microphone, sent to the doorbell's speaker.
 *
 * With a live view that plays through go2rtc's Ring connection (`link`), the
 * microphone is added to that connection on the first press (lib/ringLive.ts):
 * no second connection, so talking starts at once. Otherwise — the live view
 * fell back to ring-mqtt, or adding the microphone failed — one WebSocket
 * (/ws/talk → go2rtc's `<stream>_ring` Ring source) and one RTCPeerConnection
 * carrying a single send-only Opus track are opened on the first press and
 * closed again shortly after the last release. Nothing is received on that
 * one: the visitor is heard through the live view that is already playing.
 *
 * Either way the microphone stays open between presses and is released after
 * TALK_IDLE_CLOSE_MS; between presses nothing is sent.
 *
 * go2rtc's own player (video-rtc.js) can request the microphone too, but it
 * swallows getUserMedia errors (an offer without a mic then fails with "codecs
 * not matched"), reconnects by itself, and only finishes setting up once a
 * video track plays — none of which suits a talk button. This speaks the same
 * signalling protocol (webrtc/offer, webrtc/answer, webrtc/candidate).
 */

export type TalkPhase = 'idle' | 'starting' | 'connecting' | 'live' | 'error'

export type TalkProblem = 'insecure' | 'unsupported' | 'denied' | 'no-mic' | 'failed'

/** The session stays up this long after the button is let go: answering a
 *  visitor is a few short turns, and each new session costs a Ring wake-up. */
export const TALK_IDLE_CLOSE_MS = 20_000
/** One press may transmit this long before it is released for the user. */
export const TALK_MAX_TRANSMIT_MS = 60_000
/** A whole session never outlasts this (the server enforces 300 s too). */
export const TALK_MAX_SESSION_MS = 4 * 60_000
/** go2rtc answers only once Ring's session is up, which includes waking a
 *  battery doorbell; the backend allows 90 s. */
export const TALK_CONNECT_TIMEOUT_MS = 60_000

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
  /** Whether the doorbell hears the microphone now. */
  transmit(on: boolean): void
  close(): void
  timers: ReturnType<typeof setTimeout>[]
}

/**
 * @param link The ring-source live view's connection, when the live view
 *   plays through go2rtc's Ring source; null when it plays from ring-mqtt.
 */
export function useTalk(stream: string, link: LiveMic | null = null) {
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
  const mounted = useRef(true)
  // Adding the microphone to the live connection failed once: use a
  // connection of its own from then on, for as long as this live view lasts.
  const linkFailed = useRef(false)

  const end = useCallback((reason?: string) => {
    clearTimeout(idleTimer.current)
    clearTimeout(transmitTimer.current)
    wantTransmit.current = false
    const s = session.current
    session.current = null
    starting.current = null
    if (s) {
      s.timers.forEach(clearTimeout)
      s.close()
      s.track.stop() // the browser's mic indicator goes off
    }
    if (!mounted.current) return
    setTransmitting(false)
    setPhase(p => (p === 'error' ? p : 'idle'))
    if (reason) setNotice(reason)
  }, [])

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
    if (s) s.transmit(on)
    setTransmitting(on)
  }, [])

  /** The microphone on the live view's own connection. */
  const openOnLiveView = useCallback(
    async (live: LiveMic, track: MediaStreamTrack): Promise<Session | null> => {
      const s: Session = {
        track,
        timers: [],
        transmit: on => {
          track.enabled = on
          live.send(on ? track : null).catch(() => {
            /* the live view has ended */
          })
        },
        close: () => {
          live.send(null).catch(() => {
            /* the live view has ended */
          })
        },
      }
      setPhase('connecting')
      try {
        await live.attach(track)
      } catch (e) {
        console.warn('Talk: could not add the microphone to the live view; using a connection of its own.', e)
        linkFailed.current = true
        return null
      }
      if (!mounted.current || !starting.current) {
        s.close()
        track.stop()
        return null
      }
      session.current = s
      s.timers.push(
        setTimeout(() => {
          if (session.current === s) end('Talk ended after 4 minutes. Press again to keep talking.')
        }, TALK_MAX_SESSION_MS),
      )
      setPhase('live')
      return s
    },
    [end],
  )

  const open = useCallback(async (): Promise<Session | null> => {
    const unavailable = micAvailability()
    if (unavailable) {
      fail(unavailable)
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

    if (link && !linkFailed.current) {
      const s = await openOnLiveView(link, track)
      if (s) return s
      if (abandoned()) {
        track.stop()
        return null
      }
      // Fall through: a connection of its own, as with a ring-mqtt live view.
    }

    const pc = new RTCPeerConnection(PC_CONFIG)
    pc.addTransceiver(track, { direction: 'sendonly' })
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const ws = new WebSocket(`${proto}//${location.host}/ws/talk?src=${encodeURIComponent(stream)}`)
    const s: Session = {
      track,
      timers: [],
      transmit: on => {
        track.enabled = on
      },
      close: () => {
        try {
          pc.close()
        } catch {
          /* already closed */
        }
        try {
          ws.close()
        } catch {
          /* already closed */
        }
      },
    }
    session.current = s
    setPhase('connecting')

    const send = (msg: unknown) => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg))
    }
    pc.addEventListener('icecandidate', ev => {
      send({ type: 'webrtc/candidate', value: ev.candidate ? ev.candidate.candidate : '' })
    })
    pc.addEventListener('connectionstatechange', () => {
      if (session.current !== s) return
      if (pc.connectionState === 'connected') {
        setPhase('live')
        applyTransmit()
      } else if (pc.connectionState === 'failed') {
        fail('failed', 'The connection to the doorbell was lost.')
      } else if (pc.connectionState === 'disconnected') {
        // Often recovers by itself; 'failed' follows if it does not.
      }
    })
    const sendOffer = async () => {
      try {
        const offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        send({ type: 'webrtc/offer', value: offer.sdp })
      } catch (e) {
        fail('failed', e instanceof Error ? e.message : undefined)
      }
    }
    ws.addEventListener('open', () => {
      void sendOffer()
    })
    ws.addEventListener('message', ev => {
      if (session.current !== s || typeof ev.data !== 'string') return
      let msg: unknown
      try {
        msg = JSON.parse(ev.data)
      } catch {
        return
      }
      if (!isRecord(msg)) return
      const value = typeof msg.value === 'string' ? msg.value : undefined
      if (msg.type === 'webrtc/answer' && value) {
        pc.setRemoteDescription({ type: 'answer', sdp: value }).catch((e: unknown) => {
          fail('failed', e instanceof Error ? e.message : undefined)
        })
      } else if (msg.type === 'webrtc/candidate' && value) {
        pc.addIceCandidate({ candidate: value, sdpMid: '0' }).catch(() => {
          /* ignore one bad candidate */
        })
      } else if (msg.type === 'error') {
        fail('failed', value)
      }
    })
    ws.addEventListener('close', () => {
      // Signalling is done once connected; before that a close is a failure.
      if (session.current === s && pc.connectionState !== 'connected') {
        fail('failed', 'The talk connection was closed.')
      }
    })
    s.timers.push(
      setTimeout(() => {
        if (session.current === s && pc.connectionState !== 'connected') {
          fail('failed', 'The doorbell did not answer in time.')
        }
      }, TALK_CONNECT_TIMEOUT_MS),
      setTimeout(() => {
        if (session.current === s) end('Talk ended after 4 minutes. Press again to keep talking.')
      }, TALK_MAX_SESSION_MS),
    )
    return s
  }, [stream, link, openOnLiveView, fail, end, applyTransmit])

  const scheduleIdleClose = useCallback(() => {
    clearTimeout(idleTimer.current)
    idleTimer.current = setTimeout(() => end(), TALK_IDLE_CLOSE_MS)
  }, [end])

  /** Start transmitting, opening the session first if needed. */
  const press = useCallback(() => {
    if (micAvailability()) {
      setProblem(micAvailability())
      setPhase('error')
      return
    }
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

  /** Stop transmitting; the session closes after TALK_IDLE_CLOSE_MS. */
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

  // Closing the view, switching camera or leaving the page ends the session,
  // and so does the live view changing connection (it fell back to ring-mqtt).
  useEffect(() => {
    mounted.current = true
    linkFailed.current = false
    const onHide = () => end()
    window.addEventListener('pagehide', onHide)
    return () => {
      window.removeEventListener('pagehide', onHide)
      mounted.current = false
      end()
    }
    // `stream` and `link` are deliberate: switching camera, or the live view
    // changing connection, ends the session (the cleanup).
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- see above
  }, [stream, link, end])

  return { phase, transmitting, problem, detail, notice, press, release, toggle, end, reset }
}
