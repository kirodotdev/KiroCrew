import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import RemoteUpdateControl from '../components/RemoteUpdateControl'

vi.mock('../api/client', () => ({
  api: {
    instancesVersions: vi.fn(),
    remoteUpdateStatus: vi.fn(),
    updateRemoteInstance: vi.fn(),
  },
}))
import { api } from '../api/client'

const RUNNING = {
  state: 'running' as const, phase: 'updating' as const,
  started_at: 1, finished_at: null, elapsed_secs: 0, error: '',
  version_before: '0.9.0', version_after: '',
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  vi.mocked(api.remoteUpdateStatus).mockResolvedValue({ job: null })
  vi.mocked(api.updateRemoteInstance).mockResolvedValue({ ok: true, job: RUNNING })
})

describe('RemoteUpdateControl', () => {
  it('runs nothing on the first click: it asks for a confirmation naming the crew', async () => {
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await u.click(await screen.findByRole('button', { name: 'Update Old box' }))
    expect(screen.getByText('Runs the update on “Old box”, then restarts it.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Update “Old box” now/ })).toBeInTheDocument()
    expect(api.updateRemoteInstance).not.toHaveBeenCalled()
  })

  it('keeps the confirmation inside a narrow parent for a long unbroken crew name', async () => {
    const long = 'x'.repeat(128)
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name={long} />)
    await u.click(await screen.findByRole('button', { name: `Update ${long}` }))
    // jsdom does no layout, so this pins the structure that keeps Cancel on a
    // 320px screen: the control never grows past its parent, its text may
    // break inside a name, and the confirm and Cancel buttons wrap.
    const root = screen.getByTestId('remote-update-control')
    expect(root.className).toMatch(/\bmax-w-full\b/)
    expect(root.className).toMatch(/\bmin-w-0\b/)
    expect(root.className).toContain('[overflow-wrap:anywhere]')
    const row = screen.getByTestId('remote-update-confirm-row')
    expect(row.className).toMatch(/\bflex-wrap\b/)
    expect(row.className).toMatch(/\bmax-w-full\b/)
    const confirm = screen.getByRole('button', { name: new RegExp(`Update “${long}” now`) })
    expect(confirm.className).toMatch(/\bmax-w-full\b/)
    expect(row).toContainElement(screen.getByRole('button', { name: 'Cancel' }))
  })

  it('Cancel disarms without running anything', async () => {
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await u.click(await screen.findByRole('button', { name: 'Update Old box' }))
    await u.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('button', { name: 'Update Old box' })).toBeInTheDocument()
    expect(api.updateRemoteInstance).not.toHaveBeenCalled()
  })

  it('keeps keyboard focus on the swapped-in buttons when arming and cancelling', async () => {
    // Arming replaces the pressed Update with the confirm row, and Cancel
    // swaps it back. Each swap unmounts the focused button, so without a
    // handoff focus falls to the page. Arming lands on Cancel, the safe
    // choice, so the Enter that armed it cannot also start the update.
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    const update = await screen.findByRole('button', { name: 'Update Old box' })
    update.focus()
    await u.keyboard('{Enter}')
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Cancel' }))
    await u.keyboard('{Enter}')
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Update Old box' }))
    expect(api.updateRemoteInstance).not.toHaveBeenCalled()
  })

  it('the confirming click starts exactly one job and shows its progress', async () => {
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await u.click(await screen.findByRole('button', { name: 'Update Old box' }))
    await u.click(screen.getByRole('button', { name: /Update “Old box” now/ }))
    expect(await screen.findByText('Updating Old box…')).toBeInTheDocument()
    expect(api.updateRemoteInstance).toHaveBeenCalledTimes(1)
    expect(api.updateRemoteInstance).toHaveBeenCalledWith('old')
  })

  it('shows the restart phase of a running job', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({ job: { ...RUNNING, phase: 'restarting' } })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText('Restarting Old box…')).toBeInTheDocument()
  })

  it('shows the version check after the restart', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({ job: { ...RUNNING, phase: 'verifying' } })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText("Checking Old box's version…")).toBeInTheDocument()
  })

  it('shows the new version once the crew came back on it', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'succeeded', phase: 'done', finished_at: 2, version_after: '0.9.1' },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText('Old box now runs 0.9.1.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Update Old box' })).toBeNull()
  })

  it('says plainly when the update installed nothing, and offers Update again', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'unchanged', phase: 'done', finished_at: 2, version_after: '0.9.0' },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(/Old box restarted but still runs 0\.9\.0: its updater installed nothing/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Update Old box' })).toBeInTheDocument()
  })

  it('says when the crew has not reconnected yet to confirm its version', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'unverified', phase: 'done', finished_at: 2 },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(/has not reconnected yet to confirm its version/)).toBeInTheDocument()
  })

  it('turns an unverified outcome into the new version once the crew answers with one', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'unverified', phase: 'done', finished_at: 2 },
    })
    vi.mocked(api.instancesVersions).mockResolvedValue({
      local_version: '0.9.1',
      instances: [{ id: 'old', name: 'Old box', version: '0.9.1', behind: false, updatable: true }],
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText('Old box now runs 0.9.1.')).toBeInTheDocument()
  })

  it('never calls an update confirmed when the version before it is unknown', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'unverified', phase: 'done', finished_at: 2, version_before: '', version_after: '0.9.1' },
    })
    // A versions row read before the restart still says the old version.
    vi.mocked(api.instancesVersions).mockResolvedValue({
      local_version: '0.9.1',
      instances: [{ id: 'old', name: 'Old box', version: '0.9.0', behind: true, updatable: true }],
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(/now runs 0\.9\.1\. Its version before the update is unknown/)).toBeInTheDocument()
    expect(screen.queryByText(/Old box now runs 0\.9\.\d\.$/)).toBeNull()
  })

  it('shows the remote error tail of a failed update and names the Try again it offers', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'failed', error: 'release feed unreachable', finished_at: 2 },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(/The update on Old box failed: release feed unreachable/)).toBeInTheDocument()
    // The next step names the button by the label it shows.
    expect(screen.getByText(/Fix the cause on Old box .*then select Try again\./)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Update Old box' })).toHaveTextContent('Try again')
  })

  it('shows the counts while the crew finishes its running work', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, phase: 'waiting_for_idle', waiting: { turns: 2, background: 3 } },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(
      await screen.findByText(/Waiting for Old box to finish its running work .*chat turns: 2, background tasks: 3/),
    ).toBeInTheDocument()
  })

  it('lists the work a waiting crew named under the waiting line, as text', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: {
        ...RUNNING,
        phase: 'waiting_for_idle',
        waiting: {
          turns: 0,
          background: 1,
          holders: [{ kind: 'script', name: '<b>nightly-sync</b>', since_secs: 120, count: 1 }],
          holders_more: 1,
        },
      },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    const line = await screen.findByTestId('remote-update-waiting-on')
    expect(line).toHaveTextContent('Running now: <b>nightly-sync</b> (scheduled job, 2m 0s) and 1 more.')
    expect(line.querySelector('b')).toBeNull()
  })

  it('shows exactly the waiting line when the crew named no work', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, phase: 'waiting_for_idle', waiting: { turns: 2, background: 3, holders: [], holders_more: 0 } },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await screen.findByText(/Waiting for Old box/)
    expect(screen.queryByTestId('remote-update-waiting-on')).toBeNull()
    expect(screen.getByTestId('remote-update-control')).toHaveTextContent(
      /^Waiting for Old box to finish its running work before it restarts \(chat turns: 2, background tasks: 3\)…$/,
    )
  })

  it.each([
    ['still_busy', /still running work after 10 minutes and was not restarted/, /If the update installed a new version, Restart now starts it and stops that work/],
    ['peer_cannot_wait', /cannot report its running work and was not restarted\. Update it from its own dashboard/, null],
    ['idle_check_failed', /could not check its running work and was not restarted/, /If the update installed a new version, Restart now starts it/],
  ] as const)('a job that stopped short of the restart (%s) offers Restart now', async (code, text, restartLine) => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'failed', phase: 'waiting_for_idle', code, finished_at: 2 },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(text)).toBeInTheDocument()
    // The update's exit 0 does not prove an install (it also exits 0 when nothing
    // was newer), so the message never says one happened, and offers Restart now
    // only as the way to start a version the update may have installed.
    expect(screen.queryByText(/new version is installed/i)).toBeNull()
    if (restartLine) {
      expect(screen.getByText(restartLine)).toBeInTheDocument()
    }
    // The generic next step would contradict the message, which names its own.
    expect(screen.queryByText(/Fix the cause on Old box/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Restart now' })).toBeInTheDocument()
    if (code === 'peer_cannot_wait') {
      // A retry reaches the same old gateway and ends the same way.
      expect(screen.queryByRole('button', { name: 'Update Old box' })).toBeNull()
    } else {
      expect(screen.getByRole('button', { name: 'Update Old box' })).toHaveTextContent('Try again')
    }
  })

  it('Restart now asks first, then starts a job that does not wait', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'failed', phase: 'waiting_for_idle', code: 'still_busy', finished_at: 2 },
    })
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await u.click(await screen.findByRole('button', { name: 'Restart now' }))
    expect(api.updateRemoteInstance).not.toHaveBeenCalled()
    await u.click(screen.getByRole('button', { name: /Restart “Old box” and stop its work/ }))
    expect(api.updateRemoteInstance).toHaveBeenCalledTimes(1)
    expect(api.updateRemoteInstance).toHaveBeenCalledWith('old', { force: true })
  })

  it('Cancel on the Restart now confirm returns focus to Restart now', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'failed', phase: 'waiting_for_idle', code: 'still_busy', finished_at: 2 },
    })
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    const restart = await screen.findByRole('button', { name: 'Restart now' })
    restart.focus()
    await u.keyboard('{Enter}')
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Cancel' }))
    await u.keyboard('{Enter}')
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Restart now' }))
    expect(api.updateRemoteInstance).not.toHaveBeenCalled()
  })

  it('a failed update that did not stop for running work offers no Restart now', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'failed', error: 'release feed unreachable', finished_at: 2 },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(/release feed unreachable/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Restart now' })).toBeNull()
  })

  it('says when the update ran but the restart failed', async () => {
    vi.mocked(api.remoteUpdateStatus).mockResolvedValue({
      job: { ...RUNNING, state: 'failed', phase: 'restarting', error: 'systemd refused', finished_at: 2 },
    })
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(/^Old box ran its update, but its restart failed: systemd refused$/)).toBeInTheDocument()
    expect(screen.getByText(/Old box keeps running the version it had until it restarts\. Run kirocrew restart on that crew/)).toBeInTheDocument()
    // Exit 0 from the update does not prove an install, so no message claims one.
    expect(screen.queryByText(/new version is installed|old version/i)).toBeNull()
    expect(screen.queryByText(/for example its network or sign-in/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Update Old box' })).toHaveTextContent('Try again')
  })

  it('keeps a failed status poll visible beside the progress of a running job', async () => {
    const u = userEvent.setup()
    vi.mocked(api.remoteUpdateStatus)
      .mockResolvedValueOnce({ job: null })
      .mockRejectedValue(new Error('tunnel dropped'))
    const { queryClient } = renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await u.click(await screen.findByRole('button', { name: 'Update Old box' }))
    await u.click(screen.getByRole('button', { name: /Update “Old box” now/ }))
    expect(await screen.findByText('Updating Old box…')).toBeInTheDocument()
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['instances', 'update-job', 'old'] })
    })
    expect(await screen.findByText(/Could not read Old box's update status: tunnel dropped/)).toBeInTheDocument()
    expect(screen.getByText('Updating Old box…')).toBeInTheDocument()
  })

  it('keeps a failed status read visible beside a settled outcome', async () => {
    const job = { ...RUNNING, state: 'succeeded' as const, phase: 'done' as const, finished_at: 2, version_after: '0.9.1' }
    vi.mocked(api.remoteUpdateStatus).mockResolvedValueOnce({ job }).mockRejectedValue(new Error('tunnel dropped'))
    const { queryClient } = renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText('Old box now runs 0.9.1.')).toBeInTheDocument()
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['instances', 'update-job', 'old'] })
    })
    expect(await screen.findByText(/Could not read Old box's update status: tunnel dropped/)).toBeInTheDocument()
    expect(screen.getByText('Old box now runs 0.9.1.')).toBeInTheDocument()
  })

  it('reports a failed status read rather than looking idle', async () => {
    vi.mocked(api.remoteUpdateStatus).mockRejectedValue(new Error('tunnel dropped'))
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    expect(await screen.findByText(/Could not read Old box's update status: tunnel dropped/)).toBeInTheDocument()
    expect(screen.queryByText(/Fix the cause on Old box/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Update Old box' })).toBeInTheDocument()
  })

  it('shows a refusal from the gateway', async () => {
    vi.mocked(api.updateRemoteInstance).mockRejectedValue(new Error('Old box is already updating'))
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await u.click(await screen.findByRole('button', { name: 'Update Old box' }))
    await u.click(screen.getByRole('button', { name: /Update “Old box” now/ }))
    expect(await screen.findByText(/Old box is already updating/)).toBeInTheDocument()
    expect(screen.queryByText(/Fix the cause on Old box/)).toBeNull()
    await waitFor(() => expect(api.remoteUpdateStatus).toHaveBeenCalledTimes(2))
  })

  it('a refusal because a job already runs gives way to that job', async () => {
    vi.mocked(api.updateRemoteInstance).mockRejectedValue(new Error('Old box is already updating'))
    vi.mocked(api.remoteUpdateStatus)
      .mockResolvedValueOnce({ job: null })
      .mockResolvedValue({ job: { ...RUNNING, phase: 'restarting' } })
    const u = userEvent.setup()
    renderWithProviders(<RemoteUpdateControl instanceId="old" name="Old box" />)
    await u.click(await screen.findByRole('button', { name: 'Update Old box' }))
    await u.click(screen.getByRole('button', { name: /Update “Old box” now/ }))
    expect(await screen.findByText('Restarting Old box…')).toBeInTheDocument()
    expect(screen.queryByText(/Old box is already updating/)).toBeNull()
  })
})
