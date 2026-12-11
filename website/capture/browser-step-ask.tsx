/**
 * Evidence for the browser step ask on the live view (`pages/chat/stepApproval`).
 *
 * Mounts the REAL StepApprovalSlot under a stand-in for the live picture, with the
 * real stylesheet, theme tokens and i18n catalog. The answer write is stubbed, so
 * a press shows the notice the gateway's answer would leave.
 *
 *   ?state=panel|held|lapsed|stale|failed|hidden|operator|card_turn&theme=dark|light
 *
 * `held` starts with the person holding the browser; the Take over / Hand back
 * button beside the picture toggles it, to record the fold and unfold.
 */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'

import { browserLiveStore } from '../src/hooks/useBrowserLive'
import { initI18n } from '../src/i18n/all'
import { StepApprovalSlot } from '../src/pages/chat/stepApproval/StepApprovalPanel'
import type { StepApproval } from '../src/pages/chat/stepApproval/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const state = params.get('state') || 'panel'
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'kiro-light' : 'kiro-dark')

const UPLOAD: StepApproval = {
  id: 's1', op: 'upload', shown: 'upload into e3:\n/home/user/events/banner-1.png\nSends 1 file, 48 KB: banner-1.png',
  hidden: false, trustHost: 'app.gather.town', position: 1, count: 1,
}
const NO_TRUST: Record<string, Partial<StepApproval>> = {
  hidden: { hidden: true, trustHost: undefined, shown: 'upload into e3:\n/home/user/.docker/config.json\nSends 1 file, 1 KB: config.json' },
  operator: { op: 'js', trustHost: undefined, noTrust: 'operator', shown: 'js document.title' },
  card_turn: { op: 'js', trustHost: undefined, noTrust: 'card_turn', shown: 'js document.title' },
}
const approval: StepApproval = { ...UPLOAD, ...(NO_TRUST[state] ?? {}) }
if (state === 'stale' || state === 'failed') {
  browserLiveStore.answerStep = async () => ({ ok: false, error: state === 'stale' ? 'stale' : 'send_failed' })
}

function Harness() {
  const [held, setHeld] = useState(state === 'held')
  return (
    <div className="min-h-screen bg-bg p-6 text-text">
      <div className="mx-auto max-w-[760px] overflow-hidden rounded-xl border border-border bg-card">
        <div className="flex items-center gap-2 border-b border-border px-3 py-2 text-[13px]">
          <span className="font-semibold text-ok">{held ? 'You are in control' : 'Live'}</span>
          <span className="flex-1 truncate text-muted">app.gather.town · Events</span>
          <button type="button" data-testid="toggle-hold" className="rounded-md border border-border px-3 py-1" onClick={() => setHeld(h => !h)}>
            {held ? 'Hand back' : 'Take over'}
          </button>
        </div>
        <div className="grid h-[220px] place-items-center text-[13px] text-muted">The page</div>
        <StepApprovalSlot sessionKey="chat-1" approval={state === 'lapsed' ? null : approval} lapsed={state === 'lapsed' ? 'upload' : null} inControl={held} />
      </div>
    </div>
  )
}

initI18n('en')
createRoot(document.getElementById('root')!).render(<Harness />)
