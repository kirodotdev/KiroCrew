import { useEffect, useRef, useState } from 'react'

/** A failure the person can close: `shown` is it until they close it, then
 *  null. Closed means this failure: a new one (another value, as every failed
 *  read brings, or any failure a read left once `retrying` ends) shows again,
 *  whatever its text. */
export function useClosable<T>(failure: T | null | undefined, retrying = false): [shown: T | null, close: () => void] {
  const [closed, setClosed] = useState<unknown>(null)
  // A read that ends brings its own outcome: the failure it leaves is a new one.
  const was = useRef(retrying)
  useEffect(() => { if (was.current && !retrying) setClosed(null); was.current = retrying }, [retrying])
  const shown = failure != null && failure !== closed ? failure : null
  return [shown, () => setClosed(failure)]
}
