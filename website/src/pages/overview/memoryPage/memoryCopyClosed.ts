/**
 * The copy notices a person closed on the Copy to… status block, kept in this
 * browser's `localStorage` (`kirocrew:memory-copy-closed`) so a reload keeps
 * them closed. Not backed up to the host (`lib/uiPrefs.ts`): a closed notice
 * is about one copy, not a setting.
 *
 * Each entry is the count the notice showed when it was closed, under a key
 * naming the job, the run where that matters, and the notice. The notice shows
 * again once its count grows past that. A new copy is a new job and a new Undo a
 * new run, so either one brings its notice back.
 * shortcut: only the newest 200 entries are kept; an older one shows again if
 * its job is still listed, which takes far more copies than a page lists.
 */
import { useCallback, useEffect, useState } from 'react'
import { safeGetItem, safeSetItem } from '../../../utils/safeStorage'

export const CLOSED_NOTICES_KEY = 'kirocrew:memory-copy-closed'
/** Same-tab writes fire no `storage` event, so every open row hears this one. */
const CHANGED_EVENT = 'kirocrew:memory-copy-closed-changed'
const LIMIT = 200

type Closed = Record<string, number>

function readClosed(): Closed {
  try {
    const value: unknown = JSON.parse(safeGetItem(CLOSED_NOTICES_KEY) || '{}')
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
    return Object.fromEntries(Object.entries(value).filter(([, count]) => typeof count === 'number' && Number.isFinite(count)))
  } catch { return {} }
}

/** `isClosed(key, count)`: the person closed this notice at this count or more.
 *  `close(key, count)`: remember that they closed it at *count*. */
export function useClosedNotices() {
  const [closed, setClosed] = useState(readClosed)
  useEffect(() => {
    const reread = () => setClosed(readClosed())
    window.addEventListener(CHANGED_EVENT, reread)
    window.addEventListener('storage', reread)
    return () => { window.removeEventListener(CHANGED_EVENT, reread); window.removeEventListener('storage', reread) }
  }, [])
  const isClosed = useCallback((key: string, count: number) => key in closed && closed[key] >= count, [closed])
  const close = useCallback((key: string, count: number) => {
    const next = readClosed()
    delete next[key]
    next[key] = count
    const keys = Object.keys(next).slice(-LIMIT)
    safeSetItem(CLOSED_NOTICES_KEY, JSON.stringify(Object.fromEntries(keys.map(name => [name, next[name]]))))
    window.dispatchEvent(new Event(CHANGED_EVENT))
  }, [])
  return { isClosed, close }
}
