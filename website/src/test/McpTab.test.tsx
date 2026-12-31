import { afterEach, describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import { claimOutageBanner, noteTransportRejection, noteTransportResponse } from '../api/transportHealth'
import type { McpServer } from '../types'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpApply: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  mcpProbeOne: vi.fn(),
  kirocrewConfig: vi.fn(),
  mcpToolGrants: vi.fn(),
  mcpToolGrantSet: vi.fn(),
  connectionsMintServer: vi.fn(),
  connectionsMintServerState: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
// The path chip copies through the shared util; `ok` = the text reached the
// clipboard, which is what flips the chip to its "Copied" state.
const mockCopy = vi.hoisted(() => vi.fn())
vi.mock('../utils/clipboard', () => ({ copyWithOutcome: mockCopy }))
const mockPhone = vi.hoisted(() => ({ on: false }))
vi.mock('../hooks/useIsMobile', async importOriginal => ({
  ...(await importOriginal<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => mockPhone.on,
}))

import { recentErrors } from '../utils/errorReport'
import {
  applyButton, chatSwitch, chooseToolRule, closeDetails, closeMenu, findRow, groupOf, listedServers, openDetails, openRowMenu,
  queryRow, reasonOf, renderMcpTab, rowOf, scopeSwitch, stagedBar, statusIn, toolRule,
} from './McpTabTestUtils'

const server = (name: string): McpServer => ({
  name, command: `${name}-cmd`, status: 'ok', source: 'kirocrew', enabled: true, tools: ['t1'],
})

/** Opens the page on a link to one server, the way to a row a Connections card holds. */
async function openLinked(name: string) {
  renderMcpTab({ entry: `/capabilities?tab=mcp-servers&server=${name}` })
  return screen.findByRole('complementary', { name: `Details of ${name}` })
}

/** The status word of a listed row, once the list has loaded. */
const statusOf = async (name: string) => statusIn(await findRow(name))

const checkAll = () => screen.getByRole('button', { name: 'Check all' })

beforeEach(() => {
  vi.resetAllMocks()
  mockCopy.mockResolvedValue({ ok: true, hadAsyncApi: true })
  mockPhone.on = false
  mockApi.mcpServers.mockResolvedValue([server('alpha'), server('beta')])
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  // A config with no `connections_ui` key is the shipped default, and it
  // resolves the gate ON — so the in-place sign-in is available to any managed
  // row unless a test pulls the escape hatch with an explicit false.
  mockApi.kirocrewConfig.mockResolvedValue({})
  mockApi.mcpToolGrants.mockResolvedValue({ grants: [] })
  mockApi.mcpToolGrantSet.mockResolvedValue({ grants: [] })
})

afterEach(() => { vi.useRealTimers() })

// The connection banner is up: every read fails until the test ends.
const goAway = () => {
  const away = new TypeError('Failed to fetch')
  mockApi.mcpServers.mockRejectedValue(away)
  const release = claimOutageBanner()
  onTestFinished(async () => {
    await act(async () => { await noteTransportResponse('/api/health', new Response('{}'), Number.MAX_SAFE_INTEGER) })
    release()
  })
  act(() => { noteTransportRejection('/api/mcp', away, Date.now()) }) // flake-ok: a send time; only its order with the module's own Date.now() counts
}

describe('McpTab list', () => {
  it('sorts the servers into Needs attention, Ready and Off, each group with its count', async () => {
    mockApi.mcpServers.mockResolvedValue([
      server('zeta'),
      { ...server('sleepy'), status: 'disabled', enabled: false, disabledIn: 'kirocrew' },
      { ...server('broken'), status: 'error', error: 'exited with code 1' },
      server('alpha'),
    ])
    renderMcpTab()
    await findRow('zeta')
    expect(within(screen.getByRole('region', { name: 'Needs attention' })).getByRole('heading')).toHaveTextContent('Needs attention 1')
    expect(within(screen.getByRole('region', { name: 'Ready' })).getByRole('heading')).toHaveTextContent('Ready 2')
    expect(within(screen.getByRole('region', { name: 'Off' })).getByRole('heading')).toHaveTextContent('Off 1')
    // What needs someone comes first; inside a group the order is by name.
    expect(listedServers()).toEqual(['broken', 'alpha', 'zeta', 'sleepy'])
  })

  it('shows no group that would be empty', async () => {
    renderMcpTab()
    await findRow('alpha')
    expect(screen.getAllByRole('region').map(r => r.getAttribute('aria-label'))).toEqual(['Ready'])
  })

  it('shows the whole command line or address in the details', async () => {
    mockApi.mcpServers.mockResolvedValue([
      { ...server('alpha'), args: ['--root', '/a/very/long/path/that/a/table/cell/would/cut'] },
      { ...server('docs'), command: '', url: 'https://mcp.example.test/v1/mcp' },
    ])
    renderMcpTab()
    expect(within(await openDetails('alpha')).getByText('alpha-cmd --root /a/very/long/path/that/a/table/cell/would/cut')).toBeInTheDocument()
    expect(within(await openDetails('docs')).getByText('https://mcp.example.test/v1/mcp')).toBeInTheDocument()
  })

  it('says the list could not be read, never that there are no servers', async () => {
    mockApi.mcpServers.mockRejectedValue(new Error('HTTP 500'))
    renderMcpTab()
    expect(await screen.findByTestId('mcp-list-error')).toHaveTextContent('The server list could not be read.')
    expect(screen.queryByText(/No servers yet/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(mockApi.mcpServers).toHaveBeenCalledTimes(2))
  })

  it('keeps the list it has when a later read fails, and reads it again on request', async () => {
    const { qc } = renderMcpTab()
    await findRow('alpha')
    const list = listedServers()
    mockApi.mcpServers.mockRejectedValueOnce(new Error('HTTP 500'))
    await act(() => qc.invalidateQueries({ queryKey: ['mcp-servers'] }))
    expect(await screen.findByTestId('mcp-list-error')).toHaveTextContent('The server list could not be read.')
    expect(listedServers()).toEqual(list)
    fireEvent.click(within(screen.getByTestId('mcp-list-error')).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByTestId('mcp-list-error')).toBeNull())
    expect(listedServers()).toEqual(list)
  })

  // The banner says it, and its Retry is the one for the outage.
  it('says nothing of a read of its own that fails while the gateway is away', async () => {
    const { qc } = renderMcpTab()
    await findRow('alpha')
    goAway()
    await act(() => qc.invalidateQueries({ queryKey: ['mcp-servers'] }))
    expect(mockApi.mcpServers).toHaveBeenCalledTimes(2)
    expect(qc.getQueryState(['mcp-servers'])?.status).toBe('error')
    expect(screen.queryByTestId('mcp-list-error')).toBeNull()
    expect(listedServers()).toEqual(['alpha', 'beta'])
  })

  it('answers a pressed Try again while the gateway is away', async () => {
    mockApi.mcpServers.mockRejectedValue(new Error('HTTP 500'))
    renderMcpTab()
    await screen.findByTestId('mcp-list-error')
    goAway()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(mockApi.mcpServers).toHaveBeenCalledTimes(2))
    expect(await screen.findByTestId('mcp-list-error')).toHaveTextContent('The server list could not be read.')
  })

  it('shows the details in place of the list on a phone, with a way back', async () => {
    mockPhone.on = true
    renderMcpTab()
    fireEvent.click(within(await findRow('alpha')).getByRole('button', { name: 'Details of alpha' }))
    expect(await screen.findByTestId('mcp-detail-page')).toHaveTextContent('alpha-cmd')
    expect(queryRow('beta')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Installed' }))
    expect(await findRow('beta')).toBeInTheDocument()
    expect(screen.queryByTestId('mcp-detail-page')).not.toBeInTheDocument()
  })

  it.each([[500, true], [720, false]])('in a column %d pixels wide, shows the details in place of the list: %s', async (width, inPlace) => {
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly said: (entries: { contentRect: { width: number } }[]) => void) {}
      observe() { this.said([{ contentRect: { width } }]) }
      unobserve() {}
      disconnect() {}
    })
    onTestFinished(() => { vi.unstubAllGlobals() })
    renderMcpTab()
    fireEvent.click(within(await findRow('alpha')).getByRole('button', { name: 'Details of alpha' }))
    expect(await screen.findByRole('complementary', { name: 'Details of alpha' })).toHaveTextContent('alpha-cmd')
    expect(screen.queryByTestId('mcp-detail-page') !== null).toBe(inPlace)
    expect(queryRow('beta') === null).toBe(inPlace)
  })

  it('keeps a typed secret when the window crosses the phone width', async () => {
    mockApi.mcpServers.mockResolvedValue([{
      ...server('alpha'), command: '', url: 'https://alpha.example/mcp', clientId: 'c', clientSecret: 'none', clientSecretTarget: 't',
    } as unknown as McpServer])
    renderMcpTab()
    const details = within(await openDetails('alpha'))
    fireEvent.click(within(details.getByTestId('mcp-client-secret')).getByRole('button', { name: 'Add' }))
    const field = details.getByLabelText('Client secret for alpha')
    fireEvent.change(field, { target: { value: 'typed' } })

    mockPhone.on = true
    chooseToolRule('t1', 'off')
    expect(await screen.findByTestId('mcp-detail-page')).toContainElement(field)
    expect(field).toHaveValue('typed')
  })

  it('gives the focus back to the row when its details close', async () => {
    renderMcpTab()
    await openDetails('beta')
    await closeDetails()
    await waitFor(() => expect(within(rowOf('beta')).getByRole('button', { name: 'Details of beta' })).toHaveFocus())
  })

  it('reads out a row with its status and its reason', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...server('alpha'), status: 'error', error: 'exited with code 1' }, server('beta')])
    renderMcpTab()
    const opener = (name: string) => within(rowOf(name)).getByRole('button', { name: `Details of ${name}` })
    await findRow('alpha')
    expect(opener('alpha')).toHaveAccessibleDescription("Can't start Its program stopped before it answered.")
    // Beside open details the row shows its status only.
    await openDetails('beta')
    expect(opener('alpha')).toHaveAccessibleDescription("Can't start")
  })
})

