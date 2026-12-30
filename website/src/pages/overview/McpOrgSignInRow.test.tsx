/**
 * The organization sign-in row at the top of MCP Servers: set up, sign in, the
 * link while the gateway waits, and sign out after a confirm.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import type { McpOrgSignIn } from '../../api/client/mcp'
import { ApiError } from '../../api/apiError'

const { status, start, signOut, cancel, setup } = vi.hoisted(() => ({
  status: vi.fn(), start: vi.fn(), signOut: vi.fn(), cancel: vi.fn(), setup: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  api: {
    mcpOrgSignInStatus: () => status(),
    mcpOrgSignInStart: (issuer: string, clientId: string) => start(issuer, clientId),
    mcpOrgSignInSignOut: (issuer: string, clientId: string) => signOut(issuer, clientId),
    mcpOrgSignInCancel: (issuer: string, clientId: string, attempt: string) => cancel(issuer, clientId, attempt),
    mcpOrgSignInSetup: (...a: unknown[]) => setup(...a),
  },
}))

const { held, relayed } = vi.hoisted(() => ({ held: { value: false }, relayed: { value: false } }))
vi.mock('../../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: () => held.value }))
vi.mock('../../lib/basePath', async importOriginal => ({
  ...(await importOriginal<typeof import('../../lib/basePath')>()),
  isRelayedPane: () => relayed.value,
}))

import { useEffect } from 'react'
import McpOrgSignInRow, { McpOrgSignInSlot } from './McpOrgSignInRow'
import { McpStagedEditsProvider, useSetMcpStagedEdits } from '../connections/mcpStagedEditsContext'

function StagedEdits() {
  const setStaged = useSetMcpStagedEdits()
  useEffect(() => { setStaged(true) }, [setStaged])
  return null
}

const ORG: McpOrgSignIn = {
  state: 'signed_out', issuer: 'https://idp.example.com/oauth2', host: 'idp.example.com', name: 'Example', clientId: 'placeholder-client',
}

function draw() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider>)
}

describe('McpOrgSignInRow', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    held.value = false
    relayed.value = false
  })

  it('links the off state to the setting that turns sign-in saving on', async () => {
    status.mockResolvedValue({ ...ORG, state: 'unavailable' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider></MemoryRouter>)
    const link = await screen.findByTestId('mcp-org-sign-in-saving-link')
    expect(link.getAttribute('href')).toBe('/settings/connections')
    expect(link).toHaveTextContent('Turn on saving')
  })

  it('draws the off state without the link where there is no router', async () => {
    status.mockResolvedValue({ ...ORG, state: 'unavailable' })
    draw()
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/saving MCP sign-ins is off/)
    expect(screen.queryByTestId('mcp-org-sign-in-saving-link')).toBeNull()
  })

  it('says what a setup that needs fixing lacks, in plain words', async () => {
    status.mockResolvedValue({ state: 'invalid_config' })
    draw()
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent('Add an issuer URL and client ID.')
    expect(screen.getByTestId('mcp-org-sign-in').textContent).not.toMatch(/identityProvider|mcp\.json/)
  })

  it('offers a setup when no organization is set up, and saves it', async () => {
    status.mockResolvedValue({ state: 'not_configured' })
    setup.mockResolvedValue(ORG)
    draw()
    // The title and Set up say it all: no line describing the empty state.
    expect((await screen.findByTestId('mcp-org-sign-in')).textContent).toBe('Organization sign-in:Set up')
    fireEvent.click(await screen.findByRole('button', { name: /set up/i }))
    const form = screen.getByTestId('mcp-org-setup')
    const [issuer, client, name] = within(form).getAllByRole('textbox')
    // The gateway's own limits, so a value it refuses cannot be typed.
    expect([issuer, client, name].map(f => f.getAttribute('maxlength'))).toEqual(['2048', '200', '200'])
    fireEvent.change(issuer, { target: { value: ORG.issuer } })
    fireEvent.change(client, { target: { value: ORG.clientId } })
    fireEvent.change(name, { target: { value: 'Example' } })
    fireEvent.click(within(form).getByRole('button', { name: /save/i }))
    await waitFor(() => expect(setup).toHaveBeenCalledWith(ORG.issuer, ORG.clientId, 'Example', { issuer: '', clientId: '' }))
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed out/i)
    expect(screen.queryByTestId('mcp-org-setup')).toBeNull()
  })

  it('signs in and shows the link the gateway waits on', async () => {
    status.mockResolvedValue(ORG)
    start.mockResolvedValue({ ...ORG, state: 'signing_in', oauthUrl: 'https://idp.example.com/oauth2/authorize?x=1' })
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /sign in to idp\.example\.com/i }))
    const link = await screen.findByRole('link', { name: /open idp\.example\.com sign-in/i })
    // The start names the organization the row showed, so the gateway can refuse a stale one.
    expect(start).toHaveBeenCalledWith(ORG.issuer, ORG.clientId)
    expect(link).toHaveAttribute('href', 'https://idp.example.com/oauth2/authorize?x=1')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.getByTestId('mcp-org-browser-hint')).toHaveTextContent(/browser on the computer/i)
  })

  it('keeps the sign-in it started when an older read lands after it', async () => {
    status.mockResolvedValue(ORG)
    start.mockResolvedValue({ ...ORG, state: 'signing_in', oauthUrl: 'https://idp.example.com/oauth2/authorize?x=1' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider>)
    const button = await screen.findByRole('button', { name: /sign in to idp\.example\.com/i })
    // A read that started before the click and answers after it, with the old state.
    let answer: (v: McpOrgSignIn) => void = () => {}
    status.mockImplementationOnce(() => new Promise<McpOrgSignIn>(r => { answer = r }))
    void client.refetchQueries()
    await waitFor(() => expect(status).toHaveBeenCalledTimes(2))
    fireEvent.click(button)
    await screen.findByRole('link', { name: /open idp\.example\.com sign-in/i })
    await act(async () => { answer(ORG) })
    // The answer the click got stands, so the row keeps polling the sign-in.
    expect(client.getQueryData<McpOrgSignIn>(['mcp-org-sign-in'])?.state).toBe('signing_in')
  })

  it('signs out only after a confirm', async () => {
    status.mockResolvedValue({ ...ORG, state: 'signed_in' })
    signOut.mockResolvedValue(ORG)
    draw()
    // The running-chats limit is said in the confirm, and the action group is Sign out and Edit only.
    const actions = await screen.findByTestId('mcp-org-sign-in-actions')
    expect(within(actions).getAllByRole('button').map(b => b.textContent)).toEqual(['Sign out', 'Edit'])
    expect(screen.queryByTestId('mcp-org-sign-out-hint')).toBeNull()
    fireEvent.click(await screen.findByRole('button', { name: /sign out/i }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toMatch(/already running keep using it/)
    expect(signOut).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: /sign out/i }))
    await waitFor(() => expect(signOut).toHaveBeenCalledWith(ORG.issuer, ORG.clientId))
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed out/i)
  })

  it('names an unfinished sign-in and a setup that needs fixing', async () => {
    status.mockResolvedValue({ ...ORG, reason: 'expired' })
    const { unmount } = draw()
    expect(await screen.findByTestId('mcp-org-sign-in-ended')).toHaveTextContent(/did not finish/i)
    unmount()
    status.mockResolvedValue({ state: 'invalid_config' })
    draw()
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent('Add an issuer URL and client ID.')
  })

  it('says when the row could not be read, and retries', async () => {
    status.mockRejectedValueOnce(new Error('500')).mockResolvedValue(ORG)
    draw()
    const notice = await screen.findByTestId('mcp-org-sign-in-load-error')
    expect(notice).toHaveTextContent(/could not be read/i)
    fireEvent.click(within(notice).getByRole('button', { name: /retry/i }))
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed out/i)
  })

  it('keeps a drawn row and says so when a later read fails', async () => {
    status.mockResolvedValueOnce({ ...ORG, state: 'signed_in' }).mockRejectedValue(new Error('500'))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider>)
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed in/i)
    await client.refetchQueries({ queryKey: ['mcp-org-sign-in'] })
    expect(await screen.findByTestId('mcp-org-sign-in-load-error')).toBeInTheDocument()
    expect(screen.getByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed in/i)
  })

  it('reads the row again when it is shown again', async () => {
    status.mockResolvedValue({ ...ORG, state: 'signed_in' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const view = render(<QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider>)
    await screen.findByTestId('mcp-org-sign-in-state')
    view.unmount()
    status.mockResolvedValue(ORG)
    render(<QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider>)
    await waitFor(() => expect(screen.getByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed out/i))
    expect(status).toHaveBeenCalledTimes(2)
  })

  it('reads the row again when the gateway says another organization is set up', async () => {
    status.mockResolvedValue(ORG)
    start.mockRejectedValue(new ApiError(409, 'Conflict', JSON.stringify({ code: 'org_changed' })))
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /sign in to idp\.example\.com/i }))
    await screen.findByTestId('mcp-org-sign-in-error')
    await waitFor(() => expect(status).toHaveBeenCalledTimes(2))
  })

  it('says sign-in needs Kiro Agent and leads to the chat settings, with no sign-in offered', async () => {
    status.mockResolvedValue({ ...ORG, state: 'needs_kas' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter><QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider></MemoryRouter>)
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/only while chats run on Kiro Agent/i)
    expect(screen.getByTestId('mcp-org-sign-in-needs-kas-link')).toHaveAttribute('href', '/settings/chat')
    expect(screen.queryByRole('button', { name: /sign in to/i })).toBeNull()
  })

  it('cancels a running sign-in without signing out, and asks nothing', async () => {
    status.mockResolvedValue({ ...ORG, state: 'signing_in', oauthUrl: 'https://idp.example.com/oauth2/authorize', attempt: 'a1' })
    cancel.mockResolvedValue({ ...ORG, state: 'signed_in' })
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /^cancel$/i }))
    await waitFor(() => expect(cancel).toHaveBeenCalledWith(ORG.issuer, ORG.clientId, 'a1'))
    expect(signOut).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('keeps Cancel off while a setup is being saved', async () => {
    status.mockResolvedValue({ state: 'not_configured' })
    setup.mockImplementation(() => new Promise<McpOrgSignIn>(() => {}))
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /set up/i }))
    const form = screen.getByTestId('mcp-org-setup')
    const boxes = within(form).getAllByRole('textbox')
    fireEvent.change(boxes[0], { target: { value: ORG.issuer } })
    fireEvent.change(boxes[1], { target: { value: ORG.clientId } })
    fireEvent.click(within(form).getByRole('button', { name: /save/i }))
    await waitFor(() => expect(within(form).getByRole('button', { name: /cancel/i })).toBeDisabled())
  })

  it('saves against the setup the form opened on, not one read later', async () => {
    status.mockResolvedValue(ORG)
    setup.mockResolvedValue(ORG)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><McpOrgSignInRow /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: /edit/i }))
    // Another tab saves another organization; this tab reads it while the form is open.
    status.mockResolvedValue({ ...ORG, issuer: 'https://other.example.com/oauth2', host: 'other.example.com' })
    await act(async () => { await client.refetchQueries() })
    await waitFor(() => expect(screen.getByTestId('mcp-org-sign-in').textContent).toMatch(/other\.example\.com/))
    fireEvent.click(within(screen.getByTestId('mcp-org-setup')).getByRole('button', { name: /save/i }))
    await waitFor(() => expect(setup).toHaveBeenCalledTimes(1))
    expect(setup.mock.calls[0][3]).toEqual({ issuer: ORG.issuer, clientId: ORG.clientId })
  })

  it('leaves an untouched name out of the save, so another tab\'s rename stays', async () => {
    status.mockResolvedValue({ ...ORG, name: 'Example' })
    setup.mockResolvedValue(ORG)
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><McpOrgSignInRow /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: /edit/i }))
    const form = screen.getByTestId('mcp-org-setup')
    const [, client] = within(form).getAllByRole('textbox')
    fireEvent.change(client, { target: { value: 'new-client' } })
    fireEvent.click(within(form).getByRole('button', { name: /save/i }))
    await waitFor(() => expect(setup).toHaveBeenCalledTimes(1))
    expect(setup.mock.calls[0].slice(0, 3)).toEqual([ORG.issuer, 'new-client', undefined])

    fireEvent.click(await screen.findByRole('button', { name: /edit/i }))
    const again = screen.getByTestId('mcp-org-setup')
    fireEvent.change(within(again).getAllByRole('textbox')[2], { target: { value: 'Renamed' } })
    fireEvent.click(within(again).getByRole('button', { name: /save/i }))
    await waitFor(() => expect(setup).toHaveBeenCalledTimes(2))
    expect(setup.mock.calls[1][2]).toBe('Renamed')
  })

  it('says a save failed when the refusal names no code', async () => {
    status.mockResolvedValue(ORG)
    setup.mockRejectedValue(new ApiError(500, 'Internal Server Error', '{"error":"failed"}'))
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /edit/i }))
    fireEvent.click(within(screen.getByTestId('mcp-org-setup')).getByRole('button', { name: /save/i }))
    expect(await screen.findByTestId('mcp-org-sign-in-error')).toHaveTextContent(/.+/)
    expect(screen.getByTestId('mcp-org-setup')).toBeInTheDocument()
  })

  it('says the organization was not changed when the old sign-in could not be removed', async () => {
    status.mockResolvedValue(ORG)
    setup.mockRejectedValue(new ApiError(503, 'Service Unavailable', JSON.stringify({ code: 'org_previous_sign_in_kept' })))
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /edit/i }))
    fireEvent.click(within(screen.getByTestId('mcp-org-setup')).getByRole('button', { name: /save/i }))
    expect(await screen.findByTestId('mcp-org-sign-in-error')).toHaveTextContent(
      "The previous organization's sign-in could not be removed. Nothing was changed.",
    )
    expect(screen.getByTestId('mcp-org-setup')).toBeInTheDocument()
  })

  it.each([false, true])('offers the agent hand-off on an error only with no staged MCP edits=%s', async staged => {
    status.mockRejectedValue(new Error('500'))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><McpStagedEditsProvider>
      {staged && <StagedEdits />}
      <McpOrgSignInRow />
    </McpStagedEditsProvider></QueryClientProvider>)
    const notice = await screen.findByTestId('mcp-org-sign-in-load-error')
    const handoff = within(notice).queryByRole('button', { name: /ask the agent/i })
    if (staged) expect(handoff).toBeNull()
    else expect(handoff).not.toBeNull()
  })

  it.each([['a Shared Crew teammate', true, false], ['a relayed pane', false, true]])(
    'draws no row and reads nothing for %s', async (_who, isHeld, isRelayed) => {
      held.value = isHeld
      relayed.value = isRelayed
      status.mockResolvedValue(ORG)
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const { container } = render(<QueryClientProvider client={client}><McpOrgSignInSlot /></QueryClientProvider>)
      await act(async () => {})
      expect(container.textContent).toBe('')
      expect(status).not.toHaveBeenCalled()
    },
  )

  it('draws the row for the owner outside a relayed pane', async () => {
    status.mockResolvedValue(ORG)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><McpOrgSignInSlot /></QueryClientProvider>)
    expect(await screen.findByTestId('mcp-org-sign-in')).toBeInTheDocument()
  })

  it('closes a setup form filled from a setup another tab replaced', async () => {
    status.mockResolvedValue(ORG)
    setup.mockRejectedValue(new ApiError(409, 'Conflict', JSON.stringify({ code: 'org_changed' })))
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /edit/i }))
    fireEvent.click(within(screen.getByTestId('mcp-org-setup')).getByRole('button', { name: /save/i }))
    await waitFor(() => expect(screen.queryByTestId('mcp-org-setup')).toBeNull())
    expect(status).toHaveBeenCalledTimes(2)
  })
})
