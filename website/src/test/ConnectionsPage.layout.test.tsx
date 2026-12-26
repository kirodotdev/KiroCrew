// The Connections page as a user sees it: two groups of cards, one status word per
// connection, a panel for each and a Disconnect that works in every state. The
// sign-in itself is in ConnectionsPage.coverage.connect.test.tsx, and the dialogs
// that set a provider up are in ConnectionsPage.setup.test.tsx.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

let phone = false
vi.mock('../api/client', async () => (await import('./ConnectionsPage.apiMock')).clientModule)
vi.mock('../pages/connections/connectionsPageApi', async () => ({
  ...await vi.importActual<typeof import('../pages/connections/connectionsPageApi')>('../pages/connections/connectionsPageApi'),
  removeAccessToken: (slug: string) => tokens.remove(slug),
}))
vi.mock('../hooks/useIsMobile', async () => ({
  ...await vi.importActual<typeof import('../hooks/useIsMobile')>('../hooks/useIsMobile'),
  useIsMobile: () => phone,
}))

import { CONNECTION_PROVIDERS } from '../pages/connections/registry'
import { gateway, setGatewayDefaults, setServers, setStatus, tokens } from './ConnectionsPage.apiMock'
import { banner, card, deferred, dialog, mount, openMenu, openPanel, panel, server } from './ConnectionsPage.coverageTestUtils'

const urlOf = (slug: string) => CONNECTION_PROVIDERS.find(provider => provider.slug === slug)!.mcp_url
const row = (slug: string, over: Parameters<typeof server>[0] & { policyBlocked?: string } = {}) =>
  ({ ...server({ name: slug, url: urlOf(slug) }), ...over })
const statusOf = (slug: string) => within(card(slug)).getByTestId('connection-status')
const shown = () => Array.from(document.querySelectorAll<HTMLElement>('article[data-state]')).filter(el => !el.closest('[hidden]'))
const group = (name: string) => screen.queryByRole('heading', { level: 3, name: new RegExp(`^${name}`) })
/** One card per provider, and one for the six Google products. */
const CARDS = CONNECTION_PROVIDERS.length - 5

beforeEach(() => {
  phone = false
  vi.resetAllMocks()
  setGatewayDefaults()
})