describe('McpTab: a server a Connections card manages', () => {
  const notion: McpServer = { ...server('notion'), command: '', url: 'https://mcp.notion.com/mcp' }

  it('is left out of the list, which says where it is instead', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), notion])
    renderMcpTab()
    const line = await screen.findByTestId('mcp-in-connections')
    expect(line).toHaveTextContent('Notion is in Connections.')
    expect(within(line).getByRole('link', { name: 'Connections' })).toHaveAttribute('href', '/settings/connections/connections')
    expect(listedServers()).toEqual(['alpha'])
  })

  // Its card has no Edit setup.
  it('opens here from its name in that line, with its tool rules', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), { ...notion, tools: ['search'], kirocrewManaged: true, probedAt: 1_700_000_000 }])
    renderMcpTab({ entry: '/capabilities?tab=mcp-servers' })
    fireEvent.click(within(await screen.findByTestId('mcp-in-connections')).getByRole('link', { name: 'Notion' }))
    const details = await screen.findByRole('complementary', { name: 'Details of notion' })
    expect(within(details).getByRole('combobox', { name: 'Rule for search' })).toBeEnabled()
    expect(within(details).getByRole('button', { name: 'Edit setup' })).toBeEnabled()
    expect(listedServers()).toEqual(['alpha', 'notion'])
    await closeDetails()
    expect(listedServers()).toEqual(['alpha'])
    expect(screen.getByRole('link', { name: 'Notion' })).toHaveFocus()
  })

  it('opens from its name also after a later read of the list failed', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), notion])
    const { qc } = renderMcpTab({ entry: '/capabilities?tab=mcp-servers' })
    const line = await screen.findByTestId('mcp-in-connections')
    mockApi.mcpServers.mockRejectedValue(new Error('HTTP 500'))
    await act(() => qc.invalidateQueries({ queryKey: ['mcp-servers'] }))
    await screen.findByTestId('mcp-list-error')
    fireEvent.click(within(line).getByRole('link', { name: 'Notion' }))
    expect(await screen.findByRole('complementary', { name: 'Details of notion' })).toBeInTheDocument()
  })

  // No settings file holds it, so its card has nothing to disconnect and Remove here
  // is the only way to be rid of it.
  it('is listed here too when only the agent config holds it', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), { ...notion, kirocrewManaged: false, presence: { kirocrew: true, kiroGlobal: false } }])
    renderMcpTab()
    await findRow('notion')
    expect(screen.queryByTestId('mcp-in-connections')).not.toBeInTheDocument()
    expect(within(await openDetails('notion')).getByRole('button', { name: 'Remove' })).toBeEnabled()
  })

  it('still offers to take back an Always allow one of its tools has, as no list here shows that tool', async () => {
    mockApi.mcpToolGrants.mockResolvedValue({ grants: [{ ref: '@notion/search' }, { ref: '@alpha/t1' }] })
    mockApi.mcpServers.mockResolvedValue([server('alpha'), { ...server('notion'), command: '', url: 'https://mcp.notion.com/mcp', tools: ['search'] }])
    renderMcpTab()
    const list = await screen.findByTestId('mcp-other-tool-grants')
    expect(list).toHaveTextContent('@notion/search')
    // alpha's own tool list has the switch for this one.
    expect(list).not.toHaveTextContent('@alpha/t1')
  })

  it('is listed here while the Connections cards are off', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ connections_ui: false })
    mockApi.mcpServers.mockResolvedValue([server('alpha'), notion])
    renderMcpTab()
    await waitFor(() => expect(mockApi.kirocrewConfig).toHaveBeenCalled())
    expect(await findRow('notion')).toBeInTheDocument()
    expect(screen.queryByTestId('mcp-in-connections')).not.toBeInTheDocument()
  })
})

describe('McpTab Remove', () => {
  it('asks first, and does nothing when the answer is Cancel', async () => {
    renderMcpTab()
    fireEvent.click(within(await openDetails('alpha')).getByRole('button', { name: 'Remove' }))
    const dialog = await screen.findByRole('dialog', { name: 'Remove alpha?' })
    expect(dialog).toHaveTextContent('Its setup and saved keys are deleted.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(mockApi.mcpApply).not.toHaveBeenCalled()
    expect(queryRow('alpha')).toBeInTheDocument()
  })

  const openRemoveConfirm = async (name: string) => {
    await findRow(name)
    fireEvent.click(within(await openRowMenu(name)).getByRole('menuitem', { name: 'Remove' }))
    return screen.findByRole('dialog', { name: `Remove ${name}?` })
  }

  it('removes the one server at once from the row menu, leaving what is staged elsewhere', async () => {
    mockApi.mcpApply.mockResolvedValue({ applied: 1 })
    renderMcpTab()
    await findRow('beta')
    fireEvent.click(chatSwitch('beta'))
    fireEvent.click(within(await openRowMenu('alpha')).getByRole('menuitem', { name: 'Remove' }))
    const dialog = await screen.findByRole('dialog', { name: 'Remove alpha?' })
    mockApi.mcpServers.mockResolvedValue([server('beta')])
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledExactlyOnceWith([{ name: 'alpha', uninstall: true }]))
    await waitFor(() => expect(listedServers()).toEqual(['beta']))
    expect(chatSwitch('beta')).toHaveAttribute('aria-checked', 'false')
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
  })

  it.each([
    ['could not be uninstalled when that failed', { capability: 'uninstall_failed' }, 'could not be uninstalled.'],
    ['could not be uninstalled, and why', { capability_error: 'package is locked' }, 'could not be uninstalled. package is locked'],
    ['may still be installed when that did not end in time', { capability: 'timed_out' }, 'may still be installed.'],
  ])('says that the package of a removed server %s, and not that all is saved', async (_, actions, words) => {
    mockApi.mcpApply.mockResolvedValue({ applied: 1, results: [{ name: 'alpha', actions: { kirocrew: 'removed', ...actions } }] })
    const onSaved = vi.fn()
    const seen: Element[] = []
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = function (this: Element) { seen.push(this) }
    onTestFinished(() => { Element.prototype.scrollIntoView = original })
    renderMcpTab({ onSaved })
    const dialog = await openRemoveConfirm('alpha')
    mockApi.mcpServers.mockResolvedValue([server('beta')])
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }))
    const notice = await screen.findByTestId('mcp-remove-package-left')
    expect(within(notice).getByText(`alpha was removed here, but its package ${words}`)).toBeInTheDocument()
    // The row it answers can be far below it.
    expect(seen.some(el => el.contains(notice))).toBe(true)
    await waitFor(() => expect(listedServers()).toEqual(['beta']))
    expect(onSaved).not.toHaveBeenCalled()
  })

  it('says it is saved when the package went with the server', async () => {
    mockApi.mcpApply.mockResolvedValue({ applied: 1, results: [{ name: 'alpha', actions: { kirocrew: 'removed', capability: 'uninstalled' } }] })
    const onSaved = vi.fn()
    renderMcpTab({ onSaved })
    fireEvent.click(within(await openRemoveConfirm('alpha')).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId('mcp-remove-package-left')).toBeNull()
  })

  it('says why a removal failed and keeps the server listed', async () => {
    mockApi.mcpApply.mockResolvedValue({ error: 'config is read-only' })
    renderMcpTab()
    fireEvent.click(within(await openDetails('alpha')).getByRole('button', { name: 'Remove' }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove' }))
    expect(await screen.findByTestId('mcp-remove-error')).toHaveTextContent('config is read-only')
    expect(queryRow('alpha')).toBeInTheDocument()
  })
})

/**
 * #1853: the status probe runs without the OAuth token kiro-cli holds, so a
 * remote OAuth server answers it with 401 while the agent runtime calls the same
 * server fine. The gateway reports that as `needs_auth`, and the page must say
 * only what it knows — the authorization is not visible from here — rather than
 * calling a working server broken or claiming it needs a grant it may already have.
 */
