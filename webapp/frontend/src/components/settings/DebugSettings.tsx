import { useState } from 'react'
import { Bug, Download, Share2, Trash2 } from 'lucide-react'
import { Section, ToggleRow } from '@/components/SettingsParts'
import { Button } from '@/components/ui/button'
import { clearReport, reportFile, setDebugMode, useDebugCount, useDebugMode } from '@/lib/debugReport'

export default function DebugSettings() {
  const enabled = useDebugMode()
  const count = useDebugCount()
  const [message, setMessage] = useState('')

  function save() {
    try {
      const file = reportFile()
      const url = URL.createObjectURL(file)
      const link = document.createElement('a')
      link.href = url
      link.download = file.name
      document.body.append(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
      setMessage('Check Downloads. If the file opened, use Share → Save to Files.')
    } catch {
      setMessage('Could not save this file. Try sharing it instead.')
    }
  }

  async function share() {
    setMessage('')
    try {
      const files = [reportFile()]
      if (typeof navigator.canShare !== 'function' || !navigator.canShare({ files })) {
        setMessage('File sharing is unavailable here. Use Save file instead.')
        return
      }
      await navigator.share({ files })
    } catch (error) {
      if (!(error instanceof DOMException && error.name === 'AbortError'))
        setMessage('Sharing failed. Use Save file instead.')
    }
  }

  return (
    <Section icon={Bug} title="Diagnostics">
      <ToggleRow
        title="Debug mode"
        checked={enabled}
        onChange={value => {
          setMessage('')
          setDebugMode(value)
        }}
        description="Applies immediately and restarts active live views. Reproduce the problem, then return here to export."
      />
      {(enabled || count > 0) && (
        <div className="space-y-3 p-4">
          <p className="text-sm font-medium">
            {enabled ? 'Recording' : 'Stopped'} · {count} events
          </p>
          <p className="text-[13px] text-muted-foreground">
            Includes browser details, connection statistics and server timings. No video, audio or passwords.
            Save before reloading or closing this tab.
          </p>
          {count > 0 && (
            <div className="flex flex-wrap gap-2">
              {typeof navigator.share === 'function' && (
                <Button type="button" className="h-11" onClick={() => void share()}>
                  <Share2 className="size-4" />
                  Share
                </Button>
              )}
              <Button type="button" variant="outline" className="h-11" onClick={save}>
                <Download className="size-4" />
                Save file
              </Button>
              <Button
                type="button"
                variant="ghost"
                className="h-11"
                onClick={() => {
                  if (window.confirm('Clear all recorded debug events?')) {
                    clearReport()
                    setMessage('')
                  }
                }}
              >
                <Trash2 className="size-4" />
                Clear
              </Button>
            </div>
          )}
          {message && <output className="text-[13px]">{message}</output>}
        </div>
      )}
    </Section>
  )
}
