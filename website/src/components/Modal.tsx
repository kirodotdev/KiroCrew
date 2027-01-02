import React, { useEffect, useLayoutEffect, useCallback, useId, useRef } from 'react'
import { OverlayPortal, useLocalCrewHidden } from './overlayRoot'
import { motion, AnimatePresence } from 'framer-motion'
import { X } from 'lucide-react'

import { useDialogFocusTrap } from '../hooks/useDialogFocusTrap'
import { useDocumentImeLatch } from '../hooks/useImeGuard'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { i18nT } from '../i18n/t'
import { guideTrustRoot, GuideTrustRootProvider, useGuideTrustRoot } from '../guide/trustRoot'
interface ModalProps {
  /** Whether the modal is open */
  open: boolean
  /** Called when the modal should close (backdrop click, Escape, or X button) */
  onClose: () => void
  /** Modal title displayed in the header */
  title: React.ReactNode
  /**
   * Explicit accessible dialog name. Only needed when the rendered title does
   * not read as a usable name on its own (icon-only, or text assembled from
   * fragments). Left unset, the dialog is named by its own rendered title via
   * `aria-labelledby`, so no dialog is ever anonymous.
   */
  ariaLabel?: string
  /** Optional content pinned at the bottom of the modal */
  footer?: React.ReactNode
  /** Optional actions rendered in the header (right side, before the close button) */
  headerActions?: React.ReactNode
  /** Max width of the modal (default: 640px) */
  maxWidth?: number
  /**
   * Stacking layer. `dialog` (default) is the ordinary modal layer. `top`
   * paints above the full-screen overlays (`z-[9999]`: the artifact and file
   * previews' full-screen shells), for a confirm those shells raise themselves —
   * a discard prompt under an opaque full-screen shell is unreachable, and the
   * control that raised it looks dead.
   */
  layer?: 'dialog' | 'top'
  /** Fixed height (e.g. '70vh'). If not set, modal sizes to content up to max-h-[90vh] */
  height?: string
  /** Framer Motion layoutId for card-to-modal expand animation. When set, the modal
   *  morphs from a matching layoutId element instead of using scale+opacity. */
  layoutId?: string
  /** When true, the ACCIDENTAL dismissal paths (backdrop click, Escape) are
   *  ignored; the explicit ones (X button, and any footer Cancel the caller
   *  renders) still close. Set it while a modal holds unsaved user input, so
   *  grazing the backdrop cannot silently destroy a part-filled form. */
  guardAccidentalDismiss?: boolean
  /** When true, EVERY dismissal path (X button, Escape, backdrop) is refused
   *  and the X renders disabled, so the refusal is visible where the user
   *  presses. Set it while a write the modal owns is in flight: a dismissal
   *  mid-write unmounts the modal, and a rejection settling after that has
   *  nowhere to render. The caller keeps its own footer Cancel in step. */
  dismissDisabled?: boolean
  /** Called when the exit animation ends, so a caller can drop content it
   *  kept rendered for that animation. */
  onExitComplete?: () => void
  /** Remove this dialog from focus and pointer input while its own nested
   *  portaled dialog is the active layer. Set it for as long as this modal
   *  has a dialog of its OWN open above it that is portaled outside its panel
   *  (a Radix `Dialog`): the panel goes inert, and its Tab trap stands down
   *  with it (focus-in and focus-restore do not) — the trap's window-capture
   *  listener would otherwise see every Tab pressed in the inner dialog as
   *  focus having left, and pull it back out on each keypress. See
   *  `useDialogFocusTrap`'s `enabled`. */
  interactionDisabled?: boolean
  /** The dialog decides what the agent may do (a trust or approval prompt):
   *  a guide never points at, resolves or reports a control inside it
   *  (`guide/findTargetPolicy.ts`). */
  guideTrustRoot?: boolean
  /** Where focus goes on close, for a modal a Radix menu item opened: the
   *  menu is gone by the time the modal mounts, so the element the trap would
   *  restore is `<body>`. Pass the menu's `openerRef` (`useMenuOpensDialog`);
   *  see `useDialogFocusTrap`'s `returnFocusTo`. */
  returnFocusTo?: React.RefObject<HTMLElement | null>
  /** Blur the page behind the backdrop (default true). Off for a dialog whose
   *  page re-renders while it is open on a phone: each re-render re-blurs the
   *  whole backdrop and costs frames. */
  backdropBlur?: boolean
  /** Move focus into the dialog a frame after it opens (default false), so the
   *  opening tap paints first. See `useDialogFocusTrap`'s `deferFocus`. */
  deferInitialFocus?: boolean
  /** Modal content */
  children: React.ReactNode
}

