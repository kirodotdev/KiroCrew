import { useCallback, useEffect, useInsertionEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { guideConfirm } from '../uiLocations/targetRegistry'

import Modal from './Modal'
import { Btn } from './ui'
import { i18nT } from '../i18n/t'

/**
 * Shared async confirmation surface, replacing `window.confirm`.
 *
 * Native `confirm` is synchronous: it freezes the renderer's event loop, so a
 * Quit event queued behind it fires the instant it dismisses — tearing the app
 * down before the follow-up request is sent. It also leaks the origin string
 * into an unthemeable OS sheet and cannot restate the action on its button.
 * This dialog is the themed, non-blocking replacement: the confirm button
 * restates the action instead of "OK", and the caller awaits a boolean.
 *
 * The confirm button is always styled destructively and the cancel label is
 * always the shared one: every current caller confirms a destructive act, so
 * the knobs would ship without a consumer. Add them when a caller needs them.
 */
export interface ConfirmOptions {
  /** Short dialog title. A question restating the stakes reads best. */
  title: string
  /** Optional detail under the title, e.g. the resources being destroyed. */
  body?: ReactNode
  /** Restates the action ("Discard changes", "Destroy site") — never "OK". */
  confirmLabel: string
  /** Every earlier caller confirms a destructive act, so danger styling is the
   *  default. Pass `false` for a weighty but non-destructive confirm (a grant). */
  danger?: boolean
  /** Paints the confirm button as the page's primary action, for a confirm whose
   *  yes is the next step rather than a risk (an export the user asked for). */
  primary?: boolean
  /** `top` paints the prompt above a full-screen overlay (`z-[9999]`) the
   *  caller may be raising it from; see `Modal`'s `layer`. */
  layer?: 'dialog' | 'top'
  /** Where focus goes when the prompt closes, for a prompt a menu item opened
   *  (`useMenuOpensDialog`'s `openerRef`); see `Modal`'s `returnFocusTo`. */
  returnFocusTo?: RefObject<HTMLElement | null>
}

interface PendingConfirm {
  opts: ConfirmOptions
  resolve: (confirmed: boolean) => void
}

/** Told of each confirm any `useConfirm` asks, while `hearConfirms` keeps them. */
const hearers = new Set<(answered: Promise<boolean>) => void>()

/**
 * Hear each confirm any `useConfirm` asks from now on, as the promise of the
 * person's answer, until the returned stop. For a caller that hands a leave
 * guard a continuation: the guard answers only a boolean, so this is how that
 * caller learns the guard asked the person, and when they answered. A guard's
 * own `then` on the answer runs after a hearer's, so a hearer that needs to
 * know whether the guard resumed reads it a task later.
 */
export function hearConfirms(onAsked: (answered: Promise<boolean>) => void): () => void {
  hearers.add(onAsked)
  return () => { hearers.delete(onAsked) }
}

function ConfirmControls({ question, onMountChange, onAnswer }: {
  question: PendingConfirm
  onMountChange: (question: PendingConfirm, surface: object, mounted: boolean) => void
  onAnswer: (confirmed: boolean, question: PendingConfirm, surface: object) => void
}) {
  const surface = useRef({}).current
  const { opts } = question
  useLayoutEffect(() => {
    onMountChange(question, surface, true)
    return () => { onMountChange(question, surface, false) }
  }, [question, surface, onMountChange])
  return (
    <>
      <Btn onClick={() => onAnswer(false, question, surface)}>
        {i18nT('components.confirmDialog.cancel')}
      </Btn>
      {/* What a guide's destructive step waits for: this press, never a cancel. */}
      <Btn danger={!opts.primary && opts.danger !== false} primary={opts.primary} onClick={() => onAnswer(true, question, surface)} {...guideConfirm()}>
        {opts.confirmLabel}
      </Btn>
    </>
  )
}

/**
 * `confirm(opts)` resolves `true` only when the user presses the confirm
 * button; Cancel, Escape, the X button and a backdrop click resolve `false`.
 * Render `confirmDialog` once in the component's JSX.
 * An ask also resolves `false` when its owner unmounts, a newer ask replaces
 * it, or its dialog is not rendered or stops being rendered, releasing callers
 * when no answer is possible.
 * An ask made while React holds the owner's update (a pending transition or
 * suspended ancestor) stays open until React commits, then appears normally.
 * `body` should render synchronously: a suspending body outside a transition
 * disconnects the owner, which cancels the ask and answers `false`, and inside
 * a transition React can defer an ask whose update has not committed.
 * The UI stays live while the dialog is open, so capture the confirmed target
 * before awaiting and re-read any other mutable state that must be current
 * when the answer arrives. A component that owns a document-level
 * keyboard handler should skip it while `confirmOpen` is true: Escape would
 * re-trigger the guard the dialog just dismissed, and a save shortcut would
 * persist the draft the user is about to discard.
 */
export function useConfirm(): {
  confirm: (opts: ConfirmOptions) => Promise<boolean>
  cancel: () => void
  confirmDialog: ReactNode
  confirmOpen: boolean
} {
  const [pending, setPending] = useState<PendingConfirm | null>(null)
  const pendingRef = useRef<PendingConfirm | null>(null)
  const ownerMountedRef = useRef(false)
  const ownerEffectMountedRef = useRef(false)
  const committedSurfaceRef = useRef<{ question: PendingConfirm; surface: object } | null>(null)
  // Exit animations still need the answered question's title and controls.
  const [lastQuestion, setLastQuestion] = useState<PendingConfirm | null>(null)

  const confirm = useCallback((opts: ConfirmOptions) => {
    const answered = new Promise<boolean>(resolve => {
      if (!ownerMountedRef.current) {
        resolve(false)
        return
      }
      // A replacement a transition holds back leaves the previous modal on
      // screen, but its buttons are ignored until React commits the new one.
      pendingRef.current?.resolve(false)
      const next = { opts, resolve }
      pendingRef.current = next
      setLastQuestion(next)
      setPending(next)
    })
    for (const hear of [...hearers]) hear(answered)
    return answered
  }, [])

  const settle = useCallback((confirmed: boolean, question = pendingRef.current, surface?: object) => {
    const current = pendingRef.current
    if (!current || current !== question) return
    // Only the current mounted controls can approve, even after the question remounts.
    if (confirmed && (!ownerMountedRef.current
        || committedSurfaceRef.current?.question !== current
        || committedSurfaceRef.current.surface !== surface)) return
    current.resolve(confirmed)
    pendingRef.current = null
    setPending(null)
  }, [])

  // Descendant layout effects can ask before the owner's layout effects run.
  useInsertionEffect(() => {
    ownerMountedRef.current = true
    return () => {
      ownerMountedRef.current = false
      pendingRef.current?.resolve(false)
      pendingRef.current = null
    }
  }, [])

  const cancelMissingSurface = useCallback((question: PendingConfirm) => {
    // Portals and same-commit remounts can supply controls after a cleanup.
    queueMicrotask(() => {
      if (!ownerMountedRef.current || pendingRef.current !== question
          || committedSurfaceRef.current?.question === question) return
      settle(false, question)
      setLastQuestion(retained => retained === question ? null : retained)
    })
  }, [settle])

  // Suspense runs this cleanup when it hides the owner, even if no controls ever committed.
  useLayoutEffect(() => () => {
    const question = pendingRef.current
    if (question) cancelMissingSurface(question)
  }, [cancelMissingSurface])

  // Hidden-tree deletion can skip insertion cleanup, but passive effects still
  // detach. The check waits a microtask because StrictMode's effect replay
  // re-attaches the passive setup only after this cleanup runs.
  useEffect(() => {
    ownerEffectMountedRef.current = true
    return () => {
      ownerEffectMountedRef.current = false
      queueMicrotask(() => {
        if (ownerEffectMountedRef.current) return
        ownerMountedRef.current = false
        pendingRef.current?.resolve(false)
        pendingRef.current = null
      })
    }
  }, [])

  const handleDialogMountChange = useCallback((question: PendingConfirm, surface: object, mounted: boolean) => {
    if (mounted) {
      committedSurfaceRef.current = { question, surface }
      return
    }
    const committed = committedSurfaceRef.current
    if (committed?.question !== question || committed.surface !== surface) return
    committedSurfaceRef.current = null
    if (pendingRef.current === question) cancelMissingSurface(question)
  }, [cancelMissingSurface])

  useEffect(() => {
    if (!pending || committedSurfaceRef.current?.question === pending) return
    cancelMissingSurface(pending)
  }, [pending, cancelMissingSurface])

  const finishExit = useCallback((question: PendingConfirm) => {
    setLastQuestion(retained => retained === question && !pendingRef.current ? null : retained)
  }, [])

  const question = pending ?? lastQuestion
  const confirmDialog = question ? (
    <Modal
      open={!!pending}
      onClose={() => settle(false, question)}
      title={question.opts.title}
      maxWidth={440}
      layer={question.opts.layer}
      returnFocusTo={question.opts.returnFocusTo}
      onExitComplete={() => finishExit(question)}
      footer={<ConfirmControls question={question} onMountChange={handleDialogMountChange} onAnswer={settle} />}
    >
      {/* Full-contrast body: this line carries the consequence ("permanently
          deletes bucket …"), which must not read quieter than the buttons.
          Text renders as a paragraph; an element body may carry block content
          (a list of what is lost), which a <p> cannot contain. */}
      {question.opts.body == null ? null : typeof question.opts.body === 'string'
        ? <p className="text-sm text-text break-words m-0 whitespace-pre-line">{question.opts.body}</p>
        : <div className="text-sm text-text break-words">{question.opts.body}</div>}
    </Modal>
  ) : null

  const cancel = useCallback(() => settle(false), [settle])

  return { confirm, cancel, confirmDialog, confirmOpen: !!pending }
}
