import { useEffect, useState } from 'react'
import { ChevronDown, Loader2, ScanFace, Trash2, UserPlus } from 'lucide-react'
import { Field, Section } from '@/components/SettingsParts'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { api, errorMessage } from '@/lib/api'
import { MAX_FACE_PHOTOS, saveFacePhoto } from '@/lib/faces'
import type { Camera, CannedReply, FaceLibrary, KnownPerson } from '@/types'

type Choices = { cameras: Camera[]; replies: CannedReply[] | null }
type Change = (request: () => Promise<FaceLibrary>) => Promise<FaceLibrary | null>

const selectStyle =
  'h-11 w-full min-w-0 rounded-lg border border-input bg-card px-3 text-base focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:text-sm'
const formats = 'image/jpeg,image/png,image/webp'

export default function FaceSettings({ cameras, replies }: Choices) {
  const [library, setLibrary] = useState<FaceLibrary | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [panel, setPanel] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    async function load() {
      try {
        const data = await api.get<FaceLibrary>('/api/faces')
        if (active) setLibrary(data)
      } catch (e) {
        if (active) setError(errorMessage(e, 'Could not load known faces.'))
      }
    }
    void load()
    return () => {
      active = false
    }
  }, [])

  const change: Change = async request => {
    setBusy(true)
    setError('')
    try {
      const result = await request()
      setLibrary(result)
      return result
    } catch (e) {
      setError(errorMessage(e, 'Could not save your changes.'))
      return null
    } finally {
      setBusy(false)
    }
  }

  function toggle(id: string) {
    setPanel(current => (current === id ? null : id))
    setError('')
  }

  return (
    <Section
      icon={ScanFace}
      title="Known faces"
      description="Only add people who agree. Matching runs here on your server. Uploaded photos are discarded after processing."
    >
      {!library && !error && (
        <output className="block p-4 text-sm text-muted-foreground">Loading known faces…</output>
      )}
      {library && (
        <>
          <div className="flex items-center justify-between gap-4 px-4 py-3">
            <div>
              <p className="text-[15px]">Recognize visitors</p>
              <p className="text-[13px] text-muted-foreground">
                Check up to two frames per visit. Matches can be wrong. Names may appear on lock screens and
                go to your configured ntfy or Gotify server. Changes apply immediately.
              </p>
            </div>
            <Switch
              aria-label="Recognize visitors"
              checked={library.enabled}
              disabled={busy}
              onCheckedChange={enabled => void change(() => api.post('/api/faces/recognition', { enabled }))}
            />
          </div>
          {library.people.map(person => {
            const reply = replies?.find(r => r.id === person.rule?.reply_id)
            const open = panel === person.id
            return (
              <div key={person.id}>
                <button
                  type="button"
                  aria-expanded={open}
                  disabled={busy}
                  onClick={() => toggle(person.id)}
                  className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                >
                  <span
                    className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-person/10 font-medium text-person"
                    aria-hidden
                  >
                    {Array.from(person.name)[0]?.toUpperCase()}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[15px] font-medium">{person.name}</span>
                    <span className="block truncate text-[13px] text-muted-foreground">
                      {person.photo_count} {person.photo_count === 1 ? 'photo' : 'photos'} ·{' '}
                      {reply
                        ? `${library.enabled ? 'Reply' : 'Paused'} · ${reply.name}`
                        : 'No automatic reply'}
                    </span>
                  </span>
                  <ChevronDown
                    aria-hidden
                    className={`h-4 w-4 text-muted-foreground transition-transform ${open ? 'rotate-180' : ''}`}
                  />
                </button>
                {open && (
                  <EditPerson
                    person={person}
                    cameras={cameras}
                    replies={replies}
                    busy={busy}
                    change={change}
                    close={() => setPanel(null)}
                  />
                )}
              </div>
            )
          })}
          {library.enabled && (
            <div className="p-3">
              {panel === 'new' || library.people.length === 0 ? (
                <AddPerson
                  busy={busy}
                  change={change}
                  cancel={library.people.length > 0 ? () => setPanel(null) : undefined}
                  onAdded={setPanel}
                />
              ) : (
                <Button
                  className="h-11 w-full"
                  type="button"
                  variant="soft"
                  disabled={busy}
                  onClick={() => toggle('new')}
                >
                  <UserPlus className="h-4 w-4" /> Add person
                </Button>
              )}
            </div>
          )}
        </>
      )}
      {error && (
        <p role="alert" className="bg-destructive/10 px-4 py-3 text-sm text-destructive">
          {error}
        </p>
      )}
    </Section>
  )
}

