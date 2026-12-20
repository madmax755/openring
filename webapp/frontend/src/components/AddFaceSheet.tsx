import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { Check, Loader2, ScanFace } from 'lucide-react'
import { Field } from '@/components/SettingsParts'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Sheet, SheetClose, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { api, errorMessage } from '@/lib/api'
import { cropPhoto, faceCrop, type Crop } from '@/lib/faceCapture'
import { MAX_FACE_PHOTOS, saveFacePhoto } from '@/lib/faces'
import type { FaceLibrary } from '@/types'

type Frame = { frame: HTMLCanvasElement }

/** A small face in a wide shot can be just a few pixels across on a phone. */
function CropPreview({ frame, crop: { left, top, side } }: Frame & { crop: Crop }) {
  const preview = useRef<HTMLCanvasElement>(null)
  useLayoutEffect(() => {
    preview.current?.getContext('2d')?.drawImage(frame, left, top, side, side, 0, 0, 192, 192)
  }, [frame, left, top, side])
  return (
    <canvas
      ref={preview}
      width={192}
      height={192}
      className="size-18 shrink-0 rounded-xl"
      aria-label="Selected face"
    />
  )
}

function FramePicker({
  frame,
  crop,
  onMove,
}: Frame & { crop: Crop; onMove: (x: number, y: number) => void }) {
  const picture = useRef<HTMLCanvasElement>(null)
  const { width, height } = frame
  useLayoutEffect(() => {
    picture.current?.getContext('2d')?.drawImage(frame, 0, 0)
  }, [frame])

  function position(event: PointerEvent<HTMLButtonElement>) {
    const rect = event.currentTarget.getBoundingClientRect()
    onMove((event.clientX - rect.left) / rect.width, (event.clientY - rect.top) / rect.height)
  }

  function nudge(event: KeyboardEvent<HTMLButtonElement>) {
    const dx = Number(event.key === 'ArrowRight') - Number(event.key === 'ArrowLeft')
    const dy = Number(event.key === 'ArrowDown') - Number(event.key === 'ArrowUp')
    if (!dx && !dy) return
    event.preventDefault()
    const step = event.shiftKey ? 0.25 : 0.05
    onMove(
      (crop.left + crop.side * (0.5 + dx * step)) / width,
      (crop.top + crop.side * (0.5 + dy * step)) / height,
    )
  }

  return (
    <div className="rounded-xl bg-black">
      <button
        type="button"
        className="relative mx-auto block touch-none cursor-crosshair select-none overflow-hidden rounded-xl focus-visible:outline-2 focus-visible:outline-ring"
        style={{ width: `min(100%, ${(40 * width) / height}dvh)` }}
        aria-label="Position the face crop"
        aria-describedby="crop-help"
        onPointerDown={event => {
          event.currentTarget.setPointerCapture(event.pointerId)
          position(event)
        }}
        onPointerMove={event => {
          if (event.currentTarget.hasPointerCapture(event.pointerId)) position(event)
        }}
        onKeyDown={nudge}
      >
        <canvas ref={picture} width={width} height={height} className="block w-full" />
        <span
          className="pointer-events-none absolute rounded-lg border-2 border-white shadow-[0_0_0_100vmax_rgb(0_0_0/55%)]"
          style={{
            top: `${(100 * crop.top) / height}%`,
            left: `${(100 * crop.left) / width}%`,
            width: `${(100 * crop.side) / width}%`,
            height: `${(100 * crop.side) / height}%`,
          }}
        />
      </button>
    </div>
  )
}

