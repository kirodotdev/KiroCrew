/**
 * Evidence harness for a Bot's WeCom connection (WeCom v2, #51563).
 *
 * WHY ISOLATED: the WeCom rows show only on a gateway with the WeCom v2 and MCP
 * events previews on, and "same bot as the built-in" and "taken over" only after a
 * real clash or takeover. Here the real BotChannelsSection renders with both
 * previews on; the capture script stubs `/api/members/momo/channels` per scene.
 *
 *   ?theme=dark|light   ?wecom=off: the WeCom v2 preview off (the Bots page's own row)
 *   ?slack=on: the Slack v2 preview on, so the group shows with WeCom v2 off
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import BotChannelsSection from '../src/pages/members/BotChannelsSection'
import { PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, PREVIEW_WECOM_V2, setPreviewFlag } from '../src/utils/previewFlags'
import '../src/index.css'

initI18n('en')
const params = new URLSearchParams(location.search)
setPreviewFlag(PREVIEW_MCP_EVENTS, true)
setPreviewFlag(PREVIEW_WECOM_V2, params.get('wecom') !== 'off')
setPreviewFlag(PREVIEW_SLACK_V2, params.get('slack') === 'on')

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
