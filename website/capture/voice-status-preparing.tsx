/**
 * Isolated capture entry for the speech-model wait on the recording strip.
 *
 * Mounts the REAL VoiceStatusBar against the real stylesheet, theme tokens and
 * live i18n catalog. Nothing is stubbed: the strip is a pure function of its
 * props, so the scene IS the prop set, and a scene that renders here renders
 * the same way in the composer.
 *
 * Scene from the query string:
 *   ?scene=recording-preparing|released-preparing|released-downloading
 *          |released-expired|audio-module-failed|audio-start-failed|model-refused
 *          |model-refused-kept|model-unchecked|desktop-model-refused
 *   &theme=dark|light&lang=en|zh-CN&width=<composer px, default 760>
 *
 * `released-*` is the scene the mic no longer holds: capture has ended, the
 * retained audio is waiting on the model, and the strip is the only thing on
 * screen that says so. `audio-*-failed` are the two audio start-up failures,
 * each with its own message, carrying the dismiss control the composer gives
 * every error on this strip. `model-refused-kept` is batch dictation, which keeps
 * the recording. `desktop-model-refused` is the desktop agent's failed-voice row
 * and its error line instead of the strip: the real parts, on a stand-in panel.
 */
import { createRoot } from 'react-dom/client'

import ErrorNotice from '../src/components/ErrorNotice'
import VoiceStatusBar from '../src/components/VoiceStatusBar'
import type { KeptRecording } from '../src/hooks/useVoiceInput'
import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'
import type { SttModelProgress } from '../src/lib/sttProviders'
import { FieldRow } from '../src/pages/desktop-agent/DesktopAgentFieldRow'
import { SurfaceGhost } from '../src/pages/desktop-agent/DesktopAgentGhost'
import type { DesktopAgentPanel } from '../src/pages/desktop-agent/useDesktopAgentPanel'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = params.get('scene') || 'released-preparing'
const lang = params.get('lang') || 'en'
const width = Number(params.get('width')) || 760

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

initI18n(lang)

const preparing: SttModelProgress = { done: 0, total: 0, stage: 'preparing' }
// Mid-transfer, so the percentage and both byte figures are all non-trivial.
const downloading: SttModelProgress = { done: 612_000_000, total: 1_540_000_000, stage: 'downloading' }

const noop = () => {}
const refused = {
  recording: false,
  level: 0,
  download: null,
  error: 'not-a-model.bin is not a usable whisper.cpp model. Choose another file in Settings, Voice.',
  errorCode: 'stt_model_invalid',
}

const scenes: Record<string, { recording: boolean; level: number; download: SttModelProgress | null; error?: string; errorCode?: string; kept?: KeptRecording }> = {
  'recording-preparing': { recording: true, level: 0.42, download: preparing },
  'released-preparing': { recording: false, level: 0, download: preparing },
  'released-downloading': { recording: false, level: 0, download: downloading },
  // Where the wait runs out: `cleanup()` has discarded the retained audio and
  // retired the progress line, so the strip carries the expiry message alone.
  'released-expired': {
    recording: false,
    level: 0,
    download: null,
    error: i18nT('hooks.useStreamingStt.stt_model_still_loading'),
  },
  // The capture module failed to download, so the start ends before capture.
  'audio-module-failed': {
    recording: false,
    level: 0,
    download: null,
    error: i18nT('hooks.useStreamingStt.audio_module_load_failed'),
  },
  // The module loaded and the browser refused to start the audio context.
  'audio-start-failed': {
    recording: false,
    level: 0,
    download: null,
    error: i18nT('hooks.useStreamingStt.audio_start_failed'),
  },
  // The gateway refused the custom model file: its own sentence, and the link.
  'model-refused': refused,
  'model-refused-kept': { ...refused, kept: { retryable: true, retry: noop, save: noop, discard: noop } },
  'model-unchecked': { ...refused, error: 'my-model.bin could not be checked. Try again.', errorCode: 'stt_model_unchecked' },
}
const chosen = scenes[scene] || scenes['released-preparing']

// What the failed-voice row reads of the panel.
const panel = {
  live: false, listening: false, speaking: false, sending: false, sendsHeard: false, mode: 'voice', text: '',
  feed: { steps: [], reply: '' }, handsFree: { holding: false, level: 0 }, fieldRef: noop, voiceNeedsSettings: true,
  openVoiceSettings: noop, toggleMode: noop, closePanel: noop,
} as unknown as DesktopAgentPanel

createRoot(document.getElementById('root')!).render(scene === 'desktop-model-refused' ? (
  <div className="min-h-screen bg-canvas p-4">
    <div className="relative flex w-max max-w-[340px] flex-col overflow-clip rounded-[18px] border border-border-strong bg-bg-elevated text-text">
      <SurfaceGhost mood="stopped" still ring="error" />
      <FieldRow panel={panel} failed />
      <div className="flex w-max min-w-68 max-w-full flex-col pr-3.5 pb-2.25 pl-11 text-[12px] leading-4">
        <ErrorNotice variant="inline" message={refused.error} />
      </div>
    </div>
  </div>
) : (
  // Composer width, and a body below the strip, because the thing under review
  // is whether this line is visible and legible where it actually sits rather
  // than how it looks alone on a page.
  <div className="min-h-screen bg-canvas p-4">
    <div className="mx-auto rounded-lg border border-border overflow-hidden bg-chrome" style={{ width }}>
      <VoiceStatusBar
        recording={chosen.recording}
        level={chosen.level}
        deviceLabel="MacBook Pro Microphone"
        deviceId="default"
        download={chosen.download}
        error={chosen.error}
        errorCode={chosen.errorCode}
        keptRecording={chosen.kept}
        onDismissError={chosen.error ? () => {} : undefined}
        onSelectDevice={() => {}}
      />
      <div className="px-3 py-6 text-[13px] text-muted">
        {/* The composer's OWN placeholder for each state, localised, rather than
            a line written for this harness: a blind reviewer reads whatever is
            on the page, so invented copy here is copy that gets reviewed and
            never shipped.

            Every non-recording scene shows the DEFAULT prompt, which is what the
            composer shows in each of them. While a model is fetching or loading
            it withholds "Transcribing, please wait" -- the strip above names the
            stage and nothing is being transcribed yet -- and on expiry
            `cleanup()` clears `draining` as the error lands. */}
        {chosen.recording
          ? i18nT('components.chatInput.recording_click_mic_to_stop')
          : i18nT('components.chatInput.message_placeholder', { bot: 'Kiro' })}
      </div>
    </div>
  </div>
))
