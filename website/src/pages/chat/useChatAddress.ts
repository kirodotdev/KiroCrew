import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, type NavigateOptions, type To } from 'react-router-dom'
import { useLiveLocationKey } from '../../hooks/useRenderedLocationIsCurrent'

/** `?new=1` entries whose chat was created while the person was leaving them, as
 *  entry key -> chat key. The entry still says `new=1`, and this outlives the
 *  page, so coming Back opens that chat instead of creating a second one. */
export const landedNewChats = new Map<string, string>()

/** The address of a chat a `?new=1` link just created. */
export function newChatAddress(key: string, embedMode?: string): string {
  return embedMode ? `/embed/chat/${key}` : `/chat?sid=${encodeURIComponent(key)}`
}

export interface ChatAddress {
  /** The key of the history entry the browser stands on, which can be ahead of
   *  the rendered `location.key`. Undefined for a navigator that cannot say. */
  liveKey: () => string | undefined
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
 * switch builds on the first). That last one counts only until it commits or the
 * person goes Back or Forward: after that its entry is theirs, not the page's.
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
    if (writtenKeyRef.current === key) writtenKeyRef.current = undefined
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
      // Back or Forward took the browser off the uncommitted write.
      writtenKeyRef.current = undefined
      if (!heldRef.current || !ownsAddress()) return
      heldRef.current = false
      setAddressReturnTick(n => n + 1)
    }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [ownsAddress])

  return { liveKey, ownsAddress, writeAddress, addressReturnTick }
}
