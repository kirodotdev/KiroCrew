/**
 * A Connect card whose provider waits on its OAuth app: the card shows the app's
 * form and holds Connect until the app is saved; the save goes to the OAuth
 * clients route outside the card's plan; a shared Save that misses a product
 * keeps its notice; a provider that waits on something else shows no form; and
 * a failed status read says so without holding Connect.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import type { ConnectionOAuthClient } from '../api/client'
import type { Card } from '../api/cards'
import { i18nT } from '../i18n/t'
import { store as reduxStore } from '../store'
import type { ChatMessage } from '../types'
import { appSetupSlugs } from './ConnectionAppSetupForm'
import { CREW_SIGN_IN_ROW_KEY } from './ConnectionNoSignInNotice'
import ConversationCard from './ConversationCard'

const SLOT = 'slot-A'
const NOW = Date.UTC(2026, 0, 15, 12)
const P = (k: string, v?: Record<string, unknown>) => i18nT(`pages.settings.connectionsPanel.${k}`, v)
/** The card mounts on one read and the form's chunk and data on two more. */
const CHAIN = { timeout: 5_000 }

const connectCard = (slug: string, over: Partial<Card> = {}): Card => ({
  id: 'c1',
  slot_key: SLOT,
  kind: 'connection.connect',
  revision: 1,
  status: 'pending',
  risk: 'normal',
  title: `Connect ${slug}`,
  changes: [{ label: 'Account', before: 'not connected', after: 'connected' }],
  editable: [],
  params: { slug },
  plan: {
    apply: [
      { method: 'POST', path: '/api/connections/mint', body: { slug } },
      { method: 'GET', path: `/api/connections/mint?slug=${slug}`, body: null, repeat: true },
    ],
    undo: null,
  },
  created_at: 1_700_000_000,
  expires_at: NOW + 3_600_000,
  ...over,
})

const client = (slug: string, over: Partial<ConnectionOAuthClient> = {}): ConnectionOAuthClient => ({
  slug,
  confidential: true,
  redirect_uri: 'http://127.0.0.1:48104/callback',
  registration_guide: 'oauth-app-registration/google.md',
  client_id: null,
  client_id_source: null,
  client_secret_set: false,
  client_secret_source: null,
  configured: false,
  ...over,
})

type Call = { method: string; url: string; body: string; headers: Record<string, string> }
type StatusRow = Record<string, unknown> & { slug: string }
let calls: Call[]
let clients: ConnectionOAuthClient[]
/** The status feed's row for the card's provider; `null` answers 503. */
let statusRow: (() => StatusRow) | null
/** Product slugs whose app save the gateway refuses. */
let refusedSaves: string[]
/** Whether a save's answer says the agent spec followed it. */
let specRewritten: boolean
let qc: QueryClient

/** The feed's rule: a provider with no app, and nothing else in its way, waits on the app. */
const waitsOnApp = (slug: string) => (): StatusRow => {
  const configured = clients.find(c => c.slug === slug)?.configured === true
  return { slug, status: 'not_connected', grantPresent: false, ...(configured ? {} : { needsClientConfig: true }) }
}

