import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import { snapSelectionOutOfTokens } from '../chat-core/composer/pasteEditor'
import type { PasteBlock } from '../utils/pasteTokens'
import { isMacOSPlatform } from '../utils/platform'

/* The macOS Home / End rule both composer editors share, and its textarea half.
   The rich-text half is composerLineEdge.ts. Nothing here may import `lexical`:
   that engine is a lazy chunk, and the textarea composer loads without it. */

/** Which end of the caret's visual line a key press targets. */
export type LineEdge = 'start' | 'end'

/** A claimed Home / End press: the target edge, and whether Shift extends the selection to it. */
export interface LineEdgeIntent {
  edge: LineEdge
  extend: boolean
}

type LineEdgeKeyEvent = Pick<
  KeyboardEvent,
  'key' | 'altKey' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'isComposing' | 'keyCode'
>

/**
 * Map a keydown to a visual-line edge, or null when the key keeps its native
 * behaviour. On macOS a bare Home / End in a text field scrolls (or does
 * nothing) instead of moving the caret; every other platform already
 * moves the caret, so only macOS is claimed. Shift extends the selection to
 * the edge instead of moving the caret. Any Alt / Cmd / Ctrl chord keeps its
 * own meaning, and a key that belongs to an IME composition (`isComposing` or
 * the 229 placeholder keyCode) is left to the IME.
 */
export function lineEdgeForKey(event: LineEdgeKeyEvent, mac: boolean): LineEdgeIntent | null {
  if (!mac) return null
  if (event.key !== 'Home' && event.key !== 'End') return null
  if (event.altKey || event.ctrlKey || event.metaKey) return null
  if (event.isComposing || event.keyCode === 229) return null
  return { edge: event.key === 'Home' ? 'start' : 'end', extend: event.shiftKey }
}

/**
 * On macOS, move the caret of the focused textarea to the edge of its visual
 * (wrapped) line on Home / End, or extend the selection there with Shift.
 * Returns true when it claimed the key.
 *
 * In Chromium and WebKit `Selection.modify` acts on the focused textarea's own
 * caret, so the browser's layout finds the row. Firefox keeps that caret apart
 * from the document selection `modify` moves, so there the key stays native.
 *
 * An edge inside a paste token snaps out of it at once: a letter typed before
 * the next frame would land in the token and drop its paste.
 */
export function handleTextareaLineEdgeKey(event: ReactKeyboardEvent<HTMLTextAreaElement>, blocks: PasteBlock[]): boolean {
  const intent = lineEdgeForKey(event.nativeEvent, isMacOSPlatform())
  if (!intent || /Firefox\//.test(navigator.userAgent)) return false
  const selection = window.getSelection()
  if (typeof selection?.modify !== 'function') return false
  event.preventDefault()
  selection.modify(intent.extend ? 'extend' : 'move', intent.edge === 'start' ? 'backward' : 'forward', 'lineboundary')
  snapSelectionOutOfTokens(event.currentTarget, blocks, intent.edge === 'start')
  return true
}
