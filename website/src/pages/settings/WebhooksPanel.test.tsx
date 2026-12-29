import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

const { calls, navigate, slots } = vi.hoisted(() => ({
  calls: {
    webhooks: vi.fn(),
    setWebhooksEnabled: vi.fn(),
    updateWebhookToken: vi.fn(),
    deleteWebhookToken: vi.fn(),
    createWebhookConnection: vi.fn(),
    rotateWebhookToken: vi.fn(),
    agentsInstalled: vi.fn(),
    members: vi.fn(),
    viewerOwnerOk: vi.fn(async () => true),
    viewerOwnerOnlyActions: vi.fn(async () => ['webhooks.switch']),
  },
  navigate: vi.fn(),
  slots: { list: [] as unknown[] },
}))
vi.mock('react-router-dom', async () => ({
  ...await vi.importActual<typeof import('react-router-dom')>('react-router-dom'),
  useNavigate: () => navigate,
}))
vi.mock('../../api/client', () => ({ api: calls }))
vi.mock('../../api/membersQuery', () => ({
  membersRosterQuery: { queryKey: ['members'], queryFn: () => calls.members() },
}))
vi.mock('../../store', () => ({
  useAppSelector: (pick: (s: unknown) => unknown) => pick({ dashboard: { slots: slots.list } }),
}))

import { ApiError } from '../../api/apiError'
import type { WebhookTokenEntry, WebhooksView } from '../../api/client'
import { WebhooksPanel } from './WebhooksPanel'

const PINNED = new Date('2026-06-15T12:00:00Z')
const NOW = PINNED.getTime() / 1000
const TOKEN = 'example-webhook-token'
const URL_ = 'http://127.0.0.1:6776/api/hooks/send'

function connection(over: Partial<WebhookTokenEntry> = {}): WebhookTokenEntry {
  return {
    id: 'wht_ci', label: 'CI results', enabled: true, created_at: NOW - 900, last_used_at: NOW - 120,
    target: { kind: 'chat', id: 'chat-1', label: 'Release work' }, instruction: '', created_by: '', expires_at: 0,
    ...over,
  } as WebhookTokenEntry
}

function view(over: Partial<WebhooksView> = {}): WebhooksView {
  return { enabled: true, switch_on: true, has_tokens: true, url: URL_, tokens: [], contexts: [], runs: [], ...over } as WebhooksView
}

function mount(data: WebhooksView = view()) {
  calls.webhooks.mockResolvedValue(data)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter><WebhooksPanel /></MemoryRouter></QueryClientProvider>)
  return client
}

const row = (id = 'wht_ci') => screen.findByTestId(`webhook-connection-${id}`)
const toggle = (row_: HTMLElement) => within(row_).getByRole('switch', { name: 'CI results' })
const button = (name: string | RegExp, within_: HTMLElement = document.body) => within(within_).getByRole('button', { name })

async function openCreate(name = 'CI results') {
  const client = mount()
  await screen.findByText('No connections yet')
  fireEvent.click(button('New connection'))
  const dialog = await screen.findByRole('dialog')
  fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: name } })
  return Object.assign(dialog, { client })
}

async function choose(dialog: HTMLElement, picker: string, option: string) {
  fireEvent.click(within(dialog).getByLabelText(picker))
  fireEvent.click(await screen.findByRole('option', { name: option }))
}

afterEach(() => { vi.useRealTimers() })
beforeEach(() => {
  vi.setSystemTime(PINNED)
  vi.resetAllMocks()
  slots.list = [
    { key: 'chat-1', title: 'Release work' },
    { key: 'chat-bot', title: 'Ada chat', agent_kind: 'member' },
    { key: 'chat-far', title: 'Elsewhere', executor: 'remote' },
  ]
  calls.members.mockResolvedValue([{ slug: 'ada', name: 'ada', display_name: 'Ada' }])
  calls.agentsInstalled.mockResolvedValue([{ name: 'reviewer' }, { name: 'ada' }])
  const created = { id: 'wht_new', token: TOKEN, url: URL_ }
  calls.createWebhookConnection.mockResolvedValue(created)
  calls.rotateWebhookToken.mockResolvedValue(created)
  for (const write of [calls.setWebhooksEnabled, calls.updateWebhookToken, calls.deleteWebhookToken]) write.mockResolvedValue({ ok: true })
})

