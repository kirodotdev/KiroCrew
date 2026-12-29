import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect } from 'react'
import { render, screen, fireEvent, act, cleanup } from '@testing-library/react'

/* ── Mocks: must run before importing the component ── */

// Keep the REAL ApiError so the component's `instanceof ApiError` branch works;
// stub only the network methods.
const mockApi = vi.hoisted(() => ({
  connectionsMint: vi.fn(),
  connectionsMintState: vi.fn(),
  connectionsMintServer: vi.fn(),
  connectionsMintServerState: vi.fn(),
  mcpOAuthRelay: vi.fn(),
  mcpProbeOne: vi.fn(),
}))
vi.mock('../api/client', async () => {
  const actual = await vi.importActual<typeof import('../api/client')>('../api/client')
  return { api: mockApi, ApiError: actual.ApiError }
})

// Spy the MODULE-LEVEL SINGLETON: the component invalidates ['mcp-servers']
// through this exact instance (never useQueryClient()), so the assertion has to
// watch the singleton, not a per-render client.
import { queryClient } from '../api/queryClient'

import { ApiError } from '../api/client'
import { CALLER_CHANGED_EVENT, MINT_STATE_CALLER_CHANGED_EVENT } from '../api/callerChannel'
import McpRowSignIn from '../pages/overview/McpRowSignIn'
import { McpStagedEditsProvider, useSetMcpStagedEdits } from '../pages/connections/mcpStagedEditsContext'

const VALID_RETURN = 'http://127.0.0.1:52100/?code=abc123'
/** The page's list, with a second server a one-server probe must leave alone. */
function seedList() {
  const other = { name: 'other', status: 'needs_auth', tools: [] }
  queryClient.setQueryData(['mcp-servers'], [other, { name: 'notion', status: 'needs_auth', tools: [], authChallenge: true }])
  return other
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.mcpProbeOne.mockReset() // by name: CarriedMockAnswerRatchet cannot read the loop above
  vi.useFakeTimers()
})

afterEach(() => {
  // A test that ends on the relay's delivered state leaves the 60s delivery-timeout timer armed.
  // Unmount first so the component's effect cleanup clears it; draining it on a live tree would
  // fire the probe and the dead-end state updates outside any act scope.
  cleanup()
  vi.runOnlyPendingTimers()
  queryClient.removeQueries({ queryKey: ['mcp-servers'] })
  vi.useRealTimers()
  vi.restoreAllMocks()
})

/**
 * Flush pending microtasks (resolved promises) WITHOUT advancing wall-clock —
 * the substitute for real-timer `waitFor`, which cannot poll while timers are
 * faked. `advanceTimersByTimeAsync(0)` yields to the microtask queue between
 * timer callbacks.
 */
async function flush() {
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
}

/** Advance the 2s poll interval N times, flushing microtasks between each. */
async function tickPolls(n: number) {
  for (let i = 0; i < n; i += 1) {
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
  }
}

