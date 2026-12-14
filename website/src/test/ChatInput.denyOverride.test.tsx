import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock("@radix-ui/react-popover", async () => await import("./__mocks__/@radix-ui/react-popover"))
// The mirror draws the command through a lazily loaded code view. Its chunk
// would finish loading in whichever test runs next, so the plain text view
// that the real one shows while it loads stands in for it.
vi.mock('../pierre', async () => {
  const actual = await vi.importActual<typeof import('../pierre')>('../pierre')
  const { PlainCodeFallback } = await vi.importActual<typeof import('../pierre/PlainCodeFallback')>('../pierre/PlainCodeFallback')
  return { ...actual, PierreCode: ({ file }: { file: { contents: string } }) => <PlainCodeFallback text={file.contents} /> }
})

import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { MORE_BELOW_MASK } from '../components/ModelEffortDropdown'
import { api } from '../api/client'
import type { RootState } from '../store'
import { sseChatMessage } from '../store/chatSlice'
import { DOCK_CARD_ATTR, DOCK_CARD_CAP_H, DOCK_CARD_MAX_H } from '../pages/chat/composerDockMetrics'

// A security-rule override card: the server refused the command by
// a deny rule and asks the owner whether to let that one rule step aside.

vi.mock('../api/client', () => {
  class MockApiError extends Error {
    readonly status: number
    constructor(status: number, message: string) {
      super(message)
      this.name = 'ApiError'
      this.status = status
    }
  }
  return {
    api: {
      resolveApproval: vi.fn(() => Promise.resolve({})),
      approveChatSlot: vi.fn(() => Promise.resolve({})),
      decideApproval: vi.fn(() => Promise.resolve({})),
      spawnList: vi.fn(() => Promise.resolve({ agents: [] })),
      sharedCrewCapabilities: vi.fn(() => Promise.resolve(null)),
      sharedCrewMode: vi.fn(() => Promise.resolve(null)),
      sharedCrewPeople: vi.fn(() => Promise.resolve(null)),
      sharedCrewViewer: vi.fn(() => Promise.resolve(null)),
    },
    ApiError: MockApiError,
  }
})

const defaultProps = { value: '', onChange: vi.fn(), onSend: vi.fn() }

