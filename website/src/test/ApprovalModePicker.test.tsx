import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock('../api/client', () => ({
  api: {
    chatMode: vi.fn().mockResolvedValue({}),
    dashboardConfig: vi.fn().mockResolvedValue({}),
    viewerOwnerOk: vi.fn().mockResolvedValue(null),
    viewerTeammateAdmitted: vi.fn().mockResolvedValue(false),
  },
}))

import { act, render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import ApprovalModePicker from '../components/ApprovalModePicker'
import { createTestStore } from './helpers'
import { api } from '../api/client'
import { isTrustRootTarget } from '../guide/findTargetPolicy'
import { queryClient } from '../api/queryClient'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { slotApprovalMode } from '../utils/slotApprovalMode'

// A teammate's access check: each test that fails it sets its own answer.
beforeEach(() => {
  vi.mocked(api.viewerTeammateAdmitted).mockResolvedValue(false)
})

function renderPicker(mode = 'normal', compact = false) {
  const store = createTestStore()
  // MemoryRouter: the picker links to the duration setting via useNavigate.
  render(
    <Provider store={store}>
      <MemoryRouter>
        <ApprovalModePicker mode={mode} slotKey="dashboard:1" compact={compact} />
      </MemoryRouter>
    </Provider>,
  )
  return store
}

/** The mode rows: the menu's other items are its links and notices. */
function modeRows(): HTMLElement[] {
  return screen.getAllByRole('menuitem').filter(i => i.dataset.testid?.startsWith('approval-mode-row-'))
}

/** A row's name, without the short line under it. */
const rowName = (row: HTMLElement) => row.querySelector('.font-medium')?.textContent ?? ''

// Every case starts from the mock defaults above, empty storage and an empty
// cache, so no case passes only because of the order the cases ran in.
beforeEach(() => {
  localStorage.clear()
  queryClient.clear()
  vi.mocked(api.chatMode).mockReset().mockResolvedValue({})
  vi.mocked(api.dashboardConfig).mockReset().mockResolvedValue({})
  vi.mocked(api.viewerOwnerOk).mockReset().mockResolvedValue(null)
})

describe('ApprovalModePicker', () => {
  it('renders trigger with current mode label', () => {
    renderPicker('trust')
    expect(screen.getByText('Trust')).toBeInTheDocument()
    expect(screen.queryByText('Turn on YOLO?')).not.toBeInTheDocument()
  })

  it('marks its trigger as the agent\'s own ceiling, so no guide resolves or points at it', () => {
    window.history.replaceState(null, '', '/chat')
    renderPicker('normal')
    expect(isTrustRootTarget(screen.getByLabelText('Approval mode: Normal'), 'Approval mode')).toBe(true)
  })

  it('compact trigger hides the label but keeps the aria-label', () => {
    renderPicker('normal', true)
    const trigger = screen.getByLabelText('Approval mode: Normal')
    expect(trigger.textContent).not.toContain('Normal')
  })

  it('opens with Normal, Reads and Trust, and no YOLO row', () => {
    renderPicker('trust_reads')
    fireEvent.click(screen.getByLabelText('Approval mode: Reads'))
    expect(modeRows().map(rowName)).toEqual(['Normal', 'Reads', 'Trust'])
  })

  it('shows each mode as icon, name and one short line, with no info mark', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const [normal, reads, trust] = modeRows()
    expect(normal).toHaveTextContent('NormalAsks before making changes.')
    expect(reads).toHaveTextContent('ReadsAlso searches memory and past chats.')
    expect(trust).toHaveTextContent('TrustAsks only for risky actions.')
    expect(screen.queryByTestId('approval-mode-info')).toBeNull()
    // The line is row text: no bubble, no hidden description.
    for (const row of modeRows()) expect(row).not.toHaveAttribute('aria-describedby')
    act(() => { normal.tabIndex = -1; normal.focus() })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('centres the icon on both lines of a row', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    for (const row of modeRows()) {
      expect(row.className).toContain('items-center')
      expect((row.firstElementChild as HTMLElement).className).not.toMatch(/\bmt-/)
    }
  })

  it('checks only this chat\'s mode, beside its name', () => {
    renderPicker('trust')
    fireEvent.click(screen.getByLabelText('Approval mode: Trust'))
    const checked = modeRows().filter(r => r.querySelector('svg.text-accent'))
    expect(checked.map(rowName)).toEqual(['Trust'])
  })

  it('sets this chat only: no All chats pill or note, whoever views it', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
    renderPicker('normal')
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    expect(screen.queryByText(/all chats/i)).toBeNull()
    expect(document.querySelector('[data-testid^="approval-mode-all-chats"]')).toBeNull()
    expect(api.dashboardConfig).not.toHaveBeenCalled()
  })

  it('selecting a non-yolo mode dispatches changeApprovalMode with the slot', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    fireEvent.click(screen.getAllByRole('menuitem')[2]) // Trust
    expect(api.chatMode).toHaveBeenCalledWith('trust', 'dashboard:1')
  })

})

