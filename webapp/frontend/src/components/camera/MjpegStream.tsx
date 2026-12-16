import { useEffect, useRef } from 'react'
import { reportAspect } from '@/lib/aspect'

// A 1×1 transparent GIF, used to abort the MJPEG request on unmount.
const BLANK_IMAGE = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='

/**
 * Chrome keeps a multipart/x-mixed-replace image downloading after the <img>
 * leaves the DOM. Each one is an ffmpeg process in the backend holding the Ring
 * livestream open — so "Stop" left the doorbell streaming (and draining its
 * battery). Pointing src elsewhere before unmount aborts the request.
 */
export default function MjpegStream({
  streamName,
  label,
  onPicture,
}: {
  streamName: string
  label: string
  onPicture: () => void
}) {
  const imgRef = useRef<HTMLImageElement | null>(null)

  useEffect(() => {
    const img = imgRef.current
    return () => {
      if (img) img.src = BLANK_IMAGE
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- the abort also runs when the stream changes, as it always has
  }, [streamName])

  // 'load' is not reliably fired for the first part of a multipart stream, so
  // also watch for the first decoded frame giving the image a size.
  useEffect(() => {
    const timer = setInterval(() => {
      const img = imgRef.current
      if (img && img.naturalWidth > 0) {
        clearInterval(timer)
        reportAspect(streamName, img.naturalWidth, img.naturalHeight)
        onPicture()
      }
    }, 500)
    return () => clearInterval(timer)
  }, [streamName, onPicture])

  return (
    <img
      ref={imgRef}
      src={`/stream/${encodeURIComponent(streamName)}`}
      onLoad={onPicture}
      // contain, not cover: the box already has the camera's shape, and until
      // that shape is known cropping would hide part of the picture.
      className="w-full h-full object-contain"
      alt={`Live video: ${label}`}
    />
  )
}