describe('McpRowSignIn', () => {
  it.each([
    ['minting', 401, 'stale_session_reauth'],
    ['authorize', 403, 'owner_only'],
  ] as const)('stops the %s poll when the owner gate refuses the read', async (phase, status, code) => {
    mockApi.connectionsMint.mockResolvedValue({ state: 'minting' })
    if (phase === 'authorize') {
      mockApi.connectionsMintState.mockResolvedValueOnce({ state: 'waiting', oauth_url: 'https://example.com/approve' })
    }
    mockApi.connectionsMintState.mockRejectedValue(new ApiError(status, 'Refused', JSON.stringify({ code })))
    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    if (phase === 'authorize') {
      await tickPolls(1)
      expect(screen.getByRole('link', { name: /Authorize notion/ })).toBeInTheDocument()
    }
    await tickPolls(2)
    expect(screen.getByRole('alert')).toHaveTextContent(/owner/i)
    expect(screen.queryByRole('link', { name: /Authorize notion/ })).toBeNull()
    expect(mockApi.connectionsMintState).toHaveBeenCalledTimes(phase === 'authorize' ? 2 : 1)
  })

  it('keeps polling through a failed read that is not the owner gate', async () => {
    mockApi.connectionsMint.mockResolvedValue({ state: 'minting' })
    mockApi.connectionsMintState
      .mockRejectedValueOnce(new ApiError(500, 'Server Error', JSON.stringify({ code: 'internal' })))
      .mockResolvedValue({ state: 'waiting', oauth_url: 'https://example.com/approve' })
    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)
    expect(screen.queryByRole('alert')).toBeNull()
    await tickPolls(1)
    expect(screen.getByRole('link', { name: /Authorize notion/ })).toBeInTheDocument()
    expect(mockApi.connectionsMintState).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['plain', CALLER_CHANGED_EVENT],
    ['mint-state', MINT_STATE_CALLER_CHANGED_EVENT],
  ] as const)('drops the approval link at once on a %s caller change, then reads as the new caller', async (_kind, event) => {
    mockApi.connectionsMint.mockResolvedValue({ state: 'minting' })
    mockApi.connectionsMintState.mockResolvedValueOnce({ state: 'waiting', oauth_url: 'https://example.com/approve' })
    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)
    expect(screen.getByRole('link', { name: /Authorize notion/ })).toBeInTheDocument()
    mockApi.connectionsMintState.mockRejectedValue(new ApiError(403, 'Refused', JSON.stringify({ code: 'owner_only' })))
    act(() => { window.dispatchEvent(new Event(event)) })
    expect(screen.queryByRole('link', { name: /Authorize notion/ })).toBeNull()
    await tickPolls(1)
    expect(screen.getByRole('alert')).toHaveTextContent(/owner/i)
    expect(screen.queryByRole('link', { name: /Authorize notion/ })).toBeNull()
  })

  it('shows the link again after a caller change the owner gate lets through', async () => {
    mockApi.connectionsMint.mockResolvedValue({ state: 'minting' })
    mockApi.connectionsMintState.mockResolvedValue({ state: 'waiting', oauth_url: 'https://example.com/approve' })
    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)
    act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
    expect(screen.queryByRole('link', { name: /Authorize notion/ })).toBeNull()
    await tickPolls(1)
    expect(screen.getByRole('link', { name: /Authorize notion/ })).toBeInTheDocument()
    expect(mockApi.connectionsMint).toHaveBeenCalledTimes(1)
  })

  it('drops the approval link at once on a caller change after the authorize poll cap is spent', async () => {
    mockApi.connectionsMint.mockResolvedValue({ state: 'minting' })
    mockApi.connectionsMintState.mockResolvedValue({ state: 'waiting', oauth_url: 'https://example.com/approve' })
    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)
    await tickPolls(160)
    // The cap is spent: no more reads, and the owner's link stays, as before.
    expect(mockApi.connectionsMintState).toHaveBeenCalledTimes(151)
    expect(screen.getByRole('link', { name: /Authorize notion/ })).toBeInTheDocument()
    mockApi.connectionsMintState.mockRejectedValue(new ApiError(403, 'Refused', JSON.stringify({ code: 'owner_only' })))
    act(() => { window.dispatchEvent(new Event(CALLER_CHANGED_EVENT)) })
    expect(screen.queryByRole('link', { name: /Authorize notion/ })).toBeNull()
    await tickPolls(1)
    expect(screen.getByRole('alert')).toHaveTextContent(/owner/i)
  })

  it('signs in to an owner-configured server by its name, never through the provider routes', async () => {
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'docsServer', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({
      slug: 'docsServer',
      state: 'waiting',
      oauth_url: 'https://docs.example.com/authorize',
    })

    render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" />)

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    expect(mockApi.connectionsMintServer).toHaveBeenCalledWith('docsServer')
    await tickPolls(1)

    expect(mockApi.connectionsMintServerState).toHaveBeenCalledWith('docsServer')
    expect(mockApi.connectionsMint).not.toHaveBeenCalled()
    expect(mockApi.connectionsMintState).not.toHaveBeenCalled()
    expect(screen.getByRole('link', { name: /Authorize docsServer/ })).toHaveAttribute(
      'href',
      'https://docs.example.com/authorize',
    )
  })

  it('reads "Sign in again" for a row that already holds a grant', () => {
    render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" again />)
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
  })

  it('starts once by itself when the press that opened it already asked for the sign-in', async () => {
    mockApi.connectionsMintServer.mockReturnValue(new Promise(() => {}))
    const onStarted = vi.fn()
    const control = () => <McpRowSignIn target={{ server: 'corp-wiki' }} serverName="corp-wiki" autoStart onStarted={onStarted} />
    const { rerender } = render(control())
    await flush()

    expect(screen.getByRole('status')).toHaveTextContent(/Preparing/)
    expect(onStarted).toHaveBeenCalledTimes(1)
    // A list refetch redraws the row before the parent has cleared the request.
    rerender(control())
    await flush()
    expect(mockApi.connectionsMintServer.mock.calls).toEqual([['corp-wiki']])
  })

  it('mints, polls, and renders the authorize link once the URL arrives', async () => {
    mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
    mockApi.connectionsMintState
      .mockResolvedValueOnce({ slug: 'notion', state: 'minting' })
      .mockResolvedValue({ slug: 'notion', state: 'waiting', oauth_url: 'https://mcp.notion.com/authorize' })

    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    expect(mockApi.connectionsMint).toHaveBeenCalledWith('notion')
    // Preparing state while polling.
    expect(screen.getByRole('status')).toHaveTextContent(/Preparing/)

    await tickPolls(2)

    const link = screen.getByRole('link', { name: /Authorize notion/ })
    expect(link).toHaveAttribute('href', 'https://mcp.notion.com/authorize')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    // The address itself is on screen too, so a press that opens nothing
    // still leaves a link to open or copy.
    const shown = screen.getByRole('link', { name: 'https://mcp.notion.com/authorize' })
    expect(shown).toHaveAttribute('href', 'https://mcp.notion.com/authorize')
    expect(shown).toHaveAttribute('target', '_blank')
    // A long address scrolls inside the row: neither box around it grows to its width.
    expect(shown.parentElement).toHaveClass('max-w-full')
    expect(shown.parentElement!.parentElement).toHaveClass('max-w-full')
    // The relay disclosure is present alongside the authorize link.
    expect(screen.getByRole('button', { name: /connection error after authorizing/ })).toBeInTheDocument()
  })

  it('shows an inline error with retry when the mint is rejected', async () => {
    mockApi.connectionsMint.mockRejectedValue(new Error('boom'))
    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    expect(screen.getByRole('alert')).toHaveTextContent(/Could not start the sign-in/)
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
    // Never polled after a mint failure.
    expect(mockApi.connectionsMintState).not.toHaveBeenCalled()
  })

  it('errors and offers retry when polling never yields an approval URL', async () => {
    mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
    mockApi.connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })

    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()

    // 30 polls (the cap) with no URL → timeout error + retry.
    await tickPolls(30)
    expect(screen.getByRole('alert')).toHaveTextContent(/did not produce an approval link/)
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
  })

  it('probes and repaints instead of a false timeout when the mint reports granted', async () => {
    const other = seedList()
    mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
    // A concurrent flow finished the sign-in before this attempt produced a URL.
    mockApi.connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'granted' })
    const probed = { name: 'notion', status: 'ok', tools: [], authChallenge: true, authGrantPresent: true }
    mockApi.mcpProbeOne.mockResolvedValue(probed)

    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)

    // Fresh probe (not a cache read: GET /api/mcp replays the pre-consent
    // observation) repaints the table; no timeout error, no error alert.
    expect(mockApi.mcpProbeOne).toHaveBeenCalledWith('notion')
    expect(queryClient.getQueryData(['mcp-servers'])).toEqual([other, probed])
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    // Back to idle — the repainted row (source of truth) decides what renders.
    expect(screen.getByRole('button', { name: /Sign in/ })).toBeInTheDocument()
  })

  it('errors when the mint state reports failure', async () => {
    mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
    mockApi.connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'failed', reason: 'mint_timeouterror' })

    render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)
    expect(screen.getByRole('alert')).toHaveTextContent(/Authorization setup timed out/)
  })

  it('names the refused endpoint and the oauth_endpoints.json remedy when the gate rejects the URL', async () => {
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'docsServer', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({
      slug: 'docsServer',
      state: 'failed',
      reason: 'mint_url_rejected',
      rejected_endpoint: 'idp.example/oauth2/authorize',
    })

    render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)

    expect(screen.getByRole('alert')).toHaveTextContent(
      'The approval address from idp.example/oauth2/authorize looked like it carried a credential',
    )
    expect(screen.getByText(/add it to oauth_endpoints\.json/)).toHaveTextContent('idp.example/oauth2/authorize')
    expect(screen.getByRole('link', { name: /Documentation/ })).toHaveAttribute(
      'href',
      expect.stringContaining('connecting-remote-oauth-mcp-server.md#if-the-host-is-not-recognized'),
    )
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
  })

  it.each([
    ['mint_sign_in_rejected', 'docsServer did not accept the sign-in.'],
    ['mint_kiro_cli_signed_out', 'Connect needs kiro-cli installed and signed in on this machine.'],
    ['mint_timeouterror', 'Authorization setup timed out before an approval address was ready.'],
    ['mint_something_new', 'Could not start the sign-in. Try again.'],
  ])('says what a sign-in that ended %s ran into', async (reason, line) => {
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'docsServer', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({ slug: 'docsServer', state: 'failed', reason })

    render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)

    expect(screen.getByRole('alert')).toHaveTextContent(line)
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
  })

  it('keeps the unnamed refusal, with no remedy link, when the backend could not name the endpoint', async () => {
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'docsServer', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({ slug: 'docsServer', state: 'failed', reason: 'mint_url_rejected' })

    render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await tickPolls(1)

    expect(screen.getByRole('alert')).toHaveTextContent(/containing credential-like data/)
    expect(screen.queryByRole('link', { name: /Documentation/ })).not.toBeInTheDocument()
  })

  it('withholds "Ask the agent" while the MCP table holds staged edits', async () => {
    // Stands in for McpTab publishing its unapplied scope/tool edits.
    function StagedEdits() {
      const setStaged = useSetMcpStagedEdits()
      useEffect(() => { setStaged(true) }, [setStaged])
      return null
    }
    mockApi.connectionsMint.mockRejectedValue(new Error('boom'))
    render(
      <McpStagedEditsProvider>
        <StagedEdits />
        <McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />
      </McpStagedEditsProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    expect(screen.getByRole('alert')).toHaveTextContent(/Could not start the sign-in/)
    expect(screen.queryByRole('button', { name: /Ask the agent/ })).not.toBeInTheDocument()
    expect(screen.getByText(/Apply or discard your MCP server edits/)).toBeInTheDocument()
  })

  describe('relay affordance', () => {
    async function reachAuthorize() {
      mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
      mockApi.connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'waiting', oauth_url: 'https://mcp.notion.com/authorize' })
      render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
      fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
      await tickPolls(1)
      screen.getByRole('link', { name: /Authorize notion/ })
      // Expand the disclosure.
      fireEvent.click(screen.getByRole('button', { name: /connection error after authorizing/ }))
    }

    it('relays a pasted return address and invalidates the singleton cache', async () => {
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue(undefined)
      mockApi.mcpOAuthRelay.mockResolvedValue({ ok: true })
      await reachAuthorize()

      const input = screen.getByLabelText('Return address')
      fireEvent.change(input, { target: { value: VALID_RETURN } })
      fireEvent.click(screen.getByRole('button', { name: /Complete connection/ }))
      await flush()

      expect(mockApi.mcpOAuthRelay).toHaveBeenCalledWith('notion', VALID_RETURN)
      // Neutral delivered state — never claims signed-in.
      expect(screen.getByRole('status')).toHaveTextContent(/Code delivered/)
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['mcp-servers'] })
    })

    it('rejects a malformed return address locally without a round-trip', async () => {
      await reachAuthorize()
      const input = screen.getByLabelText('Return address')
      fireEvent.change(input, { target: { value: 'not-a-url' } })
      fireEvent.click(screen.getByRole('button', { name: /Complete connection/ }))
      await flush()
      // A validation hint about the input, not a request failure: plain text,
      // never the error surface.
      expect(screen.getByTestId('oauth-relay-hint')).toBeInTheDocument()
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(mockApi.mcpOAuthRelay).not.toHaveBeenCalled()
    })

    it('routes a superseded approval to the error phase with a real Sign in again button', async () => {
      // FIX 2: a 409 approval_superseded is a terminal dead-end — re-pasting can
      // never succeed. On this surface (no out-of-band completion signal) it must
      // land in the `error` phase, which has a real retry button, NOT inline copy
      // pointing at a "Sign in" control that does not exist in the authorize view.
      mockApi.mcpOAuthRelay.mockRejectedValue(
        new ApiError(409, 'conflict', JSON.stringify({ code: 'approval_superseded' })),
      )
      await reachAuthorize()

      const input = screen.getByLabelText('Return address')
      fireEvent.change(input, { target: { value: VALID_RETURN } })
      fireEvent.click(screen.getByRole('button', { name: /Complete connection/ }))
      await flush()

      expect(screen.getByRole('alert')).toHaveTextContent(/no longer active/)
      // Error phase: a real Sign in again button, and the paste-back input is gone.
      expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
      expect(screen.queryByLabelText('Return address')).not.toBeInTheDocument()
    })

    it('keeps the input after a generic relay failure, with the error under it', async () => {
      // A bad pasted URL is retryable in the same input — it does NOT tear down
      // to the error phase.
      mockApi.mcpOAuthRelay.mockRejectedValue(new Error('network'))
      await reachAuthorize()

      const input = screen.getByLabelText('Return address')
      fireEvent.change(input, { target: { value: VALID_RETURN } })
      fireEvent.click(screen.getByRole('button', { name: /Complete connection/ }))
      await flush()

      const alert = screen.getByRole('alert')
      expect(alert).toHaveTextContent(/Could not complete the connection/)
      // The input remains, no error-phase Sign in again.
      expect(screen.getByLabelText('Return address').compareDocumentPosition(alert)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
      expect(screen.queryByRole('button', { name: 'Sign in again' })).not.toBeInTheDocument()
    })

    it('routes the 60s delivery timeout to the error phase when the probe still sees no grant', async () => {
      // FIX 2: the delivery timeout is the other terminal dead-end. When the
      // fresh probe confirms the exchange genuinely never completed, it lands in
      // the error phase (Sign in again), not a reopened inline input.
      vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue(undefined)
      mockApi.mcpOAuthRelay.mockResolvedValue({ ok: true })
      mockApi.mcpProbeOne.mockResolvedValue(
        { name: 'notion', status: 'needs_auth', tools: [], authChallenge: true, authGrantPresent: false },
      )
      await reachAuthorize()

      const input = screen.getByLabelText('Return address')
      fireEvent.change(input, { target: { value: VALID_RETURN } })
      fireEvent.click(screen.getByRole('button', { name: /Complete connection/ }))
      await flush()
      expect(screen.getByRole('status')).toHaveTextContent(/Code delivered/)

      // The server's completion never arrives; after 60s the dead-end routes out.
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
      await flush()
      expect(mockApi.mcpProbeOne).toHaveBeenCalled()
      expect(screen.getByRole('alert')).toHaveTextContent(/did not complete/)
      expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
      expect(screen.queryByLabelText('Return address')).not.toBeInTheDocument()
    })

    it('suppresses the delivery-timeout error when the fresh probe shows the grant landed', async () => {
      vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue(undefined)
      const other = seedList()
      mockApi.mcpOAuthRelay.mockResolvedValue({ ok: true })
      // The gateway finished the exchange after the relay; only a FRESH probe
      // can see it (GET /api/mcp replays the cached pre-consent observation).
      const probed = { name: 'notion', status: 'ok', tools: [], authChallenge: true, authGrantPresent: true }
      mockApi.mcpProbeOne.mockResolvedValue(probed)
      await reachAuthorize()

      const input = screen.getByLabelText('Return address')
      fireEvent.change(input, { target: { value: VALID_RETURN } })
      fireEvent.click(screen.getByRole('button', { name: /Complete connection/ }))
      await flush()
      expect(screen.getByRole('status')).toHaveTextContent(/Code delivered/)

      await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
      // Probe repainted the table; NO false "did not complete" on the success path.
      expect(queryClient.getQueryData(['mcp-servers'])).toEqual([other, probed])
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      // Delivered state persists until the repainted row unmounts the component.
      expect(screen.getByRole('status')).toHaveTextContent(/Code delivered/)
    })
  })

  describe('authorize-phase polling', () => {
    it('keeps polling after the URL arrives; a local authorize grant probes and returns to idle', async () => {
      // FIX 3: a successful LOCAL authorize completes on the gateway with no
      // paste-back, so the row would stick on "Authorize {{name}}" unless the
      // component keeps watching the mint feed. Once it reports granted, a fresh
      // probe repaints the row and the component drops back to idle.
      const other = seedList()
      mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
      // First a URL (→ authorize), then the local authorize completes (granted).
      mockApi.connectionsMintState
        .mockResolvedValueOnce({ slug: 'notion', state: 'waiting', oauth_url: 'https://mcp.notion.com/authorize' })
        .mockResolvedValue({ slug: 'notion', state: 'granted' })
      const probed = { name: 'notion', status: 'ok', tools: [], authChallenge: true, authGrantPresent: true }
      mockApi.mcpProbeOne.mockResolvedValue(probed)

      render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
      fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
      await tickPolls(1)
      // Authorize link is up.
      expect(screen.getByRole('link', { name: /Authorize notion/ })).toBeInTheDocument()

      // The authorize-phase poll fires; granted → probe → idle.
      await tickPolls(1)
      expect(mockApi.mcpProbeOne).toHaveBeenCalled()
      expect(queryClient.getQueryData(['mcp-servers'])).toEqual([other, probed])
      expect(screen.getByRole('button', { name: /Sign in/ })).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: /Authorize notion/ })).not.toBeInTheDocument()
    })

    it('says a sign-in that was not saved, back on Sign in, until the next sign-in', async () => {
      mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'oauth-demo', state: 'minting', token: 't1' })
      mockApi.connectionsMintServerState
        .mockResolvedValueOnce({ slug: 'oauth-demo', state: 'waiting', oauth_url: 'https://oauth.example.com/authorize' })
        .mockResolvedValue({ slug: 'oauth-demo', state: 'granted', not_saved: true })
      mockApi.mcpProbeOne.mockResolvedValue(
        { name: 'oauth-demo', status: 'needs_auth', tools: [], authChallenge: true, authGrantPresent: false },
      )

      render(<McpRowSignIn target={{ server: 'oauth-demo' }} serverName="oauth-demo" />)
      fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
      await tickPolls(1)
      expect(screen.getByRole('link', { name: /Authorize oauth-demo/ })).toBeInTheDocument()

      await tickPolls(1)
      expect(mockApi.mcpProbeOne).toHaveBeenCalled()
      expect(screen.getByRole('button', { name: /Sign in/ })).toBeInTheDocument()
      const line = screen.getByTestId('mcp-row-sign-in-not-saved')
      expect(line.textContent).toBe('Nothing was connected: MCP sign-ins are not saved. Chats ask you to sign in when they need it.')
      expect(line).toHaveAttribute('role', 'status')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
      await flush()
      expect(screen.getByRole('status')).toHaveTextContent(/Preparing/)
      expect(screen.queryByTestId('mcp-row-sign-in-not-saved')).toBeNull()
    })

    it('routes an authorize-phase mint failure to the error phase', async () => {
      mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
      mockApi.connectionsMintState
        .mockResolvedValueOnce({ slug: 'notion', state: 'waiting', oauth_url: 'https://mcp.notion.com/authorize' })
        .mockResolvedValue({ slug: 'notion', state: 'failed', reason: 'mint_timeouterror' })

      render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
      fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
      await tickPolls(1)
      expect(screen.getByRole('link', { name: /Authorize notion/ })).toBeInTheDocument()
      await tickPolls(1)
      expect(screen.getByRole('alert')).toHaveTextContent(/Authorization setup timed out/)
      expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
    })
  })

  describe('caption placement', () => {
    it('shows the row-updates caption from the authorize phase, not the idle phase', async () => {
      // FIX 5: the caption moved INTO this component and appears only once a
      // sign-in is pending to reconcile — never on the idle Sign in button.
      mockApi.connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 't1' })
      mockApi.connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'waiting', oauth_url: 'https://mcp.notion.com/authorize' })

      render(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
      // Idle: no caption.
      expect(screen.queryByText(/This updates after you approve/)).not.toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
      await tickPolls(1)
      // Authorize: caption present, naming the Reconnect button beside it.
      expect(screen.getByText(/This updates after you approve\. If it doesn't, press Reconnect\./)).toBeInTheDocument()
    })
  })
})

