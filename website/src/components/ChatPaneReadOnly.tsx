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

/** Every card a transcript row draws, by its root. In a read-only pane each
 *  one holds every control it draws except the readers below: one rule for all
 *  of them, so a writer a card adds later is held without being named. */
const cardRoots = [
  '[data-testid="conversation-card"]', // a change card, a self change, a lesson, a pinned or received memory
  '[data-testid="error-card"]', // an error row and the agent spec choice it draws
  '[data-testid="blocked-link-entry"]', // a blocked link: Allow and Undo change the workspace's hosts
  '[data-testid="browser-live-card"]', // the browser card (also drawn view-only): Hand back, Close live
  '[data-testid="grill-card"]',
]

/** Every control the error-card family draws (`ErrorCard.tsx`,
 *  `HostSandboxUnavailableCard.tsx`, `AgentSpecChoiceCard.tsx`,
 *  `KiroCliSignInRow.tsx`), sorted: readers only copy, expand or open a page or
 *  file and change nothing; writers change the chat, the session, a setting
 *  or a sign-in, or open where one is changed. `ChatPaneReadOnly.test.tsx`
 *  fails on a control of those files in neither list. */
export const ERROR_CARD_READERS = [
  'error-card-copy-details', 'error-card-run-toggle',
  // Openers that only navigate: the Bot's capabilities or Profile, its agent
  // harness setting's page, the shadowed template file.
  'error-card-open-capabilities', 'error-card-open-file', 'error-card-open-bot', 'error-card-open-agent-harness',
] as const
export const ERROR_CARD_WRITERS = [
  'error-card-switch-project', 'error-card-continue', 'error-card-repair-images', 'error-card-repair-images-resume',
  'error-card-repair-images-fresh-session', 'error-card-fresh-session', 'error-card-pick-model', 'error-card-default-model',
  'error-card-turn-limit', 'agent-spec-choice-use', 'kiro-sign-in-open',
] as const

/** The only controls a card keeps in a read-only pane: they read, and change
 *  nothing. A disclosure or a menu trigger, Copy, the memory pager, a pinned
 *  memory's Open, a send outcome's re-read, a blocked link's one-time open and
 *  its confirm panel's Cancel (and, in `blockedControl`, the error-card
 *  family's readers). Any other
 *  card control stays held: the safe side, as nothing is changed from here. */
const readerControls = [
  '[aria-expanded]', '[aria-haspopup]', '[data-testid="copy-command-button"]', '[data-testid="browser-live-copy-url"]',
  '[data-testid="change-card-memory-prev"]', '[data-testid="change-card-memory-next"]',
  '[data-testid="pinned-memory-open"]', '[data-testid="change-card-send-read-retry"]',
  '[data-testid="blocked-link-open-once"]', '[data-testid="blocked-link-open-confirmed"]', '[data-testid="blocked-link-cancel"]',
]
const notReader = readerControls.map(r => `:not(${r})`).join('')
const controlTags = ['button', 'input', 'textarea', 'select', '[role="button"]', '[role="checkbox"]', '[role="switch"]', '[role="radio"]']
const cardControls = cardRoots.flatMap(root => controlTags.map(tag => [root, tag + notReader].join(' ')))

/** What a read-only pane holds: every card control but its readers, and the
 *  few writers drawn outside any card (a guide offer's Start, Show again and
 *  Dismiss, the MCP sign-in notice's send, the session turn limit). */
const WRITE_CONTROL = [
  ...cardControls,
  '[data-testid="guide-dismiss"]', '[data-testid="guide-start"]', '[data-testid="guide-replay"]',
  '[data-testid="mcp-sign-in-needed-send"]', '[data-testid="error-card-limit-continue"]',
  '[data-testid="error-card-turn-limit"]', '[data-testid="error-card-session-turn-limit"]',
].join(', ')

/** The writing control *target* sits in, or null when the press may go through. */
export function blockedControl(target: EventTarget | null, root: Element): Element | null {
  if (!(target instanceof Element)) return null
  const control = target.closest(WRITE_CONTROL)
  // An error-card reader goes through by its id.
  const reader = (ERROR_CARD_READERS as readonly string[]).includes(control?.getAttribute('data-testid') ?? '')
  return control && !reader && root.contains(control) ? control : null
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
            {/* No approvalMode: its hint opens the composer's mode picker,
                which a read-only pane does not draw. */}
            <ToolApprovalCard approval={approval} activeSlot={slotKey} />
          </ApprovalCardMotion>
        )}
      </AnimatePresence>
      <AnimatePresence key={`approval-receipt:${slotKey}`} initial={false}>
        {approvalNotice && approvalReceiptSlot === slotKey && (approvalNoticeKind === 'granted' || approvalNoticeKind === 'allowed_once' || approvalNoticeKind === 'rejected') && (
          <ApprovalReceipt key="approval-receipt" kind={approvalNoticeKind} slot={approvalReceiptSlot} request={approvalReceiptKey} onHold={approval.setApprovalNoticeHeld}>{approvalNotice}</ApprovalReceipt>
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
