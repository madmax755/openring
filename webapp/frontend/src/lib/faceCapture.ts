type Size = { width: number; height: number }
export type Crop = { left: number; top: number; side: number }

// The player may be letterboxed or cropped by CSS. Work in the actual picture's
// pixels, including for portrait doorbells. Keep the square inside every edge.
export function faceCrop(frame: Size, x: number, y: number, fraction: number): Crop {
  const shorter = Math.min(frame.width, frame.height)
  const side = Math.min(shorter, Math.max(64, Math.round(fraction * shorter)))
  const offset = (centre: number, length: number) =>
    Math.max(0, Math.min(length - side, Math.round(centre * length - side / 2)))
  return { left: offset(x, frame.width), top: offset(y, frame.height), side }
}

function canvasContext(width: number, height: number) {
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const context = canvas.getContext('2d')
  if (!context) throw new Error('This browser cannot capture a picture.')
  return context
}

/** Freeze synchronously, before loading the editor. Never pause a live WebRTC stream. */
export function freezeFrame(source: HTMLVideoElement | HTMLImageElement | null): HTMLCanvasElement {
  const waiting = 'Wait for a clear picture to load, then try again.'
  if (!source) throw new Error(waiting)
  const video = 'videoWidth' in source
  if (video && (source.readyState < 2 || source.seeking || source.error)) throw new Error(waiting)
  const width = video ? source.videoWidth : source.naturalWidth
  const height = video ? source.videoHeight : source.naturalHeight
  if (!width || !height) throw new Error(waiting)
  if (video && !source.srcObject) source.pause()

  // Bound memory on phones while preserving the detail of typical HD recordings.
  const scale = Math.min(1, 2560 / Math.max(width, height))
  const ctx = canvasContext(Math.round(width * scale), Math.round(height * scale))
  ctx.drawImage(source, 0, 0, ctx.canvas.width, ctx.canvas.height)
  return ctx.canvas
}

/** Only the selected area is encoded or uploaded. */
export function cropPhoto(frame: HTMLCanvasElement, { left, top, side }: Crop): Promise<Blob> {
  const size = Math.min(side, 1280)
  const ctx = canvasContext(size, size)
  ctx.drawImage(frame, left, top, side, side, 0, 0, size, size)
  return new Promise((resolve, reject) => {
    ctx.canvas.toBlob(
      blob => {
        if (blob) resolve(blob)
        else reject(new Error('Could not capture this face. Try a different frame.'))
      },
      'image/jpeg',
      0.95,
    )
  })
}
