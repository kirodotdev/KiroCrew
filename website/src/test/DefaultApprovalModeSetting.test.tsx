/**
 * Settings ▸ Chat ▸ Sessions ▸ Default Approval Mode.
 *
 * Load-bearing assertions:
 *   (1) the row follows the shared approval-mode gate (`useCanSetApprovalModes`),
 *       the one the chat menu's links use: closed, no row;
 *   (2) a pick is saved as the new-chat default only (Normal as All chats off),
 *       and changes no open chat;
 *       A teammate's pick stays on the page: only their switch sends it;
 *   (3) turning on "Apply to open chats" sends the stored default through the
 *       All chats route with that value as `shown` and says how it went (not
 *       saved, changed elsewhere, refused); a new pick turns it back off;
 *   (5) modes the policy disables are not offered, except the stored one;
 *   (4) the info mark says new chats start on it and what the switch reaches.
 *
 * The touch path renders a native <select>, which jsdom can drive directly.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ApiError } from '../api/apiError'

vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

const server = vi.hoisted(() => ({ mode: 'off', hold: false }))
const gate = vi.hoisted(() => ({ open: true, teammate: false, failed: false, retry: vi.fn(), sessionKey: '' as string | undefined }))
vi.mock('../components/approvalModeGate', () => ({
  APPROVAL_SESSION_PARAM: 'session',
  useApprovalModeGate: (_remote?: boolean, opts?: { sessionKey?: string }) => {
    gate.sessionKey = opts?.sessionKey
    return { can: gate.open, teammate: gate.teammate, checkFailed: gate.failed, retry: gate.retry }
  },
}))
const mocks = vi.hoisted(() => ({
  updateDashboardConfig: vi.fn(),
  chatAllChatsMode: vi.fn(),
}))
vi.mock('../api/client', () => ({
  api: {
    // `hold`: the read never answers, as a refetch still in flight.
    dashboardConfig: () => server.hold ? new Promise(() => {}) : Promise.resolve({ default_approval_mode: server.mode }),
    updateDashboardConfig: mocks.updateDashboardConfig,
    chatAllChatsMode: mocks.chatAllChatsMode,
  },
}))

import { DefaultApprovalModeSetting } from '../pages/settings/DefaultApprovalModeSetting'

let lastQc: QueryClient
function renderSetting(disabled: string[] = [], yoloScope = 'off', client?: QueryClient, url = '/') {
  const qc = client ?? new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
  lastQc = qc
  const store = createTestStore({ dashboard: { status: { disabled_approval_modes: disabled, yolo_scope: yoloScope } } as never })
  return Object.assign(render(<Provider store={store}><MemoryRouter initialEntries={[url]}><QueryClientProvider client={qc}><DefaultApprovalModeSetting /></QueryClientProvider></MemoryRouter></Provider>), { store })
}

const applySwitch = () => screen.getByRole('switch', { name: 'Apply to open chats' })

async function select(): Promise<HTMLSelectElement> {
  const el = await screen.findByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement
  await waitFor(() => expect(el).not.toBeDisabled())
  return el
}

beforeEach(() => {
  server.mode = 'off'
  server.hold = false
  gate.open = true
  gate.teammate = false
  gate.failed = false
  gate.retry.mockReset()
  mocks.updateDashboardConfig.mockReset().mockImplementation((patch: { default_approval_mode: string }) => {
    server.mode = patch.default_approval_mode
    return Promise.resolve({})
  })
  mocks.chatAllChatsMode.mockReset().mockResolvedValue({ ok: true, mode: 'trust_reads', applied: 3 })
})

describe('DefaultApprovalModeSetting', () => {
  it('shows no mode while the first dashboard config read is pending', () => {
    server.mode = 'trust'
    server.hold = true
    renderSetting()
    const el = screen.getByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement
    expect(el).toBeDisabled()
    expect(el.selectedOptions[0].textContent).toBe('—')
  })

  it('shows Normal while All chats is off, and offers the four modes', async () => {
    renderSetting()
    const el = await select()
    expect(el.value).toBe('normal')
    expect(Array.from(el.options).filter(o => !o.hidden).map(o => o.textContent))
      .toEqual(['Normal', 'Reads', 'Approve for me', 'Trust'])
  })

  it('draws the row only while the shared approval-mode gate is open', async () => {
    gate.open = false
    const view = renderSetting()
    expect(screen.queryByRole('combobox', { name: 'Default Approval Mode' })).toBeNull()
    view.unmount()
    gate.open = true
    renderSetting()
    expect(await select()).toBeInTheDocument()
  })

  it('a pick saves the new-chat default only, and the row shows just the field and the switch', async () => {
    renderSetting()
    fireEvent.change(await select(), { target: { value: 'trust_reads' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'trust_reads' }))
    await waitFor(() => expect(lastQc.getQueryData<{ default_approval_mode: string }>(['dashboardConfig'])?.default_approval_mode).toBe('trust_reads'))
    expect(screen.getByRole('status')).toHaveTextContent(/^$/)
    expect(mocks.chatAllChatsMode).not.toHaveBeenCalled()
  })

  it("says so, with a retry, when a teammate's access check failed", async () => {
    gate.open = false
    gate.failed = true
    renderSetting()
    expect(screen.queryByRole('combobox', { name: 'Default Approval Mode' })).toBeNull()
    expect(screen.getByText("Couldn't check whether you can change approval modes here.")).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(gate.retry).toHaveBeenCalledTimes(1)
  })

  it("a teammate's pick stays on the page, and only their switch sends it as an All chats press", async () => {
    gate.teammate = true
    // The press writes the new-chat default, as the gateway's does.
    mocks.chatAllChatsMode.mockImplementation((mode: string) => {
      server.mode = mode
      return Promise.resolve({ ok: true, mode, applied: 2 })
    })
    renderSetting([], 'off', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    const el = await select()
    expect(gate.sessionKey).toBe('dashboard:1')
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    await act(async () => { fireEvent.change(el, { target: { value: 'trust_reads' } }) })
    // The pick alone sends nothing: no save (the gateway refuses it) and no press.
    expect(mocks.chatAllChatsMode).not.toHaveBeenCalled()
    expect(mocks.updateDashboardConfig).not.toHaveBeenCalled()
    expect(el.value).toBe('trust_reads')
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    expect(applySwitch()).not.toBeDisabled()
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('trust_reads', 'dashboard:1', 'off')
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    expect((await select()).value).toBe('trust_reads')
    expect(mocks.updateDashboardConfig).not.toHaveBeenCalled()
  })

  it("a teammate's unsent pick says Unsaved changes at the field, until it is sent or undone", async () => {
    gate.teammate = true
    mocks.chatAllChatsMode.mockImplementation((mode: string) => {
      server.mode = mode
      return Promise.resolve({ ok: true, mode, applied: 2 })
    })
    renderSetting([], 'off', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    const el = await select()
    expect(screen.queryByText('Unsaved changes')).toBeNull()
    await act(async () => { fireEvent.change(el, { target: { value: 'trust' } }) })
    const note = screen.getByText('Unsaved changes')
    expect(screen.getByRole('combobox', { name: 'Default Approval Mode' })).toHaveAttribute('aria-describedby', note.id)
    // Back on the stored default: nothing is unsent.
    await act(async () => { fireEvent.change(el, { target: { value: 'normal' } }) })
    expect(screen.queryByText('Unsaved changes')).toBeNull()
    expect(screen.getByRole('combobox', { name: 'Default Approval Mode' })).not.toHaveAttribute('aria-describedby')
    // Sent: the press succeeded, so the note goes.
    await act(async () => { fireEvent.change(el, { target: { value: 'trust' } }) })
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    expect(screen.queryByText('Unsaved changes')).toBeNull()
  })

  it("a teammate's pick gives way to the default another window stored, so a second press sends nothing unseen", async () => {
    gate.teammate = true
    server.mode = 'off'
    renderSetting([], 'off', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    const el = await select()
    await act(async () => { fireEvent.change(el, { target: { value: 'trust' } }) })
    // Another window stored Approve for me meanwhile: the press is refused as changed.
    mocks.chatAllChatsMode.mockRejectedValueOnce(new ApiError(409, 'changed', '{"code":"all_chats_changed","mode":"approve_for_me"}'))
    server.mode = 'approve_for_me'
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect((screen.getByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement).value).toBe('approve_for_me'))
    expect(screen.queryByText('Unsaved changes')).toBeNull()
    expect(screen.getByText('Another window changed the default. This page now shows it.')).toBeInTheDocument()
  })

  it("a teammate's switch sends the press again for an unchanged default", async () => {
    gate.teammate = true
    mocks.chatAllChatsMode.mockImplementation((mode: string) => Promise.resolve({ ok: true, mode, applied: 1 }))
    renderSetting([], 'off', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    await select()
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(mocks.chatAllChatsMode).toHaveBeenCalledTimes(2))
    expect(mocks.chatAllChatsMode).toHaveBeenLastCalledWith('normal', 'dashboard:1', 'off')
  })

  it("a teammate's switch is drawn once the picked mode is allowed, also over a blocked default", async () => {
    gate.teammate = true
    server.mode = 'trust'
    renderSetting(['trust'], 'off', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    const el = await select()
    await waitFor(() => expect(screen.getByTestId('default-approval-mode-changed')).toHaveTextContent('policy blocks Trust'))
    expect(screen.queryByRole('switch', { name: 'Apply to open chats' })).toBeNull()
    await act(async () => { fireEvent.change(el, { target: { value: 'trust_reads' } }) })
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('trust_reads', 'dashboard:1', 'trust')
  })

  it("a teammate's Normal press is sent back as normal, so the next press is not refused", async () => {
    gate.teammate = true
    server.hold = false
    mocks.chatAllChatsMode.mockImplementation((mode: string) => Promise.resolve({ ok: true, mode, applied: 1 }))
    renderSetting([], 'off', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    // The read after the first press never lands, so the next press reads the cache.
    await select()
    server.hold = true
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(mocks.chatAllChatsMode).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    await act(async () => { fireEvent.change(await select(), { target: { value: 'trust' } }) })
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(mocks.chatAllChatsMode).toHaveBeenLastCalledWith('trust', 'dashboard:1', 'normal'))
  })

  it("a teammate's field is locked while YOLO holds the whole gateway", async () => {
    gate.teammate = true
    renderSetting([], 'gateway', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    const el = await screen.findByRole('combobox', { name: 'Default Approval Mode' })
    await waitFor(() => expect(el).toBeDisabled())
  })

  it("the owner's pick still saves the default only, with no session named", async () => {
    renderSetting([], 'off', undefined, '/settings/chat/sessions?session=dashboard%3A1')
    fireEvent.change(await select(), { target: { value: 'trust_reads' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'trust_reads' }))
    expect(mocks.chatAllChatsMode).not.toHaveBeenCalled()
  })

  it('says the new default is in effect but unconfirmed when the disk did not confirm the save', async () => {
    mocks.updateDashboardConfig.mockImplementationOnce((patch: { default_approval_mode: string }) => {
      server.mode = patch.default_approval_mode
      return Promise.resolve({ ok: true, saved: false })
    })
    renderSetting()
    fireEvent.change(await select(), { target: { value: 'trust' } })
    const notice = 'The default changed, but a power loss may undo it.'
    expect(await screen.findByText(notice)).toBeInTheDocument()
    await waitFor(() => expect((screen.getByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement).value).toBe('trust'))
    // A refused save leaves Trust stored, so the notice stays.
    mocks.updateDashboardConfig.mockRejectedValueOnce(new ApiError(500, 'down', '{}'))
    fireEvent.change(await select(), { target: { value: 'normal' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledTimes(2))
    expect(await screen.findByText(notice)).toBeInTheDocument()
    // The next save the disk confirms clears it.
    fireEvent.change(await select(), { target: { value: 'trust_reads' } })
    await waitFor(() => expect(screen.queryByText(notice)).toBeNull())
  })

  it('drops the unconfirmed notice once another window stores a different default', async () => {
    mocks.updateDashboardConfig.mockImplementationOnce((patch: { default_approval_mode: string }) => {
      server.mode = patch.default_approval_mode
      return Promise.resolve({ ok: true, saved: false })
    })
    renderSetting()
    fireEvent.change(await select(), { target: { value: 'trust' } })
    const notice = 'The default changed, but a power loss may undo it.'
    expect(await screen.findByText(notice)).toBeInTheDocument()
    server.mode = 'off'
    act(() => { fireEvent.focus(window) })
    await waitFor(() => expect(screen.queryByText(notice)).toBeNull())
    // Trust stored again later is not the unconfirmed save: no notice comes back.
    server.mode = 'trust'
    act(() => { fireEvent.focus(window) })
    await waitFor(() => expect((screen.getByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement).value).toBe('trust'))
    expect(screen.queryByText(notice)).toBeNull()
  })

  it('drops the unconfirmed notice once "Apply to open chats" saves the default again', async () => {
    mocks.updateDashboardConfig.mockImplementationOnce((patch: { default_approval_mode: string }) => {
      server.mode = patch.default_approval_mode
      return Promise.resolve({ ok: true, saved: false })
    })
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'trust', applied: 2, saved: true })
    renderSetting()
    fireEvent.change(await select(), { target: { value: 'trust' } })
    const notice = 'The default changed, but a power loss may undo it.'
    expect(await screen.findByText(notice)).toBeInTheDocument()
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(screen.queryByText(notice)).toBeNull())
  })

  it('stores Normal as All chats off', async () => {
    server.mode = 'trust'
    renderSetting()
    const el = await select()
    await waitFor(() => expect(el.value).toBe('trust'))
    fireEvent.change(el, { target: { value: 'normal' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'off' }))
  })

  it('turning on "Apply to open chats" applies the stored default, with no pick first', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    // Off by default, and at rest the row says nothing: the (i) carries the reach.
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByRole('status')).toHaveTextContent(/^$/)
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledTimes(1)
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('trust', '', 'trust')
    // The switch shows the result: on, and no receipt line under it.
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    expect(screen.getByRole('status')).toHaveTextContent(/^$/)
    // Off applies nothing: open chats keep the mode they have.
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    expect(mocks.chatAllChatsMode).toHaveBeenCalledTimes(1)
  })

  it('shows the switch off again after a reload: it is not saved anywhere', async () => {
    server.mode = 'trust'
    const view = renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    view.unmount()
    renderSetting([], 'off', lastQc)
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    expect(mocks.updateDashboardConfig).not.toHaveBeenCalled()
  })

  it('has no tip of its own: the (i) on Default Approval Mode explains it', async () => {
    renderSetting()
    await select()
    const sw = applySwitch()
    act(() => { sw.focus() })
    fireEvent.mouseEnter(sw)
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(sw).not.toHaveAccessibleDescription()
  })

  it('picking another mode turns the switch back off, so it never overrides chats on its own', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    fireEvent.change(await select(), { target: { value: 'trust_reads' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'trust_reads' }))
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
    // The new mode reached new chats only: the route was not called again.
    expect(mocks.chatAllChatsMode).toHaveBeenCalledTimes(1)
  })

  it('stays off when the default comes back to the mode it applied, after another window changed it', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    // Another window applies Normal, then sets Trust again for new chats only.
    server.mode = 'off'
    await act(async () => { await lastQc.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(async () => expect((await select()).value).toBe('normal'))
    server.mode = 'trust'
    await act(async () => { await lastQc.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    // The open chats are on Normal now: the old result does not come back on.
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
  })

  it('sends the All chats mode it read as shown, and refreshes each chat\'s Approve for me read', async () => {
    renderSetting()
    await select()
    const spy = vi.spyOn(lastQc, 'invalidateQueries')
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('normal', '', 'off')
    expect(spy).toHaveBeenCalledWith({ queryKey: ['slot-selection-capabilities'] })
  })

  it('once Normal is on for all chats, sends normal as shown, not off', async () => {
    server.mode = 'normal'
    renderSetting()
    await select()
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('normal', '', 'normal')
  })

  it('turns the switch off when another window changes the default after it applied', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    server.mode = 'trust_reads'
    await act(async () => { await lastQc.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'false'))
  })

  it('reads the default again when the window regains focus, so another window\'s save shows', async () => {
    renderSetting()
    const el = await select()
    expect(el.value).toBe('normal')
    server.mode = 'trust_reads'
    act(() => { focusManager.setFocused(false); focusManager.setFocused(true) })
    await waitFor(() => expect(el.value).toBe('trust_reads'))
    focusManager.setFocused(undefined)
  })

  it('reads the default again when a visible window takes focus, so a side-by-side save shows', async () => {
    renderSetting()
    const el = await select()
    expect(el.value).toBe('normal')
    server.mode = 'trust'
    // Both windows stay visible: no visibilitychange, only the window's focus event.
    act(() => { fireEvent.focus(window) })
    await waitFor(() => expect(el.value).toBe('trust'))
  })

  it('reads the default again when the row opens, so a save made while it was closed shows', async () => {
    const view = renderSetting()
    expect((await select()).value).toBe('normal')
    view.unmount()
    server.mode = 'trust'
    renderSetting([], 'off', lastQc)
    await waitFor(async () => expect((await select()).value).toBe('trust'))
  })

  it('offers no press while YOLO holds the whole gateway, and says why', async () => {
    renderSetting([], 'gateway')
    await select()
    expect(applySwitch()).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByText(/YOLO is on for the whole gateway, so open chats stay on it\./)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open Settings' })).toHaveAttribute('href', '/settings/security/approval')
  })

  it('shows the YOLO line and its link when the route refuses for gateway YOLO before the status says so', async () => {
    server.mode = 'trust'
    mocks.chatAllChatsMode.mockRejectedValueOnce(new ApiError(409, 'yolo', JSON.stringify({ code: 'gateway_yolo_on', error: 'YOLO is on' })))
    const view = renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(applySwitch()) })
    const refused = await screen.findByTestId('default-approval-mode-yolo-refused')
    // An error for the press, not a muted status line.
    expect(refused.querySelector('[role="alert"]')).toHaveTextContent('YOLO is on for the whole gateway, so open chats stay on it.')
    expect(screen.getByRole('link', { name: 'Open Settings' })).toHaveAttribute('href', '/settings/security/approval')
    // YOLO went on and off between two frames: the next frame still says off, and
    // being newer than the refusal, it ends it.
    act(() => { view.store.dispatch({ type: 'dashboard/sseStatus', payload: { disabled_approval_modes: [], yolo_scope: 'off' } }) })
    expect(screen.queryByTestId('default-approval-mode-yolo-refused')).toBeNull()
    expect(screen.queryByText(/YOLO is on for the whole gateway/)).toBeNull()
  })

  it('offers no press before the first status frame says what the policy allows', async () => {
    server.mode = 'trust'
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
    const store = createTestStore({ dashboard: { status: null } as never })
    render(<Provider store={store}><MemoryRouter><QueryClientProvider client={qc}><DefaultApprovalModeSetting /></QueryClientProvider></MemoryRouter></Provider>)
    const button = await screen.findByRole('switch', { name: 'Apply to open chats' })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(button)
    expect(mocks.chatAllChatsMode).not.toHaveBeenCalled()
  })

  it('adds no line under the switch after applying Approve for me: the (i) says it', async () => {
    server.mode = 'approve_for_me'
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'approve_for_me', applied: 2 })
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('approve_for_me'))
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    expect(screen.queryByText("Chats that can't use Approve for me are on Normal.")).toBeNull()
    expect(screen.getByRole('status')).toHaveTextContent(/^$/)
  })

  it('says so when the disk did not keep it', async () => {
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'trust', applied: 1, saved: false })
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(applySwitch()) })
    // A partial error notice, not the muted receipt: the counted chats took it, the save did not.
    const notice = await screen.findByText('Applied to 1 open chat, but Kiro Crew could not save the default.')
    expect(screen.getByTestId('default-approval-mode-changed').querySelector('[role="status"].text-muted')).toHaveTextContent(/^$/)
    expect(notice).toBeInTheDocument()
    // A report only: no retry that could rerun the bulk apply or write a stale default.
    expect(screen.queryByRole('button', { name: /save/i })).toBeNull()
    expect(mocks.updateDashboardConfig).not.toHaveBeenCalled()
  })

  it('says so when another window changed the default since this page read it', async () => {
    mocks.chatAllChatsMode.mockRejectedValueOnce(new ApiError(409, 'changed', '{"code":"all_chats_changed","mode":"normal"}'))
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    // The refetch after the answer is still in flight: the row shows the answer's mode now.
    server.hold = true
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(await screen.findByText('Another window changed the default. This page now shows it.')).toBeInTheDocument()
    expect((screen.getByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement).value).toBe('normal')
    // A second press sends what the row now shows, not the stale Trust.
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'normal', applied: 1 })
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(mocks.chatAllChatsMode).toHaveBeenLastCalledWith('normal', '', 'normal')
  })

  it('shows the gateway\'s words when config.local.json holds the default', async () => {
    mocks.chatAllChatsMode.mockRejectedValueOnce(new ApiError(409, 'held', JSON.stringify({ code: 'all_chats_overlay_owned', error: 'dashboard.default_approval_mode is set in config.local.json, which overrides All chats. Change or remove it there.' })))
    renderSetting()
    await select()
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(await screen.findByText(/is set in config.local.json/)).toBeInTheDocument()
    expect(screen.queryByText('Could not change the open chats. Try again.')).toBeNull()
  })

  it('a failed second turn-on says so and puts the switch back off', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(applySwitch()) })
    await waitFor(() => expect(applySwitch()).toHaveAttribute('aria-checked', 'true'))
    mocks.chatAllChatsMode.mockRejectedValueOnce(new Error('down'))
    await act(async () => { fireEvent.click(applySwitch()) })
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(await screen.findByText('Could not change the open chats. Try again.')).toBeInTheDocument()
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
  })

  it('says so when the open chats could not be changed, and puts the switch back off', async () => {
    mocks.chatAllChatsMode.mockRejectedValueOnce(new Error('down'))
    renderSetting()
    await select()
    await act(async () => { fireEvent.click(applySwitch()) })
    expect(await screen.findByText('Could not change the open chats. Try again.')).toBeInTheDocument()
    expect(applySwitch()).toHaveAttribute('aria-checked', 'false')
  })

  it('offers no mode the policy disables; a stored one shows no value, the reason, and Normal stores off', async () => {
    server.mode = 'trust'
    renderSetting(['trust', 'trust_reads'])
    const el = await select()
    await waitFor(() => expect(screen.getByTestId('default-approval-mode-changed')).toHaveTextContent('policy blocks Trust'))
    // No value shown (no mode is picked), so picking Normal is a real change.
    expect(el.selectedOptions[0].textContent).toBe('—')
    expect(el.selectedOptions[0].hidden).toBe(true)
    const names = Array.from(el.options).filter(o => !o.hidden).map(o => o.textContent)
    expect(names).toEqual(['Normal', 'Approve for me'])
    // New chats start on Normal, and no press is offered for a mode the route refuses.
    expect(screen.getByTestId('default-approval-mode-changed')).toHaveTextContent("Your organization's policy blocks Trust, so new chats start on Normal.")
    expect(screen.queryByRole('switch', { name: 'Apply to open chats' })).toBeNull()
    // No button: picking Normal in the field stores it, as All chats off.
    expect(screen.queryByRole('button', { name: 'Start new chats on Normal' })).toBeNull()
    fireEvent.change(el, { target: { value: 'normal' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'off' }))
  })

  it('takes no pick before the first status frame says what the policy allows', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<Provider store={createTestStore()}><MemoryRouter><QueryClientProvider client={qc}><DefaultApprovalModeSetting /></QueryClientProvider></MemoryRouter></Provider>)
    const el = await screen.findByRole('combobox', { name: 'Default Approval Mode' })
    await waitFor(() => expect(qc.getQueryState(['dashboardConfig'])?.status).toBe('success'))
    expect(el).toBeDisabled()
  })

  it('the info mark says new chats start on it and what the switch reaches', async () => {
    renderSetting()
    await select()
    const mark = screen.getByRole('button', { name: /more info|info/i })
    act(() => { mark.focus() })
    expect(await screen.findByRole('tooltip')).toHaveTextContent("New chats start on this mode. Apply to open chats also changes everyone's open chats, even ones set by hand. Bot, app, scheduled and Slack chats keep their mode. Chats that can't use Approve for me use Normal.")
  })
})
