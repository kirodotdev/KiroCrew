import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'

import type { KasLoginProfile } from '../api/client'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'

/**
 * The sign-in step a company sign-in shows when it can use more than one Kiro
 * profile: one radio row per profile (name and region), `selected` preselected,
 * Continue to finish with the pick, and the waiting step's way back out.
 */
export default function KasProfileChoice({
  profiles,
  selected,
  busy,
  notice,
  askAgent,
  current,
  cancelLabel,
  continueLabel,
  intro,
  hidden = 0,
  canContinue = true,
  onContinue,
  onCancel,
}: {
  profiles: KasLoginProfile[]
  selected: string
  /** The profile already in use, when one is: its row says so, and Continue waits for another pick. */
  current?: string
  /** The way back out's label, where it is not another sign-in. */
  cancelLabel?: string
  /** Continue's label, where the pick changes a stored sign-in. */
  continueLabel?: string
  /** One line in place of the heading and its body, where a dialog title already names the step. */
  intro?: string
  /** How many profiles are not listed because this sign-in was made with a code. */
  hidden?: number
  /** False when there is nothing to pick (a list of one): no Continue button. */
  canContinue?: boolean
  /** True while the pick (or a cancel) is in flight: nothing can be pressed twice. */
  busy: boolean
  /** A cancel that did not settle, as on the waiting step. */
  notice: string
  /** Offer the agent hand-off on that notice: in card chrome only, as on the waiting step. */
  askAgent: boolean
  onContinue: (arn: string) => void
  onCancel: () => void
}) {
  const { t } = useTranslation()
  const [arn, setArn] = useState(selected)
  const group = useId()
  return (
    <div className="w-full max-w-md" data-testid="kas-profile-choice">
      {intro ? (
        <p className="text-[13px] text-muted" data-testid="kas-profile-choice-intro">{intro}</p>
      ) : (
        <>
          <p id={`${group}-title`} className="text-[15px] font-semibold text-text-strong">
            {t('components.kasLogin.choose_profile_title')}
          </p>
          <p className="mt-1 text-[13px] text-muted">{t('components.kasLogin.choose_profile_body')}</p>
        </>
      )}
      <div
        role="radiogroup"
        aria-labelledby={intro ? undefined : `${group}-title`}
        aria-label={intro ? t('components.kasLogin.choose_profile_title') : undefined}
        className="mt-4 space-y-2"
      >
        {profiles.map(profile => (
          <label
            key={profile.arn}
            className={`flex cursor-pointer items-center gap-3 rounded-lg border p-3 ${arn === profile.arn ? 'border-accent bg-accent-subtle' : 'border-border bg-bg'}`}
          >
            <input
              type="radio"
              name={group}
              value={profile.arn}
              aria-label={profile.name || profile.arn}
              aria-describedby={current && profile.arn === current ? `${group}-in-use` : undefined}
              checked={arn === profile.arn}
              disabled={busy}
              onChange={() => setArn(profile.arn)}
              className="accent-[var(--accent)]"
            />
            <span className="min-w-0 flex-1" translate="no">
              <span className="block truncate text-[13px] font-medium text-text">{profile.name || profile.arn}</span>
              {profile.region ? <span className="block text-[12px] text-muted">{profile.region}</span> : null}
            </span>
            {current && profile.arn === current ? (
              <span id={`${group}-in-use`} className="shrink-0 text-[12px] text-muted">
                {t('components.kasLogin.choose_profile_in_use')}
              </span>
            ) : null}
          </label>
        ))}
      </div>
      {hidden > 0 ? (
        <p className="mt-3 text-[13px] text-muted" data-testid="kas-profile-choice-hidden">
          {t('components.kasLogin.choose_profile_hidden', { hidden })}
        </p>
      ) : null}
      <ErrorNotice className="mt-4" askAgent={askAgent} message={notice || null} testId="kas-login-settle-error" />
      <div className="mt-4 flex items-center gap-2">
        {canContinue ? (
          <Btn type="button" primary disabled={busy || arn === current} onClick={() => onContinue(arn)}>
            {continueLabel ?? t('components.kasLogin.choose_profile_continue')}
          </Btn>
        ) : null}
        <Btn type="button" disabled={busy} onClick={onCancel}>
          {cancelLabel ?? t('components.kasLogin.use_different_sign_in')}
        </Btn>
      </div>
    </div>
  )
}
