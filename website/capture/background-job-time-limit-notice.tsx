/**
 * Evidence: the chat row a person reads when Kiro Crew stops a background job at
 * its 2-hour limit, and the row that follows when the engine refuses that stop.
 *
 * Mounts the REAL ChatMessageList with the REAL main-transcript registry
 * (`createTranscriptRenderers`). The notice rows are the gateway's wire rows
 * (`dashboard/background_tasks._notice`: role `notice`, `msg msg-warn`, kind
 * `background_tasks`) with the gateway's own English text; the reply after the
 * stop quotes a real 2-hour stop's wake turn.
 *
 * Scenes:
 *   stopped   [user, assistant, time-limit notice, the wake turn's reply]
 *   refused   [user, assistant, time-limit notice, could-not-stop notice]
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import ChatMessageList from '../src/app-sdk/ChatMessageList'
import { createTranscriptRenderers } from '../src/pages/chat/transcriptRenderers'
import type { ChatMessage } from '../src/types'
import '../src/index.css'

const theme = new URLSearchParams(location.search).get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
const SLOT = 'main'

let seq = 0
const msg = (role: string, content: string, over: Partial<ChatMessage> = {}): ChatMessage => ({
  role,
  content,
  cls: '',
  ts: `2026-12-27T12:00:${String(seq++).padStart(2, '0')}.000Z`,
  ...over,
})
const notice = (content: string) =>
  msg('notice', content, { cls: 'msg msg-warn', meta: { kind: 'background_tasks' } } as Partial<ChatMessage>)

const JOB = 'nightly export'
const STOPPED = `⚠ Kiro Crew is stopping the background job "${JOB}" in this chat: it ran for 2 hours, the most a background job may run. Ask the agent to start it again if you still need it.`
const REFUSED = `⚠ Kiro Crew could not stop the background job "${JOB}" in this chat; it keeps running. Ask the agent to stop it, or stop the command yourself.`
const ASK = 'Run the nightly export in the background and tell me when it is done.'
const STARTED = 'I started the nightly export as a background job. I will tell you when it ends.'
// Quoted from the wake turn of a real 2-hour stop (the PR's real-machine run).
const WOKEN = 'The stop reason says "user", but I did not stop it. Kiro stops any job at 2 hours.'

const SCENES: Array<{ id: string; label: string; messages: ChatMessage[] }> = [
  { id: 'stopped', label: 'Stopped at 2 hours', messages: [msg('user', ASK), msg('assistant', STARTED), notice(STOPPED), msg('assistant', WOKEN)] },
  { id: 'refused', label: 'The engine refused the stop', messages: [msg('user', ASK), msg('assistant', STARTED), notice(STOPPED), notice(REFUSED)] },
]

initI18n('en')
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const noop = () => {}

function TimeLimitScenes() {
  const renderers = createTranscriptRenderers({
    slot: SLOT,
    toolDisclosure: {},
    appInPanel: false,
    onOpenApp: noop,
    onFileOpen: noop,
    onFolderOpen: noop,
    onOpenSubagentPanel: noop,
    onToolDisclosureChange: noop,
  })
  return (
    <div data-capture-root className="bg-bg text-text" style={{ width: 760, ['--mc-content-width' as string]: '680px' }}>
      {SCENES.map(({ id, label, messages }) => (
        <section key={id} data-scene={id} className="py-2">
          <div className="text-xs text-muted px-4 pt-2">{label}</div>
          <ChatMessageList renderers={renderers} messages={messages} contentWidth="680px" running={false} />
        </section>
      ))}
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TimeLimitScenes />
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
