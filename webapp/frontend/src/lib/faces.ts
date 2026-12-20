import { api } from '@/lib/api'
import type { FaceLibrary } from '@/types'

export const MAX_FACE_PHOTOS = 5

/** File uploads and camera crops go through the same single-face checks. */
export function saveFacePhoto(photo: Blob, target: { name: string } | { personId: string }) {
  if ('personId' in target) {
    return api.postBlob<FaceLibrary>(`/api/faces/${encodeURIComponent(target.personId)}/photos`, photo)
  }
  return api.postBlob<FaceLibrary>('/api/faces', photo, {
    'X-Face-Name': encodeURIComponent(target.name.trim()),
  })
}
