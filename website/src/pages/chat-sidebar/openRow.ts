/**
 * A session row opens its session: its click, Enter or Space, and its source chip.
 *
 * The page keeps the chat it shows until this one's rows are here (`ViewHold`), and the hold
 * has to start before the switch is dispatched. `onSelectSlot` is what the list's host does
 * with the pick, after it.
 */
import { useCallback } from 'react'
import { useAppDispatch } from '../../store'
import { switchSlot } from '../../store/chatSlice'
import { useViewHold } from '../chat/ViewHold'

export function useOpenRow(onSelectSlot: ((key: string) => void) | undefined): (key: string) => void {
  const dispatch = useAppDispatch()
  const hold = useViewHold()
  return useCallback((key: string) => {
    hold.begin(key)
    void dispatch(switchSlot({ key, announceOnMissing: true, gesture: true }))
    onSelectSlot?.(key)
  }, [dispatch, hold, onSelectSlot])
}