describe('the list of connections', () => {
  it('says where each one sends, when it was used, and when it ends', async () => {
    mount(view({ tokens: [
      connection({ instruction: 'Tell me what broke' }),
      connection({ id: 'wht_bot', label: 'Tickets', target: { kind: 'bot', id: 'crew-1a2b', label: 'crew-1a2b', display_name: 'Ada' }, last_used_at: null, expires_at: NOW + 86400, created_by: 'app:tickets' }),
      connection({ id: 'wht_new', label: 'Notes', target: { kind: 'new', id: 'reviewer' }, created_by: 'dashboard:chat-1', enabled: false }),
    ] }))
    const chat = await row()
    expect(chat).toHaveTextContent('Release work')
    expect(chat).toHaveTextContent('Tell me what broke')
    expect(chat).toHaveTextContent('No end date')
    const bot = await row('wht_bot')
    expect(bot).toHaveTextContent('Bot: Ada')
    expect(bot).not.toHaveTextContent('crew-1a2b')
    expect(bot).toHaveTextContent(/never used/i)
    expect(bot).toHaveTextContent(/Expires/)
    expect(bot).toHaveTextContent('tickets')
    const fresh = await row('wht_new')
    expect(fresh).toHaveTextContent('reviewer')
    expect(fresh).toHaveTextContent('Paused')
    expect(fresh).toHaveTextContent(/agent/i)
  })

  it('says plainly that one is expired, and offers a new one like it instead of Replace token and the switch', async () => {
    mount(view({ tokens: [connection({
      target: { kind: 'bot', id: 'ada', label: 'Ada' }, instruction: 'Tell me what broke', expires_at: NOW - 5, enabled: false,
    })] }))
    const expired = await row()
    expect(expired).toHaveTextContent('Expired')
    expect(expired).not.toHaveTextContent(/Paused|Expires/)
    expect(within(expired).queryByRole('button', { name: /Replace/ })).toBeNull()
    expect(within(expired).queryByRole('switch')).toBeNull()
    expect(button('Delete', expired)).toBeInTheDocument()
    fireEvent.click(button('Make a new one', expired))
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => expect(button('Create', dialog)).toBeEnabled())
    fireEvent.click(button('Create', dialog))
    await waitFor(() => expect(calls.createWebhookConnection).toHaveBeenCalledWith({
      label: 'CI results', target: { kind: 'bot', id: 'ada' }, instruction: 'Tell me what broke',
    }))
  })

  it('asks for a signature again when the expired one did', async () => {
    mount(view({ tokens: [connection({ require_signature: true, expires_at: NOW - 5 })] }))
    fireEvent.click(button('Make a new one', await row()))
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => expect(button('Create', dialog)).toBeEnabled())
    fireEvent.click(button('Create', dialog))
    await waitFor(() => expect(calls.createWebhookConnection).toHaveBeenCalledWith(
      expect.objectContaining({ require_signature: true })))
  })

  it('asks for another chat when the expired one\'s chat is gone', async () => {
    mount(view({ tokens: [connection({ target: { kind: 'chat', id: 'chat-gone', label: 'Old' }, expires_at: NOW - 5 })] }))
    fireEvent.click(button('Make a new one', await row()))
    expect(button('Create', await screen.findByRole('dialog'))).toBeDisabled()
  })

  it('leaves a token with no target to the Advanced page', async () => {
    mount(view({ tokens: [connection(), { ...connection({ id: 'wht_old', label: 'Old token' }), target: undefined }] }))
    await row()
    expect(screen.queryByText('Old token')).toBeNull()
    fireEvent.click(button(/Advanced/))
    expect(navigate).toHaveBeenCalledWith('/webhooks')
  })

  it('says the read failed instead of showing an empty list', async () => {
    calls.webhooks.mockRejectedValue(new Error('down'))
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><WebhooksPanel /></MemoryRouter></QueryClientProvider>)
    expect(await screen.findByText(/could not read webhook status/i)).toBeInTheDocument()
    expect(screen.queryByText('No connections yet')).toBeNull()
  })

  it('pauses and resumes with the switch on its row', async () => {
    mount(view({ tokens: [connection(), connection({ id: 'wht_off', enabled: false })] }))
    fireEvent.click(toggle(await row()))
    await waitFor(() => expect(calls.updateWebhookToken).toHaveBeenCalledWith('wht_ci', { enabled: false }))
    expect(toggle(await row('wht_off'))).not.toBeChecked()
    fireEvent.click(toggle(await row('wht_off')))
    await waitFor(() => expect(calls.updateWebhookToken).toHaveBeenCalledWith('wht_off', { enabled: true }))
  })

  it('deletes only after the person says yes', async () => {
    mount(view({ tokens: [connection()] }))
    fireEvent.click(button('Delete', await row()))
    let ask = await screen.findByRole('dialog')
    expect(ask).toHaveTextContent('CI results')
    fireEvent.click(button('Cancel', ask))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(calls.deleteWebhookToken).not.toHaveBeenCalled()
    fireEvent.click(button('Delete', await row()))
    ask = await screen.findByRole('dialog')
    fireEvent.click(button('Delete', ask))
    await waitFor(() => expect(calls.deleteWebhookToken).toHaveBeenCalledWith('wht_ci'))
  })

  it('shows why an action did not go through', async () => {
    calls.updateWebhookToken.mockRejectedValue(new Error('gateway unreachable'))
    mount(view({ tokens: [connection()] }))
    fireEvent.click(toggle(await row()))
    expect(await screen.findByTestId('webhook-connection-error')).toHaveTextContent('gateway unreachable')
  })
})

