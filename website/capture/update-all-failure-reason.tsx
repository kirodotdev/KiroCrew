/**
 * Isolated capture entry for Update All's failure notice on Apps > Discover >
 * Updates.
 *
 * WHY ISOLATED: the notice only appears once an update request fails against
 * the gateway, which the dev server does not run. The page runs the real
 * `useAppUpdates` hook's `updateAll` with `api.updateApp` stubbed to reject
 * for two apps, and renders the notice it reports through `ErrorNotice`, as
 * the Discover page does: one line per failed app, then the gateway's reason.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'

// `../src/i18n/all` registers every language catalog (plain `../src/i18n` is
// English-only), as the shared entry contract requires of every capture.
import { initI18n } from '../src/i18n/all'
import { api } from '../src/api/client'
import ErrorNotice from '../src/components/ErrorNotice'
import { useAppUpdates } from '../src/pages/apps/useAppUpdates'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const REASONS: Record<string, string> = {
  notes: "git clone failed: repository 'acme/notes' not found",
  docs: 'cannot update docs now: its recorded source folder is gone',
}
api.updateApp = async (name: string) => { throw new Error(REASONS[name]) }

const APPS = [
  { name: 'notes', displayName: 'Notes', source: 'registry:notes' },
  { name: 'docs', displayName: 'Docs', source: 'registry:docs' },
] as never[]

function Scene() {
  const [error, setError] = useState('')
  const { updateAll } = useAppUpdates({
    apps: APPS, updatables: APPS, announceAppsChanged: () => {}, updateApp: () => {},
    setError, setSuccess: () => {}, rowUpdatesInPlace: true,
  })
  // Run the batch once on mount; `updateAll` is a fresh closure each render.
  useEffect(() => { void updateAll() }, [])
  return error ? <ErrorNotice message={error} onDismiss={() => setError('')} /> : null
}

async function main() {
  await initI18n('en')
  const root = createRoot(document.getElementById('root')!)
  root.render(
    <MemoryRouter>
      <div className="min-h-screen bg-bg text-text p-6" data-testid="scene" style={{ maxWidth: 720 }}>
        <Scene />
      </div>
    </MemoryRouter>,
  )
}

void main()
