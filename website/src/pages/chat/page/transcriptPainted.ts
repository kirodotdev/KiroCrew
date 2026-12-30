import { useEffect, useState } from 'react'

/**
 * Whether chat *slot* has been painted with its rows since it was opened. *shown* says its
 * rows are the ones committed now; the answer turns true once the browser has painted them,
 * and stays true until another chat is opened.
 *
 * For a read that only decorates rows already on screen, so it does not hold a place at the
 * read gate, or the gateway, while a person waits for the text. A page in a hidden tab
 * paints nothing, so its read waits until someone looks.
 */
export function useTranscriptPainted(slot: string | null, shown: boolean): boolean {
  const [painted, setPainted] = useState<string | null>(null)
  const waiting = shown && painted !== slot
  useEffect(() => {
    if (!waiting) return
    let task: ReturnType<typeof setTimeout> | undefined
    // The frame callback runs before the paint, a task queued from it after the paint.
    const frame = requestAnimationFrame(() => { task = setTimeout(() => setPainted(slot), 0) })
    return () => { cancelAnimationFrame(frame); clearTimeout(task) }
  }, [slot, waiting])
  return slot !== null && painted === slot
}
