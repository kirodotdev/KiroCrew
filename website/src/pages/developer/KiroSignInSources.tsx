import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import { AlertTriangle, Info } from 'lucide-react'
import { api, type KasBundleStatus, type KasLoginSourceAccount, type KasLoginSources } from '../../api/client'
import { isPermissionRefusal } from '../../api/apiError'
import { ACP_BACKEND_KAS, KAS_API_KEY_SETTING, type AcpBackendConfig } from '../../api/acpBackend'
import { accountProviderLabel } from '../../components/kasProviderLabel'
import { KIRO_ACCOUNT_EMAIL_HIDDEN_KEY } from '../../components/KiroAccountModal'
import { usePersistedBool } from '../../hooks/usePersistedBool'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { clearCachedModels } from '../../providers/adapters/acp'
import ErrorNotice from '../../components/ErrorNotice'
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

/** Remove the sign-in stored in this app (the card's Sign out). */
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

/**
 * What the card has to say about kiro-cli's sign-in, or `null` for nothing. It
 * speaks only while sessions run on that sign-in: with one stored here in use,
 * a kiro-cli sign-in on the same computer is not this card's to mention.
 */
export function sourcesNotice(sources: KasLoginSources | undefined): SourcesNotice | null {
  if (!sources) return null
  // The Kiro CLI harness runs only on kiro-cli's sign-in: only whether kiro-cli
  // is signed in matters. An unreadable kiro-cli store says so through its own error.
  if (sources.kiro_cli_harness) {
    if (sources.active === 'kiro_cli') return 'kiro_cli_harness'
    if (sources.active === 'none') return 'kiro_cli_harness_signed_out'
    return null
  }
  return sources.active === 'kiro_cli' ? 'using_kiro_cli' : null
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
 * a quiet line beside the account notice rather than an alarm.
 */
function AccountNameError({ sources }: { sources: KasLoginSources }) {
  const title = i18nT('pages.developer.kiroSignInCard.could_not_read_account_name')
  const message = sources.name_unreadable
    ? i18nT('pages.developer.kiroSignInCard.account_name_unreadable_detail')
    : null
  return (
    // No hand-off: the sign-in chooser beside it holds the Company SSO form's unsaved portal URL and region.
    <ErrorNotice className="mt-3" variant="inline" messagePlacement="below" title={title} message={message} testId="kiro-sign-in-account-name-error" />
  )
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
 * Says which account sessions run as while they run on kiro-cli's sign-in:
 * - nothing stored here: sessions use the kiro-cli sign-in, named, and whether
 *   signing in here also moves new chats to the built-in engine (a Shared Crew
 *   teammate, who cannot sign the Crew in, reads only the account);
 * - the Kiro CLI harness: the agents run as the kiro-cli account whatever is
 *   stored here; with kiro-cli signed out, a teammate's line stops at why the
 *   agents can't start.
 */
export function KiroSignInSourcesNotice({
  sources,
  hideTitle = false,
}: {
  sources: KasLoginSources | undefined
  /** `using_kiro_cli` only: the page header already reads as this notice's title. */
  hideTitle?: boolean
}) {
  const kind = sourcesNotice(sources)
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
          <AccountNameError sources={sources} />
        </div>
      </div>
    )
  }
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
        {signedOut ? null : <AccountNameError sources={sources} />}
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
