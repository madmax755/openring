import { lazy, Suspense, useState, type RefObject } from 'react'
import { Loader2, ScanFace } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { freezeFrame } from '@/lib/faceCapture'
import { errorMessage } from '@/lib/api'

const AddFaceSheet = lazy(() => import('@/components/AddFaceSheet'))

export default function AddFaceButton({
  mediaRoot,
  camera,
  hidden,
}: {
  mediaRoot: RefObject<HTMLElement | null>
  /** Compact action beside a camera name. Activity has space for the label. */
  camera?: string
  hidden?: boolean
}) {
  const [frame, setFrame] = useState<HTMLCanvasElement | null>(null)
  const [error, setError] = useState('')

  function capture() {
    try {
      const media = mediaRoot.current
      const source = media?.querySelector('video') ?? media?.querySelector('img') ?? null
      setFrame(freezeFrame(source))
      setError('')
    } catch (err) {
      setError(errorMessage(err, 'Could not capture the picture. Try another frame.'))
    }
  }

  const title = camera ? `Add face from ${camera}` : 'Add face from this frame'
  return (
    <>
      {!hidden && (
        <Button
          type="button"
          aria-haspopup="dialog"
          aria-label={camera ? title : 'Add face'}
          title={title}
          className={camera ? 'h-11 w-11 rounded-full' : 'h-11 rounded-full px-3.5'}
          size={camera ? 'icon' : 'default'}
          variant={camera ? 'ghost' : 'soft'}
          onClick={capture}
        >
          <ScanFace className="h-4 w-4" />
          {!camera && 'Add face'}
        </Button>
      )}
      {error && !hidden && (
        <p role="alert" className="w-full text-sm text-destructive">
          {error}
        </p>
      )}
      {frame && (
        <Suspense fallback={<Loader2 className="h-4 w-4 animate-spin" aria-label="Opening face editor" />}>
          <AddFaceSheet frame={frame} onClose={() => setFrame(null)} />
        </Suspense>
      )}
    </>
  )
}
