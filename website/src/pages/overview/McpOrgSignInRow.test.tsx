/**
 * The organization sign-in row at the top of MCP Servers: set up, sign in, the
 * link while the gateway waits, and sign out after a confirm.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import type { McpOrgSignIn } from '../../api/client/mcp'

const { status, start, signOut, setup } = vi.hoisted(() => ({
  status: vi.fn(), start: vi.fn(), signOut: vi.fn(), setup: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  api: {
    mcpOrgSignInStatus: () => status(),
    mcpOrgSignInStart: () => start(),
    mcpOrgSignInSignOut: () => signOut(),
    mcpOrgSignInSetup: (...a: unknown[]) => setup(...a),
  },
}))

import McpOrgSignInRow from './McpOrgSignInRow'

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
  })

  it('offers a setup when no organization is set up, and saves it', async () => {
    status.mockResolvedValue({ state: 'not_configured' })
    setup.mockResolvedValue(ORG)
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /set up/i }))
    const form = screen.getByTestId('mcp-org-setup')
    const [issuer, client, name] = within(form).getAllByRole('textbox')
    fireEvent.change(issuer, { target: { value: ORG.issuer } })
    fireEvent.change(client, { target: { value: ORG.clientId } })
    fireEvent.change(name, { target: { value: 'Example' } })
    fireEvent.click(within(form).getByRole('button', { name: /save/i }))
    await waitFor(() => expect(setup).toHaveBeenCalledWith(ORG.issuer, ORG.clientId, 'Example'))
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed out/i)
    expect(screen.queryByTestId('mcp-org-setup')).toBeNull()
  })

  it('signs in and shows the link the gateway waits on', async () => {
    status.mockResolvedValue(ORG)
    start.mockResolvedValue({ ...ORG, state: 'signing_in', oauthUrl: 'https://idp.example.com/oauth2/authorize?x=1' })
    draw()
    fireEvent.click(await screen.findByRole('button', { name: /sign in to idp\.example\.com/i }))
    const link = await screen.findByRole('link', { name: /open idp\.example\.com sign-in/i })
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
    // The limit sits in the Sign out button's tip, not in prose under the row.
    const tip = within(await screen.findByTestId('mcp-org-sign-out-hint')).getByRole('button')
    expect(tip.getAttribute('title')).toMatch(/already running keep using it/i)
    fireEvent.click(await screen.findByRole('button', { name: /sign out/i }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toMatch(/already running keep using it/)
    expect(signOut).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: /sign out/i }))
    await waitFor(() => expect(signOut).toHaveBeenCalledTimes(1))
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/signed out/i)
  })

  it('names an unfinished sign-in and a setup that needs fixing', async () => {
    status.mockResolvedValue({ ...ORG, reason: 'expired' })
    const { unmount } = draw()
    expect(await screen.findByTestId('mcp-org-sign-in-ended')).toHaveTextContent(/did not finish/i)
    unmount()
    status.mockResolvedValue({ state: 'invalid_config' })
    draw()
    expect(await screen.findByTestId('mcp-org-sign-in-state')).toHaveTextContent(/needs an issuer/i)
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
})