describe('the two groups', () => {
  it('lists every service under Available while nothing is connected, each with one Connect button', async () => {
    mount()

    await waitFor(() => expect(shown()).toHaveLength(CARDS))
    expect(group('Your connections')).toBeNull()
    expect(group('Available')).toHaveTextContent(`Available ${CARDS}`)
    for (const el of shown()) {
      expect(within(el).getAllByRole('button', { name: /^Connect / })).toHaveLength(1)
      expect(within(el).queryByTestId('connection-status')).toBeNull()
    }
    // Withheld by the launch gate, so it is on no card.
    expect(screen.queryByRole('heading', { name: 'Superhuman Mail' })).toBeNull()
  })

  it('moves a connected service to Your connections, with its status, Manage and a menu', async () => {
    setServers([row('notion')])
    mount()

    await waitFor(() => expect(group('Your connections')).toHaveTextContent('Your connections 1'))
    expect(group('Available')).toHaveTextContent(`Available ${CARDS - 1}`)
    expect(statusOf('notion')).toHaveTextContent('Connected')
    expect(within(card('notion')).getAllByRole('button').map(button => button.getAttribute('aria-label'))).toEqual([
      'More for Notion', 'Manage Notion',
    ])
  })

  it('never calls a connection an app, and names no MCP server', async () => {
    setServers([row('notion')])
    mount()

    await waitFor(() => expect(statusOf('notion')).toHaveTextContent('Connected'))
    expect(document.body.textContent).not.toMatch(/\bapps?\b|\bMCP\b/i)
  })

  it('says what a sign-in can do on the card, and what it needs behind the warning icon', async () => {
    setStatus([{ slug: 'asana', needsClientConfig: true }])
    mount()
    const needs = (slug: string, name: string) => {
      const icon = within(card(slug)).getByRole('button', { name: `${name} prerequisites` })
      fireEvent.click(icon)
      const text = screen.getByRole('tooltip').textContent
      fireEvent.click(icon)
      fireEvent.mouseDown(document.body)
      fireEvent.mouseUp(document.body)
      return text
    }

    await waitFor(() => within(card('asana')).getByRole('button', { name: 'Asana prerequisites' }))
    expect(needs('asana', 'Asana')).toContain('Needs a one-time setup.')
    expect(needs('gitlab', 'GitLab')).toContain('Needs GitLab Duo turned on.')
    expect(needs('atlassian', 'Atlassian')).toContain('Needs a Jira or Confluence site.')
    for (const slug of ['github', 'gitlab', 'asana', 'notion']) expect(card(slug)).toHaveTextContent('Can read and write.')
    expect(card('gitlab')).not.toHaveTextContent('Needs GitLab Duo')
    expect(card('linear')).toHaveTextContent('Read only.')
    expect(within(card('linear')).queryByRole('button', { name: 'Linear prerequisites' })).toBeNull()
  })

  it('searches both groups at once, by name, product and address', async () => {
    setServers([row('notion')])
    mount()
    await waitFor(() => expect(shown()).toHaveLength(CARDS))
    const search = screen.getByRole('textbox', { name: 'Search connections' })

    fireEvent.change(search, { target: { value: 'linear' } })
    expect(shown().map(el => el.id)).toEqual(['connection-linear'])
    expect(group('Your connections')).toBeNull()
    expect(group('Available')).toHaveTextContent('Available 1')

    fireEvent.change(search, { target: { value: 'calendar' } })
    expect(shown().map(el => el.id)).toEqual(['connection-google'])

    fireEvent.change(search, { target: { value: 'mcp.stripe.com' } })
    expect(shown().map(el => el.id)).toEqual(['connection-stripe'])

    fireEvent.change(search, { target: { value: 'nothing-matches-this' } })
    expect(shown()).toHaveLength(0)
    expect(screen.getByText('No connection matches.')).toBeInTheDocument()
  })

  it('keeps a pasted address through a search that hides its card', async () => {
    setServers([row('notion', { status: 'needs_auth' })])
    mount({ chat: { messages: [banner('notion', { oauth_url: 'https://mcp.notion.com/authorize' })] } })
    fireEvent.click(await screen.findByRole('button', { name: "Last page didn't load?" }))
    fireEvent.change(screen.getByLabelText('Address of that page'), { target: { value: 'http://127.0.0.1:1/?code=x' } })

    const search = screen.getByRole('textbox', { name: 'Search connections' })
    fireEvent.change(search, { target: { value: 'linear' } })
    expect(card('notion')).not.toBeVisible()
    fireEvent.change(search, { target: { value: '' } })
    expect(screen.getByLabelText('Address of that page')).toHaveValue('http://127.0.0.1:1/?code=x')
  })
})

describe('the status word', () => {
  it.each([
    ['Connected', row('notion'), { grantPresent: true, status: 'connected' as const }, null],
    ['Signed in', row('notion', { status: 'needs_auth' }), { grantPresent: true, status: 'connected' as const }, null],
    ['Sign in needed', row('notion', { status: 'needs_auth' }), {}, 'Sign in to Notion'],
    ['Sign in needed', row('notion', { status: 'error', error: 'invalid_grant' }), {}, 'Sign in to Notion'],
    ["Can't connect", row('notion', { status: 'error', error: 'timeout' }), { grantPresent: true, status: 'connected' as const }, 'Reconnect Notion'],
    ['Not checked', row('notion', { status: 'needs_auth' }), { grantPresent: undefined, status: 'unknown' as const }, null],
    ['Blocked by policy', row('notion', { policyBlocked: 'Not on the list.' }), { grantPresent: true, status: 'connected' as const }, null],
    ['Off', row('notion', { status: 'disabled', enabled: false }), { grantPresent: true, status: 'connected' as const }, null],
  ])('says %s, with the button that fixes it when there is one', async (word, listed, status, fix) => {
    setServers([listed])
    setStatus([{ slug: 'notion', ...status }])
    mount()

    await waitFor(() => expect(statusOf('notion')).toHaveTextContent(word))
    // What the word means is its tooltip, so the card never explains itself.
    expect(statusOf('notion').title).not.toBe('')
    const start = within(card('notion')).queryByRole('button', { name: /^(Sign in to|Reconnect) / })
    if (fix) expect(start).toHaveAccessibleName(fix)
    else expect(start).toBeNull()
  })

  it('names no state twice: the two words for a sign-in have two meanings', async () => {
    setServers([row('notion'), row('linear', { status: 'needs_auth' })])
    setStatus([
      { slug: 'notion', status: 'connected', grantPresent: true },
      { slug: 'linear', status: 'connected', grantPresent: true },
    ])
    mount()

    await waitFor(() => expect(statusOf('linear')).toHaveTextContent('Signed in'))
    expect(statusOf('notion').title).not.toBe(statusOf('linear').title)
  })
})

