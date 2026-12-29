import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import RestartButton from './RestartButton'
import { api } from '../api/client'
import { statusErrText } from '../api/apiError'
import { confirmAction } from '../test/confirmAction'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, restartSessions: vi.fn() } }
})

const restartSessions = vi.mocked(api.restartSessions)

describe('RestartButton', () => {
  beforeEach(() => {
    restartSessions.mockReset()
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

  it('asks first, saying what stays, what finishes first and what does not wait, and does nothing when declined', async () => {
    // The reassurance has to land at the moment of the click, not only in a
    // hover title: a reader who reads "Restart" as breaking something never
    // presses it, and a saved template change never reaches a running chat.
    render(<RestartButton />)
    fireEvent.click(screen.getByRole('button'))
    const dialog = await screen.findByRole('dialog', { name: /apply & restart/i })
    // The reset waits for a turn in progress (reset_sessions defers busy sessions),
    // so the confirm must not say a running reply stops.
    expect(dialog).toHaveTextContent(/Chats and their history stay; a running reply or scheduled run finishes first\. Agents in a channel restart at once, and in-flight shared MCP calls fail\./)
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' })) })
    expect(restartSessions).not.toHaveBeenCalled()
  })

  it('reports success and clears the notice after the timeout', async () => {
    restartSessions.mockResolvedValue(undefined as never)
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const ok = await screen.findByText(/sessions restarted/i)
    expect(ok.className).toContain('text-ok')
    expect(restartSessions).toHaveBeenCalledTimes(1)
    // Button is re-enabled once the call settles.
    await waitFor(() => expect(screen.getByRole('button')).toBeEnabled())

    act(() => { vi.advanceTimersByTime(5000) })
    await waitFor(() => expect(screen.queryByText(/sessions restarted/i)).not.toBeInTheDocument())
  })

  it('surfaces the Error message on failure through ErrorNotice, and keeps it until dismissed', async () => {
    restartSessions.mockRejectedValue(new Error('zzq-restart-broke'))
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button', { name: /apply & restart/i }))
    await confirmAction(/apply & restart/i)
    const notice = await screen.findByTestId('restart-button-error')
    expect(notice).toHaveAttribute('role', 'alert')
    // The page's sentence leads; the server's reason follows it.
    expect(notice).toHaveTextContent('Could not restart — zzq-restart-broke')
    // No agent hand-off: it would navigate away from the page the button sits in.
    expect(screen.queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
    // A failure does not time out; the reader dismisses it.
    act(() => { vi.advanceTimersByTime(6000) })
    expect(screen.getByTestId('restart-button-error')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByTestId('restart-button-error')).not.toBeInTheDocument()
  })

  it('ends the sentence once when the reason is a proxy 502 page', async () => {
    // The restart is pressed while a tunnel serves its own 502 page; the
    // template adds the period after the reason, so the reason must not.
    restartSessions.mockRejectedValue(new Error(statusErrText(502, '<!DOCTYPE html><html><body>502</body></html>')))
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button', { name: /apply & restart/i }))
    await confirmAction(/apply & restart/i)
    expect(await screen.findByTestId('restart-button-error')).toHaveTextContent(
      'Could not restart — The server is temporarily unavailable (HTTP 502). Wait a moment, then press Apply & Restart again.',
    )
  })

  it('falls back to the generic failure text for a non-Error rejection', async () => {
    restartSessions.mockRejectedValue('zzq-not-an-error')
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const notice = await screen.findByTestId('restart-button-error')
    expect(notice).toHaveTextContent(/restart failed/i)
  })

  it('disables itself while the restart is in flight', async () => {
    let release: (() => void) | undefined
    restartSessions.mockImplementation(
      () => new Promise<void>(resolve => { release = resolve }) as never,
    )
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const button = await screen.findByRole('button')
    await waitFor(() => expect(button).toBeDisabled())
    expect(button.className).toContain('cursor-wait')
    expect(screen.getByText(/restarting/i)).toBeInTheDocument()
    fireEvent.click(button)
    expect(restartSessions).toHaveBeenCalledTimes(1)

    await act(async () => { release?.() })
    await waitFor(() => expect(screen.getByRole('button')).toBeEnabled())
  })

  it('reports a FAILED MCP reconcile instead of claiming the config was applied', async () => {
    // The HTTP call succeeded and the sessions did restart, but the reconcile
    // before it failed — so the config on disk may not match the sources.
    // Claiming "config applied" here is the lie this button exists to avoid.
    restartSessions.mockResolvedValue({
      ok: true,
      sessions_reset: 2,
      mcp_synced: 0,
      mcp_sync_ok: false,
    } as never)
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const notice = await screen.findByTestId('restart-button-error')
    expect(notice).toHaveTextContent(/mcp sync failed/i)
    expect(screen.queryByText(/config applied/i)).not.toBeInTheDocument()
  })

  it('reports shared MCP servers that did not restart instead of claiming success', async () => {
    restartSessions.mockResolvedValue({
      ok: true,
      sessions_reset: 2,
      mcp_synced: 0,
      mcp_sync_ok: true,
      mcp_broker_restarted: false,
      mcp_not_restarted: ['alpha', 'echo'],
    } as never)
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const notice = await screen.findByTestId('restart-button-error')
    expect(notice).toHaveTextContent(/shared MCP servers didn't restart \(alpha, echo\)/i)
    expect(screen.queryByText(/config applied/i)).not.toBeInTheDocument()
  })

  it('names the servers that did not restart when the MCP sync failed too', async () => {
    restartSessions.mockResolvedValue({
      ok: true,
      sessions_reset: 2,
      mcp_synced: 0,
      mcp_sync_ok: false,
      mcp_broker_restarted: false,
      mcp_not_restarted: ['alpha', 'echo'],
    } as never)
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const notice = await screen.findByTestId('restart-button-error')
    // One sentence for both failures: it says "Sessions restarted" once.
    expect(notice).toHaveTextContent(/mcp sync failed and shared MCP servers didn't restart \(alpha, echo\)/i)
    expect(notice.textContent?.match(/Sessions restarted/g)).toHaveLength(1)
    expect(screen.queryByText(/config applied/i)).not.toBeInTheDocument()
  })

  it.each([true, false])('leaves out an empty server list (sync ok: %s)', async syncOk => {
    restartSessions.mockResolvedValue({
      ok: true,
      sessions_reset: 2,
      mcp_synced: 0,
      mcp_sync_ok: syncOk,
      mcp_broker_restarted: false,
      mcp_not_restarted: [],
    } as never)
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const notice = await screen.findByTestId('restart-button-error')
    expect(notice).toHaveTextContent(/shared MCP servers didn't restart — check gateway logs/i)
    expect(notice).not.toHaveTextContent('()')
  })

  it('still reports plain success when the reconcile is ok', async () => {
    restartSessions.mockResolvedValue({
      ok: true,
      sessions_reset: 2,
      mcp_synced: 3,
      mcp_sync_ok: true,
    } as never)
    render(<RestartButton />)

    fireEvent.click(screen.getByRole('button'))
    await confirmAction(/apply & restart/i)
    const ok = await screen.findByText(/config applied/i)
    expect(ok.className).toContain('text-ok')
  })

  it('keeps one question open for repeated restart presses', async () => {
    render(<RestartButton />)
    const button = screen.getByRole('button', { name: /apply & restart/i })
    fireEvent.click(button)
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(button)
    expect(screen.getAllByRole('dialog')).toEqual([dialog])
    expect(restartSessions).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' })) })
  })
})
