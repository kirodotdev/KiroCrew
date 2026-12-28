/**
 * Isolated capture entry for #61200: after an update restart, interrupted chats that a
 * resume run holds behind its bound read "Waiting to resume" in the sidebar. Renders the
 * REAL `ChatSidebar`; the first row is a plain interrupted chat, the next two are held.
 *
 * Query string: ?theme=dark|light
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseConnected } from '../src/store/dashboardSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import ChatSidebar from '../src/pages/ChatSidebar'
import type { ChatSlot } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
localStorage.setItem('mc-theme', theme === 'light' ? 'light' : 'dark')
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
localStorage.setItem('mc-sidebar-lane', 'flat')
localStorage.setItem('mc-session-stale-collapse-ms', '0')
localStorage.setItem('mc-sidebar-width', '380')

const MIN = 60_000
const now = Date.now()
const at = (msAgo: number) => new Date(now - msAgo).toISOString()

const ROWS = [
  { key: 'c-run', title: 'Build the release bundle', running: true, last_ts: at(20_000), last_message: 'Running the test suite...' },
  { key: 'c-held-1', title: 'Check the beta deploy', interrupted: true, resume_waiting: true, last_ts: at(2 * MIN), last_message: 'Waiting on the pipeline.' },
  { key: 'c-held-2', title: 'On-call ticket triage', interrupted: true, resume_waiting: true, last_ts: at(5 * MIN), last_message: 'Two tickets need you.' },
  { key: 'c-idle', title: 'Design doc questions', interrupted: true, last_ts: at(12 * MIN), last_message: 'Which option do you want?' },
].map((r) => ({ messages: 12, running: false, agent: 'kirocrew', ...r }))

const UNREAD: string[] = []

function Harness() {
  useEffect(() => { store.dispatch(sseConnected()) }, [])
  return (
    <div className="flex h-screen bg-bg" data-capture-ready="">
      <ChatSidebar
        slots={ROWS as unknown as ChatSlot[]}
        activeSlot={null}
        unreadSlots={UNREAD}
        history={[]}
        historyHasMore={false}
        defaultAgent="kirocrew"
        installedAgents={[{ name: 'kirocrew', source: 'builtin' }]}
      />
    </div>
  )
}

initI18n()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>
        <MemoryRouter>
          <Harness />
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
