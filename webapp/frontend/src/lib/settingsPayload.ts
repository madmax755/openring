import type { Settings } from '@/types'

// Only send options the server returned. Older backends omit unsupported keys.
const OPTIONAL_KEYS = [
  'live_autostart',
  'notify_on_person',
  'notify_motion_cooldown',
  'quiet_hours_enabled',
  'quiet_hours_start',
  'quiet_hours_end',
  'quiet_hours_allow_ding',
  'quiet_hours_tz',
  'notify_muted_cameras',
  'dashboard_url',
] as const

/** The shared Save button compares and posts exactly these settings. */
export function settingsPayload(settings: Settings) {
  return {
    record_motion: settings.record_motion,
    record_ding: settings.record_ding,
    record_duration: settings.record_duration,
    retention_days: settings.retention_days,
    notify_url: settings.notify_url,
    notify_on_motion: settings.notify_on_motion,
    notify_on_ding: settings.notify_on_ding,
    notify_on_low_battery: settings.notify_on_low_battery,
    low_battery_threshold: settings.low_battery_threshold,
    notify_on_connection_lost: settings.notify_on_connection_lost,
    ...Object.fromEntries(
      OPTIONAL_KEYS.filter(key => settings[key] !== undefined).map(key => [key, settings[key]]),
    ),
  }
}
