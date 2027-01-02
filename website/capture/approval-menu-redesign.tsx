/**
 * Isolated capture entry for the chat's approval-mode menu: mounts the REAL
 * ApprovalModePicker against the real stylesheet, theme tokens and i18n
 * catalog, as the machine owner, with Approve for me offered. The driver
 * answers /api/** (owner read, dashboard config) and opens the menu by
 * clicking the real trigger.
 *
 *   ?theme=dark|light   ?yolo=1 (YOLO offered per chat)
 *   ?teammate=session|bot (the slot row says whether a Shared Crew teammate holds
 *   the controls here; the driver answers /api/auth/me as that teammate)
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import ApprovalModePicker from '../src/components/ApprovalModePicker'
import { queryClient } from '../src/api/queryClient'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseSlots, sseStatus } from '../src/store/dashboardSlice'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
// ?yolo=1: YOLO is set per chat, so the menu offers this chat's own YOLO row.
if (params.get('yolo') === '1') store.dispatch(sseStatus({ yolo_scope: 'chat' } as never))
const teammate = params.get('teammate')
if (teammate) store.dispatch(sseSlots([{ key: 'capture-slot', teammate_session: teammate === 'session', ...(teammate === 'bot' ? { mode: 'member' } : {}) }] as never))
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div className="flex h-screen items-end bg-bg text-text p-4" data-capture-root>
          <ApprovalModePicker mode="normal" slotKey="capture-slot" approveForMe={false} />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
