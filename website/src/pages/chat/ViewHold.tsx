/**
 * The chat page's hold (`store/viewHold.ts`) in React: while a clicked session is being read,
 * the page keeps the chat on screen and the sessions sidebar already shows the click.
 *
 * `ViewHoldHost` puts the page under a store of its own, so every component of the page, the
 * side panel and the phone's title row in the shell included, shows one chat and changes with
 * it in one commit. `LiveStore` gives a part of the page the real store back. `useAppStore()`
 * is the real store everywhere, for what reads it at an event or after an await.
 */
import { createContext, useContext, useEffect, useLayoutEffect, useMemo, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { Provider, ReactReduxContext, type ReactReduxContextValue } from 'react-redux'
import { useAppStore } from '../../store'
import { createViewHold, type ViewHold, type ViewHoldEnv } from '../../store/viewHold'
import { watchHeldInput } from './viewHoldInput'

const browserEnv: ViewHoldEnv = {
  later: (run, ms) => { const id = setTimeout(run, ms); return () => clearTimeout(id) },
  // Asks for a frame now. The change takes longer than one, so the frame is due when it ends,
  // and the browser paints the page before it runs what the change left for later.
  changing: () => { requestAnimationFrame(() => {}) },
  commit: apply => { flushSync(apply) },
  visible: () => document.visibilityState === 'visible',
  watchInput: watchHeldInput,
}

type PageHold = Pick<ViewHold, 'begin' | 'held' | 'setAllowed'>

/** For a session list drawn outside a chat page: there is no page to hold. */
const NO_HOLD: PageHold = { begin: () => {}, held: () => null, setAllowed: () => {} }

const PageHoldContext = createContext<PageHold>(NO_HOLD)
const LiveReduxContext = createContext<ReactReduxContextValue | null>(null)

export function ViewHoldHost({ children }: { children: ReactNode }) {
  const live = useAppStore()
  const outside = useContext(ReactReduxContext)
  // A page drawn inside another one: what is around it is that page's store.
  const outermost = useContext(LiveReduxContext)
  const hold = useMemo(() => createViewHold(live, browserEnv), [live])
  useEffect(() => () => { hold.dispose() }, [hold])
  return (
    <LiveReduxContext.Provider value={outermost ?? outside}>
      <PageHoldContext.Provider value={hold}>
        <Provider store={hold.store}>{children}</Provider>
      </PageHoldContext.Provider>
    </LiveReduxContext.Provider>
  )
}

/** The hold of the page this component is in. */
export function useViewHold(): PageHold {
  return useContext(PageHoldContext)
}

/** Say whether the page draws one chat. In any other layout it follows a click at once. */
export function useViewHoldGate(drawsOneChat: boolean): void {
  const hold = useViewHold()
  useLayoutEffect(() => { hold.setAllowed(drawsOneChat) }, [hold, drawsOneChat])
}

/** Its children read the real store: they follow a click at once. */
export function LiveStore({ children }: { children: ReactNode }) {
  const live = useContext(LiveReduxContext)
  return live ? <ReactReduxContext.Provider value={live}>{children}</ReactReduxContext.Provider> : <>{children}</>
}
