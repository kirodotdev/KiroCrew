/**
 * Isolated capture entry for the board lane of a busy conductor.
 *
 * Two conductors, each in a state the board files by its live signals:
 * - "Batch Conductor": its worker ended its turn while a sub-agent batch runs. The
 *   worker is in Working, and so is the conductor.
 * - "Busy Conductor": its own turn runs while its ledger holds an ask for the person.
 *   It files under Working, as its row reads, not under Waiting on you.
 *
 * The four state lanes are seeded in the query cache the board reads, so no gateway
 * is needed; the REAL `ChatSidebar` files every card.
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
import { sseConnected, sseSlots } from '../src/store/dashboardSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import ChatSidebar from '../src/pages/ChatSidebar'
import { SESSION_LANES } from '../src/pages/chat/sessionLane'
import type { ChatSlot, TagColumn } from '../src/types'
import '../src/index.css'

const light = new URLSearchParams(location.search).get('theme') === 'light'
localStorage.setItem('mc-theme', light ? 'light' : 'dark')
localStorage.setItem('mc-color-theme', 'kiro')
localStorage.setItem('mc-sidebar-lane', 'flat')
localStorage.setItem('mc-chat-config', JSON.stringify({ tagColumnsEnabled: true }))
localStorage.setItem('mc-session-stale-collapse-ms', '0')
localStorage.setItem('mc-sidebar-width', '1000')

const now = Date.now()
const at = (msAgo: number) => new Date(now - msAgo).toISOString()

const SLOTS = [
  {
    key: 'k-batch-conductor', title: 'Batch Conductor', agent: 'kirocrew',
    running: false, messages: 6, last_ts: at(40_000), last_message: 'Dispatched the review.',
    crew_work: { open: 1, person: 0, items: [{ worker: 'k-batch-worker', stale_at_ms: now + 3_600_000 }] },
  },
  {
    key: 'k-batch-worker', title: 'Review Worker', agent: 'kirocrew-worker',
    running: false, subagents_running: true, messages: 4, last_ts: at(30_000),
    created_by: 'k-batch-conductor', last_message: 'Four reviewers are running.',
  },
  {
    key: 'k-busy-conductor', title: 'Busy Conductor', agent: 'kirocrew',
    running: true, messages: 9, last_ts: at(10_000), last_message: 'Working on your message.',
    crew_work: { open: 1, person: 1, items: [] },
  },
] as unknown as ChatSlot[]

const COLUMNS: TagColumn[] = SESSION_LANES.map((lane, i) => ({
  id: `lane-${lane.key}`, name: '', tag_ids: [], mode: 'any', order: i, source: 'state', state_key: lane.key,
}))

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
queryClient.setQueryData(['tag-columns'], COLUMNS)

function Harness() {
  useEffect(() => {
    store.dispatch(sseConnected())
    store.dispatch(sseSlots(SLOTS))
  }, [])
  return (
    <div className="flex h-screen bg-bg" data-capture-ready="">
      <ChatSidebar
        slots={SLOTS}
        activeSlot={null}
        unreadSlots={[]}
        history={[]}
        historyHasMore={false}
        defaultAgent="kirocrew"
        installedAgents={[
          { name: 'kirocrew', source: 'builtin' },
          { name: 'kirocrew-worker', source: 'builtin' },
        ]}
      />
    </div>
  )
}

initI18n()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <MemoryRouter>
          <Harness />
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