describe('McpTab needs_auth status', () => {
  const remote = (status: string): McpServer => ({
    name: 'atlassian',
    command: '',
    url: 'https://mcp.atlassian.com/v1/sse',
    status,
    source: 'mcp.json',
    enabled: true,
    tools: [],
  })
  const chatLink = () => screen.queryByRole('link', { name: 'a chat' })
  /** The control in the details that signs in here, under whatever name it carries. */
  const signInHere = () => within(screen.getByTestId('mcp-server-detail')).queryByRole('button', { name: /Sign in/ })

  it('renders the not-checked state, not an error', async () => {
    mockApi.mcpServers.mockResolvedValue([remote('needs_auth')])
    renderMcpTab()

    const status = await statusOf('atlassian')
    expect(status).toHaveTextContent('Not checked')
    expect(status.className).toContain('text-muted')
    expect(status.className).not.toContain('text-danger')
    // Nothing is wrong with it, so it does not sit with the rows that need someone.
    expect(groupOf('atlassian')).toBe('ready')
  })

  /**
   * With a challenge AND an absent runtime grant, "nobody has signed in" is a
   * fact rather than a guess, so the row names the action. Everything below
   * turns on that pair being present — absent evidence must keep the vaguer
   * wording, because an older gateway sends none and its servers may be fine.
   */
  it('says a sign-in is needed when the server asked for OAuth and no grant exists', async () => {
    mockApi.mcpServers.mockResolvedValue([
      { ...remote('needs_auth'), authChallenge: true, authGrantPresent: false },
    ])
    renderMcpTab()

    const status = await statusOf('atlassian')
    expect(status).toHaveTextContent('Sign in needed')
    // Still a warning, never an error: nothing is broken, it just needs a sign-in.
    expect(status.className).toContain('text-warn')
    expect(status.className).not.toContain('text-danger')
    expect(groupOf('atlassian')).toBe('attention')
  })

  /**
   * A held grant is its own state, not a fallback to the no-evidence one. The
   * probe ships `authGrantPresent` precisely to tell those apart, so collapsing
   * them would leave every completed sign-in ending on the same word the user
   * started from — a flow with no visible reward.
   *
   * "Signed in" reports the grant kiro-cli holds, which is what was observed. It
   * deliberately does NOT claim the server answers: the probe has no token, so
   * validity is the one thing it cannot check, and the page says so in words.
   */
  it('reports a held runtime grant as signed in, without claiming it still works', async () => {
    mockApi.mcpServers.mockResolvedValue([
      { ...remote('needs_auth'), authChallenge: true, authGrantPresent: true },
    ])
    renderMcpTab()

    const status = await statusOf('atlassian')
    expect(status).toHaveTextContent('Signed in')
    expect(status).not.toHaveTextContent('Connected')
    // Amber is this page's "you need to act" colour, so a resolved row never wears it.
    expect(status.className).not.toContain('text-warn')
    expect(groupOf('atlassian')).toBe('ready')
    expect(await openDetails('atlassian')).toHaveTextContent("Signed in. This page can't list this server's tools; calling one in chat is the real check.")
  })

  it('does not paint a held grant in the tone of a server that answered', async () => {
    // Green would claim the server answers, which the probe cannot check without
    // the runtime's token.
    mockApi.mcpServers.mockResolvedValue([
      { ...remote('needs_auth'), authChallenge: true, authGrantPresent: true },
    ])
    renderMcpTab()
    expect((await statusOf('atlassian')).className).not.toContain('text-ok')
  })

  it('keeps the not-checked wording when the gateway sent no authorization evidence', async () => {
    // An older gateway, or a 401 with no challenge. Telling this user to sign in
    // would be a guess about a server that may already be working, so the row says
    // what the server answered and points at the chat, which can tell.
    mockApi.mcpServers.mockResolvedValue([remote('needs_auth')])
    renderMcpTab()

    await findRow('atlassian')
    expect(reasonOf('atlassian')).toBe('It asks for a sign-in. Try it in a chat.')
    expect(within(rowOf('atlassian')).queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument()
    const details = await openDetails('atlassian')
    expect(statusIn(rowOf('atlassian'))).toHaveTextContent('Not checked')
    expect(details).toHaveTextContent('It asks for a sign-in but does not say how. Use it in a chat to see if it works.')
    expect(details).not.toHaveTextContent('To sign in')
    expect(signInHere()).not.toBeInTheDocument()
  })

  /**
   * The sign-in prompt is raised by Kiro CLI while a session brings its MCP
   * servers up, which happens on a turn. Nothing the dashboard can call from
   * this page starts that, so the page states where the sign-in happens rather
   * than offering a control that cannot perform it.
   */
  it('tells the user where the sign-in happens', async () => {
    mockApi.mcpServers.mockResolvedValue([
      { ...remote('needs_auth'), authChallenge: true, authGrantPresent: false },
    ])
    renderMcpTab()

    const details = await openDetails('atlassian')
    expect(within(details).getByTestId('mcp-server-sign-in')).toHaveTextContent('To sign in, use it in a chat.')
    // The navigation is an affordance, not an instruction: a link to the chat
    // route, because that IS something the page can perform.
    expect(within(details).getByRole('link', { name: 'a chat' })).toHaveAttribute('href', '/chat')
    expect(signInHere()).not.toBeInTheDocument()
    expect(within(details).queryByRole('button', { name: /Authorize/ })).not.toBeInTheDocument()
  })

  it('offers no Sign in button on the row of a server it cannot sign in to', async () => {
    mockApi.mcpServers.mockResolvedValue([
      { ...remote('needs_auth'), authChallenge: true, authGrantPresent: false },
    ])
    renderMcpTab()
    await waitFor(() => expect(mockApi.kirocrewConfig).toHaveBeenCalled())

    // A button here would claim an action this page cannot perform.
    expect(within(await findRow('atlassian')).queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument()
  })

  it('does not show the sign-in guidance once a runtime grant exists', async () => {
    mockApi.mcpServers.mockResolvedValue([
      { ...remote('needs_auth'), authChallenge: true, authGrantPresent: true },
    ])
    renderMcpTab()

    await openDetails('atlassian')
    expect(statusIn(rowOf('atlassian'))).toHaveTextContent('Signed in')
    expect(chatLink()).not.toBeInTheDocument()
  })

  /**
   * #6274: a row that needs a sign-in AND resolves to a curated Connections
   * provider (name === slug AND url === the registry mcp_url) can start the
   * sign-in in place, reusing the headless mint engine — but only while the
   * Connections UI is on, which is the default. A row named like a registry
   * provider whose URL is not the registry's, or an instance that pulled the
   * `connections_ui: false` escape hatch, keeps the chat sentence: the gateway
   * keeps a registry name on the provider path, and with no cards on screen chat
   * is again the only authorize prompt.
   */
  const managed = (overrides: Partial<McpServer> = {}): McpServer => ({
    ...remote('needs_auth'),
    name: 'notion',
    url: 'https://mcp.notion.com/mcp',
    authChallenge: true,
    authGrantPresent: false,
    ...overrides,
  })

  it.each([
    ['connections_ui is on', { connections_ui: true }],
    // The launch flip reaches this surface too: an install that never set the
    // flag gets the same in-place sign-in an explicit `true` gets.
    ['no connections_ui key is set, the shipped default', {}],
  ])('offers an in-place Sign in on a managed row a link names when %s', async (_when, config) => {
    mockApi.kirocrewConfig.mockResolvedValue(config)
    mockApi.mcpServers.mockResolvedValue([managed()])
    await openLinked('notion')

    expect(statusIn(rowOf('notion'))).toHaveTextContent('Sign in needed')
    // The managed row gets the in-place control, not the chat sentence.
    await waitFor(() => expect(signInHere()).toBeInTheDocument())
    expect(chatLink()).not.toBeInTheDocument()
  })

  it('FIX 1: falls back to the chat sentence on a managed row when connections_ui is explicitly false', async () => {
    // The escape hatch has to reach the mint engine, not just the gallery: with
    // `connections_ui: false` even a registry-resolvable row must show the same
    // chat guidance a non-registry row does, because that instance has no cards
    // and chat is once again the only authorize prompt.
    mockApi.kirocrewConfig.mockResolvedValue({ connections_ui: false })
    mockApi.mcpServers.mockResolvedValue([managed()])
    renderMcpTab()

    await openDetails('notion')
    await waitFor(() => expect(mockApi.kirocrewConfig).toHaveBeenCalled())
    expect(statusIn(rowOf('notion'))).toHaveTextContent('Sign in needed')
    expect(chatLink()).toBeInTheDocument()
    expect(signInHere()).not.toBeInTheDocument()
  })

  it('keeps the chat sentence on a non-resolvable row even when connections_ui is on', async () => {
    // A server whose URL is NOT the registry mcp_url does not resolve to a
    // provider, so it never gets a mint control — only the chat guidance, flag
    // on or off.
    mockApi.kirocrewConfig.mockResolvedValue({ connections_ui: true })
    mockApi.mcpServers.mockResolvedValue([managed({ url: 'https://self-hosted.example.com/mcp' })])
    renderMcpTab()

    await openDetails('notion')
    expect(statusIn(rowOf('notion'))).toHaveTextContent('Sign in needed')
    expect(chatLink()).toBeInTheDocument()
    expect(signInHere()).not.toBeInTheDocument()
  })

  /**
   * A remote server the owner added outside the registry signs in in place by its
   * own name: the gateway reads its URL from the owner's config.
   */
  const userAdded = (overrides: Partial<McpServer>): McpServer => ({
    ...remote('needs_auth'),
    name: 'docs-internal',
    url: 'https://docs.example.com/mcp',
    authChallenge: true,
    ownerSignIn: true,
    ...overrides,
  })

  it('offers an in-place Sign in on a user-added remote server that needs one', async () => {
    mockApi.mcpServers.mockResolvedValue([userAdded({ authGrantPresent: false })])
    renderMcpTab()

    await openDetails('docs-internal')
    expect(statusIn(rowOf('docs-internal'))).toHaveTextContent('Sign in needed')
    await waitFor(() => expect(signInHere()).toHaveAccessibleName('Sign in'))
    expect(chatLink()).not.toBeInTheDocument()
  })

  it('starts that sign-in from the row with one press', async () => {
    mockApi.connectionsMintServer.mockReturnValue(new Promise(() => {}))
    mockApi.mcpServers.mockResolvedValue([userAdded({ authGrantPresent: false })])
    renderMcpTab()

    fireEvent.click(within(await findRow('docs-internal')).getByRole('button', { name: 'Sign in' }))
    await waitFor(() => expect(mockApi.connectionsMintServer).toHaveBeenCalledExactlyOnceWith('docs-internal'))
    // Its progress is in the details, which the press opened.
    expect(await screen.findByRole('complementary', { name: 'Details of docs-internal' })).toHaveTextContent('Preparing sign-in…')
  })

  it('names a control that is on the page when it says how to refresh after the sign-in', async () => {
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'docs-internal', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({ slug: 'docs-internal', state: 'waiting', oauth_url: 'https://docs.example.com/authorize' })
    mockApi.mcpServers.mockResolvedValue([userAdded({ authGrantPresent: false })])
    renderMcpTab()
    const row = await findRow('docs-internal')
    vi.useFakeTimers()
    fireEvent.click(within(row).getByRole('button', { name: 'Sign in' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    // A reader who cannot match the instruction to a button is stuck at the last step.
    const hint = screen.getByText(/This updates after you approve/).textContent ?? ''
    const named = /press (.+?)\.$/.exec(hint)?.[1]
    expect(screen.getAllByRole('button').map(b => b.getAttribute('aria-label') || b.textContent?.trim())).toContain(named)
  })

  it('offers Sign in again on a user-added server that holds a grant', async () => {
    mockApi.mcpServers.mockResolvedValue([userAdded({ authGrantPresent: true })])
    renderMcpTab()

    await openDetails('docs-internal')
    expect(statusIn(rowOf('docs-internal'))).toHaveTextContent('Signed in')
    await waitFor(() => expect(signInHere()).toHaveAccessibleName('Sign in again'))
    // The reason sits next to the button, so it does not read as a sign-out, and
    // it says what is missing here is this page's limit, not a broken install.
    expect(screen.getByTestId('mcp-server-sign-in')).toHaveTextContent("Signed in. This page can't check it further, so try it in a chat.")
  })

  it('lists every Always allow grant the page shows no switch for, each turned off by its switch', async () => {
    // A signed-in remote row lists no tools; `project-only` has no row at all.
    mockApi.mcpServers.mockResolvedValue([userAdded({ authGrantPresent: true }), server('alpha')])
    // A write edits the list the next read returns, as the server does.
    let refs = ['@docs-internal/editPage', '@alpha/t1', '@project-only/write']
    mockApi.mcpToolGrants.mockImplementation(async () => ({ grants: refs.map(ref => ({ ref })) }))
    mockApi.mcpToolGrantSet.mockImplementation(async (ref: string, on: boolean) => {
      refs = on ? [...refs, ref] : refs.filter(r => r !== ref)
      return { grants: refs.map(r => ({ ref: r })) }
    })
    renderMcpTab()

    const list = await screen.findByTestId('mcp-other-tool-grants')
    expect(within(list).getByText('@docs-internal/editPage')).toBeInTheDocument()
    expect(within(list).getByText('@project-only/write')).toBeInTheDocument()
    // alpha lists t1, so that grant keeps its rule in alpha's own tool list.
    expect(within(list).queryByText('@alpha/t1')).not.toBeInTheDocument()
    const [editPage, write] = within(list).getAllByRole('switch', { name: 'Always allow' })
    fireEvent.click(editPage)
    await waitFor(() => expect(mockApi.mcpToolGrantSet).toHaveBeenCalledWith('@docs-internal/editPage', false))
    // The removed grant keeps its row, switch off, so focus stays on it.
    await waitFor(() => expect(editPage).toHaveAttribute('aria-checked', 'false'))
    expect(editPage).toBeInTheDocument()
    expect(write).toHaveAttribute('aria-checked', 'true')
  })

  it('offers Sign in again under an OAuth failure on a user-added server', async () => {
    mockApi.mcpServers.mockResolvedValue([userAdded({ status: 'error', error: 'HTTP 401' })])
    renderMcpTab()

    const details = await openDetails('docs-internal')
    expect(within(details).getByTestId('mcp-probe-error')).toHaveTextContent('HTTP 401')
    await waitFor(() => expect(signInHere()).toHaveAccessibleName('Sign in again'))
  })

  it('keeps the chat guidance on a remote server the owner did not add from the dashboard', async () => {
    // An agent, a session or a hand edit can put a remote entry in the config;
    // only the owner's dashboard add records it, so the row offers no mint.
    mockApi.mcpServers.mockResolvedValue([userAdded({ authGrantPresent: false, ownerSignIn: false })])
    renderMcpTab()

    await openDetails('docs-internal')
    expect(statusIn(rowOf('docs-internal'))).toHaveTextContent('Sign in needed')
    expect(chatLink()).toBeInTheDocument()
    expect(signInHere()).not.toBeInTheDocument()
  })

  it('offers no in-place sign-in for a user-added server while connections_ui is off', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ connections_ui: false })
    mockApi.mcpServers.mockResolvedValue([userAdded({ authGrantPresent: false })])
    renderMcpTab()

    await openDetails('docs-internal')
    await waitFor(() => expect(mockApi.kirocrewConfig).toHaveBeenCalled())
    expect(chatLink()).toBeInTheDocument()
    expect(signInHere()).not.toBeInTheDocument()
  })

  /**
   * `max-two-buttons-per-row` (website/AUTOSDE.yaml) caps a horizontal action
   * group at two siblings. A fix, Reconnect and Edit setup all belong to a server
   * Kiro Crew owns, so the cap is asserted on every state of one.
   */
  it.each([
    ['works', { status: 'ok' }],
    ['needs a sign-in', { authChallenge: true, authGrantPresent: false }],
    ['does not answer', { status: 'error', error: 'HTTP 500' }],
    ['refused its key', { status: 'error', error: 'HTTP 401', lastErrorHint: 'auth_rejected' }],
    ['does not start', { status: 'error', error: 'exited with code 1', url: undefined, command: 'docs' }],
  ] as [string, Partial<McpServer>][])('keeps the details action row at two buttons, with Remove on its own line, when the server %s', async (_state, overrides) => {
    mockApi.mcpServers.mockResolvedValue([{ ...remote('needs_auth'), kirocrewManaged: true, ...overrides }])
    renderMcpTab()

    const details = await openDetails('atlassian')
    const actions = within(details).getByRole('button', { name: 'Reconnect' }).parentElement!
    expect(within(actions).getAllByRole('button')).toHaveLength(2)
    const remove = within(details).getByRole('button', { name: 'Remove' })
    expect(actions).not.toContainElement(remove)
    expect(within(remove.parentElement!).getAllByRole('button')).toEqual([remove])
  })

  /** A server that holds a saved key and answered it with an OAuth challenge. */
  const keyOnOAuthServer: McpServer = {
    ...remote('error'), error: 'HTTP 401', headers: { Authorization: '[REDACTED: credential]' }, authChallenge: true,
  }

  it('tells the user a saved key cannot satisfy an OAuth server', async () => {
    mockApi.mcpServers.mockResolvedValue([keyOnOAuthServer])
    renderMcpTab()

    const details = await openDetails('atlassian')
    expect(within(details).getByTestId('mcp-probe-error')).toHaveTextContent('HTTP 401')
    expect(details).toHaveTextContent("This server wants a browser sign-in. The saved key can't work.")
  })

  it('names the step that gets rid of that key', async () => {
    // A new value in the setup form fixes nothing here, so the warning itself has
    // to say that the server must lose the header before a sign-in can work.
    mockApi.mcpServers.mockResolvedValue([keyOnOAuthServer])
    renderMcpTab()

    const warning = within(await openDetails('atlassian')).getByText(/The saved key can't work/)
    expect(warning).toHaveTextContent(/(remove|delete) the (saved )?(key|header)|without the (key|header)/i)
  })

  it('still renders a real failure as an error, its message in the details', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...remote('error'), error: 'HTTP 500' }])
    renderMcpTab()

    const status = await statusOf('atlassian')
    expect(status).toHaveTextContent("Can't connect")
    expect(status.className).toContain('text-danger')
    expect(groupOf('atlassian')).toBe('attention')
    // The row says it in words; the raw text is one press away.
    expect(reasonOf('atlassian')).toBe('The server answered HTTP 500.')
    expect(within(await openDetails('atlassian')).getByTestId('mcp-probe-error')).toHaveTextContent('HTTP 500')
  })
})