/** The trigger pill is CHROME: "Normal" / "Reads" / "Trust" / "YOLO" are labels,
 *  so the pill must follow the user's Font Family choice (`--font-body`).
 *  Tailwind's `font-mono` resolves to `var(--mono)`, a token that setting never
 *  writes, so a `font-mono` here would pin JetBrains Mono in every mode. */
describe('ApprovalModePicker — trigger follows the Font Family setting', () => {
  it('does not pin the trigger to font-mono in any mode', () => {
    for (const [mode, label] of [['normal', 'Normal'], ['trust_reads', 'Reads'], ['trust', 'Trust'], ['yolo', 'YOLO']] as const) {
      renderPicker(mode)
      expect(screen.getByLabelText(`Approval mode: ${label}`).className).not.toContain('font-mono')
      cleanup()
    }
  })
})


/** The `approval_modes` policy scope surfaces its deny-list on the status frame
 *  as `disabled_approval_modes`. The picker HIDES each listed mode outright
 *  (maintainer feedback: hide, don't grey) — a mode that cannot be chosen is
 *  simply absent, and `normal` (never deniable) keeps the menu non-empty.
 *
 *  ONE exception: a denied mode that is STILL THE ACTIVE one keeps its row,
 *  disabled and labelled with the reason. The trigger renders `mode` unfiltered,
 *  so hiding that row too would show "Trust" on the button with no Trust row and
 *  no checkmark anywhere — a control contradicting itself with no explanation. */
