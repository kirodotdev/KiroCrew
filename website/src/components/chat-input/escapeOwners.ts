/* Shared Escape-precedence probe for the composer.
 *
 * The composer binds Escape to two things that must YIELD to anything already
 * holding Escape on the page: cancelling an in-flight optimize
 * (optimizeEscape.ts) and discarding a live/draining dictation (voice.ts).
 * Escape never stops a running turn. Both ask the same question
 * — "is some other surface the current Escape owner?" — so they ask it in ONE
 * place rather than each carrying its own copy of the selector (the drift a
 * second copy invites: one gets a carve-out, the other does not, and the two
 * disagree about who owns Escape).
 *
 * A surface counts as an Escape owner when it is open and will itself answer
 * Escape (close, dismiss, cancel). Two markers name them:
 *
 *   - `[role="dialog"]` — modal dialogs, the command bar, snip/confirm
 *     overlays. These bind Escape on `window` and own it over the composer;
 *     one presence check defers to every one of them rather than enumerating
 *     them by name.
 *
 *   - `[data-escape-owner]` — a NON-dialog surface that nonetheless answers
 *     Escape from its own document-level handler WITHOUT `role="dialog"` and
 *     WITHOUT `preventDefault` (so neither the dialog probe nor a
 *     `defaultPrevented` check would see it). The embedded file preview
 *     (MarkdownPanel) and the in-session message-search bar are the two such
 *     surfaces today: both close on Escape from a document listener that does
 *     not stop the event, so without this marker a single Escape would BOTH
 *     close the surface AND cancel an optimize / discard dictation. The attribute
 *     is set by the surface only while it actually owns Escape.
 *
 * Surfaces registered on the Escape stack (hooks/useEscapeLayer) are ordered
 * there instead and need no marker.
 *
 * The notification banner is deliberately NOT marked. Its window handler
 * already skips an Escape whose `defaultPrevented` is set, and both composer
 * claimants preventDefault the Escape they take before it bubbles to
 * document. So a focused composer keeps its own Escape (cancel the
 * optimize, discard the dictation) and the card stays; marking the banner would make
 * one pending card silently disable both bindings.
 *
 * `[data-escape-passthrough]` opts a surface OUT even though it carries
 * `role="dialog"`: ComputerUseLiveView is a strictly read-only panel open
 * ALONGSIDE a focused composer that never steals focus or claims Escape, so
 * the probe must not treat it as an owner.
 *
 * SessionControlHost deliberately stays in the `[role="dialog"]` set: it is a
 * non-modal dialog that does NOT steal focus. It closes from an Escape stack
 * layer that consumes the press, but an Escape that layer declines (IME, a
 * dialog in front) reaches the document unstopped, so the probe still keeps
 * that press from discarding a dictation while the popover is open.
 */

/** True when the press comes from inside a dialog other than `own`: that
 *  dialog holds focus and answers its own Escape, often from a bubble listener
 *  the Escape stack would otherwise starve (the command bar). A dialog that is
 *  a stack layer yields such a press (issue #25202). The nearest dialog
 *  around the target counts, so a dialog nested inside `own` also wins. */
export function escapeFromAnotherDialog(e: KeyboardEvent, own: Element | null): boolean {
  const dialog = dialogAround(e.target)
  return dialog != null && dialog !== own
}

/** The nearest dialog holding `node`, or null. */
export function dialogAround(node: EventTarget | null): Element | null {
  return node instanceof Element ? node.closest('[role="dialog"]:not([data-escape-passthrough])') : null
}

/** True when the press comes from inside an open menu or listbox, or a surface
 *  marked `[data-escape-owner]`, that answers Escape off the stack (a Radix
 *  menu listens on document capture and skips a defaultPrevented press). A
 *  long-lived layer under such a surface yields the press to it, as its old
 *  bubble listener let the menu answer first (issue #25202). */
export function escapeFromOpenMenu(e: KeyboardEvent): boolean {
  return e.target instanceof Element
    && e.target.closest('[role="menu"], [role="listbox"], [data-escape-owner]') != null
}

/** True when a surface other than the composer currently owns Escape. The
 *  selector is inlined (not an ALL-CAPS module constant) so the strict-i18n
 *  gate, which inspects ALL-CAPS constants for user copy, does not read this
 *  CSS selector as an untranslated string. */
export function anotherEscapeOwnerIsOpen(): boolean {
  return typeof document !== 'undefined'
    && document.querySelector('[role="dialog"]:not([data-escape-passthrough]), [data-escape-owner]') != null
}
