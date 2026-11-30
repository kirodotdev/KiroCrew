/**
 * Isolated capture entry for the Shared Crew owner label on the surfaces that
 * name a stamped principal: the message byline, the session row's creator
 * byline with its participant chips, and the Sessions "Started by" section of
 * the Sort and filter menu.
 *
 * The scene is a teammate's view (Ann, on the Kiro relay) of a Crew whose host
 * runs on a team Crew key with no sign-in e-mail and no Tailscale: the owner's
 * local principal is stamped with the host name. The sidebar is the real
 * `ChatSidebar` facade over the real store; the React Query cache is seeded
 * with the bodies the mode, People, capabilities and viewer reads would answer,
 * the Shared Crew reads, folders, board columns and dashboard config are
 * answered from fixtures in this file, and every other `/api/*` request
 * answers 404, so no gateway is needed.
 *
 * `?before=1` seeds a mode body without `owner_ids` (what a gateway answered
 * before the field existed), so the same components draw the stamped host name.
 * `?theme=light` for the light frame.
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import { sseConnected } from '../src/store/dashboardSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import { queryClient } from '../src/api/queryClient'
import ChatSidebar from '../src/pages/ChatSidebar'
import { MessageByline } from '../src/pages/chat/shared-crew/MessageByline'
import type { PublicPrincipal } from '../src/api/sharedCrew'
import type { CrewModeResponse } from '../src/api/sharedCrewMode'
import { ALL_UNAVAILABLE, type PeopleRow } from '../src/api/sharedCrewUi'
import { sharedCrewKeys } from '../src/hooks/sharedCrew/sharedCrewSocket'
import type { ChatSlot } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const BEFORE = params.get('before') === '1'
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', `kiro-${theme}`)
localStorage.setItem('mc-sidebar-lane', 'flat')
localStorage.setItem('mc-session-stale-collapse-ms', '0')
localStorage.setItem('mc-sidebar-width', '380')

const HOST = 'ip-172-31-4-9.ec2.internal'
const person = (id: string, name: string, login = ''): PublicPrincipal => ({ id, kind: 'human', display: { name, login, captured_at: null } })
const OWNER = person('p_' + 'a'.repeat(32), HOST)
const OWNER_STARTUP = person('p_' + 'b'.repeat(32), HOST)
const ANN = person('p_' + 'c'.repeat(32), 'Ann Lee', 'ann@example.test')
const CY = person('p_' + 'd'.repeat(32), 'Cy Park', 'cy@example.test')

const MODE: CrewModeResponse = {
  schema_version: 1,
  mode: 'network',
  crew_id: 'crew-capture',
  viewer: ANN,
  viewer_ids: [ANN.id],
  team_config: { state: 'not_configured', reason: '', capability: '', cause: '' },
  console: { state: 'not_offered', url: '' },
  adapters: {},
  workload_identity_ref: 'unavailable',
  viewer_via: 'kiro_login',
  owner_label: HOST,
  ...(BEFORE ? {} : { owner_ids: [OWNER.id, OWNER_STARTUP.id], owner_named_by_machine: true }),
}
const PEOPLE: PeopleRow[] = [
  { principal: OWNER, sources: ['observed'], is_owner: true },
  { principal: ANN, sources: ['observed'], is_viewer: true },
  { principal: CY, sources: ['observed'] },
]
const CAPABILITIES = { ...ALL_UNAVAILABLE, attribution: 'available', shared_crew_preview: true }
const PEOPLE_BODY = { schema_version: 1, directory: { state: 'unavailable' }, people: PEOPLE }
queryClient.setQueryData(sharedCrewKeys.capabilities, CAPABILITIES)
queryClient.setQueryData(sharedCrewKeys.mode, MODE)
queryClient.setQueryData(sharedCrewKeys.people, PEOPLE_BODY)
queryClient.setQueryData(sharedCrewKeys.viewer, ANN)

// No gateway answers here. The sidebar's own hooks refetch on mount, so the
// Shared Crew reads answer the same fixtures, which keeps the sidebar's
// read-failure notices quiet; every other /api route is absent (404), as on a
// gateway that does not serve it, and each reader draws its "not available" state.
const answers: Record<string, unknown> = {
  '/api/shared-crew/capabilities': CAPABILITIES,
  '/api/shared-crew/mode': MODE,
  '/api/shared-crew/people': PEOPLE_BODY,
  '/api/auth/me': { principal: ANN, owner_ok: false },
  // The three reads the sidebar's own banner reports when they are missing:
  // no folders, no board columns, the default folder order.
  '/api/chat/folders': [],
  '/api/chat/tag-columns': [],
  '/api/config/kirocrew': { dashboard: {} },
}
// The capture script judges a frame only once every read has settled. The
// theme catalog read retries on its own and draws nothing here, so it is left
// out, as the sidebar tests leave it out.
;(window as unknown as { __captureIdle: () => boolean }).__captureIdle = () =>
  queryClient.isFetching({ predicate: q => q.queryKey[0] !== 'custom-themes-catalog' }) === 0
const realFetch = window.fetch.bind(window)
window.fetch = async (input, init) => {
  const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, location.href)
  if (!url.pathname.startsWith('/api/')) return realFetch(input, init)
  const headers = { 'content-type': 'application/json' }
  if (url.pathname in answers) return new Response(JSON.stringify(answers[url.pathname]), { status: 200, headers })
  return new Response(JSON.stringify({ error: 'not found' }), { status: 404, headers })
}

const now = Date.now()
const at = (msAgo: number) => new Date(now - msAgo).toISOString()
const made = (creator: PublicPrincipal) => ({ creator, availability: 'recorded', created_at: now / 1000 })
const ROWS = [
  { key: 'c-key', title: 'Rotate the deploy key', messages: 8, running: false, agent: 'kirocrew', last_ts: at(60_000), last_message: 'Key rotated.', attribution: made(OWNER), participants: [OWNER, ANN, CY] },
  { key: 'c-digest', title: 'Nightly digest', messages: 4, running: false, agent: 'kirocrew', last_ts: at(9 * 60_000), last_message: 'Digest sent.', attribution: made(OWNER_STARTUP), participants: [OWNER_STARTUP] },
  { key: 'c-ci', title: 'Why did CI go red', messages: 2, running: false, agent: 'kirocrew', last_ts: at(20 * 60_000), last_message: 'A flaky test.', attribution: made(ANN), participants: [ANN, OWNER] },
  { key: 'c-notes', title: 'Draft the release notes', messages: 3, running: false, agent: 'kirocrew', last_ts: at(40 * 60_000), last_message: 'Draft ready.', attribution: made(CY), participants: [CY] },
]

/** Three user rows as the transcript draws a teammate's view: a run by the
 *  owner, then one by Cy. The viewer's own row (Ann) carries no byline. */
