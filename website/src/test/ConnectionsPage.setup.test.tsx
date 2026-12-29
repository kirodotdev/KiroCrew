// The setup dialog behind Connect, for the providers that need something from the
// user first: an access token or an OAuth app for GitHub, one set of keys for the
// six Google products, an app for Asana, a kept sign-in for Slack. The filled-in
// Slack form is in ConnectionsPage.createApp.test.tsx.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { onlineManager } from '@tanstack/react-query'

vi.mock('../api/client', async () => (await import('./ConnectionsPage.apiMock')).clientModule)
vi.mock('../pages/connections/connectionsPageApi', async () => ({
  ...await vi.importActual<typeof import('../pages/connections/connectionsPageApi')>('../pages/connections/connectionsPageApi'),
  saveAccessToken: (slug: string, token: string) => tokens.save(slug, token),
}))
const copyToClipboard = vi.fn()
vi.mock('../utils/clipboard', () => ({ copyToClipboard: (value: string) => copyToClipboard(value) }))

import { CONNECTION_PROVIDERS } from '../pages/connections/registry'
import { OAUTH_CLIENTS_QUERY_KEY, isGoogleSlug } from '../pages/connections/connectionsLinks'
import { PREVIEW_CREW_OAUTH, readPreviewFlag } from '../utils/previewFlags'
import { ApiError, clientRow, gateway, setGatewayDefaults, savedKeys, setClients, setServers, setStatus, tokens } from './ConnectionsPage.apiMock'
import { card, deferred, dialog, mount, openMenu, openPanel, server } from './ConnectionsPage.coverageTestUtils'

const urlOf = (slug: string) => CONNECTION_PROVIDERS.find(provider => provider.slug === slug)!.mcp_url
const row = (slug: string, over: Parameters<typeof server>[0] = {}) => server({ name: slug, url: urlOf(slug), ...over })
const GOOGLE = CONNECTION_PROVIDERS.filter(provider => isGoogleSlug(provider.slug)).map(provider => provider.slug)
const TOKEN = 'github_pat_typed_by_the_test'

interface FakeTab { closed: boolean; opener: unknown; location: { href: string }; document: unknown; close: () => void }
let tabs: FakeTab[] = []
function fakeTab(): FakeTab {
  const tab: FakeTab = {
    closed: false, opener: {}, location: { href: '' },
    document: { title: '', body: { setAttribute: () => {}, textContent: '' } },
    close: () => { tab.closed = true },
  }
  return tab
}

const connect = async (name: string) => {
  fireEvent.click(await screen.findByRole('button', { name: `Connect ${name}` }))
  return dialog()
}
/** The page has read that this provider still needs its setup. */
const setupKnown = (slug: string, name: string) => waitFor(() => within(card(slug)).getByRole('button', { name: `${name} prerequisites` }))
const stepsOf = (el: HTMLElement) => within(el).getAllByRole('heading', { level: 3 }).map(item => item.textContent)
const type = (el: HTMLElement, label: string, value: string) => fireEvent.change(within(el).getByLabelText(label), { target: { value } })
const press = (el: HTMLElement, name: string) => fireEvent.click(within(el).getByRole('button', { name }))
const gone = () => waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
/** Every keys row the page can ask for, none of them filled in. */
const noKeys = () => setClients(['github', 'asana', 'slack', ...GOOGLE].map(slug => clientRow(slug)))

beforeEach(() => {
  vi.resetAllMocks()
  setGatewayDefaults()
  noKeys()
  setStatus(['github', 'asana', 'slack', ...GOOGLE].map(slug => ({ slug, needsClientConfig: true })))
  copyToClipboard.mockResolvedValue(true)
  tabs = []
  vi.spyOn(window, 'open').mockImplementation(() => {
    const tab = fakeTab()
    tabs.push(tab)
    return tab as unknown as Window
  })
})

