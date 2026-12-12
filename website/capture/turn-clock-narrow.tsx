/**
 * Isolated capture entry for the Running for chip above the chat composer, in a
 * wide pane and in a narrow one.
 *
 * Mounts the REAL TurnClock against a stub store whose one slot has run for
 * 1m 32s, with the turn-done toast off and its offer not dismissed, so the chip
 * shows "Notify me when done". The wide pane keeps the full labels; the narrow
 * pane shows the elapsed time alone and "Notify me", on one line. `?theme=`
 * selects dark or light.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'

import { initI18n } from '../src/i18n'
import TurnClock from '../src/pages/chat/TurnClock'
import dashboardReducer from '../src/store/dashboardSlice'
import { CHAT_COMPLETE_NOTIFY_KEY } from '../src/hooks/chatCompleteNotify'
import { CHAT_COMPLETE_OFFER_DISMISSED_KEY } from '../src/hooks/chatCompleteOffer'
import type { ChatSlot } from '../src/types'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') || 'dark')

localStorage.removeItem(CHAT_COMPLETE_NOTIFY_KEY)
localStorage.removeItem(CHAT_COMPLETE_OFFER_DISMISSED_KEY)

const started = Math.floor(Date.now() / 1000) - 92
const slot = { key: 'slot-1', messages: 1, running: true, run_started_ts: started } as ChatSlot
const store = configureStore({
  reducer: { dashboard: dashboardReducer },
  preloadedState: { dashboard: { slots: [slot] } } as never,
})

function Pane({ width, label }: { width: number; label: string }) {
  return (
    <div className="flex flex-col gap-2 shrink-0" style={{ width }}>
      <div className="text-text text-[13px] font-medium">{label}</div>
      <div className="border border-border rounded-md py-2">
        <TurnClock slot="slot-1" />
      </div>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <div className="bg-bg p-6 flex gap-10 items-start min-h-screen">
      <Pane width={560} label="Wide pane: full labels" />
      <Pane width={320} label="Narrow pane: elapsed time and Notify me" />
    </div>
  </Provider>,
)
