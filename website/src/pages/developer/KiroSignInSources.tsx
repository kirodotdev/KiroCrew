import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import { AlertTriangle, Info, Loader2 } from 'lucide-react'
import { api, type KasBundleStatus, type KasLoginSourceAccount, type KasLoginSources } from '../../api/client'
import { isPermissionRefusal } from '../../api/apiError'
import { ACP_BACKEND_KAS, KAS_API_KEY_SETTING, type AcpBackendConfig } from '../../api/acpBackend'
import { accountProviderLabel } from '../../components/kasProviderLabel'
import { KIRO_ACCOUNT_EMAIL_HIDDEN_KEY } from '../../components/KiroAccountModal'
import { usePersistedBool } from '../../hooks/usePersistedBool'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { clearCachedModels } from '../../providers/adapters/acp'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { SettingsLink } from '../../components/SettingsLink'
import { SettingRef } from '../../components/settingRef/SettingRef'
import { RELAY_VIEWER_CREWS_KEY, closeRelayCrews } from '../../hooks/useRelayViewerCrews'
import { i18nT } from '../../i18n/t'
import { AGENT_HARNESS_SETTINGS_TAB } from './kiroSignInLink'

/** Cache key of `GET /api/kas-login/sources`: which stored sign-in sessions run as. */
export const SOURCES_QUERY_KEY = ['kas-login-sources'] as const
// Same key the sign-in flow reads status under (KasLoginGate.QUERY_KEY).
const STATUS_QUERY_KEY = ['kas-login'] as const
// How often to ask again while the gateway is still reading kiro-cli's account name.
const NAME_POLL_MS = 2000
// How often to ask again otherwise: a `kiro-cli login` or a sign-in made in another
// tab changes the answer without this card seeing it happen.
const SOURCES_REREAD_MS = 60_000

/**
 * Which stored sign-in sessions run as. A read of its own, apart from the sign-in
 * status the card paints from, so a slow answer never holds the card back. Asks
 * again quickly while the gateway reports the kiro-cli account name as still being
 * read, and slowly after that.
 */
export function useKiroSignInSources() {
  return useQuery({
    queryKey: SOURCES_QUERY_KEY,
    queryFn: api.kasLoginSources,
    // Never poll a refusal (not the owner) again: each ask writes another denial row.
    refetchInterval: query => (isPermissionRefusal(query.state.error) ? false
      : query.state.data?.name_pending ? NAME_POLL_MS : SOURCES_REREAD_MS),
  })
}

/**
 * The built-in engine's status as last read, for what it says a `KIRO_API_KEY` set
 * on the host does (`api_key_in_use`, `api_key_ignored`). Observed only: the
 * app-level engine notice owns both reads, and stops this one when the main
 * harness is no longer Kiro Agent, so an entry left from before a switch of
 * harness is not shown.
 */
export function useObservedEngineStatus(): KasBundleStatus | undefined {
  const kas = useQuery<AcpBackendConfig>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    enabled: false,
  }).data?.agent?.acp_backend === ACP_BACKEND_KAS
  const { data } = useQuery<KasBundleStatus>({
    queryKey: ['kas-bundle'],
    queryFn: () => api.kasBundleStatus(),
    enabled: false,
  })
  return kas ? data : undefined
}

/**
 * What Settings says about a `KIRO_API_KEY` that is set and not used. With a
 * sign-in stored here, that the sign-in is used instead; with none, the whole
 * step that makes the key the sign-in: the setting, as a reference that opens the
 * command to set it, its value, and the restart it needs.
 */
export function ApiKeyIgnoredText({ signedIn }: { signedIn: boolean }) {
  if (signedIn) return <>{i18nT('pages.developer.kiroSignInCard.api_key_sign_in_wins')}</>
  return (
    <Trans
      i18nKey="pages.developer.kiroSignInCard.api_key_ignored"
      // The command the reference opens carries the value to set, not a blank.
      components={{ settingRef: <SettingRef configKey={KAS_API_KEY_SETTING} valuePlaceholder="true" /> }}
    />
  )
}

