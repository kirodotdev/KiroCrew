/**
 * Isolated capture entry for a remote crew that runs an older build: the
 * "Behind" badge and Update on its Remote Crew row.
 *
 * Mounts the REAL RemoteCrewPanel against the real stylesheet, theme tokens and
 * English catalog. API responses come from the capture script's route
 * interception (gateway-free); this entry only seeds the gateway status.
 *
 * Query string:
 *   ?theme=dark|light
 *   ?view=panel   the Remote Crew panel (default)
 *   ?view=window  a crew window on the behind crew, at the pane width the
 *                 script sets (its header carries the badge)
 *   ?view=denied  Set up a new Crew on a launch AWS denied (needs no script: the
 *                 page answers its own reads). &state=copied: its copy button
 *                 was pressed; &state=unread: the policy could not be read
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import { sseStatus } from '../src/store/dashboardSlice'
import { RemoteCrewPanel } from '../src/pages/settings/RemoteCrewPanel'
import CrewChatWindow from '../src/pages/chat/crew-window/CrewChatWindow'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
const view = params.get('view') === 'window' ? 'window' : 'panel'
document.documentElement.setAttribute('data-theme', params.get('theme') || 'dark')

if (params.get('view') === 'denied') {
  const state = params.get('state')
  const error = 'cloudformation deploy failed: grant `cloudformation:CreateStack` (see `kirocrew cloud iam-policy`) and retry.'
  const steps = [
    { key: 'preflight', label: 'Check your AWS setup', state: 'done' },
    { key: 'provision', label: 'Create the instance and install Kiro Crew', state: 'failed', detail: error },
    { key: 'signin', label: 'Sign in to Kiro', state: 'pending' },
    { key: 'connect', label: 'Connect', state: 'pending' },
  ]
  const job = {
    id: 'denied', provider_id: 'aws_ec2', profile: 'my-team', region: 'us-east-1', size_key: 'balanced',
    tag: 'kc-1', status: 'failed', steps, error, missing_action: 'cloudformation:CreateStack', created_at: 1, updated_at: 1,
  }
  const answers: Record<string, unknown> = {
    '/api/instances': { active: true, warm_set_cap: 5, instances: [] },
    '/api/cloud/provisioners': { provisioners: [{ id: 'aws_ec2', kind: 'aws_ec2', label: 'AWS EC2', posix_only: true, steps }] },
    '/api/cloud/preflight': {
      reachable: true, account: 'example-account', ec2_reachable: true, cloudformation_reachable: state !== 'unread', ssm_reachable: true, session_manager_plugin: true,
    },
    '/api/cloud/identity': { identity: null, suggested_target: null, discovery: 'read' },
    '/api/cloud/launch': { jobs: [job] },
    '/api/cloud/launch/denied': job,
    '/api/cloud/iam-policy': { policy: '{}' },
  }
  window.fetch = async input => {
    const { pathname } = new URL(input instanceof Request ? input.url : input, location.href)
    if (state === 'unread' && pathname === '/api/cloud/iam-policy') return Response.json({ error: 'Could not build the launcher policy' }, { status: 500 })
    return new Response(JSON.stringify(answers[pathname] ?? {}), { headers: { 'Content-Type': 'application/json' } })
  }
  // Add Crew, then its first choice: the form this launch was started from.
  const opening = setInterval(() => {
    const choice = document.querySelector<HTMLElement>('[data-testid="add-crew-choices"] button')
    const add = [...document.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Add Crew')
    if (choice) clearInterval(opening)
    ;(choice ?? add)?.click()
  }, 100)
  if (state === 'copied') {
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async () => {} } })
    // "Copied" stays 1.5 s, so it is pressed again before that.
    setInterval(() => [...document.querySelectorAll('button')].find(b => /Copy policy JSON|Copied/.test(b.textContent ?? ''))?.click(), 1000)
  }
}

store.dispatch(sseStatus({
  uptime: '2h', sessions: 1, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
  version: '0.9.1', version_display: '0.9.1',
} as never))

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/settings/remote-crew']}>
        <div style={{ background: 'var(--bg)', color: 'var(--text)', padding: 24, minHeight: '100vh' }} data-capture-root>
          {view === 'panel' ? (
            <div style={{ maxWidth: 860 }}>
              <RemoteCrewPanel />
            </div>
          ) : (
            <div style={{ height: 'calc(100vh - 48px)' }} className="border border-border rounded-lg overflow-hidden" data-crew-pane>
              <CrewChatWindow target={{ instanceId: 'dev', key: 'release-notes' }} onClose={() => {}} />
            </div>
          )}
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
