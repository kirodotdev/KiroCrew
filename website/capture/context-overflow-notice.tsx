/**
 * Evidence: the two notices a chat shows when it grew too big to send.
 *
 * Mounts the REAL ChatMessageList with the REAL main-transcript registry, fed
 * fabricated wire rows (English fallback text plus the `meta.notice` token the
 * gateway writes), so no gateway or agent is involved.
 *
 * Scenes:
 *   images      [user, removing-images notice, assistant answer]
 *   compacting  [user, compacting notice, assistant answer]
 *   cancelled   [user, removing-images notice, cancelled notice]
 *
 *   ?theme=dark|light  &width=<px>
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

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const width = Number(params.get('width') || 760)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

let seq = 0
const msg = (role: string, content: string, over: Partial<ChatMessage> = {}): ChatMessage => ({
  role,
  content,
  cls: '',
  ts: `2026-12-27T00:00:${String(seq++).padStart(2, '0')}.000Z`,
  ...over,
})
// Wire rows as acp_recovery._overflow_recovered and recovery_replays write them.
const notice = (text: string, token: string) => () =>
  msg('notice', text, { cls: 'msg msg-info', meta: { kind: 'transient_retry', notice: token } } as Partial<ChatMessage>)
const removingImages = notice('ℹ️ This chat got too big to send. Removing its images and continuing automatically…', 'context_overflow_removing_images')
const compacting = notice('ℹ️ This chat got too big to send. Compacting it and continuing automatically…', 'context_overflow_compacting')
const cancelled = () =>
  msg('notice', 'ℹ️ Making this chat smaller was cancelled. Nothing was run.', {
    meta: { notice: 'context_overflow_cancelled' },
  } as Partial<ChatMessage>)
const ask = () => msg('user', 'Check the 40 screenshots in shots/ and tell me which ones look broken.')

const SCENES: Array<{ id: string; messages: ChatMessage[] }> = [
  { id: 'images', messages: [ask(), removingImages(), msg('assistant', 'Screenshots 12 and 31 look broken: the footer overlaps the list.')] },
  { id: 'compacting', messages: [ask(), compacting(), msg('assistant', 'Screenshots 12 and 31 look broken: the footer overlaps the list.')] },
  { id: 'cancelled', messages: [ask(), removingImages(), cancelled()] },
]

const renderers = createTranscriptRenderers({
  slot: 'main',
  onFileOpen: () => {},
  onFolderOpen: () => {},
  onOpenSubagentPanel: () => {},
  onToolDisclosureChange: () => {},
  toolDisclosure: {},
  appInPanel: false,
  onOpenApp: () => {},
})

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n('en')
const content = `${Math.max(width - 80, 280)}px`

createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <div data-capture-root className="bg-bg text-text" style={{ width, ['--mc-content-width' as string]: content }}>
          {SCENES.map(s => (
            <section key={s.id} data-scene={s.id} className="py-2">
              <ChatMessageList messages={s.messages} running={false} contentWidth={content} renderers={renderers} />
            </section>
          ))}
        </div>
      </Provider>
    </QueryClientProvider>
  </MemoryRouter>,
)
