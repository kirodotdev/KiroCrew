/**
 * Capture entry: a new chat's start screen with the `first_run_cards` preview
 * on. Mounts the REAL WelcomeView; Crew serves no suggestions, so the three
 * first-run cards show. Every `/api/*` read is answered locally.
 *
 * - ?scene=more   "Show more ideas" pressed: three more cards below.
 * - ?scene=phone  the same page in a 390px-wide frame.
 * - ?scene=offline  the gateway is disconnected: the cards are off.
 * - ?scene=failed  the suggestions request fails: three cards under the error line.
 * - ?scene=crew    Crew serves three suggestions, and "Show more ideas" is pressed.
 * - ?scene=try     Explore is on: Try today takes the third place, and "Show more ideas" is pressed.
 * - ?scene=settings the preview's own row in Settings > Developer > Feature Previews.
 * - ?scene=discover  the page guide on the REAL DiscoverPage, with three apps.
 * - ?scene=page  the whole chat page (the REAL ChatPage): sidebar, start screen and message box.
 * - ?scene=schedule  the page guide on the REAL SchedulePage, without jobs.
 * - ?scene=german  the whole chat page with German chosen, while Crew's answer is still the set written for English.
 * ?setup=unsaved  with `page`: the notice that the end of first run was not saved.
 * ?suggestions=en|de  with `page` or `german`: Crew serves a stand-in set written for that language (`en` also chooses English).
 * ?github=on  the GitHub CLI is signed in: the code card's other text.
 * ?gateway=away  with `discover` or `schedule`: the gateway is disconnected.
 * ?theme=dark|light
 */
import { configureStore } from '@reduxjs/toolkit'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { LanguageContext, type LanguageContextValue } from '../src/i18n/LanguageProvider'
import { store, useAppSelector, type RootState } from '../src/store'
import chatReducer from '../src/store/chatSlice'
import dashboardReducer, { sseConnected, sseDisconnected } from '../src/store/dashboardSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import { api } from '../src/api/client'
import AgentSwitchNoticeBanner from '../src/components/AgentSwitchNoticeBanner'
import WelcomeView from '../src/components/WelcomeView'
import SchedulePage from '../src/pages/SchedulePage'
import DiscoverPage from '../src/pages/apps/DiscoverPage'
import { FeaturePreviewsSection } from '../src/pages/settings/FeaturePreviewsSection'
import { useFirstRunChapters } from '../src/shell/boot/firstRun'
import { i18nT } from '../src/i18n/t'
import { PREVIEW_EXPLORE, PREVIEW_FIRST_RUN_CARDS } from '../src/utils/previewFlags'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
localStorage.setItem('mc-color-theme', 'kiro')
localStorage.setItem(PREVIEW_FIRST_RUN_CARDS, '1')
if (params.get('scene') === 'try') {
  // Explore reads as on in this document alone: nothing is stored, so no other scene sees it.
  const stored = Storage.prototype.getItem
  Storage.prototype.getItem = function (this: Storage, key: string) { return key === PREVIEW_EXPLORE ? '1' : stored.call(this, key) }
}
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const german = params.get('scene') === 'german'
// The German scene is the whole page; every line below reads it as `page`.
const scene = german ? 'page' : params.get('scene')
// The language Crew's stand-in set is written for; the German scene starts with the old, English one.
const writtenFor = params.get('suggestions') ?? (german ? 'en' : null)
// The scene's own choice of language ('' is Auto), stated to the page below; the stored choice is neither read for it nor written.
const choice = german ? 'de' : writtenFor ? 'en' : ''
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.href).pathname
  if (path.startsWith('/api/')) {
    if (scene === 'schedule') return Promise.resolve(Response.json(path.endsWith('folders') ? [] : { jobs: [], agents: [], owner_ok: true }))
    // The chat page types some answers as a bare list; the other scenes read none of them.
    const list = scene === 'page' && /commands|skills|agents$|sessions|files|history|models|artifacts|folders|slots$|tags$|pins$|tag-columns$/.test(path)
    const body = scene === 'page' && /^\/api\/chat\/slots\/[^/]+$/.test(path) ? JSON.stringify({ key: 'capture', title: 'New chat', running: false, has_more: false, total: 0, messages: [] }) : list ? '[]' : '{}'
    return Promise.resolve(new Response(body, { status: 200, headers: { 'content-type': 'application/json' } }))
  }
  return realFetch(input, init)
}) as typeof globalThis.fetch
Object.assign(api, { suggestions: async () => {
  if (scene === 'failed') throw new Error('capture: suggestions down')
  // Never answered: the cards are drawn after their second, with Explore's answer there.
  if (scene === 'try') return new Promise(() => {})
  const suggestions = writtenFor === 'de'
    ? ['Meine offenen Pull Requests prüfen', 'Das Release dieser Woche planen', 'Instabile Tests in meinem Repo finden']
    : scene === 'crew' || writtenFor ? ['Review my open pull requests', 'Plan this week\'s release', 'Find flaky tests in my repo'] : []
  return { suggestions, generated_at: 1, stale: false, github_signed_in: params.get('github') === 'on', ...(writtenFor ? { language: writtenFor } : {}) }
} })
// One untried feature, so the start screen has a Try today card.
if (scene === 'try') Object.assign(api, { milestones: async () => ({ enabled: true, groups: [{ id: 'features', items: [{ id: 'mate', state: 'open', done_at: null, source: null, video: null, starter: { kind: 'route', send: 'prefill' } }] }] }) })

