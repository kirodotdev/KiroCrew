/**
 * First-run readiness: the kiro-cli prerequisite probe and its repairs, the
 * KAS in-product Kiro sign-in, and the agent import from other tools.
 */

import type { ClientTransport } from './transport'
import { setupRead } from '../setupRead'

export interface KiroPrerequisiteStatus {
  platform: string
  installed: boolean
  authenticated: boolean
  ready: boolean
  initial_setup_complete: boolean
  repair_required: boolean
  docs_url: string
  /**
   * The command the USER runs to sign in (`kiro-cli login`). Supplied by the
   * gateway and rendered verbatim in a `<code>` — never a catalog value, because
   * a translated command cannot be typed.
   */
  login_command: string
  sso_login_command: string
  /**
   * True when the resolved CLI is the copy built into the desktop app. The gate
   * then explains why `login_command` is an absolute path into the app's own
   * resources rather than the bare name the user's shell would resolve.
   */
  bundled_cli: boolean
  setup_allowed: boolean
  /**
   * LTS build only: the gateway's login gate is closed, so it refuses
   * every API except sign-in. Absent on an oss build. While true the gate shows
   * the Kiro sign-in screen whatever else the status or another harness says.
   */
  lts_login_required?: boolean
  /**
   * Set with `lts_login_required`: the exact command that signs this
   * LTS gateway in again (Crew's own vault sign-in). The sign-in screen and
   * the relock notice show it instead of any kiro-cli login command.
   */
  lts_sign_in_command?: string
  /** True when the command ends at `--start-url`: the gateway has no start URL to fill in. */
  lts_sign_in_needs_start_url?: boolean
  /**
   * LTS build with nobody signed in: the gateway is a sign-in-only app
   * that serves Crew's own sign-in and nothing else until a sign-in lands.
   */
  lts_sign_in_only?: boolean
  /**
   * Sent by an LTS build, and by any build where nothing runs kiro-cli: the
   * configured harness is KAS on Crew's own engine (the bundle route), which
   * needs no kiro-cli. The setup screen then names why KAS cannot start
   * (sandbox, agent specs, engine) and never offers Kiro CLI.
   */
  kas_bundle_route?: boolean
  /** LTS build only, always false: no screen offers Kiro CLI or its sign-in. */
  kiro_cli_offered?: boolean
  /**
   * Any build: no harness this installation runs spawns kiro-cli, first run
   * included, so no screen offers Kiro CLI, its update or its probe failure.
   */
  kiro_cli_unused?: boolean
  /**
   * A deployment policy denies every agent harness here: the listed floor is a
   * placeholder whose spawn refuses, so no setup screen may show success.
   */
  policy_denies_every_harness?: boolean
  /** The spawn's own refusal sentence, set with `policy_denies_every_harness`; shown verbatim. */
  policy_refusal?: string
  /**
   * LTS build only: the status could not be read at all (the handler's
   * fallback), so its sandbox and spec facts are unknown.
   */
  status_check_failed?: boolean
  /**
   * Set with `lts_sign_in_only` when the stored sign-in has lapsed: it is still
   * stored, so the sign-in status reads as signed in and the form must open over it.
   */
  lts_sign_in_lapsed?: boolean
  /** Set with `lts_sign_in_only` once a sign-in landed: start Kiro Crew again. */
  lts_signed_in_restart?: boolean
  /** Set with `lts_signed_in_restart`: the command that starts Kiro Crew again. */
  lts_start_command?: string
  /**
   * Set with `lts_signed_in_restart` instead of `lts_start_command` in the
   * desktop app, which starts Kiro Crew again itself.
   */
  lts_restarting?: boolean
  /**
   * True when the CLI binary is present and executable but could not be
   * VERIFIED because this host cannot build a sandbox (verification runs the
   * binary inside it). A categorically different condition from a missing
   * binary — a failed sandbox build carries no information about whether the
   * CLI is installed.
   */
  sandbox_unavailable: boolean
  /** Crew OS sandbox capability; absent on older gateways, so bypass requires true. */
  sandbox_backend_available?: boolean
  /**
   * Whether this host permits execution with NO OS sandbox backend — the
   * platform default (native Windows) or an operator opt-in. A non-enforced
   * harness (not in `sandbox_blocked_backends`) needs no Crew OS mask, so it can
   * start and finish setup on such a host even when `sandbox_backend_available`
   * is false. Absent on older gateways; a consumer must FAIL CLOSED on the
   * absence (undefined ⇒ not permitted), never treat it as true.
   */
  unsandboxed_exec_permitted?: boolean
  /**
   * The setup page may name `agent.sandbox_allow_unsandboxed_exec`: the deployment
   * names its workload identity (`KIROCREW_WORKLOAD_IDENTITY`), as a team Crew pod
   * does, and no governance floor requires a sandbox. Owner only; false for anyone
   * else and absent on older gateways.
   */
  container_boundary_hint?: boolean
  /** Runtime-enforced harness ids whose credential mask cannot apply at the effective tier. */
  sandbox_blocked_backends?: string[]
  /** Machine-readable: 'transient' | 'foreign_sandbox' | 'no_backend' | ''. */
  sandbox_failure_kind: string
  /** Technical probe reason, e.g. 'unshare(CLONE_NEWNS) failed with errno 1 (EPERM)'. */
  sandbox_detail: string
  /**
   * Machine-readable host mechanism behind a Linux user-namespace denial:
   * 'apparmor_userns' | 'container_apparmor_userns' | 'max_user_namespaces' | 'userns_cap_zero' | 'no_user_ns' | 'wsl_no_user_ns' |
   * 'userns_denied' | ''. 'userns_cap_zero' is the cap read as 0 (user namespaces
   * disabled), on either failure kind.
   * Selects which concrete remedy the gate renders — the errno alone leaves the
   * user with nothing to act on.
   */
  sandbox_remedy: string
  /** `wsl_no_user_ns` only: this WSL distribution's name, to fill in `wsl --set-version`. */
  wsl_distro_name?: string
  /** AppImage launch only, by the bundled CLI's path: the `apparmor_userns` fix, else `doctor`. */
  sandbox_fix_command?: string
  /**
   * Kiro Crew's own agent spec files missing from the kiro-cli agents directory.
   * Non-empty means kiro-cli will answer every session/set_mode with
   * "Mode '<name>' not found", so `ready` is forced false and `repair_required`
   * true — a viable binary and a good `whoami` are NOT sufficient on their own.
   */
  missing_agent_specs: string[]
  /**
   * Why the last version probe did not verify the CLI when neither typed
   * condition above (sandbox refusal, timeout) explains it — the probe's own
   * failure text, or the tail of its output on a non-zero exit. Empty when the
   * probe passed, never ran, or a typed field already carries the cause. Shown
   * verbatim, untranslated, in the retry screen so it names WHY instead of just
   * that the check failed.
   */
  probe_error?: string
  /**
   * True when the gateway is a Linux host without `unzip`, which the one-line
   * Kiro CLI installer refuses to run without. Reported only while the CLI is
   * not installed; absent on older gateways.
   */
  unzip_missing?: boolean
  /** The failed probe's exit status; absent when it did not exit. */
  probe_status?: number | null
  /**
   * Failure text from the repair the Check again button attempts when specs are
   * missing. Empty when none was attempted or it succeeded. Shown verbatim and
   * untranslated: it names the failing install step.
   */
  agent_spec_repair_error: string
  /**
   * Kiro Crew's own specs that are PRESENT on disk but which the installed
   * kiro-cli refuses to load. Presence and acceptance are different questions: a
   * rejected spec is dropped from kiro-cli's agent table, so `--agent kirocrew`
   * resolves to the default agent with none of Kiro Crew's MCP servers — the
   * same total failure as an absent spec, which statting the file cannot detect.
   * Non-empty forces `ready` false and `repair_required` true.
   *
   * Optional because a gateway older than this field does not send it.
   */
  rejected_agent_specs?: string[]
  /**
   * kiro-cli's own reason for the first rejection above, sanitized. Shown
   * verbatim and untranslated: it names the file and the construct refused.
   */
  agent_spec_rejection_detail?: string
  /**
   * Whether the installed kiro-cli exposes the `acp` subcommand every Kiro Crew
   * session is launched through. False means the CLI runs and is signed in but
   * is too OLD to start a session, so `ready` is forced false. The remedy is an
   * update, not a reinstall. Optional because a gateway older than this field
   * does not send it — treat a missing value as `true` (supported).
   */
  acp_supported?: boolean
  /**
   * The command that updates the CLI in place (`kiro-cli update`). Unlike
   * `login_command`, Kiro Crew also runs this FOR the owner via the update-cli
   * POST — it is the CLI's own self-update. Rendered verbatim in a `<code>`.
   */
  update_command?: string
  /**
   * Failure text from an update-cli attempt. Empty when none was attempted or it
   * succeeded. Shown verbatim and untranslated: it names why the self-update did
   * not complete.
   */
  cli_update_error?: string
  /**
   * The owner-only shell prefixes a `kirocrew config set` command row pastes before
   * `config set`, resolved by the gateway that knows which launcher actually runs.
   * Optional: a gateway older than this field does not send it, and a non-owner
   * never receives it. Treat anything that is not a valid V1 payload as absent.
   */
  config_set_hints?: ConfigSetHintsV1
}