describe('GitHub with an OAuth app', () => {
  it('gives every value the form at GitHub asks for, and signs in from the same press that saves the keys', async () => {
    mount()
    await setupKnown('github', 'GitHub')
    const setup = await connect('GitHub')

    expect(stepsOf(setup)).toEqual(['Create an OAuth app in GitHub', 'Paste its keys'])
    press(setup, 'Copy Callback URL')
    await waitFor(() => expect(copyToClipboard).toHaveBeenCalledWith('http://127.0.0.1:48101/github/callback'))
    expect(within(setup).getByRole('link', { name: 'Open GitHub' })).toHaveAttribute('href', 'https://github.com/settings/developers')
    expect(within(setup).getByRole('link', { name: 'Open guide' }).getAttribute('href')).toContain('oauth-app-registration/github.md')

    const save = within(setup).getByRole('button', { name: 'Save and sign in' })
    expect(save).toBeDisabled()
    type(setup, 'Client ID', 'my-id')
    expect(save).toBeDisabled()
    type(setup, 'Client secret', 'my-secret')
    expect(within(setup).getByLabelText('Client secret')).toHaveAttribute('type', 'password')
    fireEvent.click(save)

    // The tab opens inside the press; a later one would be blocked as a popup.
    expect(tabs).toHaveLength(1)
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('github'))
    expect(gateway.connectionsOAuthClientSave).toHaveBeenCalledWith('github', { client_id: 'my-id', client_secret: 'my-secret' })
    expect(gateway.connectionsOAuthClientSave.mock.invocationCallOrder[0]).toBeLessThan(gateway.mcpCustomAdd.mock.invocationCallOrder[0])
    await gone()
    expect(within(card('github')).getByRole('status')).toHaveTextContent('Opening GitHub…')
  })

  it('keeps the dialog and what was typed when the keys are not saved, and closes the blank tab', async () => {
    gateway.connectionsOAuthClientSave.mockRejectedValue(new Error('vault is locked'))
    mount()
    await setupKnown('github', 'GitHub')
    const setup = await connect('GitHub')
    type(setup, 'Client ID', 'my-id')
    type(setup, 'Client secret', 'my-secret')
    press(setup, 'Save and sign in')

    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent('The keys were not saved'))
    expect(within(setup).getByRole('alert')).toHaveTextContent('vault is locked')
    // A hand-off opens the chat and would drop the typed keys.
    expect(within(setup).queryByRole('button', { name: /Ask the agent/ })).toBeNull()
    expect(within(setup).getByLabelText('Client ID')).toHaveValue('my-id')
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
    expect(gateway.connectionsMint).not.toHaveBeenCalled()
    await waitFor(() => expect(tabs[0].closed).toBe(true))
    // Said once, where the user is.
    expect(card('github').querySelector('[data-slot="connection-feedback"]')).toBeNull()
  })

  it.each([
    ['answers that new chats do not follow them', () => gateway.connectionsOAuthClientSave.mockResolvedValue({ ok: true, agent_spec_rewritten: false })],
    ['fails only after they are stored', () => gateway.connectionsOAuthClientSave.mockRejectedValue(
      new ApiError(500, 'saved, not rebuilt', JSON.stringify({ ok: false, code: 'projection_refresh_failed' })))],
  ])('never calls stored keys unsaved when the save %s', async (_name, answer) => {
    const notice = 'Saved, but this copy of Kiro Crew could not update the agent config'
    answer()
    mount()
    await setupKnown('github', 'GitHub')
    const setup = await connect('GitHub')
    type(setup, 'Client ID', 'my-id')
    type(setup, 'Client secret', 'my-secret')
    setClients([clientRow('github', { ...savedKeys, client_id: 'my-id' })])
    press(setup, 'Save and sign in')
    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent(notice))
    expect(setup).not.toHaveTextContent('The keys were not saved')
    expect(gateway.connectionsMint).not.toHaveBeenCalled()

    // A second press sends nothing again, signs in, and the card keeps the line.
    await waitFor(() => expect(within(setup).getByRole('button', { name: 'Save and sign in' })).toBeEnabled())
    press(setup, 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('github'))
    expect(gateway.connectionsOAuthClientSave).toHaveBeenCalledTimes(1)
    await gone()
    expect(within(card('github')).getByRole('alert')).toHaveTextContent(notice)
  })

  it('shows the way to remove an ID that was saved without its secret', async () => {
    setClients([clientRow('github', { client_id: 'half', client_id_source: 'config' })])
    mount()
    await setupKnown('github', 'GitHub')
    const setup = await connect('GitHub')
    expect(within(setup).getByLabelText('Client ID')).toHaveValue('half')
    expect(within(setup).getByRole('button', { name: 'Remove keys' })).toBeEnabled()
  })

  it('brings a closed draft back, and keeps the chat hand-off away while it is unsaved', async () => {
    setServers([row('notion', { status: 'error', error: 'timeout' })])
    mount()
    await setupKnown('github', 'GitHub')
    const broken = await openPanel('notion')
    expect(within(broken).getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()

    const setup = await connect('GitHub')
    type(setup, 'Client ID', 'half-done')
    press(setup, 'Cancel')
    await gone()
    expect(within(broken).queryByRole('button', { name: /Ask the agent/ })).toBeNull()
    expect(within(await connect('GitHub')).getByLabelText('Client ID')).toHaveValue('half-done')
  })

  it('shows the keys as they are now when a form nobody typed in is opened again', async () => {
    setClients([clientRow('github', { ...savedKeys, client_id: 'first-id' }), clientRow('asana', savedKeys)])
    setStatus([{ slug: 'github' }, { slug: 'asana' }])
    mount()
    const changeKeys = async (slug: string) => {
      fireEvent.click(await within(await waitFor(() => card(slug))).findByRole('button', { name: 'Change keys' }))
      return dialog()
    }
    const setup = await changeKeys('github')
    expect(within(setup).getByLabelText('Client ID')).toHaveValue('first-id')
    press(setup, 'Cancel')
    await gone()
    press(await changeKeys('asana'), 'Cancel')
    await gone()

    // Another tab saves a new pair, and nothing tells this one.
    setClients([clientRow('github', { ...savedKeys, client_id: 'second-id' }), clientRow('asana', savedKeys)])
    const again = await changeKeys('github')
    await waitFor(() => expect(within(again).getByLabelText('Client ID')).toHaveValue('second-id'))
  })

  it('waits for the first status answer, which says whether keys are needed', async () => {
    const answer = deferred<unknown>()
    const status = await gateway.connectionsStatus()
    gateway.connectionsStatus.mockReturnValue(answer.promise)
    mount()
    const button = await screen.findByRole('button', { name: 'Connect GitHub' })
    expect(button).toBeDisabled()
    // A one-click service needs no such answer.
    expect(screen.getByRole('button', { name: 'Connect Notion' })).toBeEnabled()
    await act(async () => { answer.resolve(status) })
    await waitFor(() => expect(button).toBeEnabled())
  })

  it('still asks for the keys when the status could not be read', async () => {
    gateway.connectionsStatus.mockRejectedValue(new Error('status is down'))
    mount()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Connect GitHub' })).toBeEnabled(), { timeout: 8000 })
    expect(stepsOf(await connect('GitHub'))).toEqual(['Create an OAuth app in GitHub', 'Paste its keys'])
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
  }, 15000)

  it('signs in at once when the keys are saved already', async () => {
    setClients([clientRow('github', savedKeys)])
    setStatus([{ slug: 'github' }])
    mount()

    fireEvent.click(await screen.findByRole('button', { name: 'Connect GitHub' }))
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('github'))
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})

