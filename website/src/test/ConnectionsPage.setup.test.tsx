// The setup dialog behind Connect, for the providers that need something from the
// user first: an access token or an OAuth app for GitHub, one set of keys for the
// six Google products, an app for Asana, a kept sign-in for Slack. The filled-in
// Slack form is in ConnectionsPage.createApp.test.tsx.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

vi.mock('../api/client', async () => (await import('./ConnectionsPage.apiMock')).clientModule)
vi.mock('../pages/connections/connectionsPageApi', async () => ({
  ...await vi.importActual<typeof import('../pages/connections/connectionsPageApi')>('../pages/connections/connectionsPageApi'),
  saveAccessToken: (slug: string, token: string) => tokens.save(slug, token),
  removeAccessToken: (slug: string) => tokens.remove(slug),
}))
const copyToClipboard = vi.fn()
vi.mock('../utils/clipboard', () => ({ copyToClipboard: (value: string) => copyToClipboard(value) }))

import { CONNECTION_PROVIDERS } from '../pages/connections/registry'
import { isGoogleSlug } from '../pages/connections/connectionsLinks'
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

  it('checks and saves the token, adds the connection and opens no browser tab', async () => {
    const setup = await openToken()
    const field = within(setup).getByLabelText('GitHub token')
    expect(field).toHaveAttribute('type', 'password')
    expect(within(setup).getByRole('button', { name: 'Connect' })).toBeDisabled()

    fireEvent.change(field, { target: { value: `  ${TOKEN}  ` } })
    press(setup, 'Connect')
    await waitFor(() => expect(tokens.save).toHaveBeenCalledWith('github', TOKEN))
    await waitFor(() => expect(gateway.mcpCustomAdd).toHaveBeenCalledWith({ github: expect.objectContaining({ url: urlOf('github') }) }, true))
    await gone()
    expect(tabs).toHaveLength(0)
    expect(gateway.connectionsMint).not.toHaveBeenCalled()
    expect(document.body.innerHTML).not.toContain(TOKEN)
  })

  it('adds no second entry when the gateway added it with the token', async () => {
    const setup = await openToken()
    tokens.save.mockImplementation(async () => {
      setServers([row('github')])
      setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
      return { ok: true }
    })
    fireEvent.change(within(setup).getByLabelText('GitHub token'), { target: { value: TOKEN } })
    press(setup, 'Connect')
    await gone()
    expect(gateway.mcpCustomAdd).not.toHaveBeenCalled()
    await waitFor(() => expect(within(card('github')).getByTestId('connection-status')).toHaveTextContent('Connected'))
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

  it('opens the sign-in setting from the first step and leaves the setting as it is', async () => {
    const setup = await openSlack()
    const [first] = stepsOf(setup)
    expect(first).toBe('Let Kiro Crew keep the Slack sign-in')
    expect(within(setup).queryByRole('switch')).toBeNull()
    expect(within(setup).getByRole('link', { name: 'Open Kiro Crew sign-in setting' }).getAttribute('href')).toContain('/settings/')
    expect(within(setup).getByRole('link', { name: 'Settings → Agent Harness' })).toHaveAttribute('href', '/settings/agent')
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

    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent('make sure it is on'))
    expect(gateway.connectionsMint).not.toHaveBeenCalled()
    expect(tabs[0].closed).toBe(true)
    expect(readPreviewFlag(PREVIEW_CREW_OAUTH)).toBe(false)
  })

  it('reconnects through the same step when Kiro Crew\'s own sign-in was turned off since', async () => {
    setServers([row('slack', { status: 'needs_auth' })])
    setStatus([{ slug: 'slack', status: 'connected', grantPresent: true, crewMintRefused: 'sign_in_off' }])
    mount()
    await waitFor(() => expect(within(card('slack')).getByTestId('connection-status')).toHaveTextContent('Signed in'))
    fireEvent.click(within(await openMenu('slack')).getByRole('menuitem', { name: 'Reconnect' }))

    const setup = await dialog()
    expect(stepsOf(setup)).toEqual(['Let Kiro Crew keep the Slack sign-in'])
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

    fireEvent.click(within(setup).getByRole('checkbox', { name: 'Docs' }))
    press(setup, 'Copy 4 redirect addresses')
    await waitFor(() => expect(copyToClipboard).toHaveBeenCalledTimes(1))
    expect(copyToClipboard.mock.calls[0][0].split('\n').sort()).toEqual(
      ['gmail', 'google-calendar', 'google-docs', 'google-drive'].map(slug => `http://127.0.0.1:48101/${slug}/callback`),
    )

    type(setup, 'Client ID', 'one-id')
    type(setup, 'Client secret', 'one-secret')
    press(setup, 'Save and sign in')
    await waitFor(() => expect(gateway.connectionsMint).toHaveBeenCalledWith('gmail'))
    expect(gateway.connectionsOAuthClientSave.mock.calls.map(([slug]) => slug).sort()).toEqual([...GOOGLE].sort())
    // One tab for one press; the other products wait for theirs.
    expect(tabs).toHaveLength(1)
    expect(gateway.connectionsMint).toHaveBeenCalledTimes(1)
  })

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
