/** The page's first moment is over: its sessions are on screen, or it has none to draw.
 *
 *  The desktop shell keeps its splash above a page that starts beside the gateway until then,
 *  and what the page only prepares for later waits for it, so it takes no time from the start. */

let drawn: () => void = () => {}

/** Resolves then, once in the page's life. */
export const pageDrawn = new Promise<void>(resolve => { drawn = resolve })

export function notePageDrawn(): void {
  drawn()
  window.electronAPI?.pageDrawn?.()
}

/** Resolves in the task after the next paint, or in the next task while nothing is painted. */
export function afterPaint(): Promise<void> {
  return new Promise(resolve => {
    const next = (): void => { setTimeout(resolve, 0) }
    if (document.hidden) next()
    else requestAnimationFrame(next)
  })
}

/** Runs *run* in the task after the next paint and returns the cancel. A hidden tab paints
 *  nothing, so there it runs once someone looks at the tab. */
export function runAfterPaint(run: () => void): () => void {
  let task: ReturnType<typeof setTimeout> | undefined
  // The frame callback runs before the paint, a task queued from it after the paint.
  const frame = requestAnimationFrame(() => { task = setTimeout(run, 0) })
  return () => { cancelAnimationFrame(frame); clearTimeout(task) }
}