/** The dialog surface itself — everything except the backdrop. */
type ModalDialogProps = Omit<ModalProps, 'open'> & { maxWidth: number }

const SPRING = { type: 'spring' as const, stiffness: 500, damping: 35 }

/**
 * Mounted ONLY while the modal is open, which is what makes the shared focus
 * trap correct here: `useDialogFocusTrap` keys focus-in / focus-restore to its
 * own mount/unmount, and `Modal` itself stays mounted across open+closed (call
 * sites render `<Modal open={false} …/>`). Wiring the hook into `Modal` would
 * therefore capture the restore target at page load and move focus into a
 * dialog that is not on screen.
 */
function ModalDialog({ onClose, title, ariaLabel, footer, headerActions, maxWidth, height, layoutId, dismissDisabled = false, interactionDisabled = false, guideTrustRoot: trustRootProp = false, returnFocusTo, deferInitialFocus = false, children }: ModalDialogProps) {
  // Asked for, or opened from inside a trust-root region (it portals out of it).
  const trustRoot = useGuideTrustRoot() || trustRootProp
  const dialogRef = useRef<HTMLDivElement | null>(null)
  const [attachScroll, edges, remeasure] = useScrollEdgesY<HTMLDivElement>()
  const panelRef = useCallback((node: HTMLDivElement | null) => {
    dialogRef.current = node
    attachScroll(node)
  }, [attachScroll])
  const hasBody = children != null && children !== false && children !== ''
  const hasFooter = !!footer
  // At its cap the panel keeps its size while a part changes: a title that
  // grows in place, a footer that goes. So each part is watched too.
  useEffect(() => {
    if (!dialogRef.current || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(remeasure)
    for (const part of dialogRef.current.children) ro.observe(part)
    return () => ro.disconnect()
  }, [remeasure, hasBody, hasFooter])
  // MORE_BELOW_MASK's fade, only in the low windows where the dialog itself
  // scrolls: no scrollbar shows at rest, and the buttons can be below the edge.
  const moreBelow = edges.bottom ? '[@media(max-height:280px)]:[mask-image:linear-gradient(to_bottom,black_calc(100%-20px),color-mix(in_srgb,black_35%,transparent))] [@media(max-height:280px)]:[-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-20px),color-mix(in_srgb,black_35%,transparent))]' : ''
  const dismiss = useCallback(() => { if (!dismissDisabled) onClose() }, [dismissDisabled, onClose])
  const reactId = useId()
  const titleId = `${reactId}-title`

  // Focus in on open, restore to whatever opened the dialog on close, Escape
  // dismissal, and the Tab/Shift+Tab trap — one implementation shared with the
  // hand-rolled dialogs (see hooks/useDialogFocusTrap). Implemented here rather
  // than per call site so all ~24 `Modal` users get it.
  // Escape remains on Modal's bubble-phase listener so a nested layer can
  // consume it with preventDefault before the outer dialog decides to close.
  // The trap is one facet of interaction: an inert panel (a nested portaled
  // dialog is the active layer) must not pull Tab back into itself either.
  useDialogFocusTrap(dialogRef, dismiss, { handleEscape: false, enabled: !interactionDisabled, returnFocusTo, deferFocus: deferInitialFocus })
  useEffect(() => {
    if (dialogRef.current) dialogRef.current.inert = interactionDisabled
  }, [interactionDisabled])

  // Keyboard isolation for the whole dialog, the header X button included. The
  // page's global shortcuts bind bubble-phase `document` keydown
  // (useKeyboardShortcuts), and some chords deliberately fire while an input
  // has focus (the Ctrl+digit session jumps, the Settings chord) — unguarded,
  // one of those typed into a part-filled form navigates away and unmounts the
  // dialog with the draft still in it. Modal portals its panel to
  // the body-level overlay root, but portal events still propagate through the React tree,
  // so this one handler on the PANEL (not the backdrop) sees every keystroke
  // inside the dialog and stops it before the page's document-level listener.
  //
  // Escape is excepted, and the exception is load-bearing: Modal's own
  // dismissal is a bubble-phase `window` listener (see the `open` effect
  // below), and stopPropagation() on the synthetic event also stops the native
  // event from travelling on to `window` — a blanket stop would break
  // dismissal for every consumer. (The Radix `ui/dialog` family CAN stop
  // everything because its dismissal is capture-phase; see
  // DialogKeyboardIsolation.test.tsx.) Modal's own Escape/Tab handling is
  // otherwise capture-phase (`useDialogFocusTrap` on window), so the trap
  // survives the stop.
  //
  // One exception to the exception: an Escape the IME owns is cancelling a
  // candidate list, not the dialog — the latch claims it (consuming the native
  // event) so it never reaches the window listener and cannot discard a
  // part-composed draft. The latch is document-tracked because the composing
  // input can be anywhere inside the dialog; ModalDialog is mounted only while
  // open, which is the lifecycle the tracking keys on.
  const imeLatch = useDocumentImeLatch()
  const isolateKeys = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      // `claimSyntheticKey` owns both halves of a decline — it consumes the
      // NATIVE event (so the Escape never reaches Modal's own window
      // listener and cannot discard a part-composed draft) and React's own
      // propagation flag, which React walks when dispatching to component
      // ancestors. An Escape it ACCEPTS is deliberately left to propagate:
      // that is the exception documented above, and Modal's dismissal
      // depends on it.
      imeLatch.claimSyntheticKey(e)
      return
    }
    e.stopPropagation()
  }

  // When layoutId is provided, use layout animation (card morph) — no initial/animate/exit needed.
  // Otherwise, use scale+opacity entrance.
  const motionProps = layoutId
    ? { layoutId, transition: SPRING }
    : {
        initial: { scale: 0.95, opacity: 0 } as const,
        animate: { scale: 1, opacity: 1 } as const,
        exit: { scale: 0.95, opacity: 0 } as const,
        transition: SPRING,
      }

  const dialog = (
    <motion.div
      ref={panelRef}
      role="dialog"
      aria-modal="true"
      aria-hidden={interactionDisabled || undefined}
      // An explicit name wins; otherwise the dialog is named by its own title.
      // `aria-labelledby` is dropped in that case so the two can't disagree.
      aria-label={ariaLabel}
      aria-labelledby={ariaLabel ? undefined : titleId}
      tabIndex={-1}
      onKeyDown={isolateKeys}
      {...(trustRoot ? guideTrustRoot : {})}
      {...motionProps}
      className={`bg-card border border-border rounded-xl shadow-2xl w-full flex flex-col ${interactionDisabled ? 'pointer-events-none' : 'pointer-events-auto'} overflow-hidden [@media(max-height:280px)]:overflow-y-auto ${moreBelow} outline-hidden`}
      style={{ maxWidth, height, maxHeight: '90vh' }}
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-3 px-5 min-h-12 py-2 shrink-0 border-b border-border">
        {/* Four lines at most, in every window: a question has to name what it is
            about, and a name of hundreds of letters without a limit would push the
            buttons off a phone held sideways. In a window up to 280px high, a page at
            400% zoom, title and buttons can leave no room: the body then keeps 48px
            and the dialog scrolls. */}
        <span id={titleId} className="text-base font-semibold text-text-strong line-clamp-4 break-words">{title}</span>
        <div className="flex items-center gap-1.5 shrink-0">
          {headerActions}
          <button
            aria-label={i18nT('components.modal.close')}
            className="p-1.5 rounded-md text-muted hover:text-text hover:bg-bg-hover transition-colors cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:text-muted disabled:hover:bg-transparent"
            disabled={dismissDisabled}
            onClick={dismiss}
          >
            <X size={16} />
          </button>
        </div>
      </div>
      {/* Body — skipped entirely when the caller renders nothing, so a
          footer-only dialog (e.g. the shared confirm with no detail line)
          doesn't show an empty padded band between header and footer. */}
      {hasBody && (
        <div className="flex-1 min-h-0 [@media(max-height:280px)]:min-h-12 overflow-y-auto overflow-x-hidden px-5 py-4">
          {children}
        </div>
      )}
      {/* Footer */}
      {footer && (
        <div className="shrink-0 px-5 py-3 border-t border-border flex items-center justify-end gap-2">
          {footer}
        </div>
      )}
    </motion.div>
  )
  // What the dialog itself portals (a menu, a tip) is part of it too.
  return trustRoot ? <GuideTrustRootProvider>{dialog}</GuideTrustRootProvider> : dialog
}

