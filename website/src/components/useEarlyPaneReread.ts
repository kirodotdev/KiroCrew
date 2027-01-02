/** `useEarlyChatReread` for a chat pane: the pane's own re-read puts the newer page up. */
import { useCallback } from 'react'
import { reReadPane } from '../hooks/useWebSocket'
import { useEarlyChatReread } from '../hooks/useEarlyChatReread'
import { useAppDispatch } from '../store'

export function useEarlyPaneReread(slotKey: string, connected: boolean, loaded: boolean): void {
  const dispatch = useAppDispatch()
  const reRead = useCallback((slot: string) => reReadPane(dispatch, slot, true), [dispatch])
  useEarlyChatReread(slotKey, connected && loaded, reRead)
}
