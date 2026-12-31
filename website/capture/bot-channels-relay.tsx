/**
 * Evidence harness for a Bot's Slack connection over the Kiro relay (#56347).
 *
 * WHY ISOLATED: the relay form shows only on a gateway with `slack.transport:
 * relay` and the Slack v2 and MCP events previews on, and the "needs tokens"
 * row only after such an entry meets a Socket Mode gateway. Here the real
 * BotChannelsSection renders with both previews on; the capture script stubs
 * `/api/members/momo/channels` per scene with Playwright.
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import BotChannelsSection from '../src/pages/members/BotChannelsSection'
import { PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, setPreviewFlag } from '../src/utils/previewFlags'
import '../src/index.css'

initI18n('en')
setPreviewFlag(PREVIEW_MCP_EVENTS, true)
setPreviewFlag(PREVIEW_SLACK_V2, true)

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'kiro-light' : 'kiro-dark')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root className="bg-bg text-text p-4" style={{ width: 460, minHeight: '100vh' }}>
          <BotChannelsSection slug="momo" member="momo" name="Momo" />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
