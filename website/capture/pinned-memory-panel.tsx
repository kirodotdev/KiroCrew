/**
 * Isolated capture entry for the side panel's Pinned memory item.
 *
 * Mounts the REAL ChatPage with a preloaded store. The transcript holds the
 * chat lines a pin writes (`card` rows of surface `pinned`); the capture script
 * answers the slot read with the same rows and `GET .../pinned-memory` with the
 * chat's pins, so pressing a line opens the real side panel at the real item.
 *
 * Query string: ?theme=dark|light&scene=one|many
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
import type { RootState } from '../src/store'
import ChatPage from '../src/pages/ChatPage'
import { pinnedMemoryCaptureMessages } from './pinned-memory-panel.fixture.mjs'
import { openPanelView } from '../src/hooks/usePanelTabs'
import { openActivityPanel } from '../src/store/chatSlice'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = params.get('scene') === 'many' ? 'many' : 'one'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme)

const style = document.createElement('style')
style.textContent = '*, *::before, *::after { animation: none !important; transition: none !important; scroll-behavior: auto !important; }'
document.head.appendChild(style)

const messages = pinnedMemoryCaptureMessages(scene)

const store = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
  preloadedState: {
    dashboard: {
      status: null,
      slots: [{ key: 'slot-a', title: 'Release checklist', messages: messages.length, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
      slotsLoaded: true,
      unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: 'slot-a', messages,
      slotRunning: false, slotStopping: false, slotState: 'idle',
      history: [], historyHasMore: false, pendingInput: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
      slotHasMore: false, slotOldestIndex: 0, loadingOlder: false, slotCursorKey: null,
      slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
      historyOffset: 0, _wsChunkedDuringFetch: false,
      slotMessages: {}, slotLoading: false,
    } as unknown as RootState['chat'],
    notifications: { items: [] } as unknown as RootState['notifications'],
  },
})

// The + menu's way in, for the failed-read frame, where no chat line opens the item.
;(window as unknown as { __openPinnedMemory: () => void }).__openPinnedMemory = () => {
  openPanelView('slot-a', 'pinned-memory')
  store.dispatch(openActivityPanel())
}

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