export type ConfigSetShellId = 'posix' | 'powershell' | 'cmd'

/**
 * Versioned launcher prefixes for `kirocrew config set`. Every command built from
 * them carries its value as ONE `--value-base64=<token>` argument, because a separate
 * empty argument does not survive Windows PowerShell 5.1 in front of a `.cmd` shim.
 */
export interface ConfigSetHintsV1 {
  version: 1
  encoding: 'utf-8-base64'
  shells: Array<{
    id: ConfigSetShellId
    prefix: string
  }>
}

/** `GET /api/kas-bundle`: Kiro Crew's own KAS engine (the `agent.kas_bundle` route). */
export interface KasBundleStatus {
  /** `agent.kas_bundle` as saved. */
  enabled: boolean
  /**
   * The Settings engine choice: the saved `agent.kas_bundle`, else what this build
   * prefers (a packaged build prefers the built-in engine). Optional: an older
   * gateway sends no such key.
   */
  engine_choice?: 'engine' | 'kiro_cli'
  /** Whether `agent.kas_bundle` is saved at all, so `engine_choice` is the user's. */
  choice_saved?: boolean
  /**
   * KAS runs only on Kiro Crew's own engine: the gateway ignores `agent.kas_bundle`,
   * so the card offers no switch to Kiro CLI. Optional: an older gateway sends none.
   */
  engine_only?: boolean
  /**
   * Whether the saved choice is not yet the engine that runs: the last KAS process
   * this gateway started took the other one, and keeps it until the gateway
   * restarts. False before the first one. Optional: an older gateway sends no such key.
   */
  restart_pending?: boolean
  /**
   * Owner only: kiro-cli is signed in here and Kiro Crew is not, so new chats stay on
   * kiro-cli until Kiro Crew is signed in once, then move to the built-in engine.
   */
  sign_in_moves_to_engine?: boolean
  /**
   * Owner only: this install used Kiro CLI before the upgrade and the owner has not
   * closed the one-time notice that Kiro Crew now runs its own engine. Optional: an
   * older gateway sends none.
   */
  kiro_cli_removed_notice?: boolean
  /** The engine version this Kiro Crew release pins. */
  pinned_version: string
  /** The version the harness runs: the pin, unless the gateway's environment overrides it. */
  runs_version: string
  /**
   * The installed engine at `runs_version`, or null when it is not installed.
   * `bundled` is true when it is the copy built into the desktop app rather than
   * one `kirocrew kas install` laid down under the data home.
   */
  installed: { version: string; node_version: string; bundled: boolean } | null
  /** True while an install started from this gateway is running. */
  installing: boolean
  /** Bytes fetched so far by the running install; `total` is 0 before the first byte. */
  progress: { done: number; total: number }
  /** The last install's failure, as the remedy text; '' when none. */
  error: string
  /**
   * Why this host cannot run the engine (its glibc, OS or architecture), as the
   * full sentence a refused install reports; '' when it can, or once installed.
   * Every install on such a host is refused, so no Install or Retry is offered.
   * Optional: an older gateway sends no such key.
   */
  host_unsupported?: string
  /**
   * The route the last KAS spawn in this gateway took, or null before the first.
   * `automatic` is true when Crew's own engine was chosen without `agent.kas_bundle`:
   * kiro-cli's relay cannot run here (`reason`: 'no_kiro_cli' | 'kiro_cli_signed_out'),
   * or the retired by-hand sharing preview picked it ('chat_runtime_sharing'). Optional:
   * an older gateway sends no such key.
   */
  route?: {
    route: 'bundle' | 'relay'
    automatic: boolean
    reason: string
    summary: string
  } | null
  /**
   * True when a new chat would fail for lack of Kiro Crew's own sign-in: KAS
   * is the main harness and its next spawn takes the bundle route with no
   * usable sign-in. The gateway decides; false for a non-owner, when unknown,
   * and from an older gateway that sends no such key.
   */
  chat_needs_sign_in?: boolean
  /**
   * A deployment policy denies every agent harness here, so no chat can start;
   * `policy_refusal` is the spawn's own sentence, shown verbatim.
   */
  policy_denies_every_harness?: boolean
  policy_refusal?: string
  /**
   * Owner only: the built-in engine's next spawn signs in with the `KIRO_API_KEY`
   * set on this host (`agent.kas_api_key_sign_in`), so a chat starts with no sign-in
   * stored here. A flag only: the key itself never leaves the gateway.
   */
  api_key_in_use?: boolean
  /**
   * Owner only: a `KIRO_API_KEY` is set on this host, but new chats run on the
   * built-in engine, which is started without it.
   */
  api_key_ignored?: boolean
  /** Owner only: where the effective key is set, independent of the engine route. */
  api_key_source?: 'env_file' | 'launch' | ''
  /** Owner only: `agent.kas_api_key_first`, the key comes before a stored sign-in. */
  api_key_first?: boolean
  /** Owner only: key priority can take effect; false under machine or workload sign-in. */
  api_key_can_take_priority?: boolean
}

