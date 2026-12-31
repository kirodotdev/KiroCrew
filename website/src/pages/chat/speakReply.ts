import { api } from '../../api/client'
import { store, type AppDispatch } from '../../store'
import { setVoiceAudio } from '../../store/chatSlice'
import { readsOfflineNow } from '../../lib/offlineReading'

/** The reply menu's Read aloud, for any chat that offers it (the Sessions chat
 *  and a crewmate's chat): stop the reading when audio plays, else read
 *  `content` aloud for `slot`. Playback accepts the audio only for the slot on
 *  screen (`lib/storeFocusedSlot.ts`), so a host passes its own slot. */
export function speakReply(dispatch: AppDispatch, slot: string, content: string): void {
  if (store.getState().chat.voicePlaying) {
    stopSpeaking()
    dispatch(setVoiceAudio(null))
    return
  }
  // Stopping stays local; a new reading needs the gateway, which an embedded
  // pane offline cannot reach.
  if (readsOfflineNow(store.getState().dashboard)) return
  dispatch(setVoiceAudio(null))
  // A synthesis still loading its model has no playing audio yet, but owns
  // the same output channel. Replace it before starting a manual request.
  stopSpeaking()
  // clientFallback: on a headless remote gateway that cannot synthesize
  // (voice_unavailable), speak the reply with the webview's own engine instead
  // of only showing an error notice. A working gateway never emits that code,
  // so this leaves the normal path untouched.
  api.voiceSynthesize(slot, content, { clientFallback: true }).catch(() => {})
}

/** Stop whatever reading plays or loads, and the rest of the reply it reads. */
export function stopSpeaking(): void {
  window.dispatchEvent(new Event('voice-stop'))
}
