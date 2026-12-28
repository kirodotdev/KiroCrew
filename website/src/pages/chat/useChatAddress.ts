import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, type NavigateOptions, type To } from 'react-router-dom'
import { useLiveLocationKey } from '../../hooks/useRenderedLocationIsCurrent'

export interface ChatAddress {
  /** Whether the browser still stands on the chat page's own history entry. */
  ownsAddress: () => boolean
  /** Navigates only while `ownsAddress()`; answers whether it did. */
  writeAddress: (to: To, options?: NavigateOptions) => boolean
  /** Changes when Back returns to the page's entry after a write was held. */
  addressReturnTick: number
}

/**
 * The one way the chat page writes its own address.
 *
 * `BrowserRouter` applies a history change inside `startTransition`, so a page
 * the person has left stays mounted, and keeps running its effects, until the
 * next page has loaded its code and rendered. A write in that window replaces
 * the address they went to and brings them back to the chat. So the page writes
 * only on an entry that is its own: the one it last committed, or the one its
 * own last write made and the router has not committed yet (a second session
 * switch builds on the first).
 *
 * A held write needs no retry of its own after a navigation inside the chat
 * page: the new entry's commit re-runs whatever depends on `location.key`. Back
 * to the committed entry changes no key, so `addressReturnTick` reports it.
 */
export function useChatAddress(): ChatAddress {
  const navigate = useNavigate()
  const { key } = useLocation()
  const liveKey = useLiveLocationKey()
  const committedKeyRef = useRef(key)
  const writtenKeyRef = useRef<string | undefined>(undefined)
  const heldRef = useRef(false)
  const [addressReturnTick, setAddressReturnTick] = useState(0)
  // In an effect, not in render: a render React throws away commits nothing.
  useLayoutEffect(() => {
    committedKeyRef.current = key
    heldRef.current = false
  }, [key])

  const ownsAddress = useCallback(() => {
    const live = liveKey()
    const owns = live === undefined || live === committedKeyRef.current || live === writtenKeyRef.current
    if (!owns) heldRef.current = true
    return owns
  }, [liveKey])

  const writeAddress = useCallback((to: To, options?: NavigateOptions) => {
    if (!ownsAddress()) return false
    void navigate(to, options)
    writtenKeyRef.current = liveKey()
    return true
  }, [liveKey, navigate, ownsAddress])

  useEffect(() => {
    const onPopState = () => {
      if (!heldRef.current || !ownsAddress()) return
      heldRef.current = false
      setAddressReturnTick(n => n + 1)
    }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [ownsAddress])

  return { ownsAddress, writeAddress, addressReturnTick }
}
