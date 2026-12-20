import { describe, expect, it } from 'vitest'
import { settingsPayload } from '@/lib/settingsPayload'
import type { Settings } from '@/types'

const settings: Settings = {
  record_motion: true,
  record_ding: true,
  record_duration: 60,
  retention_days: 30,
  notify_url: '',
  notify_on_motion: true,
  notify_on_ding: true,
  notify_on_low_battery: true,
  low_battery_threshold: 20,
  notify_on_connection_lost: true,
  app_password_set: false,
}

describe('settingsPayload', () => {
  it('detects and saves changes to live auto-start alone in either direction', () => {
    const on = settingsPayload({ ...settings, live_autostart: true })
    const off = settingsPayload({ ...settings, live_autostart: false })
    expect(JSON.stringify(on)).not.toBe(JSON.stringify(off))
    expect(on).toHaveProperty('live_autostart', true)
    expect(off).toHaveProperty('live_autostart', false)
  })

  it('omits unsupported options and keeps false and zero values for supported options', () => {
    const body = settingsPayload({ ...settings, notify_on_person: false, notify_motion_cooldown: 0 })
    expect(body).not.toHaveProperty('live_autostart')
    expect(body).not.toHaveProperty('quiet_hours_enabled')
    expect(body).toMatchObject({ notify_on_person: false, notify_motion_cooldown: 0 })
  })

  it('leaves separately saved password and snooze state untouched', () => {
    const body = settingsPayload({ ...settings, app_password_set: true, notify_snooze_until: 123 })
    expect(body).not.toHaveProperty('app_password_set')
    expect(body).not.toHaveProperty('notify_snooze_until')
  })
})