function renderCard(c: Card) {
  const row: ChatMessage = {
    role: 'card',
    content: c.title,
    cls: 'msg msg-card',
    ts: '2026-10-03T10:00:00Z',
    meta: { mid: `m-${c.id}`, card: { surface: 'change', id: c.id, slot: SLOT, kind: c.kind, title: c.title, status: c.status } },
  }
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ConversationCard message={row} slot={SLOT} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  calls = []
  clients = []
  statusRow = null
  refusedSaves = []
  specRewritten = true
  const real = globalThis.fetch
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    const headers: Record<string, string> = {}
    new Headers(init?.headers).forEach((v, k) => { headers[k.toLowerCase()] = v })
    calls.push({ method: (init?.method ?? 'GET').toUpperCase(), url, body: typeof init?.body === 'string' ? init.body : '', headers })
    return real(input, init)
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

function serve(card: Card) {
  server.use(
    http.get('/api/cards/pending', () => HttpResponse.json({ cards: [card] })),
    http.get('/api/connections/status', () => statusRow === null
      ? HttpResponse.json({ detail: 'status feed down' }, { status: 503 })
      : HttpResponse.json({ schema_version: 1, connections: [statusRow()] })),
    http.get('/api/connections/oauth-clients', () => HttpResponse.json({ schema_version: 1, clients })),
    http.put('/api/connections/oauth-clients/:slug', async ({ request, params }) => {
      if (refusedSaves.includes(String(params.slug))) return HttpResponse.json({ error: 'vault is locked' }, { status: 500 })
      const body = (await request.json()) as { client_id?: string; client_secret?: string }
      clients = clients.map(c => c.slug === params.slug
        // A half the environment sets stays the environment's, as in the gateway.
        ? { ...c, client_id: c.client_id_source === 'env' ? c.client_id : body.client_id ?? c.client_id, client_id_source: c.client_id_source === 'env' ? 'env' : 'config', client_secret_set: true, client_secret_source: 'vault', configured: true }
        : c)
      return HttpResponse.json({ ok: true, client: clients.find(c => c.slug === params.slug) ?? null, agent_spec_rewritten: specRewritten })
    }),
    http.post('/api/connections/mint', () => HttpResponse.json({ ok: true, state: 'minting' })),
    http.get('/api/connections/mint', () => HttpResponse.json({ slug: card.params.slug, state: 'waiting', oauth_url: 'https://accounts.google.com/o/oauth2/v2/auth' })),
  )
}

const applyButton = () => screen.getByTestId('change-card-apply') as HTMLButtonElement

async function fillAndSave(form: HTMLElement) {
  const idField = await within(form).findByPlaceholderText(P('client_id_placeholder'), {}, CHAIN)
  fireEvent.change(idField, { target: { value: 'app-id.apps.googleusercontent.com' } })
  fireEvent.change(within(form).getByPlaceholderText(P('client_secret_placeholder')), { target: { value: 'app-secret' } })
  fireEvent.click(within(form).getByRole('button', { name: P('save') }))
}

describe('a Connect card and its provider\'s OAuth app', () => {
  it('lists a Google product first and the other Google products after it', () => {
    const slugs = appSetupSlugs('gmail')
    expect(slugs[0]).toBe('gmail')
    expect(slugs).toContain('google-drive')
    expect(slugs).toContain('google-docs')
    expect(new Set(slugs).size).toBe(slugs.length)
    expect(appSetupSlugs('github')).toEqual(['github'])
  })

  it('shows the form, holds Connect, and connects once the app is saved', async () => {
    clients = [client('gmail'), client('google-drive', { redirect_uri: 'http://127.0.0.1:48103/callback' })]
    statusRow = waitsOnApp('gmail')
    serve(connectCard('gmail'))
    renderCard(connectCard('gmail'))

    const form = await screen.findByTestId('change-card-app-setup', {}, CHAIN)
    expect(applyButton().disabled).toBe(true)
    await fillAndSave(form)

    await waitFor(() => expect(screen.queryByTestId('change-card-app-setup')).toBeNull(), CHAIN)
    await waitFor(() => expect(applyButton().disabled).toBe(false), CHAIN)

    // The app went to the OAuth clients route as the person's own write: both
    // Google products, and no step of the card's plan.
    const saves = calls.filter(c => c.method === 'PUT' && c.url.startsWith('/api/connections/oauth-clients/'))
    expect(saves.map(c => c.url).sort()).toEqual(['/api/connections/oauth-clients/gmail', '/api/connections/oauth-clients/google-drive'])
    for (const save of saves) expect(save.headers['x-card-id']).toBeUndefined()
    expect(calls.some(c => c.url === '/api/connections/mint')).toBe(false)

    fireEvent.click(applyButton())
    await waitFor(() => expect(calls.some(c => c.method === 'POST' && c.url === '/api/connections/mint' && c.headers['x-card-id'] === 'c1')).toBe(true), CHAIN)
  })

  it('keeps the form and its notice when a shared Save misses a product', async () => {
    clients = [client('gmail'), client('google-drive', { redirect_uri: 'http://127.0.0.1:48103/callback' })]
    statusRow = waitsOnApp('gmail')
    refusedSaves = ['google-drive']
    serve(connectCard('gmail'))
    renderCard(connectCard('gmail'))

    const form = await screen.findByTestId('change-card-app-setup', {}, CHAIN)
    await fillAndSave(form)

    // The Save ends on Drive's refusal, after Gmail's own write: both are waited
    // for, since the status read Gmail's write starts can land before the refusal.
    await waitFor(() => expect(screen.getByTestId('change-card-app-setup').textContent).toContain(P('share_google_partial', { provider: 'Gmail' })), CHAIN)
    // Gmail's own app is in, but the form stays for the retry, and Connect waits
    // for it: a connected card shows no form, so the retry would be dropped.
    await waitFor(() => expect(qc.getQueryState([...CREW_SIGN_IN_ROW_KEY, 'gmail'])?.isInvalidated).toBe(false), CHAIN)
    await waitFor(() => expect(qc.isFetching()).toBe(0), CHAIN)
    expect(clients.find(c => c.slug === 'gmail')?.configured).toBe(true)
    expect(applyButton().disabled).toBe(true)
    const kept = screen.getByTestId('change-card-app-setup')

    // The retry reaches the product the first Save missed; the form closes and
    // Connect is offered.
    refusedSaves = []
    fireEvent.change(within(kept).getByPlaceholderText(P('client_secret_placeholder')), { target: { value: 'app-secret' } })
    fireEvent.click(within(kept).getByRole('button', { name: P('save') }))
    await waitFor(() => expect(screen.queryByTestId('change-card-app-setup')).toBeNull(), CHAIN)
    expect(clients.every(c => c.configured)).toBe(true)
    await waitFor(() => expect(applyButton().disabled).toBe(false), CHAIN)
  })

  it('keeps the form and its notice when the save landed but the agent spec did not follow', async () => {
    clients = [client('gmail')]
    statusRow = waitsOnApp('gmail')
    specRewritten = false
    serve(connectCard('gmail'))
    renderCard(connectCard('gmail'))

    const form = await screen.findByTestId('change-card-app-setup', {}, CHAIN)
    await fillAndSave(form)

    // The app is stored, so the status row clears and Connect is offered; the
    // form stays for the notice, which has no draft left to hold it.
    await within(form).findByTestId('agent-spec-not-rewritten', {}, CHAIN)
    await waitFor(() => expect(applyButton().disabled).toBe(false), CHAIN)
    await waitFor(() => expect(qc.getQueryState([...CREW_SIGN_IN_ROW_KEY, 'gmail'])?.isInvalidated).toBe(false), CHAIN)
    expect(clients[0].configured).toBe(true)
    // The stored app is read back, so the form holds no draft: Save is off, and
    // the notice alone keeps the form.
    await waitFor(() => expect(calls.filter(c => c.method === 'GET' && c.url === '/api/connections/oauth-clients').length).toBeGreaterThan(1), CHAIN)
    await waitFor(() => expect(qc.isFetching()).toBe(0), CHAIN)
    const kept = screen.getByTestId('change-card-app-setup')
    await waitFor(() => expect((within(kept).getByRole('button', { name: P('save') }) as HTMLButtonElement).disabled).toBe(true), CHAIN)
    expect(within(kept).getByTestId('agent-spec-not-rewritten')).toBeTruthy()
  })

  it('keeps the shared form\'s unsaved input when a product with its own form saves', async () => {
    // Gmail's Client ID comes from the environment, so Gmail keeps a form of its
    // own and the shared Google form edits Drive.
    clients = [
      client('gmail', { client_id: 'env-id', client_id_source: 'env' }),
      client('google-drive', { redirect_uri: 'http://127.0.0.1:48103/callback' }),
    ]
    statusRow = waitsOnApp('gmail')
    serve(connectCard('gmail'))
    renderCard(connectCard('gmail'))

    const form = await screen.findByTestId('change-card-app-setup', {}, CHAIN)
    await waitFor(() => expect(within(form).getAllByPlaceholderText(P('client_secret_placeholder'))).toHaveLength(2), CHAIN)
    const sharedId = within(form).getAllByPlaceholderText(P('client_id_placeholder'))[0] as HTMLInputElement
    fireEvent.change(sharedId, { target: { value: 'drive-draft-id' } })
    fireEvent.change(within(form).getAllByPlaceholderText(P('client_secret_placeholder'))[1], { target: { value: 'gmail-secret' } })
    fireEvent.click(within(form).getAllByRole('button', { name: P('save') })[1])

    // Gmail has its app now, but the Drive draft is still there, so Connect
    // waits: a connected card shows no form, and the draft would be dropped.
    await waitFor(() => expect(clients.find(c => c.slug === 'gmail')?.configured).toBe(true), CHAIN)
    await waitFor(() => expect(qc.isFetching()).toBe(0), CHAIN)
    expect(calls.filter(c => c.method === 'PUT').map(c => c.url)).toEqual(['/api/connections/oauth-clients/gmail'])
    expect(applyButton().disabled).toBe(true)
    const kept = within(screen.getByTestId('change-card-app-setup')).getAllByPlaceholderText(P('client_id_placeholder'))[0] as HTMLInputElement
    expect(kept.value).toBe('drive-draft-id')

    // Putting the draft back to the stored value lets Connect through.
    fireEvent.change(kept, { target: { value: '' } })
    await waitFor(() => expect(applyButton().disabled).toBe(false), CHAIN)
  })

  it('says a later status read failed beside a form that holds unsaved input', async () => {
    clients = [client('gmail')]
    statusRow = waitsOnApp('gmail')
    serve(connectCard('gmail'))
    renderCard(connectCard('gmail'))

    const form = await screen.findByTestId('change-card-app-setup', {}, CHAIN)
    const idField = await within(form).findByPlaceholderText(P('client_id_placeholder'), {}, CHAIN) as HTMLInputElement
    fireEvent.change(idField, { target: { value: 'typed-id' } })

    statusRow = null
    void qc.invalidateQueries({ queryKey: CREW_SIGN_IN_ROW_KEY })
    const notice = await screen.findByTestId('change-card-app-read-error', {}, CHAIN)
    expect(notice.textContent).toContain(i18nT('pages.connectionsPage.could_not_load_status'))
    const kept = within(screen.getByTestId('change-card-app-setup')).getByPlaceholderText(P('client_id_placeholder')) as HTMLInputElement
    expect(kept.value).toBe('typed-id')
  })

  it.each([
    { name: 'the app is entered', slug: 'gmail', row: { slug: 'gmail', status: 'not_connected', grantPresent: false } },
    { name: 'the provider registers its own client', slug: 'notion', row: { slug: 'notion', status: 'not_connected', grantPresent: false } },
    // Slack with no app while Kiro Crew's own sign-in does not serve it: the
    // gateway refuses the sign-in either way, so an app form would help nothing.
    { name: 'the sign-in is refused for another reason', slug: 'slack', row: { slug: 'slack', status: 'not_connected', grantPresent: false, needsCrewSignIn: true, crewMintRefused: 'sign_in_off' } },
  ])('shows no form and offers Connect when $name', async ({ slug, row }) => {
    clients = [client(slug)]
    statusRow = () => row
    serve(connectCard(slug))
    renderCard(connectCard(slug))
    await screen.findByTestId('change-card-apply', {}, CHAIN)
    await waitFor(() => expect(applyButton().disabled).toBe(false), CHAIN)
    expect(screen.queryByTestId('change-card-app-setup')).toBeNull()
    expect(screen.queryByTestId('change-card-app-read-error')).toBeNull()
  })

  it('shows no form on a card that expired', async () => {
    clients = [client('gmail')]
    statusRow = waitsOnApp('gmail')
    const expired = connectCard('gmail', { expires_at: NOW - 1 })
    serve(expired)
    renderCard(expired)
    await screen.findByTestId('change-card-expired', {}, CHAIN)
    await waitFor(() => expect(calls.some(c => c.url === '/api/connections/status')).toBe(true), CHAIN)
    expect(screen.queryByTestId('change-card-app-setup')).toBeNull()
  })

  it('says the status read failed, and does not hold Connect', async () => {
    serve(connectCard('gmail'))
    renderCard(connectCard('gmail'))
    const notice = await screen.findByTestId('change-card-app-read-error', {}, CHAIN)
    expect(notice.textContent).toContain(i18nT('pages.connectionsPage.could_not_load_status'))
    expect(applyButton().disabled).toBe(false)
    expect(screen.queryByTestId('change-card-app-setup')).toBeNull()

    // The hand-off drafts in this chat's own box.
    reduxStore.dispatch({ type: 'chat/stageToMainComposer', payload: null })
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') }))
    expect(reduxStore.getState().chat.mainComposerAppend?.slot).toBe(SLOT)
  })
})
