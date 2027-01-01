/**
 * Enter in the panel's request field, pressed before the person can see the field.
 *
 * The panel has the keys a moment before its face shows, since the window takes the face's size
 * first (`AWAY_ATTR`). Nothing goes that the person has not seen, so such an Enter waits until the
 * field shows, and then sends the words it was pressed on. It sends nothing once the person edited
 * them, also back to what they were, a Stop was pressed, the field lost the keys or the panel hid:
 * the person went on.
 */
import { useCallback, useEffect, useMemo, useRef } from 'react'
import { AWAY_ATTR } from '../../components/pressArm'
import { afterPaint } from '../../lib/pageDrawn'

/** What a person who goes on does in the field: an edit, or leaving it. */
const GOES_ON = ['input', 'blur'] as const

interface Waits {
  /** Whether the person can see the field. */
  inView: () => boolean
  /** The field's words now. */
  words: () => string
  send: () => void
}

export interface EnterOnceShown {
  /** An Enter in *field*, which is not in view yet: the last one is the one that waits. */
  wait: (field: HTMLElement) => void
  callOff: () => void
}

export function useEnterOnceShown({ inView, words, send }: Waits): EnterOnceShown {
  const waiting = useRef<() => void>(() => {})
  const callOff = useCallback(() => waiting.current(), [])
  useEffect(() => callOff, [callOff])
  const wait = useCallback((field: HTMLElement) => {
    callOff()
    const pressedOn = words()
    let over = false
    const end = () => {
      over = true
      shows.disconnect()
      for (const type of GOES_ON) field.removeEventListener(type, end)
    }
    const shows = new MutationObserver(() => {
      void afterPaint().then(() => {
        if (over || !inView()) return
        end()
        if (field.isConnected && words() === pressedOn) send()
      })
    })
    shows.observe(document.documentElement, { attributes: true, attributeFilter: [AWAY_ATTR], subtree: true })
    for (const type of GOES_ON) field.addEventListener(type, end)
    waiting.current = end
  }, [callOff, inView, words, send])
  return useMemo(() => ({ wait, callOff }), [wait, callOff])
}