describe('Disconnect', () => {
  const states: [string, ReturnType<typeof row>, object][] = [
    ['connected', row('notion'), { status: 'connected', grantPresent: true }],
    ['signed out', row('notion', { status: 'needs_auth' }), {}],
    ['failed', row('notion', { status: 'error', error: 'timeout' }), {}],
    ['not checked', row('notion', { status: 'needs_auth' }), { status: 'unknown', grantPresent: undefined }],
    ['blocked', row('notion', { policyBlocked: 'Not on the list.' }), { status: 'connected', grantPresent: true }],
    ['off', row('notion', { status: 'disabled', enabled: false }), {}],
  ]

  it.each(states)('is in the menu and in the panel of a connection that is %s', async (_state, listed, status) => {
    setServers([listed])
    setStatus([{ slug: 'notion', ...status }])
    mount()
    await waitFor(() => expect(statusOf('notion')).toBeInTheDocument())
    expect(within(await openPanel('notion')).getByRole('button', { name: 'Disconnect' })).toBeEnabled()

    fireEvent.click(within(await openMenu('notion')).getByRole('menuitem', { name: 'Disconnect' }))
    const confirm = await dialog()
    expect(confirm).toHaveTextContent('Disconnect Notion?')
    expect(confirm).toHaveTextContent('Kiro Crew deletes this sign-in and its setup.')
    const revoke = within(confirm).getByRole('link', { name: 'revoke it in Notion' })
    expect(revoke).toHaveAttribute('href', CONNECTION_PROVIDERS.find(p => p.slug === 'notion')!.revoke_page_url)
    expect(revoke).toHaveAttribute('target', '_blank')
    expect(gateway.connectionsDisconnect).not.toHaveBeenCalled()

    setServers([])
    fireEvent.click(within(confirm).getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(gateway.connectionsDisconnect).toHaveBeenCalledWith('notion'))
    // The card goes back to Available with what happened, and the panel closes.
    await waitFor(() => expect(within(card('notion')).getByRole('button', { name: 'Connect Notion' })).toBeInTheDocument())
    expect(within(card('notion')).getByRole('status')).toHaveTextContent('Disconnected.')
    await waitFor(() => expect(document.getElementById('connections-panel')).toBeNull())
  })

  it('does nothing when the confirm is cancelled', async () => {
    setServers([row('notion')])
    mount()

    fireEvent.click(within(await openPanel('notion')).getByRole('button', { name: 'Disconnect' }))
    fireEvent.click(within(await dialog()).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(gateway.connectionsDisconnect).not.toHaveBeenCalled()
    expect(statusOf('notion')).toHaveTextContent('Connected')
  })

  it('says the keys stay where the user registered their own', async () => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true }])
    mount()

    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))
    fireEvent.click(within(await openPanel('github')).getByRole('button', { name: 'Disconnect' }))
    expect(await dialog()).toHaveTextContent('Your keys stay saved.')
  })

  it('removes a saved access token too, and promises no saved keys', async () => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    mount()

    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))
    fireEvent.click(within(await openPanel('github')).getByRole('button', { name: 'Disconnect' }))
    const confirm = await dialog()
    expect(confirm).not.toHaveTextContent('Your keys stay saved.')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(gateway.connectionsDisconnect).toHaveBeenCalledWith('github'))
    expect(tokens.remove).toHaveBeenCalledWith('github')
  })
})

