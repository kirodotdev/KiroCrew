import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock("@radix-ui/react-popover", async () => await import("./__mocks__/@radix-ui/react-popover"))

import { act, screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import { queryPendingApprovalAction, rejectPendingApproval, REJECT_APPROVAL_EVENT } from '../pages/chat/composerFocus'
import { api } from '../api/client'
import { markCrewWindowShown } from '../pages/chat/crew-window/crewWindowStore'
import { setActiveId } from '../store/instancesSlice'
import type { RootState } from '../store'
import { reduceMotion } from './approvalCardFixtures'
import { STEP_REPLY_BOX } from '../components/otherConversationBox'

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
      decideApproval: vi.fn(() => Promise.resolve({})),
      approveChatSlot: vi.fn(() => Promise.resolve({})),
    },
    ApiError: MockApiError,
  }
})

/**
 * Alt+Shift+Enter focuses the pending tool-approval row.
 *
 * The property these tests exist to hold is NOT "the chord approves quickly" —
 * it is that the chord CANNOT approve at all. A keystroke that resolved a prompt
 * would be a one-press path to running a tool call the reader never read, so the
 * chord stops at focus and the decision keeps costing a second, deliberate press
 * on a control the user can now see is focused. `does not resolve anything` below
 * is the assertion that pins it, and mutation M6 in the PR body is what proves
 * that assertion is not decorative.
 */

const defaultProps = { value: '', onChange: vi.fn(), onSend: vi.fn() }

/** The chord, as the document-level handler sees it. */
function pressChord(): KeyboardEvent {
  const ev = new KeyboardEvent('keydown', {
    code: 'Enter', key: 'Enter', altKey: true, shiftKey: true, bubbles: true, cancelable: true,
  })
  // The chord moves focus, which re-renders the composer, so the dispatch is an action the test causes.
  act(() => { document.dispatchEvent(ev) })
  return ev
}

// ---------------------------------------------------------------- part 1: probe

/** A pane holding its own approval row, as the session grid mounts them. */
function buildPane(marker: string, labels: Array<{ text: string; disabled?: boolean }>): HTMLElement {
  const pane = document.createElement('div')
  pane.setAttribute('data-chat-pane', marker)
  const composer = document.createElement('textarea')
  composer.setAttribute('data-composer-input', '')
  pane.appendChild(composer)
  const row = document.createElement('div')
  row.setAttribute('data-approval-actions', '')
  for (const l of labels) {
    const b = document.createElement('button')
    b.textContent = l.text
    if (l.disabled) b.disabled = true
    row.appendChild(b)
  }
  pane.appendChild(row)
  document.body.appendChild(pane)
  return pane
}

