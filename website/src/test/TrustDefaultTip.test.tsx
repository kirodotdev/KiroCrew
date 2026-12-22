import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock('../api/client', () => ({
  api: {
    chatMode: vi.fn().mockResolvedValue({}),
    viewerOwnerOk: vi.fn().mockResolvedValue(true),
    viewerOwnerGateOk: vi.fn().mockResolvedValue(true),
    dashboardConfig: vi.fn().mockResolvedValue({ default_approval_mode: 'normal' }),
  },
}))

import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import ApprovalModePicker from '../components/ApprovalModePicker'
import {
  recordManualTrustPick, retireTrustDefaultTip, trustDefaultTipDue, TRUST_DEFAULT_TIP_AFTER,
} from '../components/trustDefaultTipRecord'
import { createTestStore } from './helpers'
import { setActiveSlot } from '../store/chatSlice'
import { sseSlots } from '../store/dashboardSlice'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'

const OWNER_KEY = [...sharedCrewKeys.viewer, 'owner-ok']
// Keys of the shape the gateway mints for an unnamed New chat.
const A = 'chat-1-1700000001', B = 'chat-2-1700000002', C = 'chat-3-1700000003', D = 'chat-4-1700000004'
const TITLE = 'Make Trust the default?'
const CHECK_FAILED = "Couldn't check whether to show a tip about making Trust the default."

function Where() {
  const loc = useLocation()
  return <span data-testid="where">{loc.pathname + loc.search}</span>
}

/** The picker for `slotKey`, with `focusedKey` as the page's focused chat. */
function renderPicker(slotKey: string, mode = 'normal', focusedKey: string | null = slotKey, sessions = false) {
  const store = createTestStore()
  store.dispatch(setActiveSlot(focusedKey))
  // The server's row flag: a teammate holds the controls only where it is true.
  if (sessions) store.dispatch(sseSlots([A, B, C, D].map(key => ({ key, teammate_session: true })) as never))
  const ui = (key: string, m: string) => (
    <Provider store={store}>
      <MemoryRouter>
        <ApprovalModePicker mode={m} slotKey={key} />
        <Where />
      </MemoryRouter>
    </Provider>
  )
  const view = render(ui(slotKey, mode))
  return {
    rerender: (key: string, m = 'normal') => { store.dispatch(setActiveSlot(key)); view.rerender(ui(key, m)) },
    focus: (key: string | null) => store.dispatch(setActiveSlot(key)),
  }
}

const pickTrust = () => {
  fireEvent.click(screen.getByLabelText(/^Approval mode: /))
  // The Trust row itself, not its All chats pill.
  fireEvent.click(screen.getAllByRole('menuitem').find(i => i.textContent === 'Trust') as HTMLElement)
}

/** Switch three different dashboard chats to Trust through the real picker. */
async function switchThreeChats(sessions = false) {
  const view = renderPicker(A, 'normal', A, sessions)
  for (const key of [A, B, C]) {
    view.rerender(key)
    pickTrust()
    await waitFor(() => expect(api.chatMode).toHaveBeenCalledWith('trust', key))
  }
  await waitFor(() => expect(trustDefaultTipDue()).toBe(true))
  return view
}

beforeEach(() => {
  localStorage.clear()
  queryClient.clear()
  vi.mocked(api.chatMode).mockReset().mockResolvedValue({})
  vi.mocked(api.viewerOwnerOk).mockReset().mockResolvedValue(true)
  vi.mocked(api.viewerOwnerGateOk).mockReset().mockResolvedValue(true)
  vi.mocked(api.dashboardConfig).mockReset().mockResolvedValue({ default_approval_mode: 'normal' } as never)
})
afterEach(() => {
  cleanup()
  queryClient.clear()
})

describe('trust default tip counting', () => {
  it('counts distinct dashboard chats and is due only at the threshold', () => {
    expect(TRUST_DEFAULT_TIP_AFTER).toBe(3)
    recordManualTrustPick(A)
    recordManualTrustPick(A)
    recordManualTrustPick('member-mate')
    recordManualTrustPick('slack:C1:123')
    recordManualTrustPick('reopened')
    recordManualTrustPick(B)
    expect(trustDefaultTipDue()).toBe(false)
    recordManualTrustPick(C)
    expect(trustDefaultTipDue()).toBe(true)
    retireTrustDefaultTip()
    expect(trustDefaultTipDue()).toBe(false)
  })

  it('a garbled record reads as empty', () => {
    localStorage.setItem('mc-trust-default-tip', '{not json')
    expect(trustDefaultTipDue()).toBe(false)
    recordManualTrustPick(A)
    expect(trustDefaultTipDue()).toBe(false)
  })
})

