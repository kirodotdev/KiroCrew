// First render-level coverage for the Connections page — the provider gallery
// shell that owns the four card states (not-connected → waiting-for-approval →
// connected / needs-attention), the links in, the Google entry, and every write action a
// card can fire (connect, cancel, reconnect, disconnect, test, OAuth relay).
//
// Two things shape this file:
//
//   1. The gallery is GATED. `servicesEnabled` carries the `connections_ui`
//      escape hatch: the shipped default is on, but the component's own parameter
//      default is false, so a test that wants the closed panel passes
//      `servicesEnabled: false` — that flag is the module's own seam, not a hack.
//   2. The page's only outside seams are `api` (mocked here — nothing dials the
//      network) and the OAuth app part a card opens, stubbed at its module
//      boundary because it has its own tests.
//
// Card state comes from real data, not from prop drilling: the server list is
// what `api.mcpServers` returns, and the OAuth banners are real `mcp_oauth`
// messages preloaded into the Redux chat slice — the same shape the gateway
// broadcasts. Interactions use `fireEvent` (no fake timers anywhere, so no
// clock to keep in sync) and every assertion waits on rendered output.
//
// The connect flow (installing a provider, the mint and its approval link,
// waiting for approval, the loopback relay, the authorization status feed and
// the approval tab) is in ConnectionsPage.coverage.connect.test.tsx; the
// fixtures both files read are in ConnectionsPage.coverageTestUtils.tsx.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'

import type { McpServer } from '../types'

const mcpServers = vi.fn()
const mcpProbe = vi.fn()
const mcpApply = vi.fn()
const mcpCustomAdd = vi.fn()
const mcpCustomGet = vi.fn()
const mcpCustomUpdate = vi.fn()
const mcpOAuthRelay = vi.fn()
const connectionsMint = vi.fn()
const connectionsMintState = vi.fn()
const connectionsPremint = vi.fn()
const connectionsStatus = vi.fn()
const connectionsCancel = vi.fn()
const connectionsDisconnect = vi.fn()
const connectionsTest = vi.fn()

vi.mock('../api/client', () => ({
  // A real-shaped class, not a stub: `testConnection`'s 409 handling narrows
  // with `e instanceof ApiError` before it may read `.status`/`.body`, so a
  // bare object would make every rejection fall through to the generic
  // action_failed message and the single-flight branch would never run.
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
  api: {
    mcpServers: (...a: unknown[]) => mcpServers(...a),
    mcpProbe: (...a: unknown[]) => mcpProbe(...a),
    mcpApply: (...a: unknown[]) => mcpApply(...a),
    mcpCustomAdd: (...a: unknown[]) => mcpCustomAdd(...a),
    mcpCustomGet: (...a: unknown[]) => mcpCustomGet(...a),
    mcpCustomUpdate: (...a: unknown[]) => mcpCustomUpdate(...a),
    mcpOAuthRelay: (...a: unknown[]) => mcpOAuthRelay(...a),
    connectionsMint: (...a: unknown[]) => connectionsMint(...a),
    connectionsMintState: (...a: unknown[]) => connectionsMintState(...a),
    connectionsPremint: (...a: unknown[]) => connectionsPremint(...a),
    connectionsStatus: (...a: unknown[]) => connectionsStatus(...a),
    connectionsCancel: (...a: unknown[]) => connectionsCancel(...a),
    connectionsDisconnect: (...a: unknown[]) => connectionsDisconnect(...a),
    connectionsTest: (...a: unknown[]) => connectionsTest(...a),
    connectionsAppManifests: () => Promise.resolve({ schema_version: 1, apps: {} }),
    connectionsOAuthClients: () => Promise.resolve({ clients: [] }),
  },
}))

// The off layout's forms are their own unit (OAuthAppPanel.test.tsx).
vi.mock('../pages/connections/OAuthAppPanel', async () => ({
  ...await vi.importActual<typeof import('../pages/connections/OAuthAppPanel')>('../pages/connections/OAuthAppPanel'),
  OAuthAppPanel: ({ settingSlug, slugs }: { settingSlug: string; slugs: string[] }) => (
    <div data-testid={`oauth-app-${settingSlug}`} data-slugs={slugs.join(',')} />
  ),
}))

import ConnectionsPage, { errorIndicatesProviderRejection } from '../pages/connections/ConnectionsPage'
import { CONNECTION_PROVIDERS } from '../pages/connections/registry'
import ProviderLogo, { PROVIDER_LOGO_SLUGS } from '../pages/connections/ProviderLogo'
import { i18next } from '../i18n'
import { ApiError } from '../api/client'
import {
  NOTION_URL,
  server,
  banner,
  mount,
  card,
  dialog,
  disconnect,
  openMenu,
  openPanel,
  panel,
  pressConnect,
  reconnect,
  deferred,
} from './ConnectionsPage.coverageTestUtils'
import { pressMouse } from './mousePress'

const STRIPE_URL = 'https://mcp.stripe.com'

/** The cards on screen: a search hides cards rather than unmounting them. */
const cards = (): HTMLElement[] =>
  Array.from(document.querySelectorAll<HTMLElement>('article[data-state]')).filter(el => !el.closest('[hidden]'))

/** One card per provider, and one for the six Google products. */
const CARD_COUNT = CONNECTION_PROVIDERS.length - 5

const statusOf = (slug: string) => within(card(slug)).getByTestId('connection-status')

beforeEach(() => {
  mcpServers.mockReset().mockResolvedValue([])
  mcpProbe.mockReset().mockResolvedValue([])
  mcpApply.mockReset().mockResolvedValue({ ok: true })
  mcpCustomAdd.mockReset().mockResolvedValue({ ok: true, added: [], enabled: true })
  // Stored spec deliberately carries OAuth hints, so the reconnect assertions
  // pin that a url rewrite round-trips them instead of clearing them.
  mcpCustomGet.mockReset().mockResolvedValue({
    name: 'notion',
    spec: { url: 'https://old.example/mcp', scopes: ['read'], clientId: 'client-1' },
    enabled: true,
  })
  mcpCustomUpdate.mockReset().mockResolvedValue({ ok: true, name: 'notion' })
  mcpOAuthRelay.mockReset().mockResolvedValue({ ok: true })
  connectionsMint.mockReset().mockResolvedValue({
    ok: true, slug: 'notion', state: 'minting', token: 'tok1',
  })
  connectionsMintState.mockReset().mockResolvedValue({
    slug: 'notion', state: 'minting', token: 'tok1',
  })
  connectionsPremint.mockReset().mockResolvedValue({ ok: true, preminting: ['notion'] })
  // Authorization axis: empty by default, so the reachability-derived card states
  // these tests assert on are unchanged by the status feed.
  connectionsStatus.mockReset().mockResolvedValue({ schema_version: 1, connections: [] })
  connectionsCancel.mockReset().mockResolvedValue({ ok: true, slug: 'notion', dropped: true })
  connectionsDisconnect.mockReset().mockResolvedValue({
    ok: true,
    grantRemoved: true,
    grantSurviving: [],
    entryRemoved: true,
    grantSharedWith: [],
  })
  connectionsTest.mockReset().mockResolvedValue({
    schema_version: 1,
    slug: 'notion',
    verdict: 'usable',
    code: 'tools_available',
    toolCount: 2,
  })
})