export interface KasLoginStatus {
  authenticated: boolean
  /** Provider of the active sign-in as the token records it ('Google', 'Github', 'BuilderId', 'Enterprise'), '' when signed out. */
  provider: string | null
  /** Which vault slot the sign-in occupies ('social' | 'builder_id' | 'identity_center' | 'external_idp'); the value `kasLoginLogout` takes. '' when signed out. */
  identity: string | null
  /**
   * How a sign-in can return to this gateway. 'loopback' means the browser and
   * the gateway share a machine, so the OAuth callback lands directly on a
   * local port; 'device' means the gateway is remote and the user instead
   * approves a short code in their own browser (no callback required).
   */
  transport: 'loopback' | 'device'
  /** ISO-8601 UTC instant the stored access token stops working; null when signed out. */
  expires_at: string | null
  /** True when the access token is at or inside the engine's refresh margin. */
  expired: boolean
  /** True when a refresh token is stored to renew the access token with. */
  has_refresh_token: boolean
  /**
   * True when the issuer refused the last refresh: the sign-in looks renewable
   * but is not, and only signing in again fixes it. Cleared by any new
   * credential landing in the slot.
   */
  refresh_rejected: boolean
  /**
   * The spawn-time verdict: can this identity still answer an agent's
   * credential request without a sign-in? Same predicate `kirocrew doctor`
   * prints. Independent of `refresh_rejected` on purpose: a rejected refresh
   * is reported to the user, never used to hand the agent back to kiro-cli's
   * login behind their back.
   */
  usable: boolean
  /**
   * The AWS Region and 12-digit AWS account of the Kiro profile a company
   * sign-in (IAM Identity Center or External IdP) runs in, from its profile
   * ARN. null for any other sign-in, whose profile is Kiro's own, and when
   * signed out; absent on an older gateway.
   */
  profile?: { region: string; account: string } | null
  /**
   * True when `kasLoginBeginProfileChoice` would offer this sign-in its Kiro
   * profiles: an IAM Identity Center sign-in whose profile nothing pins. Absent
   * on an older gateway.
   */
  can_change_profile?: boolean
  /**
   * What the Company SSO form starts filled in with when this browser has
   * submitted none: the saved `agent.kas_sso_start_url` / `agent.kas_sso_region`,
   * else the edition's default. Both '' when nothing supplies one; absent on an
   * older gateway.
   */
  company_sign_in?: { start_url: string; region: string }
  /**
   * Company portal URLs whose sign-in turns the local agent off (an edition's own
   * sign-in, `crew_client` preview). Empty while the preview is off; absent on an
   * older gateway.
   */
  local_agent_off_start_urls?: string[]
  /**
   * True in an LTS build: only Company SSO can start, since a Builder ID or
   * social sign-in would close its gate. Absent on an older gateway.
   */
  organisation_only?: boolean
}

