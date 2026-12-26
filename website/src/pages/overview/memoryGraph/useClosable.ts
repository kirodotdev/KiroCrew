import { useState } from 'react'

/** A failure the person can close: `shown` is it until they close it, then
 *  null. Closed means this failure: a new one (another value, as every failed
 *  read brings, or any failure a read left once `retrying` ends) shows again,
 *  whatever its text. */
export function useClosable<T>(failure: T | null | undefined, retrying = false): [shown: T | null, close: () => void] {
  const [closed, setClosed] = useState<unknown>(null)
  // A read that ends brings its own outcome: the failure it leaves is a new one.
  // The reset is set while rendering, so React applies it before the render that
  // ends the read commits, and a close made once the failure shows stays.
  const [was, setWas] = useState(retrying)
  if (was !== retrying) {
    setWas(retrying)
    if (was) setClosed(null)
  }
  const shown = failure != null && failure !== closed ? failure : null
  return [shown, () => setClosed(failure)]
}