describe('the opted-out gallery', () => {
  it('offers no provider, no search and no way to connect when services are disabled', async () => {
    mount({ servicesEnabled: false })

    // Only the OFFER is withheld: the OAuth app parts stay, and with no search
    // box there is no empty-search notice either.
    await waitFor(() => expect(screen.getByTestId('connections-oauth-apps-only')).toBeInTheDocument())
    await waitFor(() => expect(mcpServers).toHaveBeenCalled())
    expect(screen.queryByText('No connection matches.')).not.toBeInTheDocument()
    expect(cards()).toHaveLength(0)
    expect(screen.queryByLabelText('Search connections')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Connect/ })).not.toBeInTheDocument()
  })
})

// Warming the approval URLs ahead of any click. The engine (POST
// /api/connections/premint) shipped with zero callers; this is the caller, and
// what these tests pin is the shape of the call rather than its result — the
// response is never a verdict, so nothing about the rendered gallery may depend
// on it.
describe('premint on mount', () => {
  it('warms the mintable providers once, with no body, when the gallery mounts', async () => {
    mount()

    await waitFor(() => expect(connectionsPremint).toHaveBeenCalledTimes(1))
    // Bodyless by contract: what is mintable is the server's to decide, so the
    // caller passes nothing — no source, no provider list, no telemetry.
    expect(connectionsPremint).toHaveBeenCalledWith()
  })

  it('warms once under StrictMode, where the mount effect is double-invoked', async () => {
    // The real double-fire hazard: an in-flight warm is not cancellable, so a
    // teardown flag cannot un-spawn the first activation and only a latching ref
    // holds. Asserting "once" on a plain mount proves nothing about the guard —
    // that render invokes the effect a single time either way.
    mount({ strict: true })

    await waitFor(() => expect(connectionsPremint).toHaveBeenCalledTimes(1))
  })

  it('does not warm while the services flag is off', async () => {
    mount({ servicesEnabled: false })

    // The gate offers no card and no Connect button, so there is nothing a warm
    // URL could serve — and warming spawns a process.
    await waitFor(() => expect(mcpServers).toHaveBeenCalled())
    expect(connectionsPremint).not.toHaveBeenCalled()
  })

  it('warms when the flag arrives after the first render, still only once', async () => {
    // The flag rides the config query, so the page's first render is ALWAYS
    // gated-off. A mount-only effect would either warm every install that never
    // opted in, or never warm at all — this pins the keyed-on-the-flag shape.
    const { rerender } = mount({ servicesEnabled: false })
    expect(connectionsPremint).not.toHaveBeenCalled()

    rerender(<ConnectionsPage servicesEnabled />)
    await waitFor(() => expect(connectionsPremint).toHaveBeenCalledTimes(1))

    rerender(<ConnectionsPage servicesEnabled />)
    expect(connectionsPremint).toHaveBeenCalledTimes(1)
  })

  it('renders the gallery unchanged when the warm request rejects', async () => {
    // A non-owner session is denied by design and the gateway may be older than
    // the endpoint; either way the cold mint on Connect is the fallback, so the
    // rejection must reach neither the cards nor an alert.
    connectionsPremint.mockRejectedValue(new Error('403 forbidden'))

    mount()

    await waitFor(() => expect(cards()).toHaveLength(CARD_COUNT))
    expect(within(card('notion')).getByRole('button', { name: 'Connect Notion' })).toBeEnabled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('the gallery while it loads', () => {
  it('lets a consent in flight outrank missing keys', async () => {
    // Backend mint table says a GitHub flow is live right now even though the
    // client record was cleared meanwhile: the approval URL is still valid, so
    // the card must keep waiting rather than ask for keys again.
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'github', status: 'awaiting_consent', grantPresent: false, needsClientConfig: true }],
    })
    mount()

    await waitFor(() => expect(card('github')).toHaveAttribute('data-state', 'waiting-for-approval'))
    expect(within(card('github')).getByRole('status')).toHaveTextContent('Opening GitHub…')
    expect(within(card('github')).queryByText('One-time setup')).not.toBeInTheDocument()
  })

  it('previews a long caveat on hover and pins it on click until an outside click', async () => {
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'gitlab', status: 'connected', grantPresent: true }],
    })
    mount()

    const icon = await waitFor(() =>
      within(card('gitlab')).getByRole('button', { name: 'GitLab prerequisites' }),
    )

    // Hover previews the bubble (portal-rendered, so queried on the document).
    fireEvent.mouseEnter(icon)
    const bubble = screen.getByRole('tooltip')
    expect(bubble).toHaveTextContent('Connect sets up Kiro Crew to use the GitLab sign-in on this machine.')

    // Leaving without clicking dismisses the preview — after the short grace
    // that lets the pointer travel into the bubble (WCAG 1.4.13 hoverable).
    fireEvent.mouseLeave(icon)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument())

    // Crossing from the icon into the bubble keeps it open, and a mousedown
    // inside it (starting a drag-selection of the steps) does not dismiss.
    fireEvent.mouseEnter(icon)
    const hoverBubble = screen.getByRole('tooltip')
    fireEvent.mouseLeave(icon)
    fireEvent.mouseEnter(hoverBubble)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.mouseDown(hoverBubble)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.mouseLeave(hoverBubble)
    await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument())

    // Clicking pins the bubble open past mouse-leave...
    fireEvent.click(icon)
    fireEvent.mouseLeave(icon)
    expect(icon).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('tooltip')).toBeInTheDocument()

    // ...and a click anywhere else dismisses it.
    pressMouse(document.body)
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    expect(icon).toHaveAttribute('aria-expanded', 'false')

    // A tip opened by hover/focus alone (never pinned) must also dismiss on
    // Escape (WCAG 1.4.13) — regression for the pinned-only listener gate.
    fireEvent.mouseEnter(icon)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()

    // The bubble is position:fixed and computed once, so a scroll anywhere
    // dismisses it rather than letting it detach from its icon.
    fireEvent.click(icon)
    expect(screen.getByRole('tooltip')).toBeInTheDocument()
    fireEvent.scroll(document)
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
  })

  it('renders a skeleton while the server list is in flight, then the cards', async () => {
    const pending = deferred<McpServer[]>()
    mcpServers.mockReturnValue(pending.promise)

    mount()

    expect(document.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(0)
    expect(cards()).toHaveLength(0)

    pending.resolve([])
    await waitFor(() => expect(cards()).toHaveLength(CARD_COUNT))
  })

  it('warns that cards may be stale when the status read fails, without hiding them', async () => {
    mcpServers.mockRejectedValue(new Error('gateway down'))

    mount()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Connection status could not be loaded. Cards may be out of date.',
    )
    expect(cards()).toHaveLength(CARD_COUNT)
  })
})