describe('McpRowSignIn on Kiro Agent (KAS) chats (#24693)', () => {
  const NOTE = "Chats on Kiro Agent don't use a sign-in made here. Sign in from the chat, with its Authorize card."
  const AGAIN_NOTE = "Chats on Kiro Agent don't use this sign-in yet. Sign in again to save it for them."

  it('says the chat signs in itself, and keeps the control and its flow', async () => {
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'docsServer', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({ slug: 'docsServer', state: 'minting' })

    render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" again kasChatNote="chat" />)

    expect(screen.getByTestId('mcp-sign-in-kas-chat-note')).toHaveTextContent(NOTE)
    fireEvent.click(screen.getByRole('button', { name: /Sign in again/ }))
    await flush()
    expect(mockApi.connectionsMintServer).toHaveBeenCalledWith('docsServer')
    // The line stays through the flow, not only beside the idle button.
    expect(screen.getByTestId('mcp-sign-in-kas-chat-note')).toBeInTheDocument()
  })

  it('says to sign in again when the held grant is one KAS chats lack', () => {
    render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" again kasChatNote="again" />)

    expect(screen.getByTestId('mcp-sign-in-kas-chat-note')).toHaveTextContent(AGAIN_NOTE)
    expect(screen.getByRole('button', { name: /Sign in again/ })).toBeInTheDocument()
  })

  it('shows no line by default', () => {
    render(<McpRowSignIn target={{ slug: 'linear' }} serverName="linear" />)

    expect(screen.getByRole('button', { name: /Sign in/ })).toBeInTheDocument()
    expect(screen.queryByTestId('mcp-sign-in-kas-chat-note')).toBeNull()
  })

  it('keeps an in-flight sign-in when the line flips', async () => {
    mockApi.connectionsMintServer.mockResolvedValue({ ok: true, slug: 'docsServer', state: 'minting', token: 't1' })
    mockApi.connectionsMintServerState.mockResolvedValue({
      slug: 'docsServer',
      state: 'waiting',
      oauth_url: 'https://docs.example.com/authorize',
    })

    const { rerender } = render(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" kasChatNote="chat" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    await flush()
    await tickPolls(1)
    expect(screen.getByRole('link', { name: /Authorize docsServer/ })).toBeInTheDocument()

    // The harness changes and the next MCP list repaints the row.
    rerender(<McpRowSignIn target={{ server: 'docsServer' }} serverName="docsServer" />)
    await flush()

    expect(screen.queryByTestId('mcp-sign-in-kas-chat-note')).toBeNull()
    expect(screen.getByRole('link', { name: /Authorize docsServer/ })).toBeInTheDocument()
    expect(mockApi.connectionsMintServer).toHaveBeenCalledTimes(1)
  })
})