describe('the switch for all webhooks', () => {
  it('turns every webhook off', async () => {
    mount(view({ tokens: [connection()] }))
    await row()
    const all = screen.getByRole('switch', { name: 'Accept webhooks' })
    expect(all).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(all)
    await waitFor(() => expect(calls.setWebhooksEnabled).toHaveBeenCalledWith(false))
  })

  it('is off limits to a teammate, and so is every connection', async () => {
    calls.viewerOwnerOk.mockResolvedValueOnce(false)
    calls.viewerOwnerOnlyActions.mockResolvedValueOnce(['webhooks.switch', 'webhooks.connections'])
    mount(view({ tokens: [connection()] }))
    const connectionRow = await row()
    expect(await screen.findByTestId('owner-only-notice')).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Accept webhooks' })).toHaveAttribute('aria-disabled', 'true')
    expect(toggle(connectionRow)).toHaveAttribute('aria-disabled', 'true')
    expect(button('Delete', connectionRow)).toBeDisabled()
    expect(button(/^Replace token/, connectionRow)).toBeDisabled()
    expect(screen.getByRole('button', { name: 'New connection' })).toBeDisabled()
  })
})

describe('recent calls', () => {
  it('names the sender and says in plain words what became of the call', async () => {
    const run = (id: string, outcome: string, token_id = 'wht_ci', detail = '') =>
      ({ id, outcome, token_id, detail, name: 'x', started_at: NOW - 60 })
    mount(view({
      tokens: [connection(), { ...connection({ id: 'wht_old' }), target: undefined }],
      runs: [
        run('1', 'delivered'), run('2', 'unauthorized', ''), run('3', 'disabled'), run('4', 'disabled', '', 'Inbound webhooks: turned off by your organization'),
        run('5', 'undelivered', 'wht_ci', 'That chat is gone.'), run('6', 'completed', 'wht_old'),
        run('7', 'unauthorized', 'wht_ci', 'Rejected: timestamp too old'),
        run('8', 'completed', 'wht_revoked'), run('9', 'timeout', 'wht_revoked'),
      ] as never,
    }))
    await row()
    const rows = screen.getAllByTestId('webhook-call')
    // A one-off run stays on the Advanced page, after its token was revoked too.
    expect(rows).toHaveLength(6)
    expect(rows[0]).toHaveTextContent('CI results')
    expect(rows[4]).toHaveTextContent('That chat is gone.')
    // Turning the switch on would not help, so the row says who refused it.
    expect(rows[3]).toHaveTextContent('turned off by your organization')
    for (const refused of rows.slice(1)) expect(within(refused).getByRole('status')).toBeInTheDocument()
    // The token was right, so the row blames the signature and says what was wrong with it.
    expect(rows[5]).toHaveTextContent('Refused: the signature check failed')
    expect(rows[5]).toHaveTextContent('timestamp too old')
    const words = rows.map(r => r.textContent)
    expect(new Set(words).size).toBe(6)
    for (const text of words) expect(text).not.toMatch(/unauthorized|undelivered|disabled/)
  })
})