export default function Modal({ open, onClose, onExitComplete, maxWidth = 640, guardAccidentalDismiss = false, dismissDisabled = false, layer = 'dialog', backdropBlur = true, ...rest }: ModalProps) {
  const top = layer === 'top'
  /** Backdrop + Escape only. Suppressed while the caller guards unsaved input
   *  and while every dismissal is refused. */
  const softDismiss = useCallback(() => {
    if (!guardAccidentalDismiss && !dismissDisabled) onClose()
  }, [guardAccidentalDismiss, dismissDisabled, onClose])
  // A modal in a Crew hidden behind another one keeps its state for the return,
  // so an Escape aimed at the Crew in front must not close it.
  const crewHidden = useLocalCrewHidden()

  useEffect(() => {
    if (!open) return
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => { document.body.style.overflow = prevOverflow }
  }, [open])

  // A layout effect, so Escape is armed in the same commit that puts the
  // dialog in the DOM. A passive effect runs a task later when the open came
  // from a default-priority update (a fetch answering, as the unscanned-download
  // confirm does), and an Escape pressed in that gap was dropped.
  useLayoutEffect(() => {
    if (!open) return
    // Skip an Escape a nested layer already consumed. Overlays that render above
    // this modal call preventDefault on their own Escape handling.
    const handler = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && !crewHidden) softDismiss()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [open, softDismiss, crewHidden])

  // Portal to the body-level overlay root: fixed positioning does not escape an
  // ancestor's clip-path, transform, or filter, and modals can mount inside
  // those shells.
  return <OverlayPortal>
    <AnimatePresence onExitComplete={onExitComplete}>
      {open && (
        <>
          <motion.div
            data-testid="modal-backdrop"
            className={`fixed inset-0 bg-bg/60 ${backdropBlur ? 'backdrop-blur-md' : ''} ${top ? 'z-[10000]' : 'z-[100]'}`}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.15 }}
            onClick={softDismiss}
          />
          <div className={`fixed inset-0 ${top ? 'z-[10001]' : 'z-[101]'} flex items-center justify-center p-safe-or-8 pointer-events-none`}>
            <ModalDialog onClose={onClose} maxWidth={maxWidth} dismissDisabled={dismissDisabled} {...rest} />
          </div>
        </>
      )}
    </AnimatePresence>
  </OverlayPortal>
}
