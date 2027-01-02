/**
 * Isolated capture entry for Settings → Agent Harness (PR #13888).
 *
 * WHY ISOLATED: reaching /settings/agent through the full SPA needs a live
 * gateway plus a dashboard credential. This mounts the REAL SettingsPage (rail,
 * tab and the real AgentBackendTab) against the real stylesheet and theme
 * tokens; every /api/ call is answered by the capture script's route
 * interception (scripts/capture-13888-agent-harness.mjs), so no gateway is used.
 *
 * Query string: ?theme=dark|light&path=/settings/agent&lang=en|zh-CN|...&missing=goose
 * &recheck=unread (with missing=goose) presses Check again, which cannot read the PATH Windows saved.
 * &missing=opencode-version opens an installed OpenCode whose release the gateway cannot read;
 * with path=/welcome on first-run setup's "Bring your harness", else in Settings.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

import type { KiroPrerequisiteStatus } from '../src/api/client/onboarding'
import FirstRunHarnessSetup from '../src/components/FirstRunHarnessSetup'
import SettingsPage from '../src/pages/SettingsPage'
import DeveloperPage from '../src/pages/DeveloperPage'
import OverviewPage from '../src/pages/OverviewPage'
import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'
import { store } from '../src/store'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const path = params.get('path') || '/settings/agent'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.setAttribute('data-mode', theme === 'light' ? 'light' : 'dark')

// ?missing=goose needs no capture script: a Linux host with neither goose nor bzip2.
// Nor does ?missing=opencode-version.
const missing = params.get('missing')
if (missing === 'goose' || missing === 'opencode-version') {
  const row = (id: string, over: object = {}) => ({
    id, policy_id: id, selectable: true, independent_setup: id !== 'kas', installed: 'installed',
    missing_components: [], install_command: '', restart_required: false, capabilities: [], details: [],
    security_notes: [], operator_notes: [], tool_approval: 'agent_spec', offered_by_build: true, ...over,
  })
  const unread = params.get('recheck') === 'unread'
  const goose = row('goose', {
    installed: 'missing', missing_components: ['goose'], ...(!unread && { install_tool_missing: 'bzip2',
      install_command: 'curl -fsSL https://raw.githubusercontent.com/block/goose/main/download_cli.sh | GOOSE_VERSION=1.63.0 bash' }),
  })
  const shown = missing === 'goose' ? goose : row('opencode', { required_version: '1.x' })
  const bodies: Record<string, unknown> = {
    '/api/config/kirocrew': { agents: {}, agent: { acp_backend: shown.id }, session: { pool_size: 0, pool_agent: '', pool_ttl_secs: 0 } },
    '/api/config/schema': { entries: [{ path: 'agent.acp_backend', type: 'enum', enumValues: ['kas', 'claude', shown.id] }] },
    '/api/acp-backends': { backends: [row('kas'), row('claude'), shown] },
    '/api/acp-backends/recheck': { backend: shown },
  }
  const realFetch = window.fetch.bind(window)
  window.fetch = async (input, init) => {
    const { pathname } = new URL(input instanceof Request ? input.url : String(input), location.href)
    if (unread && pathname.endsWith('/recheck')) return Response.json({ code: 'saved_path_read_failed' }, { status: 503 })
    return pathname.startsWith('/api/') ? Response.json(bodies[pathname] ?? {}) : realFetch(input, init)
  }
  const welcome = path === '/welcome', opencode = missing === 'opencode-version'
  const press = new MutationObserver(() => {
    const label = i18nT(welcome ? 'components.firstRunHarnessSetup.bring_your_harness' : 'components.kiroPrerequisiteGate.check_again')
    // OpenCode's row in Settings is closed at first.
    const button = opencode && !welcome ? document.querySelector<HTMLButtonElement>('[data-testid="harness-setup-opencode"] > button')
      : [...document.querySelectorAll('button')].find(b => b.textContent === label && !b.disabled)
    if (button) { press.disconnect(); button.click() }
  })
  if (unread || opencode) press.observe(document.body, { childList: true, subtree: true, attributes: true })
}

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

initI18n(params.get('lang') || 'en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <div className="h-screen bg-bg text-text" data-capture-root>
          <Routes>
            <Route path="/settings/*" element={<SettingsPage />} />
            <Route path="/developer" element={<DeveloperPage />} />
            <Route path="/overview" element={<OverviewPage />} />
            {/* Only with the stubbed fetch above: Continue saves the default harness, which must never reach a live gateway. */}
            {missing === 'opencode-version' && <Route path="/welcome" element={<FirstRunHarnessSetup status={{ sandbox_backend_available: true } as KiroPrerequisiteStatus} onDone={() => {}} />} />}
          </Routes>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
