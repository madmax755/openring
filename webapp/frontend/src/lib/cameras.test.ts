import { describe, expect, it } from 'vitest'
import { cameraName, mergeCameras } from '@/lib/cameras'
import type { Camera } from '@/types'

const front: Camera = { id: 'front', name: 'Front Door', stream: 'front', device_id: 'abc' }

describe('cameraName', () => {
  it('finds a camera by device id, id or stream, and falls back to the id', () => {
    expect(cameraName([front], 'abc')).toBe('Front Door')
    expect(cameraName([front], 'front')).toBe('Front Door')
    expect(cameraName([front], 'unknown')).toBe('unknown')
  })
})

describe('mergeCameras', () => {
  it('returns the previous array when nothing changed', () => {
    const previous = [front]
    expect(mergeCameras(previous, [{ ...front }])).toBe(previous)
  })

  it('keeps unchanged objects and replaces changed ones', () => {
    const back: Camera = { id: 'back', name: 'Back', stream: 'back' }
    const renamed = { ...back, name: 'Garden' }
    const merged = mergeCameras([front, back], [{ ...front }, renamed])
    expect(merged[0]).toBe(front)
    expect(merged[1]).toBe(renamed)
  })
})
