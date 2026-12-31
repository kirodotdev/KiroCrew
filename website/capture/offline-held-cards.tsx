/**
 * Isolated capture entry for the cards an offline remote crew pane holds: a tool
 * approval, a question and an elicitation, each dimmed with "Answer when back
 * online" under it (OfflineInert).
 *
 * Mounts the REAL ApprovalCard, QuestionCard and ElicitationCard against the
 * real stylesheet, theme tokens and i18n catalog. The page must run in a frame
 * (the capture script loads it in one), since only an embedded pane reads
 * offline; the store's socket is opened and dropped so the pane reads offline.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseConnected, sseDisconnected } from '../src/store/dashboardSlice'
import ApprovalCard from '../src/components/ApprovalCard'
import QuestionCard from '../src/components/QuestionCard'
import ElicitationCard from '../src/pages/chat/ElicitationCard'
import type { ChatMessage } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.setAttribute('data-reads-offline', '')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n('en')
store.dispatch(sseConnected())
store.dispatch(sseDisconnected())

const elicitation = {
  role: 'assistant', content: '', ts: '2026-12-22T01:00:00Z',
  meta: {
    kind: 'elicitation', mode: 'form', server: 'weather', message: 'Which city should the forecast use?',
    request_id: 'e1', mid: 'm-e1',
    fields: [
      { name: 'city', kind: 'string', required: true, title: 'City' },
      { name: 'units', kind: 'enum', required: false, title: 'Units', options: [{ value: 'c', label: 'Celsius' }, { value: 'f', label: 'Fahrenheit' }], default: 'c' },
    ],
  },
} as unknown as ChatMessage

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root style={{ width: 'min(600px, 100%)', boxSizing: 'border-box', margin: '0 auto', background: 'var(--bg)', padding: 16, display: 'flex', flexDirection: 'column', gap: 18 }}>
          <ApprovalCard
            title="Run shell command"
            toolInput="npm run build && npm test -- --run src/components"
            showButtons
            onApprove={() => Promise.resolve()}
          />
          <QuestionCard
            askId="ask-1"
            questions={[{ question: 'Which cloud family should the summary start with?', header: 'Order', options: [{ label: 'High clouds' }, { label: 'Middle clouds' }, { label: 'Low clouds' }] }]}
            onSubmit={() => {}}
            onDismiss={() => {}}
          />
          <ElicitationCard message={elicitation} slot="s1" />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
