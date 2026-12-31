import { RefreshCw, ShieldCheck } from 'lucide-react'

import { i18nT } from '../i18n/t'
import { SetupShell } from './KiroPrerequisiteSetupShell'
import { Btn } from './ui'

/**
 * A deployment policy denies every agent harness: no session can start, for the
 * owner or anyone else, so this names the refusal instead of a setup step. Read
 * from the prerequisite status alone (`policy_denies_every_harness`), so it
 * needs no harness row and holds when that read fails.
 */
export function PolicyDeniedSetup({ refusal, retrying, onRetry }: {
  /** The spawn's own sentence, verbatim (server-owned, as `sign_in_remedy`). */
  refusal: string
  retrying: boolean
  onRetry: () => void
}) {
  return (
    <SetupShell asideBody="">
      <div data-testid="kiro-gate-policy-denied">
        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent-subtle text-accent">
          <ShieldCheck className="lucide-inline" />
        </div>
        <h1 className="mt-6 text-3xl font-bold tracking-tight text-text-strong">
          {i18nT('components.kiroPrerequisiteGate.agent_policy_denied')}
        </h1>
        {refusal ? (
          <p className="mt-3 max-w-lg text-sm leading-relaxed text-muted" role="status">{refusal}</p>
        ) : null}
        <div className="mt-6">
          <Btn type="button" disabled={retrying} onClick={onRetry}>
            <RefreshCw className={`lucide-inline ${retrying ? 'animate-spin' : ''}`} />
            {i18nT('components.kiroPrerequisiteGate.check_again')}
          </Btn>
        </div>
      </div>
    </SetupShell>
  )
}
