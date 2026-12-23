import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock('../api/client', () => ({
  api: {
    chatMode: vi.fn().mockResolvedValue({}),
    chatAllChatsMode: vi.fn().mockResolvedValue({ ok: true, mode: 'normal', applied: 1 }),
    dashboardConfig: vi.fn().mockResolvedValue({}),
    viewerOwnerOk: vi.fn().mockResolvedValue(null),
    viewerOwnerGateOk: vi.fn().mockResolvedValue(null),
  },
}))

import { act, render, screen, fireEvent, cleanup, createEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import ApprovalModePicker from '../components/ApprovalModePicker'
import { createTestStore } from './helpers'
import { api } from '../api/client'
import { isTrustRootTarget } from '../guide/findTargetPolicy'
import { queryClient } from '../api/queryClient'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { slotApprovalMode } from '../utils/slotApprovalMode'
import { updateSlot } from '../store/dashboardSlice'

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

/** A row's description: off the row, in the element the row is described by. */
function describedBy(row: HTMLElement): string {
  return document.getElementById(row.getAttribute('aria-describedby') ?? '')?.textContent ?? ''
}

// Every case starts from the mock defaults above, empty storage and an empty
// cache, so no case passes only because of the order the cases ran in.
beforeEach(() => {
  localStorage.clear()
  queryClient.clear()
  vi.mocked(api.chatMode).mockReset().mockResolvedValue({})
  vi.mocked(api.chatAllChatsMode).mockReset().mockResolvedValue({ ok: true, mode: 'normal', applied: 1 })
  vi.mocked(api.dashboardConfig).mockReset().mockResolvedValue({})
  vi.mocked(api.viewerOwnerOk).mockReset().mockResolvedValue(null)
  vi.mocked(api.viewerOwnerGateOk).mockReset().mockResolvedValue(null)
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
    const items = screen.getAllByRole('menuitem')
    expect(items).toHaveLength(3)
    const texts = items.map(i => i.textContent || '')
    expect(texts.some(t => t.includes('Normal'))).toBe(true)
    expect(texts.some(t => t.includes('YOLO'))).toBe(false)
  })

  it('says Reads and Trust also cover the sessions this chat starts', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const [, reads, trust] = screen.getAllByRole('menuitem').map(describedBy)
    expect(reads).toContain('the sessions it starts')
    expect(trust).toContain('the sessions it starts')
  })

  // Read-only shell commands are auto-approved in every mode, so Normal must not
  // promise to ask first and Reads must not claim them as its difference.
  it('says Normal runs read-only shell commands on its own', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const [normal, reads] = screen.getAllByRole('menuitem').map(describedBy)
    expect(normal).toContain('read-only shell commands')
    expect(normal).not.toContain('before doing anything')
    expect(reads).not.toContain('read-only shell commands')
  })

  it('shows a row as icon, name and info mark, with its description off the row', () => {
    renderPicker('trust')
    fireEvent.click(screen.getByLabelText('Approval mode: Trust'))
    const rows = screen.getAllByRole('menuitem')
    expect(rows.length).toBeGreaterThan(0)
    for (const row of rows) {
      expect(within(row).getByTestId('approval-mode-info')).toBeInTheDocument()
      // Described while no bubble shows: the text is in the DOM, hidden, and
      // none of it is the row's own text.
      expect(describedBy(row)).not.toBe('')
      expect(document.getElementById(row.getAttribute('aria-describedby') as string)).not.toBeVisible()
      expect(row.textContent).not.toContain(describedBy(row))
      expect(row).toHaveTextContent(/^[^.]*$/)
    }
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('shows the description of the row that has keyboard focus', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const [normal, reads] = screen.getAllByRole('menuitem')
    // The stub's rows are plain elements; Radix's take focus.
    normal.tabIndex = -1
    reads.tabIndex = -1
    // A press focuses a row too: no bubble for that focus.
    fireEvent.pointerDown(screen.getByRole('menu'))
    act(() => { normal.focus() })
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { normal.blur() })
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'ArrowDown' })
    // The menu focuses the row a mouse moves onto, even after a key: no bubble
    // follows the mouse down the rows.
    fireEvent.pointerMove(normal, { pointerType: 'mouse' })
    act(() => { normal.focus() })
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { normal.blur() })
    act(() => { normal.focus() })
    expect(screen.getByRole('tooltip')).toHaveTextContent(describedBy(normal))
    expect(normal).toHaveAccessibleDescription(describedBy(normal))
    act(() => { reads.focus() })
    expect(screen.getByRole('tooltip')).toHaveTextContent(describedBy(reads))
    act(() => { reads.blur() })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a mouse resting on the info mark shows the description, and a click there picks nothing', async () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const trust = screen.getAllByRole('menuitem')[2]
    const mark = within(trust).getByTestId('approval-mode-info')
    fireEvent.pointerEnter(mark, { pointerType: 'mouse' })
    fireEvent.mouseEnter(mark)
    // The bubble opens after InstantTip's short intent delay.
    expect(await screen.findByRole('tooltip')).toHaveTextContent(describedBy(trust))
    fireEvent.click(mark)
    expect(api.chatMode).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()
    fireEvent.mouseLeave(mark)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('a tap on the info mark shows the description and does not change the mode', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const yolo = screen.getAllByRole('menuitem')[2]
    const mark = within(yolo).getByTestId('approval-mode-info')
    fireEvent.pointerDown(mark, { pointerType: 'touch' })
    fireEvent.pointerUp(mark, { pointerType: 'touch' })
    fireEvent.click(mark)
    expect(screen.getByRole('tooltip')).toHaveTextContent(describedBy(yolo))
    expect(api.chatMode).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()
    // A press on the bubble stays in the bubble: it keeps focus where it is,
    // and the bubble stays up, so the release cannot land on a row under it.
    const layer = screen.getByRole('tooltip').firstElementChild as HTMLElement
    fireEvent.pointerDown(layer, { pointerType: 'touch' })
    const press = createEvent.mouseDown(layer)
    fireEvent(layer, press)
    fireEvent.mouseUp(layer)
    fireEvent.click(layer)
    expect(press.defaultPrevented).toBe(true)
    expect(screen.getByRole('tooltip')).toHaveTextContent(describedBy(yolo))
    expect(api.chatMode).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()
    // A press anywhere else closes the bubble.
    fireEvent.pointerDown(screen.getByRole('menu'), { pointerType: 'touch' })
    expect(screen.queryByRole('tooltip')).toBeNull()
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
    const items = screen.getAllByRole('menuitem')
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
    expect(screen.getAllByRole('menuitem')).toHaveLength(3)
  })

  it('leaves only Normal selectable when every auto-approve mode is denied', () => {
    renderWithDisabled(['trust_reads', 'trust', 'yolo'])
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const items = screen.getAllByRole('menuitem')
    expect(items).toHaveLength(1)
    expect(items[0].textContent).toContain('Normal')
  })

  it('keeps the ACTIVE denied mode visible, disabled, with the policy reason', () => {
    // Policy landed while this slot was already in `trust`.
    renderWithDisabled(['trust', 'yolo'], 'trust')
    fireEvent.click(screen.getByLabelText('Approval mode: Trust'))
    const items = screen.getAllByRole('menuitem')
    const texts = items.map(i => i.textContent || '')
    // Normal + Reads (not denied) + the active-but-denied Trust; YOLO is hidden.
    expect(items).toHaveLength(3)
    expect(texts.some(t => t.includes('Trust'))).toBe(true)
    expect(texts.some(t => t.includes('YOLO'))).toBe(false)
    // The reason is on the row, and the row cannot be chosen.
    expect(screen.getByText(/Disabled by your organization/i)).toBeInTheDocument()
    // It is the row's own visible text. A blocked row takes no pointer, so it
    // has no info mark to hold it; the rows that can be picked have one.
    const blockedRow = items.find(i => (i.textContent || '').includes('Trust'))!
    expect(blockedRow).toHaveTextContent(/^Trust\s*Disabled by your organization's security policy$/)
    expect(within(blockedRow).queryByTestId('approval-mode-info')).toBeNull()
    expect(within(items[0]).getByTestId('approval-mode-info')).toBeInTheDocument()
    expect(items[0]).toHaveTextContent(/^Normal$/)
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


/** The All chats pills and where YOLO applies (Settings > Security). The pills
 *  and the per-chat YOLO row are the machine owner's; a remote session has
 *  neither, and whole-gateway YOLO locks the menu. */
function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>
}

describe('ApprovalModePicker — All chats pills and the YOLO scope', () => {
  const OWNER_KEY = [...sharedCrewKeys.viewer, 'owner-ok']
  beforeEach(() => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  })
  afterEach(() => {
    cleanup()
    queryClient.clear()
  })

  function renderScoped({ mode = 'normal', status = {}, approveForMe, remote, slots }: {
    mode?: string
    status?: Record<string, unknown>
    approveForMe?: boolean
    remote?: boolean
    slots?: unknown[]
  } = {}) {
    const store = createTestStore({
      dashboard: { status, slots: slots ?? [] } as never,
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
  const modeRows = () => screen.getAllByRole('menuitem').filter(i => !i.dataset.testid?.startsWith('approval-mode-all-chats-'))

  it('shows four mode rows, each with an All chats pill, and fills the pill of the All chats mode', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    renderScoped({ approveForMe: false })
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    open('Normal')
    expect(modeRows().map(r => r.textContent)).toEqual(['Normal', 'Reads', 'Approve for me', 'Trust'])
    for (const k of ['normal', 'trust_reads', 'approve_for_me']) {
      expect(screen.getByTestId(`approval-mode-all-chats-${k}`)).toHaveTextContent('Set all chats')
    }
    expect(screen.getByTestId('approval-mode-all-chats-trust')).toHaveTextContent('All chats on')
    // What a press reaches is in view, not only in a hover tooltip.
    expect(screen.getByTestId('approval-mode-all-chats-note')).toHaveTextContent('chats you set by hand included')
    expect(screen.getByTestId('approval-mode-all-chats-note')).toHaveTextContent('Turning it off leaves open chats on the mode they have')
    expect(screen.getByTestId('approval-mode-all-chats-trust')).toHaveAttribute('aria-label', 'Trust is on all chats. Press to turn All chats off')
    expect(screen.getByTestId('approval-mode-all-chats-normal')).toHaveAttribute('aria-label', 'Use Normal on all chats')
  })

  it('a pill press sets All chats through its own route, never the chat-only pick', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toBeDefined())
    open('Normal')
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    expect(api.chatAllChatsMode).toHaveBeenCalledWith('trust', 'dashboard:1', 'off')
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it('pressing the filled pill turns All chats off', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    open('Normal')
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    expect(api.chatAllChatsMode).toHaveBeenCalledWith('off', 'dashboard:1', expect.anything())
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it('fills no pill while All chats is off, Normal included', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    renderScoped({ approveForMe: false })
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'off' }))
    open('Normal')
    for (const k of ['normal', 'trust_reads', 'approve_for_me', 'trust']) {
      expect(screen.getByTestId(`approval-mode-all-chats-${k}`)).toHaveTextContent('Set all chats')
    }
    expect(screen.getByTestId('approval-mode-all-chats-normal')).toHaveAttribute('aria-label', 'Use Normal on all chats')
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-normal')) })
    expect(api.chatAllChatsMode).toHaveBeenCalledWith('normal', 'dashboard:1', expect.anything())
  })

  it('offers Turn All chats off where the All chats mode has no row in this chat', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'approve_for_me' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'approve_for_me' }))
    open('Normal')
    expect(screen.queryByTestId('approval-mode-all-chats-approve_for_me')).toBeNull()
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-off')) })
    expect(api.chatAllChatsMode).toHaveBeenCalledWith('off', 'dashboard:1', expect.anything())
  })

  it('offers Turn off All chats instead of a pill while policy blocks the All chats mode', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    renderScoped({ mode: 'trust', status: { disabled_approval_modes: ['trust'] } })
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    open('Trust')
    expect(screen.queryByTestId('approval-mode-all-chats-trust')).toBeNull()
    expect(screen.getByTestId('approval-mode-all-chats-off')).toHaveTextContent('Turn off All chats')
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-off')) })
    expect(api.chatAllChatsMode).toHaveBeenCalledWith('off', 'dashboard:1', expect.anything())
  })

  it('shows no Turn All chats off item while All chats is off', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'off' }))
    open('Normal')
    expect(screen.queryByTestId('approval-mode-all-chats-off')).toBeNull()
  })

  it('a second pill press waits for the first to answer, and the toggle reads its answer', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    let answer: (v: { ok: boolean; mode: string; applied: number }) => void = () => {}
    vi.mocked(api.chatAllChatsMode).mockImplementationOnce(() => new Promise(r => { answer = r }))
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'off' }))
    open('Normal')
    fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust'))
    open('Normal')
    // Still in flight: the pill takes no second press.
    fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust'))
    expect(api.chatAllChatsMode).toHaveBeenCalledTimes(1)
    vi.mocked(api.dashboardConfig).mockReturnValue(new Promise(() => {}) as never)
    await act(async () => { answer({ ok: true, mode: 'trust', applied: 2 }) })
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    if (!screen.queryByTestId('approval-mode-all-chats-trust')) open('Normal')
    // The answer lights the pill before any refetch lands, so the next press turns it off.
    await waitFor(() => expect(screen.getByTestId('approval-mode-all-chats-trust')).toHaveTextContent('All chats on'))
    await waitFor(() => expect(screen.getByTestId('approval-mode-all-chats-trust')).toHaveAttribute('aria-label', 'Trust is on all chats. Press to turn All chats off'))
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    expect(api.chatAllChatsMode).toHaveBeenLastCalledWith('off', 'dashboard:1', expect.anything())
  })

  it('an Off the disk did not keep says so, and its retry sends Off again', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    vi.mocked(api.chatAllChatsMode).mockResolvedValueOnce({ ok: true, mode: 'off', applied: 0, saved: false })
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    open('Normal')
    // The gateway now reads Off, as the answer says.
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    expect(api.chatAllChatsMode).toHaveBeenLastCalledWith('off', 'dashboard:1', 'trust')
    expect(await screen.findAllByText(/restarting Kiro Crew undoes it/)).not.toHaveLength(0)
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-retry')) })
    expect(api.chatAllChatsMode).toHaveBeenCalledTimes(2)
    expect(api.chatAllChatsMode).toHaveBeenLastCalledWith('off', 'dashboard:1', 'off')
    await waitFor(() => expect(screen.queryByTestId('approval-mode-all-chats-retry')).toBeNull())
  })

  it('a mode press the disk did not keep says so and offers no retry', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    vi.mocked(api.chatAllChatsMode).mockResolvedValueOnce({ ok: true, mode: 'trust', applied: 1, saved: false })
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'off' }))
    open('Normal')
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    expect((await screen.findAllByText(/took effect, but restarting Kiro Crew undoes it/)).length).toBeGreaterThan(0)
    expect(screen.queryByTestId('approval-mode-all-chats-retry')).toBeNull()
  })

  it('says where to change All chats when config.local.json holds it', async () => {
    const { ApiError } = await import('../api/apiError')
    vi.mocked(api.chatAllChatsMode).mockRejectedValueOnce(new ApiError(409, 'held', '{"code":"all_chats_overlay_owned"}'))
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toBeDefined())
    open('Normal')
    fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust'))
    expect((await screen.findAllByText('All chats is set in config.local.json. Change it there.')).length).toBeGreaterThan(0)
  })

  it('sends the mode its pills show, and reads it again when another window changed it', async () => {
    const { ApiError } = await import('../api/apiError')
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    vi.mocked(api.chatAllChatsMode).mockRejectedValueOnce(new ApiError(409, 'changed', '{"code":"all_chats_changed","mode":"trust"}'))
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'off' }))
    const reads = vi.mocked(api.dashboardConfig).mock.calls.length
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    open('Normal')
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    expect(api.chatAllChatsMode).toHaveBeenLastCalledWith('trust', 'dashboard:1', 'off')
    expect((await screen.findAllByText(/Another window changed All chats/)).length).toBeGreaterThan(0)
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    expect(vi.mocked(api.dashboardConfig).mock.calls.length).toBeGreaterThan(reads)
  })

  it('keeps the not-saved retry when the picker remounts while the press is in flight', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    let answer: (v: { ok: boolean; mode: string; applied: number; saved?: boolean }) => void = () => {}
    vi.mocked(api.chatAllChatsMode).mockImplementationOnce(() => new Promise(r => { answer = r }))
    const store = createTestStore({ dashboard: { status: {}, slots: [] } as never })
    const tree = (compact: boolean) => (
      <Provider store={store}>
        <MemoryRouter initialEntries={['/chat']}>
          <ApprovalModePicker key={compact ? 'compact' : 'desktop'} mode="normal" slotKey="dashboard:1" compact={compact} />
        </MemoryRouter>
      </Provider>
    )
    const { rerender } = render(tree(false))
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    open('Normal')
    fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust'))
    rerender(tree(true))
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    await act(async () => { answer({ ok: true, mode: 'off', applied: 0, saved: false }) })
    if (!screen.queryByTestId('approval-mode-all-chats-retry')) open('Normal')
    await act(async () => { fireEvent.click(await screen.findByTestId('approval-mode-all-chats-retry')) })
    expect(api.chatAllChatsMode).toHaveBeenLastCalledWith('off', 'dashboard:1', 'off')
  })

  it('drops the not-saved retry once a newer choice is read', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    vi.mocked(api.chatAllChatsMode).mockResolvedValueOnce({ ok: true, mode: 'off', applied: 0, saved: false })
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    open('Normal')
    // Another window picks Normal before the retry: the read after the press says so.
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'normal' } as never)
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'normal' }))
    if (!screen.queryByTestId('approval-mode-all-chats-normal')) open('Normal')
    expect(screen.queryByTestId('approval-mode-all-chats-retry')).toBeNull()
    expect(api.chatAllChatsMode).toHaveBeenCalledTimes(1)
  })

  it('the lit pill says Turn off on hover', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toBeDefined())
    open('Normal')
    expect(screen.getByTestId('approval-mode-all-chats-trust')).toHaveAttribute('title', 'Turn off')
    expect(screen.getByTestId('approval-mode-all-chats-normal')).not.toHaveAttribute('title')
  })

  it('takes no pill press before the All chats mode is read', async () => {
    let land: (v: unknown) => void = () => {}
    vi.mocked(api.dashboardConfig).mockReturnValue(new Promise(r => { land = r }) as never)
    renderScoped()
    await ownerAnswered()
    open('Normal')
    const trust = screen.getByTestId('approval-mode-all-chats-trust')
    expect(trust).toHaveAttribute('disabled')
    fireEvent.click(trust)
    expect(api.chatAllChatsMode).not.toHaveBeenCalled()
    await act(async () => { land({ default_approval_mode: 'trust' }) })
    if (!screen.queryByTestId('approval-mode-all-chats-trust')) open('Normal')
    await waitFor(() => expect(screen.getByTestId('approval-mode-all-chats-trust')).not.toHaveAttribute('disabled'))
    await act(async () => { fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust')) })
    expect(api.chatAllChatsMode).toHaveBeenCalledWith('off', 'dashboard:1', expect.anything())
  })

  it('a press in one picker holds the pills of another picker until it answers', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    let answer: (v: { ok: boolean; mode: string; applied: number }) => void = () => {}
    vi.mocked(api.chatAllChatsMode).mockImplementationOnce(() => new Promise(r => { answer = r }))
    const store = createTestStore({ dashboard: { status: {}, slots: [] } as never })
    // The composer draws one picker per breakpoint: a resize mounts the other one.
    const tree = (compact: boolean) => (
      <Provider store={store}>
        <MemoryRouter initialEntries={['/chat']}>
          <ApprovalModePicker key={compact ? 'compact' : 'desktop'} mode="normal" slotKey="dashboard:1" compact={compact} />
        </MemoryRouter>
      </Provider>
    )
    const { rerender } = render(tree(false))
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'off' }))
    open('Normal')
    fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust'))
    rerender(tree(true))
    open('Normal')
    expect(screen.getByTestId('approval-mode-all-chats-trust')).toHaveAttribute('disabled')
    fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust'))
    expect(api.chatAllChatsMode).toHaveBeenCalledTimes(1)
    await act(async () => { answer({ ok: true, mode: 'trust', applied: 1 }) })
    if (!screen.queryByTestId('approval-mode-all-chats-trust')) open('Normal')
    await waitFor(() => expect(screen.getByTestId('approval-mode-all-chats-trust')).not.toHaveAttribute('disabled'))
  })

  it('reads the All chats mode again when a chat\'s mode changes in the slots push', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    const store = renderScoped({ slots: [{ key: 'dashboard:1', trust: false }] })
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'off' }))
    const reads = vi.mocked(api.dashboardConfig).mock.calls.length
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    await act(async () => { store.dispatch(updateSlot({ key: 'dashboard:1', running: true })) })
    expect(api.dashboardConfig).toHaveBeenCalledTimes(reads)
    await act(async () => { store.dispatch(updateSlot({ key: 'dashboard:1', trust: true })) })
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toEqual({ default_approval_mode: 'trust' }))
    expect(api.dashboardConfig).toHaveBeenCalledTimes(reads + 1)
  })

  it('a refused pill press re-opens the menu and says so', async () => {
    const { ApiError } = await import('../api/apiError')
    vi.mocked(api.chatAllChatsMode).mockRejectedValueOnce(new ApiError(500, 'down', '{}'))
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'off' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toBeDefined())
    open('Normal')
    fireEvent.click(screen.getByTestId('approval-mode-all-chats-trust'))
    expect(await screen.findByText('Could not set the mode for all chats. Try again.')).toBeInTheDocument()
  })

  it('says so in the menu when the All chats mode could not be read', async () => {
    queryClient.setQueryDefaults(['dashboardConfig'], { retry: false })
    vi.mocked(api.dashboardConfig).mockRejectedValue(new Error('down'))
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryState(['dashboardConfig'])?.status).toBe('error'))
    open('Normal')
    expect(screen.getAllByText('Could not load the mode for all chats. Close this menu and open it again.').length).toBeGreaterThan(0)
  })

  it('hides the Approve for me pill with its row, and says so when All chats is on Approve for me', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'approve_for_me' } as never)
    renderScoped()
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toBeDefined())
    open('Normal')
    expect(modeRows().map(r => r.textContent)).toEqual(['Normal', 'Reads', 'Trust'])
    expect(screen.queryByTestId('approval-mode-all-chats-approve_for_me')).toBeNull()
    expect(screen.getByTestId('approval-mode-afm-unavailable')).toHaveTextContent(
      'This chat uses Normal because Approve for me is not available here.',
    )
  })

  it('offers a teammate the pills and the per-chat YOLO row in a session', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerGateOk).mockResolvedValue(true)
    renderScoped({ status: { yolo_scope: 'chat' }, slots: [{ key: 'dashboard:1', teammate_session: true }] })
    await waitFor(() => expect(queryClient.getQueryData([...sharedCrewKeys.viewer, 'owner-gate-ok'])).toBe(true))
    open('Normal')
    expect(await screen.findByTestId('approval-mode-all-chats-normal')).toBeInTheDocument()
    expect(modeRows().some(r => r.textContent === 'YOLO')).toBe(true)
  })

  it("says so when a teammate's access check fails, and reads it again on the next open", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerGateOk).mockRejectedValue(new Error('down'))
    renderScoped({ status: { yolo_scope: 'chat' }, slots: [{ key: 'dashboard:1', teammate_session: true }] })
    await waitFor(() => expect(queryClient.getQueryState([...sharedCrewKeys.viewer, 'owner-gate-ok'])?.status).toBe('error'))
    open('Normal')
    expect(screen.getAllByText('Could not load the mode for all chats. Close this menu and open it again.').length).toBeGreaterThan(0)
    expect(screen.queryByTestId('approval-mode-all-chats-normal')).toBeNull()
    expect(api.viewerOwnerGateOk).toHaveBeenCalledTimes(2)
  })

  it.each([
    ["a Bot's chat", [{ key: 'dashboard:1', mode: 'member', teammate_session: false }]],
    ['a Bot worker or a Slack-linked chat', [{ key: 'dashboard:1', teammate_session: false }]],
    ['a chat the slot list does not name yet', []],
  ])('offers a teammate no pill and no YOLO row in %s', async (_name, slots) => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerGateOk).mockResolvedValue(true)
    renderScoped({ status: { yolo_scope: 'chat' }, slots })
    await waitFor(() => expect(queryClient.getQueryData([...sharedCrewKeys.viewer, 'owner-gate-ok'])).toBe(true))
    open('Normal')
    expect(screen.queryByTestId('approval-mode-all-chats-normal')).toBeNull()
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
  })

  it('offers no pill until the gateway confirms the owner', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    renderScoped({ status: { yolo_scope: 'chat' } })
    await ownerAnswered()
    open('Normal')
    expect(screen.queryByTestId('approval-mode-all-chats-normal')).toBeNull()
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
  })

  it('per chat, offers a red YOLO row under a separator that turns on YOLO for this chat only', async () => {
    renderScoped({ status: { yolo_scope: 'chat' } })
    await ownerAnswered()
    open('Normal')
    const yolo = modeRows().find(r => r.textContent === 'YOLO') as HTMLElement
    expect(yolo.querySelector('.text-danger.font-medium')?.textContent).toBe('YOLO')
    expect(screen.queryByTestId('approval-mode-all-chats-yolo')).toBeNull()
    expect(describedBy(yolo)).toContain('Approves with no card in this chat, including most deny rules you turned on.')
    expect(describedBy(yolo)).toContain('rules marked “Asks even in YOLO” that you turned on')
    fireEvent.click(yolo)
    expect(api.chatMode).toHaveBeenCalledWith('yolo', 'dashboard:1')
  })

  it('offers no YOLO row with YOLO off, and none and no pill on a remote session', async () => {
    renderScoped({ status: { yolo_scope: 'off' } })
    await ownerAnswered()
    open('Normal')
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
    cleanup()
    renderScoped({ status: { yolo_scope: 'chat' }, remote: true })
    open('Normal')
    expect(modeRows().some(r => r.textContent?.includes('YOLO'))).toBe(false)
    expect(screen.queryByTestId('approval-mode-all-chats-normal')).toBeNull()
  })

  it('a chat in its own YOLO shows only a red YOLO on the trigger and checks the YOLO row', async () => {
    renderScoped({ mode: 'yolo', status: { yolo_scope: 'chat' } })
    await ownerAnswered()
    const trigger = screen.getByLabelText('Approval mode: YOLO')
    expect(trigger.textContent).toBe('YOLO')
    expect(Array.from(trigger.querySelectorAll('.text-danger')).some(e => e.textContent === 'YOLO')).toBe(true)
    open('YOLO')
    fireEvent.click(modeRows().find(r => r.textContent === 'YOLO') as HTMLElement)
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it('whole gateway, the trigger says only YOLO and the open menu is locked with a link to Settings', async () => {
    renderScoped({ mode: 'yolo', status: { yolo_scope: 'gateway', yolo: true } })
    await ownerAnswered()
    expect(screen.getByLabelText('Approval mode: YOLO').textContent).toBe('YOLO')
    open('YOLO')
    expect(screen.getByTestId('approval-mode-gateway-yolo')).toHaveTextContent('YOLO is on for the whole gateway.')
    expect(screen.queryByTestId('approval-mode-all-chats-normal')).toBeNull()
    const trust = modeRows().find(r => r.textContent === 'Trust') as HTMLElement
    fireEvent.click(trust)
    expect(api.chatMode).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Open Settings'))
    expect(screen.getByTestId('where')).toHaveTextContent('/settings/security/approval')
  })

  it('with Trust on all chats the closed trigger shows only the mode name', async () => {
    vi.mocked(api.dashboardConfig).mockResolvedValue({ default_approval_mode: 'trust' } as never)
    renderScoped({ mode: 'trust' })
    await ownerAnswered()
    await waitFor(() => expect(queryClient.getQueryData(['dashboardConfig'])).toBeDefined())
    expect(screen.getByLabelText('Approval mode: Trust').textContent).toBe('Trust')
    expect(screen.queryByText(/all chats/i)).toBeNull()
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
