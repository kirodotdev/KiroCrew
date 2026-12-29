// The Connections page as a user sees it: two groups of cards, one status word per
// connection, a panel for each and a Disconnect that works in every state. The
// sign-in itself is in ConnectionsPage.coverage.connect.test.tsx, and the dialogs
// that set a provider up are in ConnectionsPage.setup.test.tsx.
import { beforeEach, describe, expect, it, vi, onTestFinished } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

let phone = false
vi.mock('../api/client', async () => (await import('./ConnectionsPage.apiMock')).clientModule)
vi.mock('../hooks/useIsMobile', async () => ({
  ...await vi.importActual<typeof import('../hooks/useIsMobile')>('../hooks/useIsMobile'),
  useIsMobile: () => phone,
}))

import { CONNECTION_PROVIDERS } from '../pages/connections/registry'
import { clientRow, gateway, savedKeys, setClients, setGatewayDefaults, setServers, setStatus } from './ConnectionsPage.apiMock'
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

  it('says what a sign-in can do, and what it needs, behind the warning icon only', async () => {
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
    for (const [slug, name] of [['github', 'GitHub'], ['gitlab', 'GitLab'], ['asana', 'Asana'], ['notion', 'Notion']]) {
      expect(needs(slug, name)).toContain('Can read and write.')
      expect(card(slug)).not.toHaveTextContent('Can read and write.')
    }
    expect(card('gitlab')).not.toHaveTextContent('Needs GitLab Duo')
    // Reading only is nothing to warn about.
    expect(card('linear')).not.toHaveTextContent('Read only')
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

  it('ends a token connection with one call, says what that call did, and links to where tokens are listed', async () => {
    // One page per kind of token: nothing here knows which kind was saved.
    const listed = [['Fine-grained tokens', 'https://github.com/settings/personal-access-tokens'], ['Tokens (classic)', 'https://github.com/settings/tokens']]
    const linksIn = (el: HTMLElement) => within(el).getAllByRole('link').map(link => [link.textContent?.trim(), link.getAttribute('href')])
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    mount()

    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))
    fireEvent.click(within(await openPanel('github')).getByRole('button', { name: 'Disconnect' }))
    const confirm = await dialog()
    expect(confirm).not.toHaveTextContent('Your keys stay saved.')
    expect(confirm).toHaveTextContent('Delete the token at GitHub too.')
    expect(linksIn(confirm)).toEqual(listed)
    setServers([])
    gateway.connectionsDisconnect.mockResolvedValue({
      ok: true, grantRemoved: false, grantSurviving: [], entryRemoved: true, grantSharedWith: [], agentSpecRewritten: false,
    })
    fireEvent.click(within(confirm).getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(gateway.connectionsDisconnect.mock.calls).toEqual([['github']]))
    const result = await waitFor(() => {
      const line = card('github').querySelector<HTMLElement>('[data-slot="connection-feedback"]')
      expect(line).not.toBeNull()
      return line!
    })
    expect(result).toHaveTextContent('Disconnected.')
    expect(result).toHaveTextContent('Logs')
    expect(result).toHaveTextContent('Delete the token at GitHub too.')
    expect(linksIn(result)).toEqual(listed)
    // The status feed still holds the token here: it is read again after the server list.
    expect(within(card('github')).queryByRole('button', { name: 'Change keys' })).toBeNull()
  })

  it('keeps Change keys on the card beside what the Disconnect did', async () => {
    setServers([row('asana')])
    setClients([clientRow('asana', savedKeys)])
    setStatus([{ slug: 'asana', status: 'connected', grantPresent: true }])
    mount()
    await waitFor(() => expect(statusOf('asana')).toHaveTextContent('Connected'))
    fireEvent.click(within(await openPanel('asana')).getByRole('button', { name: 'Disconnect' }))
    const confirm = await dialog()
    setServers([])
    setStatus([{ slug: 'asana' }])
    fireEvent.click(within(confirm).getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(within(card('asana')).getByRole('status')).toHaveTextContent('Disconnected.'))
    expect(within(card('asana')).getByRole('button', { name: 'Change keys' })).toBeInTheDocument()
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

  it('dates the last check, also when that one failed', async () => {
    const now = 1_800_000_000
    vi.useFakeTimers({ toFake: ['Date'], now: now * 1000 })
    onTestFinished(() => { vi.useRealTimers() })
    const ago = (minutes: number) => now - minutes * 60
    setServers([row('linear', { status: 'error', error: 'timeout', probedAt: ago(120), lastFailedAt: ago(3) }), row('notion', { probedAt: ago(120) })])
    mount()
    expect(await openPanel('linear')).toHaveTextContent('Checked3m ago')
    expect(await openPanel('notion')).toHaveTextContent('Checked2h ago')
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
    // Only the changed place is sent: this page's copy of the others may be old.
    await waitFor(() => expect(gateway.mcpApply.mock.calls).toEqual([[[{ name: 'notion', kirocrew: false }]]]))
    // Off is not Disconnect: the sign-in stays.
    expect(gateway.connectionsDisconnect).not.toHaveBeenCalled()
  })

  it('says that the Kiro Crew switch is for every chat, whichever agent harness runs it', async () => {
    setServers([row('notion')])
    mount()

    const place = within(await openPanel('notion')).getByText('On in')
    expect(within(place).getByRole('button')).toHaveAttribute(
      'title',
      'The Kiro Crew switch is for every chat here, on any agent harness, such as Claude Code or Codex.',
    )
  })

  it('names the file that switched a connection off, and offers no switch that cannot lift it', async () => {
    setServers([row('notion', {
      enabled: false, status: 'disabled', presence: { kirocrew: true, kiroGlobal: true, ccGlobal: false },
      disabledIn: 'shared', disabledInFile: '~/.kiro/settings/mcp.json',
    })])
    mount()

    const details = await openPanel('notion')
    const inCrew = within(details).getByRole('switch', { name: 'On in Kiro Crew' })
    expect(inCrew).not.toBeChecked()
    expect(inCrew).toHaveAttribute('aria-disabled', 'true')
    // Listed there and switched off there, so it is not on there.
    expect(within(details).getByRole('switch', { name: 'On in Kiro CLI and IDE' })).not.toBeChecked()
    expect(within(details).getByTestId('mcp-disabled-in-config-where')).toHaveTextContent('~/.kiro/settings/mcp.json')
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
    // In the connection's own entry, with every scope left as it is.
    await waitFor(() => expect(gateway.mcpApply.mock.calls).toEqual([[[{ name: 'notion', toolOverrides: { search: false } }]]]))
    expect(gateway.mcpToolGrantSet).toHaveBeenCalledWith('@notion/search', false)
    expect(gateway.mcpToolGrantSet.mock.invocationCallOrder[0]).toBeLessThan(gateway.mcpApply.mock.invocationCallOrder[0])
  })

  it('says Always allow for a tool the default agent runs unasked; Off keeps that grant and Ask takes it away', async () => {
    setServers([row('notion', { tools: ['search'] })])
    gateway.mcpToolGrants.mockResolvedValue({ grants: [], refusal: '', agentAllows: ['*'], askRefusal: '' })
    mount()
    const search = await within(await openPanel('notion')).findByRole('combobox', { name: 'Approval for search' })
    await waitFor(() => expect(search).toHaveValue('always'))

    fireEvent.change(search, { target: { value: 'off' } })
    await waitFor(() => expect(gateway.mcpApply).toHaveBeenCalled())
    expect(gateway.mcpToolGrantSet).not.toHaveBeenCalled()

    await waitFor(() => expect(search).not.toHaveAttribute('aria-busy'))
    fireEvent.change(search, { target: { value: 'ask' } })
    await waitFor(() => expect(gateway.mcpToolGrantSet.mock.calls).toEqual([['@notion/search', false]]))
  })

  it('marks a tool that another setting always allows, and names the setting', async () => {
    setServers([row('notion', { tools: ['search', 'create-page'] })])
    gateway.mcpToolGrants.mockResolvedValue({ grants: [], refusal: '', agentAllows: ['*'], askLocked: ['search'], askLockedBy: ['other.json'], askRefusal: '' })
    mount()
    const details = await openPanel('notion')
    const mark = await within(details).findByText('Ask is locked')
    expect(within(details).getByText('The locked tools are always allowed by other.json. Change it there to use Ask.')).toBeInTheDocument()
    expect(mark.parentElement).toHaveTextContent(/^search/)
    expect(within(within(details).getByRole('combobox', { name: 'Approval for create-page' })).getByRole('option', { name: 'Ask' })).toBeEnabled()
  })

  it.each([
    ['refused', { results: [{ name: 'notion', error: 'invalid name' }] }, 'Try again. search was not changed.'],
    ['saved but not followed by new chats', { results: [{ name: 'notion' }], rebuild: { ok: false } }, 'Saved, but this copy of Kiro Crew could not update the agent config'],
  ])('says so when a tool change was %s', async (_name, answer, text) => {
    setServers([row('notion', { tools: ['search'] })])
    gateway.mcpApply.mockResolvedValue(answer)
    mount()
    const search = await within(await openPanel('notion')).findByRole('combobox', { name: 'Approval for search' })
    fireEvent.change(search, { target: { value: 'off' } })
    await waitFor(() => expect(within(panel()).getByRole('alert')).toHaveTextContent(text))
  })

  it('keeps Ask out of reach until it is known whether the tool holds an Always allow', async () => {
    setServers([row('notion', { tools: ['search'], disabledTools: ['search'] })])
    const grants = deferred<unknown>()
    gateway.mcpToolGrants.mockReturnValue(grants.promise)
    mount()
    const search = await within(await openPanel('notion')).findByRole('combobox', { name: 'Approval for search' })
    expect(within(search).getByRole('option', { name: 'Ask' })).toBeDisabled()

    await act(async () => { grants.resolve({ grants: [{ ref: '@notion/search' }] }) })
    await waitFor(() => expect(within(search).getByRole('option', { name: 'Ask' })).toBeEnabled())
    fireEvent.change(search, { target: { value: 'ask' } })
    await waitFor(() => expect(gateway.mcpApply).toHaveBeenCalledWith([{ name: 'notion', toolOverrides: { search: true } }]))
    expect(gateway.mcpToolGrantSet.mock.invocationCallOrder[0]).toBeLessThan(gateway.mcpApply.mock.invocationCallOrder[0])
  })

  it('takes an Always allow away before Ask turns a tool on, although it was given after the page read them', async () => {
    setServers([row('notion', { tools: ['search'], disabledTools: ['search'] })])
    mount()
    const search = await within(await openPanel('notion')).findByRole('combobox', { name: 'Approval for search' })
    await waitFor(() => expect(within(search).getByRole('option', { name: 'Ask' })).toBeEnabled())

    gateway.mcpToolGrants.mockResolvedValue({ grants: [{ ref: '@notion/search' }] })
    fireEvent.change(search, { target: { value: 'ask' } })
    await waitFor(() => expect(gateway.mcpApply).toHaveBeenCalledWith([{ name: 'notion', toolOverrides: { search: true } }]))
    expect(gateway.mcpToolGrantSet.mock.calls).toEqual([['@notion/search', false]])
    expect(gateway.mcpToolGrantSet.mock.invocationCallOrder[0]).toBeLessThan(gateway.mcpApply.mock.invocationCallOrder[0])
  })

  it.each([['off', ['search']], ['on', []]])('says that a tool that is %s would still run without asking by another setting', async (_state, disabledTools) => {
    setServers([row('notion', { tools: ['search'], disabledTools })])
    const allowed = { grants: [{ ref: '@notion/search' }], agentAllows: ['*'], askLocked: ['*'], askLockedBy: ['other.json'], askRefusal: 'allowed_elsewhere' }
    gateway.mcpToolGrants.mockResolvedValue(allowed)
    gateway.mcpToolGrantSet.mockResolvedValue({ ...allowed, grants: [] })
    mount()
    const panel = await openPanel('notion')
    const search = await within(panel).findByRole('combobox', { name: 'Approval for search' })
    await waitFor(() => expect(within(search).getByRole('option', { name: 'Ask' })).toBeEnabled())
    fireEvent.change(search, { target: { value: 'ask' } })
    expect(await within(panel).findByRole('alert')).toHaveTextContent('always allowed by other.json')
    expect(gateway.mcpToolGrantSet.mock.calls).toEqual([['@notion/search', false]])
    expect(gateway.mcpApply).not.toHaveBeenCalled()
  })

  it('names the file that switches a tool off, and offers no choice that cannot turn it on', async () => {
    setServers([row('notion', { tools: ['search', 'fetch'], disabledTools: ['search', 'fetch'], disabledToolsShared: ['search'] })])
    mount()
    const details = await openPanel('notion')
    const search = await within(details).findByRole('combobox', { name: 'Approval for search' })
    const fetchTool = within(details).getByRole('combobox', { name: 'Approval for fetch' })
    await waitFor(() => expect(within(fetchTool).getByRole('option', { name: 'Ask' })).toBeEnabled())
    for (const choice of ['Always allow', 'Ask']) expect(within(search).getByRole('option', { name: choice })).toBeDisabled()
    expect(within(details).getAllByTestId('mcp-tool-off-in-file').map(el => el.textContent)).toEqual([
      'Off in ~/.kiro/settings/mcp.json. Turn it on there.',
    ])
  })

  it('leaves a tool off when its Always allow cannot be read or taken away', async () => {
    setServers([row('notion', { tools: ['search'], disabledTools: ['search'] })])
    gateway.mcpToolGrants.mockRejectedValue(new Error('grants are locked'))
    const { queryClient } = mount()
    const details = await openPanel('notion')
    const search = await within(details).findByRole('combobox', { name: 'Approval for search' })
    await waitFor(() => expect(within(details).getByRole('alert')).toHaveTextContent('grants are locked'), { timeout: 8000 })
    expect(within(search).getByRole('option', { name: 'Ask' })).toBeDisabled()

    gateway.mcpToolGrants.mockResolvedValue({ grants: [{ ref: '@notion/search' }] })
    gateway.mcpToolGrantSet.mockRejectedValue(new Error('policy is read-only'))
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['mcp-tool-grants'] }) })
    await waitFor(() => expect(within(search).getByRole('option', { name: 'Ask' })).toBeEnabled())
    fireEvent.change(search, { target: { value: 'ask' } })
    await waitFor(() => expect(within(details).getByRole('alert')).toHaveTextContent('Try again. search was not changed.'))
    expect(gateway.mcpApply).not.toHaveBeenCalled()
  }, 15000)

  it('says the token decides what a token connection may do', async () => {
    setServers([row('github', { presence: { kirocrew: true, kiroGlobal: false } })])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    mount()
    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))
    const details = await openPanel('github')
    expect(details).toHaveTextContent('AccessSet by the token')
    expect(details).not.toHaveTextContent('Can read and write')
    // The gateway refuses to share a token connection with Kiro CLI.
    expect(within(details).getAllByRole('switch').map(item => item.getAttribute('aria-label'))).toEqual(['On in Kiro Crew'])
  })

  it('checks a token connection with the token, not through the Kiro CLI', async () => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    gateway.mcpProbeOne.mockResolvedValue(row('github', { status: 'error', error: 'HTTP 401' }))
    mount()
    fireEvent.click(within(await openPanel('github')).getByRole('button', { name: 'Check now' }))
    await waitFor(() => expect(gateway.mcpProbeOne).toHaveBeenCalledWith('github'))
    expect(gateway.connectionsTest).not.toHaveBeenCalled()
    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Sign in needed'))
    expect(card('github')).not.toHaveTextContent('Action failed')
  })

  it('says so when a token connection offers no tools', async () => {
    setServers([row('github')])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    gateway.mcpProbeOne.mockResolvedValue(row('github', { tools: [] }))
    mount()
    fireEvent.click(within(await openPanel('github')).getByRole('button', { name: 'Check now' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Offered no tools to inspect')
    expect(screen.queryByText('Connection is healthy.')).toBeNull()
  })

  it('names no sign-in date while the sign-in does not work', async () => {
    setServers([row('notion', { status: 'needs_auth', connectedSince: '2026-03-04T10:00:00Z' })])
    setStatus([{ slug: 'notion' }])
    mount()
    await waitFor(() => expect(statusOf('notion')).toHaveTextContent('Sign in needed'))
    expect(await openPanel('notion')).not.toHaveTextContent('Since Mar 4, 2026')
  })

  it('does not say Kiro CLI holds a token that was pasted here', async () => {
    setServers([row('github', { status: 'unknown', tools: [] })])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    mount()
    const details = await openPanel('github')
    await waitFor(() => expect(details).toHaveTextContent('Not checked'))
    expect(details).not.toHaveTextContent('The Kiro CLI holds')
  })

  it('names what its restart button restarts, on the button and in its confirm', async () => {
    setServers([row('notion')])
    mount()
    fireEvent.click(within(await openPanel('notion')).getByRole('button', { name: 'Restart open chats' }))
    expect(within(await dialog()).getByRole('button', { name: 'Restart open chats' })).toBeInTheDocument()
  })

  it.each([
    ['', { status: 'error', error: 'timeout' }],
    [', releasing it first when its checks had stopped', { status: 'error', error: 'timeout', probeFailing: true }],
    [', also after a gateway restart forgot the last error', { status: 'unknown', error: '', probeFailing: true }],
  ])('tries a token connection that could not be reached again with the saved token%s', async (_name, over) => {
    const open = vi.spyOn(window, 'open')
    setServers([row('github', over)])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    gateway.mcpProbeOne.mockResolvedValue(row('github'))
    mount()
    await waitFor(() => expect(statusOf('github')).toHaveTextContent("Can't connect"))
    fireEvent.click(within(card('github')).getByRole('button', { name: 'Reconnect GitHub' }))
    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))
    expect(gateway.mcpProbeOne).toHaveBeenCalledWith('github')
    expect(gateway.mcpResetProbeFailures.mock.calls).toEqual('probeFailing' in over ? [['github']] : [])
    // No browser sign-in: this connection has none.
    expect(open).not.toHaveBeenCalled()
    expect(gateway.connectionsMint).not.toHaveBeenCalled()
    expect(gateway.mcpCustomUpdate).not.toHaveBeenCalled()
  })

  it('reads the list again after a switch that no file took', async () => {
    setServers([row('notion')])
    gateway.mcpApply.mockRejectedValueOnce(new Error('Not saved for notion'))
    mount()
    const details = await openPanel('notion')
    setServers([])
    fireEvent.click(within(details).getByRole('switch', { name: 'On in Kiro Crew' }))
    await waitFor(() => expect(within(card('notion')).getByRole('button', { name: 'Connect Notion' })).toBeInTheDocument())
  })

  it('keeps the answer to that try when an older check of every connection comes in later', async () => {
    const timeout = row('github', { status: 'error', error: 'timeout' })
    setServers([timeout, row('notion', { enabled: false, status: 'disabled', presence: { kirocrew: false } })])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    const everyone = deferred<unknown>()
    gateway.mcpProbe.mockReturnValue(everyone.promise)
    gateway.mcpProbeOne.mockResolvedValue(row('github'))
    mount()
    await waitFor(() => expect(statusOf('github')).toHaveTextContent("Can't connect"))
    // Turning another connection on checks all of them.
    fireEvent.click(within(await openPanel('notion')).getByRole('switch', { name: 'On in Kiro Crew' }))
    await waitFor(() => expect(gateway.mcpProbe).toHaveBeenCalled())
    fireEvent.click(within(card('github')).getByRole('button', { name: 'Reconnect GitHub' }))
    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Connected'))

    // What the check itself writes: the list that is read again after it does not answer yet.
    gateway.mcpServers.mockReturnValue(deferred<never>().promise)
    await act(async () => { everyone.resolve([timeout, row('notion')]) })
    await waitFor(() => expect(statusOf('notion')).toHaveTextContent('Connected'))
    expect(statusOf('github')).toHaveTextContent('Connected')
  })

  it('says why when that try fails too, and offers a new token when the provider refuses this one', async () => {
    setServers([row('github', { status: 'error', error: 'timeout' })])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    gateway.mcpProbeOne.mockResolvedValue(row('github', { status: 'error', error: 'getaddrinfo ENOTFOUND' }))
    mount()
    const again = () => within(card('github')).getByRole('button', { name: 'Reconnect GitHub' })
    await waitFor(() => expect(again()).toBeEnabled())
    fireEvent.click(again())
    await waitFor(() => expect(within(card('github')).getByRole('alert')).toHaveTextContent('getaddrinfo ENOTFOUND'))

    gateway.mcpProbeOne.mockResolvedValue(row('github', { status: 'needs_auth', error: 'invalid_token' }))
    await waitFor(() => expect(again()).toBeEnabled())
    fireEvent.click(again())
    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Sign in needed'))
    fireEvent.click(within(card('github')).getByRole('button', { name: 'Change GitHub token' }))
    expect(await dialog()).toHaveTextContent('Change GitHub token')
  })

  it('offers a new token once in the details of a refused one', async () => {
    setServers([row('github', { status: 'needs_auth', error: 'invalid_token' })])
    setStatus([{ slug: 'github', status: 'connected', grantPresent: true, authKind: 'token', accessTokenSupported: true }])
    mount()

    await waitFor(() => expect(statusOf('github')).toHaveTextContent('Sign in needed'))
    const details = await openPanel('github')
    expect(within(details).getAllByText('Change token')).toHaveLength(1)
    expect(within(details).queryByText('Sign in')).toBeNull()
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

describe('a connected card', () => {
  it('says that some chats cannot use its sign-in, without a warning about connecting', async () => {
    setServers([row('atlassian')])
    setStatus([{ slug: 'atlassian', status: 'connected', grantPresent: true, backendLacksOauth: true }])
    mount()
    await waitFor(() => expect(statusOf('atlassian')).toHaveTextContent('Connected'))
    expect(card('atlassian')).toHaveTextContent("Some chats can't use this kind of sign-in yet.")
    expect(within(card('atlassian')).queryByRole('button', { name: /prerequisites/ })).toBeNull()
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

  it('runs one check at a time, products of the same card included', async () => {
    setServers([row('gmail'), row('google-drive')])
    setStatus(['gmail', 'google-drive'].map(slug => ({ slug, status: 'connected' as const, grantPresent: true })))
    gateway.connectionsTest.mockReturnValue(deferred<never>().promise)
    mount()
    const details = await openPanel('gmail')
    fireEvent.click(within(details).getByRole('button', { name: 'Manage Gmail' }))
    fireEvent.click(await within(details).findByRole('button', { name: 'Check now' }))
    await waitFor(() => expect(gateway.connectionsTest).toHaveBeenCalledWith('gmail'))

    fireEvent.click(within(details).getByRole('button', { name: 'Manage Google Drive' }))
    expect(within(details).getByRole('button', { name: /One connection test runs at a time.*Gmail is testing/ })).toBeDisabled()
  })

  it('keeps the keys a product has of its own within reach while it is not connected', async () => {
    setServers([row('gmail')])
    setClients([clientRow('gmail', savedKeys), clientRow('google-drive', { ...savedKeys, client_id: 'drive-id' })])
    setStatus([{ slug: 'gmail', status: 'connected', grantPresent: true }])
    mount()
    await waitFor(() => expect(statusOf('gmail')).toHaveTextContent('Connected'))
    const change = await within(await openPanel('gmail')).findByRole('button', { name: 'Change Google Drive keys' })
    fireEvent.click(change)
    const setup = await dialog()
    expect(setup).toHaveTextContent('Change Google Drive keys')
    expect(within(setup).getByLabelText('Client ID')).toHaveValue('drive-id')
    expect(within(setup).getByRole('button', { name: 'Remove keys' })).toBeEnabled()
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
    expect(screen.getByRole('tooltip')).toHaveTextContent(`Before you connect ${name}`)
    expect(screen.getByRole('tooltip')).toHaveTextContent(text)
  })
})