function AddPerson({
  busy,
  change,
  cancel,
  onAdded,
}: {
  busy: boolean
  change: Change
  cancel?: () => void
  onAdded: (id: string) => void
}) {
  const [name, setName] = useState('')
  const [photo, setPhoto] = useState<File | null>(null)

  async function add() {
    if (!photo || !name.trim()) return
    const result = await change(() => saveFacePhoto(photo, { name }))
    const added = result?.people.at(-1)
    if (added) onAdded(added.id)
  }

  return (
    <div className="space-y-3">
      <Field id="face-name" label="Name">
        <Input
          id="face-name"
          placeholder="Ben"
          autoComplete="off"
          maxLength={40}
          value={name}
          onChange={e => setName(e.target.value)}
        />
      </Field>
      <Field
        id="face-photo"
        label="Reference photo"
        hint="One clear face. JPEG, PNG or WebP up to 8 MB. You can also open a clip in Activity and choose Add face."
      >
        <Input
          id="face-photo"
          type="file"
          accept={formats}
          className="py-2 text-sm file:text-primary"
          onChange={e => setPhoto(e.target.files?.[0] ?? null)}
        />
      </Field>
      <div className="flex gap-2">
        {cancel && (
          <Button type="button" className="h-11" variant="ghost" disabled={busy} onClick={cancel}>
            Cancel
          </Button>
        )}
        <Button
          type="button"
          className="h-11 flex-1"
          disabled={busy || !name.trim() || !photo}
          onClick={() => void add()}
        >
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <UserPlus className="h-4 w-4" />} Add person
        </Button>
      </div>
    </div>
  )
}

function EditPerson({
  person,
  cameras,
  replies,
  busy,
  change,
  close,
}: Choices & {
  person: KnownPerson
  busy: boolean
  change: Change
  close: () => void
}) {
  const [name, setName] = useState(person.name)
  const [reply, setReply] = useState(person.rule?.reply_id ?? '')
  const [ringOnly, setRingOnly] = useState(person.rule?.ring_only ?? false)
  const [device, setDevice] = useState(person.rule?.device_id ?? '')
  const replyId = replies?.some(r => r.id === reply) ? reply : ''
  const url = `/api/faces/${person.id}`
  const available = cameras.filter(c => c.device_id)
  const hasLive = available.some(c => (!device || c.device_id === device) && c.live === 'ready')

  async function save() {
    const rule = replyId ? { reply_id: replyId, ring_only: ringOnly, device_id: device || null } : null
    if (await change(() => api.patch(url, { name, rule }))) close()
  }

  async function remove() {
    if (
      !window.confirm(
        `Forget ${person.name}? This removes their face data, labels and automatic reply. Recordings are kept.`,
      )
    )
      return
    if (await change(() => api.delete(url))) close()
  }

  return (
    <div className="space-y-3 px-4 pb-4">
      <Field id="edit-person" label="Name">
        <Input id="edit-person" value={name} maxLength={40} onChange={e => setName(e.target.value)} />
      </Field>
      {person.photo_count < MAX_FACE_PHOTOS && (
        <Field
          id="extra-photo"
          label="Add another photo"
          hint="A different angle or lighting can help. The template is saved immediately."
        >
          <Input
            id="extra-photo"
            type="file"
            accept={formats}
            className="py-2 text-sm file:text-primary"
            disabled={busy}
            onChange={e => {
              const photo = e.target.files?.[0]
              e.target.value = ''
              if (photo) void change(() => saveFacePhoto(photo, { personId: person.id }))
            }}
          />
        </Field>
      )}
      <Field
        id="face-reply"
        label="Automatic reply"
        hint={replies?.length === 0 ? 'Record a message in Saved replies above to use it here.' : undefined}
      >
        <select
          id="face-reply"
          className={selectStyle}
          value={replyId}
          disabled={!replies?.length}
          onChange={e => setReply(e.target.value)}
        >
          <option value="">Off</option>
          {replies?.map(r => (
            <option key={r.id} value={r.id}>
              {r.name}
            </option>
          ))}
        </select>
      </Field>
      {replyId && (
        <>
          <Field id="face-trigger" label="When to play">
            <select
              id="face-trigger"
              className={selectStyle}
              value={ringOnly ? 'ring' : 'any'}
              onChange={e => setRingOnly(e.target.value === 'ring')}
            >
              <option value="any">Motion or doorbell ring</option>
              <option value="ring">Doorbell ring only</option>
            </select>
          </Field>
          <Field id="face-camera" label="Play through">
            <select
              id="face-camera"
              className={selectStyle}
              value={device}
              onChange={e => setDevice(e.target.value)}
            >
              <option value="">Any camera that sees them</option>
              {device && !available.some(c => c.device_id === device) && (
                <option value={device}>Camera unavailable</option>
              )}
              {available.map(c => (
                <option key={c.id} value={c.device_id ?? ''}>
                  {c.name}
                </option>
              ))}
            </select>
          </Field>
          <p className="text-[13px] text-muted-foreground">
            Plays once for a strong match, even when the dashboard is closed. Anyone nearby can hear it.
          </p>
          {!hasLive && (
            <p className="text-[13px] text-warning">Set up live view for this camera to play replies.</p>
          )}
        </>
      )}
      <div className="flex items-center justify-between gap-2">
        <Button
          type="button"
          variant="ghost"
          className="h-11 text-destructive"
          disabled={busy}
          onClick={() => void remove()}
        >
          <Trash2 className="h-4 w-4" /> Forget
        </Button>
        <Button
          type="button"
          className="h-11"
          disabled={busy || !name.trim() || !replies}
          onClick={() => void save()}
        >
          {busy && <Loader2 className="h-4 w-4 animate-spin" />} Save changes
        </Button>
      </div>
    </div>
  )
}