/**
 * A `"type": "registry"` pointer has no local command; kiro-cli loads it
 * from the organization's catalog. The row must not read "Can't start / no command".
 */
describe('McpTab registry pointer row', () => {
  const pointer: McpServer = {
    name: 'aws-iac-mcp', command: '', status: 'registry', source: 'mcp.json', enabled: true, tools: [],
  }

  it('reads Not checked and says the organization runs it, never an error', async () => {
    mockApi.mcpServers.mockResolvedValue([pointer])
    renderMcpTab()

    const status = await statusOf('aws-iac-mcp')
    expect(status).toHaveTextContent('Not checked')
    expect(status.className).toContain('text-muted')
    expect(status.className).not.toContain('text-danger')
    expect(groupOf('aws-iac-mcp')).toBe('ready')
    expect(reasonOf('aws-iac-mcp')).toBe('Your organization runs it.')

    const details = await openDetails('aws-iac-mcp')
    expect(details).toHaveTextContent('From your organization')
    expect(within(details).queryByTestId('mcp-probe-error')).not.toBeInTheDocument()
    expect(details).not.toHaveTextContent(/no command/)
  })
})

describe('McpTab: a reading that is out of date (#15516)', () => {
  // A row can be without a fresh reading for two reasons that need different
  // actions: the last result aged past the probe TTL (a new check answers it), or
  // the server crossed the consecutive-failure threshold and every probe pass now
  // skips it (only Reconnect undoes that). The reporter of #15516 saw one word for
  // both and had to find agent.mcp_quarantine_after_failures by hand.
  const aged = (name: string): McpServer => ({ ...server(name), status: 'outdated', probedAt: 1_700_000_000 })
  const stopped = (name: string): McpServer => ({ ...server(name), status: 'outdated', error: '', probeFailures: 3, probeFailing: true })

  it('checks an aged reading by itself, once, when the page opens', async () => {
    let answer!: (rows: McpServer[]) => void
    mockApi.mcpServers.mockResolvedValue([aged('alpha')])
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { answer = resolve }))
    renderMcpTab()
    await waitFor(async () => expect(await statusOf('alpha')).toHaveTextContent('Checking…'))
    mockApi.mcpServers.mockResolvedValue([server('alpha')])
    act(() => { answer([server('alpha')]) })
    await waitFor(async () => expect(await statusOf('alpha')).toHaveTextContent('Connected'))
    expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1)
  })

  // The page runs the first check, so the banner speaks for it. A press gets its own answer.
  it('says that a check of all servers failed while the gateway is away only after a press', async () => {
    let fail!: (e: Error) => void
    mockApi.mcpServers.mockResolvedValue([aged('alpha')])
    mockApi.mcpProbe.mockReturnValueOnce(new Promise((_, no) => { fail = no }))
    renderMcpTab()
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1))
    goAway()
    act(() => { fail(new TypeError('Failed to fetch')) })
    await waitFor(() => expect(checkAll()).toBeEnabled())
    expect(screen.queryByTestId('mcp-check-all-error')).toBeNull()
    mockApi.mcpProbe.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    fireEvent.click(checkAll())
    expect(await screen.findByTestId('mcp-check-all-error')).toHaveTextContent('The status shown is from the last check.')
  })

  it('says when it last checked while the reading stays old, and does not ask again', async () => {
    mockApi.mcpServers.mockResolvedValue([aged('alpha')])
    mockApi.mcpProbe.mockRejectedValue(new Error('HTTP 503'))
    renderMcpTab()
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled())
    await waitFor(async () => expect(await statusOf('alpha')).toHaveTextContent('Not checked'))
    expect(reasonOf('alpha')).toMatch(/^Last checked .+\.$/)
    await waitFor(() => expect(checkAll()).toBeEnabled())
    expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['stopped after repeated failures', stopped('airbnb')],
    // The probe refused to start it and said why: a new check says the same.
    ['refused before any start', { ...server('airbnb'), status: 'outdated', error: 'its secret:// reference is read by the gateway' }],
  ])('starts no check by itself for a server that was %s', async (_why, row) => {
    mockApi.mcpServers.mockResolvedValue([row])
    renderMcpTab()
    await findRow('airbnb')
    await waitFor(() => expect(checkAll()).toBeEnabled())
    expect(mockApi.mcpProbe).not.toHaveBeenCalled()
  })

  it('a stopped server reads as the failure it is, and says what stopped and how to undo it', async () => {
    mockApi.mcpServers.mockResolvedValue([stopped('airbnb')])
    renderMcpTab()
    expect(await statusOf('airbnb')).toHaveTextContent("Can't start")
    expect(groupOf('airbnb')).toBe('attention')
    expect(within(await openDetails('airbnb')).getByTestId('mcp-checks-stopped')).toHaveTextContent(
      'Checks stopped after 3 failures. Reconnect starts them again. Chats can still try it.',
    )
  })
})