/** One stored sign-in as `/api/kas-login/sources` names it. No token, no ARN. */
export interface KasLoginSourceAccount {
  /** Whether a sign-in is stored; `null` when the store could not be read. */
  stored: boolean | null
  /** kiro-cli only: the kind of account, in `kiro-cli whoami`'s spelling ('BuilderId', 'IamIdentityCenter', 'SocialGoogle'). */
  account_type?: string
  /** kiro-cli only: host of the sign-in portal, for an organisation sign-in that recorded one. */
  portal_host?: string
  /** kiro-cli only, and only for the dashboard owner. */
  email?: string
}

/** Which stored Kiro sign-in sessions run as (`GET /api/kas-login/sources`). */
export interface KasLoginSources {
  /** The sign-in a new session uses: this app's own, kiro-cli's, none, or not known. */
  active: 'kiro_crew' | 'kiro_cli' | 'none' | 'unknown'
  kiro_crew: KasLoginSourceAccount
  kiro_cli: KasLoginSourceAccount
  /** kiro-cli's account name is still being read; ask again shortly. */
  name_pending: boolean
  /** The read of kiro-cli's account name failed: the name is unknown, the sign-in is not. */
  name_unreadable: boolean
  /**
   * The main harness is Kiro CLI (kiro-cli's own launch), which runs only on
   * kiro-cli's sign-in: this app's own is used by Kiro Agent alone. Absent from
   * a gateway that predates the field, which reads as false.
   */
  kiro_cli_harness?: boolean
  /**
   * A Kiro Agent session with no sign-in stored here would run on kiro-cli's.
   * Asked on every harness. Absent from a gateway that predates the field, which
   * reads as false.
   */
  relay_runs_on_kiro_cli?: boolean
}

