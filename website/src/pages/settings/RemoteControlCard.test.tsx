import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { copyCode } from '../../utils/clipboard'

vi.mock('../../api/client', () => ({
  api: { remoteControl: vi.fn(), turnOffRemoteControl: vi.fn(), viewerOwnerOk: vi.fn(), restartGateway: vi.fn() },
}))
vi.mock('../../utils/clipboard', () => ({ copyCode: vi.fn(async () => true) }))

import { api, type RemoteControlState } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { RemoteControlCard } from './RemoteControlCard'
import { SETTINGS_REGISTRY } from '../../components/commandPalette/settingsRegistry.gen'
import { scoreSettingEntry } from '../../components/commandPalette/settingsSearchCore'
import { EMPTY_INSTANCE_FORM } from './InstanceFormFields'
import { registerRemoteControlNotice } from '../../components/remoteControlNotice'

const state = (over: Partial<RemoteControlState>): RemoteControlState => ({
  requested: false,
  locked: false,
  running: false,
  ...over,
})

const get = api.remoteControl as ReturnType<typeof vi.fn>
const put = api.turnOffRemoteControl as ReturnType<typeof vi.fn>
const ownerOk = api.viewerOwnerOk as ReturnType<typeof vi.fn>
const restartGateway = api.restartGateway as ReturnType<typeof vi.fn>

