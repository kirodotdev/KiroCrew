import { useCallback, useMemo, useRef, type MutableRefObject } from 'react'
import { usePromptStash, type PromptStashSendResult, type PromptStashState } from '../../hooks/usePromptStash'
import type { PasteBlock } from '../../utils/pasteTokens'
import { isTouchDevice } from '../../utils/isTouchDevice'
import { isMac } from '../../utils/platform'

/** The composer's prompt-stash wiring: the chord label, the undo reseed, the
 *  hook itself and where its rows mount. ChatInput is the only caller. */
export function useComposerPromptStash({
  enabled, slotId, value, blocks, onChange, onBlocksChange, reseedUndoHistory, inert, attachmentCount,
  pendingFiles, onPendingFilesChange, rowsInOverflow, menuGlyph, trackSendRef,
}: {
  enabled: boolean
  slotId: string | null | undefined
  value: string
  blocks: PasteBlock[]
  onChange: (value: string) => void
  onBlocksChange?: (blocks: PasteBlock[]) => void
  reseedUndoHistory: (text: string, blocks: PasteBlock[]) => void
  /** Live dictation rebuilds the text from a snapshot taken when capture
   *  began, so a stash or restore mid-dictation would be overwritten, and a
   *  stash under it would bring back paste tokens whose blocks were cleared.
   *  Both actions wait until dictation settles, and while the composer is
   *  disabled or optimizing. */
  inert: boolean
  /** The attachments the stash does not keep: staged session references, a
   *  staged quote, an upload still in flight and a selected knowledge chip.
   *  Any makes both actions refuse, since stashing would leave them for the
   *  next send and restoring would not bring them back. Folder references are
   *  `@dir/` tokens in the text, so they travel with it. */
  attachmentCount: number
  /** The staged files. They travel with the draft when the host can replace
   *  them (`onPendingFilesChange`); without it they refuse like the rest. */
  pendingFiles: string[]
  onPendingFilesChange?: (files: string[]) => void
  /** The rows live in the ⋯ overflow instead of "+" (a bare file picker on the
   *  collapsible touch host, or no "+" at all). */
  rowsInOverflow: boolean
  menuGlyph: string
  trackSendRef: MutableRefObject<((send: () => PromptStashSendResult) => void) | null>
}): {
  promptStash: PromptStashState
  promptStashChord: string
  stashTouchHost: boolean
  stashInOverflow: boolean
} {
  // From the platform, not the `isMac` prop: only one host passes that prop,
  // and the chord label must be right in split panes and the side chat too.
  const promptStashChord = isMac ? '⌘S' : 'Ctrl+S'
  // The stash's composer writes (clear on stash, restore, swap) are programmatic
  // replacements of text whose only other copy is the stash entry just written
  // or deleted, so they reseed the undo history instead of recording a step.
  // Both composers use this host history: Lexical routes UNDO_COMMAND to it
  // through `onHistoryStep`, so the reseed must run for Lexical too.
  const onReseed = useCallback((text: string, b: PasteBlock[]) => {
    reseedUndoHistory(text, b)
  }, [reseedUndoHistory])
  const promptStash = usePromptStash({
    slotKey: enabled ? slotId : null, value, blocks, onChange, onBlocksChange, onReseed,
    inert, chordLabel: promptStashChord,
    attachmentCount: attachmentCount + (onPendingFilesChange ? 0 : pendingFiles.length),
    files: onPendingFilesChange ? pendingFiles : undefined, onFilesChange: onPendingFilesChange,
    // Copy follows the input method: a keyboard user in a narrow window
    // still has the chord, even though the rows mount in the overflow.
    touch: isTouchDevice(),
    menuGlyph,
  })
  trackSendRef.current = promptStash.trackSend
  // The stash rows need a pointer/touch host wherever there is a session to
  // stash for: the "+" menu, or on a host with no "+" the overflow behind
  // `composer-more-trigger`, which `stashInOverflow` mounts (see ChatInput's
  // bottom icon row).
  const stashTouchHost = enabled && !!slotId
  return { promptStash, promptStashChord, stashTouchHost, stashInOverflow: stashTouchHost && rowsInOverflow }
}

type SteerOpts = { auto?: boolean; text?: string }

/** The composer's send and steer, routed through the prompt stash's
 *  `trackSend` so a restored draft's entry is kept until the host confirms
 *  delivery. `useComposerPromptStash` fills `trackSendRef`; it is created after
 *  these (it needs the undo history), hence the ref. */
export function usePromptStashTrackedSends(
  onSend: () => void | Promise<boolean>,
  onSteer: ((opts?: SteerOpts) => void | Promise<boolean>) | undefined,
) {
  const trackSendRef = useRef<((send: () => PromptStashSendResult) => void) | null>(null)
  const onSendTracked = useCallback(() => {
    const track = trackSendRef.current
    if (track) track(onSend)
    else void onSend()
  }, [onSend])
  // A composer steer consumes the draft like a send. A follow-up chip's steer
  // carries its own `text` and leaves the composer alone, so it is not tracked.
  const onSteerTracked = useMemo(() => onSteer && ((opts?: SteerOpts) => {
    const track = trackSendRef.current
    if (track && !opts?.text) track(() => onSteer(opts))
    else void onSteer(opts)
  }), [onSteer])
  return { trackSendRef, onSendTracked, onSteerTracked }
}
