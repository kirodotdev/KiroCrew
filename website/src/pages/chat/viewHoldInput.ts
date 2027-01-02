/**
 * Input that arrives while the chat page still shows the chat being left (`store/viewHold.ts`).
 *
 * The rule, from the click on a session to the moment the page shows it:
 *
 * - Input ends the hold before anything of the page sees it, so it meets the clicked chat. What
 *   was in the message box before the click stays the old chat's draft. What is typed, pasted or
 *   dropped after it goes to the clicked chat: the page moves the caret to that chat's box when
 *   it changes, and the browser inserts the character where the caret is.
 * - A key or a press that could act on a chat does nothing more: Enter, Escape and the person's
 *   own stop shortcut are dropped, and a press on the chat or its side panel presses no control.
 *   The person aimed at the old chat, and what is there belongs to the clicked one by then.
 * - A plain press on another session is the one thing the hold stays for: it is the next pick.
 *
 * Listens on the window in the capture phase, ahead of React and of every listener below it. The
 * other listeners of that phase look at an event (a tip that closes, the kind of the last input)
 * and none acts on a chat.
 */
import { loadPanelToggleOverrides, matchPanelToggleEvent } from '../../lib/panelToggleShortcuts'

/** What acts on the chat the page shows: the chat pane, the side panel in the shell's column,
 *  and on a phone the side panel over the page and the title row in the shell's bar. */
const onChatSurface = (at: Element): boolean =>
  at.closest('[data-chat-scope], #activity-bar-slot, [data-chat-side-panel], #mobile-topbar-slot, #mobile-topbar-trail-slot') !== null
/** Controls drawn inside a session row, which do something else than open it. */
const ROW_CONTROL = 'button, a, input, textarea, [data-fork], [data-close]'
/** Keys that type nothing and move nothing. Push-to-talk can be bound to one. */
const SILENT_KEY = /^(Shift|Control|Alt|AltGraph|Meta|CapsLock|Fn|F\d+)$/

/** `keep`: the hold stays. `pass`: it ends, and the event goes on. `quiet`: it ends, no handler
 *  sees the event, and the browser does its own part. `drop`: it ends, and so does the event. */
type Verdict = 'keep' | 'pass' | 'quiet' | 'drop'

function keyVerdict(e: KeyboardEvent): Verdict {
  if (e.key === 'Enter' || e.key === 'Escape') return 'drop'
  if (matchPanelToggleEvent(e, loadPanelToggleOverrides()) === 'stop-turn') return 'drop'
  // A shortcut, or the start of one: it asks for the same thing whichever chat is open.
  if (e.ctrlKey || e.metaKey || e.altKey || SILENT_KEY.test(e.key)) return 'pass'
  // A character, or a key that edits or moves. The handlers it was sent to belong to the session
  // row that was clicked, or to a card that is not painted yet.
  return 'quiet'
}

function opensAnotherSession(e: MouseEvent, at: Element): boolean {
  const row = at.closest('[data-session-row]')
  return !!row && row.getAttribute('aria-current') !== 'true' && !at.closest(ROW_CONTROL)
    && e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey
}

function pressVerdict(e: MouseEvent): Verdict {
  const at = e.target instanceof Element ? e.target : null
  if (!at) return 'pass'
  if (opensAnotherSession(e, at)) return 'keep'
  return onChatSurface(at) ? 'drop' : 'pass'
}

function listen(types: readonly string[], listener: (e: Event) => void): () => void {
  for (const type of types) window.addEventListener(type, listener, true)
  return () => { for (const type of types) window.removeEventListener(type, listener, true) }
}

/** Take the rest of a press whose `pointerdown` was dropped away from every handler, the click
 *  at its end included. The browser still moves the focus and the caret. */
function dropRestOfPress(): void {
  const stops = [
    listen(['mousedown', 'pointerup', 'mouseup'], e => { e.stopImmediatePropagation() }),
    listen(['click', 'auxclick'], e => { e.preventDefault(); e.stopImmediatePropagation(); done() }),
    // The next press or key: this one ended without a click.
    listen(['pointerdown', 'pointercancel', 'keydown'], () => { done() }),
  ]
  const done = () => { for (const stop of stops) stop() }
}

/** Call *end* before any input reaches the page. Returns the stop, which *end* is expected to call. */
export function watchHeldInput(end: () => void): () => void {
  const act = (e: Event, verdict: Verdict) => {
    if (verdict === 'keep') return
    end()
    if (verdict === 'pass') return
    e.stopImmediatePropagation()
    if (verdict !== 'drop') return
    if (e.type === 'pointerdown') dropRestOfPress()
    else e.preventDefault()
  }
  const stops = [
    listen(['keydown'], e => { act(e, keyVerdict(e as KeyboardEvent)) }),
    listen(['pointerdown', 'click'], e => { act(e, pressVerdict(e as MouseEvent)) }),
    listen(['paste', 'drop', 'dragenter', 'dragover', 'beforeinput', 'compositionstart'], e => { act(e, 'pass') }),
  ]
  return () => { for (const stop of stops) stop() }
}