describe('GitHub with an access token', () => {
  beforeEach(() => setStatus([{ slug: 'github', needsClientConfig: true, accessTokenSupported: true }]))

  async function openToken() {
    mount()
    await setupKnown('github', 'GitHub')
    return connect('GitHub')
  }

  it('offers the token first and the OAuth app beside it', async () => {
    const setup = await openToken()

    expect(within(setup).getByRole('radio', { name: 'Access token' })).toBeChecked()
    expect(stepsOf(setup)).toEqual(['Create a token in GitHub', 'Paste the token'])
    // The names GitHub documents for its form: what to call the token and what it may do.
    const page = new URL(within(setup).getByRole<HTMLAnchorElement>('link', { name: 'Open GitHub' }).href)
    expect(page.origin + page.pathname).toBe('https://github.com/settings/personal-access-tokens/new')
    expect(Object.fromEntries(page.searchParams)).toEqual({ name: 'Kiro Crew', metadata: 'read', contents: 'write', issues: 'write', pull_requests: 'write' })
    expect(within(setup).getByText('Under "Repository access", choose the repositories it may use.')).toBeInTheDocument()
    fireEvent.click(within(setup).getByRole('radio', { name: 'OAuth app' }))
    expect(stepsOf(setup)).toEqual(['Create an OAuth app in GitHub', 'Paste its keys'])
  })

  it('checks and saves the token, leaves the connection to the gateway and opens no browser tab', async () => {
    const setup = await openToken()
    const field = within(setup).getByLabelText('GitHub token')
    expect(field).toHaveAttribute('type', 'password')
    expect(within(setup).getByRole('button', { name: 'Connect' })).toBeDisabled()

    fireEvent.change(field, { target: { value: `  ${TOKEN}  ` } })
    press(setup, 'Connect')
    await waitFor(() => expect(tokens.save).toHaveBeenCalledWith('github', TOKEN))
    await gone()
    // The list is still without the connection here, as it is after a Disconnect in
    // another tab: adding it back would leave an entry with no token.
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
    expect(tabs).toHaveLength(0)
    expect(gateway.connectionsMint).not.toHaveBeenCalled()
    expect(document.body.innerHTML).not.toContain(TOKEN)
  })

  it('checks the connection with a new token although the last one failed too often', async () => {
    const setup = await openToken()
    // What the gateway lists after the save: the count belongs to the entry, not to the token.
    setServers([row('github', { status: 'unknown', probeFailing: true })])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    gateway.mcpProbeOne.mockResolvedValue(row('github'))
    fireEvent.change(within(setup).getByLabelText('GitHub token'), { target: { value: TOKEN } })
    press(setup, 'Connect')

    await waitFor(() => expect(within(card('github')).getByText('Connected')).toBeInTheDocument())
    expect(gateway.mcpResetProbeFailures).toHaveBeenCalledWith('github')
    expect(gateway.mcpProbeOne).toHaveBeenCalledWith('github')
  })

  it('says on the card that a saved token is not in new chats yet', async () => {
    tokens.save.mockResolvedValue({ ok: true, agent_spec_rewritten: false })
    const setup = await openToken()
    fireEvent.change(within(setup).getByLabelText('GitHub token'), { target: { value: TOKEN } })
    press(setup, 'Connect')
    await gone()
    expect(within(card('github')).getByRole('alert')).toHaveTextContent('Saved, but this copy of Kiro Crew could not update the agent config')
  })

  it('says on the card that a copy of the old token is left until a restart', async () => {
    tokens.save.mockResolvedValue({ ok: true, agent_spec_rewritten: true, gateway_restart_required: true })
    const setup = await openToken()
    fireEvent.change(within(setup).getByLabelText('GitHub token'), { target: { value: TOKEN } })
    press(setup, 'Connect')
    await gone()
    expect(within(card('github')).getByRole('alert')).toHaveTextContent('Restart the gateway to remove it')
  })

  it('shows the connection the gateway added with the token', async () => {
    const setup = await openToken()
    tokens.save.mockImplementation(async () => {
      setServers([row('github')])
      setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
      return { ok: true }
    })
    const before = card('github')
    fireEvent.change(within(setup).getByLabelText('GitHub token'), { target: { value: TOKEN } })
    press(setup, 'Connect')
    await gone()
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
    await waitFor(() => expect(within(card('github')).getByTestId('connection-status')).toHaveTextContent('Connected'))
    // The same card, now in the other group and drawn above the ones it passes.
    expect(card('github')).toBe(before)
    expect(card('github')).toHaveClass('relative')
    expect(card('notion')).not.toHaveClass('relative')
  })

  it.each([
    ['invalid_token', 400, 'Paste a new token. GitHub did not accept this one.'],
    ['unreachable', 502, 'Try again in a minute. GitHub did not answer.'],
    ['not_supported', 400, "Use the OAuth app instead. A token can't be saved for GitHub here."],
    ['blocked_by_policy', 403, 'Ask your admin to allow it. Your organization blocks this connection.'],
  ])('says what to do about %s and adds nothing', async (code, status, text) => {
    tokens.save.mockRejectedValue(new ApiError(status, 'refused', JSON.stringify({ error: 'refused', code })))
    const setup = await openToken()
    const field = within(setup).getByLabelText('GitHub token')
    fireEvent.change(field, { target: { value: TOKEN } })
    press(setup, 'Connect')

    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent(text))
    expect(within(setup).queryByRole('button', { name: /Ask the agent/ })).toBeNull()
    expect(field).toHaveValue(TOKEN)
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
    // Typing a new one clears the complaint about the old one.
    fireEvent.change(field, { target: { value: 'another' } })
    expect(within(setup).queryByRole('alert')).toBeNull()
  })

  it('lets a teammate see the steps, but save or delete no token', async () => {
    gateway.viewerOwnerOk.mockResolvedValue(false)
    const setup = await openToken()
    expect(await within(setup).findByTestId('owner-only-notice')).toBeInTheDocument()
    expect(within(setup).getByLabelText('GitHub token')).toBeDisabled()
    expect(within(setup).getByRole('button', { name: 'Connect' })).toBeDisabled()
    fireEvent.click(within(setup).getByRole('radio', { name: 'OAuth app' }))
    expect(within(setup).getByLabelText('Client ID')).toBeDisabled()
    expect(within(setup).getByLabelText('Client secret')).toBeDisabled()
  })

  it('keeps Disconnect the owner\'s where it deletes a saved token', async () => {
    gateway.viewerOwnerOk.mockResolvedValue(false)
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    mount()
    await waitFor(() => expect(within(card('github')).getByTestId('connection-status')).toHaveTextContent('Connected'))
    const menu = await openMenu('github')
    await waitFor(() => expect(within(menu).getByRole('menuitem', { name: 'Disconnect' })).toHaveAttribute('aria-disabled', 'true'))
    fireEvent.keyDown(menu, { key: 'Escape' })
    const panel = await openPanel('github')
    expect(within(panel).getByTestId('owner-only-notice')).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: 'Disconnect' })).toBeDisabled()
  })

  it('replaces a token from the menu, with no way to change keys that do not exist', async () => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    mount()
    await waitFor(() => expect(within(card('github')).getByTestId('connection-status')).toHaveTextContent('Connected'))

    const menu = await openMenu('github')
    expect(within(menu).queryByRole('menuitem', { name: 'Change keys' })).toBeNull()
    expect(within(menu).queryByRole('menuitem', { name: 'Reconnect' })).toBeNull()
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Change token' }))
    const setup = await dialog()
    expect(setup).toHaveTextContent('Change GitHub token')
    expect(within(setup).queryByRole('radio')).toBeNull()
  })
})

