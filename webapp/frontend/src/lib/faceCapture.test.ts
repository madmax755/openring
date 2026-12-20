import { afterEach, describe, expect, it, vi } from 'vitest'
import { cropPhoto, faceCrop, freezeFrame } from '@/lib/faceCapture'
import { saveFacePhoto } from '@/lib/faces'

afterEach(() => vi.unstubAllGlobals())

describe('face crop selection', () => {
  it('uses the shorter side for square crops on both landscape and portrait cameras', () => {
    expect(faceCrop({ width: 1920, height: 1080 }, 0.5, 0.5, 0.5)).toEqual({
      left: 690,
      top: 270,
      side: 540,
    })
    expect(faceCrop({ width: 1080, height: 1920 }, 0.25, 0.75, 0.5)).toEqual({
      left: 0,
      top: 1170,
      side: 540,
    })
  })

  it('keeps the whole selection inside the image when dragging past an edge', () => {
    const frame = { width: 900, height: 600 }
    expect(faceCrop(frame, -1, 2, 0.5)).toEqual({ left: 0, top: 300, side: 300 })
    expect(faceCrop(frame, 1, 0, 1)).toEqual({ left: 300, top: 0, side: 600 })
    expect(faceCrop({ width: 45, height: 52 }, 0, 0, 0.1).side).toBe(45)
  })
})

function mockMedia() {
  const drawImage = vi.fn<CanvasRenderingContext2D['drawImage']>()
  const photo = new Blob(['crop'], { type: 'image/jpeg' })
  const toBlob = vi.fn<HTMLCanvasElement['toBlob']>(receive => receive(photo))
  vi.stubGlobal('document', {
    createElement: (tag: string) => {
      if (tag !== 'canvas') return {}
      const canvas = { toBlob, getContext: () => ({ canvas, drawImage }) }
      return canvas
    },
  })
  const video = Object.assign(document.createElement('video'), {
    readyState: 2,
    videoWidth: 1920,
    videoHeight: 1080,
    pause: vi.fn<() => void>(),
  })
  return { video, drawImage, photo, toBlob }
}

describe('frame capture', () => {
  it('pauses a playing clip and only encodes the chosen square on save', async () => {
    const { video, drawImage, photo, toBlob } = mockMedia()
    const frame = freezeFrame(video)
    expect(video.pause).toHaveBeenCalledOnce()
    expect(drawImage).toHaveBeenCalledWith(video, 0, 0, 1920, 1080)
    expect(toBlob).not.toHaveBeenCalled()
    const blob = await cropPhoto(frame, { left: 630, top: 120, side: 180 })
    expect(drawImage).toHaveBeenLastCalledWith(frame, 630, 120, 180, 180, 0, 0, 180, 180)
    expect(blob).toBe(photo)
  })

  it('leaves the live stream running and bounds the size of very large frames', () => {
    const { video, drawImage } = mockMedia()
    Object.assign(video, { srcObject: {}, videoWidth: 2160, videoHeight: 3840 })
    freezeFrame(video)
    expect(video.pause).not.toHaveBeenCalled()
    expect(drawImage).toHaveBeenCalledWith(video, 0, 0, 1440, 2560)
  })

  it('uses the source picture rather than its thumbnail display size', () => {
    const { drawImage } = mockMedia()
    const image = Object.assign(document.createElement('img'), {
      width: 72,
      height: 48,
      naturalWidth: 640,
      naturalHeight: 480,
    })
    freezeFrame(image)
    expect(drawImage).toHaveBeenCalledWith(image, 0, 0, 640, 480)
  })

  it('rejects missing, loading and mid-seek frames without capturing the previous picture', () => {
    const { video, drawImage } = mockMedia()
    expect(() => freezeFrame(null)).toThrow(/clear picture/u)
    expect(() => freezeFrame(Object.assign(video, { readyState: 1 }))).toThrow(/clear picture/u)
    expect(() => freezeFrame(Object.assign(video, { readyState: 2, seeking: true }))).toThrow(
      /clear picture/u,
    )
    expect(drawImage).not.toHaveBeenCalled()
  })
})

describe('saving a face photo', () => {
  it('creates a person or adds to their photos without changing recognition or reply settings', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(() =>
      Promise.resolve(Response.json({ enabled: false, people: [] })),
    )
    vi.stubGlobal('fetch', fetch)
    const photo = new Blob(['crop'], { type: 'image/jpeg' })
    await saveFacePhoto(photo, { name: '  Léa ' })
    expect(fetch).toHaveBeenCalledWith(
      '/api/faces',
      expect.objectContaining({
        method: 'POST',
        body: photo,
        headers: { 'Content-Type': 'image/jpeg', 'X-Face-Name': 'L%C3%A9a' },
      }),
    )
    await saveFacePhoto(photo, { personId: 'abc' })
    expect(fetch).toHaveBeenCalledWith(
      '/api/faces/abc/photos',
      expect.objectContaining({
        method: 'POST',
        body: photo,
        headers: { 'Content-Type': 'image/jpeg' },
      }),
    )
    expect(fetch).toHaveBeenCalledTimes(2)
  })
})
