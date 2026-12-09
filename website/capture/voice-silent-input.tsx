/**
 * Isolated capture entry for the no-signal warning of a live dictation.
 *
 * Mounts the REAL VoiceDictationPanel and VoiceStatusBar, one above the other,
 * as they look once a capture has carried no sound for the warning window (a
 * hardware-muted microphone). Both are pure functions of their props, so the
 * scene IS the prop set.
 *
 * Query string: ?theme=dark|light&lang=en|zh-CN&width=<composer px, default 760>
 */
import { createRoot } from 'react-dom/client'

import VoiceDictationPanel from '../src/components/VoiceDictationPanel'
import VoiceStatusBar from '../src/components/VoiceStatusBar'
import { createAudioSample } from '../src/hooks/mic'
import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const lang = params.get('lang') || 'en'
const width = Number(params.get('width')) || 760

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

initI18n(lang)

// A flat sample: what the meter reads while the device delivers silence.
const sampleRef = { current: createAudioSample() }

createRoot(document.getElementById('root')!).render(
  <div className="min-h-screen bg-canvas p-4 flex flex-col gap-6">
    <div className="mx-auto rounded-lg border border-border overflow-hidden bg-chrome" style={{ width }}>
      <VoiceDictationPanel sampleRef={sampleRef} deviceLabel="USB Headset" deviceId="default" onSelectDevice={() => {}} streaming silentInput onToggleMute={() => {}} />
      <div className="px-[18px] py-6 text-[13px] text-muted">{i18nT('components.chatInput.recording_click_mic_to_stop')}</div>
    </div>
    <div className="mx-auto rounded-lg border border-border overflow-hidden bg-chrome" style={{ width }}>
      <VoiceStatusBar recording level={0} deviceLabel="USB Headset" deviceId="default" onSelectDevice={() => {}} silentInput onToggleMute={() => {}} />
      <div className="px-3 py-6 text-[13px] text-muted">{i18nT('components.chatInput.recording_click_mic_to_stop')}</div>
    </div>
  </div>,
)
