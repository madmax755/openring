import { useMemo, useState } from 'react'
import { CalendarDays, ChevronDown, ChevronLeft, ChevronRight } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { activityCalendar } from '@/lib/activityDates'
import type { TimelineItem } from '@/lib/timeline'
import { cn } from '@/lib/utils'

interface Props {
  /** All matching rows before pagination or the date filter. */
  items: TimelineItem[]
  selected: number | null
  today: number
  onSelect: (day: number | null) => void
  onClose: () => void
}

const monthName = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric', calendar: 'gregory' })
const fullDate = new Intl.DateTimeFormat(undefined, { dateStyle: 'full', calendar: 'gregory' })

export default function ActivityCalendar({ items, selected, today, onSelect, onClose }: Props) {
  const { counts, months } = useMemo(() => activityCalendar(items), [items])
  // Remember a month by date so an arriving event cannot shift the calendar.
  const [browsing, setBrowsing] = useState(() => new Date(selected ?? months[0] ?? today).setDate(1))
  const index = Math.max(0, months.indexOf(browsing))
  const month = months[index] ?? browsing
  const older = months[index + 1]
  const newer = months[index - 1]
  const first = new Date(month)
  const year = first.getFullYear()
  const number = first.getMonth()
  const length = new Date(year, number + 1, 0).getDate()
  const offset = (first.getDay() + 6) % 7 // Monday first

  return (
    <Sheet
      open
      onOpenChange={open => {
        if (!open) onClose()
      }}
    >
      <SheetContent
        aria-describedby="date-hint"
        className="inset-0 m-auto h-fit max-h-[calc(100dvh-2rem)] w-[calc(100%-1rem)] max-w-sm overflow-y-auto overscroll-contain rounded-3xl border bg-card shadow-pop data-[state=open]:animate-pop-in sm:max-w-sm"
      >
        <div className="flex min-h-14 items-center gap-2 border-b px-5 pr-14">
          <CalendarDays className="h-5 w-5 text-primary" aria-hidden />
          <SheetTitle>Activity by date</SheetTitle>
        </div>
        <div className="px-3 pb-4 pt-2 sm:px-4">
          <div className="flex items-center justify-between">
            <Button
              size="icon"
              variant="ghost"
              className="h-11 w-11 shrink-0 rounded-full"
              aria-label="Previous month with activity"
              disabled={older === undefined}
              onClick={() => {
                if (older !== undefined) setBrowsing(older)
              }}
            >
              <ChevronLeft className="h-5 w-5" />
            </Button>
            <div className="relative flex h-11 min-w-0 items-center gap-1 rounded-lg px-2 font-semibold focus-within:ring-2 focus-within:ring-ring">
              <span aria-live="polite" className="truncate">
                {monthName.format(month)}
              </span>
              {months.length > 1 && (
                <>
                  <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" />
                  <select
                    className="absolute inset-0 w-full cursor-pointer text-base opacity-0"
                    aria-label="Month with activity"
                    value={month}
                    onChange={event => setBrowsing(Number(event.target.value))}
                  >
                    {months.map(start => (
                      <option key={start} value={start}>
                        {monthName.format(start)}
                      </option>
                    ))}
                  </select>
                </>
              )}
            </div>
            <Button
              size="icon"
              variant="ghost"
              className="h-11 w-11 shrink-0 rounded-full"
              aria-label="Next month with activity"
              disabled={newer === undefined}
              onClick={() => {
                if (newer !== undefined) setBrowsing(newer)
              }}
            >
              <ChevronRight className="h-5 w-5" />
            </Button>
          </div>
          <div className="mt-1 grid grid-cols-7 gap-1 text-center tabular-nums">
            {['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su'].map(label => (
              <span key={label} aria-hidden className="py-1 text-xs font-medium text-muted-foreground">
                {label}
              </span>
            ))}
            {Array.from({ length }, (_, i) => {
              const day = new Date(year, number, i + 1).getTime()
              const count = counts.get(day) ?? 0
              const active = day === selected
              return (
                <button
                  key={day}
                  type="button"
                  disabled={!count}
                  aria-pressed={active}
                  aria-current={day === today ? 'date' : undefined}
                  aria-label={`${fullDate.format(day)}, ${count} ${count === 1 ? 'result' : 'results'}`}
                  style={i === 0 ? { gridColumnStart: offset + 1 } : undefined}
                  onClick={() => onSelect(day)}
                  className={cn(
                    'flex h-12 flex-col items-center justify-center rounded-xl text-sm font-semibold transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1 disabled:font-normal disabled:text-muted-foreground/60',
                    active
                      ? 'bg-primary text-primary-foreground'
                      : count > 0 && 'bg-primary/10 hover:bg-primary/20',
                    day === today && !active && 'ring-1 ring-inset ring-primary',
                  )}
                >
                  {i + 1}
                  {count > 0 && (
                    <span className={cn('text-[11px] font-medium', !active && 'text-primary')}>{count}</span>
                  )}
                </button>
              )
            })}
          </div>
          <p id="date-hint" className="my-4 text-center text-[13px] text-muted-foreground">
            {counts.size > 0
              ? 'Numbers below each date show matching results.'
              : 'No dated activity matches these filters.'}
          </p>
          <Button variant="outline" className="h-11 w-full rounded-xl" onClick={() => onSelect(null)}>
            Show all dates
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  )
}