describe('the gallery turned on and off', () => {
  it('scrolls a ?provider= deep link once the gallery is turned on after the list loaded', async () => {
    const scroll = vi.fn()
    Element.prototype.scrollIntoView = scroll
    const { rerender } = mount({ servicesEnabled: false, route: '/settings/connections?provider=stripe' })
    await waitFor(() => expect(mcpServers).toHaveBeenCalled())
    await act(async () => { await new Promise(r => requestAnimationFrame(() => r(null))) })
    expect(scroll).not.toHaveBeenCalled()
    rerender(<ConnectionsPage servicesEnabled />)
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1))
  })

  it('keeps every OAuth app part on the page when the gallery is turned off', async () => {
    mount({ servicesEnabled: false })
    const list = await waitFor(() => screen.getByTestId('connections-oauth-apps-only'))
    expect(within(list).getByTestId('oauth-app-github')).toBeVisible()
    expect(within(list).getByTestId('oauth-app-google')).toBeVisible()
    expect(document.querySelectorAll('article[data-state]')).toHaveLength(0)
    // The one Google form still reaches all six products.
    expect(within(list).getByTestId('oauth-app-google').getAttribute('data-slugs')?.split(',')).toHaveLength(6)
    // No search box and no search: an empty-search notice would mean nothing here.
    await waitFor(() => expect(mcpServers).toHaveBeenCalled())
    expect(screen.queryByText(i18next.t('pages.connectionsPage.no_match'))).toBeNull()
  })
})

