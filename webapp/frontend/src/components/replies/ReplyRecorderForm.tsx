import { useCallback, useEffect, useRef, useState } from 'react'
import { Loader2, Mic, Square } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useLatest } from '@/hooks/useLatest'
import { micAvailability, PROBLEM_TEXT } from '@/hooks/useTalk'
import { errorMessage } from '@/lib/api'
import {
  MAX_REPLY_MS,
  MAX_REPLY_NAME,
  ReplyRecorder,
  formatReplyDuration,
  trimReplyName,
} from '@/lib/replies'
import type { EffectCleanup } from '@/lib/utils'

type Phase = 'idle' | 'recording' | 'preview'

export default function ReplyRecorderForm({
  onSave,
}: {
  onSave: (name: string, blob: Blob, durationMs: number) => Promise<unknown>
}) {
  const [phase, setPhase] = useState<Phase>('idle')
  const [name, setName] = useState('')
  const [elapsedMs, setElapsedMs] = useState(0)
  const [preview, setPreview] = useState<{ blob: Blob; durationMs: number; url: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const recorder = useRef(new ReplyRecorder())
  const startedAt = useRef(0)
  const finishing = useRef(false)

  useEffect((): EffectCleanup => {
    const current = recorder.current
    return () => current.cancel()
  }, [])

  useEffect((): EffectCleanup => {
    if (!preview) return undefined
    return () => URL.revokeObjectURL(preview.url)
  }, [preview])

  async function begin() {
    const unavailable = micAvailability()
    if (unavailable) {
      setError(PROBLEM_TEXT[unavailable])
      return
    }
    setError(null)
    try {
      await recorder.current.start()
      startedAt.current = Date.now()
      finishing.current = false
      setElapsedMs(0)
      setPhase('recording')
    } catch (e) {
      const errName = e instanceof DOMException ? e.name : ''
      setError(
        errName === 'NotAllowedError' || errName === 'SecurityError'
          ? PROBLEM_TEXT.denied
          : errName === 'NotFoundError'
            ? PROBLEM_TEXT['no-mic']
            : errorMessage(e, 'Could not start recording.'),
      )
    }
  }

  const finish = useCallback(async () => {
    if (finishing.current) return
    finishing.current = true
    try {
      const recorded = await recorder.current.stop()
      setPreview({
        blob: recorded.blob,
        durationMs: recorded.durationMs,
        url: URL.createObjectURL(recorded.blob),
      })
      setPhase('preview')
    } catch (e) {
      recorder.current.cancel()
      setPhase('idle')
      setError(errorMessage(e, 'Could not finish the recording.'))
    } finally {
      finishing.current = false
    }
  }, [])

  const finishRef = useLatest(finish)

  useEffect((): EffectCleanup => {
    if (phase !== 'recording') return undefined
    const tick = () => {
      const elapsed = Date.now() - startedAt.current
      setElapsedMs(elapsed)
      if (elapsed >= MAX_REPLY_MS) void finishRef.current()
    }
    tick()
    const timer = setInterval(tick, 200)
    return () => clearInterval(timer)
  }, [phase, finishRef])

  function discard() {
    recorder.current.cancel()
    setPreview(null)
    setPhase('idle')
    setElapsedMs(0)
  }

  async function save() {
    const cleaned = trimReplyName(name)
    if (!cleaned) {
      setError('Give this reply a name.')
      return
    }
    if (!preview) return
    setSaving(true)
    setError(null)
    try {
      await onSave(cleaned, preview.blob, preview.durationMs)
      setName('')
      discard()
    } catch (e) {
      setError(errorMessage(e, 'Could not save that reply.'))
    } finally {
      setSaving(false)
    }
  }

  const unavailable = micAvailability()

  return (
    <div className="space-y-3">
      <Input
        value={name}
        maxLength={MAX_REPLY_NAME}
        placeholder="Name, e.g. Leave the parcel"
        aria-label="Reply name"
        onChange={e => setName(e.target.value)}
      />
      {phase === 'idle' && (
        <Button
          type="button"
          variant="soft"
          className="h-11 w-full rounded-xl"
          disabled={!!unavailable}
          onClick={() => void begin()}
        >
          <Mic className="h-4 w-4" />
          Record a reply
        </Button>
      )}
      {phase === 'recording' && (
        <Button
          type="button"
          variant="destructive"
          className="h-11 w-full rounded-xl"
          onClick={() => void finish()}
        >
          <Square className="h-3.5 w-3.5 fill-current" />
          Stop · {formatReplyDuration(elapsedMs)}
        </Button>
      )}
      {phase === 'preview' && preview && (
        <div className="space-y-2">
          {/* oxlint-disable-next-line jsx-a11y/media-has-caption -- user-recorded doorbell replies have no captions */}
          <audio className="w-full" controls src={preview.url} />
          <div className="flex gap-2">
            <Button
              type="button"
              className="h-11 flex-1 rounded-xl"
              disabled={saving || !trimReplyName(name)}
              onClick={() => void save()}
            >
              {saving && <Loader2 className="h-4 w-4 animate-spin" />}
              Save {formatReplyDuration(preview.durationMs)}
            </Button>
            <Button
              type="button"
              variant="outline"
              className="h-11 rounded-xl"
              disabled={saving}
              onClick={discard}
            >
              Discard
            </Button>
          </div>
        </div>
      )}
      {error && (
        <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}
