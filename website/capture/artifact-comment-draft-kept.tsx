/** Isolated capture entry for #48594: a comment write in flight, and a refused one.
 *
 * WHY ISOLATED: the states need a server that holds or refuses a write. Here the
 * hosts mount over a fetch stub:
 *
 * - left: the REAL `useFileArtifactComments` sidebar (the file viewer's host),
 *   whose add, reply and edit writes go through the stub.
 * - right: the REAL `CommentThreadPopover`, whose reply answers from the same mode.
 *
 * Query string: ?theme=dark|light&mode=hold|refuse
 *   hold   — every comment write stays on the wire (never answers).
 *   refuse — every comment write answers 500 "network down".
 */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import { useFileArtifactComments } from '../src/components/FileArtifactComments'
import { CommentThreadPopover } from '../src/components/CommentThreadPopover'
import type { ArtifactComment } from '../src/types'

initI18n()

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
const mode = params.get('mode') === 'refuse' ? 'refuse' : 'hold'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const SLUG = 'quarterly-plan'
const root = {
  id: 'c1', origin: 'local', scope: 'private', author: 'sam', is_agent: false,
  body: 'Name the two teams piloting this.', thread_id: 'c1', status: 'open', sync_state: 'local_only',
  created_at: '2026-06-01T02:00:00Z', updated_at: '2026-06-01T02:00:00Z',
} as unknown as ArtifactComment

/** Comment writes the stub has answered, so the capture script can wait on a refusal. */
declare global { interface Window { __answeredWrites: number } }
window.__answeredWrites = 0
const answered = <T,>(value: T): T => { window.__answeredWrites++; return value }

/** API stub: reads answer from the fixture; a comment write holds or refuses per `mode`. */
const passThrough = window.fetch.bind(window)
window.fetch = (input, init) => {
  const href = String(input instanceof Request ? input.url : input)
  if (!href.includes('/api/')) return passThrough(input, init)
  const method = (init?.method || (input instanceof Request ? input.method : 'GET')).toUpperCase()
  if (method !== 'GET' && href.includes(`/api/artifacts/${SLUG}/comments`)) {
    if (mode === 'hold') return new Promise<Response>(() => {})
    return Promise.resolve(answered(Response.json({ detail: 'network down' }, { status: 500 })))
  }
  const body = href.includes(`/api/artifacts/${SLUG}/comments`) ? { comments: [root], remote_sync_error: null } : {}
  return Promise.resolve(Response.json(body))
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const noop = () => {}
const popoverWrite = () => (mode === 'hold' ? new Promise<boolean>(() => {}) : Promise.resolve(answered(false)))

function Harness() {
  const previewRef = { current: null }
  const scrollRef = { current: null }
  const { sidebar } = useFileArtifactComments({ slug: SLUG, previewRef, scrollRef })
  return (
    <div className="bg-bg text-text" style={{ display: 'flex', gap: 24, padding: 16, height: '100vh', boxSizing: 'border-box' }}>
      <div data-testid="sidebar" style={{ width: 340, flexShrink: 0, display: 'flex' }}>{sidebar}</div>
      <div data-testid="popover" style={{ flex: 1, position: 'relative' }}>
        <CommentThreadPopover comments={[root]} rootId="c1" rect={{ x: 400, y: 24, w: 120, h: 18 }}
          onClose={noop} onReply={popoverWrite} onResolve={noop} onMarkReview={noop} onReopen={noop} onDelete={noop} />
      </div>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <Harness />
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
