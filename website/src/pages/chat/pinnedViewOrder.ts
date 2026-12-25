import { useCallback, useSyncExternalStore } from 'react'
import { PINNED_VIEWS, type ViewKind } from '../../hooks/usePanelTabs'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../../utils/safeStorage'

/**
 * The order of the side panel's permanent pinned views (Changes / Artifacts /
 * Files), as the person dragged them. One order per browser, not per chat:
 * the three views are in every chat's strip, so an order that changed with
 * the chat would move them under the pointer on every switch.
 *
 * Only the permanent block is ordered here. The tabs a host or a setting puts
 * ahead of it (the Crew tab, Summary under Pin Summary) keep their place,
 * since that place is what pinning them means.
 */
export const PINNED_VIEW_ORDER_KEY = 'mc-side-panel-pinned-order'

/**
 * A stored value as a full ordering of `PINNED_VIEWS`. Unknown or repeated
 * entries are dropped, and a view the value leaves out goes after the rest in
 * its default place, so a view added in a later build still shows and a
 * corrupt value reads as the default order.
 */
export function resolvePinnedViewOrder(raw: string | null): ViewKind[] {
  let stored: unknown = null
  try { stored = raw ? JSON.parse(raw) : null } catch { stored = null }
  const known = new Set<string>(PINNED_VIEWS)
  const kept: ViewKind[] = []
  if (Array.isArray(stored)) {
    for (const k of stored) {
      if (typeof k === 'string' && known.has(k) && !kept.includes(k as ViewKind)) kept.push(k as ViewKind)
    }
  }
  return [...kept, ...PINNED_VIEWS.filter(k => !kept.includes(k))]
}

/**
 * `order` with the views in `visibleNext` put back in that order, in the
 * positions they held. A view the host withholds (`hiddenViews`) is not in the
 * drag's list, and it keeps its own position instead of being dropped or
 * moved to the end.
 */
export function applyVisiblePinnedOrder(order: readonly ViewKind[], visibleNext: readonly string[]): ViewKind[] {
  const visible = order.filter(k => visibleNext.includes(k))
  if (visible.length !== visibleNext.length) return [...order]
  const queue = visibleNext as readonly ViewKind[]
  let i = 0
  return order.map(k => (visibleNext.includes(k) ? queue[i++] : k))
}

const listeners = new Set<() => void>()
// The snapshot is cached by its raw string, so useSyncExternalStore sees the
// same array until the stored value changes.
let cachedRaw: string | null | undefined
let cachedOrder: ViewKind[] = [...PINNED_VIEWS]
// An order storage refused to keep (private mode, a full quota). It holds for
// this page load, so a drag still lands instead of snapping back.
let unsaved: ViewKind[] | null = null

function readOrder(): ViewKind[] {
  if (unsaved) return unsaved
  const raw = safeGetItem(PINNED_VIEW_ORDER_KEY)
  if (raw !== cachedRaw) {
    cachedRaw = raw
    cachedOrder = resolvePinnedViewOrder(raw)
  }
  return cachedOrder
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb)
  // A drag in another browser tab writes the key there, and `storage` fires
  // only in the OTHER tabs, so this hears exactly the writes the in-page
  // listeners cannot. Without it a tab kept showing the old order, and its next
  // drag saved that old order back over the newer one. A `null` key is a
  // `localStorage.clear()`. A newer order from another tab also replaces one
  // this tab could not save.
  const onStorage = (e: StorageEvent) => {
    if (e.key !== PINNED_VIEW_ORDER_KEY && e.key !== null) return
    unsaved = null
    cb()
  }
  window.addEventListener('storage', onStorage)
  return () => {
    listeners.delete(cb)
    window.removeEventListener('storage', onStorage)
  }
}

/** Persist `order` and tell every mounted side panel. */
export function writePinnedViewOrder(order: readonly ViewKind[]): void {
  const next = resolvePinnedViewOrder(JSON.stringify(order))
  const current = readOrder()
  if (next.every((k, i) => k === current[i])) return
  unsaved = safeSetItem(PINNED_VIEW_ORDER_KEY, JSON.stringify(next)) ? null : next
  listeners.forEach(l => l())
}

/** `order` is Changes / Artifacts / Files, the order nobody has dragged. */
export function isDefaultPinnedViewOrder(order: readonly ViewKind[]): boolean {
  return order.length === PINNED_VIEWS.length && order.every((k, i) => k === PINNED_VIEWS[i])
}

/**
 * Forget the dragged order, so the views go back to the default one. The key
 * is removed rather than set to today's default, so a later build that changes
 * the default applies here too. Other open tabs hear the removal through
 * `storage`, as they hear a drag.
 */
export function resetPinnedViewOrder(): void {
  unsaved = null
  safeRemoveItem(PINNED_VIEW_ORDER_KEY)
  listeners.forEach(l => l())
}

/** Test seam: forget the cached and unsaved order, so a test that made storage
 *  refuse a write leaves nothing for the next one. */
export function __resetPinnedViewOrderForTests(): void {
  unsaved = null
  cachedRaw = undefined
  cachedOrder = [...PINNED_VIEWS]
}
registerModuleStateReset(__resetPinnedViewOrderForTests)

/** The stored order, and a setter that takes the drag's list of visible views. */
export function usePinnedViewOrder(): [ViewKind[], (visibleNext: readonly string[]) => void] {
  const order = useSyncExternalStore(subscribe, readOrder, readOrder)
  const reorder = useCallback((visibleNext: readonly string[]) => {
    writePinnedViewOrder(applyVisiblePinnedOrder(readOrder(), visibleNext))
  }, [])
  return [order, reorder]
}
