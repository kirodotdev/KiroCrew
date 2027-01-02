/**
 * The held step approvals each composer draws above itself, by its chat.
 *
 * An approval belongs to its chat, so both the run's card in the transcript and
 * the stack above that chat's composer (`KasComposerApprovals`) can draw it. The
 * buttons show once: while the composer's copy is on screen, the card leaves
 * them to it. A surface whose composer draws none (a crew window, a crew
 * worker's view, a composer in terminal mode) has nothing here for its chat, so
 * its card keeps its own.
 */
import { useLayoutEffect, useMemo, useSyncExternalStore } from 'react'

interface ComposerCopy {
  slotId: string
  /** The approvals' keys, one a line. */
  keys: string
}

const copies = new Set<ComposerCopy>()
const listeners = new Set<() => void>()

function notify(): void {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Called by the composer's stack: it draws the approvals of `keys` for `slotId`'s chat. */
export function useNoteComposerApprovals(slotId: string | null, keys: readonly string[]): void {
  const joined = keys.join('\n')
  // A layout effect, so the card's copy is gone before the composer's is painted.
  useLayoutEffect(() => {
    if (!slotId || !joined) return
    const copy: ComposerCopy = { slotId, keys: joined }
    copies.add(copy)
    notify()
    return () => {
      copies.delete(copy)
      notify()
    }
  }, [slotId, joined])
}

/** The keys of the approvals on screen above the composer of `slotId`'s chat. */
export function useApprovalsAboveComposer(slotId: string | null): ReadonlySet<string> {
  const joined = useSyncExternalStore(subscribe, () =>
    [...copies].filter(copy => copy.slotId === slotId).map(copy => copy.keys).join('\n'),
  )
  return useMemo(() => new Set(joined.split('\n')), [joined])
}
