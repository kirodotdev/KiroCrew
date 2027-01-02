/**
 * Evidence: background tasks whose names the gateway cut to one line of 200
 * characters, in the side panel's Background tasks view and in the Background
 * tasks bar above the composer.
 *
 * Mounts the REAL BackgroundTasksPanel and ActivityDock over a store that holds
 * the chat's tool rows: the env-var task's call as a saved transcript row, the
 * loop's as a live tool-log entry, and a short command whose name is the whole
 * command. The list is the gateway's wire shape, read through the app's parser.
 * The page answers every `/api/` request itself, so it never reaches a gateway.
 *
 *   ?theme=dark|light
 *   ?scene=move&lang=en|ja  the notice after the move-to-background shortcut moved
 *     one of three running commands: one the engine refused, one waits for approval
 *   ?scene=move-partial  the same, with both others refused and none waiting
 */
import { useEffect } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { configureStore } from '@reduxjs/toolkit'

import { initI18n } from '../src/i18n/all'
import { ThemeProvider } from '../src/hooks/useTheme'
import { useAppSelector } from '../src/store'
import AgentSwitchNoticeBanner from '../src/components/AgentSwitchNoticeBanner'
import { requestMoveToBackground } from '../src/lib/moveToBackgroundShortcut'
import { useMoveToBackgroundShortcut } from '../src/pages/chat/backgroundTasks/moveAllToBackground'
import chatReducer, { setActiveSlot } from '../src/store/chatSlice'
import dashboardReducer from '../src/store/dashboardSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import ActivityDock from '../src/pages/chat/backgroundTasks/ActivityDock'
import BackgroundTasksPanel from '../src/pages/chat/backgroundTasks/BackgroundTasksPanel'
import { backgroundTasksKey, parseBackgroundTaskList } from '../src/pages/chat/backgroundTasks/backgroundTasksData'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = params.get('scene')
const moveScene = scene === 'move' || scene === 'move-partial'
localStorage.setItem('mc-theme', theme)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.setAttribute('data-mode', theme)
const SLOT = 'main'

const ENV_CMD = [
  'export PATH=$HOME/.local/bin/shim:$HOME/.local/share/fnm/node-versions/v24.24.0/installation/bin:$PATH',
  'export NODE_OPTIONS=--max-old-space-size=8192',
  'export npm_config_cache=$HOME/.cache/npm',
  'export GH_PAGER=cat',
  'gh pr checks 1234 --watch --interval 60',
].join(' && ')
const LOOP_CMD = 'cd /srv/build/worktrees/release-candidate-integration-merge/packages/dashboard-website/test/end-to-end/playwright/specs/background-tasks/nightly; for i in $(seq 1 30); do npx playwright test --grep @smoke --retries 0 && break; sleep 60; done'

const now = Date.now()
const ago = (ms: number) => new Date(now - ms).toISOString()
const task = (over: Record<string, unknown>) => ({
  slot: SLOT, backend: 'kas', kind: 'shell', status: 'running', stop_reason: null, ended_at: null,
  duration_ms: null, exit_code: null, can_cancel: true, can_read_output: true, updated_at: '', ...over,
})
// The gateway sends a task's name as one line cut at 200 characters.
const LIST = {
  slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, wake_paused_until: null,
  tasks: [
    task({ id: 'toolu_env', tool_call_id: 'toolu_env', description: ENV_CMD.slice(0, 200), started_at: ago(23 * 60_000 + 4_000) }),
    task({ id: 'toolu_loop', tool_call_id: 'toolu_loop', description: LOOP_CMD.slice(0, 200), status: 'completed', started_at: ago(9 * 60_000), ended_at: ago(5 * 60_000), duration_ms: 4 * 60_000 + 12_000, exit_code: 0, can_cancel: false }),
    task({ id: 'toolu_build', tool_call_id: 'toolu_build', description: 'npm run build', status: 'completed', started_at: ago(4 * 60_000), ended_at: ago(3 * 60_000), duration_ms: 48_000, exit_code: 0, can_cancel: false }),
  ],
}
const json = (body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.href).pathname
  if (path === `/api/chat/slots/${encodeURIComponent(SLOT)}/background-tasks`) return json(LIST)
  if (path.endsWith('/background-tasks/move')) return json({ outcome: String(init?.body).includes('run_moves') ? 'moved' : 'not_movable' })
  if (path === '/api/themes') return json({ themes: [] })
  if (path.startsWith('/api/')) return json({})
  return realFetch(input, init)
}) as typeof globalThis.fetch

const input = (command: string) => JSON.stringify({ command }, null, 2)
const row = (id: string, command: string) => ({ role: 'tool', content: 'Tool: execute_bash', cls: '', meta: { tool_call_id: id, input: input(command) } })

const running = (id: string) => ({ type: 'tool', text: 'execute_bash', tool_call_id: id, is_shell: true, input: input('npm test') })
const chat = {
  ...chatReducer(undefined, setActiveSlot(SLOT)),
  messages: moveScene
    ? scene === 'move' ? [{ role: 'permission', content: 'Allow?', cls: '', meta: { tool_call_id: 'run_waits' } }] : []
    : [row('toolu_env', ENV_CMD), row('toolu_build', 'npm run build')],
  toolLog: moveScene
    ? ['run_moves', 'run_refused', 'run_waits'].map(running)
    : [{ type: 'tool', text: 'execute_bash', tool_call_id: 'toolu_loop', input: input(LOOP_CMD) }],
}
const store = configureStore({
  reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer },
  preloadedState: { chat } as never,
})
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
client.setQueryData(backgroundTasksKey(SLOT), parseBackgroundTaskList(LIST, SLOT))
initI18n(params.get('lang') || 'en')

/** Presses the shortcut once on load and shows the shell banner's answer. */
function MoveScene() {
  useMoveToBackgroundShortcut(SLOT)
  const notice = useAppSelector(s => s.chat.agentSwitchNotice)
  useEffect(() => { requestMoveToBackground(false) }, [])
  return (
    <div data-scene="move" className="bg-bg text-text" style={{ height: 240 }}>
      {notice && <AgentSwitchNoticeBanner notice={notice} />}
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={client}>
      {moveScene ? <ThemeProvider><MemoryRouter><MoveScene /></MemoryRouter></ThemeProvider> : (
      <div data-capture-root className="bg-bg text-text p-4 flex gap-6 items-start">
        <section data-scene="panel" className="relative shrink-0 rounded-lg border border-border bg-bg-elevated" style={{ width: 420, height: 860 }}>
          <BackgroundTasksPanel slot={SLOT} />
        </section>
        {/* The bar's change is its rows' native hover title, which no screenshot holds: the script reads it. */}
        <section data-scene="dock" style={{ width: 760 }}>
          <ActivityDock slot={SLOT} showSubagents={false} showTasks />
        </section>
      </div>
      )}
    </QueryClientProvider>
  </Provider>,
)
