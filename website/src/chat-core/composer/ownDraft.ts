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
 */
import { useLayoutEffect } from 'react'

export interface OwnDraft {
  /** The person's edit turned `before` into `after`. */
  edit: (before: string, after: string) => void
  /** The field shows `text` now. Anything but the person's last edit ends their draft. */
  shows: (text: string) => void
  /** Software wrote through the field itself, which reads as an edit, or the field went away. */
  drop: () => void
  /** `text`, as it is sent, when it is the draft and every part of it is the person's. */
  of: (text: string) => string | undefined
}

export function newOwnDraft(): OwnDraft {
  /** What the person's last edit left in the field; '' when what it holds is not theirs. */
  let mine = ''
  return {
    edit: (before, after) => { if (!before.trim() || before === mine) mine = after },
    shows: text => { if (text !== mine) mine = '' },
    drop: () => { mine = '' },
    of: text => (text.trim() && text === mine ? text : undefined),
  }
}

/** Whether the person made this change of a field: they typed, pasted, dropped or deleted. An undo
 *  or a redo can bring back anything the field ever held, and an event with no type is a script's. */
export function isOwnInput(event: Event): boolean {
  const type = (event as InputEvent).inputType ?? ''
  return type.startsWith('insert') || type.startsWith('delete')
}

/** Keeps `own` to its field, which shows `text`, the draft of `chat`. */
export function useOwnDraft(own: OwnDraft, chat: string | null | undefined, text: string): void {
  useLayoutEffect(() => own.shows(text), [own, text])
  useLayoutEffect(() => () => own.drop(), [own, chat])
}
