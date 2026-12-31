/** Speak text on the CLIENT with the webview's own speech engine, as a fallback
 * for when the gateway host cannot synthesize at all.
 *
 * Every TTS provider synthesizes on the gateway host (macOS `say`, Linux
 * espeak-ng, Amazon Polly). A desktop app connected to a HEADLESS remote
 * gateway — a dev desktop over SSH — reaches none of them: the host has no
 * speech engine and Polly needs consent plus
 * credentials. The gateway reports that as `voice_unavailable`. The desktop
 * app's own machine does have a working engine (its webview's Web Speech API),
 * so on that one signal we speak the reply locally instead of only showing an
 * error notice.
 *
 * Deliberately narrow: this is used only on `voice_unavailable`, for the
 * MANUAL Read aloud action and for the sentences of a chat a view speaks with
 * the fallback (the desktop agent panel's Speak replies), which queue one after
 * another. It does not touch a gateway that can synthesize, and it does not
 * join Settings > Voice's auto-speak. */

import { registerModuleStateReset } from './moduleStateReset'

/** Does this webview expose a usable Web Speech synthesis API? Browsers and
 * most desktop-app webviews do; a stripped embedder may not, and then there is
 * nothing to fall back to.
 *
 * Asks whether `speechSynthesis` is there and never reads it. The first read
 * makes the browser load the system's voices, and on macOS that holds the
 * browser's own main thread (0.2 to 0.9 s), so nothing the page has drawn
 * reaches the screen meanwhile. This runs while the first page is drawn. */
export function clientSpeechAvailable(): boolean {
  return typeof window !== 'undefined' && 'speechSynthesis' in window && 'SpeechSynthesisUtterance' in window
}

let activeUtterance: SpeechSynthesisUtterance | null = null
/** A sentence queued before the one in flight failed: the speech in progress
 *  is no longer heard whole. */
let fellShort = false

/** Test seam: no utterance in flight, as at load. */
export function __resetClientSpeechForTests(): void {
  activeUtterance = null
  fellShort = false
}
registerModuleStateReset(__resetClientSpeechForTests)

/** Stop any client-side speech this module started. Idle, it leaves the engine
 * alone: every new turn stops the voice, and the engine's first use is slow
 * (see `clientSpeechAvailable`). */
export function stopClientSpeech(): void {
  if (!clientSpeechAvailable() || !activeUtterance) return
  activeUtterance = null
  fellShort = false
  try {
    window.speechSynthesis.cancel()
    // Some engines keep a cancelled-while-paused queue paused, which would
    // hold the next utterance silent.
    if (window.speechSynthesis.paused) window.speechSynthesis.resume()
  } catch {
    /* a webview that exposes the API but refuses cancel() is still stopped from
     * our side: we have dropped the utterance reference, so onend/onerror below
     * will no-op. */
  }
}

/** Hold the client speech where it is. Does nothing when this module has no
 * utterance in flight, so a pause aimed at another engine never touches the
 * browser's shared speech queue. */
export function pauseClientSpeech(): void {
  if (!clientSpeechAvailable() || !activeUtterance) return
  try {
    window.speechSynthesis.pause()
  } catch { /* an engine that refuses pause() keeps speaking */ }
}

/** Continue client speech held by `pauseClientSpeech`. */
export function resumeClientSpeech(): void {
  if (!clientSpeechAvailable() || !activeUtterance) return
  try {
    window.speechSynthesis.resume()
  } catch { /* an engine that refuses resume() is stopped from the bar */ }
}

/** Speak *text* on the client. `onPlaying` brackets the audible span (true at
 * start, false when speech ends, errors, or is cancelled) so the caller can
 * drive the same "playing" state the gateway path uses, and `onError` fires
 * only on a genuine synthesis error (not on a user cancel). `onCut` hears,
 * just before that `onPlaying(false)`, that the speech stopped short of its
 * end or lost a sentence on the way, for any reason but `stopClientSpeech`.
 * `lang` names *text*'s language where it is not the page's: the engine picks its voice by it.
 * `rate` is the speech rate multiplier (1 is normal); the engine fixes it once
 * speech has started, so a later change applies to the next reply. `queue`
 * speaks *text* after what this module is saying instead of in its place: the
 * next sentence of the same reply, and `onStart` hears when the engine starts
 * saying *text*. Returns whether speech was started at all. */
export function speakOnClient(
  text: string,
  { onPlaying, onError, onCut, onStart, rate, queue = false, lang }: { onPlaying: (playing: boolean) => void; onError: (code: string) => void; onCut?: () => void; onStart?: () => void; rate?: number; queue?: boolean; lang?: string },
): boolean {
  if (!clientSpeechAvailable()) return false
  const spoken = text.trim()
  if (!spoken) return false
  // Replace any in-flight client speech, unless this follows it; the gateway
  // path is stopped by the caller before it reaches here.
  if (!queue) stopClientSpeech()
  let utterance: SpeechSynthesisUtterance
  try {
    utterance = new window.SpeechSynthesisUtterance(spoken)
  } catch {
    return false
  }
  if (rate) utterance.rate = rate
  if (lang) utterance.lang = lang
  activeUtterance = utterance
  const settle = (whole: boolean) => {
    if (activeUtterance !== utterance) return
    activeUtterance = null
    if (!whole || fellShort) onCut?.()
    fellShort = false
    onPlaying(false)
  }
  if (onStart) utterance.onstart = () => onStart()
  utterance.onend = () => settle(true)
  utterance.onerror = (event: SpeechSynthesisErrorEvent) => {
    // A cancel is how we STOP speech, not a failure the user needs told about.
    const failed = event.error !== 'canceled' && event.error !== 'interrupted'
    if (activeUtterance !== utterance) {
      // A sentence queued before the one in flight failed: the rest still
      // plays, but not all of it is heard.
      if (activeUtterance !== null && failed) {
        fellShort = true
        onError('voice_playback_failed')
      }
      return
    }
    settle(false)
    if (failed) onError('voice_playback_failed')
  }
  try {
    onPlaying(true)
    window.speechSynthesis.speak(utterance)
  } catch {
    settle(false)
    return false
  }
  return true
}
