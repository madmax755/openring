import { describe, expect, it } from 'vitest'
import { autoStartCamera, cameraName, liveState, mergeCameras, readyCameraIds } from '@/lib/cameras'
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

describe('mergeCameras and the live state', () => {
  it('replaces a camera whose live state changed', () => {
    const ready: Camera = { ...front, live: 'ready' }
    const setup: Camera = { ...front, live: 'setup' }
    expect(mergeCameras([ready], [setup])[0]).toBe(setup)
  })
})

describe('liveState', () => {
  it('treats a camera from an older backend as ready', () => {
    expect(liveState(front)).toBe('ready')
    expect(liveState({ ...front, live: 'reauth' })).toBe('reauth')
  })
})

describe('readyCameraIds', () => {
  it('lists the cameras that can play, in order', () => {
    const back: Camera = { id: 'back', name: 'Back', stream: 'back', live: 'ready' }
    const side: Camera = { id: 'side', name: 'Side', stream: 'side', live: 'setup' }
    expect(readyCameraIds([side, front, back])).toEqual(['front', 'back'])
  })
})

describe('autoStartCamera', () => {
  it('starts the first camera that can play', () => {
    expect(autoStartCamera(['front', 'back'], null)).toBe('front')
  })

  it('prefers the camera last asked for, if it can play', () => {
    expect(autoStartCamera(['front', 'back'], 'back')).toBe('back')
    expect(autoStartCamera(['front'], 'side')).toBe('front')
  })

  it('starts nothing when no camera can play', () => {
    expect(autoStartCamera([], 'front')).toBeNull()
  })
})
