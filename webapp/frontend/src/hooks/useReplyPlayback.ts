import { useCallback, useEffect, useRef, useState } from 'react'
import { useLatest } from '@/hooks/useLatest'
import { errorMessage } from '@/lib/api'
import { fetchReplyAudio, prepareClip, type PreparedClip } from '@/lib/replies'
import type { CannedReply } from '@/types'

export function useReplyPlayback(
  playTrack: (track: MediaStreamTrack) => Promise<void>,
  stopPlayback: () => void,
) {
  const [playingId, setPlayingId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const clipRef = useRef<PreparedClip | null>(null)
  const gen = useRef(0)
  const playTrackRef = useLatest(playTrack)
  const stopPlaybackRef = useLatest(stopPlayback)

  const stop = useCallback(() => {
    gen.current += 1
    clipRef.current?.stop()
    clipRef.current = null
    stopPlaybackRef.current()
    setPlayingId(null)
  }, [stopPlaybackRef])

  const play = useCallback(
    async (reply: CannedReply) => {
      stop()
      const token = ++gen.current
      setError(null)
      try {
        const data = await fetchReplyAudio(reply.id)
        const clip = await prepareClip(data)
        if (token !== gen.current) {
          clip.stop()
          return
        }
        clipRef.current = clip
        clip.onEnded(() => {
          if (token !== gen.current) return
          clip.stop()
          clipRef.current = null
          stopPlaybackRef.current()
          setPlayingId(null)
        })
        await playTrackRef.current(clip.track)
        if (token !== gen.current) {
          clip.stop()
          return
        }
        clip.start()
        setPlayingId(reply.id)
      } catch (e) {
        if (token !== gen.current) return
        clipRef.current?.stop()
        clipRef.current = null
        setError(errorMessage(e, 'Could not play that reply.'))
      }
    },
    [playTrackRef, stop, stopPlaybackRef],
  )

  useEffect(() => () => stop(), [stop])

  return { playingId, error, play, stop }
}