const drawnIn =(await initI18n(choice || undefined)).language
const languageValue: LanguageContextValue = { language: choice, resolved: drawnIn, detected: drawnIn, setLanguage: () => {}, syncFailed: false, catalogFailed: false }

// The whole page: the real ChatPage on one connected, empty chat, as `chatpage-scroll-shell.tsx` preloads it.
const ChatPage = scene === 'page' ? (await import('../src/pages/ChatPage')).default : null
const pageStore = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
  preloadedState: {
    dashboard: {
      status: null, connected: true, slotsLoaded: true,
      slots: [{ key: 'capture', title: 'New chat', messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
      unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal', subagentRunning: {}, subagentDetails: {}, subagentText: {},
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: 'capture', messages: [], slotRunning: false, slotStopping: false, slotState: 'idle',
      history: [], historyHasMore: false, pendingInput: null, subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
      slotHasMore: false, slotOldestIndex: 0, loadingOlder: false, slotCursorKey: null,
      slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
      historyOffset: 0, _wsChunkedDuringFetch: false, slotMessages: {}, slotLoading: false,
    } as unknown as RootState['chat'],
    notifications: { items: [] } as unknown as RootState['notifications'],
  },
})

if (scene === 'discover') {
  const apps = [
    { name: 'research-lab', displayName: 'Research Lab', description: 'Research a topic in depth and get a report.', tags: ['research'] },
    { name: 'task-queue', displayName: 'Task Queue', description: 'Queue tasks and let Crew work through them.', tags: ['productivity'] },
    { name: 'team-notes', displayName: 'Team Notes', description: 'Keep your project notes in one place.', tags: ['writing'] },
  ].map(a => ({ ...a, version: '1.0.0', author: 'Example team', installed: false, provenance: 'official' }))
  Object.assign(api, { listApps: async () => [], listRegistry: async () => ({ apps }), listRegistries: async () => ({ pinned: [], registries: [] }) })
}
if (scene === 'discover' || scene === 'schedule') {
  // A guide closed before reads as open in this document alone: the stored answers are the dashboard's too, so they stay.
  const stored = Storage.prototype.getItem
  Storage.prototype.getItem = function (this: Storage, key: string) { return key.startsWith('kirocrew:page-intro-dismissed:') ? null : stored.call(this, key) }
  // Both guides' first button is off without the gateway.
  store.dispatch(params.get('gateway') === 'away' ? sseDisconnected() : sseConnected())
}

