/**
 * Whether the owner is using a chat's input box. On a computer or a tablet the tray stands over the page, and a
 * new card does not bring it up over a box in use (`DecisionTray`). On a phone nothing comes up by itself.
 *
 * In use: a box on screen holds a draft, or it was pressed or typed in and still has the cursor. A cursor
 * the page put there by itself, as a chat does when it opens, is not use.
 */
import { chromeQueryAll } from '../../pages/chat/appChrome'

/** The field a chat types in: the dashboard's own (`ChatInput`) and an app's embedded chat (`app-sdk`). */
const FIELD = '[data-composer-input], [data-composer-editor]'
/** The whole box around it: a press beside the text, or on the box's own buttons, puts the cursor back in it. */
const BOX = '.input-area'

const onScreen = (el: HTMLElement) => el.checkVisibility?.() !== false

/** A draft in a box on screen: its text, or a file or a quote waiting to be sent with it (`data-composer-draft`). */
function draftOnScreen(): boolean {
  return chromeQueryAll(document, '[data-composer-draft]').some(onScreen)
    || chromeQueryAll<HTMLTextAreaElement>(document, 'textarea[data-composer-editor]').some(f => f.value.trim() !== '' && onScreen(f))
}

export class ComposerUse {
  private box: Element | null = null
  private heard: AbortController | null = null

  /** Listens until `stop`. *onType* is told as the owner types in a box. */
  start(onType: () => void): void {
    this.stop()
    const how = { capture: true, signal: (this.heard = new AbortController()).signal }
    const boxOf = (e: Event) => {
      const at = e.target instanceof Element ? e.target : null
      return at?.closest(BOX) ?? at?.closest(FIELD) ?? null
    }
    document.addEventListener('pointerdown', e => { this.box = boxOf(e) ?? this.box }, how)
    // `beforeinput` too: the rich editor writes the text itself, so no `input` follows.
    for (const type of ['beforeinput', 'input', 'compositionstart']) {
      document.addEventListener(type, e => {
        if (!(e.target instanceof Element) || !e.target.closest(FIELD)) return
        this.box = boxOf(e)
        onType()
      }, how)
    }
    // The cursor left it. Read a moment later: a window that is left keeps the cursor where it was.
    document.addEventListener('focusout', e => {
      const box = this.box
      if (!box || !(e.target instanceof Node) || !box.contains(e.target)) return
      setTimeout(() => { if (this.box === box && !box.contains(document.activeElement)) this.box = null })
    }, how)
  }

  stop(): void {
    this.heard?.abort()
    this.heard = null
    this.box = null
  }

  get active(): boolean {
    const at = document.activeElement
    return (at !== null && at.matches(FIELD) && this.box?.contains(at) === true) || draftOnScreen()
  }
}