function Transcript() {
  const rows = [
    { author: OWNER, text: 'Rotate the deploy key before Friday.' },
    { author: CY, text: 'On it. Which environment first?' },
    { author: ANN, text: 'Staging, then prod.' },
  ]
  return (
    <div className="flex-1 flex flex-col gap-2 p-6 text-[14px]" data-capture-transcript>
      {rows.map((row, i) => {
        const own = row.author.id === ANN.id
        return (
          <div key={i} className={`flex flex-col max-w-[70%] ${own ? 'self-end items-end' : 'self-start items-start'}`}>
            <MessageByline meta={{ author: row.author }} slotKey="c-key" />
            <div className={`rounded-xl px-3 py-2 ${own ? 'bg-accent text-accent-fg' : 'border border-border text-text'}`}>{row.text}</div>
          </div>
        )
      })}
    </div>
  )
}

function Harness() {
  useEffect(() => { store.dispatch(sseConnected()) }, [])
  return (
    <div className="flex h-screen bg-bg text-text" data-capture-root>
      <ChatSidebar
        slots={ROWS as unknown as ChatSlot[]}
        activeSlot={null}
        unreadSlots={[]}
        history={[]}
        historyHasMore={false}
        defaultAgent="kirocrew"
        installedAgents={[{ name: 'kirocrew', source: 'builtin' }]}
      />
      <Transcript />
    </div>
  )
}

initI18n('en')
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