describe('a connected provider', () => {
  const connected = [server({ accountLabel: 'ada@example.com', connectedSince: '2026-03-04T10:00:00Z' })]


  it('leaves the sign-in date out when no date is known', async () => {
    mcpServers.mockResolvedValue([server({ name: 'stripe', url: STRIPE_URL })])
    mount()

    expect(within(await openPanel('stripe')).queryByText(/^Since /)).not.toBeInTheDocument()
  })

  it('confirms authenticated usable tools as success feedback', async () => {
    mcpServers.mockResolvedValue(connected)
    mount()

    fireEvent.click(within(await openPanel('notion')).getByRole('button', { name: 'Check now' }))

    expect(await screen.findByText('Connection is healthy.')).toBeInTheDocument()
    expect(connectionsTest).toHaveBeenCalledWith('notion')
    // The list's own check follows, so "Checked" and the tools say it too.
    await waitFor(() => expect(mcpProbe).toHaveBeenCalledTimes(1))
  })

  it('shows connected but zero exposed tools as an honest warning', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsTest.mockResolvedValue({
      schema_version: 1,
      slug: 'notion',
      verdict: 'no_tools',
      code: 'no_tools_exposed',
      toolCount: 0,
    })
    mount()

    fireEvent.click(within(await openPanel('notion')).getByRole('button', { name: 'Check now' }))

    const warning = await screen.findByRole('alert')
    expect(warning).toHaveTextContent('Offered no tools to inspect')
    // A no_tools verdict is NOT a failed request -- the call succeeded and
    // returned a verdict -- so it keeps this page's plain feedback line (a
    // <div>) rather than being dressed as an error through ErrorNotice.
    expect(warning.tagName).toBe('DIV')
    expect(card('notion')).toHaveAttribute('data-state', 'connected')
    expect(screen.queryByText('Connection is healthy.')).toBeNull()
  })

  it('links GitLab zero-tools guidance to its separately maintained prerequisites', async () => {
    mcpServers.mockResolvedValue([
      server({ name: 'gitlab', url: 'https://gitlab.com/api/v4/mcp' }),
    ])
    connectionsTest.mockResolvedValue({
      schema_version: 1,
      slug: 'gitlab',
      verdict: 'no_tools',
      code: 'no_tools_exposed',
      toolCount: 0,
    })
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'gitlab', status: 'connected', grantPresent: true }],
    })
    mount()

    fireEvent.click(within(await openPanel('gitlab')).getByRole('button', { name: 'Check now' }))

    const warning = await screen.findByRole('alert')
    // The connected-but-toolless user gets the exact provider-side steps, not
    // just a generic reason and a link. The steps render localized via the
    // slug-keyed catalog entry, whose English value must stay in lockstep with
    // the registry's prerequisite_copy (the drift guard below).
    expect(warning).toHaveTextContent('beta and experimental features')
    expect(warning).toHaveTextContent('top-level group')
    expect(within(warning).getByText(i18next.t('pages.connectionsPage.prerequisite_gitlab_steps'))).toBeInTheDocument()
    expect(within(warning).getByRole('link', { name: 'Documentation' }))
      .toHaveAttribute('href', 'https://docs.gitlab.com/user/model_context_protocol/mcp_server/')
  })

  it('keeps the GitLab steps in lockstep with the registry English', () => {
    // The registry documents the steps and the catalog renders them. If they
    // drift, English users silently read different steps than the registry says.
    const gitlab = CONNECTION_PROVIDERS.find(provider => provider.slug === 'gitlab')
    expect(gitlab?.prerequisite_copy).toContain(i18next.t('pages.connectionsPage.prerequisite_gitlab_steps').replace(/\.$/, ''))
  })

  it('surfaces an authenticated failure as an error on the card', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsTest.mockResolvedValue({
      schema_version: 1,
      slug: 'notion',
      verdict: 'failed',
      code: 'mcp_server_failed',
      toolCount: 0,
    })
    mount()

    fireEvent.click(within(await openPanel('notion')).getByRole('button', { name: 'Check now' }))

    const failure = await screen.findByRole('alert')
    expect(failure).toHaveTextContent('Action failed: The provider did not pass the connection test.')
    // A generic action failure is a FAILED request, so it renders through the
    // shared error surface (`ErrorNotice`) rather than a hand-written alert box
    // -- its inline variant is a <span role="alert">, while this page's plain
    // feedback line is a <div>, so the tag names which surface rendered it.
    expect(failure.tagName).toBe('SPAN')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    // No hand-off beside the return-address paste-back input, whose typed value
    // survives a failed relay and would be discarded by navigating to the chat.
    expect(within(failure).queryByRole('button', { name: /ask.*agent/i })).toBeNull()
  })

  it('stays in the tab order while the check runs, with Disconnect held', async () => {
    const pending = deferred<{ verdict: string }>()
    mcpServers.mockResolvedValue(connected)
    mcpProbe.mockResolvedValue(connected)
    connectionsTest.mockReturnValue(pending.promise)
    mount()

    const check = within(await openPanel('notion')).getByRole('button', { name: 'Check now' })
    fireEvent.click(check)

    // The connection's own busy check is aria-disabled, not disabled, so it stays
    // in the tab order (#32987); Disconnect is disabled outright.
    await waitFor(() => expect(check).toHaveAttribute('aria-disabled', 'true'))
    expect(check).not.toBeDisabled()
    expect(within(panel()).getByRole('button', { name: 'Disconnect' })).toBeDisabled()

    pending.resolve({ verdict: 'usable' })
    await waitFor(() => expect(check).not.toHaveAttribute('aria-disabled'))
    expect(within(panel()).getByRole('button', { name: 'Disconnect' })).toBeEnabled()
  })

  it('keeps keyboard focus on the pressed Check now while it runs, and ignores a second press', async () => {
    const pending = deferred<{ verdict: string }>()
    mcpServers.mockResolvedValue(connected)
    mcpProbe.mockResolvedValue(connected)
    connectionsTest.mockReturnValue(pending.promise)
    mount()

    const check = within(await openPanel('notion')).getByRole('button', { name: 'Check now' })
    check.focus()
    fireEvent.click(check)

    await waitFor(() => expect(check).toHaveAttribute('aria-busy', 'true'))
    // A real browser drops focus from a disabled button; jsdom does not, so
    // the tab-order half is pinned on the attribute itself.
    expect(check).not.toBeDisabled()
    expect(check).toHaveFocus()
    // Never the explanation meant for another connection's check.
    expect(check).not.toHaveAttribute('title')
    fireEvent.click(check)
    expect(connectionsTest).toHaveBeenCalledTimes(1)

    pending.resolve({ verdict: 'usable' })
    await waitFor(() => expect(check).not.toHaveAttribute('aria-busy'))
    expect(check).toHaveFocus()
  })

  it('holds another connection\'s Check now while one runs, and says which', async () => {
    const pending = deferred<{ verdict: string }>()
    const both = [server(), server({ name: 'stripe', url: STRIPE_URL })]
    mcpServers.mockResolvedValue(both)
    mcpProbe.mockResolvedValue(both)
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [
        { slug: 'notion', status: 'connected', grantPresent: true },
        { slug: 'stripe', status: 'connected', grantPresent: true },
      ],
    })
    connectionsTest.mockReturnValue(pending.promise)
    mount()

    await waitFor(() => expect(statusOf('stripe')).toHaveTextContent('Connected'))
    fireEvent.click(within(await openPanel('notion')).getByRole('button', { name: 'Check now' }))

    // aria-label overrides the visible text, so the held button's accessible name
    // IS the explanation; what a sighted user reads stays "Check now".
    const explanation = 'One connection test runs at a time — Notion is testing'
    const held = await waitFor(async () => within(await openPanel('stripe')).getByRole('button', { name: explanation }))
    expect(held).toBeDisabled()
    expect(held).toHaveTextContent('Check now')
    expect(held).toHaveAttribute('title', explanation)
    // Every other action on that connection stays available.
    expect(within(panel()).getByRole('button', { name: 'Disconnect' })).toBeEnabled()

    pending.resolve({ verdict: 'usable' })
    await waitFor(() => expect(within(panel()).getByRole('button', { name: 'Check now' })).toBeEnabled())
  })


  it('renders a 409 test_in_flight refusal as a named warning, never an opaque error', async () => {
    mcpServers.mockResolvedValue([
      server({ accountLabel: 'ada@example.com' }),
      server({ name: 'stripe', url: STRIPE_URL }),
    ])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [
        { slug: 'notion', status: 'connected', grantPresent: true },
        { slug: 'stripe', status: 'connected', grantPresent: true },
      ],
    })
    // The server is the ground truth for the refusal: the client's own busy
    // state disables the sibling button, but this proves the CARD reacts
    // correctly to a 409 arriving regardless of what disabled it client-side --
    // a stale disabled state, a second tab, or a race all reach this path.
    connectionsTest.mockRejectedValue(
      new ApiError(409, 'a connection test for notion is already running', JSON.stringify({
        error: 'a connection test for notion is already running',
        code: 'test_in_flight',
        slug: 'notion',
      })),
    )
    mount()

    await waitFor(() => expect(card('stripe')).toHaveAttribute('data-state', 'connected'))
    fireEvent.click(within(await openPanel('stripe')).getByRole('button', { name: 'Check now' }))

    const warning = await screen.findByRole('alert')
    expect(warning).toHaveTextContent('A connection test for Notion is already running')
    expect(warning).not.toHaveTextContent('Unknown error')
    expect(warning).not.toHaveTextContent('Action failed')
    // A rejected request renders through the SHARED error surface, so the
    // structured context (endpoint, status, backend `code`) is recoverable
    // rather than thrown away by a hand-written line. ErrorNotice's inline
    // variant owns the role="alert", so exactly one alert exists -- a nested
    // pair would announce twice.
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    // ErrorNotice's inline variant is a <span role="alert">, while this page's
    // plain feedback line is a <div> -- so the tag proves WHICH surface rendered
    // it without reaching into the component's internals.
    expect(warning.tagName).toBe('SPAN')
    // No hand-off beside the return-address paste-back field: the button
    // navigates to the chat and unmounts this gallery.
    expect(within(warning).queryByRole('button', { name: /ask.*agent/i })).toBeNull()
    // The card stays connected -- a single-flight refusal is not a test failure.
    expect(card('stripe')).toHaveAttribute('data-state', 'connected')
  })

  it('uninstalls the entry on Disconnect and keeps pointing at the provider revoke page', async () => {
    mcpServers.mockResolvedValue(connected)
    mount()

    await disconnect('notion')

    const note = await screen.findByRole('status')
    expect(note).toHaveTextContent(
      'Disconnected.',
    )
    expect(within(note).getByRole('link', { name: /Revoke at Notion/ })).toBeInTheDocument()
    expect(connectionsDisconnect).toHaveBeenCalledWith('notion')
  })

  it('announces a surviving grant artifact as an alert, not a success', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: true,
      grantSurviving: ['registration'],
      entryRemoved: true,
      grantSharedWith: [],
    })
    mount()

    await disconnect('notion')

    // role=alert rather than role=status: a local grant outliving the click is the
    // exact state this endpoint exists to prevent, so rendering it as a green
    // success would be the dishonesty the slice was written to remove. The revoke
    // link still shows, because acting at the provider is now the user's next step.
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(
      'Part of the stored grant could not be removed. Revoke access at the provider.',
    )
    // The error TEXT is owned by ErrorNotice (which carries the role), so the
    // revoke affordance is its sibling in the feedback slot rather than inside
    // the announced region -- supplemental guidance, not part of the error
    // string. The message itself already says to revoke at the provider.
    expect(alert.tagName).toBe('SPAN')
    const slot = alert.closest('[data-slot="connection-feedback"]')
    expect(slot).not.toBeNull()
    expect(within(slot as HTMLElement).getByRole('link', { name: /Revoke at Notion/ })).toBeInTheDocument()
  })

  it('alerts when the Disconnect did not reach the agent spec', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: true,
      grantSurviving: [],
      entryRemoved: true,
      grantSharedWith: [],
      grantCensusIncomplete: false,
      agentSpecRewritten: false,
    })
    mount()

    await disconnect('notion')

    // The entry left the config, but new sessions may still load it: a failed
    // step, so an alert rather than a green success.
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Disconnected.')
    expect(alert).toHaveTextContent('new chats still load this connection')
  })

  it('warns when the gateway may still hold the removed token', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: true,
      grantSurviving: [],
      entryRemoved: true,
      grantSharedWith: [],
      grantCensusIncomplete: false,
      agentSpecRewritten: true,
      gatewayRestartRequired: true,
    })
    mount()

    await disconnect('notion')

    // The token is gone from the config, but a copy may be left until a restart: a
    // repair for the user to make, so a warning that names the restart.
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Disconnected.')
    expect(alert).toHaveTextContent('Restart the gateway to remove it')
  })

  it('does not blame the agent spec when the Disconnect removed no entry', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: false,
      grantSurviving: [],
      entryRemoved: false,
      grantSharedWith: [],
      grantCensusIncomplete: false,
      agentSpecRewritten: false,
    })
    mount()

    await disconnect('notion')

    await screen.findByText(/server configuration was left unchanged/i)
    expect(screen.queryByText(/new chats still load this connection/i)).not.toBeInTheDocument()
  })

  it('says the grant was kept when another entry shares the endpoint', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: false,
      // A pair kept for a sharer is never re-stat'd, so grantSurviving is empty
      // by construction -- survivors now mean a FAILED unlink and nothing else.
      grantSurviving: [],
      entryRemoved: true,
      grantSharedWith: ['notion-work'],
    })
    mount()

    await disconnect('notion')

    // Artifacts surviving BY DESIGN are not the same event as a failed unlink, so
    // this is role=status, not role=alert. But the user must not be told their
    // access here was removed when it deliberately was not.
    const note = await screen.findByRole('status')
    expect(note).toHaveTextContent(
      'The stored grant was kept because the same endpoint is also configured by: notion-work. Revoking at the provider would cut off their access too.',
    )
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('names every entry the kept grant is shared with, not just that one exists', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: false,
      grantSurviving: [],
      entryRemoved: true,
      grantSharedWith: ['notion-work', 'notion-personal'],
    })
    mount()

    await disconnect('notion')

    // The response already carries the names. Saying only that "another server"
    // uses the endpoint leaves the user unable to find the entry that blocked the
    // revoke -- and it under-reports when more than one did. The names are a
    // locale list ("and" in English, 、 in Japanese), not an English comma join.
    const note = await screen.findByRole('status')
    expect(note).toHaveTextContent(
      'The stored grant was kept because the same endpoint is also configured by: notion-work and notion-personal. Revoking at the provider would cut off their access too.',
    )
  })

  it('reports the kept entry alongside the kept grant, never "Entry removed"', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: false,
      grantSurviving: [],
      entryRemoved: false,
      grantSharedWith: ['notion-work'],
    })
    mount()

    await disconnect('notion')

    // The backend's own `if not ours` early return: grant kept for a sharer AND
    // entry left alone. Each fact gets its own clause; asserting either removal
    // would be the dishonesty two review rounds landed on in this span.
    const note = await screen.findByRole('status')
    expect(note).toHaveTextContent(
      'The stored grant was kept because the same endpoint is also configured by: notion-work. Revoking at the provider would cut off their access too. Your server configuration was left unchanged. You can manage this entry from the MCP Servers tab.',
    )
    expect(note).not.toHaveTextContent('Entry removed')
  })

  it('says the entry was left alone when it is not ours by endpoint', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: true,
      grantSurviving: [],
      entryRemoved: false,
      grantSharedWith: [],
    })
    mount()

    await disconnect('notion')

    // Telling the user their entry came out while it is still configured would be
    // the same dishonesty class this slice exists to remove.
    const note = await screen.findByRole('status')
    expect(note).toHaveTextContent(
      'The stored grant was removed. Your server configuration was left unchanged. You can manage this entry from the MCP Servers tab.',
    )
  })

  it('warns with the MCP Servers recourse when nothing here was ours', async () => {
    mcpServers.mockResolvedValue(connected)
    // The not-ours outcome: no grant existed and no purge-eligible entry
    // matched, so the backend changed nothing at all.
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: false,
      grantSurviving: [],
      entryRemoved: false,
      grantSharedWith: [],
    })
    mount()

    await disconnect('notion')

    // role=alert with WARN styling, not a green role=status success: the card
    // still shows Connected with a live Disconnect button, so a bare "left
    // unchanged" success reads as an action that worked yet changed nothing,
    // and the user's only move is to click again. The message must carry the
    // recourse (the MCP Servers tab) — and it must state no cause, because
    // entryRemoved=false cannot prove WHY the entry was kept.
    const note = await screen.findByRole('alert')
    expect(note).toHaveClass('text-warn-text')
    expect(note).not.toHaveClass('text-ok-text')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(note).toHaveTextContent(
      'Your server configuration was left unchanged. You can manage this entry from the MCP Servers tab.',
    )
    // That list leaves out what a card here covers, so the way there names the entry.
    expect(within(note).getByRole('link', { name: 'Open in MCP Servers' })).toHaveAttribute('href', '/capabilities?tab=mcp-servers&mcp-server=notion')
    expect(note).not.toHaveTextContent('points at a different server')
  })

  it('reports a census-incomplete keep as a deliberate refusal, never a failed removal', async () => {
    mcpServers.mockResolvedValue(connected)
    // The backend's fail-closed path: an unreadable spec source can HIDE a sharer,
    // so the grant is kept with census_incomplete=true and no sharer to name.
    // Nothing is attempted, so nothing is re-stat'd and grantSurviving is empty --
    // the keep must still read as a deliberate refusal with a next step.
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: false,
      grantSurviving: [],
      entryRemoved: true,
      grantSharedWith: [],
      grantCensusIncomplete: true,
      grantCensusUnreadable: ['dev.json'],
    })
    mount()

    await disconnect('notion')

    // role=alert, and WARN rather than OK styling. This is the one outcome that
    // tells the user their access was NOT withdrawn and hands them a repair to
    // make; rendering it green under role=status announced a chore as a success
    // and let a screen reader treat it as a passing status update. It is still not
    // an `error`: nothing failed, a safety rule declined to act.
    const note = await screen.findByRole('alert')
    expect(note).toHaveClass('text-warn-text')
    expect(note).not.toHaveClass('text-ok-text')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    // The instruction has to name the file. "Fix the unreadable file" with no file
    // named is a repair the user cannot locate, and the census already knows it.
    expect(note).toHaveTextContent(
      'The stored grant was kept because dev.json could not be read to rule out another server using it. Fix or remove that file and disconnect again.',
    )
    expect(note).not.toHaveTextContent('could not be removed')
  })

  it('falls back to the source-less census wording when no file can be named', async () => {
    mcpServers.mockResolvedValue(connected)
    // The other half of census_incomplete: an entry whose URL could not be safely
    // compared. There is no unreadable FILE, so the list is empty and the message
    // must not interpolate a blank name into "fix that file".
    connectionsDisconnect.mockResolvedValue({
      ok: true,
      grantRemoved: false,
      grantSurviving: [],
      entryRemoved: true,
      grantSharedWith: [],
      grantCensusIncomplete: true,
      grantCensusUnreadable: [],
    })
    mount()

    await disconnect('notion')

    const note = await screen.findByRole('alert')
    expect(note).toHaveTextContent(
      'The stored grant was kept because a configuration source could not be read to rule out another server using it. Check your server configuration and disconnect again.',
    )
    // The source-less trigger can be an entry whose URL could not be compared,
    // which involves no file — the guidance must not name one.
    expect(note).not.toHaveTextContent('unreadable file')
  })

  it('reports a failed disconnect as an error instead of claiming success', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockRejectedValue(new Error('config is read-only'))
    mount()

    await disconnect('notion')

    expect(await screen.findByRole('alert')).toHaveTextContent('Action failed: config is read-only')
  })

  it('names an unknown thrown value rather than rendering "undefined"', async () => {
    mcpServers.mockResolvedValue(connected)
    connectionsDisconnect.mockRejectedValue('not an Error')
    mount()

    await disconnect('notion')

    expect(await screen.findByRole('alert')).toHaveTextContent('Action failed: Unknown error')
  })
})