export interface KasLoginDeviceSession {
  /** Handle for polling this sign-in attempt. */
  login_id: string
  /** The short code the user types into the verification page. */
  user_code: string
  /** The page (opened on ANY device) where the code is entered. */
  verification_uri_complete: string
  /** ISO-8601 UTC instant the code stops working. */
  expires_at: string
}

/** One Kiro profile a company sign-in offers on `choose_profile`. */
export interface KasLoginProfile {
  arn: string
  name: string
  region: string
}

/** The HTTP status and the error type of a profile lookup Kiro did not finish. */
export interface KasLoginRefusal {
  status: number
  type?: string
}

export interface KasLoginPollResult {
  status: 'pending' | 'authorized' | 'expired' | 'error' | 'choose_profile'
  /**
   * Machine-readable failure code — error responses carry one too. On an
   * `authorized` answer it can be `previous_identity_not_removed`: the new
   * credential landed but the slot named by `replaces` could not be deleted,
   * so the previous account still takes precedence until it is signed out.
   */
  code?: string
  error?: string
  /** On `profile_lookup_failed` and `profile_lookup_throttled`: what Kiro answered
   *  to the profile lookup. `type` is the error type's bare name, when the answer
   *  named one. Absent when the lookup got no answer to read them from. */
  refusal?: KasLoginRefusal
  /** On `authorized` after a begin with `replaces`: every other stored slot the
   *  switch removed so the new account is the one the store resolves to. */
  replaced?: string[]
  /** On `choose_profile`: the profiles of every Kiro region this company sign-in
   *  can use, and the one to preselect. The sign-in waits until a poll names one. */
  profiles?: KasLoginProfile[]
  selected?: string
  /** How many listed profiles were left out: this sign-in was made with a code they don't allow. */
  hidden_profiles?: number
  /** On a failed or expired browser sign-in: the person picked an AWS account on the
   *  Kiro page, so a code for the button they first pressed would not finish it. */
  aws_choice?: boolean
}

/** The stored company sign-in's profiles, offered again: `login_id` takes the pick or the cancel. */
export interface KasLoginProfileChoice {
  login_id: string
  profiles: KasLoginProfile[]
  selected: string
  /** The profile in use; '' when it is not one of `profiles`. */
  current: string
  /** How many listed profiles were left out: this sign-in was made with a code they don't allow. */
  hidden_profiles?: number
}

/**
 * A loopback (PKCE) sign-in the gateway is listening for on a local port. The
 * dashboard opens `auth_url` in the user's browser; the portal redirects back
 * to `http://localhost:<port>` on this machine, and the gateway finishes the
 * exchange itself — the user confirms nothing. Polled with the same login_id.
 * `reach_check` is what `reach_url` answers this page before `auth_url` is opened
 * (`utils/browserReach.ts`); an older gateway sends neither.
 */
export interface KasLoginLoopbackSession extends KasLoginDeviceSession {
  auth_url: string
  port: number
  reach_url?: string
  reach_check?: string
}

