import { useEffect, useState } from 'react'
import type { AudioSample } from './mic'

/** How long a live capture may carry no signal before it is reported. */
export const SILENT_INPUT_WARN_MS = 2500
const SILENT_INPUT_POLL_MS = 250

/**
 * True when a live capture has delivered no signal since it started.
 *
 * A hardware mute (a headset switch, a USB mic's mute key) is invisible to the
 * browser: the track stays live and carries silence, so no permission or device
 * error ever fires. The only evidence is the input itself, which then is exact
 * digital silence. `sampleRef.current.signal` says whether any frame since the
 * window began carried anything else; the quantized level is no test, since a working
 * mic in a quiet room with noise suppression on also rounds to zero.
 *
 * Reported only for a capture that has heard nothing at all yet, so a pause in
 * a quiet room after the user has spoken never raises it. `active` is false
 * while the recording is muted in the app, where silence is intended; it
 * restarts the window when it turns true again.
 *
 * Only time while `sampleRef` says the meter is measuring counts toward the
 * window: a meter whose audio context could not start, or is suspended, also
 * reads silence, and that is no evidence about the microphone.
 */
export function useSilentInput(active: boolean, sampleRef: { current: AudioSample } | null | undefined): boolean {
  const [silent, setSilent] = useState(false)

  useEffect(() => {
    setSilent(false)
    if (!active) return
    // Each window judges only the signal it sees: the meter keeps `signal`
    // set between polls, so clear it as the window starts.
    if (sampleRef) sampleRef.current.signal = false
    // Polled, because `measuring` and `signal` live on a ref: only measured
    // silence counts.
    let measuredMs = 0
    let heard = false
    const timer = setInterval(() => {
      if (heard) return
      const sample = sampleRef?.current
      if (!sample?.measuring) {
        measuredMs = 0
        return
      }
      if (sample.signal) {
        heard = true
        setSilent(false)
        return
      }
      measuredMs += SILENT_INPUT_POLL_MS
      if (measuredMs >= SILENT_INPUT_WARN_MS) setSilent(true)
    }, SILENT_INPUT_POLL_MS)
    return () => clearInterval(timer)
  }, [active, sampleRef])

  return active && silent
}