describe('a provider that needs attention', () => {
  it('explains an invalid grant with the runtime error and offers a new sign-in', async () => {
    mcpServers.mockResolvedValue([server({ status: 'error', error: 'invalid_grant' })])
    mount()

    const notion = await openPanel('notion')
    expect(card('notion')).toHaveAttribute('data-state', 'needs-attention')
    expect(within(notion).getByText('Notion says this connection is no longer valid.')).toBeInTheDocument()
    expect(within(notion).getByText('invalid_grant')).toBeInTheDocument()
    expect(within(notion).getByRole('button', { name: 'Sign in to Notion' })).toBeEnabled()
  })

  it('does not put a provider verdict on a transport timeout', async () => {
    // A probe timeout is transport noise, not a provider statement — the banner
    // must not claim "Notion says…" over it (the copy the user reported seeing
    // beside a literal "timeout" detail). The verdict copy needs auth-shaped
    // evidence; everything else gets the honest could-not-reach framing with the
    // same Reconnect affordance.
    mcpServers.mockResolvedValue([server({ status: 'error', error: 'timeout' })])
    mount()

    const notion = await openPanel('notion')
    expect(card('notion')).toHaveAttribute('data-state', 'needs-attention')
    expect(within(notion).getByText('Notion could not be reached to check this connection.')).toBeInTheDocument()
    expect(within(notion).queryByText('Notion says this connection is no longer valid.')).not.toBeInTheDocument()
    expect(within(notion).getByText('timeout')).toBeInTheDocument()
    expect(within(notion).getByRole('button', { name: /Reconnect/ })).toBeEnabled()
  })

  it('classifies error details: provider verdicts need auth-shaped evidence', () => {
    // Rejections the provider actually expressed.
    for (const detail of ['invalid_grant', 'HTTP 401 Unauthorized', 'token revoked', 'user denied consent', 'access forbidden (403)', 'token expired', 'authorization has expired']) {
      expect(errorIndicatesProviderRejection(detail)).toBe(true)
    }
    // Transport noise and unknowns: no verdict without evidence. The TLS row is
    // the Opus counterexample: "expired" as a bare substring would have matched
    // a certificate error and re-created the exact misattribution this fix
    // removes; likewise bare 401/403 digits inside ports or ids.
    for (const detail of ['timeout', 'ECONNRESET', 'getaddrinfo ENOTFOUND gitlab.com', 'server returned 502', 'certificate verify failed: certificate has expired', 'connect to host port 4013 failed', '', undefined]) {
      expect(errorIndicatesProviderRejection(detail)).toBe(false)
    }
  })

  it('prefers the OAuth banner error over the stale server error', async () => {
    mcpServers.mockResolvedValue([server({ status: 'error', error: 'stale server error' })])
    mount({ chat: { messages: [banner('Notion', { failed: true, error: 'user denied consent' })] } })

    const notion = await openPanel('notion')
    expect(within(notion).getByText('user denied consent')).toBeInTheDocument()
    expect(within(notion).queryByText('stale server error')).not.toBeInTheDocument()
  })

  it('rewrites the endpoint and re-enables a disabled entry, because reconnect IS consent', async () => {
    mcpServers.mockResolvedValue([server({
      status: 'error',
      enabled: false,
      presence: { kirocrew: false, kiroGlobal: true, ccGlobal: false },
    })])
    mount()

    await pressConnect('notion')

    await waitFor(() => expect(mcpCustomUpdate).toHaveBeenCalledWith('notion', {
      url: NOTION_URL, scopes: ['read'], clientId: 'client-1',
    }))
    // Only Kiro Crew's own scope is sent; the gateway keeps every other one.
    expect(mcpApply).toHaveBeenCalledWith([{ name: 'notion', kirocrew: true }])
  })

  it('leaves an already-enabled entry alone apart from the endpoint rewrite', async () => {
    mcpServers.mockResolvedValue([server({ status: 'error', enabled: true })])
    mount()

    await pressConnect('notion')

    await waitFor(() => expect(mcpCustomUpdate).toHaveBeenCalledWith('notion', {
      url: NOTION_URL, scopes: ['read'], clientId: 'client-1',
    }))
    expect(mcpApply).not.toHaveBeenCalled()
  })

  // A held Slack grant hides the not-connected wording, but the mint still
  // refuses Slack while Crew's sign-in cannot serve it (`crewMintRefused`). A
  // recovery card must not offer a button that changes config and then gets 409.
  const SLACK_URL = CONNECTION_PROVIDERS.find(p => p.slug === 'slack')!.mcp_url
  const slackGranted = (crewMintRefused: 'sign_in_off' | 'not_owned') => ({
    schema_version: 1,
    connections: [{ slug: 'slack', status: 'connected', grantPresent: true, crewMintRefused }],
  })

  it('asks for what is missing before it signs in to Slack again', async () => {
    mcpServers.mockResolvedValue([server({ name: 'slack', url: SLACK_URL, status: 'error', error: 'timeout' })])
    connectionsStatus.mockResolvedValue(slackGranted('sign_in_off'))
    mount()

    await waitFor(() => expect(statusOf('slack')).toHaveTextContent("Can't connect"))
    fireEvent.click(within(card('slack')).getByRole('button', { name: /^(Sign in to|Reconnect) Slack$/ }))
    // The dialog, not a sign-in that ends in a refusal.
    expect(await dialog()).toHaveTextContent('Connect Slack')
    expect(connectionsMint).not.toHaveBeenCalled()
    expect(mcpApply).not.toHaveBeenCalled()
  })

  it('offers no Reconnect on a Slack entry that keeps its own sign-in', async () => {
    mcpServers.mockResolvedValue([server({ name: 'slack', url: SLACK_URL, status: 'error', error: 'timeout' })])
    connectionsStatus.mockResolvedValue(slackGranted('not_owned'))
    mount()

    await waitFor(() => expect(card('slack')).toHaveAttribute('data-state', 'needs-attention'))
    expect(within(card('slack')).queryByRole('button', { name: /Reconnect|Sign in|Connect/ })).not.toBeInTheDocument()
    expect(within(await openMenu('slack')).getByRole('menuitem', { name: 'Reconnect' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('asks for what is missing on a held Slack grant with no entry', async () => {
    connectionsStatus.mockResolvedValue(slackGranted('sign_in_off'))
    mount()

    await waitFor(() => within(card('slack')).getByRole('button', { name: 'Slack prerequisites' }))
    fireEvent.click(within(card('slack')).getByRole('button', { name: 'Connect Slack' }))
    expect(await dialog()).toHaveTextContent('Connect Slack')
    expect(mcpCustomAdd).not.toHaveBeenCalled()
    expect(connectionsMint).not.toHaveBeenCalled()
  })

  it('keeps Connected and Disconnect on a held Slack grant whose mint is refused', async () => {
    mcpServers.mockResolvedValue([server({ name: 'slack', url: SLACK_URL, status: 'ok' })])
    connectionsStatus.mockResolvedValue(slackGranted('sign_in_off'))
    mount()

    await waitFor(() => expect(statusOf('slack')).toHaveTextContent('Connected'))
    expect(within(await openPanel('slack')).getByRole('button', { name: 'Disconnect' })).toBeInTheDocument()
  })

  it('says a hand-written mcp.json row is the user\'s to change instead of "not found"', async () => {
    // The stored-spec read finds only Kiro Crew's own rows, so a row the user
    // wrote in their global mcp.json answers 404.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth', url: `${NOTION_URL}/` })])
    mcpCustomGet.mockRejectedValue(new ApiError(404, "server 'notion' not found"))
    mount()

    await reconnect('notion')

    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
      'Notion is set up by hand in your own mcp.json as "notion", which Kiro Crew does not change.',
    ))
    expect(within(card('notion')).getByRole('alert')).not.toHaveTextContent('not found')
    // Nothing is written and no sign-in starts against a file Kiro Crew does not own.
    expect(mcpCustomUpdate).not.toHaveBeenCalled()
    expect(mcpApply).not.toHaveBeenCalled()
    expect(connectionsMint).not.toHaveBeenCalled()
  })

  it('adds the provider on Connect once the user removes the hand-written row', async () => {
    // The row stays in the inventory through the first alert, so the card's
    // cached list still holds it when the user presses Connect again.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth', url: `${NOTION_URL}/` })])
    mcpCustomGet.mockRejectedValue(new ApiError(404, "server 'notion' not found"))
    mount()

    await reconnect('notion')
    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent('Kiro Crew does not change'))
    expect(mcpCustomAdd).not.toHaveBeenCalled()

    // The user removes the row from their mcp.json; one more Connect adds Notion.
    mcpServers.mockResolvedValue([])
    await reconnect('notion')

    await waitFor(() => expect(mcpCustomAdd).toHaveBeenCalledTimes(1))
    expect(mcpCustomGet).toHaveBeenCalledTimes(2)
    expect(mcpCustomUpdate).not.toHaveBeenCalled()

    // That press wrote a new entry, so its wait is a new connect: Cancel must
    // remove the entry again, not keep it as a reconnect would.
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))
    await waitFor(() => expect(mcpApply).toHaveBeenCalledWith([{ name: 'notion', uninstall: true }]))
  })

  it('says to remove it in MCP Servers when only the rendered copy still holds the removed row', async () => {
    const row = { status: 'needs_auth' as const, url: `${NOTION_URL}/` }
    mcpServers.mockResolvedValue([server({ ...row, presence: { kirocrew: true, kiroGlobal: true } })])
    mcpCustomGet.mockRejectedValue(new ApiError(404, "server 'notion' not found"))
    mount()

    await reconnect('notion')
    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent('Kiro Crew does not change'))

    // The user removed the global row, but the rendered agent config still
    // lists it (a restart keeps it), so no raw scope holds it any more.
    mcpServers.mockResolvedValue([server({ ...row, presence: { kirocrew: true, kiroGlobal: false } })])
    await reconnect('notion')

    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
      'Notion is no longer in your own mcp.json, but Kiro Crew still keeps its own copy of "notion". Remove "notion" in MCP Servers, then press Connect to add Notion here.',
    ))
    expect(within(card('notion')).getByRole('alert')).not.toHaveTextContent('Restart')
    expect(mcpCustomAdd).not.toHaveBeenCalled()
    expect(mcpCustomUpdate).not.toHaveBeenCalled()
    expect(connectionsMint).not.toHaveBeenCalled()
  })

  it('passes any other stored-spec read error through unchanged', async () => {
    mcpServers.mockResolvedValue([server({ status: 'needs_auth', url: `${NOTION_URL}/` })])
    mcpCustomGet.mockRejectedValue(new ApiError(500, 'boom'))
    mount()

    await reconnect('notion')

    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent('boom'))
    expect(within(card('notion')).getByRole('alert')).not.toHaveTextContent('Kiro Crew does not change')
    expect(mcpCustomAdd).not.toHaveBeenCalled()
    expect(mcpCustomUpdate).not.toHaveBeenCalled()
  })
})

