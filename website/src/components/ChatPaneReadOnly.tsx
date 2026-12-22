/**
 * ChatPane's opt-in `readOnly` mode: a chat shown for reading only (a Bot's
 * Working transcript, its own chat behind its home channel).
 *
 * The pane itself drops every control that writes to the chat: the composer
 * (and with it Send, Stop and the follow-up chips), the held queue, the
 * Background tasks bar, the conversation starters, Resume, the project switch,
 * quoting, Ask and reply threads, and it refuses a card's `COMPOSE_SEND_EVENT`
 * send. What answers a turn that waits on the reader stays, the same cards as
 * today: the pending question card (a blocked wait's answer resolves it with no
 * chat message; a card with no wait is answered by the next message, its
 * contract; an answer handed back to the composer, a wait that had ended or a
 * refused send, by whichever path, is the chat's draft, which the footer shows
 * to copy since no composer is drawn), the tool approval card (`ReadOnlyApprovalCard`, out
 * of the composer it lives in) and the approval and question cards of the
 * sessions a Bot dispatched. They sit under `data-answer-cards`, where a host
 * can take the reader (the Bot page does). The writers a transcript row still
 * draws (`WRITE_CONTROL`: a change card's Apply, a Grill card's buttons, the
 * MCP sign-in notice's send and the rest) are held by
 * `useReadOnlyTranscriptGuard`: it swallows a press on one of them on the
 * transcript scroller.
 * Every control that only reads (Copy, a message's More, Show earlier, a
 * folded diff, Load earlier) works as before.
 */
import { useEffect, type DragEvent, type RefObject } from 'react'

import { useAppDispatch } from '../store'
import { useSpawnApprovals, useToolApproval } from './chat-input/approval'
import { ApprovalCardMotion, ApprovalReceipt, ToolApprovalCard } from './chat-input/ToolApprovalCard'
import { SpawnApprovalCard } from './chat-input/SpawnApprovalCard'
import ErrorNotice from './ErrorNotice'
import { AnimatePresence } from 'framer-motion'
import { useReducedMotion } from '../hooks/useReducedMotion'

/** A conversation card (`cards/ConversationCard`: a change card, a self
 *  change, a lesson, a pinned or received memory) holds every control it
 *  draws, except the ones that only read: a disclosure (Details, a folded
 *  diff), a menu trigger, the memory pager, a pinned memory's Open and a send
 *  outcome's re-read. Held by default, so a writer a card adds later (an Undo,
 *  a Refresh, a field) is held too; a reader it adds is held until named here. */
const CARD_READERS = [
  '[aria-expanded]', '[aria-haspopup]', '[data-testid="change-card-memory-prev"]', '[data-testid="change-card-memory-next"]',
  '[data-testid="pinned-memory-open"]', '[data-testid="change-card-send-read-retry"]',
].map(r => `:not(${r})`).join('')
const CONTROL_TAGS = ['button', 'input', 'textarea', 'select', '[role="button"]', '[role="checkbox"]', '[role="switch"]', '[role="radio"]']
const CARD_CONTROLS = CONTROL_TAGS.map(c => `[data-testid="conversation-card"] ${c}${CARD_READERS}`)

/** An error row (`pages/chat/ErrorCard`, and the agent spec choice it draws)
 *  holds every control it draws but its readers, for the same reason: its
 *  fixes write (pin a spec, restart the gateway, a fresh session, a model,
 *  repair images, the turn limit). Readers: a disclosure, a menu trigger, Copy. */
const ERROR_READERS = ['[aria-expanded]', '[aria-haspopup]', '[data-testid="copy-command-button"]']
  .map(r => `:not(${r})`).join('')
const ERROR_CONTROLS = CONTROL_TAGS.map(c => `[data-testid="error-card"] ${c}${ERROR_READERS}`)

/** The controls a transcript row draws that write when pressed: every card
 *  control above, and outside cards, named one by one so every control that
 *  only reads (Copy, a message's More, Show earlier) keeps working: a guide
 *  offer's Start, Show again and Dismiss, a Grill card's buttons and picture
 *  field, the MCP sign-in notice's send, an error row's auto-continue and the
 *  session turn limit. A row outside a card that adds a writer names it here.
 *  A browser card is not on the list: the pane draws it view-only
 *  (`BrowserLiveCardProps.viewOnly`), with no control to hold. */
/** The *tag* controls inside each element tested as *id*: a Grill card's
 *  buttons and picture field, an error row's held auto-continue buttons. */
const insideControls = [
  ['[data-testid="grill-card"]', 'button'], ['[data-testid="grill-card"]', 'input'],
  ['[data-testid="error-card-limit-continue"]', 'button'],
].map(parts => parts.join(' '))