describe('GitHub with saved OAuth app keys', () => {
  it('keeps the access token as the other way in, and opens on it', async () => {
    setClients([clientRow('github', savedKeys)])
    setStatus([{ slug: 'github', accessTokenSupported: true }])
    mount()
    fireEvent.click(await within(await waitFor(() => card('github'))).findByRole('button', { name: 'Use an access token' }))
    const setup = await dialog()
    expect(stepsOf(setup)).toEqual(['Create a token in GitHub', 'Paste the token'])
    expect(within(setup).queryByRole('radio')).toBeNull()
  })

  it('is not offered twice while Connect opens the dialog that offers it', async () => {
    setStatus([{ slug: 'github', needsClientConfig: true, accessTokenSupported: true }])
    mount()
    await setupKnown('github', 'GitHub')
    expect(within(card('github')).queryByRole('button', { name: 'Use an access token' })).toBeNull()
  })
})

describe('GitHub with the app Kiro Crew ships', () => {
  beforeEach(() => {
    setClients([clientRow('github', { source: 'registry', configured: true })])
    setStatus([{ slug: 'github', accessTokenSupported: true }])
  })

  it('connects in one press', async () => {
    mount()
    await waitFor(() => expect(within(card('github')).getByRole('button', { name: 'Use an access token' })).toBeInTheDocument())
    fireEvent.click(within(card('github')).getByRole('button', { name: 'Connect GitHub' }))

    expect(tabs).toHaveLength(1)
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('github'))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('keeps the access token as the other way in, and asks for no keys', async () => {
    mount()
    fireEvent.click(await within(await waitFor(() => card('github'))).findByRole('button', { name: 'Use an access token' }))
    const setup = await dialog()
    expect(stepsOf(setup)).toEqual(['Create a token in GitHub', 'Paste the token'])
    expect(within(setup).queryByRole('radio')).toBeNull()
  })

  it('offers no Change keys on a connected card: there are none', async () => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, accessTokenSupported: true }])
    mount()
    await waitFor(() => expect(within(card('github')).getByTestId('connection-status')).toHaveTextContent('Connected'))
    expect(within(await openMenu('github')).queryByRole('menuitem', { name: 'Change keys' })).toBeNull()
  })
})

describe('Asana', () => {
  it('names the kind of app its form asks for', async () => {
    mount()
    await setupKnown('asana', 'Asana')
    const setup = await connect('Asana')
    expect(stepsOf(setup)).toEqual(['Create an MCP app in Asana', 'Paste its keys'])
    expect(setup).toHaveTextContent('App typeMCP app')
    expect(setup).toHaveTextContent('Redirect URLhttp://127.0.0.1:48101/asana/callback')
  })
})

