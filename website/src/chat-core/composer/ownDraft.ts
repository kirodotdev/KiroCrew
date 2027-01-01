/**
 * Whether what a composer holds is the person's own, every part of it: typed, pasted or dictated.
 *
 * Each mounted field has its own `OwnDraft`, and what made an edit decides. The person's edits are
 * noted; a set by the page (a follow-up option, a widget's or a link's text, a rewritten prompt, a
 * picked mention, a draft brought back) and an undo or redo are not. From then on the draft is not
 * theirs, whatever they add or take away, until the field is empty and they write anew.
 *
 * A send of such a draft carries it as `typed`, which lets the agent's browser open a local address
 * in it (`url_gate.named_origins`). Nothing outlasts the field: not a send, nor a visit to another
 * chat, nor a reload.
 *
 * The record also keeps the narrower answer: whether the text is the person's *typing*, letter for
 * letter. In Approve for me a dangerous command runs when the person asked for it, so a send says
 * `meta.typedOnly` (`TYPED_ONLY_META_KEY`, `dashboard/turn_own_words.py`) only for text that keys,
 * an input method or a short paste put in the box. A drop, a long paste, dictation and what the
 * composer writes itself do not count.
 */
import { useLayoutEffect } from 'react'
import { shouldCollapse } from '../../utils/pasteTokens'

/** What a browser calls an edit made with the keyboard, an input method or a paste. */
const TYPING = new Set([
  'insertText', 'insertCompositionText', 'insertFromComposition', 'insertReplacementText',
  'insertLineBreak', 'insertParagraph', 'insertFromPaste',
])

export interface OwnDraft {
  /** The person's edit turned `before` into `after`; `typing` when `isTypedInput` made it. */
  edit: (before: string, after: string, typing?: boolean) => void
  /** A paste of `clipboard` is about to edit the field. A long one is not typing. */
  pasted: (clipboard: string) => void
  /** `text` when it is the draft and every part of it was typed. */
  typedOf: (text: string) => string | undefined
  /** The field shows `text` now. Anything but the person's last edit ends their draft. */
  shows: (text: string) => void
  /** Software wrote through the field itself, which reads as an edit, or the field went away. */
  drop: () => void
  /** `text`, as it is sent, when it is the draft and every part of it is the person's. */
  of: (text: string) => string | undefined
}

/** The text this edit inserted, including when a keyboard pastes without a clipboard event. */
function insertedText(before: string, after: string): string {
  const shared = Math.min(before.length, after.length)
  let prefix = 0
  while (prefix < shared && before[prefix] === after[prefix]) prefix++
  let suffix = 0
  while (suffix < shared - prefix && before[before.length - 1 - suffix] === after[after.length - 1 - suffix]) suffix++
  return after.slice(prefix, after.length - suffix)
}

export function newOwnDraft(): OwnDraft {
  /** What the person's last edit left in the field; '' when what it holds is not theirs. */
  let mine = ''
  /** The same for typing: '' once anything else wrote a part of the draft. */
  let typed = ''
  let longPaste = false
  return {
    edit: (before, after, typing = false) => {
      const fresh = !before.trim()
      if (fresh || before === mine) mine = after
      // An edit that leaves the typed text as it is changes nothing: a paste handler writes the
      // value it has just inserted a second time.
      if (after !== typed) {
        typed = typing && !longPaste && (fresh || before === typed) && !shouldCollapse(insertedText(before, after)) ? after : ''
      }
      longPaste = false
    },
    pasted: clipboard => { longPaste = shouldCollapse(clipboard) },
    shows: text => {
      if (text !== mine) mine = ''
      if (text !== typed) typed = ''
    },
    drop: () => { mine = ''; typed = ''; longPaste = false },
    of: text => (text.trim() && text === mine ? text : undefined),
    typedOf: text => (text.trim() && text === typed ? text : undefined),
  }
}

/** Whether the person made this change of a field: they typed, pasted, dropped or deleted. An undo
 *  or a redo can bring back anything the field ever held, and an event with no type is a script's. */
export function isOwnInput(event: Event): boolean {
  const type = (event as InputEvent).inputType ?? ''
  return type.startsWith('insert') || type.startsWith('delete')
}

/** Whether this edit is typing. Not a drop, and not text the composer wrote as if it were typed
 *  (`writeTextareaEdit`). */
export function isTypedInput(event: Event): boolean {
  const { inputType: type = '', composerWrote, data, dataTransfer } = event as InputEvent & { composerWrote?: boolean }
  return !composerWrote && (TYPING.has(type) || type.startsWith('delete'))
    && !shouldCollapse(data ?? dataTransfer?.getData('text/plain') ?? '')
}

/** Keeps `own` to its field, which shows `text`, the draft of `chat`. */
export function useOwnDraft(own: OwnDraft, chat: string | null | undefined, text: string): void {
  useLayoutEffect(() => own.shows(text), [own, text])
  useLayoutEffect(() => () => own.drop(), [own, chat])
}
