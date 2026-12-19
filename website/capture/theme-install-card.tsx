/**
 * Isolated capture entry for the local-folder `theme.install` change card.
 *
 * Scene comes from the query string: ?scene=level2|new|update|applied&theme=dark|light.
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
const scene = params.get('scene') || 'new'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const now = Date.now()
const DAYBREAK = { type: 'local', path: '/home/dev/themes/daybreak' }
const base = {
  id: 'card-capture-1', slot_key: 'chat-capture', revision: 1, status: 'pending' as const,
  kind: 'theme.install', editable: [], created_at: now - 60_000, expires_at: now + 23 * 3600_000,
  undo_unavailable_reason: 'no_identity_check',
}

const fresh: Card = {
  ...base, risk: 'normal', title: 'Install theme “Daybreak”',
  reason: 'You asked for a light pack with a warm accent. The manifest is ready for Settings to install.',
  params: { source: DAYBREAK },
  changes: [
    { field: 'theme', label: 'Theme', after: 'Daybreak (daybreak)' },
    { field: 'action', label: 'Action', after: 'Install new theme' },
    { field: 'source', label: 'Source', after: 'local folder: /home/dev/themes/daybreak' },
    { field: 'level', label: 'Level', after: 'L0' },
    { field: 'variables', label: 'Variables', after: 'Checked by Settings during install' },
  ],
  plan: { apply: [{ method: 'POST', path: '/api/themes/install', body: { source: DAYBREAK } }], undo: null },
}
const LCARS = { type: 'local', path: '/home/dev/themes/lcars' }
const level2: Card = {
  ...base, risk: 'code_exec', title: 'Install theme “LCARS”',
  reason: 'You asked for an LCARS pack with a top bar and sounds. The Level 2 manifest is ready for Settings to install.',
  params: { source: LCARS },
  changes: [
    { field: 'theme', label: 'Theme', after: 'LCARS (lcars)' },
    { field: 'action', label: 'Action', after: 'Install new theme' },
    { field: 'source', label: 'Source', after: 'local folder: /home/dev/themes/lcars' },
    { field: 'level', label: 'Level', after: 'L2' },
    { field: 'variables', label: 'Variables', after: 'Checked by Settings during install' },
    { field: 'code', label: 'May run script', after: 'Level 2' },
  ],
  plan: { apply: [{ method: 'POST', path: '/api/themes/install', body: { source: LCARS } }], undo: null },
}
const update: Card = {
  ...fresh, title: 'Update theme “Daybreak”',
  reason: 'You asked for a warmer accent on the Daybreak pack you already use. Settings will replace the installed copy.',
  changes: fresh.changes.map((row) => (row.field === 'action' ? { ...row, after: 'Update installed theme' } : row)),
}
const applied: Card = { ...fresh, status: 'applied', result: { summary: 'Done: installed theme “Daybreak” (daybreak, L0)' } }
const card = { level2, new: fresh, update, applied }[scene as 'level2' | 'new' | 'update' | 'applied'] ?? fresh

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
