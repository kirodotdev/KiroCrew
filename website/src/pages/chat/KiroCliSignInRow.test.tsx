import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import KiroCliSignInRow from './KiroCliSignInRow'
import { api } from '../../api/client'
import { KIRO_PREREQUISITE_KEY } from '../../hooks/useKiroPrerequisite'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return { ...mod, api: { ...mod.api, kiroPrerequisite: vi.fn(), viewerOwnerOk: vi.fn(async () => true) } }
})

const kiroPrerequisite = vi.mocked(api.kiroPrerequisite)

/** One resolved prerequisite read on a fresh cache; the ceiling bounds a loaded worker. */
const READ_TIMEOUT_MS = 5_000

const SIGNED_OUT = {
  platform: 'Linux',
  installed: true,
  authenticated: false,
  login_command: 'kiro-cli login',
  sso_login_command: 'kiro-cli login --use-device-flow --license pro',
  bundled_cli: false,
}

describe('KiroCliSignInRow', () => {
  beforeEach(() => {
    kiroPrerequisite.mockReset()
    vi.mocked(api.viewerOwnerOk).mockReset()
  })

  it('shows the two labelled commands the gateway serves', async () => {
    kiroPrerequisite.mockResolvedValue(SIGNED_OUT as never)
    renderWithProviders(<KiroCliSignInRow fallback="fallback text" />)
    // The prerequisite read answers, then the commands render.
    expect(await screen.findByText(SIGNED_OUT.sso_login_command, {}, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByText(SIGNED_OUT.login_command)).toBeInTheDocument()
    expect(screen.getByText(/Personal account/)).toBeInTheDocument()
    expect(screen.getByText(/Organization SSO/)).toBeInTheDocument()
  })

  it('keeps the row text and Check sign-in again when the status still reads signed in', async () => {
    kiroPrerequisite.mockResolvedValue({ ...SIGNED_OUT, authenticated: true } as never)
    renderWithProviders(<KiroCliSignInRow fallback="fallback text" />)
    // A mid-session expiry can leave the status stale: the failed turn still shows.
    // The status answers signed in: the row keeps its text and the recheck.
    expect(await screen.findByRole('button', { name: /Check sign-in again/ }, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByText('fallback text')).toBeInTheDocument()
    expect(screen.queryByText(SIGNED_OUT.login_command)).toBeNull()
  })

  it('on the relay it offers the commands and the Sign in button, and keeps the button once kiro-cli is signed in', async () => {
    kiroPrerequisite.mockResolvedValue(SIGNED_OUT as never)
    const { unmount } = renderWithProviders(<KiroCliSignInRow fallback="fallback text" crewSignIn />)
    // The prerequisite read answers signed out: both ways in.
    expect(await screen.findByText(SIGNED_OUT.sso_login_command, {}, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Check sign-in again/ })).toBeInTheDocument()
    // One primary: Check sign-in again is filled, Sign in is the outlined fallback.
    expect(screen.getByTestId('kiro-sign-in-open')).not.toHaveClass('bg-accent')
    expect(screen.getByRole('button', { name: /Check sign-in again/ })).toHaveClass('bg-accent')
    unmount()
    kiroPrerequisite.mockResolvedValue({ ...SIGNED_OUT, authenticated: true } as never)
    renderWithProviders(<KiroCliSignInRow fallback="fallback text" crewSignIn />)
    // kiro-cli reads signed in (maybe stale): the row text, the recheck and Sign in.
    expect(await screen.findByRole('button', { name: /Check sign-in again/ }, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByText('fallback text')).toBeInTheDocument()
    expect(screen.getByTestId('kiro-sign-in-open')).toBeInTheDocument()
    expect(screen.queryByText(SIGNED_OUT.login_command)).toBeNull()
  })

  it("on the relay a Shared Crew teammate reads the Crew's-owner notice in place of the Sign in button", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValueOnce(false)
    kiroPrerequisite.mockResolvedValue(SIGNED_OUT as never)
    renderWithProviders(<KiroCliSignInRow fallback="fallback text" crewSignIn />)
    // The prerequisite read and the owner read answer separately: wait for each.
    expect(await screen.findByRole('button', { name: /Check sign-in again/ }, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
    expect(await screen.findByTestId('kas-login-owner-only', {}, { timeout: READ_TIMEOUT_MS })).toHaveTextContent(
      "Only the Crew's owner can sign this Crew in to Kiro or out of it.",
    )
    expect(screen.queryByTestId('kiro-sign-in-open')).toBeNull()
    // The commands run on the Crew's machine, and the turn's text says to sign in:
    // the teammate reads the Crew's state instead.
    expect(screen.queryByText(SIGNED_OUT.login_command)).toBeNull()
    expect(screen.queryByText(SIGNED_OUT.sso_login_command)).toBeNull()
    expect(screen.getByText("This Crew isn't signed in to Kiro")).toBeInTheDocument()
    expect(screen.queryByText('fallback text')).toBeNull()
  })

  it('keeps the row text when the status cannot name the commands (a viewer sees not installed)', async () => {
    kiroPrerequisite.mockResolvedValue({ ...SIGNED_OUT, installed: false } as never)
    renderWithProviders(<KiroCliSignInRow fallback="fallback text" />)
    expect(await screen.findByText('fallback text', {}, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.queryByText(SIGNED_OUT.login_command)).toBeNull()
  })

  it('Check again probes the host, and a signed-in answer says so in place of the failed turn', async () => {
    kiroPrerequisite.mockResolvedValueOnce(SIGNED_OUT as never)
    renderWithProviders(<KiroCliSignInRow fallback="fallback text" crewSignIn />)
    // The first read answers signed out.
    const button = await screen.findByRole('button', { name: /Check sign-in again/ }, { timeout: READ_TIMEOUT_MS })
    const live = screen.getByTestId('kiro-cli-sign-in-live')
    expect(live).toHaveAttribute('aria-live', 'polite')
    expect(live).toBeEmptyDOMElement()
    kiroPrerequisite.mockResolvedValue({ ...SIGNED_OUT, authenticated: true } as never)
    fireEvent.click(button)
    // The explicit re-read answers signed in: the row says so and asks for the resend.
    await waitFor(() => expect(kiroPrerequisite).toHaveBeenLastCalledWith('explicit'), { timeout: READ_TIMEOUT_MS })
    expect(await screen.findByTestId('kiro-cli-sign-in-ok', {}, { timeout: READ_TIMEOUT_MS })).toHaveTextContent(
      "You're signed in to Kiro. Send your message again to continue.",
    )
    // The line arrives inside the region that was already mounted, so it is announced.
    expect(live).toBeInTheDocument()
    expect(live).toContainElement(screen.getByTestId('kiro-cli-sign-in-ok'))
    expect(screen.queryByText('fallback text')).toBeNull()
    expect(screen.queryByText(SIGNED_OUT.login_command)).toBeNull()
    expect(screen.queryByRole('button', { name: /Check sign-in again/ })).toBeNull()
    // On the relay the failed sign-in may be Kiro Crew's own: its sign-in stays, as the
    // outlined fallback that names it, so it does not contradict the signed-in line.
    expect(screen.getByTestId('kiro-sign-in-open')).toHaveTextContent('Use the Kiro Crew sign-in')
    expect(screen.getByTestId('kiro-sign-in-open')).not.toHaveClass('bg-accent')
  })

  it('a failed Check again never says signed in, even when a later latch read does', async () => {
    kiroPrerequisite.mockResolvedValueOnce(SIGNED_OUT as never)
    const { queryClient } = renderWithProviders(<KiroCliSignInRow fallback="fallback text" />)
    const button = await screen.findByRole('button', { name: /Check sign-in again/ }, { timeout: READ_TIMEOUT_MS })
    kiroPrerequisite.mockRejectedValueOnce(new Error('gateway 500'))
    fireEvent.click(button)
    expect(await screen.findByTestId('kiro-cli-sign-in-recheck-error', {}, { timeout: READ_TIMEOUT_MS })).toBeInTheDocument()
    // A latch read (no explicit probe) that still says signed in, like the gate's poll.
    kiroPrerequisite.mockResolvedValue({ ...SIGNED_OUT, authenticated: true } as never)
    await act(async () => { await queryClient.refetchQueries({ queryKey: KIRO_PREREQUISITE_KEY }) })
    await waitFor(() => expect(screen.queryByTestId('kiro-cli-sign-in-recheck-error')).toBeNull(), { timeout: READ_TIMEOUT_MS })
    expect(screen.queryByTestId('kiro-cli-sign-in-ok')).toBeNull()
    expect(screen.getByText('fallback text')).toBeInTheDocument()
  })

  it('Check again that still reads signed out keeps the commands and no success line', async () => {
    kiroPrerequisite.mockResolvedValue(SIGNED_OUT as never)
    renderWithProviders(<KiroCliSignInRow fallback="fallback text" />)
    const button = await screen.findByRole('button', { name: /Check sign-in again/ }, { timeout: READ_TIMEOUT_MS })
    fireEvent.click(button)
    await waitFor(() => expect(kiroPrerequisite).toHaveBeenLastCalledWith('explicit'), { timeout: READ_TIMEOUT_MS })
    // The re-read is done once the button is no longer busy.
    await waitFor(() => expect(screen.getByRole('button', { name: /Check sign-in again/ })).not.toBeDisabled(), {
      timeout: READ_TIMEOUT_MS,
    })
    // Flush the press's settled `.then` (the row's checked mark) before reading the row.
    await act(async () => {})
    expect(screen.getByText(SIGNED_OUT.login_command)).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-cli-sign-in-ok')).toBeNull()
  })
})
