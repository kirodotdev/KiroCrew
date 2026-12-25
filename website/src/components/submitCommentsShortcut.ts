import { useEffect, useSyncExternalStore, type RefObject } from 'react'
import { chordMatchesEvent, loadShortcutOverrides, SHORTCUT_OVERRIDES_EVENT, shortcutEntry, type Chord, type ShortcutPlatform } from '../lib/shortcutRegistry'
import { loadPanelToggleOverrides, PANEL_TOGGLE_SHORTCUTS_EVENT } from '../lib/panelToggleShortcuts'
import { chordMatchesEvent as customChordMatchesEvent, hasCustomChord, loadQuickSearchConfig, QUICK_SEARCH_SHORTCUT_EVENT } from '../lib/quickSearchShortcut'
import { editableEventTarget } from '../utils/editableTarget'
import { openModalDialog } from '../guide/openModalDialog'
import { useActionShortcutHint } from '../hooks/useActionShortcutHint'
import { useDocumentImeLatch } from '../hooks/useImeGuard'
import { elementOnScreen } from '../hooks/paneVisibility'
import { formatChordCaps, IS_MAC, shortcutPlatform } from '../hooks/useKeyboardShortcuts'
import { useLocalCrewHidden } from './overlayRoot'
import { i18nT } from '../i18n/t'

/**
 * True when the user has bound `chord` to another action in Settings (a panel
 * toggle or Stop, a registry action, a custom quick-search chord). That action
 * keeps the key even while it cannot run. Both the listener and what the list
 * advertises ask this one question, so a list never names a key it would not
 * answer.
 */
function isBoundToAnotherAction(chord: Chord, platform: ShortcutPlatform): boolean {
  const mac = platform === 'mac'
  const key = {
    key: chord.key,
    code: '',
    metaKey: mac && !!chord.mod,
    ctrlKey: !!chord.ctrl || (!mac && !!chord.mod),
    altKey: !!chord.alt,
    shiftKey: !!chord.shift,
  }
  if (Object.values(loadPanelToggleOverrides()).some(bound => bound && customChordMatchesEvent(key, bound, mac))) return true
  if (Object.values(loadShortcutOverrides()).some(bound => bound && chordMatchesEvent(key, bound, platform))) return true
  const quickSearch = loadQuickSearchConfig()
  return hasCustomChord(quickSearch) && customChordMatchesEvent(key, quickSearch.custom, mac)
}

/**
 * True while the submit chord is bound to another action in Settings. The
 * lists stand down and the shortcuts reference leaves the row out, so neither
 * names a key that would not send.
 */
export function isSubmitCommentsChordTaken(): boolean {
  const platform = shortcutPlatform()
  const chord = shortcutEntry('submit-comments')?.defaults[platform]
  return !!chord && isBoundToAnotherAction(chord, platform)
}

/** Every store a binding can change in announces it; `storage` covers another tab. */
function subscribeBindingChanges(onChange: () => void): () => void {
  const events = [PANEL_TOGGLE_SHORTCUTS_EVENT, SHORTCUT_OVERRIDES_EVENT, QUICK_SEARCH_SHORTCUT_EVENT, 'storage']
  for (const event of events) window.addEventListener(event, onChange)
  return () => {
    for (const event of events) window.removeEventListener(event, onChange)
  }
}

/** `isSubmitCommentsChordTaken`, followed as bindings change: the one reading the lists and the shortcuts reference share. */
export function useSubmitCommentsChordTaken(): boolean {
  return useSyncExternalStore(subscribeBindingChanges, isSubmitCommentsChordTaken)
}

/**
 * Roles that only hold other content. Focus resting on one (the full-screen
 * dialog, the file preview's scroll region) leaves the chord to the list.
 * Every other role keeps the key, so a role this set forgets is a dead chord
 * and never a batch sent from a widget.
 */
const STRUCTURAL_ROLES = new Set([
  'dialog', 'alertdialog', 'region', 'group', 'tabpanel', 'document',
  'presentation', 'navigation', 'complementary', 'toolbar', 'list', 'listitem', 'status', 'note',
])

