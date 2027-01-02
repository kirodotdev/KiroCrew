/**
 * Speech in and out: STT config, status, model prepare, ffmpeg download,
 * prewarm, polish and transcribe, and TTS voice config, voice lists,
 * synthesis and cancel.
 */

import { createVoiceRequestId } from '../../lib/voicePlayback'
import { parseErrorCode, parseErrorField } from '../../utils/errorReport'
import { ApiError } from '../apiError'
import type { ClientTransport } from './transport'

/** The gateway makes two syntheses at a time for all its windows and answers `voice_busy` to one more.
 *  That one is asked for again this often, for as long as a short reply takes another window. */
const BUSY_RETRY_MS = 500
const BUSY_LIMIT_MS = 30_000

export function createVoiceEndpoints({ post, put, j, jfetch: fetch }: ClientTransport) {
  const speechToText = {
    // STT
    sttConfig: () => fetch('/api/config/stt').then(j),
    saveSttConfig: (body: {
      enabled?: boolean
      provider?: string
      model?: string
      streaming?: boolean
      silence_ms?: number
      partial_interval_ms?: number
      endpointing?: boolean
      submit_on_release?: boolean
      slide_to_send?: boolean
      dictation_panel?: boolean
      transcribe_region?: string
      transcribe_profile?: string
      transcribe_vocabulary?: string
      /** Languages a live Transcribe stream identifies between; fewer than two is off. */
      transcribe_languages?: string[]
      custom_model_path?: string
      custom_model_sha256?: string
      language_code?: string
      polish?: boolean
    }) => put('/api/config/stt', body).then(j),
    // Recogniser availability plus the model catalog and the progress of any
    // download in flight. Separate from `sttConfig` because it is POLLED while a
    // model is being fetched, and polling the config endpoint would re-read and
    // re-probe configuration several times a second.
    sttStatus: () => fetch('/api/stt/status').then(j),
    // The Amazon Transcribe custom vocabularies the configured profile and region
    // can use, for the vocabulary picker. `listed: false` with no names unless
    // `transcribe` is the provider and its AWS use is confirmed at call time;
    // echoes the profile and region it listed, so a reply about a target the user
    // has since changed can be told apart from one about the current target.
    sttVocabularies: () => fetch('/api/stt/vocabularies').then(j),
    // Fetch a model now, so the cost is paid at a moment the user chose rather
    // than in the middle of their first dictation. Returns as soon as the transfer
    // is under way; progress is read from `sttStatus`.
    sttPrepare: (model: string) => post('/api/stt/prepare', { model }).then(j),
    // Fetch the audio decoder (ffmpeg) into the gateway's digest-verified store,
    // for a source install whose OS ships no ffmpeg package. Same 202-then-poll
    // shape as `sttPrepare`; progress arrives on `sttStatus().ffmpeg.download`.
    sttFfmpegDownload: () => post('/api/stt/ffmpeg/download', {}).then(j),
    // Load the model and run one throwaway decode so the first real utterance does
    // not pay for the graph allocation. Fire-and-forget at every call site: a
    // failure only costs the latency it was meant to hide.
    sttPrewarm: () => post('/api/stt/prewarm', {}).then(j),
    // Hand a FINISHED transcript to a fast model for punctuation and spacing, and
    // get back both strings. Off unless `stt.polish` is on, and refused with 403
    // when it is off — the switch is the consent, so this is never called
    // speculatively. Returns `changed: false` (with `text === original`) whenever
    // the model declined or its reply failed the server's length guard, which the
    // caller treats as "keep what you have" rather than as a failure.
    sttPolish: (text: string) => post('/api/stt/polish', { text }).then(j) as Promise<{
      ok: boolean
      changed: boolean
      text: string
      original: string
    }>,
    sttTranscribe: (blob: Blob, ext = 'webm') => {
      const fd = new FormData()
      fd.append('audio', blob, `recording.${ext}`)
      return fetch('/api/stt/transcribe', { method: 'POST', body: fd }).then(j)
    },
  }

  const voiceSettings = {
    // Voice
    voiceConfig: () => fetch('/api/voice/config').then(j),
    updateVoiceConfig: (body: object) => put('/api/voice/config', body).then(j),
    voiceVoices: () => fetch('/api/voice/voices').then(j),
    voiceSystemVoices: () => fetch('/api/voice/system-voices').then(j),
  }

  /** The syntheses that wait to be asked for again. One that is cancelled is not any more. */
  const waiting = new Set<string>()

  const synthesis = {
    voiceSynthesize: (slot: string, text: string, opts?: { voice?: string; engine?: string; rate?: string; pitch?: string; request_id?: string; clientFallback?: boolean }) => {
      const { clientFallback = false, ...synthOpts } = opts ?? {}
      const request_id = synthOpts.request_id || createVoiceRequestId()
      // `clientFallback` + `text` ride the start event so the playback owner can
      // own the voice_unavailable outcome: on a headless gateway the WS
      // `voice_error` frame arrives BEFORE this HTTP 502, so the owner — not this
      // catch — is the single place that decides between speaking on the client
      // and showing the failure notice. `clientSpeechAvailable()` is re-checked
      // there, at the moment of the decision.
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot, request_id, clientFallback, text } }))
      const until = Date.now() + BUSY_LIMIT_MS
      const ask = async (): Promise<Response> => {
        const answer = await post('/api/voice/synthesize', { slot, text, ...synthOpts, request_id })
        // A tunnel in between can answer 429 too. Only the gateway says that it has no room.
        if (answer.status !== 429 || parseErrorCode(await answer.clone().text()) !== 'voice_busy') return answer
        waiting.add(request_id)
        await new Promise<void>(wake => { setTimeout(wake, BUSY_RETRY_MS) })
        // By the clock: a page that was put to sleep wakes long after.
        return waiting.delete(request_id) && Date.now() < until ? ask() : answer
      }
      return ask().then(j).catch(error => {
        const code = error instanceof ApiError ? parseErrorCode(error.body) : undefined
        // The gateway's cleaned (strip_markdown) text and how the voice reads it, carried on voice_unavailable
        // so the client fallback voices placeholders rather than raw markup. Only
        // consulted when a WS voice_error frame did not already own the outcome.
        const speakable = error instanceof ApiError ? parseErrorField(error.body, 'speakable') : undefined
        const words = error instanceof ApiError ? parseErrorField(error.body, 'words') : undefined
        window.dispatchEvent(new CustomEvent('voice-synthesis-failed', { detail: { slot, request_id, code: code || 'voice_synthesis_failed', speakable, words } }))
        throw error
      })
    },
    voiceCancel: (slot: string, request_id: string) => {
      waiting.delete(request_id)
      return post('/api/voice/cancel', { slot, request_id }).then(j)
    },
  }

  return { speechToText, voiceSettings, synthesis }
}
