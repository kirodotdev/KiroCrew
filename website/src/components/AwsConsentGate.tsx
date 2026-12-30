import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
import { hashKey, useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, ShieldCheck, Receipt } from 'lucide-react'
import { api, type AwsConsentStatus } from '../api/client'
import ErrorNotice, { HiddenWhileWaiting } from './ErrorNotice'
import { Btn, Badge, Card, CardTitle } from './ui'
import { i18nT } from '../i18n/t'
import { fmtDate } from '../i18n/format'

const targetOf = (status: AwsConsentStatus) => JSON.stringify([status.profile, status.region])

/**
 * Confirmation gate for a paid AWS service (Amazon Polly, Amazon Transcribe).
 *
 * Renders inline in the settings card rather than as a blocking modal, and that
 * is deliberate: the confirmation is durable state the operator should be able
 * to SEE and withdraw at any time, not a one-shot dialog that disappears once
 * answered. A modal would also have nowhere to live for the case that matters
 * most -- a grant that was revoked automatically because the account changed.
 *
 * The three facts the issue asks for (service, region, credential source) come
 * from the backend along with the account it actually resolves to, because only
 * the backend can run the identity probe. Nothing here decides anything: the
 * backend refuses to record a confirmation it cannot attach an account to, so
 * this component cannot manufacture consent by rendering a button.
 *
 * `onConsentChange` exists because a grant gates data this component cannot
 * name. It invalidates its own status, while callers invalidate only the
 * service-specific surfaces they own. A surface may decide whether to show the
 * ask from its own cached answer (a 409 on a gated read). Without a way to
 * invalidate that too, withdrawing leaves the operator with no receipt, no ask,
 * and a stale row: nothing on screen offers the confirm back. Callers whose surfaces do not depend on a
 * grant omit it.
 */
