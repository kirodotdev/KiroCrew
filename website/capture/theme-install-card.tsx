/**
 * Isolated capture entry for the `theme.install` change card.
 *
 * WHY ISOLATED: a pending card exists only while an agent's turn has just
 * proposed it, which no capture run has. This mounts the REAL ChangeCard against
 * the real stylesheet, theme tokens and live i18n catalog, fed the card the
 * gateway's `build_preview` returns for the kind (rows, risk, plan).
 *
 * Scene comes from the query string: ?scene=replace|new|selected|applied|retry&theme=dark|light.
 * `retry` is the selected card after its press: the install answers, the theme
 * catalog refresh fails (stubbed), and the card offers Refresh and select.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import ChangeCard from '../src/cards/ChangeCard'
import type { Card } from '../src/api/cards'
import { initI18n } from '../src/i18n/all'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = params.get('scene') || 'replace'

localStorage.setItem('mc-theme', theme)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

// The press's only request is the install route, which answers with the slug;
// the catalog read after it fails, which is the state `retry` shows.
const json = (status: number, body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } }))
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.href).pathname
  if (path === '/api/themes/install') return json(200, { ok: true, slug: 'daybreak' })
  if (path === '/api/themes') return json(503, { error: 'theme catalog unavailable' })
  if (path.startsWith('/api/')) return json(200, {})
  return realFetch(input, init)
}) as typeof globalThis.fetch

const now = Date.now()
const SOURCE = { type: 'local', path: '/home/dev/themes/lcars' }
const GITHUB = { type: 'github', url: 'https://github.com/example/daybreak-theme' }
const base = {
  id: 'card-capture-1', slot_key: 'chat-capture', revision: 1, status: 'pending' as const,
  kind: 'theme.install', editable: ['select'], created_at: now - 60_000, expires_at: now + 23 * 3600_000,
  undo_unavailable_reason: 'no_identity_check',
}

const replace: Card = {
  ...base, risk: 'code_exec', title: 'Install theme “LCARS”',
  reason: 'I fixed the contrast of the sidebar text in your LCARS pack. Installing it updates the copy you have.',
  params: { source: SOURCE, select: false },
  changes: [
    { field: 'theme', label: 'Theme', after: 'LCARS (lcars)' },
    { field: 'source', label: 'Source', after: 'local folder: /home/dev/themes/lcars' },
    { field: 'level', label: 'Level', after: 'L2' },
    { field: 'variables', label: 'Variables', after: 'dark 34 · light 34' },
    { field: 'size', label: 'Size', after: '18 files · 412.6 KB' },
    { field: 'replaces', label: 'Installed', before: 'installed', after: 'replaces this pack' },
    { field: 'selected_theme', label: 'Current theme', after: 'Matrix (unchanged)' },
    { field: 'theme_files', label: 'File changes', after: '1 added, 2 changed' },
    { field: 'level2', label: 'Level 2 contents', after: 'overlay or top-bar HTML, audio' },
  ],
  plan: { apply: [{ method: 'POST', path: '/api/themes/install', body: { source: SOURCE } }], undo: null },
}
const fresh: Card = {
  ...base, risk: 'normal', title: 'Install theme “Daybreak”',
  reason: 'You asked for a light pack with a warm accent. It is built and passes the validator.',
  params: { source: GITHUB, select: false },
  changes: [
    { field: 'theme', label: 'Theme', after: 'Daybreak (daybreak)' },
    { field: 'source', label: 'Source', after: 'GitHub: https://github.com/example/daybreak-theme' },
    { field: 'level', label: 'Level', after: 'L0' },
    { field: 'variables', label: 'Variables', after: 'dark 12 · light 12' },
    { field: 'size', label: 'Size', after: '2 files · 1.1 KB' },
    { field: 'replaces', label: 'Installed', before: 'not installed', after: 'new install' },
    { field: 'selected_theme', label: 'Current theme', after: 'Matrix (unchanged)' },
  ],
  plan: { apply: [{ method: 'POST', path: '/api/themes/install', body: { source: GITHUB } }], undo: null },
}
const selected: Card = {
  ...fresh,
  params: { source: GITHUB, select: true },
  changes: fresh.changes.map(c => (c.field === 'selected_theme' ? { ...c, after: 'Matrix → Daybreak' } : c)),
}
const applied: Card = { ...fresh, status: 'applied', result: { summary: 'Done: installed theme “Daybreak” (daybreak, L0)' } }
const card = { replace, new: fresh, selected, applied, retry: selected }[scene as 'replace' | 'new' | 'selected' | 'applied' | 'retry'] ?? replace

initI18n('en')
const queryClient = new QueryClient()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <MemoryRouter>
          <div data-capture-root style={{ width: 720, margin: '16px auto', background: 'var(--bg)', padding: 16 }}>
            <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
