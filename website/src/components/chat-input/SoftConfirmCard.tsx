import { useState } from 'react'
import { AlertTriangle, CheckCircle, ShieldOff } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { Btn } from '../ui'

/** Where the owner manages the rows this card's Always allow turns off. */
export const SOFT_CONFIRM_SETTINGS_URL = '/settings/security/soft_confirm'

/** The lines under a soft-confirm card's buttons: the command cannot be undone,
 *  the allow covers this one call, the catalog's own reason, and the Settings
 *  link. `role="alert"` so a screen reader announces it with the card. */
export function SoftConfirmWarning({ why }: { why?: string }) {
  return (
    <div role="alert" data-testid="soft-confirm-warning" className="px-3.5 pb-2.5 -mt-1 text-[12px] text-text select-text">
      <div className="flex items-start gap-1.5 font-medium text-danger">
        <AlertTriangle size={12} className="shrink-0 mt-[3px]" />
        <span className="min-w-0 break-words">{i18nT('components.softConfirm.high_risk')}</span>
      </div>
      {why && <p className="mt-0.5 break-words text-muted" data-testid="soft-confirm-why">{why}</p>}
      <a href={SOFT_CONFIRM_SETTINGS_URL} className="mt-0.5 inline-block text-accent hover:underline">{i18nT('components.softConfirm.manage_link')}</a>
    </div>
  )
}

/** Allow once, Always allow (the owner's own chat only) and the caller's Reject.
 *  Always allow turns the row off in Settings first, then approves this call
 *  once; if the row cannot be turned off, nothing is approved. */
export function SoftConfirmActions({ rule, always, disabled, className, onAllowOnce, onError }: {
  rule: string
  always: boolean
  disabled: boolean
  className: string
  onAllowOnce: () => void
  onError: (message: string) => void
}) {
  const queryClient = useQueryClient()
  const [saving, setSaving] = useState(false)
  const alwaysAllow = () => {
    setSaving(true)
    api.setSoftConfirmRow(rule, false)
      .then(data => {
        queryClient.setQueryData(['soft-confirm'], data)
        onAllowOnce()
      })
      .catch(() => onError(i18nT('components.softConfirm.always_failed')))
      .finally(() => setSaving(false))
  }
  return (
    <>
      <Btn type="button" disabled={disabled || saving} className={className} onClick={onAllowOnce} data-testid="soft-confirm-allow-once">
        <CheckCircle size={12} className="shrink-0" />{i18nT('components.chatInput.allow_once')}
      </Btn>
      {always && (
        <Btn type="button" disabled={disabled || saving} className={className} onClick={alwaysAllow} title={i18nT('components.softConfirm.always_hint')} data-testid="soft-confirm-always">
          <ShieldOff size={12} className="shrink-0" />{i18nT('components.softConfirm.always_allow')}
        </Btn>
      )}
    </>
  )
}