/**
 * How to stop using a `KIRO_API_KEY` the engine signs in with. The key is not a
 * sign-in stored here, so no Sign out turns it off; the setting does.
 */
export function ApiKeyStopText() {
  return (
    <Trans
      i18nKey="pages.developer.kiroSignInCard.api_key_in_use_stop"
      components={{ settingRef: <SettingRef configKey={KAS_API_KEY_SETTING} valuePlaceholder="false" /> }}
    />
  )
}

/**
 * Remove the sign-in stored in this app (the card's Sign out, and "Use the Kiro
 * CLI account"). One mutation for both, so each leaves the same state behind.
 */
export function useKiroSignOut(identity: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => api.kasLoginLogout(identity),
    onSuccess: () => {
      // Open relay Crew windows ran as this sign-in: close them now, not at
      // their next renewal.
      void closeRelayCrews()
      // The Team Crews list was the signed-out account's: drop it rather than
      // keep listing its Crews as online until the next poll.
      void queryClient.resetQueries({ queryKey: RELAY_VIEWER_CREWS_KEY })
      void queryClient.invalidateQueries({ queryKey: STATUS_QUERY_KEY })
      void queryClient.invalidateQueries({ queryKey: SOURCES_QUERY_KEY })
      // The signed-out account's model list goes with it: the gateway forgot its
      // catalog on this sign-out, and `['available-models']` would otherwise stay
      // fresh (global `staleTime: Infinity`) until a session spawns.
      clearCachedModels()
      void queryClient.resetQueries({ queryKey: ['available-models'] })
      // So does its usage reading, which names it: no stale name on the next sign-in.
      void queryClient.resetQueries({ queryKey: ['kiro-usage'] })
    },
  })
}

export type SourcesNotice =
  | 'using_kiro_cli'
  | 'kiro_cli_harness'
  | 'kiro_cli_harness_signed_out'
  | 'two_accounts'
  | 'maybe_two_accounts'

/** Notices that say which sign-in sessions use, shown above the card's sign-in state. */
export function noticeLeadsCard(kind: SourcesNotice | null): boolean {
  return kind === 'using_kiro_cli' || kind === 'kiro_cli_harness' || kind === 'kiro_cli_harness_signed_out'
}

/** What the card has to say about the two stored sign-ins, or `null` for nothing. */
export function sourcesNotice(sources: KasLoginSources | undefined): SourcesNotice | null {
  if (!sources) return null
  // The Kiro CLI harness runs only on kiro-cli's sign-in, so the one stored here
  // is never compared with it: only whether kiro-cli is signed in matters. An
  // unreadable kiro-cli store says so through its own error.
  if (sources.kiro_cli_harness) {
    if (sources.active === 'kiro_cli') return 'kiro_cli_harness'
    if (sources.active === 'none') return 'kiro_cli_harness_signed_out'
    return null
  }
  if (sources.active === 'kiro_cli') return 'using_kiro_cli'
  if (sources.active !== 'kiro_crew') return null
  // `usable` is false for a kiro-cli sign-in no session could run on (the backend
  // decides by edition: on LTS an expired access token; on oss only none stored).
  if (sources.kiro_cli.stored !== true || !sources.kiro_cli.usable) return null
  if (sources.same_account === false) return 'two_accounts'
  if (sources.same_account === null) return 'maybe_two_accounts'
  return null
}

/**
 * An account as the card names it: its e-mail, else its kind and portal, else `null`
 * (no name). `emailHidden`: the account popup's hide toggle is on, so the e-mail is
 * left out and the kind and portal name the account instead.
 */
function accountName(account: KasLoginSourceAccount, pending: boolean, emailHidden: boolean): string | null {
  if (account.email && !emailHidden) return account.email
  const label = accountProviderLabel(
    account.account_type,
    account.portal_host ? `https://${account.portal_host}` : undefined,
  )
  if (label) return label
  return pending ? i18nT('pages.developer.kiroSignInCard.account_name_checking') : null
}

