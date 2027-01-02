/**
 * The desktop agent panel's approval card (`DesktopAgentApproval`): nothing in
 * it takes the focus, Allow and the security rule's scopes take no press for
 * `ARM_MS` after the card appears, moves, changes size or comes back into
 * view, Deny always takes one, and the security rule's card is titled by what
 * the rule protects and shows the chat's own warning, compact: that it has not
 * run, the whole command once and the rule's collapsed Details, then Deny and
 * Choose how to allow, which shows the two scopes in the card's own flow.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { ApprovalCard, ApprovalNotices, approvalSaid, type Approval } from './DesktopAgentApproval'
import { useFocusCarry } from './useFocusCarry'
import { edgeMask } from '../../components/chat-input/CuedScrollBox'
import { installInitialResizeObserver } from '../../test/initialResizeObserver'
import { ARM_MS, AWAY_ATTR } from '../../components/pressArm'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import { COMMAND_WRAP } from '../../components/chat-input/commandWrap'
import { CARD_BUTTON_TONE } from '../../components/compactCard'
import { DenyOverrideWarning, denyOverrideFamilyLine, denyOverrideSessionLabel } from '../../components/DenyOverrideDropdown'
import { formatRawCommand } from '../../utils/toolCallTitle'
import { i18nT } from '../../i18n/t'

const decide = vi.fn()
const setNotice = vi.fn()

function approvalOf(over: Partial<Record<string, unknown>> = {}): Approval {
  return {
    pendingApproval: { role: 'permission', content: '' },
    approvalLabel: 'Type “milk” in Notes',
    approvalSubmitting: false,
    approvalDenyRule: '',
    approvalDenyFamily: '',
    approvalDenyDetail: '',
    approvalDenyCommand: '',
    approvalNotice: null,
    approvalNoticeKind: 'status',
    handleApprovalAction: decide,
    setApprovalNotice: setNotice,
    ...over,
  } as unknown as Approval
}

function panelOf(over: Partial<{ stopping: boolean; cardsOpen: () => boolean }> = {}): DesktopAgentPanel {
  return { stopping: false, cardsOpen: () => true, ...over } as unknown as DesktopAgentPanel
}

const DENY_COMMAND = `rm -rf ~/Downloads/old-builds ${'&& rm -rf ~/Downloads/more '.repeat(12)}`.trim()
const DENY_RULE = {
  // As the chat labels a shell call: the request is the command.
  approvalLabel: `Running: ${DENY_COMMAND}`,
  approvalDenyRule: 'rm -rf .*',
  approvalDenyFamily: 'wipe',
  approvalDenyDetail: 'Blocks recursive force-deletion.',
  approvalDenyCommand: DENY_COMMAND,
}

/** How many times *words* appear in *el*'s text. */
const timesIn = (el: HTMLElement, words: string) => (el.textContent ?? '').split(words).length - 1

/** Renders the card in a holder that can carry the surface's away mark. */
function mount(approval = approvalOf(), panel = panelOf()) {
  const view = render(
    <div data-testid="holder">
      <ApprovalCard approval={approval} panel={panel} lead={<span data-testid="lead" />} />
    </div>,
  )
  return { ...view, card: () => screen.getByTestId('desktop-agent-approval') }
}

const after = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
const allow = () => screen.getByTestId('desktop-agent-allow')
/** The card's time ran out: its answers take a press. */
const armed = () => {
  after(ARM_MS)
  expect(screen.getByTestId('desktop-agent-approval')).toHaveAttribute('data-armed', 'true')
}

/** Make the boxes *clips* picks hold 400 px more than they show, as layout
 *  would (the DOM in tests has none). */
function clipBoxes(clips: (el: HTMLElement) => boolean) {
  const sh = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight')
  const ch = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight')
  Object.defineProperty(HTMLElement.prototype, 'scrollHeight', { configurable: true, get() { return clips(this) ? 496 : 0 } })
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get() { return clips(this) ? 96 : 0 } })
  // The edge hooks take their first measurement from the observer's first
  // delivery, as a browser makes it.
  installInitialResizeObserver()
  onTestFinished(() => {
    vi.unstubAllGlobals()
    if (sh) Object.defineProperty(HTMLElement.prototype, 'scrollHeight', sh)
    else delete (HTMLElement.prototype as { scrollHeight?: number }).scrollHeight
    if (ch) Object.defineProperty(HTMLElement.prototype, 'clientHeight', ch)
    else delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight
  })
}
const byTestId = (id: string) => (el: HTMLElement) => el.dataset?.testid === id

/** Lays the card's body out as a browser would: it holds `holds`, and the card
 *  has `room` for it and Deny's own row, 36 pt tall. *look*: the sizes are
 *  observed again. */
function laidOut(size: { holds: number; room: number }) {
  const body = byTestId('desktop-agent-approval-body')
  const foot = byTestId('desktop-agent-approval-foot')
  const footUp = () => (screen.queryByTestId('desktop-agent-approval-foot') ? 36 : 0)
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return body(this) ? size.holds : 0 })
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return body(this) ? Math.min(size.holds, size.room - footUp()) : 0 })
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return foot(this) ? 36 : 0 })
  const looks: (() => void)[] = []
  vi.stubGlobal('ResizeObserver', class { constructor(cb: () => void) { looks.push(cb) } observe() {} unobserve() {} disconnect() {} })
  onTestFinished(() => { vi.unstubAllGlobals() })
  return { size, look: () => act(() => { for (const cb of looks) cb() }) }
}

/** At rest *box* says more lies below and fades its foot; scrolled to its
 *  end it says more lies above and fades its top instead. */
function cuesEachWay(box: HTMLElement) {
  expect(box).toHaveAttribute('data-more-below')
  expect(box).not.toHaveAttribute('data-more-above')
  expect(box.className).toContain(edgeMask({ top: false, bottom: true }))
  act(() => { box.scrollTop = 400; fireEvent.scroll(box) })
  expect(box).not.toHaveAttribute('data-more-below')
  expect(box).toHaveAttribute('data-more-above')
  expect(box.className).toContain(edgeMask({ top: true, bottom: false }))
  expect(box.className).not.toContain(edgeMask({ top: false, bottom: true }))
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  decide.mockReset()
  setNotice.mockReset()
})

