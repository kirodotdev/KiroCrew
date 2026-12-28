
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
    chatYoloScope: vi.fn(),
    viewerOwnerOk: vi.fn(),
  },
}))

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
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
  uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0, yolo: false, yolo_scope: 'off', yolo_duration: '30m', ...extra,
}) as StatusData
const gatewayOnStatus = () => httpStatus({ yolo: true, yolo_scope: 'gateway', yolo_expires_at: '2026-12-10T12:30:00Z' })
const chatOnStatus = () => httpStatus({ yolo_scope: 'chat' })

const CONFIRM_TITLE = 'Turn on YOLO?'

/** Open the confirmation and type the word YOLO, so Enable takes the press. */
async function openAndType(word = 'YOLO') {
  fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
  fireEvent.change(screen.getByTestId('yolo-type-confirm'), { target: { value: word } })
}

function renderCard(status: StatusData) {
  const store = createTestStore()
  store.dispatch(sseStatus(status))
  renderWithProviders(<SecurityPanel />, { route: '/?section=approval', store })
  return store
}

/** Settings > Security's YOLO card: off by default, Turn on asks the YOLO
 *  confirmation with the scope radio preselected on Per chat, and every change
 *  goes through `POST /api/chat/yolo-scope`, never the chat picker's request. */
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
    mocked(api.chatYoloScope).mockResolvedValue({ ok: true, scope: 'chat' })
    mocked(api.status).mockResolvedValue(chatOnStatus())
  })

  it('Turn on shows the confirmation with the duration and Per chat preselected, and Enable turns YOLO on per chat once', async () => {
    const store = renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))

    expect(screen.getByText(CONFIRM_TITLE)).toBeTruthy()
    expect(screen.getByText('Turns itself off after 30 minutes, then asks again.')).toBeTruthy()
    expect(screen.queryByRole('checkbox', { name: "Don't show again" })).toBeNull()
    // Enable takes only the exact word YOLO.
    expect(screen.getByRole('button', { name: 'Enable' })).toBeDisabled()
    fireEvent.change(screen.getByTestId('yolo-type-confirm'), { target: { value: 'yolo' } })
    expect(screen.getByRole('button', { name: 'Enable' })).toBeDisabled()
    fireEvent.change(screen.getByTestId('yolo-type-confirm'), { target: { value: 'YOLO' } })
    expect(screen.getByTestId('yolo-scope-chat')).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('yolo-scope-gateway')).toHaveAttribute('aria-checked', 'false')
    expect(api.chatYoloScope).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    await screen.findByRole('button', { name: 'Turn off' })
    expect(mocked(api.chatYoloScope).mock.calls).toEqual([['chat']])
    expect(api.chatMode).not.toHaveBeenCalled()
    expect(store.getState().dashboard.status?.yolo_scope).toBe('chat')
    expect(screen.getByText('Every chat keeps its own Normal, Reads or Trust.')).toBeTruthy()
    expect(screen.getByText('Per chat, each chat has its own timer.')).toBeTruthy()
  })

  it('picking Whole gateway in the confirmation turns YOLO on for the whole gateway', async () => {
    mocked(api.status).mockResolvedValue(gatewayOnStatus())
    renderCard(httpStatus())

    await openAndType()
    fireEvent.click(screen.getByTestId('yolo-scope-gateway'))
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    await screen.findByRole('button', { name: 'Turn off' })
    expect(mocked(api.chatYoloScope).mock.calls).toEqual([['gateway']])
    expect(screen.getByTestId('yolo-scope-gateway')).toHaveAttribute('aria-checked', 'true')
  })

  it('while on, moving Per chat to Whole gateway asks the typed confirmation first', async () => {
    mocked(api.status).mockResolvedValue(gatewayOnStatus())
    renderCard(chatOnStatus())

    fireEvent.click(await screen.findByTestId('yolo-scope-gateway'))
    // Widening: nothing is sent until YOLO is typed again.
    expect(api.chatYoloScope).not.toHaveBeenCalled()
    const input = await screen.findByTestId('yolo-type-confirm')
    expect(screen.getByRole('button', { name: 'Enable' })).toBeDisabled()
    fireEvent.change(input, { target: { value: 'YOLO' } })
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    await waitFor(() => expect(mocked(api.chatYoloScope).mock.calls).toEqual([['gateway']]))
  })

  it('while on, moving Whole gateway to Per chat needs no confirmation', async () => {
    mocked(api.status).mockResolvedValue(chatOnStatus())
    renderCard(gatewayOnStatus())

    fireEvent.click(await screen.findByTestId('yolo-scope-chat'))

    await waitFor(() => expect(mocked(api.chatYoloScope).mock.calls).toEqual([['chat']]))
    expect(screen.queryByTestId('yolo-type-confirm')).toBeNull()
  })

  it('the card and its confirmation say plainly what still stops a command in YOLO, in the danger color', async () => {
    renderCard(httpStatus())
    const note = /rules marked “Asks even in YOLO” that you turned on, and the hard floors/

    const onCard = await screen.findAllByText(note)
    expect(onCard).toHaveLength(1)
    expect(onCard[0].className).toContain('text-danger')
    expect(screen.getAllByText('YOLO approves with no card, including most deny rules you turned on.')).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: 'Turn on' }))

    const inConfirm = screen.getAllByText(note)
    expect(inConfirm).toHaveLength(1)
    expect(inConfirm[0].className).toContain('text-danger')
  })

  it('the confirmation asks for YOLO every time, even after it was confirmed before', async () => {
    localStorage.setItem('mc-yolo-ack', '1')
    renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))

    expect(screen.getByText(CONFIRM_TITLE)).toBeTruthy()
    expect(api.chatYoloScope).not.toHaveBeenCalled()
  })

  it('Cancel closes the confirmation and posts nothing', async () => {
    renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(screen.queryByText(CONFIRM_TITLE)).toBeNull()
    expect(api.chatYoloScope).not.toHaveBeenCalled()
  })

  it('a policy that forbids YOLO disables Turn on, shows the lock wording and posts nothing', async () => {
    renderCard(httpStatus({ disabled_approval_modes: ['yolo'] }))

    const button = await screen.findByRole('button', { name: 'Turn on' }) as HTMLButtonElement
    expect(button.disabled).toBe(true)
    expect(screen.getAllByText("Disabled by your organization's policy").length).toBeGreaterThan(0)
    fireEvent.click(button)

    expect(screen.queryByText(CONFIRM_TITLE)).toBeNull()
    expect(api.chatYoloScope).not.toHaveBeenCalled()
  })

  it("a 403 mode_disabled_by_policy answer shows the picker's policy wording", async () => {
    mocked(api.chatYoloScope).mockRejectedValue(new ApiError(403, 'forbidden', JSON.stringify({ code: 'mode_disabled_by_policy' })))
    renderCard(httpStatus())

    await openAndType()
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    expect(await screen.findByText("Disabled by your organization's security policy")).toBeTruthy()
    expect(api.status).not.toHaveBeenCalled()
  })

  it('any other Turn on failure says auto-approve could not be turned on', async () => {
    mocked(api.chatYoloScope).mockRejectedValue(new ApiError(503, 'unavailable', '{}'))
    renderCard(httpStatus())

    await openAndType()
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }))

    expect(await screen.findByText('Could not turn on auto-approve.')).toBeTruthy()
  })

  it('a keyboard press on Enable keeps focus there while the request runs and after it is refused', async () => {
    let refuse: (e: Error) => void = () => {}
    mocked(api.chatYoloScope).mockImplementation(() => new Promise((_resolve, reject) => { refuse = reject }))
    renderCard(httpStatus())

    await openAndType()
    const enable = screen.getByRole('button', { name: 'Enable' })
    enable.focus()
    fireEvent.click(enable)

    // While the request runs Enable stays in the tab order, busy rather than
    // native-disabled, and refuses a second press.
    await waitFor(() => expect(api.chatYoloScope).toHaveBeenCalledTimes(1))
    expect(enable).toHaveAttribute('aria-busy', 'true')
    expect(enable).not.toBeDisabled()
    expect(enable).toHaveFocus()
    fireEvent.click(enable)
    expect(api.chatYoloScope).toHaveBeenCalledTimes(1)

    await act(async () => { refuse(new ApiError(503, 'unavailable', '{}')) })
    expect(await screen.findByText('Could not turn on auto-approve.')).toBeTruthy()
    await waitFor(() => expect(enable).not.toHaveAttribute('aria-busy'))
    expect(enable).toHaveFocus()
  })

  it('with YOLO on for the whole gateway the card shows Turn off and the line, and Turn off posts scope off once', async () => {
    mocked(api.status).mockResolvedValue(httpStatus())
    const store = renderCard(gatewayOnStatus())

    expect(await screen.findByText(/Auto-approve is on until/)).toBeTruthy()
    expect(screen.getByText('Every chat keeps its own Normal, Reads or Trust.')).toBeTruthy()
    expect(screen.queryByText('Per chat, each chat has its own timer.')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }))

    await screen.findByRole('button', { name: 'Turn on' })
    expect(mocked(api.chatYoloScope).mock.calls).toEqual([['off']])
    expect(api.chatMode).not.toHaveBeenCalled()
    expect(screen.queryByText(/Auto-approve is on until/)).toBeNull()
    expect(store.getState().dashboard.status?.yolo_scope).toBe('off')
  })

  it('a grant with no timed expiry makes no claim about what ends it', async () => {
    // `yolo_until_shutdown` covers grants that do and do not survive a restart,
    // so the line claims neither.
    renderCard(httpStatus({ yolo: true, yolo_scope: 'gateway', yolo_until_shutdown: true }))

    expect(await screen.findByText('Auto-approve is on, with no timed expiry.')).toBeTruthy()
    expect(screen.queryByText(/until Kiro Crew restarts/)).toBeNull()
  })

  it('a failed Turn off says auto-approve could not be turned off and keeps the button', async () => {
    mocked(api.chatYoloScope).mockRejectedValue(new Error('down'))
    renderCard(gatewayOnStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn off' }))

    expect(await screen.findByText('Could not turn off auto-approve.')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Turn off' })).toBeTruthy()
  })

  it('YOLO turned on elsewhere closes an open confirmation, so it does not show again once YOLO ends', async () => {
    const store = renderCard(httpStatus())

    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    expect(screen.getByText(CONFIRM_TITLE)).toBeTruthy()

    act(() => { store.dispatch(sseStatus(chatOnStatus())) })
    await screen.findByRole('button', { name: 'Turn off' })
    act(() => { store.dispatch(sseStatus(httpStatus())) })

    await screen.findByRole('button', { name: 'Turn on' })
    expect(screen.queryByText(CONFIRM_TITLE)).toBeNull()
    expect(api.chatYoloScope).not.toHaveBeenCalled()
  })
})
