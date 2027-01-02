import { AlertTriangle } from 'lucide-react'
import { i18nT } from '../i18n/t'
import { isIrreversible, sessionAllowLabel } from './chat-input/sessionAllow'

/** The line saying a command cannot be undone, with the catalog's own reason. *session*:
 *  the yes covers more than this call, so the line promises no "once". */
export function HighRiskLine({ why, session }: { why?: string; session: boolean }) {
  return (
    <>
      <div className="flex items-start gap-1.5 font-medium text-danger" data-testid="high-risk-line">
        <AlertTriangle size={12} className="shrink-0 mt-[3px]" />
        <span className="min-w-0 break-words">{i18nT(session ? 'components.softConfirm.high_risk_session' : 'components.softConfirm.high_risk')}</span>
      </div>
      {why && <p className="mt-0.5 break-words text-muted" data-testid="soft-confirm-why">{why}</p>}
    </>
  )
}

/** That line for a card outside the chat, in the words of what its one button allows. */
export function SessionRiskLine({ sessionAllow, softConfirm, className = 'text-[12px]' }: { sessionAllow: unknown; softConfirm?: unknown; className?: string }) {
  return isIrreversible(softConfirm, sessionAllow) ? <div className={className}><HighRiskLine session={!!sessionAllowLabel(sessionAllow)} /></div> : null
}