/**
 * True when this keydown is the submit chord of a pending comment list (a
 * file's Submit All, an artifact's Submit) and that list may take it.
 *
 * The chord is listened for on the document, so a batch is sent from wherever
 * the focus rests after the last comment was added. That reach is why every
 * other owner of the key is ruled out here:
 *
 * - a chord explicitly bound to another action stays with that action, even
 *   while its control is unavailable; listener order never decides its owner;
 * - a modal dialog that does not hold the list owns the keyboard, including
 *   both field exceptions below;
 * - a text field keeps its key (the chat composer sends with it, the code
 *   editor opens a line, a comment row saves its edit, a comment box with a
 *   draft adds it). Two fields hand it over: `instruction`, the list's own
 *   "overall instruction" box, whose text goes with the batch, and a comment
 *   box with nothing typed, which has nothing to add;
 * - a focused control keeps its own Enter: a native one, or any element whose
 *   role, or an ancestor's, is not one of the container roles in
 *   `STRUCTURAL_ROLES`. The list's own `submit` button is the one exception:
 *   a browser that does not press a button on a modified Enter would leave
 *   the chord dead on the very control that names it;
 * - a key another handler has claimed and a held key's repeats are never a
 *   submit. An empty comment box claims every Enter so that none types a line
 *   break; that claim is not a use.
 *
 * The caller rules out a key an input method is composing with.
 */
export function isSubmitCommentsChord(
  e: KeyboardEvent,
  chord: Chord,
  platform: ShortcutPlatform,
  list: { root: HTMLElement | null; submit: HTMLElement | null; instruction: HTMLElement | null },
): boolean {
  if (e.repeat || !chordMatchesEvent(e, chord, platform)) return false
  if (isBoundToAnotherAction(chord, platform)) return false
  const modal = openModalDialog()
  if (modal && (!list.root || !modal.contains(list.root))) return false
  const field = editableEventTarget(e)
  const emptyCommentBox = !!field?.closest('[data-comment-box]') && (field as Partial<HTMLTextAreaElement>).value?.trim() === ''
  if (e.defaultPrevented && !emptyCommentBox) return false
  if (field) return field === list.instruction || emptyCommentBox
  if (!(e.target instanceof Element)) return false
  if (list.submit?.contains(e.target)) return true
  if (e.target.closest('button, a[href], area[href], summary, details, input, select, textarea, audio[controls], video[controls], iframe, object, embed')) return false
  for (let node: Element | null = e.target; node; node = node.parentElement) {
    const role = node.getAttribute('role')
    if (role === null) continue
    const tokens = role.trim().split(/\s+/)
    if (!tokens.every(token => STRUCTURAL_ROLES.has(token))) return false
    // A dialog that is not modal (a popover the shell focuses) still has the
    // user's attention: a key inside it is the list's only when it holds the list.
    if (tokens.some(token => token === 'dialog' || token === 'alertdialog') && list.root && !node.contains(list.root)) return false
  }
  return true
}

/** The roots of the lists whose chord is on, in the order they came on screen. */
const listsOnScreen: RefObject<HTMLElement>[] = []

/**
 * True when `root` is the one list that may answer this key. Every list
 * listens on the document, so with two on screen each would send its batch.
 * The list that holds the key's target owns it; a key from anywhere else goes
 * to the list that came on screen last, the one the user last began to
 * comment in.
 */
function ownsSubmitKey(root: RefObject<HTMLElement>, target: EventTarget | null): boolean {
  const holder = target instanceof Node ? listsOnScreen.find(list => list.current?.contains(target)) : undefined
  return (holder ?? listsOnScreen[listsOnScreen.length - 1]) === root
}

/**
 * True when something is drawn over the submit button (a maximized terminal,
 * a sheet, a drawer), so a pointer could not press it. Such a surface hides
 * the list without closing it, opening a modal dialog or taking the focus out
 * of it, so no flag names it: the button is hit-tested when the key arrives.
 */
function covered(submit: HTMLElement | null): boolean {
  return !!submit && !elementOnScreen(submit)
}