export interface AgentImportCategory {
  id: string
  label: string
  count: number
  description?: string
}

export interface AgentImportSource {
  id: string
  name: string
  detected: boolean
  detail?: string
  categories: AgentImportCategory[]
}

export interface AgentImportSkipped {
  source: string
  category: string
  reason: string
  count?: number
  /** A caught failure (a read, parse or open that raised), not a deliberate skip. */
  failed?: boolean
}

export interface AgentImportScanResponse {
  sources: AgentImportSource[]
  skipped?: AgentImportSkipped[]
  merge_only: true
}

export interface AgentImportSelection {
  id: string
  categories: string[]
}

/** Skip keeps Kiro Crew's item; rename installs alongside; overwrite replaces it
 *  after the backend writes a restore copy. Omitting the field means 'skip'. */
export type AgentImportConflictStrategy = 'skip' | 'rename' | 'overwrite'

export interface AgentImportApplyRequest {
  sources: AgentImportSelection[]
  conflict_strategy?: AgentImportConflictStrategy
}

export interface AgentImportSummary {
  imported: number
  deduplicated: number
  skipped: number
  conflicts: number
  /** How many of `conflicts` a retry with rename/overwrite could clear. */
  resolvable_conflicts: number
}

export interface AgentImportApplyResponse {
  ok: true
  conflict_strategy: AgentImportConflictStrategy
  summary: AgentImportSummary
  /** Skills that came over, and the ids of the sources that instructions came from. */
  came_over?: { skills: number; instructions: string[] }
  /** Present when MCP servers were imported; false when the agent spec was not rewritten. */
  agent_spec_rewritten?: boolean
}