// The real end of first run, whose save this page refuses, and the notice it raises.
function FirstRunEnd() {
  useFirstRunChapters({ onboarded: false, importOnboarded: false, markOnboarded: () => {}, noScreens: true, themeBootReady: true })
  const notice = useAppSelector(s => s.chat.agentSwitchNotice)
  return notice && <AgentSwitchNoticeBanner notice={notice} />
}
if (params.get('setup')) Object.assign(api, { updateThemeConfig: async () => { throw new Error('capture: not saved') } })

createRoot(document.getElementById('root')!).render(
  <Provider store={ChatPage ? pageStore : store}><MemoryRouter><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ThemeProvider><LanguageContext.Provider value={languageValue}>
      {ChatPage ? (
        <div id="page" style={{ height: '100vh', display: 'flex', flexDirection: 'column' }}><ChatPage />{params.get('setup') && <FirstRunEnd />}</div>
      ) : scene === 'schedule' ? (
        <div className="h-screen flex flex-col bg-bg text-text" data-capture-root><SchedulePage /></div>
      ) : scene === 'discover' ? (
        <div className="h-screen flex flex-col bg-bg text-text" data-capture-root><DiscoverPage /></div>
      ) : scene === 'phone' ? (
        // A frame has its own viewport, so the page inside lays out at phone width.
        // Sized by style: a class named only under capture/ is not in the built CSS.
        <iframe title="phone" src={`first-run-cards.html?theme=${theme}${params.get('github') === 'on' ? '&github=on' : ''}`} style={{ width: 390, height: 760 }} className="block mx-auto border border-border" />
      ) : scene === 'settings' ? (
        // The width mirrors the Settings content column.
        <div className="bg-bg text-text" style={{ minHeight: '100vh', padding: 32 }}>
          <div style={{ maxWidth: 760 }}><FeaturePreviewsSection /></div>
        </div>
      ) : (
        <div className="h-screen bg-bg text-text flex flex-col px-4" data-capture-root>
          <WelcomeView setInput={() => {}} onSend={scene === 'offline' ? undefined : () => {}} chatKey="capture" />
        </div>
      )}
    </LanguageContext.Provider></ThemeProvider>
  </QueryClientProvider></MemoryRouter></Provider>,
)

if (scene === 'settings') {
  // The capture root is the group box that holds the preview's row.
  const label = i18nT('pages.developer.featurePreviewsTab.first_run_cards')
  const ready = () => {
    const row = [...document.querySelectorAll('[data-setting-label]')].find(r => r.getAttribute('data-setting-label') === label)
    const box = row?.closest('[data-settings-card]')
    if (box) box.setAttribute('data-capture-root', '')
    else requestAnimationFrame(ready)
  }
  ready()
}
if (scene === 'page') {
  // The page is the capture root only once it has drawn its cards.
  const ready = () => {
    const card = document.querySelector('[data-kind]')
    if (card && !card.closest('[aria-hidden]')) document.getElementById('page')?.setAttribute('data-capture-root', '')
    else requestAnimationFrame(ready)
  }
  ready()
}
if (scene === 'more' || scene === 'crew' || scene === 'try') {
  const press = () => {
    const button = document.querySelector<HTMLButtonElement>('[data-testid="show-more-ideas"]')
    // Pressed once the cards are drawn: before that the card it adds is hidden and takes no focus.
    if (button && !button.closest('[aria-hidden]')) button.click()
    else requestAnimationFrame(press)
  }
  press()
}
if (scene === 'phone') {
  // The frame is the capture root only once the page inside has drawn its cards.
  const ready = () => {
    const frame = document.querySelector('iframe')
    // While the cards wait for the suggestions they sit in an aria-hidden, invisible block.
    const card = frame?.contentDocument?.querySelector('[data-kind]')
    if (frame && card && !card.closest('[aria-hidden]')) frame.setAttribute('data-capture-root', '')
    else requestAnimationFrame(ready)
  }
  ready()
}