describe('McpTab declared-vs-handshake status', () => {
  it('a declared server reads "Not checked", never "Connected"', async () => {
    // probeMode 'declared' means the tool list came from the package's own
    // static declaration — nothing spawned the server. Calling it Connected, as a
    // handshake-proven row is, asserts something no one verified.
    mockApi.mcpServers.mockResolvedValue([
      { ...server('managed'), probeMode: 'declared', probedAt: 1_700_000_000 },
    ])
    renderMcpTab()
    expect(await statusOf('managed')).toHaveTextContent('Not checked')
  })

  it('a handshake-proven server reads "Connected"', async () => {
    mockApi.mcpServers.mockResolvedValue([
      { ...server('real'), probeMode: 'handshake', probedAt: 1_700_000_000 },
    ])
    renderMcpTab()
    expect(await statusOf('real')).toHaveTextContent('Connected')
  })
})

describe('McpTab status legend (#8359)', () => {
  // A hover-only `title` is unreachable by keyboard, touch and AT, so what each
  // status word means lives behind a real button, for every word at once.
  it('explains every status word from one button', async () => {
    renderMcpTab()
    await findRow('alpha')
    fireEvent.click(screen.getByRole('button', { name: 'What the statuses mean' }))
    const legend = await screen.findByTestId('mcp-status-legend')
    const meanings = Object.fromEntries(within(legend).getAllByRole('term').map(term => [
      term.textContent, term.nextElementSibling?.textContent,
    ]))
    expect(meanings).toEqual({
      Connected: 'It answers and lists its tools.',
      'Signed in': 'You are signed in. Use it in a chat to confirm it works.',
      'Sign in needed': 'Chats can use it after you sign in.',
      "Can't connect": 'It could not be used at the last check.',
      "Can't start": 'Its program did not start on this computer.',
      'Not checked': "It can't be checked from here. Chats can still use it.",
      'Blocked by policy': 'Your organization does not allow it.',
      Off: 'Chats do not get it.',
    })
  })
})

describe('McpTab: a server that failed its checks', () => {
  const failing = (): McpServer => ({
    ...server('airbnb'),
    status: 'error',
    error: 'timeout after 15s',
    probeFailures: 3,
    probeFailing: true,
  })
  const rowReconnect = async () => within(await findRow('airbnb')).findByRole('button', { name: 'Reconnect' })
  const reconnectFailed = async () => within(await openDetails('airbnb')).queryByTestId('mcp-reconnect-failed')

  it('says that checks stopped alongside its real error', async () => {
    mockApi.mcpServers.mockResolvedValue([failing()])
    renderMcpTab()
    expect(await statusOf('airbnb')).toHaveTextContent("Can't start")
    const details = await openDetails('airbnb')
    expect(within(details).getByTestId('mcp-probe-error')).toHaveTextContent('timeout after 15s')
    expect(within(details).getByTestId('mcp-checks-stopped')).toHaveTextContent('after 3 failures')
  })

  it('a healthy server says nothing of the kind, and its row offers no Reconnect', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha')])
    renderMcpTab()
    expect(await statusOf('alpha')).toHaveTextContent('Connected')
    expect(within(rowOf('alpha')).queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument()
    expect(within(await openDetails('alpha')).queryByTestId('mcp-checks-stopped')).not.toBeInTheDocument()
  })

  it('a failing server below the threshold is not called stopped yet', async () => {
    // probeFailures without `probeFailing` is the counting state. Saying checks
    // stopped would be untrue: the next pass still checks it.
    mockApi.mcpServers.mockResolvedValue([
      { ...server('airbnb'), status: 'error', probeFailures: 1 },
    ])
    renderMcpTab()
    expect(await statusOf('airbnb')).toHaveTextContent("Can't start")
    expect(within(await openDetails('airbnb')).queryByTestId('mcp-checks-stopped')).not.toBeInTheDocument()
  })

  it('Reconnect releases the stopped server, then checks that server again', async () => {
    mockApi.mcpServers.mockResolvedValue([failing()])
    mockApi.mcpResetProbeFailures.mockResolvedValue({ ok: true, name: 'airbnb', released: true })
    // The fresh probe is the backend's own reading of the server, so the status
    // changes because the server answered, not because the click happened.
    mockApi.mcpProbeOne.mockResolvedValue(server('airbnb'))
    renderMcpTab()
    const btn = await rowReconnect()
    // The probe also rewrites the backend's cached row, so a refetch after it
    // reads the healthy row too.
    mockApi.mcpServers.mockResolvedValue([server('airbnb')])
    fireEvent.click(btn)

    await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalledWith('airbnb'))
    // One press does both steps, in order: the reporter of the Slack thread had
    // to find a second control (the refresh button) after the first.
    expect(mockApi.mcpResetProbeFailures).toHaveBeenCalledWith('airbnb')
    expect(mockApi.mcpResetProbeFailures.mock.invocationCallOrder[0])
      .toBeLessThan(mockApi.mcpProbeOne.mock.invocationCallOrder[0])
    await waitFor(async () => expect(await statusOf('airbnb')).toHaveTextContent('Connected'))
    expect(within(await openDetails('airbnb')).queryByTestId('mcp-checks-stopped')).not.toBeInTheDocument()
  })

  it('a failed release leaves the server stopped, and says the check could not run', async () => {
    mockApi.mcpServers.mockResolvedValue([failing()])
    mockApi.mcpResetProbeFailures.mockRejectedValue(new Error('rebuild failed'))
    renderMcpTab()
    const details = await openDetails('airbnb')
    fireEvent.click(within(details).getByRole('button', { name: 'Reconnect' }))
    expect(await within(details).findByTestId('mcp-reconnect-failed')).toHaveTextContent('The check could not run.')
    // A release that failed is not followed by a probe that could hide it.
    expect(mockApi.mcpProbeOne).not.toHaveBeenCalled()
    // Still there: the page reflects the server, not the click.
    expect(within(details).getByTestId('mcp-checks-stopped')).toBeInTheDocument()
  })

  it('a check that fails to run after the release is said too', async () => {
    mockApi.mcpServers.mockResolvedValue([failing()])
    mockApi.mcpResetProbeFailures.mockResolvedValue({ ok: true, name: 'airbnb', released: true })
    mockApi.mcpProbeOne.mockRejectedValue(new Error('MCP config is busy; retry'))
    renderMcpTab()
    const details = await openDetails('airbnb')
    fireEvent.click(within(details).getByRole('button', { name: 'Reconnect' }))
    expect(await within(details).findByTestId('mcp-reconnect-failed')).toHaveTextContent('The status shown is from the last check.')
    expect(mockApi.mcpProbeOne).toHaveBeenCalledWith('airbnb')
  })

  it('a Reconnect pressed on the row that could not run is said without opening the server', async () => {
    mockApi.mcpServers.mockResolvedValue([failing()])
    mockApi.mcpResetProbeFailures.mockRejectedValue(new Error('rebuild failed'))
    renderMcpTab()
    fireEvent.click(await rowReconnect())
    await waitFor(() => expect(mockApi.mcpResetProbeFailures).toHaveBeenCalled())
    // The press did nothing the reader can see otherwise: the row reads as before.
    expect(await screen.findByText(/The check could not run/)).toBeInTheDocument()
  })

  // The release succeeded but the check after it failed, so the notice says the
  // status is old. A later fresh check makes that untrue.
  async function failedReconnect() {
    mockApi.mcpServers.mockResolvedValue([failing()])
    mockApi.mcpResetProbeFailures.mockResolvedValue({ ok: true, name: 'airbnb', released: true })
    mockApi.mcpProbeOne.mockRejectedValueOnce(new Error('MCP config is busy; retry'))
    renderMcpTab()
    fireEvent.click(await rowReconnect())
    await openDetails('airbnb')
    await screen.findByTestId('mcp-reconnect-failed')
  }

  it('a Check all that could not run says so and can be tried again', async () => {
    renderMcpTab()
    await findRow('alpha')
    mockApi.mcpProbe.mockRejectedValueOnce(new Error('HTTP 503'))
    fireEvent.click(checkAll())
    const notice = await screen.findByTestId('mcp-check-all-error')
    expect(notice).toHaveTextContent('The status shown is from the last check.')
    mockApi.mcpProbe.mockResolvedValue([server('alpha'), server('beta')])
    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByTestId('mcp-check-all-error')).toBeNull())
    expect(mockApi.mcpProbe).toHaveBeenCalledTimes(2)
  })

  it('a later Check all clears the failed Reconnect notice', async () => {
    await failedReconnect()
    await closeDetails()
    mockApi.mcpProbe.mockResolvedValue([server('airbnb')])
    mockApi.mcpServers.mockResolvedValue([server('airbnb')])
    fireEvent.click(checkAll())
    await waitFor(async () => expect(await statusOf('airbnb')).toHaveTextContent('Connected'))
    expect(await reconnectFailed()).not.toBeInTheDocument()
  })

  it('a Check all that lands while Reconnect is still running does not hide its failure', async () => {
    // Only a FAILED Reconnect is reset by a fresh check. One still in flight must
    // keep its pending state and, when it fails, still say so.
    let failRelease!: (e: Error) => void
    mockApi.mcpServers.mockResolvedValue([failing(), server('beta')])
    mockApi.mcpResetProbeFailures.mockReturnValue(new Promise((_, reject) => { failRelease = reject }))
    mockApi.mcpProbe.mockResolvedValue([failing(), server('beta')])
    renderMcpTab()
    fireEvent.click(await rowReconnect())
    await waitFor(() => expect(mockApi.mcpResetProbeFailures).toHaveBeenCalledWith('airbnb'))
    fireEvent.click(checkAll())
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalled())
    // The round has settled; the Reconnect is still running, so it offers no second one.
    await waitFor(() => expect(checkAll()).toBeEnabled())
    expect(statusIn(rowOf('airbnb'))).toHaveTextContent('Checking…')
    expect(within(rowOf('airbnb')).queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument()
    expect(within(await openRowMenu('airbnb')).getByRole('menuitem', { name: 'Reconnect' })).toHaveAttribute('aria-disabled', 'true')
    await closeMenu()
    act(() => { failRelease(new Error('MCP config is busy; retry')) })
    await waitFor(() => expect(statusIn(rowOf('airbnb'))).toHaveTextContent("Can't start"))
    expect(await reconnectFailed()).toHaveTextContent('The status shown is from the last check.')
  })

  it('a later Reconnect that runs clears the failed one\'s notice', async () => {
    await failedReconnect()
    mockApi.mcpServers.mockResolvedValue([server('airbnb')])
    mockApi.mcpProbeOne.mockResolvedValue(server('airbnb'))
    fireEvent.click(within(screen.getByTestId('mcp-server-detail')).getByRole('button', { name: 'Reconnect' }))
    await waitFor(() => expect(screen.queryByTestId('mcp-reconnect-failed')).not.toBeInTheDocument())
    await waitFor(() => expect(statusIn(rowOf('airbnb'))).toHaveTextContent('Connected'))
  })
})

