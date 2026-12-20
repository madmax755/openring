export interface Camera {
  id: string
  name: string
  stream: string
  device_id?: string | null
  has_snapshot?: boolean
  /** Optional: used as the snapshot cache key when the backend provides it. */
  snapshot_version?: number | null
  /**
   * Whether the live view (go2rtc's Ring connection, which also carries talk)
   * can start, or what it needs first. An older backend does not send it.
   */
  live?: LiveState
}

/**
 * ready: plays. setup: go2rtc has no Ring sign-in yet. reauth: Ring no longer
 * accepts it. missing: that sign-in does not see this camera. unsupported: a
 * go2rtc stream that is not a Ring camera.
 */
export type LiveState = 'ready' | 'setup' | 'reauth' | 'missing' | 'unsupported'

/** A named audio clip recorded in the dashboard and played through the doorbell. */
export interface CannedReply {
  id: string
  name: string
  mime: string
  size: number
  duration_ms: number
  created: string
}

export interface TalkStatus {
  enabled: boolean
  status: 'off' | 'ok' | 'reauth'
  cameras: { device_id: string; name: string }[]
  unmatched: string[]
  error: string | null
  enabled_at: number | null
  token_updated_at: number | null
}

/** What the events socket last said about a camera's snapshot. */
export interface SnapshotInfo {
  /** Cache key for /api/snapshot/<id>?v=…; changes whenever the image does. */
  version: number | string
  /** When it was taken (ms), if known. */
  takenAt: number | null
}

export interface DeviceState {
  id: string
  type: 'camera' | 'chime'
  location_id: string
  battery_level?: number | null
  firmware?: string | null
  last_update?: string | null
  wifi_network?: string | null
  wifi_signal?: number | null
}

export type DeviceStates = Record<string, DeviceState>

/** One motion or ring that is part of an event (one doorbell visit). */
export interface EventPart {
  kind: 'motion' | 'ding'
  timestamp: string
  person_detected?: boolean
}

export interface FaceRule {
  reply_id: string
  ring_only: boolean
  device_id: string | null
}

export interface KnownPerson {
  id: string
  name: string
  photo_count: number
  rule: FaceRule | null
}

export interface FaceLibrary {
  enabled: boolean
  people: KnownPerson[]
}

export interface FaceActivity {
  face_ids?: string[]
  face_detected?: boolean
  auto_reply?: 'sent' | 'unavailable' | 'failed'
}

export interface RingEvent extends FaceActivity {
  id: string
  device_id: string
  location_id: string
  /** 'ding' once any part of the visit was a ring. */
  kind: 'motion' | 'ding'
  /** When the visit began: its first part. */
  timestamp: string
  /** True if any part saw a person. */
  person_detected?: boolean
  /** What happened, in order of first occurrence. Absent on older events. */
  kinds?: ('motion' | 'ding')[]
  /** Every part with its time, oldest first. Absent on older events. */
  parts?: EventPart[]
  /** A picture of this event exists (GET /api/events/<id>/thumbnail). Absent = false. */
  thumbnail?: boolean
  /** Signed, session-free URL of the same picture (for notifications). */
  thumbnail_url?: string
}

export interface Clip extends FaceActivity {
  bookmarked?: boolean
  device_id: string
  filename: string
  path: string
  size: number
  /** File mtime — when the recording ended. */
  created: string
  /** When recording began (ISO with offset); null for clips with old-style names. */
  started?: string | null
  kind: 'motion' | 'ding'
}

export interface Settings {
  record_motion: boolean
  record_ding: boolean
  record_duration: number
  retention_days: number
  notify_url: string
  notify_on_motion: boolean
  notify_on_ding: boolean
  notify_on_low_battery: boolean
  low_battery_threshold: number
  notify_on_connection_lost: boolean
  app_password_set: boolean
  // Notification rules. Optional: an older backend does not send them, and
  // they are then neither shown nor posted back.
  notify_on_person?: boolean
  notify_motion_cooldown?: number
  quiet_hours_enabled?: boolean
  quiet_hours_start?: string
  quiet_hours_end?: string
  quiet_hours_allow_ding?: boolean
  /** IANA zone the quiet-hours times are in; "" = the server's local time. */
  quiet_hours_tz?: string
  notify_muted_cameras?: string[]
  /** Unix seconds; alerts suppressed until then. Changed only via /api/notify/snooze. */
  notify_snooze_until?: number
  dashboard_url?: string
  /** The dashboard starts a live view by itself when it is shown. */
  live_autostart?: boolean
}

export interface PushDevice {
  id: string
  device_name: string
  created: string | null
  last_success: string | null
  last_error: string | null
  endpoint_host: string
}

export interface PushTestResult {
  sent: number
  failed: number
  errors: string[]
}

export interface Status {
  ring_configured: boolean
}

export interface AppStatus {
  auth_required: boolean
  authenticated: boolean
}

export interface SetupState {
  complete: boolean
  ring_authenticated: boolean
  app_password_set: boolean
  cameras_found: number
}

export interface PreflightCheck {
  key: string
  label: string
  ok: boolean
  required: boolean
  hint: string | null
}

export interface Preflight {
  ok: boolean
  checks: PreflightCheck[]
}

export interface DiscoveredDevice {
  device_id: string
  name: string
  enabled?: boolean
  battery_level?: number | null
  wifi_signal?: number | null
  has_snapshot: boolean
}

export interface Discovered {
  ring_authenticated: boolean
  mqtt_connected: boolean
  cameras: DiscoveredDevice[]
  chimes: DiscoveredDevice[]
}
