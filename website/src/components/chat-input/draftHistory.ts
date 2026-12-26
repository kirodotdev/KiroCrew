import { useCallback, useMemo, useRef } from 'react'
import { livePromptHistoryCursor, promptHistoryAtOldest, promptHistoryKeyEngages, replayPromptHistory, stepPromptHistory, type PromptHistoryCursor, type PromptHistoryItem, type PromptHistoryStep } from '../composerPromptHistory'
import type { PasteBlock } from '../../utils/pasteTokens'
import type { HeldPromptRecall } from './heldPromptRecall'

interface RecallTarget {
  onChange: (v: string) => void
  onBlocksChange?: (blocks: PasteBlock[]) => void
  inputRef: React.RefObject<HTMLTextAreaElement>
}

/** Puts a history step's prompt in the composer. */
function applyRecall(
  cursorRef: React.MutableRefObject<PromptHistoryCursor | null>,
  step: PromptHistoryStep,
  current: string,
  cursor: PromptHistoryCursor | null,
  { onChange, onBlocksChange, inputRef }: RecallTarget,
): void {
  cursorRef.current = step.cursor
  // ↑ on the oldest entry resolves to the text already shown: consume the
  // key so the caret does not jump, but leave the value alone.
  if (step.writes || step.cursor === null || step.text !== current || cursor === null) {
    onChange(step.text)
    onBlocksChange?.(step.pastes ?? [])
    // A recalled prompt leaves the caret at its end, as readline does; the
    // first-line ↑ gate lets the next ↑ keep walking older from there.
    // Deferred to next frame so the controlled textarea has re-rendered with
    // the new value first.
    requestAnimationFrame(() => {
      const el = inputRef.current
      if (!el) return
      const p = el.value.length
      el.setSelectionRange(p, p)
    })
  }
}

/* The draft's own prompt history: ↑/↓ recall of the prompts this slot sent.
   The explicit undo/redo snapshots live in chat-core
   (`chat-core/composer/undoHistory.ts`), shared with the app-SDK embed. */
/** ↑/↓ recall of the prompts this slot sent (oldest → newest). The keydown
 *  owner decides WHETHER a key may recall (no menu open, no IME, no
 *  modifier); this owns what recall does, and when history mode ends.
 *  `held` holds an ↑ that needs the chat's server prompts until they are read. */
export function usePromptHistory(held?: HeldPromptRecall) {
  // Prompt history navigation: null = not browsing. The cursor names its entry
  // (see composerPromptHistory.ts) so it survives `sentMessages` changing
  // underneath it; a ref keeps it across re-renders between keystrokes.
  const historyCursorRef = useRef<PromptHistoryCursor | null>(null)
  /** Exit history mode when `value` diverges from the recalled message (the
   *  user edited it, or the send pipeline cleared it). */
  const exitIfDiverged = useCallback((value: string) => {
    historyCursorRef.current = livePromptHistoryCursor(historyCursorRef.current, value)
  }, [])
  /** Prompt-history browsing belongs to the slot it started in. */
  const endBrowsing = useCallback(() => {
    historyCursorRef.current = null
  }, [])
  const recall = useCallback((e: React.KeyboardEvent<HTMLTextAreaElement>, { sentMessages, current, blocks, onChange, onBlocksChange, inputRef }: {
    sentMessages: PromptHistoryItem[]
    current: string
    blocks: PasteBlock[]
    onChange: (v: string) => void
    onBlocksChange?: (blocks: PasteBlock[]) => void
    inputRef: React.RefObject<HTMLTextAreaElement>
  }) => {
    const ta = e.currentTarget
    const cur = current
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
    const cursor = livePromptHistoryCursor(historyCursorRef.current, cur)
    historyCursorRef.current = cursor
    const direction = e.key === 'ArrowUp' ? 'older' : 'newer'
    // A selection is never a history step: the key collapses it natively.
    if (ta.selectionStart !== ta.selectionEnd) return
    if (held?.join(direction)) {
      e.preventDefault()
      return
    }
    if (!promptHistoryKeyEngages(direction, cur, ta.selectionStart, cursor !== null)) return
    const target = { onChange, onBlocksChange, inputRef }
    const caret = ta.selectionStart
    if (direction === 'older' && held?.hold(cur, (items, { text, keys }) => {
      // A held ↑ lands only where the person still is: in this composer,
      // editable, on the draft it was pressed on.
      const el = inputRef.current
      if (!el || el !== document.activeElement || el.readOnly || el.value !== text) return
      const at = livePromptHistoryCursor(historyCursorRef.current, text)
      const step = replayPromptHistory(items, at, keys, text, caret, blocks)
      if (step) applyRecall(historyCursorRef, step, text, at, target)
    }, promptHistoryAtOldest(sentMessages, cursor))) {
      e.preventDefault()
      return
    }
    const step = stepPromptHistory(sentMessages, cursor, direction, cur, blocks)
    if (!step) return
    applyRecall(historyCursorRef, step, cur, cursor, target)
    e.preventDefault()
  }, [held])
  return useMemo(() => ({ exitIfDiverged, endBrowsing, recall }), [exitIfDiverged, endBrowsing, recall])
}