describe('McpTab: a server the organization does not allow', () => {
  it('says so, with every switch inert and no check to run', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...server('shady'), policyBlocked: 'Not on the approved list.' }])
    renderMcpTab()
    const status = await statusOf('shady')
    expect(status).toHaveTextContent('Blocked by policy')
    expect(status.className).not.toContain('text-danger')
    expect(groupOf('shady')).toBe('attention')
    expect(reasonOf('shady')).toBe('Your organization does not allow this server.')
    expect(chatSwitch('shady')).toHaveAttribute('aria-disabled', 'true')
    expect(chatSwitch('shady')).toHaveAttribute('aria-checked', 'false')

    const details = await openDetails('shady')
    expect(within(details).getByTestId('mcp-policy-blocked')).toHaveTextContent('Not on the approved list. Ask your admin to allow it.')
    for (const scope of ['kirocrew', 'kiroGlobal']) expect(scopeSwitch(scope)).toHaveAttribute('aria-disabled', 'true')
    expect(within(details).queryByRole('combobox')).not.toBeInTheDocument()
    expect(within(details).queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument()
  })
})

/**
 * A server marked disabled in the shared Kiro MCP config stays in this list
 * through a sync or probe, as the Kiro IDE keeps it. This suite pins how the page
 * shows it — present, in the Off group, its switches inert, its details saying
 * which file to edit, Remove still live and honest about what it does — and that
 * nothing changes for enabled rows or for Kiro Crew's own consent-disabled rows
 * (#13075). Which of the two disabled states a row is in comes from the backend's
 * `disabledIn`, never from `enabled` + `kirocrewManaged`.
 */