describe('Slack', () => {
  beforeEach(() => {
    setClients([clientRow('slack', savedKeys)])
    setStatus([{ slug: 'slack', needsCrewSignIn: true }])
  })

  async function openSlack() {
    mount()
    await setupKnown('slack', 'Slack')
    return connect('Slack')
  }

  it('has one step with one button for each of the two settings, and leaves both as they are', async () => {
    const setup = await openSlack()
    expect(stepsOf(setup)).toEqual(['Let Kiro Crew keep the Slack sign-in', 'Run your chats on Kiro Agent'])
    expect(within(setup).queryByRole('switch')).toBeNull()
    expect(within(setup).getByRole('link', { name: 'Open Kiro Crew sign-in setting' }).getAttribute('href')).toContain('/settings/')
    expect(within(setup).getByRole('link', { name: 'Open Agent Harness' })).toHaveAttribute('href', '/settings/agent')
    expect(readPreviewFlag(PREVIEW_CREW_OAUTH)).toBe(false)
  })

  it('signs in once the setting is on', async () => {
    const setup = await openSlack()
    // Turned on in another tab since the page read it.
    setStatus([{ slug: 'slack' }])
    press(setup, 'Sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('slack'))
    await gone()
  })

  it('says what is still off instead of signing in, and closes the blank tab', async () => {
    const setup = await openSlack()
    expect(within(setup).queryByRole('alert')).toBeNull()
    press(setup, 'Sign in')

    // The gateway says that one of the two is missing, not which, so both steps say so.
    await waitFor(() => expect(within(setup).getAllByRole('alert').map(el => el.textContent)).toEqual([
      expect.stringContaining('make sure it is on'), expect.stringContaining('choose Kiro Agent'),
    ]))
    expect(gateway.connectionsMint).not.toHaveBeenCalled()
    expect(tabs[0].closed).toBe(true)
    expect(readPreviewFlag(PREVIEW_CREW_OAUTH)).toBe(false)
  })

  it('reconnects through the same steps when Kiro Crew\'s own sign-in was turned off since', async () => {
    setServers([row('slack', { status: 'needs_auth' })])
    setStatus([{ slug: 'slack', status: 'connected', grantPresent: true, crewMintRefused: 'sign_in_off' }])
    mount()
    await waitFor(() => expect(within(card('slack')).getByTestId('connection-status')).toHaveTextContent('Signed in'))
    fireEvent.click(within(await openMenu('slack')).getByRole('menuitem', { name: 'Reconnect' }))

    const setup = await dialog()
    expect(stepsOf(setup)).toEqual(['Let Kiro Crew keep the Slack sign-in', 'Run your chats on Kiro Agent'])
    expect(tabs).toHaveLength(0)
    expect(gateway.connectionsMint).not.toHaveBeenCalled()
  })
})

describe('Google', () => {
  async function openGoogle() {
    mount()
    await setupKnown('gmail', 'Google')
    return connect('Google')
  }

  it('asks once for all products: pick them, copy every address together, paste one set of keys', async () => {
    const setup = await openGoogle()
    expect(stepsOf(setup)).toEqual(['Pick what to connect', 'Create an OAuth client in Google', 'Paste its keys'])
    expect(within(setup).getAllByRole('checkbox', { checked: true })).toHaveLength(3)
    // Where to create it, and what to choose there.
    expect(within(setup).getByRole('link', { name: 'Open Google' })).toHaveAttribute('href', 'https://console.cloud.google.com/auth/clients/create')
    for (const words of ['Web application', 'Authorized redirect URIs', 'Use this client for an AI-powered agent']) expect(setup).toHaveTextContent(words)
    expect(within(setup).getByRole('link', { name: 'Open guide' })).toBeInTheDocument()

    fireEvent.click(within(setup).getByRole('checkbox', { name: 'Docs' }))
    // Every product the save reaches, picked or not: Google refuses an address
    // that was not registered when the product is connected later.
    const addresses = GOOGLE.map(slug => `http://127.0.0.1:48101/${slug}/callback`)
    press(setup, 'Copy 6 redirect addresses')
    await waitFor(() => expect(copyToClipboard).toHaveBeenCalledTimes(1))
    expect(copyToClipboard.mock.calls[0][0].split('\n').sort()).toEqual([...addresses].sort())

    type(setup, 'Client ID', 'one-id')
    type(setup, 'Client secret', 'one-secret')
    press(setup, 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('gmail'))
    expect(gateway.connectionsOAuthClientSave.mock.calls.map(([slug]) => slug).sort()).toEqual([...GOOGLE].sort())
    // One tab for one press; the other products wait for theirs.
    expect(tabs).toHaveLength(1)
    expect(gateway.connectionsMint).toHaveBeenCalledTimes(1)
  })

  it('shows the addresses to select by hand when the browser refuses the copy', async () => {
    copyToClipboard.mockResolvedValue(false)
    const setup = await openGoogle()
    expect(within(setup).queryByRole('textbox', { name: 'Select the text and copy it yourself.' })).toBeNull()
    press(setup, 'Copy 6 redirect addresses')
    const field = await within(setup).findByRole<HTMLTextAreaElement>('textbox', { name: 'Select the text and copy it yourself.' })
    expect(field).toHaveAttribute('readonly')
    expect(field.value).toContain('http://127.0.0.1:48101/gmail/callback')
    expect(field.value).toBe(copyToClipboard.mock.calls[0][0])
  })

  it('signs in again to the product that asks for it, with nothing to pick', async () => {
    setServers([row('gmail', { status: 'needs_auth' })])
    setStatus(GOOGLE.map(slug => ({ slug, needsClientConfig: true })))
    mount()
    fireEvent.click(await waitFor(() => within(card('gmail')).getByRole('button', { name: 'Sign in to Google' })))
    await waitFor(() => within(screen.getByRole('dialog')).getByLabelText('Client ID'))
    const setup = await dialog()
    expect(setup).toHaveTextContent('Connect Gmail')
    expect(stepsOf(setup)).toEqual(['Create an OAuth client in Google', 'Paste its keys'])
    type(setup, 'Client ID', 'one-id')
    type(setup, 'Client secret', 'one-secret')
    press(setup, 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('gmail'))
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
  })

  it('asks for the secret again when a picked product has no keys yet, and saves the pair there', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, slug === 'gmail' ? savedKeys : {})))
    setServers([row('gmail')])
    setStatus(GOOGLE.map(slug => slug === 'gmail'
      ? { slug, status: 'connected' as const, grantPresent: true } : { slug, needsClientConfig: true }))
    mount()
    await waitFor(() => expect(within(card('gmail')).getByTestId('connection-status')).toHaveTextContent('Connected'))
    fireEvent.click(within(await openMenu('gmail')).getByRole('menuitem', { name: 'Choose products' }))
    const setup = await dialog()
    fireEvent.click(within(setup).getByRole('checkbox', { name: 'Drive' }))
    const save = within(setup).getByRole('button', { name: 'Save and sign in' })
    expect(save).toBeDisabled()
    expect(setup).toHaveTextContent('Enter the secret too.')
    type(setup, 'Client secret', 'one-secret')
    expect(save).toBeEnabled()
    fireEvent.click(save)
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('google-drive'))
    expect(gateway.connectionsOAuthClientSave).toHaveBeenCalledWith('google-drive', { client_id: 'saved-id', client_secret: 'one-secret' })
  })

  it('leads to the keys a product has of its own while no product is connected', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, slug === 'google-drive'
      ? { client_id: 'drive-id', client_id_source: 'env' } : savedKeys)))
    setStatus(GOOGLE.map(slug => ({ slug })))
    mount()
    const setup = await connect('Google')
    // Half its pair is set by the environment, so the shared keys never reach it.
    expect(within(setup).getByRole('checkbox', { name: 'Drive' })).toBeDisabled()
    expect(within(setup).getByRole('checkbox', { name: 'Drive' })).not.toBeChecked()
    press(setup, 'Change Google Drive keys')
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent('Change Google Drive keys'))
    expect(within(screen.getByRole('dialog')).getByLabelText('Client ID')).toHaveValue('drive-id')
  })

  it('edits the keys a product has of its own, although it was asked to sign in before they were read', async () => {
    const saved = deferred<unknown>()
    gateway.connectionsOAuthClients.mockReturnValue(saved.promise)
    setServers([row('google-drive', { status: 'needs_auth' })])
    setStatus(GOOGLE.map(slug => ({ slug, needsClientConfig: slug === 'google-drive' })))
    mount()
    fireEvent.click(await waitFor(() => within(card('google-drive')).getByRole('button', { name: 'Sign in to Google' })))
    await act(async () => {
      saved.resolve({ schema_version: 1, clients: GOOGLE.map(slug => clientRow(slug, slug === 'google-drive' ? { ...savedKeys, client_id: 'drive-id', client_secret_set: false, configured: false } : savedKeys)) })
    })
    // The form stands in for the placeholder, so the dialog is a new one.
    await waitFor(() => expect(within(screen.getByRole('dialog')).getByLabelText('Client ID')).toHaveValue('drive-id'))
    const setup = screen.getByRole('dialog')
    expect(setup).toHaveTextContent('Google Drive')
    type(setup, 'Client secret', 'drive-secret')
    press(setup, 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('google-drive'))
    // The keys the other five products share stay as they are.
    expect(gateway.connectionsOAuthClientSave.mock.calls.map(([slug]) => slug)).toEqual(['google-drive'])
  })

  it('picks the keys to edit from a list read for this opening, not from one read before', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setServers([row('google-drive', { status: 'needs_auth' })])
    setStatus(GOOGLE.map(slug => ({ slug, needsClientConfig: slug === 'google-drive' })))
    const { queryClient } = mount()
    // Read while Drive still shared the keys; another tab gave it its own since.
    queryClient.setQueryData(OAUTH_CLIENTS_QUERY_KEY, await gateway.connectionsOAuthClients())
    const saved = deferred<unknown>()
    gateway.connectionsOAuthClients.mockReturnValue(saved.promise)
    fireEvent.click(await waitFor(() => within(card('google-drive')).getByRole('button', { name: 'Sign in to Google' })))
    expect(within(await screen.findByRole('dialog')).queryByLabelText('Client ID')).toBeNull()
    await act(async () => {
      saved.resolve({ schema_version: 1, clients: GOOGLE.map(slug => clientRow(slug, slug === 'google-drive' ? { ...savedKeys, client_id: 'drive-id', client_secret_set: false, configured: false } : savedKeys)) })
    })
    await waitFor(() => expect(within(screen.getByRole('dialog')).getByLabelText('Client ID')).toHaveValue('drive-id'))
  })

  it('picks no keys to edit while the list cannot be read for this opening', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setServers([row('google-drive', { status: 'needs_auth' })])
    setStatus(GOOGLE.map(slug => ({ slug, needsClientConfig: slug === 'google-drive' })))
    const { queryClient } = mount()
    queryClient.setQueryData(OAUTH_CLIENTS_QUERY_KEY, await gateway.connectionsOAuthClients())
    gateway.connectionsOAuthClients.mockRejectedValue(new ApiError(503, 'config is busy', ''))
    fireEvent.click(await waitFor(() => within(card('google-drive')).getByRole('button', { name: 'Sign in to Google' })))
    const setup = await dialog()
    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent('config is busy'))
    expect(within(setup).queryByLabelText('Client ID')).toBeNull()
  })

  it('neither removes nor asks for keys while the list cannot be read for this opening', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setStatus(GOOGLE.map(slug => ({ slug })))
    const { queryClient } = mount()
    queryClient.setQueryData(OAUTH_CLIENTS_QUERY_KEY, await gateway.connectionsOAuthClients())
    const change = await within(await waitFor(() => card('gmail'))).findByRole('button', { name: 'Change keys' })
    gateway.connectionsOAuthClients.mockRejectedValue(new ApiError(503, 'config is busy', ''))
    for (const open of [() => fireEvent.click(change), () => { void connect('Google') }]) {
      open()
      const setup = await dialog()
      await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent('config is busy'))
      expect(within(setup).getAllByRole('button').map(button => button.textContent || button.getAttribute('aria-label'))).toEqual(['Close', 'Ask the agent', 'Cancel'])
      press(setup, 'Cancel')
      await gone()
    }
  })

  it('waits for the network before it decides whether the keys are asked for', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setStatus(GOOGLE.map(slug => ({ slug })))
    const { queryClient } = mount()
    queryClient.setQueryData(OAUTH_CLIENTS_QUERY_KEY, await gateway.connectionsOAuthClients())
    // Another tab removes the keys while this one is offline.
    setClients(GOOGLE.map(slug => clientRow(slug)))
    onlineManager.setOnline(false)
    try {
      fireEvent.click(await within(await waitFor(() => card('gmail'))).findByRole('button', { name: 'Connect Google' }))
      const setup = await screen.findByRole('dialog')
      expect(within(setup).getAllByRole('button').map(button => button.textContent || button.getAttribute('aria-label'))).toEqual(['Close', 'Cancel'])
    } finally {
      act(() => onlineManager.setOnline(true))
    }
    expect(stepsOf(await dialog())).toContain('Paste its keys')
  })

  it('leaves a missed product alone once it has keys of its own', async () => {
    const rows = (ids: Record<string, string>) => setClients(GOOGLE.map(slug => clientRow(slug, { ...savedKeys, client_id: ids[slug] ?? 'second-id' })))
    rows(Object.fromEntries(GOOGLE.map(slug => [slug, 'first-id'])))
    setStatus(GOOGLE.map(slug => ({ slug })))
    mount()
    const changeKeys = async () => {
      fireEvent.click(await within(await waitFor(() => card('gmail'))).findByRole('button', { name: 'Change keys' }))
      return dialog()
    }
    const setup = await changeKeys()
    type(setup, 'Client ID', 'second-id')
    type(setup, 'Client secret', 'second-secret')
    gateway.connectionsOAuthClientSave.mockImplementation(async (slug: string) => {
      if (slug === 'google-drive') throw new ApiError(500, 'disk full', '')
      return { ok: true }
    })
    rows({ 'google-drive': 'first-id' })
    press(setup, 'Save and sign in')
    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent('Not saved on Google Drive'))
    press(setup, 'Cancel')
    await gone()

    gateway.connectionsOAuthClientSave.mockReset()
    gateway.connectionsOAuthClientSave.mockResolvedValue({ ok: true })
    // Another tab gives Drive its own keys meanwhile.
    rows({ 'google-drive': 'drive-id' })
    press(await changeKeys(), 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsOAuthClientSave.mock.calls.map(([slug]) => slug)).toContain('google-calendar'))
    await gone()
    expect(gateway.connectionsOAuthClientSave.mock.calls.map(([slug]) => slug)).not.toContain('google-drive')
  })

  it('goes on with a save that missed a product after the dialog was closed', async () => {
    const pair = (id: string) => ({ ...savedKeys, client_id: id })
    setClients(GOOGLE.map(slug => clientRow(slug, pair('first-id'))))
    setStatus(GOOGLE.map(slug => ({ slug })))
    mount()
    const changeKeys = async () => {
      fireEvent.click(await within(await waitFor(() => card('gmail'))).findByRole('button', { name: 'Change keys' }))
      return dialog()
    }
    const setup = await changeKeys()
    type(setup, 'Client ID', 'second-id')
    type(setup, 'Client secret', 'second-secret')
    gateway.connectionsOAuthClientSave.mockImplementation(async (slug: string) => {
      if (slug === 'google-drive') throw new ApiError(500, 'disk full', '')
      return { ok: true }
    })
    setClients(GOOGLE.map(slug => clientRow(slug, pair(slug === 'google-drive' ? 'first-id' : 'second-id'))))
    press(setup, 'Save and sign in')
    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent('Not saved on Google Drive'))
    press(setup, 'Cancel')
    await gone()

    gateway.connectionsOAuthClientSave.mockReset()
    gateway.connectionsOAuthClientSave.mockResolvedValue({ ok: true })
    press(await changeKeys(), 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsOAuthClientSave.mock.calls.map(([slug]) => slug)).toContain('google-drive'))
  })

  it('keeps the products still to sign in to when another provider is cancelled', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setStatus(GOOGLE.map(slug => ({ slug })))
    const { queryClient } = mount()
    press(await connect('Google'), 'Sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('gmail'))
    setServers([row('gmail')])
    setStatus(GOOGLE.map(slug => ({ slug, ...(slug === 'gmail' ? { status: 'connected' as const, grantPresent: true, mintGranted: true } : {}) })))
    gateway.connectionsMintState.mockResolvedValue({ slug: 'gmail', state: 'granted', token: 'tok-gmail' })
    await act(async () => {
      await Promise.all([['mcp-servers'], ['connections-status']].map(queryKey => queryClient.invalidateQueries({ queryKey })))
    })
    await waitFor(() => expect(card('gmail')).toHaveTextContent('Next: Drive'), { timeout: 8000 })

    gateway.connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting', token: 'tok-notion' })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Connect Notion' }))
    fireEvent.click(await within(card('notion')).findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(gateway.connectionsCancel).toHaveBeenCalled())
    expect(card('gmail')).toHaveTextContent('Next: Drive')
  }, 20000)

  it('offers the next product only once the one that failed is signed in', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setStatus(GOOGLE.map(slug => ({ slug })))
    gateway.connectionsMint.mockRejectedValueOnce(new ApiError(502, 'mint refused', ''))
    const { queryClient } = mount()
    press(await connect('Google'), 'Sign in')
    await waitFor(() => expect(within(card('gmail')).getByRole('alert')).toBeInTheDocument())
    expect(card('gmail')).not.toHaveTextContent('Next:')

    fireEvent.click(within(card('gmail')).getByRole('button', { name: /Google/ }))
    press(await dialog(), 'Sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledTimes(2))
    setServers([row('gmail')])
    setStatus(GOOGLE.map(slug => ({ slug, ...(slug === 'gmail' ? { status: 'connected' as const, grantPresent: true, mintGranted: true } : {}) })))
    gateway.connectionsMintState.mockResolvedValue({ slug: 'gmail', state: 'granted', token: 'tok-gmail' })
    await act(async () => {
      await Promise.all([['mcp-servers'], ['connections-status']].map(queryKey => queryClient.invalidateQueries({ queryKey })))
    })
    await waitFor(() => expect(card('gmail')).toHaveTextContent('Next: Drive'), { timeout: 8000 })
  }, 20000)

  it('offers the next product whatever another one said before', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setStatus(GOOGLE.map(slug => ({ slug })))
    gateway.connectionsMint.mockRejectedValueOnce(new ApiError(502, 'mint refused', ''))
    const { queryClient } = mount()
    const only = async (...left: string[]) => {
      const setup = await connect('Google')
      for (const name of left) fireEvent.click(within(setup).getByRole('checkbox', { name }))
      press(setup, 'Sign in')
    }
    await only('Gmail', 'Drive')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('google-calendar'))
    await waitFor(() => expect(within(card('gmail')).getByRole('alert')).toBeInTheDocument())

    await only('Calendar')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('gmail'))
    setServers([row('gmail')])
    setStatus(GOOGLE.map(slug => ({ slug, ...(slug === 'gmail' ? { status: 'connected' as const, grantPresent: true, mintGranted: true } : {}) })))
    gateway.connectionsMintState.mockResolvedValue({ slug: 'gmail', state: 'granted', token: 'tok-gmail' })
    await act(async () => {
      await Promise.all([['mcp-servers'], ['connections-status']].map(queryKey => queryClient.invalidateQueries({ queryKey })))
    })
    await waitFor(() => expect(card('gmail')).toHaveTextContent('Next: Drive'), { timeout: 8000 })
    expect(within(card('gmail')).getByRole('alert')).toHaveTextContent('mint refused')
  }, 20000)

  it('walks through the picked products one press at a time, and stops when asked', async () => {
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setStatus(GOOGLE.map(slug => ({ slug })))
    const { queryClient } = mount()
    const setup = await connect('Google')
    expect(stepsOf(setup)).toEqual(['Pick what to connect'])
    press(setup, 'Sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('gmail'))

    const finish = async (slug: string) => {
      setServers([...(gateway.mcpServers.getMockImplementation() ? await gateway.mcpServers() : []), row(slug)])
      setStatus(GOOGLE.map(item => ({ slug: item, ...(item === slug ? { status: 'connected' as const, grantPresent: true, mintGranted: true } : {}) })))
      gateway.connectionsMintState.mockResolvedValue({ slug, state: 'granted', token: `tok-${slug}` })
      await act(async () => {
        await Promise.all([['mcp-servers'], ['connections-status']].map(queryKey => queryClient.invalidateQueries({ queryKey })))
      })
    }
    await finish('gmail')
    await waitFor(() => expect(card('gmail')).toHaveTextContent('Next: Drive'), { timeout: 8000 })
    press(card('gmail'), 'Continue')
    expect(tabs).toHaveLength(2)
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('google-drive'))

    await finish('google-drive')
    await waitFor(() => expect(card('gmail')).toHaveTextContent('Next: Calendar'), { timeout: 8000 })
    press(card('gmail'), 'Not now')
    expect(card('gmail')).not.toHaveTextContent('Next:')
    expect(tabs).toHaveLength(2)
  }, 25000)

  it('adds a product later from the menu, with the ones in use fixed', async () => {
    setServers([row('gmail')])
    setClients(GOOGLE.map(slug => clientRow(slug, savedKeys)))
    setStatus([{ slug: 'gmail', status: 'connected', grantPresent: true }])
    mount()
    await waitFor(() => expect(within(card('gmail')).getByTestId('connection-status')).toHaveTextContent('Connected'))

    fireEvent.click(within(await openMenu('gmail')).getByRole('menuitem', { name: 'Choose products' }))
    const setup = await dialog()
    expect(within(setup).getByRole('checkbox', { name: 'Gmail' })).toBeChecked()
    expect(within(setup).getByRole('checkbox', { name: 'Gmail' })).toBeDisabled()
    expect(within(setup).getByRole('button', { name: 'Sign in' })).toBeDisabled()
    fireEvent.click(within(setup).getByRole('checkbox', { name: 'Sheets' }))
    press(setup, 'Sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('google-sheets'))
  })
})

