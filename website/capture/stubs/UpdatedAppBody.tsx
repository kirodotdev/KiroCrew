/**
 * Capture-only app bundle for `app-host-updated-notice.html`: the page an app
 * shows, standing in for a bundle the gateway would serve. Once it is on screen
 * it dispatches the `mc:app-reload` event the dashboard socket sends after an
 * automatic update (`unattended: true`), so the real AppHost around it shows
 * its "updated" warning above the running app.
 */
import { useEffect } from 'react'

export default function UpdatedAppBody() {
  useEffect(() => {
    const timer = window.setTimeout(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'notes-pad', unattended: true } }))
    }, 0)
    return () => window.clearTimeout(timer)
  }, [])
  return (
    <div data-testid="the-app" className="m-3 rounded-lg border border-border bg-card p-4 text-sm text-text">
      <h2 className="mb-2 text-base font-medium">Notes</h2>
      <p className="text-muted">Draft: meeting notes for Thursday</p>
    </div>
  )
}