describe('McpTab disabled-in-config rows', () => {
  const SHARED_FILE = '~/.kiro/settings/mcp.json'
  const disabledInConfig = (over: Partial<McpServer> = {}): McpServer => ({
    ...server('figma'),
    status: 'disabled',
    enabled: false,
    kirocrewManaged: false,
    disabledIn: 'shared',
    disabledInFile: SHARED_FILE,
    tools: [],
    ...over,
  })
  const consentDisabled = (): McpServer => ({
    ...server('weather'),
    status: 'disabled',
    enabled: false,
    kirocrewManaged: true,
    disabledIn: 'kirocrew',
    disabledInFile: null,
    tools: [],
  })
  const whereOf = async (name: string) => within(await openDetails(name)).getByTestId('mcp-disabled-in-config-where')
  const dimmedIcon = (name: string) => rowOf(name).querySelector('.opacity-50')

  it('keeps the disabled server in the list, in the Off group, dimmed but not as an error', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), disabledInConfig()])
    renderMcpTab()
    const status = await statusOf('figma')
    // Same list as the enabled rows, counted with the servers that are off.
    expect(listedServers()).toEqual(['alpha', 'figma'])
    expect(within(screen.getByRole('region', { name: 'Off' })).getByRole('heading')).toHaveTextContent('Off 1')
    // A deliberate disable is an off switch: the muted tone, never the error
    // tone the invalid-value row wears.
    expect(status).toHaveTextContent('Off')
    expect(status.className).toContain('text-muted')
    expect(status.className).not.toContain('text-danger')
    // Its line says why, which the word alone cannot.
    expect(reasonOf('figma')).toBe('Turned off in a Kiro config file.')
    // Only the icon dims: a dimmed live control reads as disabled, and Remove is live.
    expect(dimmedIcon('figma')).not.toBeNull()
    expect(within(await openRowMenu('figma')).getByRole('menuitem', { name: 'Remove' })).not.toHaveAttribute('aria-disabled')
    await closeMenu()
  })

  it('says which file disabled it and where to turn it back on', async () => {
    // In words, not only in hover text: a keyboard or touch user never sees a
    // `title`, and this is what the reader came to find out.
    mockApi.mcpServers.mockResolvedValue([disabledInConfig()])
    renderMcpTab()
    const where = await whereOf('figma')
    // Honest about the missing affordance: this page has no re-enable switch
    // (a separate decision), so the line says editing the file is the way -- and
    // hands over the one thing it can, the path, as a chip that copies it.
    expect(where).toHaveTextContent(`Disabled in ${SHARED_FILE}. Editing this file lifts its disable; another config may still keep the server off.`)
    expect(where).not.toHaveTextContent('To turn it back on')
    const chip = within(where).getByTestId('mcp-disabled-in-config-path')
    expect(chip).toHaveTextContent(SHARED_FILE)
    expect(chip).toHaveAttribute('aria-label', `Copy the path ${SHARED_FILE}`)
    expect(chip.getAttribute('title')).toBe('Copy path')
    fireEvent.click(chip)
    expect(mockCopy).toHaveBeenCalledWith(SHARED_FILE)
    await waitFor(() => expect(chip).toHaveAttribute('data-copied', 'true'))
    expect(chip.getAttribute('title')).toBe('Copied')
  })

  it('hands the same path over from the closed row, and says when the copy was refused', async () => {
    mockApi.mcpServers.mockResolvedValue([disabledInConfig()])
    renderMcpTab()
    const copy = within(await findRow('figma')).getByRole('button', { name: 'Copy path' })
    fireEvent.click(copy)
    await waitFor(() => expect(mockCopy).toHaveBeenCalledWith(SHARED_FILE))
    expect(screen.queryByTestId('mcp-copy-path-failed')).not.toBeInTheDocument()
    mockCopy.mockResolvedValueOnce({ ok: false, hadAsyncApi: false })
    fireEvent.click(copy)
    expect(await screen.findByTestId('mcp-copy-path-failed')).toHaveTextContent('Copy failed')
  })

  it('shows a path holding markup or placeholders exactly as stored (#22834)', async () => {
    // The path is stored text: <Trans> must never parse it as markup or fill
    // its placeholders.
    const odd = '~/<i>x</i>/{{file}}/mcp.json'
    mockApi.mcpServers.mockResolvedValue([disabledInConfig({ disabledInFile: odd })])
    renderMcpTab()
    const where = await whereOf('figma')
    expect(where).toHaveTextContent(`Disabled in ${odd}. Editing this file lifts its disable`)
    expect(within(where).getByTestId('mcp-disabled-in-config-path')).toHaveTextContent(odd)
    expect(where.querySelector('i')).toBeNull()
  })

  it('names the shared MCP config when the backend cannot name the file', async () => {
    mockApi.mcpServers.mockResolvedValue([disabledInConfig({ disabledInFile: null })])
    renderMcpTab()
    // No path to copy, so neither the row nor the details offers to.
    expect(within(await findRow('figma')).queryByRole('button', { name: 'Copy path' })).not.toBeInTheDocument()
    const where = await whereOf('figma')
    expect(where).toHaveTextContent('Disabled in the shared MCP config. Editing that config lifts its disable; another config may still keep the server off.')
    expect(where).not.toHaveTextContent('~/')
    expect(within(where).queryByTestId('mcp-disabled-in-config-path')).not.toBeInTheDocument()
  })

  it('reports a refused copy in place through ErrorNotice with the hand-off, never as Copied', async () => {
    // `copyWithOutcome` reports the clipboard refusing: no async API (a plain-HTTP
    // gateway) or a denied permission. That outcome is an error the user must
    // see and the agent can act on: it renders through `ErrorNotice` (the repo's
    // one error surface) WITH the standard hand-off, backed by a journaled report
    // whose code names the failure and whose detail is the raw reason. The chip
    // stays out of its "Copied" state. Red under a silent `if (!ok) return`,
    // and red again under a notice without `askAgent`.
    mockCopy.mockResolvedValueOnce({ ok: false, hadAsyncApi: false })
    mockApi.mcpServers.mockResolvedValue([disabledInConfig()])
    renderMcpTab()
    const where = await whereOf('figma')
    const chip = within(where).getByTestId('mcp-disabled-in-config-path')
    fireEvent.click(chip)
    const notice = await within(where).findByTestId('mcp-disabled-in-config-path-copy-failed')
    expect(notice).toHaveTextContent('Copy failed')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(within(notice).getByText('Ask the agent')).toBeInTheDocument()
    // Stacked on its own line (the notice's block shape), never inline beside the
    // chip: the sentence's row holds the chip, the notice holds Ask the agent +
    // Dismiss -- no row carries more than two actions.
    expect(notice.tagName).toBe('DIV')
    expect(within(notice).getAllByRole('button').length).toBeLessThanOrEqual(2)
    expect(notice.compareDocumentPosition(chip) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy()
    expect(chip).not.toHaveAttribute('data-copied')
    expect(chip.getAttribute('title')).toBe('Copy path')
    // The journal holds the structured report the hand-off carries.
    const report = recentErrors().find(r => r.message === 'Copy failed')
    expect(report?.code).toBe('clipboard_unavailable')
    expect(report?.source).toBe('system')
    expect(report?.detail).toBeUndefined()
    // A denied permission is told apart from an absent API.
    mockCopy.mockResolvedValueOnce({ ok: false, hadAsyncApi: true, asyncError: Object.assign(new Error('denied'), { name: 'NotAllowedError' }) })
    fireEvent.click(chip)
    await waitFor(() => expect(recentErrors().some(r => r.code === 'clipboard_denied' && r.detail?.includes('denied'))).toBe(true))
    // Dismissable.
    fireEvent.click(within(within(where).getByTestId('mcp-disabled-in-config-path-copy-failed')).getByRole('button', { name: /dismiss|close/i }))
    expect(within(where).queryByTestId('mcp-disabled-in-config-path-copy-failed')).not.toBeInTheDocument()
  })

  it('names the invalid value, not a switch, when the backend read "disabled" fail-closed', async () => {
    // `"disabled": "false"` (a string) is read fail-closed by the backend -- an
    // invalid value never launches a server -- and "set it to false" would be
    // the wrong instruction for a value that already reads "false". The row
    // says what is wrong and where, and it reads as an ERROR to repair, not as
    // an off switch: in the error tone, with the servers that need someone, and
    // not dimmed. The controls stay inert as for any shared-config disable -- the
    // fix lives in the shared file.
    mockApi.mcpServers.mockResolvedValue([disabledInConfig({ disabledReason: 'invalid' })])
    renderMcpTab()
    const status = await statusOf('figma')
    expect(status).toHaveTextContent("Can't start")
    expect(status.className).toContain('text-danger')
    expect(status.className).not.toContain('text-muted')
    expect(groupOf('figma')).toBe('attention')
    expect(reasonOf('figma')).toBe('Its "disabled" setting is not true or false.')
    expect(dimmedIcon('figma')).toBeNull()
    expect(chatSwitch('figma')).toHaveAttribute('aria-disabled', 'true')

    const where = await whereOf('figma')
    expect(where).toHaveTextContent(`Disabled: invalid "disabled" value in ${SHARED_FILE}. Set it to true or false there.`)
    expect(where).not.toHaveTextContent('To turn it back on')
    expect(where).toHaveAttribute('data-disabled-reason', 'invalid')
    // The repair line names the file as the same copyable chip.
    expect(within(where).getByTestId('mcp-disabled-in-config-path')).toHaveTextContent(SHARED_FILE)
    // Still inert -- this page cannot repair the value.
    for (const scope of ['kirocrew', 'kiroGlobal']) expect(scopeSwitch(scope)).toHaveAttribute('aria-disabled', 'true')
  })

  it('names the shared MCP config for an invalid value when the backend cannot name the file', async () => {
    mockApi.mcpServers.mockResolvedValue([disabledInConfig({ disabledReason: 'invalid', disabledInFile: null })])
    renderMcpTab()
    const where = await whereOf('figma')
    expect(where).toHaveTextContent('Disabled: invalid "disabled" value in the shared MCP config. Set it to true or false there.')
    expect(where).not.toHaveTextContent('~/')
  })

  it('keeps the switch wording for a real disable, whatever else the row carries', async () => {
    // `disabledReason: null` is the backend's "a real true is the story".
    mockApi.mcpServers.mockResolvedValue([disabledInConfig({ disabledReason: null })])
    renderMcpTab()
    const where = await whereOf('figma')
    expect(where).toHaveTextContent(`Disabled in ${SHARED_FILE}. Editing this file lifts its disable; another config may still keep the server off.`)
    expect(where).not.toHaveTextContent('invalid')
    expect(where).not.toHaveAttribute('data-disabled-reason')
    expect(statusIn(rowOf('figma'))).toHaveTextContent('Off')
  })

  it('renders the switches inert and Remove live and honest', async () => {
    mockApi.mcpApply.mockResolvedValue({ applied: 1 })
    // Its presence still reads on in both places: the shared disable outranks it.
    mockApi.mcpServers.mockResolvedValue([disabledInConfig({ presence: { kirocrew: true, kiroGlobal: true } })])
    renderMcpTab()
    await findRow('figma')
    // The row's own switch is off (#13076) and a press stages nothing.
    expect(chatSwitch('figma')).toHaveAttribute('aria-disabled', 'true')
    expect(chatSwitch('figma')).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(chatSwitch('figma'))
    expect(stagedBar()).toBeNull()

    const details = await openDetails('figma')
    // Both switches say why they are inert, and each keeps its OWN scope name:
    // without it they read to a screen reader as two unnamed inert controls.
    for (const [scope, label] of [['kirocrew', 'Kiro Crew'], ['kiroGlobal', 'Kiro CLI and IDE']] as const) {
      const sw = scopeSwitch(scope)
      expect(sw).toHaveAccessibleName(label)
      expect(sw).toHaveAttribute('aria-disabled', 'true')
      expect(sw).toHaveAttribute('aria-checked', 'false')
      expect(sw.closest('[title]')?.getAttribute('title')).toBe(`${label}: off (disabled in the shared MCP config; change it there)`)
    }
    // No re-enable control exists on this page for it (a separate decision).
    expect(within(details).queryByRole('button', { name: /Enable|Reconnect/ })).not.toBeInTheDocument()

    // Remove still purges the name from every config, the shared file included, so
    // it stays live and its question says exactly that.
    fireEvent.click(within(details).getByRole('button', { name: 'Remove' }))
    const dialog = await screen.findByRole('dialog', { name: 'Remove figma?' })
    expect(dialog).toHaveTextContent('Removes this server from every MCP config, including the shared one it is disabled in.')
    mockApi.mcpServers.mockResolvedValue([])
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledExactlyOnceWith([{ name: 'figma', uninstall: true }]))
    await waitFor(() => expect(queryRow('figma')).toBeNull())
  })

  it('renders a store-managed server that the shared config disables inert, not as a consent row', async () => {
    // The dual-scope corner: the entry is in Kiro Crew's store (so the row is
    // `kirocrewManaged`) but the SHARED config carries the disable. Offering the
    // consent step here would offer a re-enable that cannot land — lifting the
    // store's flag leaves the shared one — so the backend's `disabledIn`
    // decides, not `kirocrewManaged`.
    mockApi.mcpServers.mockResolvedValue([disabledInConfig({ kirocrewManaged: true })])
    renderMcpTab()
    await findRow('figma')
    expect(reasonOf('figma')).toBe('Turned off in a Kiro config file.')
    expect(chatSwitch('figma')).toHaveAttribute('aria-disabled', 'true')
    const details = await openDetails('figma')
    expect(within(details).getByTestId('mcp-disabled-in-config-where')).toBeInTheDocument()
    expect(scopeSwitch('kirocrew')).toHaveAttribute('aria-disabled', 'true')
    // Still the store's entry: it keeps its setup form.
    expect(within(details).getByRole('button', { name: 'Edit setup' })).toBeEnabled()
  })

  it('leaves enabled rows as they were', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha'), disabledInConfig()])
    renderMcpTab()
    expect(await statusOf('alpha')).toHaveTextContent('Connected')
    expect(groupOf('alpha')).toBe('ready')
    expect(dimmedIcon('alpha')).toBeNull()
    expect(reasonOf('alpha')).toBe('1 tool')
    expect(chatSwitch('alpha')).not.toHaveAttribute('aria-disabled')
    const details = await openDetails('alpha')
    expect(within(details).queryByTestId('mcp-disabled-in-config-where')).not.toBeInTheDocument()
    expect(scopeSwitch('kirocrew')).not.toHaveAttribute('aria-disabled')
    expect(scopeSwitch('kirocrew').closest('[title]')).toBeNull()
    expect(within(details).getByRole('button', { name: 'Remove' })).toBeEnabled()
  })

  it('keeps the controls on a consent-disabled row from Kiro Crew\u2019s own store', async () => {
    // A registry install or custom add lands disabled in the Kiro Crew scope
    // until the user enables it — with its switch and Apply, on THIS page. That
    // row is off too, and counts as such, but no config file outside Kiro Crew
    // turned it off, so it keeps every control it had.
    mockApi.mcpServers.mockResolvedValue([consentDisabled(), disabledInConfig()])
    renderMcpTab()
    await findRow('weather')
    expect(within(screen.getByRole('region', { name: 'Off' })).getByRole('heading')).toHaveTextContent('Off 2')
    expect(reasonOf('weather')).toBe('')
    expect(chatSwitch('weather')).not.toHaveAttribute('aria-disabled')
    // The consent step still stages a change.
    fireEvent.click(chatSwitch('weather'))
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
    const details = await openDetails('weather')
    expect(within(details).queryByTestId('mcp-disabled-in-config-where')).not.toBeInTheDocument()
    expect(within(details).getByRole('button', { name: 'Remove' })).toBeEnabled()
  })
})

/**
 * A probe that refused a spec-declared temp still answers `ok` (it ran
 * with the managed temp), so the details must say what was ignored and why rather
 * than leaving that fact in the journal alone.
 */
describe('McpTab declared-temp refusal', () => {
  it('shows the refused key, path and cause on an ok server, and keeps it Connected', async () => {
    mockApi.mcpServers.mockResolvedValue([{
      ...server('tempy'),
      tempRefusals: [{ key: 'TMPDIR', path: '/data/run/custom-tmp', cause: 'sealed' }],
    }])
    renderMcpTab()
    const note = within(await openDetails('tempy')).getByText(/Declared TMPDIR=\/data\/run\/custom-tmp was ignored/)
    expect(note).toHaveTextContent('it is inside the read-only runtime folder')
    expect(note).toHaveTextContent('managed temp folder instead')
    expect(statusIn(rowOf('tempy'))).toHaveTextContent('Connected')
  })

  it('renders a failed location check through ErrorNotice with the agent hand-off', async () => {
    mockApi.mcpServers.mockResolvedValue([{
      ...server('tempy'),
      tempRefusals: [{ key: 'TMP', path: '/data/run/t', cause: 'check-failed' }],
    }])
    renderMcpTab()
    const notice = within(await openDetails('tempy')).getByTestId('mcp-temp-refusal-check-failed')
    expect(notice).toHaveTextContent('Declared TMP=/data/run/t was ignored because the location check failed.')
    expect(within(notice).getAllByRole('button').length).toBeGreaterThan(0)
    expect(statusIn(rowOf('tempy'))).toHaveTextContent('Connected')
  })

  it('renders nothing extra for a server with no refusal', async () => {
    renderMcpTab()
    expect(await openDetails('alpha')).not.toHaveTextContent(/was ignored because/)
  })
})