describe('DesktopAgentApproval: the card', () => {
  it('arms for the arm\'s own ARM_MS, held while the surface keeps the face out of view', () => {
    expect(ARM_MS).toBe(500)
    expect(AWAY_ATTR).toBe('data-away')
  })

  it('takes no focus when it comes, and an Enter then allows nothing', () => {
    mount()
    expect(document.activeElement).toBe(document.body)
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Enter', code: 'Enter' })
    armed()
    fireEvent.keyDown(document.body, { key: 'Enter', code: 'Enter' })
    expect(decide).not.toHaveBeenCalled()
  })

  it('shows the request in full, the Stop in the slot, then Deny and Allow', () => {
    const { card } = mount()
    const request = screen.getByTestId('desktop-agent-approval-request')
    expect(request).toHaveTextContent('Type “milk” in Notes')
    expect(request.className).not.toMatch(/truncate|line-clamp/)
    expect(within(card()).getByTestId('lead')).toBeInTheDocument()
    expect(card()).toHaveAttribute('data-deny-override', 'false')
    expect(within(card()).getAllByRole('button').map(b => b.textContent)).toEqual(['Deny', 'Allow'])
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('a long request is in the one box that scrolls, over its answers; the head row holds Stop and no words', () => {
    mount(approvalOf({ approvalLabel: `Running: ${'cat ~/Notes/groceries.md >> ~/Notes/archive.md && '.repeat(40)}true` }))
    const request = screen.getByTestId('desktop-agent-approval-request')
    const body = screen.getByTestId('desktop-agent-approval-body')
    // Never cut, and no box of its own: the body is its scroll and the answers'.
    expect(request.textContent?.endsWith('true')).toBe(true)
    expect(request.className).not.toMatch(/truncate|line-clamp|max-h|overflow/)
    expect(body).toContainElement(request)
    expect(body).toContainElement(allow())
    expect(body).toHaveClass('min-h-0', 'overflow-y-auto')
    const head = screen.getByTestId('desktop-agent-approval-head')
    expect(head).toHaveClass('h-(--da-row)', 'shrink-0')
    expect(head).toHaveTextContent(within(head).getByTestId('lead').textContent ?? '')
  })

  it('a body the window cuts off fades its foot, so Deny and Allow below it are never out of mind', () => {
    clipBoxes(byTestId('desktop-agent-approval-body'))
    mount()
    cuesEachWay(screen.getByTestId('desktop-agent-approval-body'))
  })

  it('a request taller than the card keeps Deny in view under the scroll, and Allow at its end', () => {
    clipBoxes(byTestId('desktop-agent-approval-body'))
    const { card } = mount()
    const body = screen.getByTestId('desktop-agent-approval-body')
    expect(card()).toHaveAttribute('data-too-tall', 'true')
    expect(body).toContainElement(allow())
    expect(body).not.toContainElement(screen.getByTestId('desktop-agent-deny'))
    expect(screen.getByTestId('desktop-agent-approval-foot')).toHaveClass('shrink-0')
    expect(screen.getAllByTestId('desktop-agent-deny')).toHaveLength(1)
    // Until the end is in view, words beside Deny say where the way to allow is.
    const foot = screen.getByTestId('desktop-agent-approval-foot')
    expect(within(foot).getByTestId('desktop-agent-allow-at-end')).toHaveTextContent(i18nT('desktopAgent.panel.allow_at_end'))
    act(() => { body.scrollTop = 400; fireEvent.scroll(body) })
    expect(screen.queryByTestId('desktop-agent-allow-at-end')).toBeNull()
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(decide).toHaveBeenCalledWith('rejected')
  })

  it('so does a security rule\'s card, with Choose how to allow at the end of the scroll', () => {
    clipBoxes(byTestId('desktop-agent-approval-body'))
    mount(approvalOf(DENY_RULE))
    const body = screen.getByTestId('desktop-agent-approval-body')
    expect(body).toContainElement(screen.getByTestId('deny-override-trigger'))
    expect(screen.getByTestId('desktop-agent-approval-foot')).toContainElement(screen.getByTestId('desktop-agent-deny'))
  })

  it('Deny goes back beside Allow only once the request got shorter and fits', () => {
    const { size, look } = laidOut({ holds: 200, room: 150 })
    const { card } = mount()
    expect(card()).toHaveAttribute('data-too-tall', 'true')
    // The row without Deny in it is shorter, and the rest would now fit: it stays.
    size.holds = 200
    size.room = 210
    look()
    expect(card()).toHaveAttribute('data-too-tall', 'true')
    size.holds = 90
    look()
    expect(card()).toHaveAttribute('data-too-tall', 'false')
    expect(screen.getByTestId('desktop-agent-approval-body')).toContainElement(screen.getByTestId('desktop-agent-deny'))
  })

  it('the second click of a double-click on Allow, whose failure moved Deny under it, denies nothing', () => {
    clipBoxes(byTestId('desktop-agent-approval-body'))
    mount()
    after(ARM_MS)
    const click = (el: HTMLElement, detail: number) => { fireEvent.mouseDown(el, { detail }); fireEvent.mouseUp(el, { detail }); fireEvent.click(el, { detail }) }
    click(allow(), 1)
    expect(decide).toHaveBeenCalledWith('approved')
    const deny = screen.getByTestId('desktop-agent-deny')
    click(deny, 2)
    expect(decide).toHaveBeenCalledTimes(1)
    click(deny, 1)
    expect(decide).toHaveBeenLastCalledWith('rejected')
  })

  it('a Deny that has the keys as it changes its row has them there too', async () => {
    const { size, look } = laidOut({ holds: 100, room: 150 })
    function InPanel() {
      const keys = useFocusCarry(() => {})
      return <div data-card="approval" {...keys.handlers}><ApprovalCard approval={approvalOf()} panel={panelOf()} /></div>
    }
    render(<InPanel />)
    const before = screen.getByTestId('desktop-agent-deny')
    act(() => { before.focus() })
    size.holds = 400
    look()
    await act(async () => {})
    const after = screen.getByTestId('desktop-agent-deny')
    expect(after).not.toBe(before)
    expect(screen.getByTestId('desktop-agent-approval-foot')).toContainElement(after)
    expect(document.activeElement).toBe(after)
  })

  it('a body that fits says nothing is past its edges', () => {
    mount()
    const box = screen.getByTestId('desktop-agent-approval-body')
    expect(box).not.toHaveAttribute('data-more-below')
    expect(box).not.toHaveAttribute('data-more-above')
    expect(box.className).not.toMatch(/mask-image/)
  })

  it('spans the face, so Deny and Allow stay at its right end when a notice widens it', () => {
    const { card } = mount()
    // No width of its own: it takes the face's, at least 240 and at most the face's widest.
    expect(card()).toHaveClass('min-w-[min(240px,var(--da-room-w,240px))]', 'max-w-full')
    expect(card()).not.toHaveClass('w-max')
    const answers = screen.getByTestId('desktop-agent-deny').parentElement!
    expect(answers).toHaveClass('justify-end')
    // The answers' row is the body's own, under the box its edge cue watches.
    expect(answers.parentElement?.parentElement).toBe(screen.getByTestId('desktop-agent-approval-body'))
  })

  it('Allow ignores a press for ARM_MS after the card appears, and shows that it waits', () => {
    const { card } = mount()
    expect(allow()).toHaveAttribute('aria-disabled', 'true')
    expect(allow()).not.toBeDisabled()
    expect(card()).toHaveAttribute('data-armed', 'false')
    fireEvent.click(allow())
    after(ARM_MS - 1)
    fireEvent.click(allow())
    expect(decide).not.toHaveBeenCalled()
    after(1)
    expect(allow()).not.toHaveAttribute('aria-disabled')
    expect(card()).toHaveAttribute('data-armed', 'true')
    fireEvent.click(allow())
    expect(decide).toHaveBeenCalledExactlyOnceWith('approved')
  })

  it('Deny takes a press at once', () => {
    mount()
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(decide).toHaveBeenCalledExactlyOnceWith('rejected')
  })

  it.each([
    ['moves', { left: 0, top: 24, width: 248, height: 76 }],
    ['changes size', { left: 0, top: 0, width: 300, height: 92 }],
  ])('Allow ignores a press for ARM_MS after the card %s', (_, box) => {
    mount()
    armed()
    // What is in the card moves with it.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ ...box, right: box.left + box.width, bottom: box.top + box.height, x: box.left, y: box.top, toJSON: () => ({}) } as DOMRect)
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(allow()).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(allow())
    after(ARM_MS - 1)
    fireEvent.click(allow())
    expect(decide).not.toHaveBeenCalled()
    after(1)
    fireEvent.click(allow())
    expect(decide).toHaveBeenCalledExactlyOnceWith('approved')
  })

  it('Allow ignores a press after the window moved on the screen with nothing reporting it, and for ARM_MS after that press, with no dimming', () => {
    const { card } = mount()
    armed()
    // The shell places the window again (`setBounds`): the same size at a new
    // place on the screen, with no resize event and no render.
    const own = Object.getOwnPropertyDescriptor(window, 'screenX')
    Object.defineProperty(window, 'screenX', { configurable: true, get: () => 140 })
    try {
      fireEvent.click(allow())
      expect(decide).not.toHaveBeenCalled()
      // The press found the move itself: Allow keeps its look, so the
      // refused press never reads as one that went through and waits.
      expect(allow()).not.toHaveAttribute('aria-disabled')
      expect(card()).toHaveAttribute('data-armed', 'true')
      expect(allow().parentElement).toHaveAttribute('data-armed', 'true')
      after(ARM_MS - 1)
      fireEvent.click(allow())
      expect(decide).not.toHaveBeenCalled()
      expect(card()).toHaveAttribute('data-armed', 'true')
      after(1)
      fireEvent.click(allow())
      expect(decide).toHaveBeenCalledExactlyOnceWith('approved')
    } finally {
      if (own) Object.defineProperty(window, 'screenX', own)
      else delete (window as { screenX?: number }).screenX
    }
  })

  it('Allow ignores a press while the face is out of view, and for ARM_MS once it is back', async () => {
    mount()
    const holder = screen.getByTestId('holder')
    await act(async () => { holder.setAttribute(AWAY_ATTR, '') })
    after(ARM_MS * 3)
    fireEvent.click(allow())
    expect(decide).not.toHaveBeenCalled()
    await act(async () => { holder.removeAttribute(AWAY_ATTR) })
    after(ARM_MS - 1)
    fireEvent.click(allow())
    expect(decide).not.toHaveBeenCalled()
    after(1)
    fireEvent.click(allow())
    expect(decide).toHaveBeenCalledExactlyOnceWith('approved')
  })

  it('from the person\'s Stop on, both answers are disabled', () => {
    mount(approvalOf(), panelOf({ stopping: true }))
    after(ARM_MS)
    expect(allow()).toBeDisabled()
    expect(screen.getByTestId('desktop-agent-deny')).toBeDisabled()
  })

  it('a press the panel holds closed sends nothing, armed or not', () => {
    mount(approvalOf(), panelOf({ cardsOpen: () => false }))
    armed()
    fireEvent.click(allow())
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(decide).not.toHaveBeenCalled()
  })
})

describe('DenyOverrideWarning: the chat\'s card and the panel\'s compact one', () => {
  const props = { rule: 'rm -rf .*', family: 'wipe', detail: 'Blocks recursive force-deletion.', command: DENY_COMMAND }

  it('says what the rule protects and names the command in the chat, and leaves both to the panel\'s card when compact', () => {
    const { unmount } = render(<DenyOverrideWarning {...props} />)
    expect(screen.getByTestId('deny-override-protects')).toHaveTextContent(denyOverrideFamilyLine('wipe'))
    expect(screen.getByTestId('deny-override-command')).toHaveTextContent(i18nT('components.denyOverride.command_label'))
    expect(screen.getByRole('region')).toHaveClass('max-h-[30vh]')
    unmount()
    render(<DenyOverrideWarning {...props} compact className="pl-18" />)
    const warning = screen.getByRole('alert')
    expect(warning).toHaveClass('pl-18')
    expect(screen.queryByTestId('deny-override-protects')).toBeNull()
    expect(screen.getByTestId('deny-override-command')).not.toHaveTextContent(i18nT('components.denyOverride.command_label'))
    expect(screen.getByRole('region', { name: i18nT('components.denyOverride.command_label') })).not.toHaveClass('max-h-24')
    // The rest is the same in both: that it has not run, and the Details.
    expect(warning).toHaveTextContent(i18nT('components.denyOverride.not_run'))
    expect(screen.getByTestId('deny-override-details')).toHaveTextContent(i18nT('components.denyOverride.rule_label', { rule: props.rule }))
  })

  it('a long command in the chat\'s box fades no edge: it stays as main draws it', () => {
    const label = i18nT('components.denyOverride.command_label')
    clipBoxes(el => el.getAttribute('role') === 'region' && el.getAttribute('aria-label') === label)
    render(<DenyOverrideWarning {...props} />)
    const chat = screen.getByRole('region', { name: label })
    expect(chat).not.toHaveAttribute('data-more-below')
    expect(chat).not.toHaveAttribute('data-more-above')
    expect(chat.className).not.toContain(edgeMask({ top: false, bottom: true }))
    act(() => { chat.scrollTop = 400; fireEvent.scroll(chat) })
    expect(chat).not.toHaveAttribute('data-more-above')
    expect(chat.className).not.toContain(edgeMask({ top: true, bottom: false }))
  })
})

describe('DesktopAgentApproval: a security rule', () => {
  it('is the 352 pt card titled by what the rule protects, then the chat\'s warning that it has not run, as an alert', () => {
    const { card } = mount(approvalOf(DENY_RULE))
    expect(card()).toHaveAttribute('data-deny-override', 'true')
    expect(card()).toHaveClass('w-88')
    const title = screen.getByTestId('desktop-agent-approval-request')
    expect(title).toHaveTextContent(denyOverrideFamilyLine('wipe'))
    expect(title).toHaveClass('text-warn-text')
    const warning = screen.getByRole('alert')
    expect(warning).toBe(screen.getByTestId('deny-override-warning'))
    expect(warning).toHaveTextContent(i18nT('components.denyOverride.not_run'))
    // The family line once, in the title: the warning does not say it again.
    expect(within(warning).queryByTestId('deny-override-protects')).toBeNull()
    expect(timesIn(card(), denyOverrideFamilyLine('wipe'))).toBe(1)
  })

  it('with no command to show, names the call under its title, so the card still says what it asks', () => {
    const call = 'Tool: Delete files in Finder'
    const { card } = mount(approvalOf({ ...DENY_RULE, approvalLabel: call, approvalDenyCommand: '' }))
    const title = screen.getByTestId('desktop-agent-approval-request')
    expect(title).toHaveTextContent(denyOverrideFamilyLine('wipe'))
    expect(within(title).getByTestId('desktop-agent-approval-call')).toHaveTextContent(call)
    expect(screen.queryByTestId('deny-override-command')).toBeNull()
    expect(timesIn(card(), call)).toBe(1)
  })

  it('with its command in the box, names no call under its title', () => {
    mount(approvalOf(DENY_RULE))
    expect(screen.queryByTestId('desktop-agent-approval-call')).toBeNull()
  })

  it('shows the command once only, in its box: the title does not repeat it', () => {
    const { card } = mount(approvalOf(DENY_RULE))
    expect(screen.getByTestId('desktop-agent-approval-request')).not.toHaveTextContent(DENY_COMMAND)
    expect(timesIn(card(), DENY_COMMAND)).toBe(1)
    expect(within(screen.getByTestId('deny-override-command')).getByRole('region')).toHaveTextContent(DENY_COMMAND)
    // Its name is the region's, not a second visible line.
    expect(timesIn(card(), i18nT('components.denyOverride.command_label'))).toBe(0)
  })

  it('shows the command whole in a named region, so that the way to allow it comes after all of it', () => {
    clipBoxes(byTestId('desktop-agent-approval-body'))
    const { card } = mount(approvalOf({ ...DENY_RULE, approvalIsShell: true, approvalToolInput: JSON.stringify({ command: DENY_COMMAND, cwd: '/tmp/other' }) }))
    const command = screen.getByRole('region', { name: i18nT('components.denyOverride.command_label') })
    expect(command).toHaveTextContent(DENY_COMMAND)
    // A line breaks between words, and inside one only when it is longer than the line.
    expect(command).toHaveClass('whitespace-pre-wrap', ...COMMAND_WRAP.split(' '), 'font-mono')
    expect(command).not.toHaveClass('break-all')
    expect(command).toHaveAttribute('tabindex', '0')
    const boxes = within(card()).getAllByRole('region')
    expect(boxes).toHaveLength(2)
    for (const box of boxes) expect(box.className).not.toMatch(/max-h|truncate|line-clamp|overflow-hidden/)
    const choose = screen.getByTestId('deny-override-trigger')
    expect(screen.getByTestId('desktop-agent-approval-body')).toContainElement(choose)
    for (const box of boxes) expect(box.compareDocumentPosition(choose) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByTestId('desktop-agent-allow-at-end')).toHaveTextContent(i18nT('desktopAgent.panel.allow_at_end'))
  })

  it('keeps the rule\'s Details after the command, collapsed: its description and its id', () => {
    mount(approvalOf(DENY_RULE))
    const details = screen.getByTestId('deny-override-details')
    expect(details.tagName).toBe('DETAILS')
    expect(details).not.toHaveAttribute('open')
    expect(details.querySelector('summary')).toHaveTextContent(i18nT('components.denyOverride.details'))
    expect(within(details).getByTestId('deny-override-detail')).toHaveTextContent(DENY_RULE.approvalDenyDetail)
    expect(details).toHaveTextContent(i18nT('components.denyOverride.rule_label', { rule: DENY_RULE.approvalDenyRule }))
    const command = screen.getByTestId('deny-override-command')
    expect(command.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('has two controls in its row, Deny and Choose how to allow, which only shows the scopes, in the card under the command', () => {
    const { card } = mount(approvalOf(DENY_RULE))
    expect(screen.queryByTestId('desktop-agent-allow')).toBeNull()
    const buttons = within(card()).getAllByRole('button')
    expect(buttons.map(b => b.getAttribute('data-testid'))).toEqual(['desktop-agent-deny', 'deny-override-trigger'])
    const trigger = buttons[1]
    expect(trigger).not.toHaveAttribute('aria-haspopup')
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
    expect(trigger).toHaveTextContent(i18nT('components.denyOverride.override'))
    expect(buttons[0].parentElement).toBe(trigger.parentElement)
    after(ARM_MS)
    fireEvent.click(trigger)
    expect(decide).not.toHaveBeenCalled()
    expect(trigger).toHaveAttribute('aria-expanded', 'true')
    const scopes = screen.getByTestId('deny-override-scopes')
    expect(trigger).toHaveAttribute('aria-controls', scopes.id)
    // In the card's own flow after the command, never a menu over it.
    expect(card().contains(scopes)).toBe(true)
    expect(screen.queryByRole('menu')).toBeNull()
    expect(screen.getByTestId('deny-override-command').compareDocumentPosition(scopes) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // Each scope in full: the session's says how far it reaches, and wraps.
    const rows = within(scopes).getAllByRole('button')
    expect(rows.map(row => row.textContent)).toEqual([i18nT('components.denyOverride.allow_once'), denyOverrideSessionLabel('wipe')])
    for (const row of rows) {
      expect(row).toHaveClass('w-full', 'break-words')
      expect(row.className).not.toMatch(/truncate|line-clamp|whitespace-nowrap|overflow-hidden/)
    }
    fireEvent.click(trigger)
    expect(screen.queryByTestId('deny-override-scopes')).toBeNull()
    expect(decide).not.toHaveBeenCalled()
  })

  it.each([
    ['Allow once', 'deny_override_once'],
    ['Allow for this session', 'deny_override_session'],
  ])('%s takes no press for ARM_MS once the scopes grow the card, then sends its decision', (label, action) => {
    const { card } = mount(approvalOf(DENY_RULE))
    armed()
    // The scopes make the card taller, as they do in the panel.
    vi.spyOn(card(), 'getBoundingClientRect').mockImplementation(() => {
      const height = screen.queryByTestId('deny-override-scopes') ? 260 : 180
      return { left: 0, top: 0, width: 340, height, right: 340, bottom: height, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
    })
    fireEvent.click(screen.getByTestId('deny-override-trigger'))
    const row = () => within(screen.getByTestId('deny-override-scopes')).getAllByRole('button').find(r => r.textContent?.startsWith(label))!
    expect(row()).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(row())
    after(ARM_MS - 1)
    fireEvent.click(row())
    expect(decide).not.toHaveBeenCalled()
    after(1)
    expect(row()).not.toHaveAttribute('aria-disabled')
    fireEvent.click(row())
    expect(decide).toHaveBeenCalledExactlyOnceWith(action)
  })

  it('Deny takes a press at once, and the Stop disables both controls', () => {
    const { unmount } = mount(approvalOf(DENY_RULE))
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(decide).toHaveBeenCalledExactlyOnceWith('rejected')
    unmount()
    mount(approvalOf(DENY_RULE), panelOf({ stopping: true }))
    for (const id of ['desktop-agent-deny', 'deny-override-trigger']) expect(screen.getByTestId(id)).toBeDisabled()
  })
})

describe('DesktopAgentApproval: what the chat warns about', () => {
  const WHY = 'Deletes the bucket and everything in it.'
  const COMMAND = 'aws s3 rb s3://photos --force'
  const SHELL = { approvalLabel: COMMAND, approvalIsShell: true, approvalFullCommand: COMMAND, approvalToolInput: '' }

  it.each([
    ['outside Trust, the gateway\'s word for the call', { approvalSoftConfirm: true, approvalSoftConfirmWhy: WHY }, 'components.softConfirm.high_risk', WHY],
    ['under Trust, the scopes a yes covers', { approvalSessionAllow: 'aws s3 rb' }, 'components.softConfirm.high_risk_session', ''],
  ])('a cloud command that cannot be undone says so over its answers, and its Allow is outlined: %s', (_when, extra, key, why) => {
    const { card } = mount(approvalOf({ ...SHELL, ...extra }))
    const risk = within(card()).getByRole('alert')
    expect(risk).toHaveTextContent(i18nT(key))
    if (why) expect(risk).toHaveTextContent(why)
    // The line says what Allow once lets run, so outside Trust the button has that name.
    if (why) expect(allow()).toHaveTextContent(i18nT('components.chatInput.allow_once'))
    expect(risk.compareDocumentPosition(allow()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(allow().className).not.toMatch(/bg-accent(?!-)/)
    expect(allow()).toHaveClass(...CARD_BUTTON_TONE.split(' '))
    armed()
    fireEvent.click(allow())
    expect(decide).toHaveBeenCalledExactlyOnceWith('approved')
  })

  it('any other call has no such line and the filled Allow', () => {
    const { card } = mount(approvalOf(SHELL))
    expect(within(card()).queryByRole('alert')).toBeNull()
    expect(allow().className).toMatch(/bg-accent(?!-)/)
  })

  it('a security rule\'s card keeps the rule\'s own warning alone', () => {
    const { card } = mount(approvalOf({ ...DENY_RULE, approvalSoftConfirm: true, approvalSoftConfirmWhy: WHY }))
    expect(within(card()).queryByTestId('desktop-agent-approval-risk')).toBeNull()
    expect(within(card()).getAllByRole('alert')).toHaveLength(1)
  })

  it.each([
    ['its title is the agent\'s own words for it', { approvalLabel: 'Tidy up the photos' }, COMMAND],
    ['its title only holds it', { approvalLabel: 'Inspect project details', approvalFullCommand: 'ls', approvalToolInput: '{"command":"ls"}' }, 'ls'],
    ['its title is that command', { approvalLabel: COMMAND }, null],
    ['the gateway withheld it, as its input', { approvalLabel: 'Tidy up the photos', approvalFullCommand: '', approvalToolInput: 'aws s3 rb [withheld]' }, 'aws s3 rb [withheld]'],
  ])('a shell call shows the command its yes runs when %s', (_when, extra, shown) => {
    const { card } = mount(approvalOf({ ...SHELL, ...extra }))
    const box = within(card()).queryByRole('region')
    expect(box?.textContent ?? null).toBe(shown)
  })

  it('the agent\'s own reason is no argument: left out, with no box when nothing else is left, and two boxes say which is which', () => {
    const purpose = 'Tidy up the photos'
    const call = (extra: Record<string, string>) => approvalOf({ ...SHELL, approvalLabel: purpose, approvalPurpose: purpose, approvalToolInput: JSON.stringify({ command: COMMAND, __tool_use_purpose: purpose, ...extra }) })
    const names = [i18nT('components.chatInput.approval_command_key'), i18nT('components.chatInput.approval_input_label')]
    const one = mount(call({}))
    expect(within(one.card()).getAllByRole('region').map(el => el.textContent)).toEqual([COMMAND])
    expect(within(one.card()).queryByText(names[0])).toBeNull()
    one.unmount()
    const two = mount(call({ cwd: '/tmp/other' }))
    expect(within(two.card()).getAllByRole('region').map(el => el.textContent)).toEqual([COMMAND, '{"cwd":"/tmp/other"}'])
    for (const name of names) expect(within(two.card()).getByText(name)).toBeInTheDocument()
    expect(timesIn(two.card(), purpose)).toBe(1)
  })

  it('so does a security rule\'s card, under the rule\'s own warning', () => {
    const { card } = mount(approvalOf({ ...DENY_RULE, approvalIsShell: true, approvalToolInput: JSON.stringify({ command: DENY_COMMAND, cwd: '/tmp/other', description: 'Tidy up' }) }))
    expect(within(card()).getByTestId('desktop-agent-approval-description').textContent).toBe('Agent says: Tidy up')
    expect(within(card()).getByRole('region', { name: i18nT('components.chatInput.approval_input_label') }).textContent).toBe('{"cwd":"/tmp/other"}')
    expect(timesIn(card(), DENY_COMMAND)).toBe(1)
  })

  it('a title that is the command keeps its spaces', () => {
    mount(approvalOf({ ...SHELL, approvalLabel: 'rm "a  b"', approvalFullCommand: 'rm "a  b"' }))
    expect(screen.getByTestId('desktop-agent-approval-request')).toHaveClass('whitespace-pre-wrap')
    expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('rm "a  b"')
  })

  it('a shell call shows what else it carries, a working directory say, whether or not its title holds the command', () => {
    const { card } = mount(approvalOf({ ...SHELL, approvalToolInput: JSON.stringify({ command: COMMAND, cwd: '/tmp/other' }) }))
    expect(within(card()).queryByRole('region', { name: i18nT('components.chatInput.approval_command_key') })).toBeNull()
    expect(within(card()).getByRole('region', { name: i18nT('components.chatInput.approval_input_label') }).textContent).toBe('{"cwd":"/tmp/other"}')
  })

  it('the first use of an AWS account shows the gateway\'s text, which names it', () => {
    const text = 'Account ending 3333\nRole ReadOnly'
    const { card } = mount(approvalOf({ pendingApproval: { role: 'permission', content: '', meta: { aws_first_use: '1' } }, approvalLabel: 'Use AWS', approvalToolInput: text }))
    expect(within(card()).getByRole('region', { name: 'Use AWS' }).textContent).toBe(text)
  })

  const FLAGGED = { approvalToolInput: '{"text":"See you at six."}', pendingApproval: { role: 'permission', content: '', meta: { safety_flagged: '1', safety_flag_reason: 'It sends a message.' } } }

  it('a call the safety check flagged says why and with what it acts, also to a screen reader', () => {
    const plain = mount(approvalOf({ approvalToolInput: '{"text":"See you at six."}' }))
    expect(within(plain.card()).queryByTestId('safety-flag')).toBeNull()
    expect(within(plain.card()).queryByRole('region')).toBeNull()
    plain.unmount()
    const { card } = mount(approvalOf(FLAGGED))
    expect(within(card()).getByTestId('safety-flag').textContent).toBe('Flagged: It sends a message.')
    expect(within(card()).getByRole('region', { name: i18nT('components.chatInput.approval_input_label') }).textContent).toBe('{"text":"See you at six."}')
    expect(approvalSaid(approvalOf(FLAGGED))).toMatch(/ Flagged: It sends a message\.$/)
  })

  it('a sub-agent\'s flagged call, which comes with no reason, says that it was flagged and with what it acts', () => {
    const call = approvalOf({ ...FLAGGED, pendingApproval: { role: 'permission', content: '', meta: { registry: 'coordinator', safety_flagged: '1' } } })
    const { card } = mount(call)
    expect(within(card()).getByTestId('safety-flag').textContent).toBe("Kiro's safety check flagged this step.")
    expect(within(card()).getByRole('region', { name: i18nT('components.chatInput.approval_input_label') }).textContent).toBe('{"text":"See you at six."}')
    expect(approvalSaid(call)).toMatch(/ Kiro's safety check flagged this step\.$/)
  })

  it('a flagged call titled in the agent\'s own words still names what is done', () => {
    const own = { approvalLabel: 'Write to Dana', approvalPurpose: 'Write to Dana', approvalLabelRaw: 'Computer type text' }
    const { card } = mount(approvalOf({ ...FLAGGED, ...own }))
    expect(card()).toHaveTextContent('Computer type text')
    expect(approvalSaid(approvalOf({ ...FLAGGED, ...own }))).toContain('Computer type text')
  })

  describe('a flagged command too long for a title', () => {
    const LONG = 'truncate -s 0 /srv/garden/notes/2026/spring/garden-notes.txt && mktemp /srv/garden/notes/2026/ran.XXXXXX'
    const WORDS = 'Run the next command of the note'
    const flagged = (args: Record<string, unknown> = {}, extra = {}) => approvalOf({
      ...SHELL, approvalLabel: formatRawCommand(LONG), approvalFullCommand: LONG, approvalToolInput: JSON.stringify({ command: LONG, ...args }),
      pendingApproval: { role: 'permission', content: '', meta: { safety_flagged: '1', safety_flag_reason: 'It empties a file.' } }, ...extra,
    })
    const input = (el: HTMLElement) => within(el).queryByRole('region', { name: i18nT('components.chatInput.approval_input_label') })

    it('says that a command runs, then why it was flagged, then the command, once', () => {
      const { card } = mount(flagged())
      const title = screen.getByTestId('desktop-agent-approval-request')
      const why = within(card()).getByTestId('safety-flag')
      const box = within(card()).getByRole('region')
      expect(title.textContent).toBe('Run a command')
      expect(box.textContent).toBe(LONG)
      expect(timesIn(card(), 'truncate -s 0')).toBe(1)
      expect(title.compareDocumentPosition(why) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(why.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      // A screen reader hears which command as the card comes, as before.
      expect(approvalSaid(flagged())).toBe(`${formatRawCommand(LONG)} Flagged: It empties a file.`)
    })

    it('shows the command whole, so that Allow comes after all of it', () => {
      clipBoxes(byTestId('desktop-agent-approval-body'))
      const { card, unmount } = mount(flagged({ cwd: '/tmp/other' }))
      for (const box of within(card()).getAllByRole('region')) expect(box).not.toHaveClass('max-h-24')
      const body = screen.getByTestId('desktop-agent-approval-body')
      const [command] = within(card()).getAllByRole('region')
      expect(body).toContainElement(allow())
      expect(command.compareDocumentPosition(allow()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(screen.getByTestId('desktop-agent-allow-at-end')).toHaveTextContent(i18nT('desktopAgent.panel.allow_at_end'))
      unmount()
      // A call that nobody warned of keeps its box short.
      const plain = mount(flagged({}, { pendingApproval: { role: 'permission', content: '', meta: {} } }))
      expect(within(plain.card()).getByRole('region')).toHaveClass('max-h-24')
    })

    it('says why once more over Allow, in a line of its own, where the reason above is out of sight', () => {
      const { card, unmount } = mount(flagged())
      expect(within(card()).queryByTestId('desktop-agent-approval-flag-again')).toBeNull()
      unmount()
      clipBoxes(byTestId('desktop-agent-approval-body'))
      const tall = mount(flagged())
      const again = within(tall.card()).getByTestId('desktop-agent-approval-flag-again')
      expect(again).toHaveTextContent('Flagged: It empties a file.')
      expect(again).toHaveClass('w-full', 'truncate')
      expect(again.parentElement).toContainElement(allow())
      tall.unmount()
      const plain = mount(flagged({}, { pendingApproval: { role: 'permission', content: '', meta: {} } }))
      expect(within(plain.card()).queryByTestId('desktop-agent-approval-flag-again')).toBeNull()
    })

    it('a short box fades the edge that hides more of its command, so a cut at a newline never reads as its end', () => {
      clipBoxes(el => el.getAttribute('role') === 'region')
      const { card } = mount(flagged({}, { pendingApproval: { role: 'permission', content: '', meta: {} } }))
      cuesEachWay(within(card()).getByRole('region'))
    })

    it('a screen reader hears the start of a command of many lines, then why it was flagged', () => {
      const script = `cat > /srv/garden/notes/plan.txt <<EOF\n${'water the beans\n'.repeat(40)}EOF`
      const call = flagged({}, { approvalLabel: script, approvalFullCommand: script, approvalToolInput: JSON.stringify({ command: script }) })
      expect(approvalSaid(call)).toBe(`${formatRawCommand(script)} Flagged: It empties a file.`)
      expect(approvalSaid(call)).not.toContain('water the beans')
    })

    it('a flag that comes with no reason stands there too', () => {
      const { card } = mount(flagged({}, { pendingApproval: { role: 'permission', content: '', meta: { registry: 'coordinator', safety_flagged: '1' } } }))
      const why = within(card()).getByTestId('safety-flag')
      expect(why.textContent).toBe(i18nT('components.safetyFlag.flagged'))
      expect(why.compareDocumentPosition(within(card()).getByRole('region')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })

    it.each([
      ['the whole command as the request\'s title', LONG, LONG],
      ['a short command of two lines', 'ls\nrm notes.txt', 'ls\nrm notes.txt'],
    ])('says so too with %s', (_what, label, command) => {
      const { card } = mount(flagged({}, { approvalLabel: label, approvalFullCommand: command, approvalToolInput: JSON.stringify({ command }) }))
      expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('Run a command')
      expect(within(card()).getByRole('region').textContent).toBe(command)
    })

    it('and when the gateway took a credential out of the command, so that its arguments show it', () => {
      const command = `${LONG} --token [REDACTED]`
      const { card } = mount(flagged({}, { approvalLabel: formatRawCommand(command), approvalFullCommand: '', approvalToolInput: JSON.stringify({ command }) }))
      expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('Run a command')
      expect(input(card())?.textContent).toBe(JSON.stringify({ command }))
      expect(timesIn(card(), 'truncate -s 0')).toBe(1)
    })

    it('a rule\'s card says to a screen reader what the rule protects', () => {
      const denied = approvalOf({ ...SHELL, ...DENY_RULE, approvalLabel: formatRawCommand(DENY_COMMAND), approvalFullCommand: DENY_COMMAND })
      expect(approvalSaid(denied)).toContain(denyOverrideFamilyLine('wipe'))
    })

    it('says what the agent calls it in plain text after the command, with no box for that alone', () => {
      const { card } = mount(flagged({ description: `${WORDS}\u202e` }))
      const said = within(card()).getByTestId('desktop-agent-approval-description')
      expect(said.textContent).toBe(`Agent says: ${WORDS}[U+202E]`)
      expect(input(card())).toBeNull()
      expect(within(card()).getByRole('region').compareDocumentPosition(said) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    })

    it('keeps every other argument in the box', () => {
      const { card } = mount(flagged({ description: WORDS, cwd: '/tmp/other' }))
      expect(input(card())?.textContent).toBe('{"cwd":"/tmp/other"}')
      expect(timesIn(card(), WORDS)).toBe(1)
    })

    it('says once what the title says already', () => {
      const { card } = mount(flagged({ description: WORDS }, { approvalLabel: WORDS }))
      expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe(WORDS)
      expect(timesIn(card(), WORDS)).toBe(1)
      expect(within(card()).getByRole('region').textContent).toBe(LONG)
    })

    it('keeps a description that is no word on a command in the box', () => {
      const { card } = mount(flagged({}, { approvalIsShell: false, approvalLabel: 'Add a task', approvalFullCommand: '', approvalToolInput: JSON.stringify({ description: WORDS }) }))
      expect(input(card())?.textContent).toBe(JSON.stringify({ description: WORDS }))
      expect(within(card()).queryByTestId('desktop-agent-approval-description')).toBeNull()
    })
  })

  it('opens a long reason in place, from the keyboard too', () => {
    clipBoxes(el => el.dataset.testid === 'safety-flag' && el.className.includes('line-clamp-3'))
    const { card } = mount(approvalOf(FLAGGED))
    const more = within(card()).getByRole('button', { name: 'Show more' })
    expect(more).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(more)
    expect(within(card()).getByTestId('safety-flag').className).not.toContain('line-clamp')
    expect(within(card()).getByRole('button', { name: 'Show less' })).toHaveAttribute('aria-expanded', 'true')
  })

  it('a call titled in the agent\'s own words names what the tool says it does under them', () => {
    const { card } = mount(approvalOf({ approvalLabel: 'Look at your list', approvalPurpose: 'Look at your list', approvalLabelRaw: 'Click “Delete” in Notes' }))
    expect(card()).toHaveTextContent('Look at your list')
    expect(card()).toHaveTextContent('Click “Delete” in Notes')
  })

  it('names a Computer Use call in plain words under the agent\'s own, and once where both say the same', () => {
    const { card } = mount(approvalOf({ approvalLabel: 'Open TextEdit', approvalLabelRaw: '@kirocrew-computer/computer_launch_app', approvalStep: 'Open TextEdit', approvalTitle: 'Put in the date', approvalPurposeLine: 'Open TextEdit' }))
    expect(card()).toHaveTextContent('Put in the date')
    expect(card()).toHaveTextContent('Open TextEdit')
    expect(card()).not.toHaveTextContent('computer_launch_app')
    expect(approvalSaid(approvalOf({ approvalLabel: 'x', approvalStep: 'Open TextEdit', approvalTitle: 'Put in the date', approvalPurposeLine: 'Open TextEdit' }))).toBe('Put in the date Open TextEdit')
    expect(approvalSaid(approvalOf({ approvalLabel: 'x', approvalStep: 'Open TextEdit', approvalTitle: 'Open TextEdit', approvalPurposeLine: '' }))).toBe('Open TextEdit')
    expect(approvalSaid(approvalOf({ approvalLabel: 'x', approvalStep: 'Open TextEdit', approvalTitle: 'Open TextEdit', approvalPurposeLine: 'Put\u202e in' }))).toBe('Open TextEdit Put[U+202E] in')
  })

  it('a sub-agent\'s spawn is titled by its task and says why it asks', () => {
    mount(approvalOf({ approvalLabel: '[agent] spawn_run(Sort the photos (2019))', approvalSpawnReason: 'This crew runs on another machine.' }))
    expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('Start a helper: Sort the photos (2019)?')
    expect(screen.getByTestId('desktop-agent-approval-spawn')).toHaveTextContent('This crew runs on another machine.')
  })
})

describe('DesktopAgentApproval: a helper', () => {
  const spawn = (tool: string) => approvalOf({ pendingApproval: { role: 'permission', content: '', meta: { approval_id: 'spawn:a1' } }, approvalLabel: `[subagent] ${tool}` })
  const input = () => screen.queryByTestId('desktop-agent-approval-details')

  it('is asked for in one plain sentence, with no Details when that says it all', () => {
    mount(spawn('spawn_run(Tidy the notes)'))
    expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('Start a helper: Tidy the notes?')
    expect(input()).toBeNull()
  })

  it('a longer task is cut in the sentence, and all that came of it is behind Details', () => {
    const task = 'Use the computer_get_state tool to look at Notes, then close the second windo … [+212 characters not shown]'
    mount(spawn(`spawn_run(${task})`))
    expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('Start a helper: Use the computer_get_state tool to look at Notes, then close the second windo…?')
    expect(input()).not.toHaveAttribute('open')
    expect(input()?.querySelector('code')?.textContent).toBe(task)
  })

  it('the notice of what was left out is never the task, nor is the like of it in a task that came whole', () => {
    // The gateway's preview dropped a long address, all it had room for.
    const shown = mount(spawn('spawn_run(… [+212 characters not shown])'))
    expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('Start a helper: …?')
    expect(input()?.querySelector('code')?.textContent).toBe('… [+212 characters not shown]')
    shown.unmount()
    for (const task of ['Search for … [+ in the notes, then delete it', 'Delete … [+3 characters not shown]']) {
      const whole = mount(spawn(`spawn_run(${task})`))
      expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe(`Start a helper: ${task}?`)
      expect(input()).toBeNull()
      whole.unmount()
    }
  })

  it('a task on several lines reads on one, and as it came behind Details', () => {
    mount(spawn('spawn_run(Tidy the notes\n\n- the old ones)'))
    expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('Start a helper: Tidy the notes - the old ones?')
    expect(input()?.textContent).toContain('- the old ones')
  })

  it('a command that only names spawn_run is no helper', () => {
    mount(approvalOf({ approvalLabel: 'echo spawn_run(x)' }))
    expect(screen.getByTestId('desktop-agent-approval-request').textContent).toBe('echo spawn_run(x)')
  })
})

describe('DesktopAgentApproval: the notices', () => {
  it('a decision that did not land is an error in the panel\'s own words, true of whatever the card offers, with no hand-off, dismissed by its own button', () => {
    render(<ApprovalNotices approval={approvalOf({ approvalNoticeKind: 'error', approvalNotice: i18nT('components.chatInput.could_not_submit_that_decision_see_the_console_f') })} />)
    const notice = screen.getByTestId('desktop-agent-approval-error')
    const said = within(notice).getByText(i18nT('desktopAgent.panel.answer_not_sent'))
    // A rule's card has no Allow, so the line names no button.
    expect(said).not.toHaveTextContent(i18nT('desktopAgent.panel.allow'))
    expect(said).not.toHaveTextContent(i18nT('desktopAgent.panel.deny'))
    expect(notice).not.toHaveTextContent(/console/i)
    expect(notice).not.toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
    expect(said.className).not.toMatch(/line-clamp|truncate/)
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
    expect(setNotice).toHaveBeenCalledWith(null)
  })

  it('a settled decision is a status, and nothing shows without a notice', () => {
    const { rerender, container } = render(<ApprovalNotices approval={approvalOf({ approvalNoticeKind: 'settled', approvalNotice: 'Allowed' })} />)
    expect(screen.getByRole('status')).toHaveTextContent('Allowed')
    rerender(<ApprovalNotices approval={approvalOf()} />)
    expect(container.textContent).toBe('')
  })

  it('draws no box without a notice, so the one around it stays empty and holds no width on the face', () => {
    const { container } = render(<div data-testid="below"><ApprovalNotices approval={approvalOf()} /></div>)
    expect(screen.getByTestId('below')).toBeEmptyDOMElement()
    expect(container.querySelector('[data-testid="below"]')?.matches(':empty')).toBe(true)
  })
})
