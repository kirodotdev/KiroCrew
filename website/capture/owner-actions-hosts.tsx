/** The REAL owner action surfaces, with only the grants read replaced by example data:
 *  the owner.action card in a chat (an attach, with its sentence and what a pod is; a
 *  switch of pods to the saved key, with what each pod keeps), the
 *  install card's list of what an app's tools may ask the owner to do, the app page's
 *  "Allowed without asking" box (with its rows, and with a lookup that failed), the
 *  owner.grant and owner.revoke cards, the trust dialog of an app that launches and
 *  attaches machines, and an update's re-consent line for the hosts grant.
 *  `?part=card|key-card|list|grants|grants-error|grant-card|revoke-card|trust|reconsent` picks
 *  one; `?theme=light|dark`. */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { store } from '../src/store'
import { api } from '../src/api/client'
import type { Card } from '../src/api/cards'
import ChangeCard from '../src/cards/ChangeCard'
import { OwnerActionList } from '../src/components/appstore/OwnerActionList'
import { declaredOwnerActions } from '../src/components/appstore/ownerActions'
import AppDetailOwnerActionGrants from '../src/pages/AppDetailOwnerActionGrants'
import { HostsStaged } from '../src/pages/AppDetailGrantBoxes'
import TrustAppModal from '../src/components/appstore/TrustAppModal'
import { i18nT } from '../src/i18n/t'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const mode = params.get('theme') === 'light' ? 'light' : 'dark'
const part = params.get('part') || 'card'
localStorage.setItem('mc-theme', mode)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', mode === 'light' ? 'kiro-light' : 'kiro-dark')
initI18n('en')

const now = Date.now()
const card: Card = {
  id: 'cc_owner_1',
  slot_key: 'chat-1',
  kind: 'owner.action',
  revision: 1,
  status: 'pending',
  risk: 'normal',
  // Core's title and rows for a host.attach card (change_card_owner_action.build_preview,
  // request_kinds.attach_title and attach_rows).
  title: 'Host Check asks to run a pod on ec2-user@lab-box.',
  changes: [
    { label: 'App', before: '', after: 'Host Check' },
    { label: 'SSH destination', before: '', after: 'lab-box' },
    { label: 'Port', before: '', after: '2222' },
    { label: 'SSH user', before: '', after: 'ec2-user' },
    { label: 'Host key checked', before: '', after: 'yes' },
  ],
  editable: [],
  params: { kind: 'host.attach', facts: { notice_id: 'attach_notice', user: 'ec2-user' } },
  plan: { apply: [], undo: [] },
  created_at: Math.floor(now / 1000),
  expires_at: now + 3_600_000,
} as unknown as Card

// A switch of the pods to the saved key (request_kinds._line_mode).
const keyCard = {
  ...card,
  id: 'cc_owner_key',
  title: 'Host Check asks to let pods sign in with the Kiro API key saved for pods.',
  changes: [{ label: 'App', before: '', after: 'Host Check' }],
  params: { kind: 'pod_sign_in.set_mode', facts: { mode: 'api_key', current_mode: 'host', lend_allowed: false } },
} as unknown as Card

// The owner.grant and owner.revoke cards, titled as core words them
// (change_card_owner_action_grant.build_grant_preview / build_revoke_preview).
const grantCard = {
  ...card,
  id: 'cc_owner_grant',
  kind: 'owner.grant',
  risk: 'widen',
  title: 'Let Host Check attach machines matching *.lab.example without asking you, for 30 days, at most 3 times',
  changes: [
    { label: 'App', before: '', after: 'Host Check' },
    { label: 'Without asking', before: '', after: 'attach machines matching *.lab.example' },
    { label: 'Lasts', before: '', after: 'for 30 days, at most 3 times' },
  ],
  params: { app: 'host-check', kind: 'host.attach', scope: { destination: '*.lab.example' }, days: 30, uses: 3 },
} as unknown as Card
const revokeCard = {
  ...card,
  id: 'cc_owner_revoke',
  kind: 'owner.revoke',
  risk: 'tighten',
  title: 'Stop letting Host Check detach machines without asking you',
  changes: [{ label: 'Stops', before: '', after: 'detach machines matching builder@*.lab.example' }],
  params: { app: 'host-check', kind: 'host.detach' },
} as unknown as Card

const trustTarget = {
  name: 'host-check',
  displayName: 'Host Check',
  hosts: true,
  api: ['=/api/hosts/attached', '/api/hosts/attached/*'],
}

const ROWS = [
  { kind: 'host.attach', performer: 'core', words: '', risk: 'high', entry: 'host.attach@aa' },
  { kind: 'host.detach', performer: 'core', words: '', risk: 'high', entry: 'host.detach@bb' },
  { kind: 'host.check', performer: 'core', words: '', risk: 'no_question', entry: 'host.check@cc' },
  { kind: 'main.pull_build', performer: 'app', words: 'pull and build main in its checkout', risk: 'low', entry: 'main.pull_build@dd' },
  { kind: 'pod_sign_in.set_key', performer: 'core', words: '', risk: 'owner_types', entry: 'pod_sign_in.set_key@ee' },
]

const day = 86_400
const sec = Math.floor(now / 1000)
const GRANTS = [
  { id: 'g_1', app: 'host-check', kind: 'host.attach', scope: { destination: '*.lab.example' }, uses_left: 3, created_at: sec - day, expires_at: sec + 29 * day },
  { id: 'g_2', app: 'host-check', kind: 'host.detach', scope: { destination: 'builder@*.lab.example' }, uses_left: null, created_at: sec - day, expires_at: sec + 6 * day },
]
const a = api as unknown as Record<string, unknown>
a.getOwnerActionGrants = async () => {
  if (part === 'grants-error') throw new TypeError('Failed to fetch')
  return { grants: GRANTS }
}
a.revokeOwnerActionGrant = async () => ({ ok: true, revoked: 1 })

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const reconsent = (
  <div className="flex flex-col gap-2 rounded-lg border border-border px-4 py-3" data-testid="reconsent">
    <div className="text-[13px] text-text">{i18nT('pages.appDetailPage.grants_reconsent_notice', { name: 'Host Check' })}</div>
    <HostsStaged />
    <div className="text-[13px] text-muted">{i18nT('pages.appDetailPage.grants_approved', { entries: i18nT('pages.appDetailPage.grant_label_hosts') })}</div>
  </div>
)
const cardOf = (c: Card) => <ChangeCard card={c} store={() => {}} refresh={() => {}} remove={() => {}} />
const body =
  part === 'list' ? <OwnerActionList actions={declaredOwnerActions(ROWS)} testId="owner-actions" />
  : part.startsWith('grants') ? <AppDetailOwnerActionGrants appName="host-check" />
  : part === 'key-card' ? cardOf(keyCard)
  : part === 'grant-card' ? cardOf(grantCard)
  : part === 'revoke-card' ? cardOf(revokeCard)
  : part === 'reconsent' ? reconsent
  : part === 'trust' ? <TrustAppModal app={trustTarget as never} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />
  : cardOf(card)

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <div className="min-h-screen bg-base text-content p-6" style={{ maxWidth: 720 }} data-testid="capture-root">
          {body}
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
