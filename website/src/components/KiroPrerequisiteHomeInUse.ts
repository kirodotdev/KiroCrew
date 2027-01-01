import { createContext, useContext, useSyncExternalStore } from 'react'
import { ReactReduxContext } from 'react-redux'
import type { AppStore } from '../store'

const noStore = () => () => {}

/**
 * The gate has not decided yet whether this page gets a setup screen
 * (`FirstRunSignInHold`). First run's own chapters wait for it: one that opened
 * now would vanish again under that screen.
 */
export const SetupUndecidedContext = createContext(false)

/**
 * Whether the session list names a chat that holds a message.
 *
 * The gateway takes a home with such a chat for one that was set up
 * (`_established_installation`), and the list is on the page well before the
 * setup status is. An empty chat proves nothing: the first page of a new home
 * opens one.
 */
export function useHomeInUse(): boolean {
  // A gate rendered with no dashboard store knows of no chat.
  const store = useContext(ReactReduxContext)?.store as AppStore | undefined
  return useSyncExternalStore(
    store ? store.subscribe : noStore,
    () => !!store?.getState().dashboard?.slots.some(slot => slot.messages > 0),
  )
}