describe('New connection', () => {
  it('sends to a chat the person picks, and shows the token once with ready examples', async () => {
    const dialog = await openCreate()
    expect(button('Create', dialog)).toBeDisabled()
    fireEvent.click(within(dialog).getByLabelText('Pick a chat'))
    // A Bot's chat is the Bot choice's; a chat on another computer cannot take a message here.
    expect(await screen.findByRole('option', { name: 'Release work' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'Ada chat' })).toBeNull()
    expect(screen.queryByRole('option', { name: 'Elsewhere' })).toBeNull()
    fireEvent.click(screen.getByRole('option', { name: 'Release work' }))
    fireEvent.change(within(dialog).getByLabelText(/What should the agent do/), { target: { value: ' Tell me ' } })
    fireEvent.click(button('Create', dialog))
    const ready = await screen.findByTestId('webhook-new-token')
    expect(calls.createWebhookConnection).toHaveBeenCalledWith({
      label: 'CI results', target: { kind: 'chat', id: 'chat-1' }, instruction: 'Tell me',
    })
    expect(ready).toHaveTextContent(TOKEN)
    expect(ready).toHaveTextContent('curl')
    fireEvent.click(within(ready).getByRole('radio', { name: 'Tampermonkey' }))
    // The script asks for the token: a script is easy to share by accident.
    expect(within(ready).getByLabelText('Example', { selector: 'pre' })).not.toHaveTextContent(TOKEN)
    expect(ready).toHaveTextContent('choose “Set Kiro Crew token” in its menu')
    fireEvent.click(within(ready).getByRole('radio', { name: 'Python' }))
    expect(ready).toHaveTextContent('urllib')
  })

  it('does not lose the token to a stray click or Escape', async () => {
    const dialog = await openCreate()
    await choose(dialog, 'Pick a chat', 'Release work')
    fireEvent.click(button('Create', dialog))
    await screen.findByTestId('webhook-new-token')
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.getByTestId('webhook-new-token')).toHaveTextContent(TOKEN)
    fireEvent.click(button('Done'))
    await waitFor(() => expect(screen.queryByTestId('webhook-new-token')).toBeNull())
  })

  it('keeps the token on screen when the read behind it fails', async () => {
    const dialog = await openCreate()
    await choose(dialog, 'Pick a chat', 'Release work')
    calls.webhooks.mockRejectedValue(new Error('restarting'))
    fireEvent.click(button('Create', dialog))
    await screen.findByTestId('webhook-new-token')
    await waitFor(() => expect(dialog.client.getQueryState(['webhooks', 'settings'])?.status).toBe('error'))
    expect(await screen.findByText(/could not read webhook status/i)).toBeInTheDocument()
    expect(screen.getByTestId('webhook-new-token')).toHaveTextContent(TOKEN)
  })

  it('sends to a Bot by its slug', async () => {
    const dialog = await openCreate()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'A Bot' }))
    await choose(dialog, 'Pick a Bot', 'Ada')
    fireEvent.click(button('Create', dialog))
    await waitFor(() => expect(calls.createWebhookConnection).toHaveBeenCalledWith(
      expect.objectContaining({ target: { kind: 'bot', id: 'ada' } })))
  })

  it('starts a new chat each time with the default agent, or the one picked', async () => {
    const dialog = await openCreate()
    fireEvent.click(within(dialog).getByRole('radio', { name: 'A new chat each time' }))
    expect(button('Create', dialog)).toBeEnabled()
    await choose(dialog, 'Agent', 'reviewer')
    fireEvent.click(button('Create', dialog))
    await waitFor(() => expect(calls.createWebhookConnection).toHaveBeenCalledWith(
      expect.objectContaining({ target: { kind: 'new', id: 'reviewer' } })))
  })

  it('keeps what was typed when it could not be made', async () => {
    calls.createWebhookConnection.mockRejectedValue(new Error('No such chat'))
    const dialog = await openCreate()
    await choose(dialog, 'Pick a chat', 'Release work')
    fireEvent.click(button('Create', dialog))
    const failure = await screen.findByTestId('webhook-create-error')
    expect(failure).toHaveTextContent('Could not create the connection')
    expect(failure).toHaveTextContent('No such chat')
    expect(within(dialog).getByLabelText('Name')).toHaveValue('CI results')
  })
})

