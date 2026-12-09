/**
 * Settings -> Security -> SSH agent forwarding: the owner grant that forwards the
 * operator's ssh-agent socket into new sessions. One of the sections
 * `SecurityPanel.tsx` composes.
 */
import { useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { AlertTriangle, ChevronRight, Layers } from 'lucide-react'
import { Badge, Btn } from '../../components/ui'
import { SettingsCard } from '../../components/settings'
import { api } from '../../api/client'
import { acpBackendName } from '../../api/acpBackend'
import type { SshAgentConsentStatus } from '../../api/client/security'
import { AGENT_SANDBOX_PATH } from '../overview/agentSandboxLink'
import { i18nT } from '../../i18n/t'
import { fmtDateTime, fmtList } from '../../i18n/format'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { reportForError } from '../../utils/errorReport'
import { isOwnerGateRefusal } from './SecurityPanelRedaction'

/* ── SSH agent forwarding consent ───────────────────────────────────────────
 *
 * A VIEW over the grant the `/api/ssh-agent/consent` endpoints own: one row, one
 * badge per group of sessions, one action. The owner-gated handler is the only writer and records the
 * grant on Allow, the same one-step shape as the paid-AWS consent. The cached
 * read is never the authority: after a write this card INVALIDATES rather than
 * asserting the new state.
 *
 * Forwarding the ssh-agent socket lets any code a session runs authenticate as
 * the owner with every key the agent holds, for the whole session. That is why
 * the risk line is always visible rather than folded into a tooltip, and why the
 * grant is read at agent SPAWN: sessions already running are unaffected, so the
 * copy says "new sessions" and never implies a running one changed.
 *
 * `socket_present` says whether a new session would have an ssh-agent socket to
 * forward; when it would not, the card says so instead of offering a grant that
 * would forward nothing.
 */

// A cached owner-gate refusal is about the viewer's identity, and a sign-in can
// change that identity while this card is unmounted. The refusal lives in the
// query cache for the tab (`gcTime: Infinity`), so the sign-in count it was read
// under lives at module scope for the tab too: a refusal read before the latest
// `mc-auth-recovered` is no longer held, and reopening the section re-reads it.
let authGeneration = 0
let refusalGeneration = -1
if (typeof window !== 'undefined') {
  window.addEventListener('mc-auth-recovered', () => {
    authGeneration += 1
  })
}

async function readConsent(): Promise<SshAgentConsentStatus> {
  const generation = authGeneration
  try {
    return await api.sshAgentConsent()
  } catch (err) {
    refusalGeneration = generation
    throw err
  }
}

function holdsRefusal(err: unknown): boolean {
  return isOwnerGateRefusal(err) && refusalGeneration === authGeneration
}

export function SshAgentConsentCard() {
  const qc = useQueryClient()
  // Every other failure keeps the client's own retry rule.
  const defaultRetry = qc.getDefaultOptions().queries?.retry
  const clientRetry = (count: number, err: Error): boolean =>
    typeof defaultRetry === 'function'
      ? defaultRetry(count, err)
      : typeof defaultRetry === 'number'
        ? count < defaultRetry
        : defaultRetry ?? count < 3
  const { data, isLoading, isError, error } = useQuery<SshAgentConsentStatus>({
    queryKey: ['ssh-agent-consent'],
    queryFn: readConsent,
    // Not the app-wide `staleTime: Infinity`: another owner tab, or a hand edit
    // of the settings file, can change the grant, and a stale "Not allowed" over
    // a live grant is the dangerous direction. Re-read on focus and remount.
    staleTime: 0,
    // The owner gate refusing the viewer is a fact about the viewer, not a
    // transient, and every read it refuses writes an audited refusal. So a
    // refused read is not retried, and it is not repeated on focus or remount:
    // the refusal stays cached for this tab, one audited row instead of one per
    // open or refocus. An owner keeps the re-read on focus and remount.
    // `retryOnMount` takes only a boolean, so it is read from the cache at
    // mount: only a cached owner-gate refusal holds; any other cached initial
    // failure (a transient 502 that used up its retries) re-reads on remount,
    // and so does a refusal read before the latest sign-in (`holdsRefusal`).
    retry: (count, err) => !isOwnerGateRefusal(err) && clientRetry(count, err),
    retryOnMount: !holdsRefusal(qc.getQueryState(['ssh-agent-consent'])?.error),
    gcTime: Infinity,
    refetchOnMount: query => !holdsRefusal(query.state.error),
    refetchOnWindowFocus: query => !holdsRefusal(query.state.error),
  })
  const ownerGateRefused = isError && isOwnerGateRefusal(error)
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['ssh-agent-consent'] })
  }
  // The cached refusal is about the viewer's identity, and that identity can
  // change: a stale pre-owner session signs in again as the owner. The client's
  // recovery refetch skips an error that kept earlier data, so this card re-reads
  // its own grant on `mc-auth-recovered`, which fires only on a 2xx or an
  // accepted token. The card holds no draft, so a re-read overwrites nothing.
  useEffect(() => {
    const onAuthRecovered = () => {
      void qc.invalidateQueries({ queryKey: ['ssh-agent-consent'] })
    }
    window.addEventListener('mc-auth-recovered', onAuthRecovered)
    return () => window.removeEventListener('mc-auth-recovered', onAuthRecovered)
  }, [qc])
  const grant = useMutation({
    mutationFn: () => api.grantSshAgentConsent(),
    onSettled: invalidate,
  })
  const revoke = useMutation({
    mutationFn: () => api.revokeSshAgentConsent(),
    onSettled: invalidate,
  })

  // An unreadable state renders NO state, gated on `isError` rather than on
  // `data === undefined`, because react-query keeps the last good `data` across
  // a failed refetch and "Not allowed" for a grant that is now live is the
  // dangerous direction of wrong.
  const view = isError ? undefined : data
  const granted = !!view?.granted
  const busy = isLoading || grant.isPending || revoke.isPending
  // Which sessions this setting decides. `all`: the sandbox level forwards for
  // every harness, so the setting decides for none and Allow is not offered.
  // `some`: some harnesses forward regardless, so each group of sessions is
  // labelled by what it means and gets its own status.
  // `none`: the setting decides for every session.
  const forwarded = view?.forwarded_harnesses ?? []
  const tierScope: 'all' | 'some' | 'none' = view?.forwarded_without_consent
    ? 'all'
    : forwarded.length > 0 ? 'some' : 'none'
  // In mixed scope each group names the harnesses this gateway is set up to
  // run that fall in it, so the operator sees where their own sessions stand.
  // Never a harness outside that set: most harnesses are ones they never set up.
  const labels = view?.harness_labels ?? {}
  const configured = (view?.configured_harnesses ?? []).filter(id => Object.hasOwn(labels, id))
  const named = tierScope === 'some' && configured.length > 0
  const nameOf = (id: string) => acpBackendName({ id, policy_id: labels[id] })
  const decidedNames = configured.filter(id => !forwarded.includes(id)).map(nameOf)
  const forwardedNames = configured.filter(id => forwarded.includes(id)).map(nameOf)
  const groupNames = (names: string[], testId: string) => (
    <div className="text-[11px] text-muted mt-0.5 leading-relaxed" data-testid={testId}>
      {names.length > 0
        ? i18nT('pages.settings.securityPanel.ssh_agent_group_names', { names: fmtList(names) })
        : i18nT('pages.settings.securityPanel.ssh_agent_group_names_none')}
    </div>
  )
  // The sandbox level forwards with no grant: its own fact, so its own badge text.
  const onByTier = (
    <span className="inline-flex items-center gap-1">
      <Layers size={11} aria-hidden="true" className="shrink-0" />
      {i18nT('pages.settings.securityPanel.ssh_agent_state_on_by_tier')}
    </span>
  )
  const sandboxLink = (
    <Link
      to={AGENT_SANDBOX_PATH}
      data-testid="ssh-agent-sandbox-link"
      className="mt-0.5 inline-flex min-w-0 self-start items-center gap-0.5 rounded text-[11px] text-accent hover:underline focus-ring"
    >
      <span className="min-w-0">{i18nT('pages.settings.securityPanel.ssh_agent_sandbox_link')}</span>
      <ChevronRight size={12} aria-hidden="true" className="shrink-0" />
    </Link>
  )

  return (
    <SettingsCard>
      {/* What is shared sits in the info button; when to turn it on stays in
          the open, then the risk, so it reads as the cost of that choice. The
          risk stays in the open, not behind an InfoTip. */}
      <div className="flex items-center gap-1.5">
        <div className="text-[13px] font-semibold text-text">{i18nT('pages.settings.securityPanel.ssh_agent_title')}</div>
        <InfoTip text={i18nT('pages.settings.securityPanel.ssh_agent_what')} placement="top" />
      </div>
      <div className="text-[12px] text-text mt-0.5 leading-relaxed">{i18nT('pages.settings.securityPanel.ssh_agent_when')}</div>
      <div className="text-[12px] text-muted mt-1 mb-2 leading-relaxed flex items-start gap-1" data-testid="ssh-agent-risk">
        <AlertTriangle size={12} className="shrink-0 mt-[3px] text-warn" aria-hidden="true" />
        <div className="min-w-0">
          <p>{i18nT('pages.settings.securityPanel.ssh_agent_risk')}</p>
          <p>{i18nT('pages.settings.securityPanel.ssh_agent_risk_running')}</p>
        </div>
      </div>

      {view && (
        <div
          data-testid="ssh-agent-row"
          className="flex flex-col gap-1.5 border border-border rounded-md px-3 py-2"
        >
          {/* Mixed scope: say up front that the card has two groups, before
              either row's status is read alone. */}
          {tierScope === 'some' && (
            <div className="text-[12px] text-text leading-relaxed" data-testid="ssh-agent-mixed-intro">
              {i18nT('pages.settings.securityPanel.ssh_agent_mixed_intro')}
            </div>
          )}
          <div className="flex items-start gap-2">
            <div className="flex-1 min-w-0">
              <div className="text-[12px] text-text flex items-center gap-1.5 flex-wrap">
                {/* In mixed scope each row's label says what its group of
                    sessions is, so two rows never share a label with opposite
                    badges. Where the level forwards for everyone the label and
                    badge read as what sessions get, not as this setting. */}
                <span data-testid="ssh-agent-row-label">
                  {i18nT(tierScope === 'some'
                    ? 'pages.settings.securityPanel.ssh_agent_group_decided'
                    : tierScope === 'all'
                      ? 'pages.settings.securityPanel.ssh_agent_row_label_tier'
                      : 'pages.settings.securityPanel.ssh_agent_row_label')}
                </span>
                {/* Neutral in every state: "Allowed" is not the green "ok", and the
                    risk line above already carries the warning icon. */}
                <Badge variant="muted" data-testid="ssh-agent-state">
                  {tierScope === 'all'
                    ? onByTier
                    : i18nT(granted
                      ? 'pages.settings.securityPanel.ssh_agent_state_allowed'
                      : 'pages.settings.securityPanel.ssh_agent_state_not_allowed')}
                </Badge>
              </div>
              {named && groupNames(decidedNames, 'ssh-agent-row-names')}
              {/* On a tier that leaves ~/.ssh readable the spawn keeps the socket
                  with no grant for every harness, so the badge says it is on and
                  the card points at the sandbox level, the control that changes it. */}
              {tierScope === 'all' && (
                <div className="text-[11px] text-text mt-0.5 leading-relaxed" data-testid="ssh-agent-tier-forwards">
                  {i18nT('pages.settings.securityPanel.ssh_agent_tier_forwards')}
                </div>
              )}
              {tierScope === 'all' && sandboxLink}
              {!view.socket_present && (
                <div className="text-[11px] text-muted mt-0.5 leading-relaxed" data-testid="ssh-agent-no-socket">
                  {i18nT('pages.settings.securityPanel.ssh_agent_no_socket')}
                </div>
              )}
              {granted && (
                <div className="text-[11px] text-muted mt-0.5">
                  {/* A grant with no timestamp was written to the settings file
                      outside this page; say so, or two "Allowed" rows look like
                      two different states for no visible reason. */}
                  {view.granted_at
                    ? <div>{i18nT('pages.settings.securityPanel.ssh_agent_since', { time: fmtDateTime(view.granted_at) })}</div>
                    : <div>{i18nT('pages.settings.securityPanel.ssh_agent_allowed_by_file')}</div>}
                  <div>{i18nT('pages.settings.securityPanel.ssh_agent_applies_new_sessions')}</div>
                </div>
              )}
            </div>
            {granted
              ? (
                // One label in every scope; where the level forwards for
                // everyone, the help line below says what it changes.
                <Btn disabled={busy} onClick={() => revoke.mutate()} data-testid="ssh-agent-revoke">
                  {i18nT('pages.settings.securityPanel.ssh_agent_revoke')}
                </Btn>
              )
              // Every harness already forwards at this sandbox level, so Allow
              // would change nothing; the sandbox link above is the control.
              : tierScope === 'all' ? null : (
                // Disabled while no ssh-agent is visible: a grant made then
                // forwards nothing, and the note above says what to do first.
                <Btn
                  primary
                  disabled={busy || !view.socket_present}
                  onClick={() => grant.mutate()}
                  data-testid="ssh-agent-allow"
                >
                  {i18nT('pages.settings.securityPanel.ssh_agent_allow')}
                </Btn>
              )}
          </div>
          {/* A grant held while the level forwards for everyone: the button still
              removes it, but sessions keep the agent, so say both. */}
          {granted && tierScope === 'all' && (
            <div className="text-[11px] text-text mt-0.5 leading-relaxed" data-testid="ssh-agent-revoke-tier-help">
              {i18nT('pages.settings.securityPanel.ssh_agent_revoke_tier_help')}
            </div>
          )}
          {/* The usual default: some harnesses (Kiro CLI on the standard level)
              keep the socket with no grant while masked ones need it. Those
              sessions get their own label and status, so the "Not allowed" above
              never reads as the state of every session. This group sits BELOW
              the action: between the label and the control it reads as "this
              switch protects nothing". */}
          {tierScope === 'some' && (
            <div className="flex flex-col border-t border-border pt-1.5 mt-0.5" data-testid="ssh-agent-tier-group">
              <div className="text-[12px] text-text flex items-center gap-1.5 flex-wrap">
                <span data-testid="ssh-agent-tier-label">
                  {i18nT('pages.settings.securityPanel.ssh_agent_group_forwarded')}
                </span>
                <Badge variant="muted" data-testid="ssh-agent-tier-state">{onByTier}</Badge>
              </div>
              {named && groupNames(forwardedNames, 'ssh-agent-tier-names')}
              <div className="text-[11px] text-muted mt-0.5 leading-relaxed" data-testid="ssh-agent-tier-forwards-some">
                {i18nT('pages.settings.securityPanel.ssh_agent_tier_forwards_some')}
              </div>
              {sandboxLink}
            </div>
          )}
        </div>
      )}

      {ownerGateRefused ? (
        // A non-owner: not a failure to recover from, so not "could not read".
        <ErrorNotice
          variant="inline"
          className="mt-1.5"
          message={i18nT('pages.settings.securityPanel.ssh_agent_owner_only')}
          askAgent
          testId="ssh-agent-owner-only"
        />
      ) : isError && (
        <ErrorNotice variant="inline" className="mt-1.5" message={i18nT('pages.settings.securityPanel.ssh_agent_load_failed')} report={reportForError(error)} askAgent />
      )}
      {(grant.isError || revoke.isError) && (
        <ErrorNotice variant="inline" className="mt-1.5" message={i18nT('pages.settings.securityPanel.ssh_agent_save_failed')} report={reportForError(grant.error ?? revoke.error)} askAgent />
      )}
    </SettingsCard>
  )
}