// shortcut: writers are held by selector, one by one; the browser card's
// Hand back / Close live and the blocked-link card's Allow / Undo are not yet.
// One read-only context the writing components read replaces this (#57058).
const WRITE_CONTROL = [
  ...CARD_CONTROLS,
  ...ERROR_CONTROLS,
  '[data-testid="guide-dismiss"]', '[data-testid="guide-start"]', '[data-testid="guide-replay"]',
  ...insideControls, '[data-testid="mcp-sign-in-needed-send"]',
  // An error row's held auto-continue (cancel or arm) and the session's turn limit.
  '[data-testid="error-card-limit-continue"]',
  '[data-testid="error-card-turn-limit"]', '[data-testid="error-card-session-turn-limit"]',
].join(', ')

/** The writing control *target* sits in, or null when the press may go through. */
export function blockedControl(target: EventTarget | null, root: Element): Element | null {
  if (!(target instanceof Element)) return null
  const control = target.closest(WRITE_CONTROL)
  return control && root.contains(control) ? control : null
}

const PRESS_EVENTS = ['click', 'pointerdown', 'mousedown', 'keydown', 'submit', 'input', 'change'] as const

/** While *on*, no press inside *ref*'s element reaches a control. *mountKey*
 *  changes when the element may have been replaced (another slot). */
export function useReadOnlyTranscriptGuard(ref: RefObject<HTMLElement | null>, on: boolean, mountKey: string) {
  useEffect(() => {
    const root = ref.current
    if (!on || !root) return
    const swallow = (e: Event) => {
      // Arrow keys, Page Up/Down and the rest still scroll and move focus.
      if (e instanceof KeyboardEvent && e.key !== 'Enter' && e.key !== ' ') return
      if (!blockedControl(e.target, root)) return
      e.preventDefault()
      e.stopPropagation()
    }
    for (const type of PRESS_EVENTS) root.addEventListener(type, swallow, true)
    return () => { for (const type of PRESS_EVENTS) root.removeEventListener(type, swallow, true) }
  }, [ref, on, mountKey])
}

/** A read-only pane's drop handlers: a dropped file attaches nothing (no
 *  upload, no overlay), and the browser still does not open it in the tab. */
export const READ_ONLY_DROP = {
  onDragOver: (e: DragEvent) => { e.preventDefault() },
  onDrop: (e: DragEvent) => { e.preventDefault() },
} as const

/** The Resume reading a read-only pane hands its transcript: nothing to continue. */
export const READ_ONLY_RESUME = { continuable: false, interrupted: false, continuing: false, onContinue: () => {} } as const

/** What the composer draws to answer a waiting turn, outside the composer: the
 *  spawn approval card, the tool approval card (keyed per request, so a second
 *  press of Allow once never lands on the next request), its receipt, and the
 *  decision's error and status lines. Read-only panes have no composer, so
 *  these would otherwise show nowhere. */
export function ReadOnlyApprovalCard({ slotKey, approvalMode }: { slotKey: string; approvalMode?: string }) {
  const dispatch = useAppDispatch()
  const reduceMotion = useReducedMotion()
  const approval = useToolApproval({ slotId: slotKey, slotApprovalChrome: true, approvalMode, dispatch })
  const { pendingApproval, approvalId, hasApproval, approvalNotice, setApprovalNotice, approvalNoticeKind, approvalReceiptKey, approvalReceiptSlot, showApprovalError, showApprovalStatus } = approval
  const spawn = useSpawnApprovals({ slotId: slotKey, slotApprovalChrome: true, dispatch, showApprovalError, showApprovalStatus })
  return (
    <>
      <SpawnApprovalCard {...spawn} hasApproval={hasApproval} />
      <AnimatePresence key={`approval-card:${slotKey}`}>
        {pendingApproval && approvalId && (
          <ApprovalCardMotion key="approval-card" reduced={reduceMotion} requestKey={approval.approvalKey}>
            <ToolApprovalCard approval={approval} activeSlot={slotKey} approvalMode={approvalMode} />
          </ApprovalCardMotion>
        )}
      </AnimatePresence>
      <AnimatePresence key={`approval-receipt:${slotKey}`} initial={false}>
        {approvalNotice && approvalReceiptSlot === slotKey && (approvalNoticeKind === 'granted' || approvalNoticeKind === 'rejected') && (
          <ApprovalReceipt key="approval-receipt" kind={approvalNoticeKind} slot={approvalReceiptSlot} request={approvalReceiptKey}>{approvalNotice}</ApprovalReceipt>
        )}
      </AnimatePresence>
      <ErrorNotice
        variant="inline"
        askAgent
        className="my-1"
        testId="approval-decision-error"
        message={typeof approvalNotice === 'string' && approvalNoticeKind === 'error' ? approvalNotice : null}
        onDismiss={() => setApprovalNotice(null)}
      />
      {approvalNotice && (approvalNoticeKind === 'status' || approvalNoticeKind === 'settled') && (
        <div role="status" className="my-1 text-[13px] text-muted" data-testid="approval-decision-status">{approvalNotice}</div>
      )}
      <ErrorNotice variant="inline" askAgent className="my-1" testId="spawn-liveness-error" message={spawn.spawnLivenessError || null} onDismiss={spawn.dismissSpawnLivenessError} />
    </>
  )
}
