/**
 * Settings ▸ Chat ▸ Sessions ▸ Default Approval Mode.
 *
 * Load-bearing assertions:
 *   (1) the row follows the shared approval-mode gate (`useCanSetApprovalModes`),
 *       the one the chat menu's links use: closed, no row;
 *   (2) a pick is saved as the new-chat default only (Normal as All chats off),
 *       and changes no open chat;
 *   (3) "Use in open chats too" sends the stored default through the All chats
 *       route with that value as `shown`, says how it went (not saved, changed
 *       elsewhere, refused), and its tip says it reaches chats with their own pick;
 *   (5) modes the policy disables are not offered, except the stored one;
 *   (4) the info mark says the setting applies to new chats only.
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
const gate = vi.hoisted(() => ({ open: true }))
vi.mock('../components/approvalModeGate', () => ({ useCanSetApprovalModes: () => gate.open }))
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
function renderSetting(disabled: string[] = [], yoloScope = 'off', client?: QueryClient) {
  const qc = client ?? new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
  lastQc = qc
  const store = createTestStore({ dashboard: { status: { disabled_approval_modes: disabled, yolo_scope: yoloScope } } as never })
  return Object.assign(render(<Provider store={store}><MemoryRouter><QueryClientProvider client={qc}><DefaultApprovalModeSetting /></QueryClientProvider></MemoryRouter></Provider>), { store })
}

async function select(): Promise<HTMLSelectElement> {
  const el = await screen.findByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement
  await waitFor(() => expect(el).not.toBeDisabled())
  return el
}

beforeEach(() => {
  server.mode = 'off'
  server.hold = false
  gate.open = true
  mocks.updateDashboardConfig.mockReset().mockImplementation((patch: { default_approval_mode: string }) => {
    server.mode = patch.default_approval_mode
    return Promise.resolve({})
  })
  mocks.chatAllChatsMode.mockReset().mockResolvedValue({ ok: true, mode: 'trust_reads', applied: 3 })
})

describe('DefaultApprovalModeSetting', () => {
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

  it('a pick saves the new-chat default only and says open chats keep their mode', async () => {
    renderSetting()
    fireEvent.change(await select(), { target: { value: 'trust_reads' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'trust_reads' }))
    expect(await screen.findByTestId('default-approval-mode-changed')).toHaveTextContent('Your open chats keep their mode.')
    expect(mocks.chatAllChatsMode).not.toHaveBeenCalled()
  })

  it('stores Normal as All chats off', async () => {
    server.mode = 'trust'
    renderSetting()
    const el = await select()
    await waitFor(() => expect(el.value).toBe('trust'))
    fireEvent.change(el, { target: { value: 'normal' } })
    await waitFor(() => expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'off' }))
  })

  it('"Use in open chats too" sends the stored default as shown, with no pick first', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    // At rest the row says what the press reaches, in view for a touch press.
    expect(screen.getByRole('status')).toHaveTextContent('“Use in open chats too” changes your open chats, chats you set by hand included. A crewmate’s chat keeps its own mode.')
    const button = screen.getByTestId('default-approval-mode-use-open')
    expect(button).toHaveTextContent('Use in open chats too')
    await act(async () => { fireEvent.click(button) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('trust', '', 'trust')
    expect(await screen.findByTestId('default-approval-mode-changed')).toHaveTextContent('Done. Applied to 3 open chats.')
    // The button stays: another window may move the chats again.
    expect(screen.getByTestId('default-approval-mode-use-open')).toBeInTheDocument()
  })

  it('sends the All chats mode it read as shown, and refreshes each chat\'s Approve for me read', async () => {
    renderSetting()
    await select()
    const spy = vi.spyOn(lastQc, 'invalidateQueries')
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('normal', '', 'off')
    expect(spy).toHaveBeenCalledWith({ queryKey: ['slot-selection-capabilities'] })
  })

  it('once Normal is on for all chats, sends normal as shown, not off', async () => {
    server.mode = 'normal'
    renderSetting()
    await select()
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(mocks.chatAllChatsMode).toHaveBeenCalledWith('normal', '', 'normal')
  })

  it('offers the button again when another window changes the default after a press', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    await screen.findByText('Done. Applied to 3 open chats.')
    server.mode = 'trust_reads'
    await act(async () => { await lastQc.invalidateQueries({ queryKey: ['dashboardConfig'] }) })
    await waitFor(() => expect(screen.queryByText('Done. Applied to 3 open chats.')).toBeNull())
    expect(screen.getByTestId('default-approval-mode-use-open')).toBeInTheDocument()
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
    expect(screen.getByTestId('default-approval-mode-use-open')).toBeDisabled()
    expect(screen.getByText(/YOLO is on for the whole gateway, so open chats stay on it\./)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open Settings' })).toHaveAttribute('href', '/settings/security/approval')
  })

  it('shows the YOLO line and its link when the route refuses for gateway YOLO before the status says so', async () => {
    server.mode = 'trust'
    mocks.chatAllChatsMode.mockRejectedValueOnce(new ApiError(409, 'yolo', JSON.stringify({ code: 'gateway_yolo_on', error: 'YOLO is on' })))
    const view = renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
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
    const button = await screen.findByTestId('default-approval-mode-use-open')
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(mocks.chatAllChatsMode).not.toHaveBeenCalled()
  })

  it('says chats that cannot use Approve for me are on Normal, beside the count', async () => {
    server.mode = 'approve_for_me'
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'approve_for_me', applied: 2 })
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('approve_for_me'))
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(await screen.findByTestId('default-approval-mode-afm-note')).toHaveTextContent('Chats that cannot use Approve for me are on Normal.')
  })

  it('counts the chats the gateway applied the mode to, and says when it reached none', async () => {
    server.mode = 'trust'
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'trust', applied: 1 })
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(await screen.findByTestId('default-approval-mode-changed')).toHaveTextContent('Done. Applied to 1 open chat.')
    // A newer pick won every chat: the gateway skipped them all and says applied 0.
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'trust', applied: 0 })
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(await screen.findByText('Not applied to any open chat.')).toBeInTheDocument()
    expect(screen.queryByText(/^Done\./)).toBeNull()
  })

  it('says so when the disk did not keep it', async () => {
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'trust', applied: 1, saved: false })
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    // A partial error notice, not the muted receipt: the counted chats took it, the save did not.
    const notice = await screen.findByText('Applied to 1 open chat, but Kiro Crew could not save the default. Press “Use in open chats too” again.')
    expect(screen.getByTestId('default-approval-mode-changed').querySelector('[role="status"].text-muted')).toHaveTextContent(/^$/)
    expect(notice).toBeInTheDocument()
  })

  it('says so when another window changed the default since this page read it', async () => {
    mocks.chatAllChatsMode.mockRejectedValueOnce(new ApiError(409, 'changed', '{"code":"all_chats_changed","mode":"normal"}'))
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    // The refetch after the answer is still in flight: the row shows the answer's mode now.
    server.hold = true
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(await screen.findByText('Another window changed the default. This page now shows it.')).toBeInTheDocument()
    expect((screen.getByRole('combobox', { name: 'Default Approval Mode' }) as HTMLSelectElement).value).toBe('normal')
    // A second press sends what the row now shows, not the stale Trust.
    mocks.chatAllChatsMode.mockResolvedValueOnce({ ok: true, mode: 'normal', applied: 1 })
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(mocks.chatAllChatsMode).toHaveBeenLastCalledWith('normal', '', 'normal')
  })

  it('shows the gateway\'s words when config.local.json holds the default', async () => {
    mocks.chatAllChatsMode.mockRejectedValueOnce(new ApiError(409, 'held', JSON.stringify({ code: 'all_chats_overlay_owned', error: 'dashboard.default_approval_mode is set in config.local.json, which overrides All chats. Change or remove it there.' })))
    renderSetting()
    await select()
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(await screen.findByText(/is set in config.local.json/)).toBeInTheDocument()
    expect(screen.queryByText('Could not change the open chats. Try again.')).toBeNull()
  })

  it('says only new chats that can hold Approve for me start on it', async () => {
    renderSetting()
    fireEvent.change(await select(), { target: { value: 'approve_for_me' } })
    expect(await screen.findByText(/New chats that can use Approve for me start on it; the rest start on Normal/)).toBeInTheDocument()
  })

  it('a failed repeat press clears the earlier receipt', async () => {
    server.mode = 'trust'
    renderSetting()
    await waitFor(async () => expect((await select()).value).toBe('trust'))
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    await screen.findByText('Done. Applied to 3 open chats.')
    mocks.chatAllChatsMode.mockRejectedValueOnce(new Error('down'))
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(await screen.findByText('Could not change the open chats. Try again.')).toBeInTheDocument()
    expect(screen.queryByText('Done. Applied to 3 open chats.')).toBeNull()
  })

  it('says so when the open chats could not be changed, and keeps the button', async () => {
    mocks.chatAllChatsMode.mockRejectedValueOnce(new Error('down'))
    renderSetting()
    await select()
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-use-open')) })
    expect(await screen.findByText('Could not change the open chats. Try again.')).toBeInTheDocument()
    expect(screen.getByTestId('default-approval-mode-use-open')).toBeInTheDocument()
  })

  it('offers no mode the policy disables, and shows a stored one as Normal with the reason', async () => {
    server.mode = 'trust'
    renderSetting(['trust', 'trust_reads'])
    const el = await select()
    await waitFor(() => expect(screen.getByTestId('default-approval-mode-changed')).toHaveTextContent('policy blocks Trust'))
    expect(el.value).toBe('normal')
    const names = Array.from(el.options).filter(o => !o.hidden).map(o => o.textContent)
    expect(names).toEqual(['Normal', 'Approve for me'])
    // New chats start on Normal, and no press is offered for a mode the route refuses.
    expect(screen.getByTestId('default-approval-mode-changed')).toHaveTextContent("Your organization's policy blocks Trust, so new chats start on Normal.")
    expect(screen.queryByTestId('default-approval-mode-use-open')).toBeNull()
    // Picking Normal in the field changes nothing, so a press stores it.
    await act(async () => { fireEvent.click(screen.getByTestId('default-approval-mode-reset')) })
    expect(mocks.updateDashboardConfig).toHaveBeenCalledWith({ default_approval_mode: 'off' })
  })

  it('takes no pick before the first status frame says what the policy allows', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<Provider store={createTestStore()}><MemoryRouter><QueryClientProvider client={qc}><DefaultApprovalModeSetting /></QueryClientProvider></MemoryRouter></Provider>)
    const el = await screen.findByRole('combobox', { name: 'Default Approval Mode' })
    await waitFor(() => expect(qc.getQueryState(['dashboardConfig'])?.status).toBe('success'))
    expect(el).toBeDisabled()
  })

  it('the button\'s tip, on keyboard focus and on hover, says it reaches chats with their own pick', async () => {
    renderSetting()
    fireEvent.change(await select(), { target: { value: 'trust' } })
    await waitFor(() => expect(screen.getByTestId('default-approval-mode-changed')).toHaveTextContent('Your open chats keep their mode.'))
    const button = await screen.findByTestId('default-approval-mode-use-open')
    const tipText = 'Sets your open chats to Trust where they can use it, including chats with their own pick. New chats already use the default.'
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { button.focus() })
    expect(screen.getByRole('tooltip')).toHaveTextContent(tipText)
    expect(button).toHaveAccessibleDescription(tipText)
    act(() => { button.blur() })
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.pointerEnter(button, { pointerType: 'mouse' })
    fireEvent.mouseEnter(button)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(tipText)
    fireEvent.mouseLeave(button)
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull())
    expect(mocks.chatAllChatsMode).not.toHaveBeenCalled()
  })

  it('the info mark says it applies to new chats only', async () => {
    renderSetting()
    await select()
    const mark = screen.getByRole('button', { name: /more info|info/i })
    act(() => { mark.focus() })
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Applies to new chats only. Each chat can still change its own mode.')
  })
})
