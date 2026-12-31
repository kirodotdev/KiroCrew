/** The unread set "Unread, then newest" orders by, held so the list does not
 *  jump under the person: the open chat stays in the unread part after opening it
 *  marked it read, and nothing re-sorts while the list is hovered or pressed. */
import { useEffect, useMemo, useRef, useState } from 'react'

interface Seen {
  openKey: string | null
  unread: ReadonlySet<string>
  held: string | null
}

/** The open chat to keep in the unread part: it is unread now, was unread in the
 *  last set seen (opening it is what marked it read), or was already held and is
 *  still the open chat. Opening another chat lets it go. */
export function nextHeldOpen(seen: Seen, openKey: string | null, unread: ReadonlySet<string>): string | null {
  if (!openKey) return null
  if (unread.has(openKey) || seen.unread.has(openKey)) return openKey
  return seen.openKey === openKey && seen.held === openKey ? openKey : null
}

/** `unread` plus the held open chat; while `frozen` (the list is hovered or
 *  pressed, or a drag runs) the set last drawn, so a chat turning unread in the
 *  background moves only once the pointer or keyboard leaves the list. `openKey`
 *  is null while the sort is off, which holds nothing. */
export function useUnreadFirst({ unread, openKey, frozen }: {
  unread: ReadonlySet<string>
  openKey: string | null
  frozen: boolean
}): ReadonlySet<string> {
  // Adjusted during render, React's state-from-props pattern, so no frame draws
  // the opened chat in its read place before the hold applies.
  const [seen, setSeen] = useState<Seen>({ openKey, unread, held: null })
  let held = seen.held
  if (seen.openKey !== openKey || seen.unread !== unread) {
    held = nextHeldOpen(seen, openKey, unread)
    setSeen({ openKey, unread, held })
  }
  const live = useMemo(() => (held && !unread.has(held) ? new Set([...unread, held]) : unread), [unread, held])
  // What the last commit drew, recorded after it commits, as the unread-first
  // folder hold does.
  const drawnRef = useRef(live)
  const shown = frozen ? drawnRef.current : live
  useEffect(() => { drawnRef.current = shown }, [shown])
  return shown
}
