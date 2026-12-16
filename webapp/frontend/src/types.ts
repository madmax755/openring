export interface Camera {
  id: string
  name: string
  stream: string
  device_id?: string | null
  has_snapshot?: boolean
  /** Optional: used as the snapshot cache key when the backend provides it. */
  snapshot_version?: number | null
  /** Two-way talk is set up for this camera (Settings → Two-way talk). */
  talk?: boolean
  /**
   * Where the live view comes from: "ring" is go2rtc's own Ring connection,
   * which carries video, the doorbell's audio and talk on one session (with
   * ring-mqtt as the automatic fallback); "ring-mqtt" is ring-mqtt's stream.
   */
  live_source?: 'ring' | 'ring-mqtt'
}

export interface TalkStatus {
  enabled: boolean
  status: 'off' | 'ok' | 'reauth'
  cameras: { device_id: string; name: string }[]
  unmatched: string[]
  error: string | null
  enabled_at: number | null
  token_updated_at: number | null
  /** Settings → Two-way talk → Live view source. */
  live_source?: 'auto' | 'ring-mqtt'
}

/**
 * ring-mqtt's own state of a camera's live stream, relayed over the events
 * socket. `active` also covers streams nobody here is watching: a recording in
 * progress, another viewer, or the backend keeping it warm after the last one left.
 */
export type StreamStatus = 'inactive' | 'activating' | 'active' | 'failed'

export type StreamStatuses = Record<string, StreamStatus>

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

export interface RingEvent {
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

export interface Clip {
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

export interface HAEntity {
  entity_id: string
  state: string
  attributes: { friendly_name?: string; [key: string]: unknown }
}

export interface Settings {
  ha_url: string
  ha_token_set: boolean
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
  ha_entity_filter: string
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
  ha_configured: boolean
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
