import { useCallback, useSyncExternalStore } from 'react'
import { api } from '../api/client'
import { store, useAppDispatch } from '../store'
import { setAgentSwitchNotice } from '../store/chatSlice'
import { errMessage } from '../utils/thunkError'
import { i18nT } from '../i18n/t'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { readsOfflineNow } from '../lib/offlineReading'
import { useSlotPick } from './useSlotPick'

/* The session the user last moved here, in memory only: it marks a move, so a
 * session created into a folder, or seen after a reload, is never marked. */
let movedSlot: string | null = null
const movedListeners = new Set<() => void>()
export function setMovedSlot(key: string | null) {
  if (movedSlot === key) return
  movedSlot = key
  movedListeners.forEach(l => l())
}
registerModuleStateReset(() => setMovedSlot(null))
export function useMovedSlot(): string | null {
  return useSyncExternalStore(cb => { movedListeners.add(cb); return () => { movedListeners.delete(cb) } }, () => movedSlot)
}

/** Options for a single move. */
export type MoveSlotOptions = {
  /**
   * Called once the server has ACKNOWLEDGED this move.
   *
   * The optimistic write lands in the store immediately, which is not the same
   * fact: a caller that treats the store as proof (the drag-move undo bar) would
   * offer an undo before the original move is durable, and the two writes can
   * then race and cancel each other.
   *
   * Runs with the request itself, so it still fires after the calling component
   * unmounted or fired another move: a per-call `mutate` callback is dropped in
   * both cases.
   */
  onCommitted?: () => void
}

/**
 * Single source of truth for moving a chat session into a folder (or to root).
 *
 * Both the sidebar row menus and the session-header dropdown — plus the
 * sidebar's drag-to-folder — assign a slot to a folder with the same optimistic
 * semantics (`useSlotPick`): the row moves at once, and goes back if the server
 * refuses the move. Callers stay stateless — they just call
 * `move(slotKey, folderId)`.
 */
export function useMoveSlotToFolder(): (
  slotKey: string,
  folderId: string | null,
  opts?: MoveSlotOptions,
) => void {
  const dispatch = useAppDispatch()
  const { mutate } = useSlotPick()
  // `mutate` is referentially stable across renders, so the returned callback is too.
  return useCallback((slotKey: string, folderId: string | null, opts?: MoveSlotOptions) => {
    // An embedded pane offline moves nothing: the optimistic move would show a
    // filing the gateway never receives.
    if (readsOfflineNow(store.getState().dashboard)) return
    mutate({
      ...folderWrite(slotKey, folderId, opts?.onCommitted),
      // The session just jumped back to where it was: say so, with the
      // gateway's reason (a Bot's folder, a folder that changed owner), or the
      // rollback reads as the move never having been asked for.
      onRefused: err => {
        const title = i18nT('hooks.useMoveSlotToFolder.move_refused')
        const reason = errMessage(err)
        dispatch(setAgentSwitchNotice(reason ? { title, message: reason, error: true } : { message: title, error: true }))
      },
    })
  }, [dispatch, mutate])
}

/**
 * The same move, as a promise that settles with the server's answer: resolves
 * once the write is acknowledged and rejects with its error after the rollback.
 *
 * For a caller that must not report success before the move is durable, or
 * must show the failure itself (the session menus' New folder dialog, which
 * has just created the destination). The promise is per call, so a second move
 * through the same hook cannot swallow this one's outcome the way per-call
 * `mutate` callbacks can. Callers own the rejection.
 */
export function useMoveSlotToFolderAsync(): (slotKey: string, folderId: string | null) => Promise<void> {
  const { mutateAsync } = useSlotPick()
  return useCallback(
    async (slotKey: string, folderId: string | null) => { await mutateAsync(folderWrite(slotKey, folderId)) },
    [mutateAsync],
  )
}

/** The move itself. The async hook's callers show a refusal themselves, so only
 *  the fire-and-forget one above puts it on the shell banner. */
const folderWrite = (slotKey: string, folderId: string | null, onCommitted?: () => void) => ({
  key: slotKey,
  patch: { folder_id: folderId || undefined },
  send: () => api.setSlotFolder(slotKey, folderId).then(answer => {
    setMovedSlot(slotKey)
    onCommitted?.()
    return answer
  }),
})
