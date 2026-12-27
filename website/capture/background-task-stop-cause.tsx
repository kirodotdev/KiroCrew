import { createRoot } from 'react-dom/client'
import { configureStore } from '@reduxjs/toolkit'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { initI18n } from '../src/i18n/all'
import { api } from '../src/api/client'
import BackgroundTasksPanel from '../src/pages/chat/backgroundTasks/BackgroundTasksPanel'
import chatReducer, { setActiveSlot } from '../src/store/chatSlice'
import dashboardReducer from '../src/store/dashboardSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import '../src/index.css'

const SLOT = 'capture-slot'
const theme = new URLSearchParams(location.search).get('theme') || 'kiro-dark'
const now = Date.now()
const iso = (ago: number) => new Date(now - ago).toISOString()

function task(id: string, description: string, over: Record<string, unknown>) {
  return {
    id, slot: SLOT, backend: 'kas', kind: 'shell', description, status: 'cancelled',
    started_at: iso(7_500_000), ended_at: iso(60_000), duration_ms: 7_440_000, exit_code: null,
    tool_call_id: id, can_cancel: false, can_read_output: true, updated_at: iso(60_000), ...over,
  }
}

const tasks = [
  {
    id: 'toolu_run', slot: SLOT, backend: 'kas', kind: 'shell', description: 'pytest test/ -n 8', status: 'running',
    stop_reason: null, started_at: iso(180_000), ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: 'toolu_run', can_cancel: true, can_read_output: true, updated_at: iso(1_000),
  },
  task('toolu_server', 'npm run dev -- --host 127.0.0.1', { stop_reason: 'job_time_limit' }),
  task('toolu_cron', 'cargo build --release', { stop_reason: 'run_deadline', started_at: iso(1_900_000), duration_ms: 1_800_000 }),
  task('toolu_old', 'make test', { stop_reason: 'job_cap', started_at: iso(90_000_000), ended_at: iso(90_000_000), duration_ms: 0 }),
]

api.backgroundTasks = (async () => ({
  slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, tasks, wake_paused_until: null,
})) as typeof api.backgroundTasks

const chat = chatReducer(undefined, setActiveSlot(SLOT))
const store = configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer }, preloadedState: { chat } })
const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
document.documentElement.dataset.theme = theme
await initI18n()

createRoot(document.getElementById('root')!).render(
  <Provider store={store}><QueryClientProvider client={qc}><MemoryRouter>
    <main className="bg-bg text-text min-h-screen p-8" data-capture-root>
      <p className="text-[13px] text-muted mb-4">Component render, not the live page: the chat's Background tasks panel</p>
      <section className="relative border border-border rounded-xl bg-card" style={{ maxWidth: 460, height: 680 }}>
        <BackgroundTasksPanel slot={SLOT} />
      </section>
    </main>
  </MemoryRouter></QueryClientProvider></Provider>,
)