describe('RemoteControlCard', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.resetAllMocks()
  })

  it('is found by Settings search and its entry lands on this card (Bug Bash row 60)', async () => {
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'instances.remote-control')
    expect(entry?.tab).toBe('instances')
    expect(scoreSettingEntry('Remote Control', entry!)).not.toBeNull()
    get.mockResolvedValue(state({ requested: true, running: true }))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByTestId('remote-control-card')).toHaveAttribute('data-setting-id', entry!.settingId)
  })

  it('renders nothing when Remote Control was never turned on', async () => {
    get.mockResolvedValue(state({}))
    renderWithProviders(<RemoteControlCard />)
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect(screen.queryByTestId('remote-control-card')).toBeNull()
  })

  it('says the build manages it, not the not-connected line, on a locked build', async () => {
    get.mockResolvedValue(state({ requested: true, locked: true }))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Remote Control is managed by this build and cannot be turned on here.',
    )
    expect(screen.queryByText(/Restart/)).toBeNull()
    expect(screen.queryByText(/on but not connected/)).toBeNull()
    // Off still clears the stored setting; no turn-on hint, since `on` is refused here.
    expect(screen.getByRole('button', { name: 'Turn off' })).toBeInTheDocument()
    expect(screen.queryByTestId('remote-control-off-effect')).toBeNull()
  })

  it('gives no turn-on hint after turning it off on a locked build', async () => {
    get.mockResolvedValue(state({ requested: true, locked: true }))
    put.mockResolvedValue(state({ locked: true }))
    renderWithProviders(<RemoteControlCard />)
    fireEvent.click(await screen.findByRole('button', { name: 'Turn off' }))
    const done = await screen.findByText(/It stays off until you turn it back on/)
    expect(done).toHaveTextContent('managed by this build and cannot be turned on here')
    expect(done).not.toHaveTextContent('kirocrew remote-control on')
    expect(done.querySelector('code')).toBeNull()
  })

  it('reads as a locked build on an edition with its own tunnel and no notice', async () => {
    // Even if a stale read said restart_needed, no restart connects the relay here.
    get.mockResolvedValue(state({ requested: true, edition_tunnel: true, restart_needed: true }))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Remote Control is managed by this build and cannot be turned on here.',
    )
    expect(screen.queryByText(/Restart/)).toBeNull()
    expect(screen.queryByText(/on but not connected/)).toBeNull()
    // The setting does nothing on such an edition, so the card offers no Turn off.
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull()
    expect(screen.queryByTestId('remote-control-off-effect')).toBeNull()
  })

  it("draws the edition's notice in place of the relay lines", async () => {
    registerRemoteControlNotice({ id: 'test:notice', component: () => <p>edition notice</p> })
    get.mockResolvedValue(state({ requested: true, edition_tunnel: true }))
    renderWithProviders(<RemoteControlCard />)
    const card = await screen.findByTestId('remote-control-card')
    expect(within(card).getByText('edition notice')).toBeInTheDocument()
    expect(within(card).queryByText(/Restart/)).toBeNull()
    expect(within(card).queryByText(/managed by this build/)).toBeNull()
    expect(within(card).queryByRole('button', { name: 'Turn off' })).toBeNull()
  })

  it('reads as with no notice when the notice throws', async () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => {})
    registerRemoteControlNotice({
      id: 'test:boom',
      component: () => {
        throw new Error('boom')
      },
    })
    get.mockResolvedValue(state({ requested: true, edition_tunnel: true }))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByRole('status')).toHaveTextContent('managed by this build')
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull()
    err.mockRestore()
  })

  it('hides the card with its notice once Remote Control is off', async () => {
    registerRemoteControlNotice({ id: 'test:notice', component: () => <p>edition notice</p> })
    get.mockResolvedValue(state({ requested: false, running: false, edition_tunnel: true }))
    renderWithProviders(<RemoteControlCard />)
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect(screen.queryByTestId('remote-control-card')).toBeNull()
    expect(screen.queryByText('edition notice')).toBeNull()
  })

  it('keeps the relay lines without the flag, a notice registered or not', async () => {
    registerRemoteControlNotice({ id: 'test:notice', component: () => <p>edition notice</p> })
    get.mockResolvedValue(state({ requested: true, running: true }))
    renderWithProviders(<RemoteControlCard />)
    await screen.findByTestId('remote-control-card')
    expect(screen.queryByText('edition notice')).toBeNull()
  })

  it('says on only while the relay is running, and what connects a waiting Crew otherwise', async () => {
    get.mockResolvedValue(state({ requested: true, running: false }))
    renderWithProviders(<RemoteControlCard />)
    // The card cannot see why a Crew waits: a personal Crew on by default waits for a
    // sign-in it rechecks on its own, and only some waits need a restart.
    const line = await screen.findByRole('status')
    expect(line).toHaveTextContent(
      'Remote Control is on but not connected. If you set it up since Kiro Crew last started, restart Kiro Crew.',
    )
    expect(line).toHaveTextContent(
      "If Remote Control uses this Crew’s Kiro sign-in, it needs a current company SSO sign-in. Sign in with your company SSO from Settings → Kiro account.",
    )
    expect(screen.queryByText(/Restart Kiro Crew to connect/)).toBeNull()
    expect(screen.queryByText(/Remote Control is on\./)).toBeNull()
    expect(screen.getByRole('button', { name: 'Turn off' })).toBeInTheDocument()
    // The card cannot tell a restart would help, so it offers none.
    expect(screen.queryByTestId('remote-control-restart-gateway')).toBeNull()
  })

  it('names the restart command and offers the restart when only a restart connects it', async () => {
    get.mockResolvedValue(state({ requested: true, running: false, restart_needed: true }))
    restartGateway.mockResolvedValue({ ok: true, status: 'restarting' })
    renderWithProviders(<RemoteControlCard />)
    const line = await screen.findByRole('status')
    expect(line).toHaveTextContent('Remote Control is on and connects after Kiro Crew restarts.')
    expect(line.querySelector('code')).toHaveTextContent(/^kirocrew restart$/)
    expect(screen.queryByText(/on but not connected/)).toBeNull()

    // The shared two-step restart: the first click only arms it.
    const restart = screen.getByTestId('remote-control-restart-gateway')
    fireEvent.click(restart)
    expect(restartGateway).not.toHaveBeenCalled()
    fireEvent.click(restart)
    await waitFor(() => expect(restartGateway).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(restart).toHaveTextContent(/Restarting/))
  })

  it('says the armed restart clears an unsaved crew form above the card', async () => {
    get.mockResolvedValue(state({ requested: true, running: false, restart_needed: true }))
    const store = createTestStore({
      instances: {
        warm: {}, activeId: null, mru: [], unread: {}, ready: {}, pendingPaneSlot: null, host: null,
        crewForms: { add: { ...EMPTY_INSTANCE_FORM, name: 'half-typed-crew' }, edit: null },
      },
    })
    renderWithProviders(<RemoteControlCard />, { store })
    const restart = await screen.findByTestId('remote-control-restart-gateway')
    fireEvent.click(restart)
    expect(restartGateway).not.toHaveBeenCalled()
    const noteId = restart.getAttribute('aria-describedby')
    expect(document.getElementById(noteId as string)).toHaveTextContent('Restarting clears your unsaved crew form.')
  })

  it('offers no restart over the relay, where Turn off is not offered either', async () => {
    get.mockResolvedValue(state({ requested: true, running: false, restart_needed: true, relayed: true }))
    ownerOk.mockResolvedValue(true)
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByTestId('remote-control-local-only')).toBeInTheDocument()
    expect(screen.getByText(/on but not connected/)).toBeInTheDocument()
    expect(screen.queryByTestId('remote-control-restart-gateway')).toBeNull()
    expect(screen.queryByText('kirocrew restart')).toBeNull()
  })

  it("says why config keeps the relay from starting, not the not-connected line", async () => {
    const problem = 'A stand-in reason: set tunnel.relay_lease_region.'
    get.mockResolvedValue(state({ requested: true, running: false, problem }))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByText(problem)).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(problem)
    expect(screen.queryByText(/Restart/)).toBeNull()
    expect(screen.queryByText(/on but not connected/)).toBeNull()
    expect(screen.queryByText(/Remote Control is on\./)).toBeNull()
  })

  it('shows why the relay stopped, and only the restart once a fixed setting waits for one', async () => {
    const stopReason = 'A stand-in stop reason: tunnel.relay_lease_token_type must be API_KEY.'
    get.mockResolvedValue(state({ requested: true, running: false, stop_reason: stopReason }))
    const { unmount } = renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByRole('alert')).toHaveTextContent(stopReason)
    expect(screen.getByText(/on but not connected/)).toBeInTheDocument()
    expect(screen.queryByTestId('remote-control-restart-gateway')).toBeNull()
    unmount()

    get.mockResolvedValue(state({ requested: true, running: false, stop_reason: stopReason, restart_needed: true }))
    renderWithProviders(<RemoteControlCard />)
    const restart = await screen.findByTestId('remote-control-restart-gateway')
    expect(screen.getByRole('status')).toHaveTextContent('Remote Control is on and connects after Kiro Crew restarts.')
    // A changed lease setting waits for the restart, so no reason sits in red beside the offer.
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByText(stopReason)).toBeNull()
    // One name for the restart: "Restart it below" points at "Restart now", not a gateway.
    expect(restart).toHaveTextContent('Restart now')
    expect(restart).not.toHaveTextContent(/Restart gateway/)
  })

  it('says it is connecting, not the not-connected line, while the relay connects on its own (Bug Bash row 51)', async () => {
    get.mockResolvedValue(state({ requested: true, running: false, connecting: true }))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Remote Control is on and connecting. No restart is needed.',
    )
    expect(screen.queryByText(/Restart Kiro Crew to connect/)).toBeNull()
    expect(screen.queryByText(/on but not connected/)).toBeNull()
  })

  it('gives a Crew that cannot host yet one plain line with Turn off, not "on" and three ifs', async () => {
    get.mockResolvedValue(state({ requested: true, running: false, cannot_host_yet: true }))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Remote Control is waiting for a company SSO sign-in that allows remote access (Settings → Kiro account). Until then, nothing can reach this Crew.',
    )
    expect(screen.queryByText(/Remote Control is on/)).toBeNull()
    expect(screen.queryByText(/restart Kiro Crew\. If/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Turn off' })).toBeInTheDocument()
  })

  it('shows a later read failure even while an earlier read is cached', async () => {
    get.mockResolvedValueOnce(state({ requested: true, running: true }))
    const { queryClient } = renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByText(/Remote Control is on/)).toBeInTheDocument()

    get.mockRejectedValue(new ApiError(502, 'bad gateway'))
    await queryClient.refetchQueries({ queryKey: ['remote-control'] })

    expect(await screen.findByText(/Couldn't read the Remote Control setting/)).toBeInTheDocument()
    // The cached card stays, with its one-click off, beside the error.
    expect(screen.getByRole('button', { name: 'Turn off' })).toBeInTheDocument()
  })

  it('shows a failing refetch with cached off data without claiming an off action was saved', async () => {
    vi.useFakeTimers()
    const cached = state({})
    get.mockResolvedValueOnce(cached)
    const { queryClient } = renderWithProviders(<RemoteControlCard />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(queryClient.getQueryState(['remote-control'])?.status).toBe('success')
    expect(queryClient.getQueryData(['remote-control'])).toEqual(cached)
    expect(screen.queryByTestId('remote-control-card')).toBeNull()

    const error = new ApiError(502, 'bad gateway')
    get.mockRejectedValue(error)
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['remote-control'] })
      await vi.advanceTimersByTimeAsync(0)
    })

    expect(queryClient.getQueryState(['remote-control'])?.error).toBe(error)
    expect(queryClient.getQueryData(['remote-control'])).toEqual(cached)
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't read the Remote Control setting")
    expect(screen.getByRole('alert')).toHaveTextContent('bad gateway')
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull()
  })

  it('keeps a non-owner refusal quiet on a refresh too', async () => {
    get.mockResolvedValueOnce(state({ requested: true, running: true }))
    const { queryClient } = renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByText(/Remote Control is on/)).toBeInTheDocument()
    get.mockRejectedValue(new ApiError(403, 'owner only'))
    await queryClient.refetchQueries({ queryKey: ['remote-control'] })
    expect(screen.queryByText(/Couldn't read the Remote Control setting/)).toBeNull()
  })

  it('turns it off in one click and says it stays off', async () => {
    get.mockResolvedValue(state({ requested: true, running: true }))
    put.mockResolvedValue(state({}))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByText(/Remote Control is on/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }))

    await waitFor(() => expect(put).toHaveBeenCalledWith())
    const done = await screen.findByRole('status')
    expect(done).toHaveTextContent('It stays off until you turn it back on.')
    expect(done).toHaveTextContent('kirocrew remote-control on')
    // The command is inline code, never translated text.
    expect(done.querySelector('code')).toHaveTextContent(/^kirocrew remote-control on$/)
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull()
  })

  it('keeps the off confirmation when a poll started before the off answers late', async () => {
    get.mockResolvedValue(state({ requested: true, running: true }))
    let answerPoll: (s: RemoteControlState) => void = () => {}
    put.mockResolvedValue(state({}))
    const { queryClient } = renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByText(/Remote Control is on/)).toBeInTheDocument()

    // A poll is in flight, holding the pre-off read.
    get.mockImplementationOnce(() => new Promise((resolve) => { answerPoll = resolve }))
    void queryClient.refetchQueries({ queryKey: ['remote-control'] })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))

    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }))
    await screen.findByText(/It stays off until you turn it back on/)
    await act(async () => {
      answerPoll(state({ requested: true, running: true }))
    })
    // The stale poll was cancelled, so the PUT's answer stays in the cache.
    expect(queryClient.getQueryData(['remote-control'])).toMatchObject({ requested: false })
    expect(screen.getByText(/It stays off until you turn it back on/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull()
  })

  it('says before the click that devices disconnect and turning it on needs the terminal', async () => {
    get.mockResolvedValue(state({ requested: true, running: true }))
    renderWithProviders(<RemoteControlCard />)
    const effect = await screen.findByTestId('remote-control-off-effect')
    expect(effect).toHaveTextContent(
      'Turning it off disconnects your other devices within a few seconds.',
    )
    expect(effect).toHaveTextContent('To turn it back on later, run')
    expect(effect).toHaveTextContent('in a terminal on the machine running Kiro Crew, then restart Kiro Crew.')
    expect(effect.querySelector('code')).toHaveTextContent(/^kirocrew remote-control on$/)
  })

  it('shows the relay endpoint id with a copy button only while connected', async () => {
    const id = '3wceq35zisecvpblib4jncx2g4v4sqxz'
    get.mockResolvedValue(state({ requested: true, running: true, endpoint_id: id }))
    const { queryClient, unmount } = renderWithProviders(<RemoteControlCard />)
    const row = await screen.findByTestId('remote-control-endpoint-id')
    expect(row).toHaveTextContent(`Endpoint ID ${id}`)
    fireEvent.click(within(row).getByRole('button', { name: 'Copy endpoint ID' }))
    await waitFor(() => expect(copyCode).toHaveBeenCalledWith(id))

    // A failed refresh keeps the cached status, but not its id to copy.
    get.mockRejectedValue(new ApiError(502, 'bad gateway'))
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['remote-control'] })
    })
    expect(await screen.findByRole('alert')).toHaveTextContent('bad gateway')
    expect(screen.queryByTestId('remote-control-endpoint-id')).toBeNull()
    unmount()

    // So does a refused refresh (an expired session), which shows no error notice.
    get.mockResolvedValue(state({ requested: true, running: true, endpoint_id: id }))
    const refused = renderWithProviders(<RemoteControlCard />)
    await screen.findByTestId('remote-control-endpoint-id')
    get.mockRejectedValue(new ApiError(403, 'owner only'))
    await act(async () => {
      await refused.queryClient.refetchQueries({ queryKey: ['remote-control'] })
    })
    await waitFor(() => expect(screen.queryByTestId('remote-control-endpoint-id')).toBeNull())
    refused.unmount()

    // A stale id on a card that is not connected stays hidden.
    get.mockResolvedValue(state({ requested: true, running: false, endpoint_id: id }))
    renderWithProviders(<RemoteControlCard />)
    await screen.findByTestId('remote-control-card')
    expect(screen.queryByTestId('remote-control-endpoint-id')).toBeNull()
    expect(screen.queryByText(id)).toBeNull()
  })

  it('offers a copy button for the turn-on command, before and after the click', async () => {
    get.mockResolvedValue(state({ requested: true, running: true }))
    put.mockResolvedValue(state({}))
    renderWithProviders(<RemoteControlCard />)
    const effect = await screen.findByTestId('remote-control-off-effect')
    fireEvent.click(within(effect).getByRole('button', { name: 'Copy command' }))
    await waitFor(() => expect(copyCode).toHaveBeenCalledWith('kirocrew remote-control on'))

    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }))
    const done = await screen.findByRole('status')
    expect(within(done).getByRole('button', { name: 'Copy command' })).toBeInTheDocument()
  })

  it('does not claim devices disconnect when the relay is not running', async () => {
    get.mockResolvedValue(state({ requested: true, running: false }))
    renderWithProviders(<RemoteControlCard />)
    const effect = await screen.findByTestId('remote-control-off-effect')
    expect(effect).not.toHaveTextContent('disconnects')
    expect(effect).toHaveTextContent('in a terminal on the machine running Kiro Crew, then restart Kiro Crew.')
  })

  it('shows a read failure instead of hiding the card', async () => {
    get.mockRejectedValue(new Error('gateway unreachable'))
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByText(/Couldn't read the Remote Control setting/)).toBeInTheDocument()
  })

  it('stays hidden for a non-owner, whom the route refuses by design', async () => {
    get.mockRejectedValue(new ApiError(403, 'owner only'))
    renderWithProviders(<RemoteControlCard />)
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect(screen.queryByText(/Couldn't read the Remote Control setting/)).toBeNull()
  })

  it('shows the error when turning it off fails', async () => {
    get.mockResolvedValue(state({ requested: true, running: true }))
    put.mockRejectedValue(new Error('gateway unreachable'))
    renderWithProviders(<RemoteControlCard />)
    fireEvent.click(await screen.findByRole('button', { name: 'Turn off' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('gateway unreachable')
  })

  it('shows a teammate the status about this Crew, with no Turn off and no terminal hint', async () => {
    get.mockResolvedValue(state({ requested: true, running: true }))
    ownerOk.mockResolvedValue(false)
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByTestId('remote-control-owner-only')).toHaveTextContent(
      "Only the Crew's owner can turn Remote Control off.",
    )
    expect(screen.getByText('Remote Control is on. People with access can reach this Crew through the Kiro relay.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull()
    expect(screen.queryByTestId('remote-control-off-effect')).toBeNull()
    expect(put).not.toHaveBeenCalled()
  })

  it('shows the owner the status read-only over the relay, with no Turn off', async () => {
    get.mockResolvedValue(state({ requested: true, running: true, relayed: true }))
    ownerOk.mockResolvedValue(true)
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByTestId('remote-control-local-only')).toHaveTextContent(
      "It can't be turned off through the relay.",
    )
    expect(screen.getByText(/Remote Control is on\./)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull()
    expect(screen.queryByTestId('remote-control-off-effect')).toBeNull()
    expect(put).not.toHaveBeenCalled()
  })

  it('keeps Turn off for the owner', async () => {
    get.mockResolvedValue(state({ requested: true, running: true }))
    ownerOk.mockResolvedValue(true)
    renderWithProviders(<RemoteControlCard />)
    expect(await screen.findByRole('button', { name: 'Turn off' })).toBeInTheDocument()
    expect(screen.queryByTestId('remote-control-owner-only')).toBeNull()
  })
})