describe('McpTab: the tools of a server that failed its check', () => {
  const localHttp = (over: Partial<McpServer>): McpServer => ({
    ...server('local-http'), status: 'error', error: 'Cannot connect to host', probeFailures: 3, probeFailing: true, ...over,
  })

  it('shows the error text and the last tool list together', async () => {
    mockApi.mcpServers.mockResolvedValue([localHttp({ tools: ['a', 'b', 'c'] })])
    renderMcpTab()
    const details = await openDetails('local-http')
    expect(within(details).getByTestId('mcp-probe-error')).toHaveTextContent('Cannot connect to host')
    for (const tool of ['a', 'b', 'c']) expect(toolRule(tool)).toBeEnabled()
  })

  it('keeps focus on a tool while a check turns the server to an error', async () => {
    const skipped = { ...server('slow'), status: 'outdated', tools: ['a', 'b'], probeFailures: 3, probeFailing: true }
    mockApi.mcpServers.mockResolvedValue([skipped])
    mockApi.mcpResetProbeFailures.mockResolvedValue({ ok: true, name: 'slow', released: true })
    const failed = { ...skipped, status: 'error', error: 'timeout' }
    mockApi.mcpProbeOne.mockResolvedValue(failed)
    renderMcpTab()
    const details = await openDetails('slow')
    const rule = toolRule('a')
    // The check rewrites the gateway's cached row, so the read after it says the same.
    mockApi.mcpServers.mockResolvedValue([failed])
    fireEvent.click(within(details).getByRole('button', { name: 'Reconnect' }))
    rule.focus()
    expect(await within(details).findByTestId('mcp-probe-error')).toHaveTextContent('timeout')
    expect(rule).toHaveFocus()
  })

  it('shows a granted tool in its server alone, not under the list too', async () => {
    mockApi.mcpServers.mockResolvedValue([localHttp({ tools: ['a'] })])
    mockApi.mcpToolGrants.mockResolvedValue({ grants: [{ ref: '@local-http/a' }, { ref: '@project-only/write' }] })
    renderMcpTab()
    const other = await screen.findByTestId('mcp-other-tool-grants')
    expect(within(other).getByText('@project-only/write')).toBeInTheDocument()
    expect(within(other).queryByText('@local-http/a')).not.toBeInTheDocument()
    await openDetails('local-http')
    // One place per grant: the tool's own rule, and the switch under the list.
    await waitFor(() => expect(toolRule('a')).toHaveValue('always'))
    expect(screen.getAllByRole('switch', { name: 'Always allow', checked: true })).toHaveLength(1)
  })

  it.each([[['a']], [[]]])('shows a timeout with tools %j', async (tools: string[]) => {
    mockApi.mcpServers.mockResolvedValue([localHttp({ error: 'timeout', tools })])
    renderMcpTab()
    const details = await openDetails('local-http')
    expect(within(details).getByTestId('mcp-probe-error')).toHaveTextContent('timeout')
    expect(within(details).queryAllByTestId('mcp-tools-panel')).toHaveLength(tools.length)
  })
})

/**
 * #13076: whether Kiro Crew sessions get a server is a control, and it has to read
 * as one: a real switch that says its state to assistive tech, and words, not
 * colour alone, for a change that waits for Apply.
 */
describe('McpTab switches (#13076)', () => {
  it('reports on/off state as a switch and stages a change on press', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha')])
    renderMcpTab()
    await findRow('alpha')
    expect(chatSwitch('alpha')).toHaveAttribute('aria-checked', 'true')
    expect(stagedBar()).toBeNull()

    fireEvent.click(chatSwitch('alpha'))
    expect(chatSwitch('alpha')).toHaveAttribute('aria-checked', 'false')
    expect(reasonOf('alpha')).toBe('Off after you apply.')
    expect(stagedBar()).toHaveTextContent('1 change not applied yet')
    // Staged, not written.
    expect(mockApi.mcpApply).not.toHaveBeenCalled()

    // Pressed back, there is nothing left to apply.
    fireEvent.click(chatSwitch('alpha'))
    expect(chatSwitch('alpha')).toHaveAttribute('aria-checked', 'true')
    expect(stagedBar()).toBeNull()
  })

  it('shows the same staged change in the details', async () => {
    renderMcpTab()
    await findRow('alpha')
    fireEvent.click(chatSwitch('alpha'))
    await openDetails('alpha')
    expect(scopeSwitch('kirocrew')).toHaveAttribute('aria-checked', 'false')
    expect(scopeSwitch('kirocrew').closest('[title]')?.getAttribute('title')).toBe('Off after you apply.')
    expect(scopeSwitch('kiroGlobal').closest('[title]')).toBeNull()
  })

  it('an off global scope reads as an unchecked switch', async () => {
    mockApi.mcpServers.mockResolvedValue([server('alpha')])
    renderMcpTab()
    await openDetails('alpha')
    expect(scopeSwitch('kiroGlobal')).toHaveAccessibleName('Kiro CLI and IDE')
    expect(scopeSwitch('kiroGlobal')).toHaveAttribute('aria-checked', 'false')
  })

  it('sends every staged switch and tool in one Apply', async () => {
    mockApi.mcpApply.mockResolvedValue({ applied: 2 })
    renderMcpTab()
    await findRow('alpha')
    fireEvent.click(chatSwitch('alpha'))
    await openDetails('beta')
    chooseToolRule('t1', 'off')
    expect(stagedBar()).toHaveTextContent('2 changes not applied yet')
    fireEvent.click(applyButton())
    await waitFor(() => expect(mockApi.mcpApply).toHaveBeenCalledExactlyOnceWith([
      { name: 'alpha', kirocrew: false, kiroGlobal: false },
      { name: 'beta', kirocrew: true, kiroGlobal: false, toolOverrides: { t1: false } },
    ]))
    await waitFor(() => expect(stagedBar()).toBeNull())
  })

  describe('a server switched on', () => {
    const off = (name: string): McpServer => ({ ...server(name), status: 'disabled', enabled: false, disabledIn: 'kirocrew', presence: { kirocrew: false, kiroGlobal: false } })
    // What the list read says while a round that started before the switch still runs.
    const unread = (name: string): McpServer => ({ ...server(name), status: 'unknown', tools: [], probedAt: 0 })

    it('is checked by itself, so it does not wait for the slowest server of a round', async () => {
      mockApi.mcpServers.mockResolvedValueOnce([off('alpha'), server('beta')]).mockResolvedValue([unread('alpha'), server('beta')])
      mockApi.mcpApply.mockResolvedValue({ applied: 1 })
      mockApi.mcpProbeOne.mockResolvedValue({ ...server('alpha'), probedAt: 1_790_000_000 })
      renderMcpTab()
      await findRow('alpha')
      fireEvent.click(chatSwitch('alpha'))
      fireEvent.click(applyButton())
      await waitFor(() => expect(statusIn(rowOf('alpha'))).toHaveTextContent('Connected'))
      expect(mockApi.mcpProbeOne).toHaveBeenCalledExactlyOnceWith('alpha')
      expect(mockApi.mcpProbe).not.toHaveBeenCalled()
    })

    it('is checked by itself also when another one is switched on in the same Apply', async () => {
      mockApi.mcpServers.mockResolvedValueOnce([off('alpha'), off('beta')]).mockResolvedValue([unread('alpha'), unread('beta')])
      mockApi.mcpApply.mockResolvedValue({ applied: 2 })
      // alpha never answers: beta's row does not wait for it.
      mockApi.mcpProbeOne.mockImplementation((name: string) => name === 'beta' ? Promise.resolve({ ...server('beta'), probedAt: 1_790_000_000 }) : new Promise(() => {}))
      renderMcpTab()
      await findRow('alpha')
      fireEvent.click(chatSwitch('alpha'))
      fireEvent.click(chatSwitch('beta'))
      fireEvent.click(applyButton())
      await waitFor(() => expect(statusIn(rowOf('beta'))).toHaveTextContent('Connected'))
      expect(mockApi.mcpProbeOne.mock.calls.map(([name]) => name).sort()).toEqual(['alpha', 'beta'])
      expect(mockApi.mcpProbe).not.toHaveBeenCalled()
    })

    it('waits its turn when many are switched on at once: four are checked at a time', async () => {
      const names = ['alpha', 'beta', 'gamma', 'delta', 'epsilon']
      const answer: Record<string, (s: McpServer) => void> = {}
      mockApi.mcpServers.mockResolvedValueOnce(names.map(off)).mockResolvedValue(names.map(unread))
      mockApi.mcpApply.mockResolvedValue({ applied: names.length })
      mockApi.mcpProbeOne.mockImplementation((name: string) => new Promise(resolve => { answer[name] = resolve }))
      renderMcpTab()
      await findRow('alpha')
      for (const n of names) fireEvent.click(chatSwitch(n))
      fireEvent.click(applyButton())
      await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalledTimes(4))
      const waiting = names.find(n => !(n in answer))!
      expect(statusIn(rowOf(waiting))).toHaveTextContent('Checking…')

      const first = Object.keys(answer)[0]
      act(() => answer[first]({ ...server(first), probedAt: 1_790_000_000 }))
      await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalledTimes(5))
      expect(mockApi.mcpProbeOne).toHaveBeenLastCalledWith(waiting)
      expect(statusIn(rowOf(first))).toHaveTextContent('Connected')
      expect(mockApi.mcpProbe).not.toHaveBeenCalled()
    })

    it('keeps the record of repeated failures, which only Reconnect clears', async () => {
      const failing = (name: string): McpServer => ({ ...unread(name), probeFailing: true })
      mockApi.mcpServers.mockResolvedValueOnce([off('alpha'), off('beta')]).mockResolvedValue([unread('alpha'), failing('beta')])
      mockApi.mcpApply.mockResolvedValue({ applied: 2 })
      mockApi.mcpProbeOne.mockImplementation(async (name: string) => ({ ...server(name), probedAt: 1_790_000_000 }))
      renderMcpTab()
      await findRow('alpha')
      fireEvent.click(chatSwitch('alpha'))
      fireEvent.click(chatSwitch('beta'))
      fireEvent.click(applyButton())
      await waitFor(() => expect(statusIn(rowOf('alpha'))).toHaveTextContent('Connected'))
      expect(mockApi.mcpResetProbeFailures).not.toHaveBeenCalled()
    })

    it('is left alone when the list already has a reading of it', async () => {
      mockApi.mcpServers.mockResolvedValueOnce([off('alpha')]).mockResolvedValue([{ ...server('alpha'), probedAt: 1_790_000_000 }])
      mockApi.mcpApply.mockResolvedValue({ applied: 1 })
      renderMcpTab()
      await findRow('alpha')
      fireEvent.click(chatSwitch('alpha'))
      fireEvent.click(applyButton())
      await waitFor(() => expect(statusIn(rowOf('alpha'))).toHaveTextContent('Connected'))
      expect(mockApi.mcpProbeOne).not.toHaveBeenCalled()
    })
  })
})
