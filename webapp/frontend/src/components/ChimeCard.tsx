import { Bell, Wifi } from 'lucide-react'
import type { DeviceState } from '@/types'

interface Props {
  deviceState: DeviceState
  name: string
}

function signalColor(signal: number) {
  return signal >= -60 ? 'text-success' : signal >= -75 ? 'text-warning' : 'text-destructive'
}

export default function ChimeCard({ deviceState, name }: Props) {
  return (
    <div className="flex min-h-[60px] items-center gap-3 border-b px-4 py-3 last:border-0">
      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10">
        <Bell className="h-[18px] w-[18px] text-primary" />
      </div>
      <div className="flex-1 min-w-0">
        <p className="truncate text-[15px] font-medium">{name}</p>
        <div className="flex items-center gap-3 mt-0.5">
          {deviceState.wifi_signal !== null && deviceState.wifi_signal !== undefined && (
            <span
              className={`flex items-center gap-1 text-xs font-medium ${signalColor(deviceState.wifi_signal)}`}
              title={deviceState.wifi_network ?? undefined}
            >
              <Wifi className="h-3 w-3" />
              {deviceState.wifi_signal} dBm
            </span>
          )}
          {deviceState.wifi_network && (
            <span className="text-xs text-muted-foreground truncate">{deviceState.wifi_network}</span>
          )}
        </div>
      </div>
      {deviceState.firmware && (
        <span className="text-xs text-muted-foreground shrink-0">{deviceState.firmware}</span>
      )}
    </div>
  )
}