describe('ApprovalModePicker — policy-disabled modes are hidden, not greyed', () => {
  function renderWithDisabled(disabled: string[], mode = 'normal') {
    const store = createTestStore({
      dashboard: { status: { disabled_approval_modes: disabled } } as never,
    })
    render(
      <Provider store={store}>
        <MemoryRouter>
          <ApprovalModePicker mode={mode} slotKey="dashboard:1" />
        </MemoryRouter>
      </Provider>,
    )
    return store
  }

  it('hides each mode listed in disabled_approval_modes', () => {
    renderWithDisabled(['yolo', 'trust_reads'])
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const items = modeRows()
    const texts = items.map(i => i.textContent || '')
    expect(items).toHaveLength(2)
    expect(texts.some(t => t.includes('Normal'))).toBe(true)
    expect(texts.some(t => t.includes('Trust'))).toBe(true)
    expect(texts.some(t => t.includes('YOLO'))).toBe(false)
    expect(texts.some(t => t.includes('Reads'))).toBe(false)
    // Hidden, not greyed: no policy-reason line for a mode that isn't active.
    expect(screen.queryByText(/Disabled by your organization/i)).not.toBeInTheDocument()
  })

  it('shows every mode row when disabled_approval_modes is empty', () => {
    renderWithDisabled([])
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    expect(modeRows()).toHaveLength(3)
  })

  it('leaves only Normal selectable when every auto-approve mode is denied', () => {
    renderWithDisabled(['trust_reads', 'trust', 'yolo'])
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const items = modeRows()
    expect(items).toHaveLength(1)
    expect(items[0].textContent).toContain('Normal')
  })

  it('keeps the ACTIVE denied mode visible, disabled, with the policy reason', () => {
    // Policy landed while this slot was already in `trust`.
    renderWithDisabled(['trust', 'yolo'], 'trust')
    fireEvent.click(screen.getByLabelText('Approval mode: Trust'))
    const items = modeRows()
    const texts = items.map(i => i.textContent || '')
    // Normal + Reads (not denied) + the active-but-denied Trust; YOLO is hidden.
    expect(items).toHaveLength(3)
    expect(texts.some(t => t.includes('Trust'))).toBe(true)
    expect(texts.some(t => t.includes('YOLO'))).toBe(false)
    // The reason is on the row, and the row cannot be chosen.
    expect(screen.getByText(/Disabled by your organization/i)).toBeInTheDocument()
    // The reason takes the place of the row's short line.
    const blockedRow = items.find(i => (i.textContent || '').includes('Trust'))!
    expect(blockedRow).toHaveTextContent(/^Trust\s*Disabled by your organization's security policy$/)
    expect(items[0]).toHaveTextContent(/^NormalAsks before making changes\.$/)
    // And it cannot be chosen. Asserted behaviorally rather than on Radix's
    // `data-disabled`, because this suite stubs @radix-ui/react-dropdown-menu —
    // the stub forwards `disabled` without Radix's pointer-events handling, so
    // the guard inside `onSelect` is what has to hold here (and in production it
    // is the second of the two).
    vi.mocked(api.chatMode).mockClear()
    const trustRow = items.find(i => (i.textContent || '').includes('Trust'))!
    fireEvent.click(trustRow)
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it('reports a 403 policy refusal instead of failing silently', async () => {
    // The load race: before the first status frame `disabled_approval_modes` is
    // undefined, so every mode renders and a denied pick reaches the gateway.
    const { ApiError } = await import('../api/apiError')
    vi.mocked(api.chatMode).mockRejectedValueOnce(
      new ApiError(403, 'denied', JSON.stringify({ code: 'mode_disabled_by_policy' })),
    )
    renderWithDisabled([])
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const reads = screen.getAllByRole('menuitem').find(i => (i.textContent || '').includes('Reads'))!
    fireEvent.click(reads)
    expect(await screen.findByText(/Disabled by your organization/i)).toBeInTheDocument()
  })

  it.each([
    ['mode_not_saved', /could not be saved, so it did not change/i],
    ['pick_superseded', /A newer mode pick in this chat replaced this one/i],
  ])('says so when the gateway refuses a pick with %s', async (code, text) => {
    const { ApiError } = await import('../api/apiError')
    vi.mocked(api.chatMode).mockRejectedValueOnce(
      new ApiError(code === 'mode_not_saved' ? 503 : 409, 'refused', JSON.stringify({ code })),
    )
    renderWithDisabled([])
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const reads = screen.getAllByRole('menuitem').find(i => (i.textContent || '').includes('Reads'))!
    fireEvent.click(reads)
    expect(await screen.findByText(text)).toBeInTheDocument()
  })
})


/** The menu's links, and where YOLO applies (Settings > Security). The
 *  "Change default mode" link and the per-chat YOLO row are the machine owner's;
 *  a remote session has neither, and whole-gateway YOLO locks the menu. */
function Where() {
  const loc = useLocation()
  return <div data-testid="where">{loc.pathname + loc.search + loc.hash}</div>
}

describe('ApprovalModePicker — links and the YOLO scope', () => {
  const OWNER_KEY = [...sharedCrewKeys.viewer, 'owner-ok']
  beforeEach(() => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  })
  afterEach(() => {
    cleanup()
    queryClient.clear()
  })

  function renderScoped({ mode = 'normal', status = {}, approveForMe, remote, slots = [] }: {
    mode?: string
    status?: Record<string, unknown>
    approveForMe?: boolean
    remote?: boolean
    slots?: Record<string, unknown>[]
  } = {}) {
    const store = createTestStore({
      dashboard: { status, slots } as never,
    })
    render(
      <Provider store={store}>
        <MemoryRouter initialEntries={['/chat']}>
          <ApprovalModePicker
            mode={mode}
            slotKey="dashboard:1"
            approveForMe={approveForMe}
            remote={remote ? { write: vi.fn().mockResolvedValue({}), trustScoped: false, note: '' } : undefined}
          />
          <Where />
        </MemoryRouter>
      </Provider>,
    )
    return store
  }
  const ownerAnswered = () => waitFor(() => expect(queryClient.getQueryState(OWNER_KEY)?.status).toBe('success'))
  const open = (label: string) => fireEvent.click(screen.getByLabelText(`Approval mode: ${label}`))

  it('shows four mode rows and both links for the owner', async () => {
    renderScoped({ approveForMe: false })
    await ownerAnswered()
    open('Normal')
    expect(modeRows().map(rowName)).toEqual(['Normal', 'Reads', 'Approve for me', 'Trust'])
    expect(screen.getByTestId('approval-mode-how-link')).toHaveTextContent('View mode details')
    expect(screen.getByTestId('approval-mode-default-link')).toHaveTextContent('Change default mode')
  })

  it('"View mode details" opens Settings > Security at the Approval modes section', async () => {
    renderScoped()
    await ownerAnswered()
    open('Normal')
    fireEvent.click(screen.getByTestId('approval-mode-how-link'))
    expect(screen.getByTestId('where')).toHaveTextContent('/settings/security/approvalFlow#approval-modes')
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it('"Change default mode" opens Settings > Chat > Sessions with the row highlighted', async () => {
    renderScoped()
    await ownerAnswered()
    open('Normal')
    fireEvent.click(screen.getByTestId('approval-mode-default-link'))
    expect(screen.getByTestId('where')).toHaveTextContent('/settings/chat/sessions?highlight=key%3Adashboard.default_approval_mode')
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  // The shared approval-mode gate (`useCanSetApprovalModes`), the one Settings'
  // Default Approval Mode row uses: closed while the gateway does not confirm the viewer.
  it('offers "Change default mode" and the YOLO row only through the shared approval-mode gate', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    renderScoped({ status: { yolo_scope: 'chat' } })
    await ownerAnswered()
    open('Normal')
    expect(screen.queryByTestId('approval-mode-default-link')).toBeNull()
    expect(screen.getByTestId('approval-mode-how-link')).toBeInTheDocument()
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
  })

  it('per chat, offers a red YOLO row under a separator that turns on YOLO for this chat only', async () => {
    renderScoped({ status: { yolo_scope: 'chat' } })
    await ownerAnswered()
    open('Normal')
    const yolo = modeRows().find(r => rowName(r) === 'YOLO') as HTMLElement
    expect(yolo.querySelector('.text-danger.font-medium')?.textContent).toBe('YOLO')
    expect(yolo).toHaveTextContent('Approves everything except hard limits and YOLO-stop rules.')
    expect(screen.queryByTestId('approval-mode-all-chats-yolo')).toBeNull()
    fireEvent.click(yolo)
    expect(api.chatMode).toHaveBeenCalledWith('yolo', 'dashboard:1')
  })

  it('offers no YOLO row with YOLO off, and on a remote session no YOLO row and no links', async () => {
    renderScoped({ status: { yolo_scope: 'off' } })
    await ownerAnswered()
    open('Normal')
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
    cleanup()
    renderScoped({ status: { yolo_scope: 'chat' }, remote: true })
    open('Normal')
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
    expect(screen.queryByTestId('approval-mode-how-link')).toBeNull()
    expect(screen.queryByTestId('approval-mode-default-link')).toBeNull()
  })

  it('a chat in its own YOLO shows only a red YOLO on the trigger and checks the YOLO row', async () => {
    renderScoped({ mode: 'yolo', status: { yolo_scope: 'chat' } })
    await ownerAnswered()
    const trigger = screen.getByLabelText('Approval mode: YOLO')
    expect(trigger.textContent).toBe('YOLO')
    expect(Array.from(trigger.querySelectorAll('.text-danger')).some(e => e.textContent === 'YOLO')).toBe(true)
    open('YOLO')
    fireEvent.click(modeRows().find(r => rowName(r) === 'YOLO') as HTMLElement)
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it('whole gateway, the trigger says only YOLO and the open menu is locked with a link to Settings', async () => {
    renderScoped({ mode: 'yolo', status: { yolo_scope: 'gateway', yolo: true } })
    await ownerAnswered()
    expect(screen.getByLabelText('Approval mode: YOLO').textContent).toBe('YOLO')
    open('YOLO')
    expect(screen.getByTestId('approval-mode-gateway-yolo')).toHaveTextContent('YOLO is on for the whole gateway.')
    const trust = modeRows().find(r => rowName(r) === 'Trust') as HTMLElement
    fireEvent.click(trust)
    expect(api.chatMode).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Open Settings'))
    expect(screen.getByTestId('where')).toHaveTextContent('/settings/security/approval')
  })

  it("offers an admitted teammate in a session the YOLO row and the default link", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerTeammateAdmitted).mockResolvedValue(true)
    renderScoped({ status: { yolo_scope: 'chat' }, slots: [{ key: 'dashboard:1', teammate_session: true }] })
    await waitFor(() => expect(queryClient.getQueryData([...sharedCrewKeys.viewer, 'teammate-admitted'])).toBe(true))
    open('Normal')
    expect(modeRows().some(r => rowName(r) === 'YOLO')).toBe(true)
    // The new-chat default is a whole-Crew setting an admitted teammate may set.
    expect(screen.getByTestId('approval-mode-default-link')).toBeInTheDocument()
  })

  it("says so when a teammate's access check fails, and reads it again on the next open", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerTeammateAdmitted).mockRejectedValue(new Error('down'))
    renderScoped({ status: { yolo_scope: 'chat' }, slots: [{ key: 'dashboard:1', teammate_session: true }] })
    await waitFor(() => expect(queryClient.getQueryState([...sharedCrewKeys.viewer, 'teammate-admitted'])?.status).toBe('error'))
    const reads = vi.mocked(api.viewerTeammateAdmitted).mock.calls.length
    open('Normal')
    expect(screen.getAllByText("Couldn't check whether you can change approval modes here.").length).toBeGreaterThan(0)
    expect(screen.queryByTestId('approval-mode-default-link')).toBeNull()
    await waitFor(() => expect(vi.mocked(api.viewerTeammateAdmitted).mock.calls.length).toBeGreaterThan(reads))
  })

  it("says so, and reads it again, when the owner check fails in a teammate's session", async () => {
    vi.mocked(api.viewerOwnerOk).mockRejectedValue(new Error('down'))
    renderScoped({ status: { yolo_scope: 'chat' }, slots: [{ key: 'dashboard:1', teammate_session: true }] })
    await waitFor(() => expect(queryClient.getQueryState([...sharedCrewKeys.viewer, 'owner-ok'])?.status).toBe('error'))
    const reads = vi.mocked(api.viewerOwnerOk).mock.calls.length
    open('Normal')
    await waitFor(() => expect(screen.getAllByText("Couldn't check whether you can change approval modes here.").length).toBeGreaterThan(0))
    await waitFor(() => expect(vi.mocked(api.viewerOwnerOk).mock.calls.length).toBeGreaterThan(reads))
  })

  it("offers Retry and the agent hand-off in the menu when a teammate's access check fails", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerTeammateAdmitted).mockRejectedValue(new Error('down'))
    renderScoped({ status: { yolo_scope: 'chat' }, slots: [{ key: 'dashboard:1', teammate_session: true }] })
    await waitFor(() => expect(queryClient.getQueryState([...sharedCrewKeys.viewer, 'teammate-admitted'])?.status).toBe('error'))
    open('Normal')
    await waitFor(() => expect(queryClient.getQueryState([...sharedCrewKeys.viewer, 'teammate-admitted'])?.fetchStatus).toBe('idle'))
    // The shared error surface, as the menu's other notices: the hand-off names the notice.
    const handoff = screen.getByRole('menuitem', { name: /ask the agent/i })
    const notice = screen.getAllByText("Couldn't check whether you can change approval modes here.")[0]
    expect(handoff).toHaveAttribute('aria-describedby', notice.closest('[id]')?.id)
    const reads = vi.mocked(api.viewerTeammateAdmitted).mock.calls.length
    vi.mocked(api.viewerTeammateAdmitted).mockResolvedValue(true)
    fireEvent.click(screen.getByRole('menuitem', { name: 'Retry' }))
    await waitFor(() => expect(vi.mocked(api.viewerTeammateAdmitted).mock.calls.length).toBeGreaterThan(reads))
    await waitFor(() => expect(modeRows().some(r => rowName(r) === 'YOLO')).toBe(true))
  })

  it.each([
    ["a Bot's chat", [{ key: 'dashboard:1', mode: 'member', teammate_session: false }]],
    ['a chat the slot list does not name yet', []],
  ])('offers a teammate no YOLO row in %s, but the default link', async (_name, slots) => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerTeammateAdmitted).mockResolvedValue(true)
    renderScoped({ status: { yolo_scope: 'chat' }, slots })
    await ownerAnswered()
    open('Normal')
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
    await waitFor(() => expect(screen.getByTestId('approval-mode-default-link')).toBeInTheDocument())
  })
})

describe('slotApprovalMode — a chat in its own YOLO', () => {
  it('reads YOLO while the chat has its own YOLO, and the chat mode otherwise', () => {
    expect(slotApprovalMode(undefined, { trust: true, chat_yolo_remaining_secs: 120 })).toBe('yolo')
    expect(slotApprovalMode(undefined, { chat_yolo_remaining_secs: -1 })).toBe('yolo')
    expect(slotApprovalMode(undefined, { trust: true, chat_yolo_remaining_secs: 0 })).toBe('trust')
    expect(slotApprovalMode('yolo', { chat_yolo_remaining_secs: 0 })).toBe('yolo')
  })
})