describe('a refusal the person can act on', () => {
  const refuse = (code: string) => new ApiError(409, `server words for ${code}`, JSON.stringify({ error: 'server words', code }))

  it.each([
    ['chat_unavailable', 'That chat is closed or gone. Pick another chat.'],
    ['bot_unavailable', 'That Bot could not be opened. Pick another Bot.'],
    ['agent_unavailable', 'That agent is not installed. Pick another agent.'],
    ['credential_rejected', 'server words for credential_rejected'],
  ])('says it in plain words when a connection is not made: %s', async (code, words) => {
    calls.createWebhookConnection.mockRejectedValue(refuse(code))
    const dialog = await openCreate()
    await choose(dialog, 'Pick a chat', 'Release work')
    fireEvent.click(button('Create', dialog))
    expect(await screen.findByTestId('webhook-create-error')).toHaveTextContent(words)
  })

  it.each([
    ['expired', 'This connection has expired. Make a new one.'],
    ['credential_not_found', 'This connection was removed.'],
  ])('says it in plain words when one that was listed is not live any more: %s', async (code, words) => {
    calls.updateWebhookToken.mockRejectedValue(refuse(code))
    calls.rotateWebhookToken.mockRejectedValue(refuse(code))
    mount(view({ tokens: [connection()] }))
    fireEvent.click(toggle(await row()))
    expect(await screen.findByTestId('webhook-connection-error')).toHaveTextContent(words)
    fireEvent.click(button(/Replace/, await row()))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(button(/Replace/, dialog))
    expect(await within(dialog).findByText(words)).toBeInTheDocument()
  })
})

describe('Rotate', () => {
  it.each([
    ['stops the old token at once unless told otherwise', null, 0],
    ['keeps the old token for one hour when asked', /1 hour/, 3600],
  ])('%s', async (_what, option, seconds) => {
    mount(view({ tokens: [connection()] }))
    fireEvent.click(button(/Replace/, await row()))
    const dialog = await screen.findByRole('dialog')
    if (option) fireEvent.click(within(dialog).getByRole('radio', { name: option }))
    fireEvent.click(button(/Replace/, dialog))
    expect(await screen.findByTestId('webhook-new-token')).toHaveTextContent(TOKEN)
    expect(calls.rotateWebhookToken).toHaveBeenCalledWith('wht_ci', seconds)
  })

  it('keeps the new token on screen when the read behind it fails', async () => {
    const client = mount(view({ tokens: [connection()] }))
    fireEvent.click(button(/Replace/, await row()))
    const dialog = await screen.findByRole('dialog')
    calls.webhooks.mockRejectedValue(new Error('restarting'))
    fireEvent.click(button(/Replace/, dialog))
    await screen.findByTestId('webhook-new-token')
    await waitFor(() => expect(client.getQueryState(['webhooks', 'settings'])?.status).toBe('error'))
    expect(await screen.findByText(/could not read webhook status/i)).toBeInTheDocument()
    expect(screen.getByTestId('webhook-new-token')).toHaveTextContent(TOKEN)
  })
})
