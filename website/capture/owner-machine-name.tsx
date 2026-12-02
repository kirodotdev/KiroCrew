/**
 * Isolated capture entry for #44953: a Shared Crew whose owner is known only by
 * this machine's host name (a team Crew key on EC2), read by a relay teammate.
 * Renders the REAL `ChatSidebar` (session creator bylines, participant chips and
 * the Started by filter), the REAL `MessageByline` and the REAL chat `ErrorCard`
 * for a host that cannot build a sandbox, over the dashboard's own query client; the harness
 * (`scripts/capture-44953-owner-machine-name.mjs`) answers the Shared Crew routes.
 *
 * Query string: ?theme=dark|light
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseConnected } from '../src/store/dashboardSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import { queryClient } from '../src/api/queryClient'
import ChatSidebar from '../src/pages/ChatSidebar'
import { MessageByline } from '../src/pages/chat/shared-crew/MessageByline'
import { ErrorCard } from '../src/pages/chat/ErrorCard'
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

const HOST = 'ip-172-31-97-93.ec2.internal'
const principal = (id: string, name: string, login = '') => ({ id, kind: 'human' as const, display: { name, login, captured_at: null } })
const OWNER = principal('p_' + 'a'.repeat(32), HOST)
const ANN = principal('p_' + 'b'.repeat(32), 'ann@example.com', 'ann@example.com')

const now = Date.now()
const at = (msAgo: number) => new Date(now - msAgo).toISOString()
const attributed = (creator: typeof OWNER) => ({ creator, availability: 'recorded', created_at: now / 1000 })
const ROWS = [
  { key: 'c-rollout', title: 'Relay Rollout Checklist Planning', messages: 8, running: false, agent: 'kirocrew', last_ts: at(60_000), last_message: 'Checklist drafted.', attribution: attributed(OWNER), participants: [OWNER, ANN] },
  { key: 'c-disk', title: 'Daily Disk Space Cron Job', messages: 4, running: false, agent: 'kirocrew', last_ts: at(9 * 60_000), last_message: 'Cron job added.', attribution: attributed(OWNER), participants: [OWNER] },
  { key: 'c-mine', title: 'How many people are here', messages: 2, running: false, agent: 'kirocrew', last_ts: at(20 * 60_000), last_message: 'Two people so far.', attribution: attributed(ANN), participants: [ANN, OWNER] },
]

function Harness() {
  useEffect(() => { store.dispatch(sseConnected()) }, [])
  return (
    <div className="flex h-screen bg-bg" data-capture-ready="">
      <ChatSidebar
        slots={ROWS as unknown as ChatSlot[]}
        activeSlot={null}
        unreadSlots={[]}
        history={[]}
        historyHasMore={false}
        defaultAgent="kirocrew"
        installedAgents={[{ name: 'kirocrew', source: 'builtin' }]}
      />
      <div className="flex-1 flex flex-col gap-4 p-6 text-[14px] text-text" data-testid="capture-transcript">
        <div className="self-start max-w-[70%]">
          <MessageByline meta={{ author: OWNER }} />
          <div className="rounded-lg ring-1 ring-border px-3 py-2">Draft the relay rollout checklist.</div>
        </div>
        <div className="self-start max-w-[70%] text-muted">Here is the checklist ...</div>
        <div className="w-full max-w-[560px]" data-testid="capture-sandbox-card">
          <ErrorCard
            content="host_sandbox_unavailable: Sandbox backend unavailable and allow_unsandboxed_exec is not set."
            meta={{ code: 'host_sandbox_unavailable', at: '2026-11-30T05:54:00+00:00' }}
          />
        </div>
      </div>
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
