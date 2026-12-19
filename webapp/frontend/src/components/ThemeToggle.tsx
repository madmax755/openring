import { Monitor, Moon, Sun } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { setThemePreference, useThemePreference, type ThemePreference } from '@/lib/theme'

const NEXT: Record<ThemePreference, ThemePreference> = { system: 'light', light: 'dark', dark: 'system' }
const LABEL: Record<ThemePreference, string> = {
  system: 'System theme',
  light: 'Light theme',
  dark: 'Dark theme',
}
const ICON = { system: Monitor, light: Sun, dark: Moon }

/** One button that cycles system → light → dark. Settings has the explicit choice. */
export function ThemeToggle({ className }: { className?: string }) {
  const pref = useThemePreference()
  const Icon = ICON[pref]
  return (
    <Button
      size="icon"
      variant="ghost"
      className={cn('h-11 w-11 rounded-full lg:h-9 lg:w-9', className)}
      title={`${LABEL[pref]} — switch to ${LABEL[NEXT[pref]].toLowerCase()}`}
      aria-label={`${LABEL[pref]}. Switch to ${LABEL[NEXT[pref]].toLowerCase()}`}
      onClick={() => setThemePreference(NEXT[pref])}
    >
      <Icon className="h-[18px] w-[18px]" />
    </Button>
  )
}

/** The explicit three-way choice, for the settings sheet. */
export function ThemeSegmented() {
  const pref = useThemePreference()
  return (
    <div role="radiogroup" aria-label="Theme" className="flex rounded-xl bg-muted p-1">
      {(['system', 'light', 'dark'] as const).map(option => {
        const Icon = ICON[option]
        return (
          <button
            key={option}
            type="button"
            // oxlint-disable-next-line jsx-a11y/prefer-tag-over-role -- a segmented control styled as buttons; <input type="radio"> would need a label/input restructure for the same look
            role="radio"
            aria-checked={pref === option}
            onClick={() => setThemePreference(option)}
            className={cn(
              "relative flex h-10 flex-1 items-center after:absolute after:-inset-y-1 after:inset-x-0 after:content-[''] justify-center gap-2 rounded-lg text-sm font-medium transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
              pref === option
                ? 'bg-card text-foreground shadow-card'
                : 'text-muted-foreground hover:text-foreground',
            )}
          >
            <Icon className="h-4 w-4" />
            {option.charAt(0).toUpperCase() + option.slice(1)}
          </button>
        )
      })}
    </div>
  )
}
