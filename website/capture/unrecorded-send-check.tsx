/**
 * Isolated capture entry for a chat send the gateway never recorded (#53865).
 *
 * Mounts the REAL ChatPage with a preloaded store and a short fixture transcript; the capture
 * script (scripts/capture-unrecorded-send-check.mjs) answers every /api/ call from fixtures and
 * holds `POST /api/chat` unanswered, so the client's own 10 s deadline makes the send
 * `response-late`. The chat's rows it serves never hold the send, which is the case the issue
 * describes. Animations are off so the frames are stable.
 *
 * Theme via query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { initI18n } from '../src/i18n'
import chatReducer from '../src/store/chatSlice'
import dashboardReducer from '../src/store/dashboardSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store as appStore, type RootState } from '../src/store'
import ChatPage from '../src/pages/ChatPage'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
// ThemeProvider reads its own preference store on mount; the attribute covers the first paint.
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme)

const style = document.createElement('style')
style.textContent = '*, *::before, *::after { animation: none !important; transition: none !important; scroll-behavior: auto !important; }'
document.head.appendChild(style)

/** Must match the script's answer for the chat's rows: the mount refetch replaces these. */
const messages = [
  { role: 'user', content: 'Which checks failed on the release branch?', cls: '', ts: '2026-12-15T16:03:41Z' },
  { role: 'assistant', content: 'Two checks failed: the Windows unit job and the i18n gate.', cls: '', ts: '2026-12-15T16:12:30Z' },
]

const store = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
  preloadedState: {
    dashboard: {
      status: null,
      slots: [{ key: 'slot-a', title: 'Release prep', messages: messages.length, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
      slotsLoaded: true, connected: true,
      unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: 'slot-a', messages,
      slotRunning: false, slotStopping: false, slotState: 'idle',
      history: [], historyHasMore: false, pendingInput: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
      slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
      historyOffset: 0, _wsChunkedDuringFetch: false,
      slotMessages: {}, slotLoading: false,
    } as unknown as RootState['chat'],
    notifications: { items: [] } as unknown as RootState['notifications'],
  },
})

// The receipt handlers read the app's singleton store while the page renders from this one; in
// the running app they are the same store, so the singleton reads this one too (as the vitest
// page tests do).
Object.assign(appStore, { getState: store.getState, dispatch: store.dispatch, subscribe: store.subscribe })

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <div data-capture-root style={{ height: '100vh', display: 'flex', flexDirection: 'column' }}>
            <ChatPage />
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
