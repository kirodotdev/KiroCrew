/**
 * Real-browser evidence for "New chat with favorite": the create menu's
 * favorites flyout and Settings ▸ Chat ▸ Favorite sessions, which its
 * Add and Manage rows open. No gateway: every api call the scenes make answers from the
 * fixtures below.
 *
 *   ?scene=sidebar        the real ChatSidebar (the harness opens its menus)
 *   ?scene=settings       the real ChatPanel on its Favorites page
 *   &add=1                that page with a new favorite's form open
 *   &favs=0               no favorite saved yet
 *   &fail=1               the favorites read fails
 *   &theme=dark|light
 *
 * Driven by scripts/capture-session-favorites.mjs.
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { useEffect } from 'react'
import { store } from '../src/store'
import { sseConnected, sseSlots } from '../src/store/dashboardSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import { UIModeProvider } from '../src/hooks/useUIMode'
import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import ChatSidebar from '../src/pages/ChatSidebar'
import { ChatPanel } from '../src/pages/settings/ChatPanel'
import type { SessionFavorite } from '../src/lib/sessionFavorites'
import type { ChatSlot } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const mode = params.get('theme') === 'light' ? 'light' : 'dark'
const scene = params.get('scene') || 'sidebar'
localStorage.setItem('mc-theme', mode)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', mode === 'light' ? 'kiro-light' : 'kiro-dark')
localStorage.setItem('mc-sidebar-lane', 'flat')
localStorage.setItem('mc-session-stale-collapse-ms', '0')
localStorage.setItem('mc-sidebar-width', '340')

const favorite = (over: Partial<SessionFavorite>): SessionFavorite => ({
  label: '', agent: '', agent_kind: '', model: '', reasoning_effort: '', memory_mode: '', ...over,
})
let favorites: SessionFavorite[] = params.get('favs') === '0' ? [] : [
  favorite({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'claude-sonnet-5.5', reasoning_effort: 'high' }),
  favorite({ agent: 'kirocrew-agent', agent_kind: 'template', model: 'claude-haiku-5.5', memory_mode: 'temporary' }),
  favorite({ agent: 'research-agent', agent_kind: 'template', model: 'claude-opus-5.5', reasoning_effort: 'xhigh' }),
  favorite({ label: 'Review on Claude', model: 'claude-sonnet-5.5' }),
]
// &fail=1: the favorites read fails, so the flyout shows its notice and Retry.
const failRead = params.get('fail') === '1'

const AGENTS = [
  { name: 'kirocrew-agent', selection_kind: 'template' },
  { name: 'research-agent', selection_kind: 'template' },
  { name: 'kirocrew-bot', selection_kind: 'member' },
]
const MODELS = ['auto', 'claude-opus-5.5', 'claude-sonnet-5.5', 'claude-haiku-5.5'].map(model_name => ({ model_name }))
const CONFIG = { agent: { acp_backend: 'kas', model: 'auto', reasoning_effort: '' }, session: {}, dashboard: {}, knowledge: {} }

const loose = api as unknown as Record<string, unknown>
loose.dashboardConfig = async () => {
  if (failRead) throw new Error('503 Service Unavailable')
  return dashboardConfig()
}
const dashboardConfig = () => ({ verbosity: 'default', default_memory_mode: 'persistent', session_favorites: favorites })
loose.updateDashboardConfig = async (patch: { session_favorites?: SessionFavorite[] }) => {
  if (patch.session_favorites) favorites = patch.session_favorites
  return {}
}
loose.kirocrewConfig = async () => CONFIG
loose.agentCatalog = async () => ({ agents: AGENTS, default_agent: 'kirocrew-agent', backend: 'kas' })
loose.kirocrewAgents = async () => ({ agents: AGENTS, default_agent: 'kirocrew-agent' })
loose.models = async () => MODELS
loose.themes = async () => ({ themes: [] })
loose.patchConfig = async () => ({})
loose.agentResolvedModel = async () => ({ model: '', pinned: false })
loose.voiceConfig = async () => ({ enabled: false })
loose.sttConfig = async () => ({ enabled: false, models: {}, language_codes: [] })
loose.tipsStatus = async () => ({ enabled_config: true, opted_out: false })
loose.chatFolders = async () => []
loose.chatTags = async () => []
loose.tagColumns = async () => []
loose.channelsList = async () => ({ channels: [] })

const now = Date.now()
const at = (minAgo: number) => new Date(now - minAgo * 60_000).toISOString()
const ROWS = [
  { key: 'k-1', title: 'Release notes draft', messages: 14, running: false, agent: 'kirocrew-agent', last_ts: at(4), last_message: 'Done.' },
  { key: 'k-2', title: 'Flaky test triage', messages: 31, running: false, agent: 'research-agent', last_ts: at(26), last_message: 'Found it.' },
  { key: 'k-3', title: 'Weekly digest', messages: 6, running: false, agent: 'kirocrew-bot', last_ts: at(95), last_message: 'Sent.' },
] as unknown as ChatSlot[]

function Sidebar() {
  useEffect(() => {
    store.dispatch(sseConnected())
    store.dispatch(sseSlots(ROWS))
  }, [])
  return (
    <div className="flex h-screen bg-bg" data-capture-ready="">
      <ChatSidebar
        slots={ROWS}
        activeSlot={null}
        unreadSlots={[]}
        history={[]}
        historyHasMore={false}
        defaultAgent="kirocrew-agent"
        installedAgents={AGENTS.map(a => ({ name: a.name, source: 'builtin' as const }))}
      />
    </div>
  )
}

function Settings() {
  return (
    <div className="bg-bg text-text" style={{ minHeight: '100vh', padding: 16 }} data-capture-ready="">
      <ChatPanel basePath="/settings" />
    </div>
  )
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
await initI18n()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <UIModeProvider>
          <MemoryRouter initialEntries={[scene === 'settings' ? `/settings/chat/favorite-sessions${params.get('add') === '1' ? '?add=1' : ''}` : '/']}>
            {scene === 'settings' ? <Settings /> : <Sidebar />}
          </MemoryRouter>
        </UIModeProvider>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