describe('Keys that are saved while nothing is connected', () => {
  it.each([['github', 'GitHub'], ['gmail', 'Google']])('can be corrected from the card: %s', async (slug, name) => {
    setClients(['github', ...GOOGLE].map(item => clientRow(item, savedKeys)))
    setStatus([])
    mount()
    const button = await waitFor(() => within(card(slug)).getByRole('button', { name: 'Change keys' }))
    // A press focuses the button in a browser; jsdom leaves that to the test.
    button.focus()
    fireEvent.click(button)
    const setup = await dialog()
    expect(setup).toHaveTextContent(`Change ${name} keys`)
    expect(within(setup).getByLabelText('Client ID')).toHaveValue('saved-id')
    press(setup, 'Cancel')
    await gone()
    await waitFor(() => expect(button).toHaveFocus())
  })
})

describe('Change keys', () => {
  beforeEach(() => {
    setServers([row('github')])
    setClients([clientRow('github', savedKeys)])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true }])
  })

  async function openKeys() {
    mount()
    await waitFor(() => expect(within(card('github')).getByTestId('connection-status')).toHaveTextContent('Connected'))
    const item = await waitFor(async () => within(await openMenu('github')).getByRole('menuitem', { name: 'Change keys' }))
    fireEvent.click(item)
    return dialog()
  }

  it('shows that a secret is saved without showing it, and signs in with the new pair', async () => {
    const setup = await openKeys()
    expect(within(setup).getByLabelText('Client ID')).toHaveValue('saved-id')
    expect(within(setup).getByLabelText('Client secret')).toHaveValue('')
    expect(within(setup).getByLabelText('Client secret')).toHaveAttribute('placeholder', 'Saved. Paste to replace.')
    expect(within(setup).getByRole('button', { name: 'Save and sign in' })).toBeDisabled()

    type(setup, 'Client secret', 'new-secret')
    press(setup, 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('github'))
    expect(gateway.connectionsOAuthClientSave).toHaveBeenCalledWith('github', { client_id: 'saved-id', client_secret: 'new-secret' })
    // A new sign-in on the entry that is there, never a second entry.
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
  })

  it('opens from the panel too, and gives focus back to the button there', async () => {
    mount()
    const button = await waitFor(async () => within(await openPanel('github')).getByRole('button', { name: 'Change keys' }))
    button.focus()
    fireEvent.click(button)
    press(await dialog(), 'Cancel')
    await gone()
    await waitFor(() => expect(button).toHaveFocus())
  })

  it('removes the keys only after a confirm of its own', async () => {
    const setup = await openKeys()
    press(setup, 'Remove keys')
    const confirm = await waitFor(() => {
      const open = screen.getAllByRole('dialog', { hidden: true })
      expect(open.length).toBeGreaterThan(1)
      return open[open.length - 1]
    })
    expect(gateway.connectionsOAuthClientDelete).not.toHaveBeenCalled()
    expect(confirm).toHaveTextContent('Remove GitHub keys?')
    expect(confirm).toHaveTextContent('GitHub cannot connect until you add them again.')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remove keys' }))
    await waitFor(() => expect(gateway.connectionsOAuthClientDelete).toHaveBeenCalledWith('github'))
  })

  it('ends a sign-in the new keys made stale, before the next status read', async () => {
    setStatus([{ slug: 'github', status: 'awaiting_consent' }])
    gateway.connectionsMintState.mockResolvedValue({ slug: 'github', state: 'idle' })
    mount()
    await waitFor(() => expect(card('github')).toHaveAttribute('data-state', 'waiting-for-approval'))
    fireEvent.click(within(await openMenu('github')).getByRole('menuitem', { name: 'Change keys' }))
    const setup = await dialog()
    // The re-read hangs, so only dropping the cached verdict can end the wait, and
    // the mint that follows never answers.
    gateway.connectionsStatus.mockReturnValue(deferred<never>().promise)
    gateway.mcpCustomGet.mockReturnValue(deferred<never>().promise)
    type(setup, 'Client secret', 'new-secret')
    press(setup, 'Save and sign in')
    await waitFor(() => expect(card('github')).not.toHaveAttribute('data-state', 'waiting-for-approval'))
  })
})

describe('a link that names a set of keys', () => {
  const anchorOf = (slug: string) => screen.getByRole('dialog').querySelector(`[data-setting-id="connections-oauth-client-${slug}"]`)

  it.each([
    ['github', 'Connect GitHub', 'github'],
    ['gmail', 'Connect Google', 'google'],
  ])('opens the dialog that asks for them: %s', async (slug, title, anchor) => {
    setStatus([{ slug: 'github', needsClientConfig: true, accessTokenSupported: true }])
    mount({ route: `/settings/connections?highlight=connections.oauth-client-${slug}` })
    expect(await dialog()).toHaveTextContent(title)
    expect(anchorOf(anchor)).not.toBeNull()
  })

  it('offers to change the ones that are saved, and opens once per link', async () => {
    setClients([clientRow('github', savedKeys)])
    const { queryClient } = mount({ route: '/settings/connections?highlight=connections.oauth-client-github' })
    const setup = await dialog()
    expect(setup).toHaveTextContent('Change GitHub keys')
    expect(anchorOf('github')).not.toBeNull()
    press(setup, 'Cancel')
    await gone()
    setClients([clientRow('github', { ...savedKeys, client_id: 'other' })])
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['connections', 'oauth-clients'] }) })
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})