export default function AwsConsentGate({
  service,
  onConsentChange,
  onConfirm,
  onConfirmed,
  withdrawable = true,
  withdrawEffect,
  compact = false,
  askAgent = false,
  target,
  targetPending = false,
}: {
  service: string
  /** Invalidate caller-owned queries whose content depends on this grant. */
  onConsentChange?: () => void
  /** The confirmation was recorded: a host whose confirm button also turns its service on does so here,
   *  unless the person chose something else after that press. It gets what *onConfirm* returned at
   *  that press: two confirmations can be on their way at once. */
  onConfirmed?: (press?: number) => void
  /** The confirm button was pressed; its answer can take seconds. */
  onConfirm?: () => number
  /** Off while the host shows another way to stop the service: the receipt then only informs. */
  withdrawable?: boolean
  /** What withdrawing does here, where the shared sentence does not say it: for a service the host
   *  turned off, so its receipt has no green. */
  withdrawEffect?: string
  /**
   * Render as ONE ROW instead of the full card, for a host that already owns a
   * "Paid services" card and stacks several gates in a `divide-y` list. Every
   * state — receipt, ask, failed status read — is one row, and compact mode
   * draws no container of its own, so the host's card is the only card.
   *
   * The ask keeps the facts a confirmation needs (region, credential source,
   * and the account it would bill) in the row's own meta line rather than
   * dropping them: the row is smaller, not less informed. The receipt keeps the
   * credential source for the same reason — the only other way to read it was
   * to withdraw and re-read the full ask, a destructive act to answer an audit
   * question.
   */
  compact?: boolean
  /**
   * Offer the agent hand-off on this gate's error notices. Off by default for
   * the same reason `ErrorNotice` defaults it off: the gate sits inside settings
   * panels that hold unsaved drafts, and only the HOST knows whether the
   * navigation would destroy one. A host with nothing to lose opts in.
   */
  askAgent?: boolean
  /**
   * Explicit (profile, region) to confirm: for bedrock-kb, where the target
   * lives in the add-source form until the source is saved, and bedrock-voice,
   * where the grant itself keeps it. The backend probes
   * this target fresh and 409s on any echo mismatch, and a grant only ever
   * authorizes calls whose (profile, region) match it exactly.
   */
  target?: { profile: string; region: string }
  /**
   * Keep a targeted compact card mounted but inert while its host is editing
   * the target. The pending row uses no target data and offers no confirmation,
   * so it cannot name or approve the previously committed profile.
   */
  targetPending?: boolean
}) {
  const qc = useQueryClient()
  const held = useOwnerOnlyAction('owner_credentials.consent')
  const queryKey = target
    ? ['awsConsent', service, target.profile, target.region]
    : ['awsConsent', service]
  const consentQ = useQuery<AwsConsentStatus>({
    // The plain key stays exactly ['awsConsent', service] — hosts seed and
    // invalidate it by that shape. Only a targeted (bedrock-kb) mount keys
    // the target in, so per-target probes do not share cache entries.
    queryKey,
    // Two-arg call only when a target exists: every non-bedrock mount keeps
    // the plain single-arg shape (pinned by the gate's own tests).
    queryFn: () => (target ? api.awsConsent(service, target) : api.awsConsent(service)),
    enabled: !targetPending,
  })

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['awsConsent', service] })
    onConsentChange?.()
  }

  const grantMut = useMutation({
    // Send the values this render DISPLAYED, not whatever the server reads at
    // POST time: the backend 409s on a mismatch, so a confirmation cannot land
    // on an account the operator never saw.
    mutationFn: () => {
      const shown = {
        profile: consentQ.data?.profile ?? '',
        region: consentQ.data?.region ?? '',
        account: consentQ.data?.account ?? '',
      }
      return target
        ? api.grantAwsConsent(service, shown, target)
        : api.grantAwsConsent(service, shown)
    },
    onMutate: () => onConfirm?.(),
    onSuccess: (_data, _asked, press) => onConfirmed?.(press),
    onSettled: invalidate,
  })
  // A sign-in that ran out is renewed outside this page, so nothing here would ask again by itself.
  // It carries the target it asked for, which may not be the one shown when the answer comes.
  const recheckMut = useMutation({
    mutationFn: (asked: { target: typeof target; queryKey: string[]; of: string }) => api.awsConsent(service, asked.target, true),
    onSuccess: (data, asked) => {
      // The settings may name another profile by now, and its own answer be here already.
      const shown = qc.getQueryData<AwsConsentStatus>(asked.queryKey)
      if (shown && targetOf(shown) !== asked.of) return
      // This very answer shows: only the first one after another sign-in says that the account changed.
      qc.setQueryData(asked.queryKey, data)
      void qc.invalidateQueries({ queryKey: ['awsConsent', service], predicate: q => q.queryHash !== hashKey(asked.queryKey) })
      onConsentChange?.()
    },
  })
  // Why the account can not be named, or why asking again failed, with the way to ask.
  const unresolved = (status: AwsConsentStatus, className: string) => {
    const failed = recheckMut.variables?.of === targetOf(status) ? recheckMut.error : null
    const message = failed
      ? (failed instanceof Error ? failed.message : String(failed))
      // The AWS CLI's own words for a sign-in that ran out name nothing a reader can do.
      : status.signIn
        ? i18nT('components.awsConsentGate.sign_in_again', { retry: i18nT('components.awsConsentGate.retry') })
        : status.identityDetail
    return (
      <div className={'flex flex-wrap items-center gap-2 ' + className}>
        <ErrorNotice
          variant="inline"
          className="min-w-0"
          askAgent={askAgent}
          testId="aws-consent-identity-error"
          message={message}
        />
        <HiddenWhileWaiting message={message}>
          <Btn onClick={() => recheckMut.mutate({ target, queryKey, of: targetOf(status) })} disabled={recheckMut.isPending} busy={recheckMut.isPending} data-testid={'aws-consent-' + service + '-recheck'}>
            <RefreshCw size={13} />
            {i18nT('components.awsConsentGate.retry')}
          </Btn>
        </HiddenWhileWaiting>
      </div>
    )
  }
  const revokeMut = useMutation({
    mutationFn: () => api.revokeAwsConsent(service),
    // At once, before the reads that follow: each asks AWS, which takes seconds.
    onSuccess: () => qc.setQueriesData<AwsConsentStatus>({ queryKey: ['awsConsent', service] }, old => old && { ...old, granted: false, grant: null }),
    onSettled: invalidate,
  })

  // One row geometry for all three compact states, so a receipt, an ask and a
  // failed read line up in the host's list. `flex-wrap` plus a text-block basis
  // is what makes the right-hand cluster drop UNDER the text at 390px instead
  // of squeezing the service name to nothing.
  const rowClass = 'flex flex-wrap items-center gap-x-3 gap-y-2 py-2.5 text-[13px]'
  const rowTextClass = 'min-w-0 flex-1 basis-[12rem]'
  // bedrock-kb says what one confirmation bills in the row itself; the other
  // services keep the generic notice.
  const billingShort = service === 'bedrock-kb'
    ? i18nT('components.awsConsentGate.bedrock_kb_billing_short')
    : i18nT('components.awsConsentGate.billing_notice_short')

  // A targeted card stays in place while its host edits the target. It shows
  // no data from the previously committed profile and has no action, so a
  // pointer cannot confirm credentials that the field no longer names.
  if (targetPending) {
    // The service label names the service, not the target, so the pending row
    // keeps the title the reader just saw on this card.
    const cachedLabel = qc
      .getQueriesData<AwsConsentStatus>({ queryKey: ['awsConsent', service] })
      .map(([, data]) => data?.serviceLabel)
      .find(Boolean)
    return (
      <div
        className={rowClass}
        data-testid={'aws-consent-' + service}
        aria-disabled="true"
      >
        <Receipt className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
        <div className={rowTextClass}>
          <div className="truncate font-medium text-text-strong" data-testid={'aws-consent-' + service + '-title'}>
            {cachedLabel || i18nT('components.awsConsentGate.confirm_title')}
          </div>
          <div className="mt-0.5 text-[12px] text-muted">
            {billingShort}
          </div>
          <div className="mt-0.5 text-[12px] text-muted" data-testid={'aws-consent-' + service + '-pending-hint'}>
            {i18nT('components.awsConsentGate.pending_profile_hint')}
          </div>
        </div>
        <Badge variant="muted">{i18nT('components.awsConsentGate.badge_not_enabled')}</Badge>
      </div>
    )
  }

  // A status read that failed used to render NOTHING — indistinguishable from a
  // gate that has nothing to ask, on the surface that decides whether a paid
  // service may bill. The message is the transport's own (journaled), so the
  // notice recovers its endpoint and status from that. A transient read is the
  // one failure the reader can clear alone, and with the grant/withdraw
  // controls gone this notice is the card's only surface, so it carries the
  // retry itself rather than relying on the host to offer one.
  if (consentQ.isError) {
    const notice = (
      <ErrorNotice
        message={consentQ.error instanceof Error ? consentQ.error.message : String(consentQ.error)}
        title={i18nT('components.awsConsentGate.status_failed')}
        askAgent={askAgent}
        // Inline in a row, boxed when the gate is the card. The notice is the
        // whole content either way, so it takes the full width it is given.
        variant={compact ? 'inline' : 'block'}
        className="w-full"
        testId={'aws-consent-' + service + '-error'}
      />
    )
    const retry = (
      <Btn onClick={() => consentQ.refetch()} data-testid={'aws-consent-' + service + '-error-retry'}>
        <RefreshCw size={13} />
        {i18nT('components.awsConsentGate.retry')}
      </Btn>
    )
    if (compact) {
      return (
        <div className={rowClass} data-testid={'aws-consent-' + service + '-error-card'}>
          <div className={rowTextClass}>{notice}</div>
          {retry}
        </div>
      )
    }
    return (
      <div className="flex flex-col items-start gap-2" data-testid={'aws-consent-' + service + '-error-card'}>
        {notice}
        {retry}
      </div>
    )
  }
  if (!consentQ.isSuccess) return null
  const c = consentQ.data
  const busy = grantMut.isPending || revokeMut.isPending
  const ownerNote = held && (
    <div className="basis-full text-[12px] text-muted" data-testid="aws-consent-owner-only">{i18nT('sharedCrew.owner_only')}</div>
  )
  // The write that last failed, if any. `onSettled` re-reads the status either
  // way, so the card below already shows the truth; this line says WHY the
  // click did not change it.
  const writeError = grantMut.error ?? revokeMut.error
  const writeNotice = (className: string) => writeError ? (
    <ErrorNotice
      message={writeError instanceof Error ? writeError.message : String(writeError)}
      title={i18nT(grantMut.error
        ? 'components.awsConsentGate.confirm_failed'
        : 'components.awsConsentGate.withdraw_failed')}
      askAgent={askAgent}
      className={className}
      testId={'aws-consent-' + service + '-write-error'}
    />
  ) : null
  const region = c.region || i18nT('components.awsConsentGate.provider_default')
  // Prefer the LIVE account, but fall back to the one the grant recorded. A
  // probe can fail for reasons that say nothing about the grant (no network, no
  // sandbox backend, expired SSO), and in that state the account the operator
  // actually confirmed is more useful than "could not be resolved" -- it is
  // also the account the gate is still enforcing against.
  const account = c.identityResolved ? c.account : c.grant?.account || ''
  const accountText = account || i18nT('components.awsConsentGate.unresolved_account')
  const sep = <span aria-hidden="true">·</span>

  // A granted receipt in compact mode is one row: what is confirmed, the
  // account and credentials it bills through, when it was confirmed, and the
  // withdraw on the right. The withdraw keeps its object ("Withdraw
  // confirmation") even here: a bare "Withdraw" beside a cloud-drive row read
  // as withdrawing the drive itself.
  if (compact && c.granted && !c.revokedOnAccountChange) {
    const off = withdrawable && !!withdrawEffect
    return (
      <div className={rowClass} data-testid={'aws-consent-' + service}>
        <ShieldCheck className={'h-3.5 w-3.5 shrink-0 ' + (off ? 'text-muted' : 'text-ok')} aria-hidden="true" />
        <div className={rowTextClass}>
          <div className="truncate font-medium text-text-strong">{c.serviceLabel}</div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[12px] text-muted">
            <span>
              {i18nT('components.awsConsentGate.aws_account')}{' '}
              <span className="font-mono" data-testid="aws-consent-account">{accountText}</span>
            </span>
            {sep}
            {target && <><span data-testid="aws-consent-region">{region}</span>{sep}</>}
            <span className="min-w-0 truncate font-mono" data-testid="aws-consent-source">{c.credentialSource}</span>
            {c.grant?.granted_at && (
              <>
                {sep}
                <span data-testid="aws-consent-granted-at">
                  {i18nT('components.awsConsentGate.confirmed_on', { date: fmtDate(c.grant.granted_at) })}
                </span>
              </>
            )}
          </div>
          {/* What the withdraw DOES, said before it is clicked: a reader who
              could not tell whether the drive would keep working did not dare
              click it, and the row is its only surface on the landing pane. */}
          {withdrawable && (
            <div className="mt-0.5 text-[12px] text-muted" data-testid="aws-consent-withdraw-effect">
              {withdrawEffect ?? i18nT('components.awsConsentGate.withdraw_effect')}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Badge variant={off ? 'muted' : 'ok'}>{i18nT('components.awsConsentGate.badge_confirmed')}</Badge>
          {withdrawable && (
            <Btn
              danger
              disabled={busy || held}
              onClick={() => revokeMut.mutate()}
              data-testid={'aws-consent-' + service + '-withdraw'}
            >
              {i18nT('components.awsConsentGate.withdraw')}
            </Btn>
          )}
        </div>
        {/* The confirmation stands, and nothing runs in the account until AWS names it again. */}
        {target && !c.identityResolved && c.identityDetail ? unresolved(c, 'basis-full') : null}
        {/* A full-width child of the row, so a refused withdraw is said under the
            receipt it failed to remove rather than breaking the row's layout. */}
        {ownerNote}
        {writeNotice('basis-full')}
      </div>
    )
  }

  // The compact ASK: the same row, with the billing sentence and the facts the
  // confirmation would apply to — the ACCOUNT it would bill first among them,
  // because the gate resolves that from the credentials and not from the
  // account the app has selected, and the row is the only place that mismatch
  // can show. `revokedOnAccountChange` keeps its own sentence here rather than
  // forcing the full card — the state's whole point is that the reader must
  // re-read the account, and the meta line names it.
  //
  // A grant that is BOTH recorded and account-revoked is not a state the
  // backend produces; if it ever appears it falls through to the full card
  // below, which has room to say both things.
  if (compact && !c.granted) {
    return (
      <div className={rowClass} data-testid={'aws-consent-' + service}>
        <Receipt className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
        <div className={rowTextClass}>
          <div className="truncate font-medium text-text-strong">{c.serviceLabel}</div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[12px] text-muted">
            <span data-testid="aws-consent-billing-short">{billingShort}</span>
            {sep}
            <span>
              {i18nT('components.awsConsentGate.aws_account')}{' '}
              <span className="font-mono" data-testid="aws-consent-account">{accountText}</span>
            </span>
            {sep}
            <span>{region}</span>
            {sep}
            <span className="min-w-0 truncate font-mono" data-testid="aws-consent-source">{c.credentialSource}</span>
          </div>
          {/* The row above says what is billed; the price list is the
              follow-up detail. */}
          {service === 'bedrock-kb' && (
            <div className="mt-0.5 text-[12px] text-muted" data-testid="aws-consent-billing-detail">
              <a
                href="https://aws.amazon.com/bedrock/pricing/"
                target="_blank"
                rel="noopener noreferrer"
                className="underline"
              >
                {i18nT('components.awsConsentGate.aws_pricing_link')}
              </a>
            </div>
          )}
          {c.revokedOnAccountChange && (
            <div className="mt-0.5 text-[12px] text-warn" data-testid="aws-consent-account-changed">
              {i18nT('components.awsConsentGate.account_changed')}
            </div>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="muted">{i18nT('components.awsConsentGate.badge_not_enabled')}</Badge>
          <Btn
            primary
            disabled={busy || held || !c.identityResolved}
            onClick={() => grantMut.mutate()}
            data-testid={'aws-consent-' + service + '-confirm'}
          >
            {i18nT('components.awsConsentGate.confirm_button')}
          </Btn>
        </div>
        {/* Why the confirm is inert. `identityDetail` is only set when the
            identity probe FAILED, so it is an error surface and the hand-off is
            the host's call, exactly as in the full card. */}
        {!c.identityResolved && c.identityDetail ? unresolved(c, 'basis-full') : null}
        {ownerNote}
        {writeNotice('basis-full')}
      </div>
    )
  }

  return (
    <Card
      // No bottom margin: every host of this card already spaces it (a settings
      // panel's own row rhythm, or the accounts pane's `gap-3` column), and a
      // margin here would stack on top of that.
      className={'mb-0' + (c.granted ? '' : ' border-warn')}
      data-testid={'aws-consent-' + service}
    >
      <CardTitle>
        <ShieldCheck className={'h-3.5 w-3.5 shrink-0 ' + (c.granted ? 'text-ok' : 'text-accent')} aria-hidden="true" />
        {c.granted
          ? i18nT('components.awsConsentGate.confirmed_title')
          : i18nT('components.awsConsentGate.confirm_title')}
      </CardTitle>

      {c.revokedOnAccountChange ? (
        <p className="mb-2 text-[13px] text-warn">
          {i18nT('components.awsConsentGate.account_changed')}
        </p>
      ) : null}

      {/* One column by default, two from `sm` up. A translated label can be long
          ("Quelle der Anmeldedaten"), and an `auto` label column sized to it
          would leave the value column nothing at 320px. Stacking below `sm`
          gives each value the full width instead. Labels are the 12px meta
          size, values the 13px reading size, so the pair reads as one fact. */}
      <dl className="mb-3 grid grid-cols-1 gap-x-3 gap-y-1 sm:grid-cols-[auto_1fr]">
        <dt className="text-[12px] text-muted">{i18nT('components.awsConsentGate.service')}</dt>
        <dd className="mb-1 min-w-0 break-all text-[13px] text-text sm:mb-0">{c.serviceLabel}</dd>
        <dt className="text-[12px] text-muted">{i18nT('components.awsConsentGate.region')}</dt>
        <dd className="mb-1 min-w-0 break-all text-[13px] text-text sm:mb-0">{region}</dd>
        <dt className="text-[12px] text-muted">{i18nT('components.awsConsentGate.credential_source')}</dt>
        <dd className="mb-1 min-w-0 break-all font-mono text-[13px] text-text sm:mb-0" data-testid="aws-consent-source">
          {c.credentialSource}
        </dd>
        <dt className="text-[12px] text-muted">{i18nT('components.awsConsentGate.aws_account')}</dt>
        <dd className="min-w-0 break-all font-mono text-[13px] text-text" data-testid="aws-consent-account">
          {accountText}
        </dd>
      </dl>

      {!c.identityResolved && c.identityDetail && !c.granted ? (
        // `identityDetail` is only set when the identity probe FAILED (the
        // backend's last_error for the credential check), so it is an error
        // surface. The hand-off decision is the host's, via the same delegated
        // `askAgent` prop the read/write notices use (see the prop doc above).
        unresolved(c, 'mb-2')
      ) : null}

      {c.granted ? (
        <Btn danger disabled={busy || held} onClick={() => revokeMut.mutate()} data-testid={'aws-consent-' + service + '-withdraw'}>
          {i18nT('components.awsConsentGate.withdraw')}
        </Btn>
      ) : (
        <>
          <p className="mb-2 text-[13px] text-muted">{i18nT('components.awsConsentGate.billing_notice')}</p>
          <Btn
            primary
            disabled={busy || held || !c.identityResolved}
            onClick={() => grantMut.mutate()}
            data-testid={'aws-consent-' + service + '-confirm'}
          >
            {i18nT('components.awsConsentGate.confirm_button')}
          </Btn>
        </>
      )}
      {ownerNote}
      {writeNotice('mt-2')}
    </Card>
  )
}