/**
 * Fired on the document when the chord presses a submit button. A pointer
 * press on that button closes an empty selection comment box (it lands
 * outside the box); the key has no pointer, so the box listens for this.
 */
export const SUBMIT_COMMENTS_PRESS_EVENT = 'kirocrew:submit-comments-press'

/**
 * Presses `button` for the key: the focus first (a field the click closes, or
 * one that would take what is typed while the send is in flight, must not
 * keep it), then the click.
 */
function press(button: HTMLElement): void {
  document.dispatchEvent(new Event(SUBMIT_COMMENTS_PRESS_EVENT))
  button.focus()
  button.click()
}

/**
 * The keyboard twin of a pending comment list's submit button
 * (`submit-comments` in the shortcut registry), shared by the file viewer's
 * list and the artifact submit bar so the two cannot drift.
 *
 * While `onScreen` (the list is the one the user is looking at, with
 * something to send) the chord presses the button itself. It therefore sends
 * what a click sends, the open instruction included, and a button that is off
 * refuses it the same way. A list behind another Crew stands down, as does
 * every list while shortcuts are turned off in Settings or the chord is bound
 * to another action there. A button something is drawn over is not pressed
 * (`covered`). With two lists on
 * screen, one key sends one batch (`ownsSubmitKey`).
 *
 * Returns what the list shows: `hint`, a line of text under the pending
 * count that names the chord, and `ariaKeyshortcuts` for the button. The line
 * is always in view, so the button has no tooltip to repeat it. Both are
 * absent while the chord is off or `canSubmit` is false (the button is off:
 * offline, or a send in flight), so nothing advertises a key that would do
 * nothing. The components render what this returns and gate nothing
 * themselves.
 */
export function useSubmitCommentsChord(onScreen: boolean, list: {
  root: RefObject<HTMLElement>
  submit: RefObject<HTMLElement>
  instruction: RefObject<HTMLElement>
}, canSubmit: boolean): { hint?: string; ariaKeyshortcuts?: string } {
  const hint = useActionShortcutHint('submit-comments')
  const boundElsewhere = useSubmitCommentsChordTaken()
  const crewHidden = useLocalCrewHidden()
  const chord = onScreen && !crewHidden && !boundElsewhere ? hint?.chord : undefined
  // The keydown that commits an input method's candidate can report
  // `isComposing` false; the latch covers it.
  const ime = useDocumentImeLatch(!!chord)
  const { root, submit, instruction } = list
  useEffect(() => {
    if (!chord) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (ime.isLatched()) return
      if (!ownsSubmitKey(root, e.target)) return
      const button = submit.current
      const onButton = e.target instanceof Node && !!button?.contains(e.target)
      // A held chord repeats, and Firefox presses a focused button on each
      // repeat by itself: one key down is one send.
      if (e.repeat && onButton && chordMatchesEvent(e, chord, shortcutPlatform())) { e.preventDefault(); return }
      if (!isSubmitCommentsChord(e, chord, shortcutPlatform(), { root: root.current, submit: submit.current, instruction: instruction.current })) return
      if (covered(button)) {
        // Firefox presses a focused button on this chord by itself.
        if (onButton) e.preventDefault()
        return
      }
      if (!ime.claimKey(e)) return
      e.preventDefault()
      // A button that is off (offline, a send in flight) is left alone, and so is the focus.
      if (button && !button.closest('[aria-disabled="true"], :disabled')) press(button)
    }
    listsOnScreen.push(root)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      listsOnScreen.splice(listsOnScreen.indexOf(root), 1)
    }
  }, [chord, ime, root, submit, instruction])
  if (!chord || !canSubmit) return {}
  // The caps are a value in the string, as in the side panel toggle's tooltip
  // (`reclickPanelToggle`), so each platform's string names its own keys.
  const shortcut = formatChordCaps(chord, 'submit-comments').join(IS_MAC ? '' : '+')
  return {
    hint: i18nT('components.commentOverlay.submit_all_hint', { shortcut }),
    ariaKeyshortcuts: hint?.ariaKeyshortcuts,
  }
}
