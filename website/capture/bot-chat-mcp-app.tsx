/**
 * Capture page for an MCP App in a Bot's own chat: the real filter, list and
 * renderers over a turn that called an app's tool. The app is drawn where its
 * call sits, with no tool row. `?state=panel` draws the side-panel control and
 * `?state=gone` the notice of an app whose data is gone. `?state=follow` puts the
 * chat in its scroller, at its end, with a stand-in for the Bot card over its top.
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseMcpAppRender } from '../src/store/chatSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import ChatMessageList from '../src/app-sdk/ChatMessageList'
import { crewmateLiveCardRenderers, filterCrewmateChatWithLiveCards } from '../src/components/chat/crewmateLiveCards'
import { createTranscriptRenderers } from '../src/pages/chat/transcriptRenderers'
import type { ChatMessage } from '../src/types'
import '../src/index.css'

const SLOT = 'member-radar'
const BOT = { name: 'radar', label: 'Radar' }
document.documentElement.setAttribute('data-theme', 'kiro-dark')

// SVG attributes only: the app's CSP blocks a stylesheet.
const APP_HTML = '<!doctype html><title>board</title><svg xmlns="http://www.w3.org/2000/svg" width="100%" height="220" viewBox="0 0 640 220">'
  + '<rect width="640" height="220" fill="#ffffff"/><rect x="40" y="60" width="240" height="100" rx="12" fill="#dbeafe"/>'
  + '<rect x="360" y="60" width="240" height="100" rx="12" fill="#dcfce7"/>'
  + '<text x="160" y="118" font-family="sans-serif" font-size="24" text-anchor="middle">Plan</text>'
  + '<text x="480" y="118" font-family="sans-serif" font-size="24" text-anchor="middle">Done</text></svg>'

const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.includes('/api/sandbox-doc')) {
    const { html } = JSON.parse(String(init?.body)) as { html: string }
    return Promise.resolve(Response.json({ url: URL.createObjectURL(new Blob([html], { type: 'text/html' })) }))
  }
  if (url.includes('/api/')) return Promise.resolve(Response.json({}))
  return realFetch(input, init)
}) as typeof globalThis.fetch

const row = (role: string, content: string, s: number, meta: Record<string, unknown> = {}): ChatMessage =>
  ({ role, content, cls: '', ts: `2026-10-05T07:40:0${s}Z`, meta })
const ROWS = [
  row('user', 'Show me the release board', 0),
  row('tool', '🔧 show_board', 1, { tool_call_id: 'tc_app', mcp_app: true, mcp_app_lead: true, mcp_server: 'boards' }),
  row('assistant', 'Here is the board. Press a card to move it.', 2),
]
const STATE = new URLSearchParams(location.search).get('state')
if (STATE !== 'gone') store.dispatch(sseMcpAppRender({
  session_key: SLOT, tool_call_id: 'tc_app', server: 'boards', tool: 'show_board', html: APP_HTML, spool_id: '0'.repeat(32),
} as unknown as Parameters<typeof sseMcpAppRender>[0]))

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>
        <MemoryRouter>
          <div className={`bg-bg text-text ${STATE === 'follow' ? 'relative flex flex-col h-screen' : ''}`} data-capture-root>
            {STATE === 'follow' && <div className="absolute top-2 left-1/2 -translate-x-1/2 z-20 h-[93px] px-6 flex items-center rounded-xl border border-border bg-card">{BOT.label}</div>}
            <ChatMessageList
              transcript={STATE === 'follow' ? { sessionId: 'capture:bot-chat-mcp-app', scrollerStyle: { paddingTop: 121, paddingBottom: 136, minHeight: 0 } } : undefined}
              messages={filterCrewmateChatWithLiveCards(ROWS)}
              running={false}
              renderers={[...crewmateLiveCardRenderers(SLOT, false, { appInPanel: STATE === 'panel', onOpenApp: () => {} }), ...createTranscriptRenderers({ slot: SLOT, crewmate: BOT, crewmateTranscript: () => ROWS })]}
            />
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