describe('the panel', () => {
  it('opens beside the cards from Manage, takes the reading position and gives it back', async () => {
    setServers([row('notion')])
    mount()

    const manage = await screen.findByRole('button', { name: 'Manage Notion' })
    expect(manage).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(manage)
    expect(manage).toHaveAttribute('aria-expanded', 'true')
    expect(within(panel()).getByRole('heading', { name: 'Notion' })).toHaveFocus()
    // The cards stay on screen.
    expect(card('linear')).toBeVisible()

    fireEvent.click(within(panel()).getByRole('button', { name: 'Close' }))
    expect(document.getElementById('connections-panel')).toBeNull()
    await waitFor(() => expect(manage).toHaveFocus())
  })

  it('lists what is known about the connection, and nothing it cannot know', async () => {
    setServers([row('linear', { accountLabel: 'ada@example.com', connectedSince: '2026-03-04T10:00:00Z' })])
    mount()

    const details = await openPanel('linear')
    expect(details).toHaveTextContent(urlOf('linear'))
    expect(details).toHaveTextContent('AccessRead only')
    expect(details).toHaveTextContent('Since Mar 4, 2026')
    expect(details).toHaveTextContent("BotsAdd it on each Bot's page")
    expect(details).not.toHaveTextContent('ada@example.com')
    expect(within(details).getByRole('link', { name: 'Documentation' })).toHaveAttribute('target', '_blank')
  })

  it('stands in for the cards on a phone, and goes back to them', async () => {
    phone = true
    setServers([row('notion', { status: 'error', error: 'timeout' })])
    mount()

    const details = await openPanel('notion')
    expect(card('linear')).not.toBeVisible()
    fireEvent.click(within(details).getByRole('button', { name: 'Connections' }))
    expect(card('linear')).toBeVisible()

    // A sign-in started here is followed on the card, so the cards come back.
    fireEvent.click(within(await openPanel('notion')).getByRole('button', { name: 'Reconnect Notion' }))
    await waitFor(() => expect(card('notion')).toBeVisible())
    expect(within(card('notion')).getByRole('status')).toHaveTextContent('Opening Notion…')
  })

  it('shows the provider’s own words for a failure, with the fix first', async () => {
    setServers([row('notion', { status: 'error', error: 'timeout' })])
    mount()

    const details = await openPanel('notion')
    expect(within(details).getByRole('alert')).toHaveTextContent('Notion could not be reached to check this connection.')
    expect(within(details).getByText('timeout')).toBeInTheDocument()
    expect(within(details).getByRole('button', { name: 'Reconnect Notion' })).toBeInTheDocument()
  })

  it('says who can allow a connection the policy blocks, and offers no control that cannot work', async () => {
    setServers([row('notion', { policyBlocked: 'Not on the list.', tools: ['search'] })])
    setStatus([{ slug: 'notion', status: 'connected', grantPresent: true }])
    mount()

    const details = await openPanel('notion')
    expect(details).toHaveTextContent('Not on the list. Ask your admin to allow it.')
    expect(within(details).queryByRole('button', { name: /Reconnect/ })).toBeNull()
    expect(within(details).queryByRole('button', { name: 'Check now' })).toBeNull()
    expect(within(details).getByRole('switch', { name: 'On in Kiro Crew' })).toHaveAttribute('aria-disabled', 'true')
    expect(within(details).queryByText('search')).toBeNull()
  })

  it('turns a connection off for one place and keeps every other one as it was', async () => {
    setServers([row('notion', { presence: { kirocrew: true, kiroGlobal: true, ccGlobal: false } })])
    mount()

    const details = await openPanel('notion')
    fireEvent.click(within(details).getByRole('switch', { name: 'On in Kiro Crew' }))
    await waitFor(() => expect(gateway.mcpApply).toHaveBeenCalledWith([
      { name: 'notion', kirocrew: false, kiroGlobal: true, ccGlobal: false },
    ]))
    // Off is not Disconnect: the sign-in stays.
    expect(gateway.connectionsDisconnect).not.toHaveBeenCalled()
  })

  it('says so when that change was not saved', async () => {
    setServers([row('notion')])
    gateway.mcpApply.mockRejectedValue(new Error('config is read-only'))
    mount()

    const details = await openPanel('notion')
    fireEvent.click(within(details).getByRole('switch', { name: 'On in Kiro Crew' }))
    await waitFor(() => expect(within(details).getByRole('alert')).toHaveTextContent('Try again. The change was not saved.'))
    expect(within(details).getByRole('switch', { name: 'On in Kiro Crew' })).toBeChecked()
  })

  it('gives each tool one choice, and takes a permission away before it turns the tool off', async () => {
    setServers([row('notion', { tools: ['search', 'create-page'], disabledTools: ['create-page'] })])
    gateway.mcpToolGrants.mockResolvedValue({ grants: [{ ref: '@notion/search' }] })
    mount()

    const details = await openPanel('notion')
    const search = await within(details).findByRole('combobox', { name: 'Approval for search' })
    await waitFor(() => expect(search).toHaveValue('always'))
    expect(within(details).getByRole('combobox', { name: 'Approval for create-page' })).toHaveValue('off')

    fireEvent.change(search, { target: { value: 'off' } })
    await waitFor(() => expect(gateway.mcpToggleTool).toHaveBeenCalledWith('notion', 'search', false))
    expect(gateway.mcpToolGrantSet).toHaveBeenCalledWith('@notion/search', false)
    expect(gateway.mcpToolGrantSet.mock.invocationCallOrder[0]).toBeLessThan(gateway.mcpToggleTool.mock.invocationCallOrder[0])
  })

  it('leaves out Check now for a sign-in this page cannot check', async () => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, crewHeld: true }])
    mount()

    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))
    const details = await openPanel('github')
    expect(within(details).queryByRole('button', { name: 'Check now' })).toBeNull()
    expect(within(details).getByRole('button', { name: 'Disconnect' })).toBeInTheDocument()
  })

  it.each([
    ['chats on a harness that signs in by itself', { signInInChat: true }, 'Chats sign in separately: type github in a chat once.'],
    ['chats that cannot use the sign-in', { backendLacksOauth: true }, "Saved for chats that support it. Some chats can't use this kind of sign-in yet."],
  ])('says what happens in %s', async (_name, status, line) => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, ...status }])
    mount()

    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))
    expect(await openPanel('github')).toHaveTextContent(`In chats${line}`)
  })

  it('leaves the chat line out when there is nothing to say', async () => {
    setServers([row('notion')])
    setStatus([{ slug: 'notion', status: 'connected', grantPresent: true }])
    mount()

    expect(await openPanel('notion')).not.toHaveTextContent('In chats')
  })
})