describe('trust default tip on the picker', () => {
  it('does not show after two chats', async () => {
    const { rerender } = renderPicker(A)
    for (const key of [A, B]) {
      rerender(key)
      pickTrust()
      await waitFor(() => expect(api.chatMode).toHaveBeenCalledWith('trust', key))
    }
    await waitFor(() => expect(queryClient.getQueryState(OWNER_KEY)?.status).toBe('success'))
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
  })

  it('shows to the owner after three chats and its button opens the mode menu with the All chats pill', async () => {
    await switchThreeChats()
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Open setting' }))
    expect(await screen.findByTestId('approval-mode-all-chats-trust')).toBeInTheDocument()
    expect(screen.getByTestId('where').textContent).toBe('/')
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
    expect(trustDefaultTipDue()).toBe(false)
    // It changed no setting: the only write was each chat's own mode.
    expect(vi.mocked(api.chatMode).mock.calls.every(([m]) => m === 'trust')).toBe(true)
  })

  it("Don't show again retires it for good", async () => {
    await switchThreeChats()
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: "Don't show again" }))
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
    cleanup()
    renderPicker(D)
    await waitFor(() => expect(queryClient.getQueryState(OWNER_KEY)?.status).toBe('success'))
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
  })

  it('a teammate sees it in a session, as the owner does', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    await switchThreeChats(true)
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
  })

  it("a teammate's failed access check says so with a retry", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerGateOk).mockRejectedValue(new Error('gateway unreachable'))
    await switchThreeChats(true)
    expect(await screen.findByText(CHECK_FAILED)).toBeInTheDocument()
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
    vi.mocked(api.viewerOwnerGateOk).mockResolvedValue(true)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
  })

  it('a teammate never sees it outside a session', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    await switchThreeChats()
    await waitFor(() => expect(queryClient.getQueryState(OWNER_KEY)?.status).toBe('success'))
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
    expect(api.dashboardConfig).not.toHaveBeenCalled()
  })

  it('a failed owner check says so with a retry, and never shows the tip itself', async () => {
    vi.mocked(api.viewerOwnerOk).mockRejectedValue(new Error('gateway unreachable'))
    await switchThreeChats()
    expect(await screen.findByText(CHECK_FAILED)).toBeInTheDocument()
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
    expect(screen.queryByText(CHECK_FAILED)).not.toBeInTheDocument()
  })

  it("the owner's Retry reloads the setting even when the access check also failed", async () => {
    vi.mocked(api.viewerOwnerGateOk).mockRejectedValue(new Error('gateway unreachable'))
    vi.mocked(api.dashboardConfig).mockRejectedValue(new Error('gateway unreachable'))
    await switchThreeChats(true)
    expect(await screen.findByText(CHECK_FAILED, {}, { timeout: 10_000 })).toBeInTheDocument()
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'normal' } as never)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
  })

  it('a failed setting read says so with a retry', async () => {
    vi.mocked(api.dashboardConfig).mockRejectedValue(new Error('gateway unreachable'))
    await switchThreeChats()
    expect(await screen.findByText(CHECK_FAILED, {}, { timeout: 10_000 })).toBeInTheDocument()
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'normal' } as never)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
  })

  it('an owner check that cannot answer shows nothing', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(null)
    await switchThreeChats()
    await waitFor(() => expect(queryClient.getQueryState(OWNER_KEY)?.status).toBe('success'))
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
  })

  it('shows only on the focused chat, so split view panes do not each open one', async () => {
    const view = await switchThreeChats()
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
    view.focus(D)
    await waitFor(() => expect(screen.queryByText(TITLE)).not.toBeInTheDocument())
    view.focus(C)
    expect(await screen.findByText(TITLE)).toBeInTheDocument()
  })

  it('does not show when new chats already start in Trust', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    await switchThreeChats()
    await waitFor(() => expect(api.dashboardConfig).toHaveBeenCalled())
    await waitFor(() => expect(queryClient.getQueryState(['dashboardConfig'])?.status).toBe('success'))
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument()
  })
})