/**
 * The failed read of kiro-cli's account name, as an error rather than a sentence.
 * Inline, not the boxed banner: Kiro CLI is still signed in, so a missing name is
 * a quiet line beside the account notice rather than an alarm over its button.
 * `besideChooser`: rendered where the sign-in chooser is mounted too (nothing is
 * stored here), so the hand-off is withheld; otherwise it hands off.
 */
function AccountNameError({ sources, besideChooser }: { sources: KasLoginSources; besideChooser: boolean }) {
  const title = i18nT('pages.developer.kiroSignInCard.could_not_read_account_name')
  const message = sources.name_unreadable
    ? i18nT('pages.developer.kiroSignInCard.account_name_unreadable_detail')
    : null
  if (besideChooser) {
    return (
      // No hand-off: the sign-in chooser beside it holds the Company SSO form's unsaved portal URL and region.
      <ErrorNotice className="mt-3" variant="inline" messagePlacement="below" title={title} message={message} testId="kiro-sign-in-account-name-error" />
    )
  }
  // askAgent on: signed in, the chooser is not mounted (a switch of account
  // replaces this notice with it), so the hand-off loses nothing; a `kiro-cli
  // whoami` that fails is something the agent can look into.
  return <ErrorNotice className="mt-3" variant="inline" messagePlacement="below" askAgent title={title} message={message} testId="kiro-sign-in-account-name-error" />
}

/**
 * A sign-in store that could not be read (`stored === null`): the one stored in
 * this app, kiro-cli's, or both, one error each, naming the store. Not "signed
 * out": whether that store holds a sign-in is unknown. Shown apart from the
 * account notice, which has nothing to say about an unknown store, and leaves the
 * card's sign-in status and controls as they are. A Shared Crew teammate's hint
 * asks the owner, whose sign-in it is to make.
 */
export function SignInStoreUnreadableErrors({ sources }: { sources: KasLoginSources | undefined }) {
  const { notOwner } = useViewerIsNotOwner()
  const crewHint = notOwner
    ? i18nT('components.kasLogin.crew_ask_owner')
    : i18nT('pages.developer.kiroSignInCard.could_not_check_kiro_crew_hint')
  return (
    <>
      {/* No hand-off: the embedded Company SSO form can hold an unsaved portal URL and region. */}
      {/* The way forward: a sign-in replaces a vault no key opens (auth/store.py keeps the old file). */}
      <ErrorNotice
        className="mb-3"
        title={i18nT('pages.developer.kiroSignInCard.could_not_check_kiro_crew')}
        message={sources?.kiro_crew.stored === null ? crewHint : null}
        testId="kiro-sign-in-kiro-crew-unreadable"
      />
      {/* No hand-off: the embedded Company SSO form can hold an unsaved portal URL and region. */}
      <ErrorNotice
        className="mb-3"
        message={sources?.kiro_cli.stored === null ? i18nT('pages.developer.kiroSignInCard.could_not_check_kiro_cli') : null}
        testId="kiro-sign-in-kiro-cli-unreadable"
      />
    </>
  )
}

/**
 * Says which account Kiro Agent runs as when kiro-cli is signed in too:
 * - nothing stored here: sessions use the kiro-cli sign-in, named, and whether
 *   signing in here also moves new chats to the built-in engine (a Shared Crew
 *   teammate, who cannot sign the Crew in, reads only the account);
 * - both stored for different accounts (or not provably the same): names both and
 *   offers to remove the one stored here, so sessions go back to kiro-cli's.
 * Removing asks once, in place, and is undone by signing in here again. On the
 * Kiro CLI harness with kiro-cli signed out, a teammate's line stops at why the
 * agents can't start.
 */
