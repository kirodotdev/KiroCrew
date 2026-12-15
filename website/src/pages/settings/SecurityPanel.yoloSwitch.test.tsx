vi.mock('../../api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    deniedCommands: vi.fn(),
    governancePolicy: vi.fn(),
    securityPosture: vi.fn(),
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    tailnetStatus: vi.fn(),
    status: vi.fn(),
    chatMode: vi.fn(),
    chatYoloOff: vi.fn(),
    viewerOwnerOk: vi.fn(),
    yoloAck: vi.fn(),
    setYoloAck: vi.fn(),
  },
}))

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from '../../test/helpers'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { queryClient } from '../../api/queryClient'
import { sseStatus } from '../../store/dashboardSlice'
import type { StatusData } from '../../types'
import { SecurityPanel } from './SecurityPanel'

const mocked = (fn: unknown) => fn as ReturnType<typeof vi.fn>

/** A status reply shaped like the HTTP `/api/status` answer. */
const httpStatus = (extra: Partial<StatusData> = {}) => ({
  uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0, yolo: false, yolo_duration: '30m', ...extra,
}) as StatusData
const yoloOnStatus = () => httpStatus({ yolo: true, yolo_expires_at: '2026-12-10T12:30:00Z' })

function renderCard(status: StatusData) {
  const store = createTestStore()
  store.dispatch(sseStatus(status))
  renderWithProviders(<SecurityPanel />, { route: '/?section=approval', store })
  return store
}

/** Settings > Security's YOLO card turns auto-approve on through the chat
 *  picker's own request and confirmation, and off through `POST
 *  /api/chat/yolo-off`, which leaves every chat's mode. */