describe('queryPendingApprovalAction', () => {
  afterEach(() => {
    for (const el of Array.from(document.querySelectorAll('[data-chat-pane]'))) el.remove()
  })

  it('returns null when no approval row is mounted, and non-null once one is', () => {
    // Absence is the visibility guarantee: no bar in the DOM means nothing to act
    // on. The second half is the same-axis positive control — without it a null
    // could equally mean the selector is simply wrong.
    expect(queryPendingApprovalAction()).toBeNull()
    buildPane('idle', [{ text: 'Allow once' }])
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })

  it('acts on the pane holding focus, not the first pane in document order', () => {
    buildPane('first', [{ text: 'first allow' }])
    const second = buildPane('second', [{ text: 'second allow' }])
    second.querySelector('textarea')!.focus()
    expect(queryPendingApprovalAction()?.textContent).toBe('second allow')
  })

  it('falls back to the grid-focused pane when the active element has no pane ancestor', () => {
    // A picker renders through a portal under document.body, so while one is open
    // the active element sits outside every pane and only the grid marker names
    // the pane the user is in.
    buildPane('first', [{ text: 'first allow' }])
    buildPane('focused', [{ text: 'focused allow' }])
    document.body.focus()
    expect(queryPendingApprovalAction()?.textContent).toBe('focused allow')
  })

  it('skips a disabled control and lands on the first enabled one', () => {
    // Every button in the row is disabled while a decision is in flight; landing
    // on one would put focus on something a press cannot activate.
    buildPane('idle', [{ text: 'submitting', disabled: true }, { text: 'Allow once' }])
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })

  it('lands on the row\'s primary control, wherever the row puts it', () => {
    // Allow once is the card's last control; a first-button probe would put a
    // focus-approval chord on the Reject menu instead.
    const pane = buildPane('idle', [{ text: 'Reject' }, { text: 'Trust' }, { text: 'Allow once' }])
    pane.querySelectorAll('button')[2].setAttribute('data-approval-primary', '')
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })

  it('answers nothing while the primary control is disabled, rather than a neighbour', () => {
    const pane = buildPane('idle', [{ text: 'Reject' }, { text: 'Trust' }, { text: 'Allow once', disabled: true }])
    pane.querySelectorAll('button')[2].setAttribute('data-approval-primary', '')
    expect(queryPendingApprovalAction()).toBeNull()
  })

  it('does not reach into another pane when the focused pane has nothing pending', () => {
    // The document-wide branch exists for the single-pane page, which mounts no
    // [data-chat-pane] at all. Letting it also fire when a pane IS resolved would
    // focus a control belonging to a session the user is not looking at, which is
    // exactly the off-screen prompt this chord must never act on.
    const quiet = document.createElement('div')
    quiet.setAttribute('data-chat-pane', 'focused')
    const composer = document.createElement('textarea')
    quiet.appendChild(composer)
    document.body.appendChild(quiet)
    buildPane('other', [{ text: 'other pane allow' }])
    composer.focus()
    expect(queryPendingApprovalAction()).toBeNull()
  })
})