export function KiroSignInSourcesNotice({
  sources,
  identity,
  hideTitle = false,
}: {
  sources: KasLoginSources | undefined
  /** The stored sign-in's slot (`KasLoginStatus.identity`), which the removal names. */
  identity: string
  /** `using_kiro_cli` only: the page header already reads as this notice's title. */
  hideTitle?: boolean
}) {
  const kind = sourcesNotice(sources)
  const [confirming, setConfirming] = useState(false)
  const remove = useKiroSignOut(identity)
  const [emailHidden] = usePersistedBool(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY, true)
  // Signing the Crew in is its owner's: a teammate's lines leave out the sign-in.
  const { notOwner } = useViewerIsNotOwner()
  // The entry the chat's sign-in card reads (`KiroSignInPrompt`), so the two agree.
  const moves = useQuery<KasBundleStatus>({
    queryKey: ['kas-bundle'],
    queryFn: () => api.kasBundleStatus(),
    enabled: kind === 'using_kiro_cli',
    retry: false,
  }).data?.sign_in_moves_to_engine === true
  if (!sources || !kind) return null
  const cli = accountName(sources.kiro_cli, sources.name_pending, emailHidden)
  if (kind === 'using_kiro_cli') {
    return (
      <div
        className="mb-3 flex items-start gap-3"
        role="status"
        data-testid="kiro-sign-in-sources"
        data-notice={kind}
      >
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-ok/15 text-ok-text" aria-hidden="true">
          <Info className="lucide-inline" />
        </div>
        <div className="min-w-0 flex-1">
          {hideTitle ? null : (
            <p className="text-sm font-medium text-text-strong">
              {i18nT('pages.developer.kiroSignInCard.using_kiro_cli_title')}
            </p>
          )}
          <p className={`${hideTitle ? '' : 'mt-0.5 '}text-[13px] leading-relaxed text-muted`}>
            {notOwner
              ? cli
                ? i18nT('pages.developer.kiroSignInCard.using_kiro_cli_body_teammate', { account: cli })
                : i18nT('pages.developer.kiroSignInCard.using_kiro_cli_body_unnamed_teammate')
              : cli
                ? i18nT(moves
                  ? 'pages.developer.kiroSignInCard.using_kiro_cli_body_moves'
                  : 'pages.developer.kiroSignInCard.using_kiro_cli_body', { account: cli })
                : i18nT(moves
                  ? 'pages.developer.kiroSignInCard.using_kiro_cli_body_unnamed_moves'
                  : 'pages.developer.kiroSignInCard.using_kiro_cli_body_unnamed')}
          </p>
          <AccountNameError sources={sources} besideChooser />
        </div>
      </div>
    )
  }
  if (kind === 'kiro_cli_harness' || kind === 'kiro_cli_harness_signed_out') {
    const signedOut = kind === 'kiro_cli_harness_signed_out'
    return (
      <div
        className="mb-3 flex items-start gap-3"
        role="status"
        data-testid="kiro-sign-in-sources"
        data-notice={kind}
      >
        <div
          className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg ${signedOut ? 'bg-warn/15 text-warn-text' : 'bg-ok/15 text-ok-text'}`}
          aria-hidden="true"
        >
          {signedOut ? <AlertTriangle className="lucide-inline" /> : <Info className="lucide-inline" />}
        </div>
        <div className="min-w-0 flex-1">
          {hideTitle ? null : (
            <p className="text-sm font-medium text-text-strong">
              {signedOut
                ? i18nT('pages.developer.kiroSignInCard.kiro_cli_harness_signed_out_title')
                : i18nT('pages.developer.kiroSignInCard.kiro_cli_harness_title')}
            </p>
          )}
          <p className={`${hideTitle ? '' : 'mt-0.5 '}text-[13px] leading-relaxed text-muted`}>
            {signedOut
              ? notOwner
                ? i18nT('pages.developer.kiroSignInCard.kiro_cli_harness_signed_out_body_teammate')
                : i18nT('pages.developer.kiroSignInCard.kiro_cli_harness_signed_out_body', { command: 'kiro-cli login' })
              : cli
                ? i18nT('pages.developer.kiroSignInCard.kiro_cli_harness_body', { account: cli })
                : i18nT('pages.developer.kiroSignInCard.kiro_cli_harness_body_unnamed')}
          </p>
          {signedOut ? null : <AccountNameError sources={sources} besideChooser />}
          <SettingsLink
            tab={AGENT_HARNESS_SETTINGS_TAB}
            className="mt-1 inline-block rounded text-[13px] font-medium text-accent hover:underline focus-ring-accent"
            data-testid="kiro-sign-in-open-agent-harness"
          >
            {i18nT('pages.developer.kiroSignInCard.open_agent_harness')}
          </SettingsLink>
        </div>
      </div>
    )
  }
  const here = accountName(sources.kiro_crew, false, emailHidden)
  // A missing name, or two that read the same ("Builder ID" beside "Builder ID"),
  // names no one: say where each sign-in lives instead.
  const byPlace = !here || !cli || here === cli
  return (
    <div className="mb-4" role="status" data-testid="kiro-sign-in-sources" data-notice={kind}>
      <div className="flex items-start gap-3">
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-warn/15 text-warn-text" aria-hidden="true">
          <AlertTriangle className="lucide-inline" />
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-text-strong">
            {kind === 'two_accounts'
              ? i18nT('pages.developer.kiroSignInCard.two_accounts_title')
              : i18nT('pages.developer.kiroSignInCard.maybe_two_accounts_title')}
          </p>
          <p className="mt-0.5 text-[13px] leading-relaxed text-muted">
            {byPlace
              ? kind === 'two_accounts'
                ? i18nT('pages.developer.kiroSignInCard.two_accounts_body_by_place')
                : i18nT('pages.developer.kiroSignInCard.maybe_two_accounts_body_by_place')
              : kind === 'two_accounts'
                ? i18nT('pages.developer.kiroSignInCard.two_accounts_body', { here, cli })
                : i18nT('pages.developer.kiroSignInCard.maybe_two_accounts_body', { here, cli })}
          </p>
          <AccountNameError sources={sources} besideChooser={false} />
          {sources.can_use_kiro_cli && !confirming ? (
            <>
              <Btn
                type="button"
                className="mt-2"
                onClick={() => setConfirming(true)}
                data-testid="kiro-sign-in-use-kiro-cli"
              >
                {i18nT('pages.developer.kiroSignInCard.use_kiro_cli_account')}
              </Btn>
              <p className="mt-1 text-[12px] text-muted">
                {i18nT('pages.developer.kiroSignInCard.use_kiro_cli_removes')}
              </p>
            </>
          ) : null}
          {sources.can_use_kiro_cli && confirming ? (
            <div className="mt-2" role="group" aria-label={i18nT('pages.developer.kiroSignInCard.use_kiro_cli_account')}>
              <p className="text-[13px] leading-relaxed text-text" data-testid="kiro-sign-in-use-kiro-cli-explain">
                {i18nT('pages.developer.kiroSignInCard.use_kiro_cli_explain')}
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <Btn
                  type="button"
                  danger
                  disabled={remove.isPending}
                  onClick={() => remove.mutate()}
                  data-testid="kiro-sign-in-remove"
                >
                  {remove.isPending ? <Loader2 className="lucide-inline animate-spin" aria-hidden="true" /> : null}
                  {i18nT('pages.developer.kiroSignInCard.remove_this_sign_in')}
                </Btn>
                {/* Focus lands on the choice that changes nothing. */}
                <Btn
                  type="button"
                  autoFocus
                  disabled={remove.isPending}
                  onClick={() => setConfirming(false)}
                  data-testid="kiro-sign-in-keep"
                >
                  {i18nT('pages.developer.kiroSignInCard.keep_it')}
                </Btn>
              </div>
            </div>
          ) : null}
        </div>
      </div>
      <ErrorNotice
        className="mt-3"
        askAgent
        title={i18nT('pages.developer.kiroSignInCard.could_not_sign_out')}
        message={remove.error?.message || null}
        testId="kiro-sign-in-remove-error"
      />
    </div>
  )
}
