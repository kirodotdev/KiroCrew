/**
 * Capture page for #57182: a worker's approval card raised in a background job's wake
 * turn that the chat's Trust did not answer, as the conductor chat shows it (full and
 * compact), above the worker's own chat card. The components are real; only the slot
 * rows, the worker list and the permission row are fixtures. `?reason=` picks the hold.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { api } from '../src/api/client'
import ChatInput from '../src/components/ChatInput'
import CrewApprovalCards from '../src/components/crew/CrewApprovalCards'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { setActiveSlot, sseChatMessage } from '../src/store/chatSlice'
import { sseSlots } from '../src/store/dashboardSlice'
import '../src/index.css'

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'kiro-light' : 'kiro-dark')
const COMMAND = 'npm run build'
const REASON = params.get('reason') ?? 'wake_shared_crew'
Object.assign(api, { crewWorkers: async () => ({ root: 'root', workers: [{ key: 'w1', summary: 'Fix the build', group: 'approval' }] }) })
store.dispatch(sseSlots([
  { key: 'root', title: 'Release', messages: 3, crew_mode_root: true },
  {
    key: 'w1', title: 'Build fixer', messages: 2, crew_root: 'root', pending_approval: true,
    pending_approval_info: { origin: 'native', tool: 'Shell', tool_kind: 'execute', tool_input: COMMAND, request_id: 'r1', request_mid: 'm1', trust_grantable: '1', mode_set_aside: REASON },
  },
] as never))
store.dispatch(setActiveSlot('w1'))
store.dispatch(sseChatMessage({
  slot: 'w1', role: 'permission', content: `Running: ${COMMAND}`,
  meta: { approval_id: 'r1', request_id: 'r1', mid: 'm1', tool_input: JSON.stringify({ command: COMMAND }), is_shell: '1', full_command: COMMAND, trust_command_grantable: '1', trust_grantable: '1', mode_set_aside: REASON },
}))

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <div className="flex flex-col gap-6 p-4 max-w-[760px] min-h-screen bg-bg text-text" data-capture-root>
          <CrewApprovalCards root="root" />
          <CrewApprovalCards root="root" compact />
          <ChatInput value="" onChange={() => {}} onSend={() => {}} connected approvalMode="trust" />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