describe('rejectPendingApproval', () => {
  afterEach(() => {
    for (const el of Array.from(document.querySelectorAll('[data-chat-pane]'))) el.remove()
  })

  it('sends the reject event to the focused pane row and never to another pane', () => {
    // A refusal sent to the wrong pane would answer a prompt in a session the
    // user is not looking at, so a quiet focused pane must send nothing at all.
    const quiet = document.createElement('div')
    quiet.setAttribute('data-chat-pane', 'focused')
    const composer = document.createElement('textarea')
    quiet.appendChild(composer)
    document.body.appendChild(quiet)
    const first = buildPane('first', [{ text: 'first allow' }])
    const second = buildPane('second', [{ text: 'second allow' }])
    const hits: string[] = []
    first.querySelector('[data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('first'))
    second.querySelector('[data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('second'))
    composer.focus()
    rejectPendingApproval()
    expect(hits).toEqual([])
    second.querySelector('textarea')!.focus()
    rejectPendingApproval()
    expect(hits).toEqual(['second'])
  })

  it('still refuses on a card that holds Allow once but keeps Reject (a cramped card)', () => {
    const pane = buildPane('focused', [{ text: 'Reject' }, { text: 'Trust', disabled: true }, { text: 'Allow once', disabled: true }])
    pane.querySelectorAll('button')[2].setAttribute('data-approval-primary', '')
    const hits: string[] = []
    pane.querySelector('[data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('row'))
    pane.querySelector('textarea')!.focus()
    rejectPendingApproval()
    expect(hits).toEqual(['row'])
  })

  it('sends nothing while every control in the row is held for a decision in flight', () => {
    const pane = buildPane('focused', [{ text: 'Reject', disabled: true }, { text: 'Allow once', disabled: true }])
    const hits: string[] = []
    pane.querySelector('[data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('row'))
    pane.querySelector('textarea')!.focus()
    rejectPendingApproval()
    expect(hits).toEqual([])
  })

  it.each([['the side chat composer', 'data-side-chat-input'], ["a workflow step's reply box", STEP_REPLY_BOX]])('sends nothing while %s has focus', (_, mark) => {
    // Neither has an approval row of its own, so the lookup would fall
    // back to the main conversation's prompt and refuse it from another chat.
    const main = buildPane('focused', [{ text: 'main allow' }])
    const hits: string[] = []
    main.querySelector('[data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('main'))
    const side = document.createElement('div')
    side.setAttribute(mark, '')
    const sideComposer = document.createElement('textarea')
    side.appendChild(sideComposer)
    document.body.appendChild(side)
    onTestFinished(() => side.remove())
    sideComposer.focus()
    rejectPendingApproval()
    expect(hits).toEqual([])
  })
})

describe('approval chords ignore markers a message forges', () => {
  // Rendered markdown keeps data attributes, so a message an agent or a channel
  // wrote can carry the approval row's own markers. Each case puts the forgery
  // in a message ahead of the real card, where a plain document-order lookup
  // would take it.
  afterEach(() => {
    for (const el of Array.from(document.querySelectorAll('[data-chat-pane]'))) el.remove()
  })

  /** An element with *attrs* and *kids*, as a message's markdown would render it. */
  function el(tag: string, attrs: Record<string, string>, ...kids: Array<Node | string>): HTMLElement {
    const e = document.createElement(tag)
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v)
    e.append(...kids)
    return e
  }

  /** A rendered message (the markdown renderer's untrusted root) at the top of *pane*. */
  function messageIn(pane: HTMLElement, content: HTMLElement): HTMLElement {
    const message = el('div', { 'data-guide-untrusted': '' }, content)
    pane.prepend(message)
    return message
  }

  const forgedRow = () => el('div', { 'data-approval-actions': '' }, el('button', {}, 'Copy table'))

  /** A card whose last control is its primary, as the approval card renders it. */
  function cardPane(marker: string): HTMLElement {
    const pane = buildPane(marker, [{ text: 'Reject' }, { text: 'Trust' }, { text: 'Allow once' }])
    pane.querySelectorAll('button')[2].setAttribute('data-approval-primary', '')
    return pane
  }

  it('the focus chord lands on the real Allow once, not a forged primary', () => {
    const pane = cardPane('focused')
    messageIn(pane, el('div', { 'data-approval-actions': '' },
      el('details', {}, el('summary', { 'data-approval-primary': '' }, 'open me'))))
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })

  it('the focus chord falls back to the real row, not buttons under a forged row', () => {
    // A security-rule override card marks no primary, so the chord takes the
    // row's first enabled control; a table renderer's copy button sits ahead of it.
    const pane = buildPane('focused', [{ text: 'Review rule' }])
    messageIn(pane, forgedRow())
    expect(queryPendingApprovalAction()?.textContent).toBe('Review rule')
  })

  it('the reject chord answers through the real row, never a forged one', () => {
    const pane = cardPane('focused')
    const message = messageIn(pane, forgedRow())
    const hits: string[] = []
    message.querySelector('[data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('forged'))
    pane.querySelector(':scope > [data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('real'))
    rejectPendingApproval()
    expect(hits).toEqual(['real'])
  })

  it('focus on a link inside a forged pane still resolves the real pane', () => {
    const pane = cardPane('first')
    const message = messageIn(pane, el('div', { 'data-chat-pane': 'x' }, el('a', { href: '#n' }, 'a link')))
    message.querySelector('a')!.focus()
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })

  /** The chat an installed app hosts on its routed page (the SDK's ChatPanel):
   *  AppHost wraps the page in the app's guide root, which carries
   *  `data-guide-untrusted` with `data-guide-app`. */
  function inAppRoot(pane: HTMLElement): HTMLElement {
    const root = el('div', { 'data-guide-untrusted': '', 'data-guide-app': 'ledger-lens' })
    pane.replaceWith(root)
    root.appendChild(pane)
    return root
  }

  it('in a chat an app hosts, the focus chord lands on its card\'s Allow once', () => {
    inAppRoot(cardPane('focused'))
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })

  it('in a chat an app hosts, the reject chord answers through its card', () => {
    const pane = cardPane('focused')
    inAppRoot(pane)
    const hits: string[] = []
    pane.querySelector(':scope > [data-approval-actions]')!.addEventListener(REJECT_APPROVAL_EVENT, () => hits.push('real'))
    rejectPendingApproval()
    expect(hits).toEqual(['real'])
  })

  it('in a chat an app hosts, a message that marks itself an app root is still content', () => {
    const pane = cardPane('focused')
    inAppRoot(pane)
    messageIn(pane, el('div', { 'data-guide-untrusted': '', 'data-guide-app': 'x' }, el('div', { 'data-approval-actions': '' },
      el('details', {}, el('summary', { 'data-approval-primary': '' }, 'open me')))))
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })

  it('a forged grid-focused marker does not hide the real focused pane', () => {
    messageIn(buildPane('other', []), el('div', { 'data-chat-pane': 'focused' }))
    cardPane('focused')
    document.body.focus()
    expect(queryPendingApprovalAction()?.textContent).toBe('Allow once')
  })
})

// ---------------------------------------------------------- part 2: integration

function stateWithApproval(): Partial<RootState> {
  return {
    chat: {
      activeSlot: 'slot-1',
      messages: [
        { role: 'user', content: 'list files' },
        {
          role: 'permission',
          content: 'Running: ls /tmp',
          meta: {
            approval_id: 'ap-123',
            request_id: 'req-123',
            tool_input: '{"command":"ls /tmp"}',
            is_read_only: '1',
            tool_title: 'Running: ls /tmp',
            is_shell: '1',
            full_command: 'ls /tmp',
            base_command: 'ls',
            trust_command_grantable: '1',
            trust_base_grantable: '1',
            tool_call_id: 'tc-1',
          },
        },
      ],
      toolLog: [],
      slotStatusDetail: {},
    } as unknown as RootState['chat'],
    dashboard: {
      slots: [{ key: 'slot-1', messages: 2, running: true, pending_approval: true, waiting_for_input: false, last_activity_ts: undefined }],
      approvalMode: 'normal',
      connected: true,
      channelTrusted: false,
      refreshTrigger: 0,
      unreadSlots: [],
      updateProgress: null,
    } as unknown as RootState['dashboard'],
  }
}

function stateWithoutApproval(): Partial<RootState> {
  const s = stateWithApproval()
  return {
    ...s,
    chat: { ...(s.chat as object), messages: [{ role: 'user', content: 'list files' }] } as unknown as RootState['chat'],
  }
}

/** The composer plus the root chord handler, which lives at the app root. */
function Harness() {
  useKeyboardShortcuts({ onToggleShortcutsModal: () => {}, onNewChat: () => {} })
  return <ChatInput {...defaultProps} />
}

describe('Alt+Shift+Enter focuses the pending approval', () => {
  beforeEach(() => { vi.clearAllMocks(); localStorage.clear() })

  it('lands on the row first control', () => {
    // No fade, so the card takes focus from its first frame (the fade-in lock
    // has its own tests in ChatInput.approvalTrust.test.tsx).
    reduceMotion()
    renderWithProviders(<Harness />, { store: createTestStore(stateWithApproval()) })
    const allow = screen.getByRole('button', { name: /Allow once/ })
    pressChord()
    expect(document.activeElement).toBe(allow)
  })

  it('fires from inside the composer, where the user actually is', () => {
    // Deliberately NOT gated on a focused text field. Alt+Enter carries the same
    // exemption ("works even from other inputs") and Alt+Shift+M states the
    // reason: a chord you reach for mid-sentence is dead if it bails out in the
    // composer. Safe here only because the chord moves focus and nothing else.
    reduceMotion()
    renderWithProviders(<Harness />, { store: createTestStore(stateWithApproval()) })
    const composer = document.querySelector<HTMLTextAreaElement>('textarea[data-composer-input]')!
    act(() => { composer.focus() })
    expect(document.activeElement).toBe(composer)
    pressChord()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /Allow once/ }))
  })

  it('does not resolve anything', () => {
    // THE SAFETY PROPERTY. Focus moved; no decision was submitted by either the
    // one-shot endpoint or the slot-scoped trust endpoint.
    renderWithProviders(<Harness />, { store: createTestStore(stateWithApproval()) })
    pressChord()
    expect(api.decideApproval).not.toHaveBeenCalled()
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('claims the chord so no newline reaches the draft', () => {
    // Claimed even though nothing else wants Alt+Shift+Enter, on the grounds the
    // Alt+digit jumps claim a dead digit: swallowing it avoids surprise typing.
    renderWithProviders(<Harness />, { store: createTestStore(stateWithApproval()) })
    expect(pressChord().defaultPrevented).toBe(true)
  })

  it('is a no-op with no approval pending', () => {
    renderWithProviders(<Harness />, { store: createTestStore(stateWithoutApproval()) })
    const before = document.activeElement
    pressChord()
    expect(document.activeElement).toBe(before)
    expect(api.decideApproval).not.toHaveBeenCalled()
  })
})

/** Alt+Shift+R, as the document-level handler sees it. */
function pressRejectChord(init: KeyboardEventInit = {}): KeyboardEvent {
  const ev = new KeyboardEvent('keydown', {
    code: 'KeyR', key: 'R', altKey: true, shiftKey: true, bubbles: true, cancelable: true, ...init,
  })
  act(() => { document.dispatchEvent(ev) })
  return ev
}

/** The pending card naming its own row (`mid`), as every live native card
 *  does: the chord decides only that row. A card with no row names no request,
 *  and nothing is sent for it. */
function stateWithRow() {
  const state = stateWithApproval()
  ;(state.chat as unknown as { messages: Array<{ meta?: Record<string, string> }> }).messages[1].meta!.mid = 'm-1'
  return state
}
const ROW = { origin: 'native', id: 'ap-123', slot: 'slot-1', mid: 'm-1' }

describe('Alt+Shift+R rejects the pending approval once', () => {
  beforeEach(() => { vi.clearAllMocks(); localStorage.clear() })

  it('rejects once from inside the composer and approves nothing', () => {
    // Reject ONCE, the narrower refusal: the rest of the batch keeps asking.
    renderWithProviders(<Harness />, { store: createTestStore(stateWithRow()) })
    act(() => { document.querySelector<HTMLTextAreaElement>('textarea[data-composer-input]')!.focus() })
    expect(pressRejectChord().defaultPrevented).toBe(true)
    expect(api.decideApproval).toHaveBeenCalledTimes(1)
    expect(api.decideApproval).toHaveBeenCalledWith(ROW, 'reject_once', expect.any(String))
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('on the slot route, rejects once for its own card row', () => {
    // A native request carries its card row (`mid`): the decide names that row
    // (the slot route), and the verb there must still be the one-shot rejection.
    renderWithProviders(<Harness />, { store: createTestStore(stateWithRow()) })
    pressRejectChord()
    expect(api.decideApproval).toHaveBeenCalledTimes(1)
    expect(api.decideApproval.mock.calls[0][0]).toEqual(ROW)
    expect(api.decideApproval.mock.calls[0][1]).toBe('reject_once')
  })

  it('is a no-op with no approval pending', () => {
    renderWithProviders(<Harness />, { store: createTestStore(stateWithoutApproval()) })
    pressRejectChord()
    expect(api.decideApproval).not.toHaveBeenCalled()
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('sends nothing on an auto-repeat, which would refuse the next prompt as it arrives', () => {
    renderWithProviders(<Harness />, { store: createTestStore(stateWithRow()) })
    expect(pressRejectChord({ repeat: true }).defaultPrevented).toBe(true)
    expect(api.decideApproval).not.toHaveBeenCalled()
  })

  it('sends nothing while a crew window covers the session', () => {
    // This cover and the remote crew below keep the local pane mounted, so its row
    // is still in the DOM: only the guards keep a refusal off a prompt nobody sees.
    renderWithProviders(<Harness />, { store: createTestStore(stateWithRow()) })
    onTestFinished(markCrewWindowShown(() => {}))
    pressRejectChord()
    expect(api.decideApproval).not.toHaveBeenCalled()
  })

  it('sends nothing while a remote crew fills the page', () => {
    const store = createTestStore(stateWithRow())
    renderWithProviders(<Harness />, { store })
    act(() => { store.dispatch(setActiveId('remote-1')) })
    pressRejectChord()
    expect(api.decideApproval).not.toHaveBeenCalled()
  })
})
