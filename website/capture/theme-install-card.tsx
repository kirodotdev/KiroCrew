/**
 * Isolated capture entry for the local-folder `theme.install` change card.
 *
 * Scene comes from the query string: ?scene=replace|new|applied&theme=dark|light.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import ChangeCard from '../src/cards/ChangeCard'
import type { Card } from '../src/api/cards'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = params.get('scene') || 'replace'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const now = Date.now()
const LCARS = { type: 'local', path: '/home/dev/themes/lcars' }
const DAYBREAK = { type: 'local', path: '/home/dev/themes/daybreak' }
const base = {
  id: 'card-capture-1', slot_key: 'chat-capture', revision: 1, status: 'pending' as const,
  kind: 'theme.install', editable: [], created_at: now - 60_000, expires_at: now + 23 * 3600_000,
  undo_unavailable_reason: 'no_identity_check',
}

const replace: Card = {
  ...base, risk: 'code_exec', title: 'Install theme “LCARS”',
  reason: 'I fixed the contrast of the sidebar text in your LCARS pack. Installing it updates the copy you have.',
  params: { source: LCARS },
  changes: [
    { field: 'theme', label: 'Theme', after: 'LCARS (lcars)' },
    { field: 'source', label: 'Source', after: 'local folder: /home/dev/themes/lcars' },
    { field: 'level', label: 'Level', after: 'L2' },
    { field: 'variables', label: 'Variables', after: 'dark 34 · light 34' },
    { field: 'size', label: 'Size', after: '18 files · 412.6 KB' },
    { field: 'replaces', label: 'Installed', before: 'installed', after: 'replaces this pack' },
    { field: 'level2', label: 'Level 2 contents', after: 'overlay or top-bar HTML, audio' },
  ],
  plan: { apply: [{ method: 'POST', path: '/api/themes/install', body: { source: LCARS } }], undo: null },
}
const fresh: Card = {
  ...base, risk: 'normal', title: 'Install theme “Daybreak”',
  reason: 'You asked for a light pack with a warm accent. It is built and passes the validator.',
  params: { source: DAYBREAK },
  changes: [
    { field: 'theme', label: 'Theme', after: 'Daybreak (daybreak)' },
    { field: 'source', label: 'Source', after: 'local folder: /home/dev/themes/daybreak' },
    { field: 'level', label: 'Level', after: 'L0' },
    { field: 'variables', label: 'Variables', after: 'dark 12 · light 12' },
    { field: 'size', label: 'Size', after: '2 files · 1.1 KB' },
    { field: 'replaces', label: 'Installed', before: 'not installed', after: 'new install' },
  ],
  plan: { apply: [{ method: 'POST', path: '/api/themes/install', body: { source: DAYBREAK } }], undo: null },
}
const applied: Card = { ...fresh, status: 'applied', result: { summary: 'Done: installed theme “Daybreak” (daybreak, L0)' } }
const card = { replace, new: fresh, applied }[scene as 'replace' | 'new' | 'applied'] ?? replace

initI18n('en')
const queryClient = new QueryClient()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root style={{ width: 720, margin: '16px auto', background: 'var(--bg)', padding: 16 }}>
          <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