// Provider brand marks. The art inventory and the card roster are maintained
// separately, so a provider CAN ship without a mark -- `superhuman` is in the
// registry today with no `.svg` file at all, while every provider the launch
// gate lets through onto the visible gallery now ships one (github is also
// launch-gated off, but the inventory already covers it, so it cannot stand
// in for the gap case). That gap case must degrade to the lettered tile
// rather than to an empty gap, and it did not: the card built
// `<ProviderLogo …/>` unconditionally, which is a truthy element even for a
// slug with no mark, so the `??` fallback beside it was unreachable.
// Exercised directly against `ProviderLogo` / `PROVIDER_LOGO_SLUGS` below
// rather than through a real gallery card, because no visible card is
// currently gapped to hang that assertion on.
describe('the card brand mark', () => {
  it('ships no mark for a provider the launch gate holds back (superhuman)', () => {
    // The card's own fallback logic (`PROVIDER_LOGO_SLUGS.includes(slug) ? <ProviderLogo .../> : null`)
    // reads this list; asserting on it directly pins the gap the lettered
    // tile exists to cover, independent of which providers are launch-gated.
    // `superhuman` is in the registry (launch_gate_passed: false) with no
    // `.svg` file in `logos/` at all -- unlike github, which the launch gate
    // also holds back but which the inventory already covers.
    expect(PROVIDER_LOGO_SLUGS).not.toContain('superhuman')
    expect(ProviderLogo({ slug: 'superhuman' })).toBeNull()
  })

  it('renders the mark, and no letter, for a provider that ships one', async () => {
    mount()

    await waitFor(() => expect(card('notion')).toBeInTheDocument())
    const slot = card('notion').querySelector('h4')?.closest('article')?.querySelector('[aria-hidden="true"]')
    if (!slot) throw new Error('no brand-mark slot on the notion card')
    expect(slot.querySelector('[data-testid="provider-logo-notion"]')).not.toBeNull()
    // The tile must not double up with the mark.
    expect(slot.textContent).toBe('')
  })

  it('renders the full-colour gitlab mark, and no letter', async () => {
    mount()

    await waitFor(() => expect(card('gitlab')).toBeInTheDocument())
    const slot = card('gitlab').querySelector('h4')?.closest('article')?.querySelector('[aria-hidden="true"]')
    if (!slot) throw new Error('no brand-mark slot on the gitlab card')
    expect(slot.querySelector('[data-testid="provider-logo-gitlab"]')).not.toBeNull()
    expect(slot.textContent).toBe('')
  })

  // Slack's card showed a lettered "S" tile: the repo's official Slack mark
  // lived in assets/ but was never mapped for the Connections card.
  it('renders the full-colour slack mark, and no letter', async () => {
    mount()

    await waitFor(() => expect(card('slack')).toBeInTheDocument())
    const slot = card('slack').querySelector('h4')?.closest('article')?.querySelector('[aria-hidden="true"]')
    if (!slot) throw new Error('no brand-mark slot on the slack card')
    expect(slot.querySelector('img[data-testid="provider-logo-slack"]')).not.toBeNull()
    expect(slot.textContent).toBe('')
  })
})

// jsdom runs no layout engine, so the CLASS is the observable here: an
// `items-start` override on the grid is what let one row's cards take their
// own heights instead of stretching to a shared bottom edge, which is what
// "nothing is flush" reported. This supersedes an earlier deliberate choice
// ("a taller card must not stretch its siblings") -- the user has since
// overridden that with an explicit flush-rows request, and every card is
// already `flex flex-col` with its last line on `mt-auto`, so a stretched
// row aligns that line on a shared edge rather than clipping content.
describe('the gallery grid', () => {
  it('stretches row cards to equal height instead of sizing each to its own content', async () => {
    mount()

    await waitFor(() => expect(card('notion')).toBeInTheDocument())
    const grid = card('notion').parentElement
    if (!grid) throw new Error('no grid parent above the notion card')
    expect(grid).not.toHaveClass('items-start')
    expect(grid).toHaveClass('grid')
  })
})
