/**
 * Isolated capture entry for the chat sidebar rows of chats whose sub-agents
 * all wait: one held by the per-lane memory share (`?gate=main` feeds the label
 * the gate sent before it named the share, with no cause), one by the memory
 * floor.
 *
 * Mounts the REAL ChatSidebar, fed through the seams the dashboard uses: the
 * slots prop and the `subagent_queued` reducer, as `hover-hold-order.tsx`
 * mounts it.
 *
 * Query string: ?theme=dark|light, ?gate=main
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseConnected } from '../src/store/dashboardSlice'
import { sseSubagentQueued } from '../src/store/chatSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import ChatSidebar from '../src/pages/ChatSidebar'
import type { ChatSlot } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const before = params.get('gate') === 'main'
localStorage.setItem('mc-theme', theme === 'light' ? 'light' : 'dark')
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
localStorage.setItem('mc-session-stale-collapse-ms', '0')

const MIN = 60_000
const now = Date.now()
const slot = (key: string, title: string, msAgo: number, msg: string): ChatSlot => ({
  key,
  title,
  messages: 8,
  running: false,
  agent: 'kirocrew',
  last_message: msg,
  last_ts: new Date(now - msAgo).toISOString(),
} as ChatSlot)

const SHARE = 'chat-share'
const FLOOR = 'chat-floor'
const SLOTS: ChatSlot[] = [
  slot(SHARE, 'Summarize the release notes', 2 * MIN, 'Spawned 2 subagent(s).'),
  slot(FLOOR, 'Index the build logs', 18 * MIN, 'Spawned 2 subagent(s).'),
]

store.dispatch(sseConnected())
// Queued frames alone, as the gateway sends them for a wave none of which has
// started: the row then says what the wave waits on.
store.dispatch(sseSubagentQueued({
  slot: SHARE, queued: 2, reason: 'low_memory', max_wait_secs: 1800, ...(before ? {} : { cause: 'lane_share' }),
}))
store.dispatch(sseSubagentQueued({
  slot: FLOOR, queued: 2, reason: 'low_memory', available_gb: 1.2, required_gb: 3, max_wait_secs: 1800,
}))

initI18n()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>
        <MemoryRouter>
          <div className="flex h-screen bg-bg" data-capture-ready="">
            <ChatSidebar
              slots={SLOTS}
              activeSlot={null}
              unreadSlots={[]}
              history={[]}
              historyHasMore={false}
              defaultAgent="kirocrew"
              installedAgents={[{ name: 'kirocrew', description: 'Kiro Crew' }]}
            />
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
