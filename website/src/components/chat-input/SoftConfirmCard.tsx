import { useState } from 'react'
import { AlertTriangle, CheckCircle, ChevronDown, ShieldCheck } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { api, type SoftConfirmAllowScope, type SoftConfirmData } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { allowLabel } from './sessionAllow'
import { Btn } from '../ui'
import { MORE_BELOW_MASK } from '../ModelEffortDropdown'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem
} from '../ui/dropdown-menu'

/** Where the owner manages the rows this card's Always allow turns off. */
export const SOFT_CONFIRM_SETTINGS_URL = '/settings/security/soft_confirm'

/** The line saying a command cannot be undone, with the catalog's own reason. */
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

/** The lines under a soft-confirm card's buttons: the command cannot be undone,
 *  what the allow covers when that is this one call, the catalog's own reason, and
 *  the Settings link. `role="alert"` so a screen reader announces it with the card. */
export function SoftConfirmWarning({ why, sessionAllow }: { why?: string; sessionAllow?: string }) {
  return (
    <div role="alert" data-testid="soft-confirm-warning" className="px-3.5 pb-2.5 -mt-1 text-[12px] text-text select-text">
      <HighRiskLine why={why} session={!!sessionAllow} />
      <a href={SOFT_CONFIRM_SETTINGS_URL} className="mt-0.5 inline-block text-accent hover:underline">{i18nT('components.softConfirm.manage_link')}</a>
    </div>
  )
}

type Tier = SoftConfirmAllowScope | 'rule'

/** One tier row: its label and the commands it allows. */
function TierItem({ tier, label, detail, onSelect }: { tier: Tier; label: string; detail: string; onSelect: () => void }) {
  const [attachDetail, detailEdges] = useScrollEdgesY<HTMLSpanElement>()
  return (
    <DropdownMenuItem className="flex-col items-start" onSelect={onSelect} data-testid={`soft-confirm-always-${tier}`}>
      <span className="text-[12px]">{label}</span>
      {/* A whole rule can cover dozens of commands: the list scrolls, never cut short,
          and fades at the bottom while more of it is below (see MORE_BELOW_MASK). */}
      {detail && <span ref={attachDetail} data-more-below={detailEdges.bottom || undefined} className={`mt-0.5 min-w-0 max-w-full max-h-24 overflow-y-auto whitespace-pre-wrap [overflow-wrap:anywhere] font-mono text-[11px] text-muted ${detailEdges.bottom ? MORE_BELOW_MASK : ''}`}>{detail}</span>}
    </DropdownMenuItem>
  )
}

/** Allow once, Always allow (the owner's own chat only) and the caller's Reject.
 *
 *  Always allow is ONE trigger holding three tiers, narrowest first: this exact
 *  command, this root command with any arguments (`aws s3 rb`), or the whole
 *  rule. One trigger because `AUTOSDE.yaml`'s `max-two-buttons-per-row` lets the
 *  row hold no more controls than it already has; `RejectDropdown` does the same.
 *  Each tier writes Settings first and approves this call once only after the
 *  write lands; if the write fails, nothing is approved. The two narrower tiers
 *  send the card's own words, which the server parses or checks again, so the
 *  stored words are the parser's. */
export function SoftConfirmActions({ rule, always, exact, root, ruleLabel, sessionAllow, disabled, className, onAllowOnce, onAlwaysSaved, onError, modal }: {
  rule: string
  always: boolean
  /** How the exact and root tiers read (`soft_confirm_exact`, `soft_confirm_root`); empty hides them. */
  exact?: string
  root?: string
  /** Every command the whole-rule tier covers (`soft_confirm_rule`). */
  ruleLabel?: string
  /** What a yes covers for the rest of the session (`allowLabel`); empty for one call. */
  sessionAllow?: string
  disabled: boolean
  className: string
  onAllowOnce: () => void
  /** Approves this call once an Always allow tier's write has landed; `onAllowOnce`
   *  when not given. Separate so a caller can tell a saved allow from a one-off one. */
  onAlwaysSaved?: () => void
  onError: (message: string) => void
  /** Modal on touch too (`DropdownMenu`'s `modal`): on the approval card the
   *  menu opens beside Allow once, so a tap that only closes it must not also
   *  land on that button and run the command. */
  modal?: boolean
}) {
  const queryClient = useQueryClient()
  // The narrower tiers are the machine owner's alone (the route answers anyone
  // else `owner_only`), so a teammate's view does not offer them. Display only.
  const { notOwner } = useViewerIsNotOwner()
  const [saving, setSaving] = useState(false)
  const allow = (tier: Tier) => {
    setSaving(true)
    const write: Promise<SoftConfirmData> = tier === 'rule'
      ? api.setSoftConfirmRow(rule, false)
      // The root tier sends its own words (`aws s3 rb`), which the server checks
      // against the row; the exact tier sends the command, which it parses again.
      : api.addSoftConfirmAllow({ scope: tier, rule, command: (tier === 'root' ? root : exact) ?? '' })
    write
      .then(data => {
        queryClient.setQueryData(['soft-confirm'], data)
        const approve = onAlwaysSaved ?? onAllowOnce
        approve()
      })
      .catch(() => onError(i18nT('components.softConfirm.always_failed')))
      .finally(() => setSaving(false))
  }
  return (
    <>
      <Btn type="button" disabled={disabled || saving} className={`text-left ${className}`} onClick={onAllowOnce} data-testid="soft-confirm-allow-once">
        <CheckCircle size={12} className="shrink-0" />{allowLabel(sessionAllow)}
      </Btn>
      {always && (
        <DropdownMenu modal={modal}>
          <DropdownMenuTrigger asChild>
            <Btn type="button" disabled={disabled || saving} className={className} data-testid="soft-confirm-always">
              <ShieldCheck size={12} className="shrink-0" />{i18nT('components.softConfirm.always_allow')}
              <ChevronDown size={10} className="shrink-0 opacity-70" />
            </Btn>
          </DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="end" className="min-w-[240px] max-w-[min(420px,calc(100vw-2rem))]">
            {/* A tier runs this call now and saves the allow: each choice says both. */}
            {exact && !notOwner && <TierItem tier="exact" label={i18nT('components.softConfirm.always_exact')} detail={exact} onSelect={() => allow('exact')} />}
            {root && !notOwner && <TierItem tier="root" label={i18nT('components.softConfirm.always_root')} detail={root} onSelect={() => allow('root')} />}
            <TierItem tier="rule" label={i18nT('components.softConfirm.always_rule')} detail={ruleLabel ?? ''} onSelect={() => allow('rule')} />
            {/* How to take a choice back, before the owner makes one. */}
            <p className="px-2 pb-1.5 pt-1 text-[11px] text-muted" data-testid="soft-confirm-always-undo">{i18nT('components.softConfirm.always_hint')}</p>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </>
  )
}
