/**
 * Real-browser evidence for "New chat with favorite": the create menu's
 * favorites flyout and Settings ▸ Chat ▸ Favorite sessions, which its
 * Manage row opens. No gateway: every api call the scenes make answers from the
 * fixtures below.
 *
 *   ?scene=sidebar        the real ChatSidebar (the harness opens its menus)
 *   ?scene=settings       the real ChatPanel on its Favorites page
 *   &from=<key>           that page as Save as favorite opens it for session <key>
 *   &favs=0               no favorite saved yet
 *   &favs=max             the list at its limit (SESSION_FAVORITES_MAX)
 *   &fail=1               the favorites read fails
 *   &savefail=1           every favorites save fails
 *   &listfail=1           the agent list and the model list fail to load
 *   &noeffort=1           a favorite saved with a level on a model that takes none
 *   &project=1            a favorite on an agent template only its project declares
 *   &clash=1              two favorites whose projects share a folder name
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
import { FAVORITE_FROM_PARAM, SESSION_FAVORITES_MAX, type SessionFavorite } from '../src/lib/sessionFavorites'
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
  label: '', agent: '', agent_kind: '', model: '', reasoning_effort: '', memory_mode: '', project: '', ...over,
})
const SAMPLE = [
  favorite({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'claude-sonnet-5.5', reasoning_effort: 'high' }),
  // The same Bot and model as the first, apart only in effort and memory mode.
  favorite({ agent: 'kirocrew-bot', agent_kind: 'member', model: 'claude-sonnet-5.5', reasoning_effort: 'low', memory_mode: 'incognito' }),
  favorite({ agent: 'kirocrew-agent', agent_kind: 'template', model: 'claude-haiku-5.5', memory_mode: 'temporary' }),
  favorite({ agent: 'research-agent', agent_kind: 'template', model: 'claude-opus-5.5', reasoning_effort: 'xhigh' }),
  favorite({ label: 'Review on Claude', model: 'claude-sonnet-5.5' }),
]
const favsParam = params.get('favs')
let favorites: SessionFavorite[] = favsParam === '0'
  ? []
  : favsParam === 'max'
    ? Array.from({ length: SESSION_FAVORITES_MAX }, (_, i) => favorite({ ...SAMPLE[i % SAMPLE.length], label: `Favorite ${i + 1}` }))
    : SAMPLE
// &noeffort=1: the list opens on a favorite saved with a level on a model that
// takes none, so its form shows the hint and a disabled Save.
if (params.get('noeffort') === '1') {
  favorites = [favorite({ label: 'Open model, high', model: 'qwen3-coder', reasoning_effort: 'high' }), ...favorites]
}
// &project=1: the list opens on a favorite saved from a chat on an agent
// template only its project declares, so it names that project's folder.
if (params.get('project') === '1') {
  favorites = [favorite({ agent: 'repo-reviewer', agent_kind: 'template', model: 'claude-sonnet-5.5', project: '/home/dev/payments-service' }), ...favorites]
}
// &clash=1: the list opens on two favorites whose projects share a folder name,
// so each names its whole path instead of the folder.
if (params.get('clash') === '1') {
  const reviewer = { agent: 'repo-reviewer', agent_kind: 'template' as const, model: 'claude-sonnet-5.5' }
  favorites = [favorite({ ...reviewer, project: '/home/dev/client-a/service' }), favorite({ ...reviewer, project: '/home/dev/client-b/service' }), ...favorites]
}
// &fail=1: the favorites read fails, so the flyout shows its notice and Retry.
const failRead = params.get('fail') === '1'
// &savefail=1: the write fails with no message of its own, so the editor shows
// its own notice.
const failSave = params.get('savefail') === '1'
// &listfail=1: the agent list and the model list both fail, so the form shows
// each picker's notice and Retry.
const failLists = params.get('listfail') === '1'

const AGENTS = [
  { name: 'kirocrew-agent', selection_kind: 'template' },
  { name: 'research-agent', selection_kind: 'template' },
  { name: 'kirocrew-bot', selection_kind: 'member' },
]
const MODELS = ['auto', 'claude-opus-5.5', 'claude-sonnet-5.5', 'claude-haiku-5.5', 'qwen3-coder'].map(model_name => ({ model_name }))
const CONFIG = { agent: { acp_backend: 'kas', model: 'auto', reasoning_effort: '' }, session: {}, dashboard: {}, knowledge: {} }

const loose = api as unknown as Record<string, unknown>
loose.dashboardConfig = async () => {
  if (failRead) throw new Error('503 Service Unavailable')
  return dashboardConfig()
}
const dashboardConfig = () => ({ verbosity: 'default', default_memory_mode: 'persistent', session_favorites: favorites })
loose.updateDashboardConfig = async (patch: { session_favorites?: SessionFavorite[] }) => {
  if (failSave) throw new Error('')
  if (patch.session_favorites) favorites = patch.session_favorites
  return {}
}
loose.kirocrewConfig = async () => CONFIG
loose.agentCatalog = async () => {
  if (failLists) throw new Error('503 Service Unavailable')
  return { agents: AGENTS, default_agent: 'kirocrew-agent', backend: 'kas' }
}
loose.kirocrewAgents = async () => ({ agents: AGENTS, default_agent: 'kirocrew-agent' })
loose.models = async () => {
  if (failLists) throw new Error('503 Service Unavailable')
  return MODELS
}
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
  { key: 'k-2', title: 'Flaky test triage', messages: 31, running: false, agent: 'research-agent', agent_kind: 'template', model: 'claude-opus-5.5', reasoning_effort: 'high', memory_mode: 'incognito', last_ts: at(26), last_message: 'Found it.' },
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
  // The session rows the page's ?favorite_from= link reads.
  useEffect(() => {
    store.dispatch(sseConnected())
    store.dispatch(sseSlots(ROWS))
  }, [])
  return (
    <div className="bg-bg text-text" style={{ minHeight: '100vh', padding: 16 }} data-capture-ready="">
      <ChatPanel basePath="/settings" />
    </div>
  )
}

/** The Favorites page's own param: `&from=` is the link Save as favorite
 *  follows, which opens the form filled from that session. */
function settingsQuery(): string {
  const from = params.get('from')
  return from ? `?${FAVORITE_FROM_PARAM}=${encodeURIComponent(from)}` : ''
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
await initI18n()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <UIModeProvider>
          <MemoryRouter initialEntries={[scene === 'settings' ? `/settings/chat/favorite-sessions${settingsQuery()}` : '/']}>
            {scene === 'settings' ? <Settings /> : <Sidebar />}
          </MemoryRouter>
        </UIModeProvider>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
