import { useCallback, useEffect, useState } from 'react'

/** How long a press on a locked control shows its reason. */
export const LOCK_NOTE_MS = 2000

/**
 * The reason a locked control shows when pressed: on touch the hover tip never
 * shows, so the press is the only moment to say why it does nothing. `note`
 * counts presses (0: nothing shown), so a caller can re-read its position on
 * each one; it clears after LOCK_NOTE_MS, on `clear` (blur) and when the lock
 * lifts. Used by the rail's locked toggle and the preview's locked expand toggle.
 */
export function useLockNote(locked: boolean): { note: number; press: () => void; clear: () => void } {
  const [note, setNote] = useState(0)
  useEffect(() => {
    if (!note) return
    const t = setTimeout(() => setNote(0), LOCK_NOTE_MS)
    return () => clearTimeout(t)
  }, [note])
  useEffect(() => { if (!locked) setNote(0) }, [locked])
  const press = useCallback(() => setNote(n => n + 1), [])
  const clear = useCallback(() => setNote(0), [])
  return { note, press, clear }
}
