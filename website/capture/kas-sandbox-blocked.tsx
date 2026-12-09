/**
 * Isolated capture entry for the setup page when Kiro Agent is configured and
 * the host cannot give it its sandbox (Ubuntu's AppArmor userns limit, no Kiro
 * CLI installed): the lead card and the aside name the sandbox and its fix, and
 * Kiro CLI stays the alternative under "Use other coding agents".
 *
 * Mounts the REAL KiroPrerequisiteGate against the real stylesheet, theme tokens
 * and i18n catalog. Only the API calls are stubbed.
 *
 * Query string: ?theme=dark|light&lang=en
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import KiroPrerequisiteGate from '../src/components/KiroPrerequisiteGate'
import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const lang = params.get('lang') || 'en'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
initI18n(lang)

api.kiroPrerequisite = () =>
  Promise.resolve({
    platform: 'Linux',
    installed: false,
    authenticated: false,
    ready: false,
    initial_setup_complete: false,
    setup_allowed: true,
    docs_url: 'https://kiro.dev/cli/',
    sandbox_unavailable: false,
    sandbox_backend_available: false,
    unsandboxed_exec_permitted: false,
    sandbox_remedy: 'apparmor_userns',
    missing_agent_specs: [],
  }) as unknown as ReturnType<typeof api.kiroPrerequisite>
api.kirocrewConfig = () =>
  Promise.resolve({ agent: {} }) as unknown as ReturnType<typeof api.kirocrewConfig>
api.acpBackends = () =>
  Promise.resolve({
    backends: [{ id: 'kas', policy_id: 'kas', installed: 'installed', independent_setup: false, selectable: true, missing_components: [], install_command: '', restart_required: false }],
  }) as unknown as ReturnType<typeof api.acpBackends>

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <KiroPrerequisiteGate>
      <div>dashboard</div>
    </KiroPrerequisiteGate>
  </QueryClientProvider>,
)
