import { useState } from 'react'
import { Trans } from 'react-i18next'
import { ShieldQuestion } from 'lucide-react'

import { Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { i18nT } from '../../../i18n/t'
import { browserLiveStore } from '../../../hooks/useBrowserLive'
import type { StepAction, StepApproval, StepOp } from './types'

const TITLE: Record<StepOp, string> = {
  js: 'pages.chat.stepApproval.title_js',
  cdp: 'pages.chat.stepApproval.title_cdp',
  http_get: 'pages.chat.stepApproval.title_http_get',
  upload: 'pages.chat.stepApproval.title_upload',
}
const WHAT: Record<StepOp, string> = {
  js: 'pages.chat.stepApproval.what_js',
  cdp: 'pages.chat.stepApproval.what_cdp',
  http_get: 'pages.chat.stepApproval.what_http_get',
  upload: 'pages.chat.stepApproval.what_upload',
}
const NO_TRUST = {
  cdp: 'pages.chat.stepApproval.no_trust_cdp',
  hidden: 'pages.chat.stepApproval.no_trust_hidden',
  operator: 'pages.chat.stepApproval.no_trust_operator',
  card_turn: 'pages.chat.stepApproval.no_trust_card_turn',
} as const

const chip = 'bg-bg-elevated px-1.5 py-0.5 rounded font-mono border border-border break-words'

function errorText(code: string): string {
  if (code === 'stale') return i18nT('pages.chat.stepApproval.error_stale')
  return i18nT('pages.chat.stepApproval.error_send_failed')
}

/**
 * The browser step waiting for the person, under the live picture: what it will do,
 * the whole call, and three buttons. Nothing here reads typed words.
 */
export function StepApprovalPanel({ sessionKey, approval }: { sessionKey: string; approval: StepApproval }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const send = async (action: StepAction) => {
    setBusy(true)
    setError('')
    const r = await browserLiveStore.answerStep(sessionKey, approval.id, action)
    setBusy(false)
    if (!r.ok) setError(errorText(r.error ?? ''))
  }
  const host = approval.trustHost
  const noTrust = approval.hidden ? 'hidden' : approval.noTrust
  return (
    <section
      key={approval.id}
      className="border-t border-accent/50 bg-accent-subtle/40 px-3 py-3"
      aria-label={i18nT(TITLE[approval.op])}
      data-testid="step-approval"
    >
      <div className="flex items-center gap-2">
        <ShieldQuestion size={16} aria-hidden="true" className="shrink-0 text-accent" />
        <h3 className="m-0 min-w-0 flex-1 text-[14px] font-semibold text-text-strong">{i18nT(TITLE[approval.op])}</h3>
        {approval.count > 1 && (
          <span className="shrink-0 text-[12px] text-muted" data-testid="step-approval-position">
            {i18nT('pages.chat.stepApproval.position', { position: approval.position, count: approval.count })}
          </span>
        )}
      </div>
      <p className="mt-1 mb-0 text-[13px] text-text">{i18nT(WHAT[approval.op])}</p>
      {/* The whole call, as text: everything a press runs. */}
      <pre className="mt-2 mb-0 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border bg-bg px-3 py-2 font-mono text-[12px] text-text" data-testid="step-approval-call">{approval.shown}</pre>
      {!host && noTrust && (
        <p className="mt-2 mb-0 text-[12px] text-muted" data-testid="step-approval-no-trust">{i18nT(NO_TRUST[noTrust])}</p>
      )}
      <div className="mt-3 flex flex-col-reverse gap-2 sm:flex-row sm:flex-wrap sm:justify-end">
        <Btn type="button" className="h-11 justify-center px-4 text-[15px] sm:h-9 sm:text-[13px]" onClick={() => { void send('deny') }} disabled={busy} data-testid="step-approval-deny">
          {i18nT('pages.chat.stepApproval.deny')}
        </Btn>
        {host && (
          <Btn type="button" className="h-auto min-h-11 justify-center px-4 py-2 text-[15px] sm:min-h-9 sm:text-[13px]" onClick={() => { void send('trust') }} disabled={busy} data-testid="step-approval-trust">
            <span className="min-w-0 break-words text-left">
              <Trans i18nKey="pages.chat.stepApproval.trust" components={{ mono: <span className={chip}>{host}</span> }} />
            </span>
          </Btn>
        )}
        <Btn primary type="button" className="h-11 justify-center px-4 text-[15px] sm:h-9 sm:text-[13px]" onClick={() => { void send('allow') }} disabled={busy} data-primary="" data-testid="step-approval-allow">
          {i18nT('pages.chat.stepApproval.allow')}
        </Btn>
      </div>
      {host && (
        <p className="mt-2 mb-0 text-[12px] text-muted sm:text-right" data-testid="step-approval-trust-scope">
          <Trans i18nKey="pages.chat.stepApproval.trust_scope" components={{ mono: <span className="font-mono">{host}</span> }} />
        </p>
      )}
      <ErrorNotice variant="inline" message={error} className="mt-2" askAgent testId="step-approval-error" />
    </section>
  )
}

/** While the person holds the browser: one line, the step waits until they hand back. */
export function StepApprovalFolded() {
  return (
    <div className="flex items-center gap-2 border-t border-accent/50 bg-accent-subtle/40 px-3 py-2 text-[13px] text-text-strong" role="status" data-testid="step-approval-folded">
      <ShieldQuestion size={14} aria-hidden="true" className="shrink-0 text-accent" />
      <span className="min-w-0 flex-1">{i18nT('pages.chat.stepApproval.folded')}</span>
    </div>
  )
}

/** After a step's window ran out unanswered: what happened, and the way on. */
export function StepApprovalLapsed() {
  return (
    <div className="flex items-center gap-2 border-t border-border px-3 py-2 text-[13px] text-muted" role="status" data-testid="step-approval-lapsed">
      <ShieldQuestion size={14} aria-hidden="true" className="shrink-0" />
      <span className="min-w-0 flex-1">{i18nT('pages.chat.stepApproval.lapsed')}</span>
    </div>
  )
}

/** What the live view draws for its waiting step, or null. */
export function StepApprovalSlot({ sessionKey, approval, lapsed, inControl }: {
  sessionKey: string
  approval: StepApproval | null
  lapsed: StepOp | null
  inControl: boolean
}) {
  if (approval) return inControl ? <StepApprovalFolded /> : <StepApprovalPanel key={approval.id} sessionKey={sessionKey} approval={approval} />
  return lapsed ? <StepApprovalLapsed /> : null
}
