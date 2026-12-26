import type { RefCallback } from 'react'
import { useContainerWidth } from './useContainerWidth'
import { useIsMobile } from './useIsMobile'

/** The narrowest column that holds a list and the details of one item beside it. */
const SIDE_BY_SIDE_MIN_WIDTH = 640

/**
 * Whether the details of an item take the place of its list: on a phone, and in a
 * column too narrow for both, such as a tablet's beside the Settings menu. The ref
 * goes on the element whose width the two would share.
 */
export function useDetailsInPlace<T extends HTMLElement>(): [RefCallback<T>, boolean] {
  const [ref, width] = useContainerWidth<T>()
  const phone = useIsMobile()
  return [ref, phone || (width !== null && width < SIDE_BY_SIDE_MIN_WIDTH)]
}