export default function AddFaceSheet({ frame, onClose }: Frame & { onClose: () => void }) {
  const [library, setLibrary] = useState<FaceLibrary | null>(null)
  const [centre, setCentre] = useState({ x: 0.5, y: 0.5 })
  const [fraction, setFraction] = useState(55)
  const [name, setName] = useState('')
  const [personId, setPersonId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [savedName, setSavedName] = useState('')
  const crop = faceCrop(frame, centre.x, centre.y, fraction / 100)
  const person = library?.people.find(p => p.id === personId)

  useEffect(() => {
    let active = true
    async function load() {
      try {
        const data = await api.get<FaceLibrary>('/api/faces')
        if (active) setLibrary(data)
      } catch (err) {
        if (active) setError(errorMessage(err, 'Could not load known faces.'))
      }
    }
    void load()
    return () => {
      active = false
    }
  }, [])

  async function save() {
    if (busy || !library || (!person && !name.trim())) return
    setBusy(true)
    setError('')
    try {
      const photo = await cropPhoto(frame, crop)
      const result = await saveFacePhoto(photo, person ? { personId: person.id } : { name })
      setSavedName(person?.name ?? result.people.at(-1)?.name ?? name.trim())
      setLibrary(result)
    } catch (err) {
      setError(errorMessage(err, 'Could not save this face.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Sheet
      open
      onOpenChange={open => {
        if (!open) onClose()
      }}
    >
      <SheetContent aria-describedby={undefined}>
        <div className="box-content flex h-14 shrink-0 items-center gap-2 border-b px-5 pr-14 pt-(--safe-top)">
          <ScanFace className="h-5 w-5 text-primary" />
          <SheetTitle>Add face</SheetTitle>
        </div>
        <div className="flex-1 overflow-y-auto overscroll-contain">
          <div className="mx-auto max-w-md space-y-4 p-5">
            {savedName ? (
              <output className="flex items-center gap-3 rounded-xl bg-card p-4 shadow-card">
                <CropPreview frame={frame} crop={crop} />
                <span className="min-w-0 wrap-break-word">
                  <strong>{savedName}</strong>
                  <span className="mt-1 flex items-center gap-1 text-sm text-success">
                    <Check className="h-4 w-4 shrink-0" />
                    {personId ? 'Face updated' : 'Added to Known faces'}
                  </span>
                </span>
              </output>
            ) : (
              <fieldset disabled={busy} className="min-w-0 space-y-4">
                <p id="crop-help" className="text-sm text-muted-foreground">
                  Tap, drag or use the arrow keys to frame one clear face. Include the whole face and a little
                  space around it.
                </p>
                <div className="space-y-3">
                  <FramePicker frame={frame} crop={crop} onMove={(x, y) => setCentre({ x, y })} />
                  <div className="flex items-center gap-4">
                    <CropPreview frame={frame} crop={crop} />
                    <label className="flex min-w-0 flex-1 flex-col text-sm font-medium">
                      Crop size
                      <input
                        type="range"
                        className="h-11 w-full accent-primary"
                        min={10}
                        max={100}
                        value={fraction}
                        onChange={event => setFraction(event.target.valueAsNumber)}
                      />
                    </label>
                  </div>
                </div>
                {library && library.people.length > 0 && (
                  <Field id="capture-person" label="Add to">
                    <select
                      id="capture-person"
                      value={personId}
                      onChange={event => {
                        setPersonId(event.target.value)
                        setError('')
                      }}
                      className="h-11 w-full rounded-lg border border-input bg-card px-3 text-base focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <option value="">New person</option>
                      {library.people.map(p => (
                        <option key={p.id} value={p.id} disabled={p.photo_count >= MAX_FACE_PHOTOS}>
                          {p.name} ({p.photo_count}/{MAX_FACE_PHOTOS})
                        </option>
                      ))}
                    </select>
                  </Field>
                )}
                {!person && (
                  <Field id="capture-name" label="Name">
                    <Input
                      id="capture-name"
                      placeholder="Ben"
                      autoComplete="off"
                      maxLength={40}
                      value={name}
                      onChange={event => setName(event.target.value)}
                    />
                  </Field>
                )}
                <p className="text-[13px] text-muted-foreground">
                  Only add people who agree. Your server saves a face template and discards the crop.
                </p>
              </fieldset>
            )}
            {library && !library.enabled && (
              <p className="rounded-xl bg-muted p-3 text-sm">
                Recognition is off. Turn it on in Settings → Known faces to match future visits.
              </p>
            )}
            {savedName && library?.enabled && (
              <p className="text-sm text-muted-foreground">
                This helps recognize future visits. Manage photos and automatic replies in Settings → Known
                faces.
              </p>
            )}
            {!library && !error && <output className="text-sm">Loading known faces…</output>}
          </div>
        </div>
        <div className="shrink-0 border-t px-5 pb-[calc(0.75rem+var(--safe-bottom))] pt-3">
          {error && (
            <p role="alert" className="mb-3 text-sm text-destructive">
              {error}
            </p>
          )}
          {savedName ? (
            <div className="flex gap-3">
              <Button
                variant="outline"
                className="h-11"
                onClick={() => {
                  setName('')
                  setPersonId('')
                  setSavedName('')
                }}
              >
                Add another face
              </Button>
              <SheetClose asChild>
                <Button size="lg" className="flex-1">
                  Done
                </Button>
              </SheetClose>
            </div>
          ) : (
            <div className="flex gap-3">
              <SheetClose asChild>
                <Button variant="outline" size="lg" disabled={busy}>
                  Cancel
                </Button>
              </SheetClose>
              <Button
                className="flex-1"
                size="lg"
                disabled={busy || !library || (!person && !name.trim())}
                onClick={() => void save()}
              >
                {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                {person ? 'Add photo' : 'Save face'}
              </Button>
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}