export function createOnboardingEndpoints({ get, post, put, j, jNullable, jKasLoginRead }: ClientTransport) {
  const readiness = {
    // Background polls read the gateway's latched state (no kiro-cli subprocess).
    // `refresh` is the explicit user action (Refresh / Check again) that forces a
    // real host probe.
    /**
     * `refresh` picks the probe mode, and the two are deliberately different:
     * `'explicit'` is the human Check again and always probes the host, `'auto'` is
     * the blocking gate's poll and is coalesced server-side behind a short floor so
     * several open tabs cannot multiply the `kiro-cli` spawns. `false` reads the
     * gateway's latched state and spawns nothing.
     */
    kiroPrerequisite: (refresh: false | 'auto' | 'explicit' = false) => {
      // Built with URLSearchParams, as `artifacts` in `./artifacts` is: the mode
      // is its own wire value, so there is no query-string literal for the i18n
      // gate to mistake for user-visible copy.
      const params = new URLSearchParams()
      if (refresh) params.set('refresh', refresh)
      const s = params.toString()
      return setupRead(() => get(`/api/kiro-prerequisite${s ? `?${s}` : ''}`)).then(
        j,
      ) as Promise<KiroPrerequisiteStatus>
    },
    // A POST, not a flag on the status GET: the gateway's CSRF check and its SEL
    // audit are both method-scoped, so a spec rewrite reached from a GET would be
    // cross-site triggerable and would leave no audit record.
    repairKiroPrerequisiteSpecs: () =>
      post('/api/kiro-prerequisite/repair-specs').then(j) as Promise<KiroPrerequisiteStatus>,
    // A POST for the same CSRF/audit reasons as the spec repair above. Runs the
    // CLI's own in-place self-update on the gateway host and returns the
    // post-update snapshot; `cli_update_error` is empty on success.
    updateKiroPrerequisiteCli: () =>
      post('/api/kiro-prerequisite/update-cli').then(j) as Promise<KiroPrerequisiteStatus>,
    // KAS-mode in-product sign-in (no kiro-cli, no terminal). Status is a cheap
    // read; every step that changes sign-in state is a POST for the same
    // CSRF/audit reasons as the spec repair above. Error responses carry a
    // machine-readable `code` field alongside the human message.
    kasLoginStatus: () => setupRead(() => get('/api/kas-login')).then(jKasLoginRead) as Promise<KasLoginStatus>,
    // Read-only: which stored sign-in sessions run as, and what each account is called.
    kasLoginSources: () => get('/api/kas-login/sources').then(jKasLoginRead) as Promise<KasLoginSources>,
    // `replaces` names the vault slot (`KasLoginStatus.identity`) a signed-in
    // user is switching away from; the gateway removes it only once THIS login's
    // credential has landed, so a failed switch leaves the old account intact
    // and a successful one cannot leave it shadowing the new account (the store
    // resolves by slot priority, not recency).
    kasLoginBeginDevice: (
      provider: string,
      extra?: {
        start_url?: string
        external_idp_domain?: string
        external_idp_start_url?: string
        region?: string
        replaces?: string
      },
    ) =>
      post('/api/kas-login/device', { provider, ...(extra ?? {}) }).then(
        j,
      ) as Promise<KasLoginDeviceSession>,
    // `profile_arn` picks one of a `choose_profile` answer's profiles; a profile the
    // sign-in did not offer answers 400 `unknown_profile`.
    kasLoginPoll: (login_id: string, profile_arn?: string) =>
      post('/api/kas-login/poll', profile_arn ? { login_id, profile_arn } : { login_id }).then(
        j,
      ) as Promise<KasLoginPollResult>,
    // Lists the stored company sign-in's Kiro profiles again, with no new approval.
    // `kasLoginPoll(login_id, arn)` stores the pick and `kasLoginCancel` drops it.
    // A coded 409 says why there is nothing to choose (`no_kiro_profile`, ...).
    kasLoginBeginProfileChoice: () =>
      post('/api/kas-login/profiles').then(j) as Promise<KasLoginProfileChoice>,
    // Loopback begin answers 409 `loopback_unavailable` when this install shape
    // cannot receive the callback (or every allowlisted port is busy); the gate
    // treats that as "start the device flow instead", not as a failure. For
    // `external_idp` (the organization sign-in) that flow needs one of the
    // `external_idp_*` fields, so without it the form asks for it. The `external_idp_*`
    // fields and `region` are that sign-in's optional organization lookup hints.
    kasLoginBeginLoopback: (
      provider: string,
      extra?: {
        replaces?: string
        start_url?: string
        external_idp_domain?: string
        external_idp_start_url?: string
        region?: string
      },
    ) =>
      post('/api/kas-login/loopback', { provider, ...(extra ?? {}) }).then(
        j,
      ) as Promise<KasLoginLoopbackSession>,
    // Idempotent: releases a loopback listener's port early on every start-over path.
    kasLoginCancel: (login_id: string) =>
      post('/api/kas-login/cancel', { login_id }).then(j) as Promise<{ ok: boolean }>,
    // Signs out of Crew's Kiro identity: deletes the named slot
    // (`KasLoginStatus.identity`, the one the card shows) AND every other stored
    // slot, so no lower-priority account can quietly take over, then recycles
    // running agent processes. Answers `{ok}`; the card re-reads status
    // afterwards, which is the single authority on state.
    kasLoginLogout: (identity: string) =>
      post('/api/kas-login/logout', { identity }).then(j) as Promise<{ ok: boolean }>,
    // Kiro Crew's own KAS engine. The switch is the ordinary config PATCH of
    // `agent.kas_bundle`; these two only read and install the pinned engine. The
    // install answers 202 with the same status shape and runs in the background.
    // Save the KIRO_API_KEY the built-in engine signs in with (none: keep the one
    // set and change only `first`), or take it out. The key is sent, never read back.
    kasApiKeySave: (body: { key?: string; first?: boolean }) =>
      post('/api/kas-login/api-key', body).then(j) as Promise<{ ok: boolean }>,
    kasApiKeyRemove: () =>
      post('/api/kas-login/api-key/remove').then(j) as Promise<{ ok: boolean }>,
    kasBundleStatus: () => setupRead(() => get('/api/kas-bundle')).then(j) as Promise<KasBundleStatus>,
    kasBundleInstall: () => post('/api/kas-bundle/install').then(j) as Promise<KasBundleStatus>,
    kiroCliRemovedNoticeDismiss: () =>
      post('/api/kas-bundle/kiro-cli-notice/dismiss').then(j) as Promise<{ kiro_cli_removed_notice: boolean }>,
    onboardingImportScan: () =>
      get('/api/onboarding/import/scan').then(j) as Promise<AgentImportScanResponse>,
    onboardingImportApply: (body: AgentImportApplyRequest) =>
      post('/api/onboarding/import/apply', body).then(j) as Promise<AgentImportApplyResponse>,
    onboardingImportState: (body: { completed: true }) =>
      put('/api/onboarding/import/state', body).then(jNullable) as Promise<{ ok?: boolean } | null>,
  }

  return { readiness }
}