describe('YoloDurationCard Turn on / Turn off', () => {
  beforeEach(() => {
    localStorage.clear()
    queryClient.clear()
    vi.clearAllMocks()
    mocked(api.deniedCommands).mockResolvedValue({
      builtins: [], user_added: [], disable_all: false, effective_count: 0, governance_locked: false,
    })
    mocked(api.governancePolicy).mockRejectedValue(new Error('no policy'))
    mocked(api.securityPosture).mockRejectedValue(new Error('no posture'))
    mocked(api.tailnetStatus).mockRejectedValue(new Error('no tailnet'))
    mocked(api.kirocrewConfig).mockResolvedValue({ agent: { yolo_duration: '30m' } })
    mocked(api.patchConfig).mockResolvedValue({})
    mocked(api.viewerOwnerOk).mockResolvedValue(true)
    mocked(api.yoloAck).mockResolvedValue({ acknowledged: false })
    mocked(api.setYoloAck).mockResolvedValue({ acknowledged: true })
    mocked(api.chatMode).mockResolvedValue({ ok: true, mode: 'yolo' })
    mocked(api.chatYoloOff).mockResolvedValue({ ok: true })
    mocked(api.status).mockResolvedValue(yoloOnStatus())
  })

  it('Turn on shows the picker confirmation with the gateway duration, and Enable turns YOLO on once', async () => {
    const store = renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))

    expect(screen.getByText('YOLO mode is an app-wide setting')).toBeTruthy()
    expect(screen.getByText('All tools will get auto-approved across all sessions.')).toBeTruthy()
    expect(screen.getByText('Turns itself off after 30 minutes, then asks again.')).toBeTruthy()
    expect(screen.getByRole('checkbox', { name: "Don't show again" })).toBeTruthy()
    expect(screen.queryByText('Configure duration')).toBeNull()
    expect(api.chatMode).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    await screen.findByRole('button', { name: 'Turn off' })
    expect(mocked(api.chatMode).mock.calls).toEqual([['yolo', undefined]])
    expect(api.chatYoloOff).not.toHaveBeenCalled()
    expect(api.setYoloAck).not.toHaveBeenCalled()
    expect(localStorage.getItem('mc-yolo-ack')).toBeNull()
    expect(store.getState().dashboard.status?.yolo).toBe(true)
    expect(screen.getByText('Every chat keeps its own Normal, Reads or Trust.')).toBeTruthy()
  })

  it('the card and its confirmation say, once and in the danger color, that YOLO also passes unlocked deny rules', async () => {
    renderCard(httpStatus())
    const note = /YOLO also passes your unlocked deny rules/

    const onCard = await screen.findAllByText(note)
    expect(onCard).toHaveLength(1)
    expect(onCard[0].className).toContain('text-danger')

    fireEvent.click(screen.getByRole('button', { name: 'Turn on' }))

    const inConfirm = screen.getAllByText(note)
    expect(inConfirm).toHaveLength(1)
    expect(inConfirm[0].className).toContain('text-danger')
  })

  it('Cancel closes the confirmation and posts nothing', async () => {
    renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(screen.queryByText('YOLO mode is an app-wide setting')).toBeNull()
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it("Enable with Don't show again ticked records the acknowledgement as the picker does", async () => {
    renderCard(httpStatus())
    await waitFor(() => expect(api.yoloAck).toHaveBeenCalled())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    fireEvent.click(screen.getByRole('checkbox', { name: "Don't show again" }))
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    await waitFor(() => expect(api.setYoloAck).toHaveBeenCalledWith(true))
    expect(localStorage.getItem('mc-yolo-ack')).toBe('1')
    expect(mocked(api.chatMode).mock.calls).toEqual([['yolo', undefined]])
  })

  it('with mc-yolo-ack stored the press turns YOLO on with no confirmation', async () => {
    localStorage.setItem('mc-yolo-ack', '1')
    renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))

    expect(screen.queryByText('YOLO mode is an app-wide setting')).toBeNull()
    await screen.findByRole('button', { name: 'Turn off' })
    expect(mocked(api.chatMode).mock.calls).toEqual([['yolo', undefined]])
  })

  it('the gateway acknowledgement skips the confirmation for the machine owner', async () => {
    mocked(api.yoloAck).mockResolvedValue({ acknowledged: true })
    renderCard(httpStatus())
    await waitFor(() => expect(queryClient.getQueryData(['chat-yolo-ack'])).toEqual({ acknowledged: true }))

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))

    expect(screen.queryByText('YOLO mode is an app-wide setting')).toBeNull()
    await waitFor(() => expect(mocked(api.chatMode).mock.calls).toEqual([['yolo', undefined]]))
  })

  it('a policy that forbids YOLO disables Turn on, shows the lock wording and posts nothing', async () => {
    localStorage.setItem('mc-yolo-ack', '1')
    renderCard(httpStatus({ disabled_approval_modes: ['yolo'] }))

    const button = await screen.findByRole('button', { name: 'Turn on' }) as HTMLButtonElement
    expect(button.disabled).toBe(true)
    expect(screen.getAllByText("Disabled by your organization's policy").length).toBeGreaterThan(0)
    fireEvent.click(button)

    expect(screen.queryByText('YOLO mode is an app-wide setting')).toBeNull()
    expect(api.chatMode).not.toHaveBeenCalled()
    expect(api.chatYoloOff).not.toHaveBeenCalled()
  })

  it("a 403 mode_disabled_by_policy answer shows the picker's policy wording", async () => {
    localStorage.setItem('mc-yolo-ack', '1')
    mocked(api.chatMode).mockRejectedValue(new ApiError(403, 'forbidden', JSON.stringify({ code: 'mode_disabled_by_policy' })))
    renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))

    expect(await screen.findByText("Disabled by your organization's security policy")).toBeTruthy()
    expect(api.status).not.toHaveBeenCalled()
  })

  it('any other Turn on failure says auto-approve could not be turned on', async () => {
    localStorage.setItem('mc-yolo-ack', '1')
    mocked(api.chatMode).mockRejectedValue(new ApiError(503, 'unavailable', '{}'))
    renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))

    expect(await screen.findByText('Could not turn on auto-approve.')).toBeTruthy()
  })

  it('a keyboard press on Enable keeps focus there while the request runs and after it is refused', async () => {
    let refuse: (e: Error) => void = () => {}
    mocked(api.chatMode).mockImplementation(() => new Promise((_resolve, reject) => { refuse = reject }))
    renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    const enable = screen.getByRole('button', { name: 'Enable' })
    enable.focus()
    fireEvent.click(enable)

    // While the request runs Enable stays in the tab order, busy rather than
    // native-disabled, and refuses a second press.
    await waitFor(() => expect(api.chatMode).toHaveBeenCalledTimes(1))
    expect(enable).toHaveAttribute('aria-busy', 'true')
    expect(enable).not.toBeDisabled()
    expect(enable).toHaveFocus()
    fireEvent.click(enable)
    expect(api.chatMode).toHaveBeenCalledTimes(1)

    await act(async () => { refuse(new ApiError(503, 'unavailable', '{}')) })
    expect(await screen.findByText('Could not turn on auto-approve.')).toBeTruthy()
    await waitFor(() => expect(enable).not.toHaveAttribute('aria-busy'))
    expect(enable).toHaveFocus()
  })

  it('with YOLO on the card shows Turn off and the line, and Turn off ends it once with no chatMode call', async () => {
    mocked(api.status).mockResolvedValue(httpStatus())
    const store = renderCard(yoloOnStatus())

    expect(await screen.findByText(/Auto-approve is on until/)).toBeTruthy()
    expect(screen.getByText('Every chat keeps its own Normal, Reads or Trust.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }))

    await screen.findByRole('button', { name: 'Turn on' })
    expect(api.chatYoloOff).toHaveBeenCalledTimes(1)
    expect(api.chatMode).not.toHaveBeenCalled()
    expect(screen.queryByText(/Auto-approve is on until/)).toBeNull()
    expect(store.getState().dashboard.status?.yolo).toBe(false)
  })

  it('a failed Turn off says auto-approve could not be turned off and keeps the button', async () => {
    mocked(api.chatYoloOff).mockRejectedValue(new Error('down'))
    renderCard(yoloOnStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn off' }))

    expect(await screen.findByText('Could not turn off auto-approve.')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Turn off' })).toBeTruthy()
  })

  it('YOLO turned on elsewhere closes an open confirmation, so it does not show again once YOLO ends', async () => {
    const store = renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    expect(screen.getByText('YOLO mode is an app-wide setting')).toBeTruthy()

    act(() => { store.dispatch(sseStatus(yoloOnStatus())) })
    await screen.findByRole('button', { name: 'Turn off' })
    act(() => { store.dispatch(sseStatus(httpStatus())) })

    await screen.findByRole('button', { name: 'Turn on' })
    expect(screen.queryByText('YOLO mode is an app-wide setting')).toBeNull()
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it("a failed save of Don't show again offers the agent hand-off", async () => {
    mocked(api.setYoloAck).mockRejectedValue(new Error('down'))
    renderCard(httpStatus())
    await waitFor(() => expect(api.yoloAck).toHaveBeenCalled())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    fireEvent.click(screen.getByRole('checkbox', { name: "Don't show again" }))
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    const notice = (await screen.findByText(/was saved only in this browser/)).closest('[role="status"]') as HTMLElement
    expect(within(notice).getByText('Ask the agent')).toBeTruthy()
  })
})
