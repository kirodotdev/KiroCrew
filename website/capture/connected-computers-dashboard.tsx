/**
 * Isolated capture entry for the connected-computers dashboard surfaces
 * (issue 29949, stage 4).
 *
 * WHY ISOLATED: the surfaces need enrolled computers, a live grant on this
 * computer and the desktop share bridge, which only exist with a second
 * machine and the desktop app. The API calls and the bridge are stubbed;
 * the components and the stylesheet are the real ones.
 *
 * Scenes (?scene=):
 *   chip-gone      a chat fixed on a computer that was removed, in a 320px composer shelf
 *   chip-offline   a chat fixed on an offline computer, in a 320px composer shelf
 *   chip-wide      the same offline chat in a 900px shelf
 *   picker         the open picker with two same-named computers on one long folder
 *   settings       the computers list and this computer's sharing card, preview on
 *   local-off      this computer's sharing card with the gateway switch off
 * Theme: &theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { api, type SessionEnvironmentProfile } from '../src/api/client'
import type { ConnectedComputer, LocalGrant } from '../src/api/client/connectedComputers'
import type { InstanceView } from '../src/api/client/instances'
import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import SessionEnvironmentChip from '../src/components/SessionEnvironmentChip'
import { ConnectedComputersCard } from '../src/pages/settings/ConnectedComputersCard'
import { LocalSharingCard } from '../src/pages/settings/LocalSharingCard'
import { PREVIEW_CONNECTED_COMPUTERS } from '../src/utils/previewFlags'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
const scene = params.get('scene') || 'settings'
document.documentElement.setAttribute('data-theme', params.get('theme') || 'dark')
localStorage.setItem(PREVIEW_CONNECTED_COMPUTERS, '1')

const stub = api as unknown as Record<string, unknown>

const computer = (over: Partial<SessionEnvironmentProfile>): SessionEnvironmentProfile => ({
  id: 'laptop', name: 'Work laptop', provider: 'connected_computer', workdir: '/home/u/proj',
  connected: true, label_is_shared: false, ...over,
} as SessionEnvironmentProfile)

if (scene === 'picker') {
  const long = '/home/u/src/very-long-project-folder/services/backend'
  stub.chatSlotEnvironment = async () => ({ profile: null, profiles: [
    computer({ workdir: long, label_is_shared: true }),
    computer({ id: 'laptop-2', workdir: long, label_is_shared: true }),
    computer({ id: 'desk', name: 'Home desktop', connected: false, workdir: '' }),
  ] })
  stub.chatSlotEnvironmentHealth = async () => ({})
}
if (scene.startsWith('chip-')) {
  const profiles = scene === 'chip-gone' ? [] : [computer({ connected: false, workdir: '' })]
  stub.chatSlotEnvironment = async () => ({ profile: 'laptop', provider: 'connected_computer', locked: true, profiles })
  stub.chatSlotEnvironmentHealth = async () => ({})
}

const device = (over: Partial<ConnectedComputer>): ConnectedComputer => ({
  device_id: 'dev-1', label: 'Work laptop', status: 'active', created: 1, updated: 1,
  connected: true, root: '/home/u/proj', confinement: 'linux-bwrap', label_is_shared: false, ...over,
})
stub.connectedComputers = async () => ({ devices: [
  device({}),
  device({ device_id: 'dev-2', label: 'Home desktop', connected: false, root: '' }),
  device({ device_id: 'dev-3', label: 'Old laptop', status: 'revoked', connected: false, root: '' }),
] })

const crew = (over: Partial<InstanceView>): InstanceView => ({
  id: 'build', name: 'Build box', ssh_host: 'build.example', remote_port: 1, local_port: 2, ttl: '',
  remote_bin: '', connection_method: 'ssh', ssm_target: '', aws_profile: '', aws_region: '', ssm_run_as: '',
  ...over,
} as InstanceView)
stub.listInstances = async () => ({
  active: true, instances: [crew({}), crew({ id: 'ci', name: 'CI box', ssh_host: 'ci.example' })],
  warm_set_cap: 0, sso: {},
})
const grant: LocalGrant = {
  grant_id: 'g1', instance_id: 'build', gateway_id: 'gw', gateway_label: 'Build box', device_id: 'laptop',
  root: '/home/u/proj', mcp: [], status: 'active', created: 1, revoked_at: null, state: 'connected',
}
stub.connectedComputersLocalGrants = async () => ({ grants: [grant], enabled: scene !== 'local-off' })
;(window as { connectedComputersAPI?: unknown }).connectedComputersAPI = {
  share: () => new Promise(() => {}),
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false } } })

function Shelf({ width }: { width: number }) {
  // The composer shelf's own classes (ChatInput `composer-context-shelf`) with
  // two neighbouring pills, so an overflow would push them out of the pane.
  return (
    <div style={{ width }} className="rounded-lg border border-border bg-surface p-2">
      <div data-testid="composer-context-shelf" className="glass-shelf pt-1 flex items-center gap-2 min-w-0">
        <SessionEnvironmentChip slot="chat-1" compact={width < 400} />
        <span className="inline-flex h-7 shrink-0 items-center rounded-full border border-border px-2.5 text-[12px]">Agent</span>
        <span className="inline-flex h-7 shrink-0 items-center rounded-full border border-border px-2.5 text-[12px]">Model</span>
      </div>
      <div className="mt-2 h-16 rounded border border-border text-[12px] text-muted p-2">Message…</div>
    </div>
  )
}

function Scene() {
  if (scene === 'chip-gone' || scene === 'chip-offline') return <Shelf width={320} />
  if (scene === 'chip-wide') return <Shelf width={900} />
  if (scene === 'picker') return <div style={{ width: 520, height: 360 }}><Shelf width={520} /></div>
  if (scene === 'local-off') return <div style={{ width: 640 }}><LocalSharingCard /></div>
  return (
    <div style={{ width: 720 }} className="space-y-6">
      <ConnectedComputersCard />
      <LocalSharingCard />
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <div data-capture-root className="bg-bg text-fg p-6 inline-block">
          <Scene />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