describe('the Google card', () => {
  const two = [row('gmail'), row('google-drive', { status: 'error', error: 'timeout' })]

  it('is one card that names the products in use, with the word that needs the user first', async () => {
    setServers(two)
    setStatus([
      { slug: 'gmail', status: 'connected', grantPresent: true },
      { slug: 'google-drive', status: 'connected', grantPresent: true },
    ])
    mount()

    await waitFor(() => expect(statusOf('google-drive')).toHaveTextContent("Can't connect"))
    expect(card('gmail')).toBe(card('google-drive'))
    expect(card('gmail')).toHaveTextContent('Gmail, Drive')
    expect(within(card('gmail')).getByRole('button', { name: 'Reconnect Google' })).toBeInTheDocument()
  })

  it('lists all six products in its panel, each with its own status or its own Connect', async () => {
    setServers(two)
    mount()

    const details = await openPanel('gmail')
    expect(within(details).getAllByTestId('connection-status').length).toBeGreaterThanOrEqual(2)
    for (const name of ['Google Calendar', 'Google Sheets', 'Google Docs', 'Google Slides']) {
      expect(within(details).getByRole('button', { name: `Connect ${name}` })).toBeInTheDocument()
    }
    const drive = within(details).getByRole('button', { name: 'Manage Google Drive' })
    fireEvent.click(drive)
    expect(drive).toHaveAttribute('aria-expanded', 'true')
    expect(within(details).getByText('timeout')).toBeInTheDocument()
  })

  it('disconnects one product alone, or all of them after naming each', async () => {
    setServers(two)
    mount()

    const details = await openPanel('gmail')
    fireEvent.click(within(details).getByRole('button', { name: 'Manage Gmail' }))
    fireEvent.click(within(details).getByRole('button', { name: 'Disconnect' }))
    expect(await dialog()).toHaveTextContent('Disconnect Gmail?')
    fireEvent.click(within(await dialog()).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    fireEvent.click(within(details).getByRole('button', { name: 'Disconnect all' }))
    const confirm = await dialog()
    expect(confirm).toHaveTextContent('Disconnect Google?')
    expect(confirm).toHaveTextContent('Gmail, Drive')
    fireEvent.click(within(confirm).getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(gateway.connectionsDisconnect.mock.calls).toEqual([['gmail'], ['google-drive']]))
  })
})

describe('a link into the page', () => {
  it('rings the card a managed row on MCP Servers names, and opens its panel', async () => {
    const scroll = vi.fn()
    Element.prototype.scrollIntoView = scroll
    setServers([row('stripe')])
    mount({ route: '/settings/connections?provider=stripe' })

    await waitFor(() => expect(within(panel()).getByRole('heading', { name: 'Stripe' })).toBeInTheDocument())
    expect(card('stripe').className).toContain('border-accent')
    expect(card('notion').className).not.toContain('border-accent')
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1))
  })

  it('opens the named product inside the Google panel', async () => {
    setServers([row('gmail'), row('google-drive')])
    mount({ route: '/settings/connections?provider=google-drive' })

    await waitFor(() => expect(within(panel()).getByRole('button', { name: 'Manage Google Drive' })).toHaveAttribute('aria-expanded', 'true'))
    expect(within(panel()).getByRole('button', { name: 'Manage Gmail' })).toHaveAttribute('aria-expanded', 'false')
  })

  it('clears a search that would hide the card', async () => {
    sessionStorage.setItem('kirocrew:connections-services-search', 'linear')
    mount({ route: '/settings/connections?provider=stripe' })

    await waitFor(() => expect(card('stripe')).toBeVisible())
    expect(screen.getByRole('textbox', { name: 'Search connections' })).toHaveValue('')
  })

  it('scrolls once the list has loaded, not before', async () => {
    const scroll = vi.fn()
    Element.prototype.scrollIntoView = scroll
    const list = deferred<never[]>()
    gateway.mcpServers.mockReturnValue(list.promise)
    mount({ route: '/settings/connections?provider=stripe' })

    await act(async () => { await new Promise(done => requestAnimationFrame(() => done(null))) })
    expect(scroll).not.toHaveBeenCalled()
    await act(async () => { list.resolve([]) })
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1))
  })
})

