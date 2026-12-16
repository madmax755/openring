import type { ReactNode } from 'react'
import { Label } from '@/components/ui/label'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import type { Bell } from 'lucide-react'

// Building blocks of the settings sheet: grouped cards of rows, iOS-style.

export function Section({
  icon: Icon,
  title,
  description,
  children,
}: {
  icon: typeof Bell
  title: string
  description?: string
  children: ReactNode
}) {
  return (
    <section aria-label={title}>
      <div className="mb-2 flex items-center gap-2 px-1">
        <Icon className="h-4 w-4 text-primary" aria-hidden />
        <h3 className="text-[13px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
          {title}
        </h3>
      </div>
      {description && <p className="-mt-1 mb-2 px-1 text-[13px] text-muted-foreground">{description}</p>}
      <div className="divide-y overflow-hidden rounded-2xl border bg-card shadow-card">{children}</div>
    </section>
  )
}

export function Row({
  title,
  description,
  htmlFor,
  inset = false,
  children,
}: {
  title: string
  description?: string
  htmlFor?: string
  inset?: boolean
  children: ReactNode
}) {
  return (
    <div
      className={`flex min-h-[56px] items-center justify-between gap-4 py-2.5 pr-4 ${inset ? 'pl-8' : 'pl-4'}`}
    >
      <label htmlFor={htmlFor} className="min-w-0">
        <span className="block text-[15px]">{title}</span>
        {description && <span className="block text-[13px] text-muted-foreground">{description}</span>}
      </label>
      {children}
    </div>
  )
}

export function ToggleRow({
  title,
  description,
  checked,
  onChange,
}: {
  title: string
  description?: string
  checked: boolean
  onChange: (value: boolean) => void
}) {
  return (
    <div className="flex min-h-[56px] items-center justify-between gap-4 px-4 py-2.5">
      <div className="min-w-0">
        <p className="text-[15px]">{title}</p>
        {description && <p className="text-[13px] text-muted-foreground">{description}</p>}
      </div>
      <Switch
        aria-label={description ? `${title}: ${description}` : title}
        checked={checked}
        onCheckedChange={onChange}
      />
    </div>
  )
}

export function NumberField({
  id,
  value,
  min,
  max,
  suffix,
  onChange,
}: {
  id: string
  value: number
  min?: number
  max?: number
  suffix: string
  onChange: (e: React.ChangeEvent<HTMLInputElement>) => void
}) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <Input
        id={id}
        type="number"
        inputMode="numeric"
        min={min}
        max={max}
        className="h-11 w-20 text-right tabular-nums"
        value={value}
        onChange={onChange}
      />
      <span className="w-9 text-[13px] text-muted-foreground">{suffix}</span>
    </div>
  )
}

export function Field({
  id,
  label,
  hint,
  children,
}: {
  id: string
  label: string
  hint?: string
  children: ReactNode
}) {
  return (
    <div className="space-y-2">
      <Label htmlFor={id} className="text-foreground">
        {label}
      </Label>
      {children}
      {hint && <p className="text-xs leading-relaxed text-muted-foreground">{hint}</p>}
    </div>
  )
}
