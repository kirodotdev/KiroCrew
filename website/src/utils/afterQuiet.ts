/**
 * How long a height has to stand still before the values that only need its end are told of it.
 * Longer than a frame of a slow phone, too short to notice.
 */
export const HEIGHT_REST_MS = 100

/** Runs the last thing asked of it once nothing has been asked for *ms*. */
export function afterQuiet(ms: number): { ask: (run: () => void) => void; cancel: () => void } {
  let timer: ReturnType<typeof setTimeout> | undefined
  const cancel = () => clearTimeout(timer)
  return { cancel, ask: run => { cancel(); timer = setTimeout(run, ms) } }
}