describe('an entry that handles its own sign-in', () => {
  it('offers no Connect and says where it lives, before and after it is listed', async () => {
    setStatus([{ slug: 'slack', crewSignInNotOwned: true }])
    mount()

    const line = await screen.findByTestId('crew-sign-in-not-owned')
    expect(line).toHaveTextContent('The Slack server listed in MCP Servers handles its own sign-in, so there is nothing to do here.')
    expect(within(card('slack')).getByRole('link', { name: 'MCP Servers' })).toHaveAttribute('href', '/capabilities?tab=mcp-servers')
    expect(within(card('slack')).queryByRole('button')).toBeNull()
  })

  it('reads as Not checked, with no fix it could not carry out', async () => {
    setServers([row('slack', { status: 'needs_auth' })])
    setStatus([{ slug: 'slack', crewSignInNotOwned: true }])
    mount()

    await waitFor(() => expect(statusOf('slack')).toHaveTextContent('Not checked'))
    const details = await openPanel('slack')
    expect(within(details).queryByRole('button', { name: /Reconnect|Sign in/ })).toBeNull()
    expect(within(details).getByRole('button', { name: 'Disconnect' })).toBeInTheDocument()
  })
})

describe('a caveat that is more than a few words', () => {
  it.each([
    ['a stored sign-in with no connection here', 'linear', 'Linear', { status: 'connected' as const, grantPresent: true },
      'Connect sets up Kiro Crew to use the Linear sign-in on this machine. It may still ask you to sign in again.'],
    ['chats that cannot use the sign-in', 'github', 'GitHub', { backendLacksOauth: true },
      'Connect still finishes, and the GitHub sign-in is saved for chats that support it.'],
  ])('rides one icon beside Connect: %s', async (_name, slug, name, status, text) => {
    setStatus([{ slug, ...status }])
    mount()

    const icon = await screen.findByRole('button', { name: `${name} prerequisites` })
    expect(icon.parentElement).toBe(within(card(slug)).getByRole('button', { name: `Connect ${name}` }).parentElement)
    expect(card(slug)).not.toHaveTextContent(text)
    fireEvent.mouseEnter(icon)
    expect(screen.getByRole('tooltip')).toHaveTextContent('Before you connect')
    expect(screen.getByRole('tooltip')).toHaveTextContent(text)
  })
})