function stateWithOverrideCard(extraMeta: Record<string, string> = {}): Partial<RootState> {
  return {
    chat: {
      activeSlot: 'slot-1',
      messages: [
        { role: 'user', content: 'clean up' },
        {
          role: 'permission',
          content: 'Running: rm -rf /',
          meta: {
            approval_id: 'ap-1',
            mid: 'mid-1',
            request_id: 'req-1',
            tool_input: '{"command":"rm -rf /"}',
            tool_title: 'Running: rm -rf /',
            is_shell: '1',
            tool_call_id: 'tc-1',
            deny_override_rule: 'rm -rf /.*',
            deny_override_reason: 'Blocked by security policy: rm -rf /.*',
            deny_override_detail: 'Blocks recursive force-deletion rooted at the filesystem root.',
            deny_override_command: 'rm -rf /',
            ...extraMeta,
          },
        },
      ],
      toolLog: [],
      slotStatusDetail: {},
    } as unknown as RootState['chat'],
    dashboard: {
      slots: [{ key: 'slot-1', messages: 2, running: true, pending_approval: true, waiting_for_input: false, last_activity_ts: undefined }],
      approvalMode: 'yolo',
      connected: true,
      channelTrusted: false,
      refreshTrigger: 0,
      unreadSlots: [],
      updateProgress: null,
    } as unknown as RootState['dashboard'],
  }
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('ChatInput security-rule override card', () => {
  it('names the rule and offers no Allow once or Trust control', () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard()) })
    expect(screen.getByTestId('deny-override-warning').textContent).toContain('rm -rf /.*')
    // The plain reason leads, so the person can judge the command without knowing rule ids.
    expect(screen.getByTestId('deny-override-detail').textContent).toContain('force-deletion rooted at the filesystem root')
    expect(screen.queryByText('Trust')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Allow once' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument()
    // No approval mode answers this card, so the mode hint is not offered on it.
    expect(screen.queryByText('Adjust approval mode')).not.toBeInTheDocument()
  })

  it('leads with one plain line on what the rule protects, and keeps the rule id behind Details', () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard({ deny_override_family: 'wipe' })) })
    expect(screen.getByTestId('deny-override-protects').textContent)
      .toBe('This security rule stops commands that could erase files or whole disks on this computer.')
    const details = screen.getByTestId('deny-override-details')
    expect(details.tagName).toBe('DETAILS')
    expect(details).not.toHaveAttribute('open')
    expect(details.textContent).toContain('Rule: rm -rf /.*')
    expect(details.textContent).toContain('force-deletion rooted at the filesystem root')
  })

  it.each([[undefined], ['not-a-family']])('falls back to the generic line for family %s', (family) => {
    const meta: Record<string, string> = family ? { deny_override_family: family } : {}
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard(meta)) })
    expect(screen.getByTestId('deny-override-protects').textContent).toBe('A security rule stopped this command.')
  })

  it('shows the refused command and a trigger that only opens the menu', () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard()) })
    // The person reads the exact command an allow would run, and that it has not run.
    expect(screen.getByTestId('deny-override-command').textContent).toContain('rm -rf /')
    expect(screen.getByTestId('deny-override-warning').textContent).toContain('It has not run.')
    const trigger = screen.getByTestId('deny-override-trigger')
    expect(trigger).toHaveAttribute('aria-haspopup', 'menu')
    expect(trigger.textContent).toBe('Choose how to allow')
    fireEvent.click(trigger)
    // Opening the menu decides nothing; only a row does.
    expect(api.approveChatSlot).not.toHaveBeenCalled()
    expect(api.resolveApproval).not.toHaveBeenCalled()
    const session = screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Allow for this session'))!
    // No family on this card, so the row says it covers this same rule only.
    expect(session.textContent).toBe('Allow for this session: stop blocking any command this rule blocks, until you close this chat (Session options → Close session) or Kiro Crew restarts')
  })

  it.each([
    ['git_publish', 'Allow for this session: stop this rule from blocking pushes that could land straight on your main branch, until you close this chat (Session options → Close session) or Kiro Crew restarts'],
    ['wipe', 'Allow for this session: stop this rule from blocking commands that could erase files or whole disks on this computer, until you close this chat (Session options → Close session) or Kiro Crew restarts'],
    ['not-a-family', 'Allow for this session: stop blocking any command this rule blocks, until you close this chat (Session options → Close session) or Kiro Crew restarts'],
  ])('the "Allow for this session" row names what family %s lets through', (family, label) => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard({ deny_override_family: family })) })
    fireEvent.click(screen.getByTestId('deny-override-trigger'))
    const session = screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Allow for this session'))!
    expect(session.textContent).toBe(label)
  })

  it('names every family the warning line knows on the session row too', async () => {
    const { denyOverrideFamilyLine, denyOverrideSessionLabel } = await import('../components/DenyOverrideDropdown')
    const families = ['git_publish', 'self_protection', 'sandbox_escape', 'credentials', 'file_upload', 'remote_control',
      'cloud', 'wipe', 'permissions', 'discard_changes', 'download_run', 'database']
    const generic = denyOverrideSessionLabel(undefined)
    for (const f of families) {
      // A family the warning line names must not fall back to the generic row.
      expect(denyOverrideFamilyLine(f)).not.toBe(denyOverrideFamilyLine(undefined))
      expect(denyOverrideSessionLabel(f)).not.toBe(generic)
    }
  })

  it.each([
    ['Allow once', 'deny_override_once'],
    ['Allow for this session', 'deny_override_session'],
  ])('sends %s as its own decision to the slot route', async (label, decision) => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard()) })
    fireEvent.click(screen.getByTestId('deny-override-trigger'))
    const item = screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith(label))!
    expect(item).toBeTruthy()
    fireEvent.click(item)
    await waitFor(() => expect(api.approveChatSlot).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.approveChatSlot).mock.calls[0][0]).toBe('slot-1')
    expect(vi.mocked(api.approveChatSlot).mock.calls[0][1]).toBe(decision)
    // It names the card row it was clicked on, so a recurring id cannot redirect it.
    expect(vi.mocked(api.approveChatSlot).mock.calls[0][2]).toMatchObject({ origin: 'native', request_mid: 'mid-1' })
    expect(api.resolveApproval).not.toHaveBeenCalled()
  })

  it.each([
    ['Allow once', 'deny_override_once'],
    ['Allow for this session', 'deny_override_session'],
  ])('sends %s on a sub-agent\'s card to its coordinator decide route', async (label, decision) => {
    const target = { origin: 'coordinator', id: 'ap-1', slot: 'slot-1', instance: 'inst-1' }
    renderWithProviders(<ChatInput {...defaultProps} />, {
      store: createTestStore(stateWithOverrideCard({ registry: 'coordinator', source: 'subagent', approval_target: target as unknown as string })),
    })
    fireEvent.click(screen.getByTestId('deny-override-trigger'))
    fireEvent.click(screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith(label))!)
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.decideApproval).mock.calls[0][0]).toMatchObject(target)
    expect(vi.mocked(api.decideApproval).mock.calls[0][1]).toBe(decision)
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('a 404 on an override retires only the clicked row, not a newer one reusing its id', async () => {
    const { ApiError } = await import('../api/client')
    let rejectCall: (e: unknown) => void = () => {}
    vi.mocked(api.approveChatSlot).mockImplementationOnce(() => new Promise((_res, rej) => { rejectCall = rej }))
    const store = createTestStore(stateWithOverrideCard())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByTestId('deny-override-trigger'))
    fireEvent.click(screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Allow once'))!)
    await waitFor(() => expect(api.approveChatSlot).toHaveBeenCalledTimes(1))
    // A replaced connection reuses the id for a new, still pending request.
    const first = store.getState().chat.messages.find(m => m.meta?.mid === 'mid-1')!
    act(() => { store.dispatch(sseChatMessage({ slot: 'slot-1', role: 'permission', content: first.content, meta: { ...first.meta, mid: 'mid-2' } })) })
    rejectCall(new (ApiError as unknown as new (s: number, m: string) => Error)(404, 'gone'))
    await waitFor(() => {
      const rows = store.getState().chat.messages.filter(m => m.meta?.approval_id === 'ap-1')
      expect(rows.find(m => m.meta?.mid === 'mid-1')?.meta?.resolved).toBe('stale')
    })
    const rows = store.getState().chat.messages.filter(m => m.meta?.approval_id === 'ap-1')
    expect(rows.find(m => m.meta?.mid === 'mid-2')).toBeTruthy()
    expect(rows.find(m => m.meta?.mid === 'mid-2')?.meta?.resolved).toBeUndefined()
  })

  it('settles the clicked override row when an older row reuses its request id', async () => {
    const state = stateWithOverrideCard()
    const chat = state.chat as unknown as { messages: Array<Record<string, unknown>> }
    // A replaced ACP connection reused the id: the older card is already settled.
    chat.messages.splice(1, 0, {
      role: 'permission',
      content: 'Running: ls',
      meta: { approval_id: 'ap-1', mid: 'mid-0', request_id: 'req-1', tool_input: '{"command":"ls"}', resolved: 'approved' },
    })
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByTestId('deny-override-trigger'))
    fireEvent.click(screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Allow once'))!)
    await waitFor(() => expect(api.approveChatSlot).toHaveBeenCalledTimes(1))
    await waitFor(() => {
      const rows = store.getState().chat.messages.filter(m => m.meta?.approval_id === 'ap-1')
      expect(rows.find(m => m.meta?.mid === 'mid-1')?.meta?.resolved).toBe('deny_override_once')
    })
    const older = store.getState().chat.messages.find(m => m.meta?.mid === 'mid-0')
    expect(older?.meta?.resolved).toBe('approved')
  })

  // A pane too short for the whole card, such as one half of a stacked split.
  const LONG_COMMAND = `rm -rf ${Array.from({ length: 200 }, (_, i) => `/srv/demo/cache-${i}`).join(' ')}`
  const longCard = () => stateWithOverrideCard({ tool_input: JSON.stringify({ command: LONG_COMMAND }), tool_title: `Running: ${LONG_COMMAND}`, deny_override_command: LONG_COMMAND })

  it('caps an override card to its pane: the buttons keep their height and the warning under them gives way', () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(longCard()) })
    const card = screen.getByTestId('approval-card')
    expect(card).toHaveClass('flex', 'flex-col', DOCK_CARD_MAX_H)
    // Marked for the dock's measurement, which subtracts the card from the rest of the dock.
    expect(card).toHaveAttribute(DOCK_CARD_ATTR)
    const buttons = screen.getByTestId('approval-actions-row')
    expect(buttons).toHaveClass('shrink-0')
    expect(buttons.contains(screen.getByTestId('deny-override-trigger'))).toBe(true)
    const warning = screen.getByTestId('deny-override-warning')
    expect(warning).toHaveClass('min-h-0', 'overflow-y-auto')
    expect(warning.contains(buttons)).toBe(false)
    // The whole command is still there to scroll to, from the keyboard too.
    const command = warning.querySelector('code')!
    expect(command.textContent).toBe(LONG_COMMAND)
    expect(command).toHaveAttribute('tabindex', '0')
  })

  // The mirror mounts after its settle delay and an animated entrance; the
  // ceiling is for that chain under load (website/docs/testing.md).
  const findPayload = () => waitFor(() => {
    const el = document.querySelector('[class*="max-h-[160px]"]')
    expect(el).not.toBeNull()
    return el!
  }, { timeout: 5000 })

  function measureScroll(box: HTMLElement, scrollHeight: number, scrollTop = 0) {
    Object.defineProperties(box, {
      clientHeight: { configurable: true, value: 80 },
      scrollHeight: { configurable: true, value: scrollHeight },
    })
    box.scrollTop = scrollTop
    fireEvent.scroll(box)
  }

  it.each(['deny-override-warning', 'approval-ghost-scroll'])('fades %s only while content remains below', async id => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(longCard()) })
    await findPayload()
    const box = screen.getByTestId(id)
    measureScroll(box, 80)
    expect(box).not.toHaveClass(MORE_BELOW_MASK)
    measureScroll(box, 200)
    expect(box).toHaveClass(MORE_BELOW_MASK)
    measureScroll(box, 200, 120)
    expect(box).not.toHaveClass(MORE_BELOW_MASK)
  })

  it('lets the mirror above the buttons give way and scroll, with its payload a tab stop, on an override card', async () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(longCard()) })
    const payload = await findPayload()
    const mirror = screen.getByTestId('approval-ghost-scroll')
    expect(mirror).toHaveClass('min-h-0', 'overflow-y-auto')
    expect(mirror.parentElement).toHaveClass('flex', 'flex-col', 'min-h-0')
    expect(mirror.contains(screen.getByTestId('approval-actions-row'))).toBe(false)
    // The arrow keys on the mirror never reach the payload's own scroller, so the payload takes focus itself.
    expect(mirror.contains(payload)).toBe(true)
    expect(payload).toHaveAttribute('tabindex', '0')
    // Its focus ring is drawn inside it: the clipped wrapper would hide one drawn outside.
    expect(payload).toHaveClass('focus-visible:outline-offset-[-2px]')
  })

  it('gives the mirror up first in a capped card, so the warning that holds the refused command keeps its room', async () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(longCard()) })
    await findPayload()
    expect(screen.getByTestId('approval-ghost-scroll').parentElement).toHaveClass('shrink-[999]')
    const card = screen.getByTestId('approval-card')
    for (let el: HTMLElement | null = screen.getByTestId('deny-override-warning'); el && el !== card; el = el.parentElement) {
      expect(el).not.toHaveClass('shrink-[999]')
    }
  })

  // An observer that delivers only when the test says so; heights come from stubbed offsetHeight.
  function installManualResizeObserver() {
    const watched: { target: Element; cb: ResizeObserverCallback; ro: ResizeObserver }[] = []
    class ManualResizeObserver {
      constructor(private cb: ResizeObserverCallback) {}
      observe(target: Element) { watched.push({ target, cb: this.cb, ro: this as unknown as ResizeObserver }) }
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', ManualResizeObserver)
    return (target: Element) => act(() => {
      for (const w of watched) if (w.target === target) w.cb([{ target } as unknown as ResizeObserverEntry], w.ro)
    })
  }

  // The probe, the mirror's wrapper and the card, each given an offsetHeight and fired.
  async function mountMirror() {
    const fire = installManualResizeObserver()
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(longCard()) })
    await findPayload()
    const mirror = screen.getByTestId('approval-ghost-scroll')
    const probe = screen.getByTestId('approval-ghost-probe')
    const wrapper = probe.parentElement!
    const card = screen.getByTestId('approval-card')
    const layout = (cap: number, cardH: number, wrapperH: number) => {
      Object.defineProperty(probe, 'offsetHeight', { configurable: true, value: cap })
      Object.defineProperty(card, 'offsetHeight', { configurable: true, value: cardH })
      Object.defineProperty(wrapper, 'offsetHeight', { configurable: true, value: wrapperH })
      fire(probe)
    }
    return { mirror, probe, wrapper, card, layout }
  }

  it('does not draw a mirror with no room for its title line and a row of details, and draws it again once it has', async () => {
    try {
      const { mirror, probe, wrapper, card, layout } = await mountMirror()
      expect(wrapper).toBe(mirror.parentElement)
      expect(probe).toHaveAttribute('aria-hidden', 'true')
      // The probe is as tall as the card's cap, or the room it reads is not the card's.
      expect(probe).toHaveClass(DOCK_CARD_CAP_H)
      expect(mirror).not.toHaveAttribute('data-cut')
      // Room = cap 300 - (card 300 - wrapper 71) = 71.
      layout(300, 300, 71)
      expect(mirror).toHaveAttribute('data-cut')
      expect(mirror).toHaveClass('hidden', 'peer')
      // The rule under the mirror goes with it, or it would underline an empty band.
      expect(mirror.nextElementSibling).toHaveClass('peer-[.hidden]:hidden')
      // A cut mirror comes back with 4 px to spare, not at the line it was cut at.
      layout(300, 300, 75)
      expect(mirror).toHaveAttribute('data-cut')
      layout(300, 300, 76)
      expect(mirror).not.toHaveAttribute('data-cut')
      expect(mirror).not.toHaveClass('hidden')
      // A drawn mirror stays down to the line.
      layout(300, 300, 72)
      expect(mirror).not.toHaveAttribute('data-cut')
      // Watched together, so a change of any of them is measured.
      layout(300, 300, 10)
      expect(mirror).toHaveAttribute('data-cut')
      expect(card).toHaveClass('group/card')
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('decides nothing while the probe has no height, as in a DOM that lays nothing out', async () => {
    try {
      const { mirror, layout } = await mountMirror()
      layout(0, 300, 0)
      expect(mirror).not.toHaveAttribute('data-cut')
      layout(300, 300, 10)
      layout(0, 300, 0)
      expect(mirror).toHaveAttribute('data-cut')
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('reads the same room whether the mirror is drawn or not, so the two states cannot chase each other', async () => {
    try {
      const { mirror, layout } = await mountMirror()
      // Drawn at 100 px in a capped card of 300; hidden, the wrapper is 0 and the card 100 shorter.
      layout(300, 300, 100)
      expect(mirror).not.toHaveAttribute('data-cut')
      layout(300, 200, 0)
      expect(mirror).not.toHaveAttribute('data-cut')
      layout(300, 300, 60)
      expect(mirror).toHaveAttribute('data-cut')
      layout(300, 240, 0)
      expect(mirror).toHaveAttribute('data-cut')
      // Heights are whole pixels, each rounded on its own: a room read as 71 drawn can read 72, 73 or 74 cut.
      for (const cutRoom of [72, 73, 74]) {
        layout(301, 301, 71)
        expect(mirror).toHaveAttribute('data-cut')
        layout(301, 301 - cutRoom, 0)
        expect(mirror).toHaveAttribute('data-cut')
      }
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('moves the title to the buttons row only while the mirror is cut, and drops the spacer then', async () => {
    try {
      await mountMirror()
      const row = screen.getByTestId('approval-actions-row')
      const title = row.querySelector('.hidden')!
      expect(title).not.toBeNull()
      expect(title).toHaveClass('group-has-[[data-cut]]/card:contents')
      expect(title.querySelector('svg')).not.toBeNull()
      const spacer = Array.from(row.children).find(el => el.classList.contains('flex-1'))
      expect(spacer).toHaveClass('group-has-[[data-cut]]/card:hidden')
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('leaves an ordinary approval card as it was: no cap, no scrolling mirror, no added tab stop', async () => {
    const state = longCard()
    const meta = (state.chat!.messages as unknown as { meta: Record<string, unknown> }[])[1].meta
    for (const key of Object.keys(meta)) if (key.startsWith('deny_override_')) delete meta[key]
    installManualResizeObserver()
    try {
      renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
      const payload = await findPayload()
      expect(payload).not.toHaveAttribute('tabindex')
      const mirror = screen.getByTestId('approval-ghost-scroll')
      expect(mirror).not.toHaveClass('overflow-y-auto')
      measureScroll(mirror, 200)
      expect(mirror).not.toHaveClass(MORE_BELOW_MASK)
      expect(screen.queryByTestId('approval-ghost-probe')).toBeNull()
      expect(document.querySelector('[data-cut]')).toBeNull()
      expect(screen.getByTestId('approval-actions-row').querySelector('.hidden')).toBeNull()
      expect(screen.getByTestId('approval-card')).not.toHaveClass(DOCK_CARD_MAX_H)
      expect(screen.getByTestId('approval-card')).not.toHaveClass('flex-col')
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
