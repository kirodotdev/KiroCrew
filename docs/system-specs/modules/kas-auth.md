# KAS-Mode Auth Module

> Status: implemented and wired to the KAS relay. The auth subsystem lives under
> `src/kiro_crew/auth/` with unit tests. Its runtime consumer is
> `src/kiro_crew/acp/kas_host_auth.py`: when the vault holds an identity, the KAS
> backend spawns the relay in `acp --agent-engine v3` mode with `--auth-method
> client`, so the engine's `_kiro/auth/getAccessToken` request reaches Kiro Crew, and
> `AcpRuntime` answers it from `KasAuthProvider.get_access_token_callback()`. The
> flag is passed unless the installed kiro-cli is known to be below
> `kiro_cli.KAS_AUTH_CLIENT_MIN_KIRO_CLI` (2.35.2), because from that release an
> omitted `--auth-method` means `cli` and kiro-cli would answer from its own store.
> A version known to be below the floor gets no flag, which those releases read as
> client-owned (measured on 2.21.0 and 2.35.1). When `--version` cannot be read the
> spawn passes the flag. A release that lacks the `client` value refuses it at
> argument parse, before `initialize`, so an unknown version or a floor set too low
> fails closed rather than falling back to kiro-cli's credential: a pre-2.35.2
> install whose version probe fails stops there instead of starting. That
> spawn enters through `kiro-cli-chat` when one sits beside the resolved `kiro-cli`
> (`kiro_cli.chat_sibling`, consulted by `acp/harness/kas.py` on the Crew-owned
> branch only, never for an explicit `KIROCREW_KIRO_BIN`, never on Windows whose one
> `kiro-cli.exe` is the chat-cli crate itself, never for a `kiro-cli` 3.0.0 or later,
> which is the chat binary itself, `kiro_cli.standalone_kiro_cli`): below 3.0.0 the POSIX `kiro-cli` is the q_cli launcher, and it checks its OWN
> sign-in before exec'ing `kiro-cli-chat` for `acp` regardless of `--auth-method`, so
> through it a Crew-owned spawn on a host where kiro-cli is signed out -- the host
> this mode exists for -- exits `You are not logged in` before the engine ever asks
> Crew (measured on kiro-cli 2.25.0; `kiro-cli-chat acp --agent-engine v3` starts KAS
> in `--auth=acp-callback` and the turn completes). With no identity stored the spawn
> keeps `--auth-method cli` through the launcher and kiro-cli owns login exactly as
> before, an API-key sign-in included: that cli-owned relay is handed `KIRO_API_KEY`
> like the kiro backend, while a Crew-owned relay has it stripped because the engine
> prefers an environment key over the callback (`KasHarness.apply_spawn_env`,
> `cli_owned_auth`). On the relay route kiro-cli remains the ACP service either way.
> On the bundle route (`agent.kas_bundle`, [acp-client.md](acp-client.md) § KAS bundle
> route) Crew spawns its own installed engine and is the auth owner: the callback
> reaches Crew, and there is no `--auth-method cli` to fall back to. The one
> exception is `agent.kas_api_key_sign_in` (default on, restarts the `kas_engines` part; a `false` a
> 0.17.0-rc.3 or older release wrote on its own is removed once on load as a superseded default,
> and the operator's own `false` turns it off): when
> it is on, KAS machine mode is off (`agent.kas_auth` `machine`
> under the `crew_client` preview wins: the engine reads its token file and the key
> is stripped), the vault holds no identity and `KIRO_API_KEY` is
> set in the gateway's environment or the data home's `.env`
> (`auth.bridge.api_key_sign_in_applies`), the bundle plan carries `host_auth=False`.
> The launch then hands the engine the key exactly as it hands a cli-owned relay,
> the engine signs in with it itself (it prefers an environment key over the
> callback), Crew answers no credential callback for that process, and the
> identity sweep counts the key (`receives_kiro_cli_api_key`), so a key change or a
> later Kiro sign-in retires the process. A stored sign-in still wins, even an
> expired one, unless `agent.kas_api_key_first` (default off, restarts `kas_engines`) puts
> the key before it (never on a workload-identity host); the stored sign-in is then
> kept and unused. With the setting off an ambient key keeps being stripped.
>
> **On by default, the key signs in.**
> `auth.bridge.api_key_sign_in_setting`, which every reader of the setting reaches
> through `api_key_sign_in_applies` and `api_key_waits_on_sign_out` (the spawn plan,
> `engine_sign_in` and so the Settings card, `kirocrew kas whoami`, `kirocrew doctor`,
> credit usage), answers the loaded value: unset is on, and a `false` saved in
> `config.json` or `config.local.json` is off (Stop using key and Remove key write it
> into a file stamped by this build, which the one-shot removal below never reads as
> earlier, so no ack is due: `superseded_defaults.ack_explicit_write`, `stamp_bounded`). Every release from
> v0.14.0 to v0.17.0-rc.3 wrote `false` on a whole-document save, so the
> `agent.kas_api_key_sign_in` row of `config/superseded_defaults.py` (`auto_adopt`)
> removes a stored `false` from `config.json` once, recorded in the adoption ledger,
> but only from a file whose `meta.lastTouchedVersion` names a 0.17.0-rc.3 or older build
> (`_written_before_key_controls`). A 0.18.0 nightly or insider build already had Stop
> using key, which wrote its `false` with no ack, so a file one last wrote keeps its
> `false`, even one an earlier pre-release wrote on its own: the two cannot be told
> apart, and off is the safe side (`kirocrew config set agent.kas_api_key_sign_in true`
> turns it on). A file with no stamp was written by hand or mounted, and keeps its
> `false` too; the stamp sits in `config.json`, which the agent sandbox seals, unlike
> the ack sidecar. A `false` set after that stays. A present non-bool reads `false`
> (`loader_pipeline`'s fail-closed agent switches), and an unreadable or degraded
> config answers off. A whole-config `save()` drops the undeclared key
> (`loader_document._RESOLVED_DEFAULT_AGENT_KEYS`), so the default is never written.
> Decision: `2026-12-20-a-kiro-api-key-signs-kiro-crew-in-on-every-install-unless-the-owner-turned-it-off.md` in `docs/decisions/`.
>
> While a
> stored sign-in keeps a set key out (`auth.bridge.api_key_waits_on_sign_out`), the
> bundle spawn records it on its route (`KasRoute.key_waits`), and a KAS sign-in
> message for that engine and `kirocrew doctor`'s `auth owner:` row end with the way
> out (`host_auth.kas_key_waits_note`): `kirocrew kas logout`, then `kirocrew restart`.
> Not inside a pod, where those commands would act on the host's Kiro Crew.
> When the key is off because the settings were not read whole, with nothing stored
> (`auth.bridge.api_key_off_for_unread_config`), the same messages name the settings
> file instead (`host_auth.kas_config_unread_note`), and the chat row keeps that text.
> The
> sentence follows the signed-out sentence, so the row stays a signed-out row; the
> dashboard draws that row as its sign-in strip, whose title is fixed, so there the
> sentence is read in the row's text (Slack, the CLI) and on the model-refused error. `kirocrew doctor` names the key as
> the auth owner then, and the turn-starting readiness gate
> (`kiro_readiness.kas_crew_signin_ready`) accepts it, from the setting for a cold
> start and from that process's own launch for a live session the turn keeps. With
> `agent.kas_api_key_first` on, the key wins over a stored sign-in only on the bundle route: a
> Crew-owned relay still signs in from the vault, so on a cold start the gate trusts the key only
> when that session's spawn takes the bundle (`kas_spawn_takes_bundle` on its own Bot pin), and
> otherwise refuses a destructive rerun when the stored sign-in has lapsed. The dashboard reads the
> same check: `kas_route.bundle_route_lacks_sign_in` answers no when the key signs in, so the chat's
> sign-in prompt and the Bots alert do not ask for a sign-in, and `GET /api/kas-bundle` carries
> `api_key_in_use`, and `api_key_ignored` for a key that is set and not handed to the engine (flags
> only, never the key), which Settings > Kiro account and the Agent Harness line print
> wherever a session runs on KAS (`kasInUse`), a Bot beside another main harness included:
> there the key counts as Kiro Crew's sign-in for the Credits card too. With the key put first
> and nothing stored, the sign-in choices are hidden under the key header only on a KAS main;
> beside a Bot they stay, as no key control shows there. The engine notice reads
> that status only on a KAS main, so elsewhere `useObservedEngineStatus` reads it itself.
> First-run setup reads `api_key_in_use` too: it offers Continue with Kiro, which saves the
> built-in harness and offers no sign-in, because a sign-in stored then would win over the key
> at the next spawn. The Docker entrypoint likewise prints no `kirocrew kas login` step while the
> key is in use. Neither changes which credential the engine prefers.
> Every reader that asks what signs the engine in, or whose model list this is, asks one function,
> `agent_sdk.engine_sign_in.engine_sign_in`: it answers machine mode, the workload identity, a
> stored sign-in, the key or nothing, in the spawn's order, with the account key the model catalog
> is kept under. A key's account key is a digest of the key under a salt made per process and kept
> in memory, so it is never the key and a changed key reads as another account. The model picker's
> gate and the catalog's key read it, so `GET /api/models` lists the models the key is served once
> a session has recorded them, and a retained engine is stamped with the key its own launch handed
> it (`KasHarness.spawn_api_key_identity`). The chat's prompt itself gains no line. Credit usage reads
> the key seat's balance with the key (`handlers/kiro_usage_api_key.py`, sent only to the
> control-plane hosts a sign-in token goes to) and keeps it under the same account key; when Kiro
> gives no reading for the key it reports `reason: api_key` (no balance), and the chat's `/usage`
> says the same. When every host asked refuses the key it reports `api_key_no_credits`, kept
> under that key's account key, and both name the key's account and say that credits aren't
> available for this key. A host that could not answer may know the key, so
> that one stays `api_key`. The key is never tried on a GovCloud host. The key is not a stored sign-in, so no Sign out turns it off: the Settings card has
> its own Remove key (below), and `kirocrew kas logout` prints the line to set
> `agent.kas_api_key_sign_in` to false and restart when
> the same check holds after its sign-out, as the CLI's own environment and the data home's `.env` show it. `kirocrew kas whoami` still reports no
> Kiro Crew sign-in and names the key. Only the engine gets the key: it starts with a `--require` preload
> (`acp/kas_key_preload.py`) that takes `KIRO_API_KEY` out of the environment of every process it
> starts, so the agent's commands, tools and MCP servers do not inherit it. They
> run as the same user as the engine, so a command that reads the engine's own process environment
> (`/proc/<engine pid>/environ`) can still read the key.
>
> **Settings > Kiro account saves the key** (decision 2026-12-17, "Settings saves a Kiro API key
> and removes it", in `docs/decisions/`). With Kiro
> Agent as the harness, the machine owner's card offers "Use a Kiro API key" under the sign-in
> buttons, and under a stored sign-in. Its form posts `POST /api/kas-login/api-key` `{key?, first?}`
> (`dashboard/handlers/kas_api_key.py`, `_require_machine_owner`): the key is written to the data
> home's `.env` (0600) through the channel savers' `.env` writer, after the config gets
> `agent.kas_api_key_sign_in`, plus `agent.kas_api_key_first` when
> *first* is supplied (the checkbox is ticked by default, and shows only while a sign-in is
> stored). Omitting *first* leaves the stored priority unchanged, including when the setting is
> absent; with no sign-in stored the key signs in regardless (`bridge.api_key_sign_in_applies`).
> The same write sets
> `agent.acp_backend` to `kas`, so a remapped Kiro CLI
> pick stays on Kiro Agent. A failed `.env` write puts back each of those fields that still holds
> what this save wrote. If a concurrent change leaves a different effective sign-in, the route
> recycles affected chats without cancelling children. The `.env` writer's refusal (a wide-encoded
> `.env`, an unusable staging directory) is answered as its own 409 with the fix.
> With no key, only the settings change, which needs a key already set.
> `POST /api/kas-login/api-key/remove` turns both key settings off. For an `.env` key it
> removes the saved value, refusing with `env_unreadable` before any write if the read is uncertain.
> For a launch-provided key it never writes `.env` or changes the launch environment,
> even when `.env` also holds a key. Docker's entrypoint records the names of credentials
> it copied from the launch environment in `_KIROCREW_LAUNCH_CRED_KEYS` (no values).
> Status, replacement refusal and removal share `_launch_owns_key`, which reads that marker
> as launch ownership even after the entrypoint unsets the key. The marker stays in the
> gateway environment across its in-place re-exec; a fresh container launch rebuilds it.
> It also adds each name to `.env-launch-keys` beside `.env` (`config/launch_cred_keys.py`),
> which outlives a recreate: a launch hand-over (`launch_api_key.saved_key`,
> `pod_key_seam.pod_key_to_send`) never sends such a line. A Settings save or removal
> (`_write_env_updates`) makes the line the owner's and drops its name.
> The card offers Stop using key only while
> `api_key_in_use` is true; it offers no Replace for a launch-provided key.
> Both routes hold `agents._get_config_lock()`, shared with the channel savers, across
> their reads, writes and config rollback. They reuse `handlers.messaging._write_env_or_roll_back`.
> A new key is refused (`key_from_environment`) before writing when the launch environment owns it.
> If `config.local.json` sets `kas_api_key_sign_in` or `kas_api_key_first`,
> either route refuses with 409 `local_override` before writing, even if the pinned value matches.
> Saving also refuses a pinned `acp_backend`, which removal leaves alone.
> The check uses the loader's overlay reader; a hand edit during a request is not locked out.
> Before any write, saving checks for an installed bundle or the existing
> `backend_install._engine_installable_here` verdict under the same config lock.
> With neither, it returns 409 `host_unsupported`, leaving `.env` and config unchanged;
> the install check includes the pinned engine and Node build lists, not just the OS name.
> Save sweeps only when the effective sign-in kind or identity changes. Remove also
> sweeps whenever it deletes a saved key, even if a stored sign-in stays selected: a
> previous switch to sign-in may have left children running on that key.
> Save passes the live identity fingerprint and `spare_children=True` to the existing sweep,
> so running children can finish; a kind switch marks holders for retirement at their next turn
> even if the fingerprint is unchanged, without cancelling children. It also closes each Kiro
> chat's process to new chats joining it and takes Crew's shared background process and every
> Kiro-backed sub-agent process out of the slot new work claims. Each of those two kinds ends once
> idle, or at the background drain's existing time and count limits; a chat's process ends with its
> last chat, as before.
> A marked chat is not borrowed for Kiro memory reads and does not host a new sub-agent in its
> own process. The turn-starting readiness gate judges it as the cold start its next turn is, not
> by the sign-in its old process was launched with. Remove keeps the default cancellation path.
> A change to one of the engine's own settings (`agent.kas_api_key_sign_in`,
> `agent.kas_api_key_first`, `agent.kas_auth` and the other fields of the `kas_engines`
> part, [config.md](config.md) § A field that restarts one part alone) runs the same
> marking sweep from the live watcher, with `settle_flagged` so a marked chat waiting for
> its next turn does not keep it open.
> The key is sent once and never returned, logged or audited, including any part of it.
> `GET /api/kas-bundle` adds, for the machine owner only, `api_key_first`,
> `api_key_can_take_priority`, and `api_key_source`: `env_file`, `launch`, or an empty
> string. `key_status()` derives `api_key_can_take_priority` from `engine_sign_in()`:
> machine and workload sign-in make it false, and a failed status read leaves it false.
> When false, or with no sign-in stored, the card hides the form's priority checkbox and
> the form omits *first* from its save request; when false it also hides Use this key,
> and keeps Replace and Remove for a saved key. Stop using key's confirm names the way
> back: Use a Kiro API key turns the key on again.
> A missing field from an older gateway keeps the
> controls available. A launch key wins over a saved one, independent
> of the engine route. One key-control row uses that source: `env_file` offers Replace and
> Remove, and `launch` offers Stop using key only when the built-in engine uses it.
> Signed out with an unused `env_file` key, one line above that row says a key is saved
> here and not in use, and shows no part of the key.
> An unused launch key has no remove control and can open the form only while
> `api_key_can_take_priority` is not false; a false status also hides an already-open
> launch-key form and its submit. The form has no password field or saved-key hint
> for that source. Its Use this key action saves only
> settings (no *key* in the request), including priority when available.
> With the key first over a stored sign-in,
> a line says the sign-in is kept, with Use my sign-in instead (`first: false`) only while
> `signInLapsed` is false. A lapsed stored sign-in shows its existing Sign in again action
> instead, opening the shared renewal dialog without changing key priority. Its summary
> says chats still use the API key and asks for sign-in to use the Kiro account.
> A teammate sees the key
> header and none of the controls; `agent.kas_api_key_first` is read-only in the generic config PATCH
> (`config_all_settings.READONLY_REASONS`), so only the form's owner route writes it.
> A remote Crew's pane may neither save nor remove a key: `instance_pane_route_class`
> denies save explicitly and removal through `_DENY_OWNER_WRITE`. `isRelayedPane()`
> hides the key choice and form and the whole key-control row (Replace key, Use this
> key, Use my sign-in instead, Remove key, and Stop using key). Key status stays visible.
>
> **Choosing KAS means Kiro Crew's own engine and sign-in** (decision
> [2026-12-17](../../decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md), which
> supersedes the 2026-10-30 entry). Every KAS spawn takes the bundle route
> (`acp/kas_route.py`), never kiro-cli's relay, and the gateway installs the pinned
> engine when it is missing. So the vault sign-in always takes effect on the next
> spawn, and a host signed in only to kiro-cli signs in to Kiro Crew once. The signed-out
> sign-in prompts (the chat's sign-in rows and strip) name no route (decision
> [2026-11-18](../../decisions/2026-11-18-signed-out-sign-in-prompts-do-not-name-the-engine-route.md), which replaces the
> 2026-10-30 prompt clause): on kiro-cli's relay they show kiro-cli's commands and,
> after "or", Kiro Crew's sign-in; on the bundle, the Sign in button. The route stays
> in Settings, `kirocrew doctor` and the log. The message text itself: the declaration's
> `sign_in_remedy` and `signed_out_message` name that card alone, led by a route
> once a spawn ran (`host_auth._with_kas_route`). A caller holding the failing
> runtime passes that runtime's own route (`AcpRuntime.kas_spawn_route`, which
> `KasHarness.spawn_route` records at each spawn), so a second chat spawning on
> another route cannot change what this one's prompt says; only a
> caller with no runtime in hand falls back to the last spawn in the process.
> The row reads the route back from that sentence (`host_auth.kas_sentence_route`),
> never from the last spawn: its kind (the kiro-cli sign-in row, with or without
> Crew's Sign in) and its `meta.notice` token `kas_signed_out` with the route it
> names in `notice_args.route` (both set when `host_auth.kas_signed_out_route`
> recognises it). Only a row whose text is no KAS signed-out sentence takes its
> kind from the last spawn. The dashboard draws the sentence in the user's language, led by the
> route in plain words; beside the card's sign-in button the copy points at that button.
> The sentence counts when it leads the row, alone or followed by more text after a
> space: the ACP error formatter appends its model-switch note and a request id. The
> translated copy leaves that tail out; the row's own text keeps it.
> Any other wording, the launcher form included, keeps its English. `kirocrew doctor`'s
> `kas auth:` row names the route ("KAS through kiro-cli's relay") and prints the
> Kiro sign-in when kiro-cli's own store is what answers. A terminal names the card
> second, since a host reached by ssh may have no browser: `kirocrew chat`'s error
> and that doctor row read `host_auth.KAS_TERMINAL_SIGN_IN` ("Sign in with
> `kirocrew kas login` (or in the dashboard: ...)") in place of the card
> (`host_auth.for_terminal`), and doctor's bundle-route remedy is built from that
> constant. The dashboard keeps the sentence it translates. A stored Kiro CLI pick
> (`agent.acp_backend == "kiro"`) is not moved: it keeps kiro-cli's sign-in.

## Why this exists

In the kiro-cli runtime, Kiro Crew holds no Kiro credentials of its own: every ACP
backend delegates auth to the `kiro-cli` process it spawns. In **KAS mode** kiro-cli
stays the ACP relay, but it does not own the credential: the engine asks the host
for a token with `_kiro/auth/getAccessToken`, and Kiro Crew answers it from
`acp/kas_host_auth.py`. So Kiro Crew performs the entire Kiro OIDC lifecycle itself:
interactive login, token refresh, secure storage, and identity classification.

## Scope

In scope: obtaining and maintaining a valid Kiro access token for the four identity
types Kiro supports, across the three Kiro Crew install shapes, and handing it to KAS.

Out of scope: the KAS runtime itself, model routing, governance evaluation (KAS owns
that, keyed off the `provider` field this module supplies).

## The KAS contract (what we must produce)

Confirmed against `@kiro/agent` source (`packages/kiro-agent/src/server/`). KAS
consumes a token through one of two injection points; both take the same logical
contract:

1. **Library injection (in-process KAS; unbuilt design).** Kiro Crew does not run KAS
   in-process today, so this point is not wired; it records the contract a future
   in-process host would meet. `KiroAgentOptions.authProvider`
   is a required constructor field of type `IAuthProvider`
   (`src/index.ts` exports `IAuthProvider`). Interface:

   ```ts
   interface IAuthProvider {
     getToken(): Promise<string>;                 // may trigger refresh
     getProfileArn(): Promise<string | undefined>;
     isAuthenticated(): boolean;
     readToken(): { authMethod?: string; provider?: string } | undefined; // no refresh
     region?: string;
   }
   ```

   Built-in providers also implement `RequestCredentialResolver.resolveRequestCredential():
   Promise<{accessToken, profileArn, provider}>` (an atomic snapshot used by the BFF
   header middleware `addKiroAuthHeaders`). Our implementation SHOULD implement it too,
   so the full request path is exercised.

2. **acp-callback (the shipped path).** KAS, behind the kiro-cli relay, calls back
   `_kiro/auth/getAccessToken` (empty request body).
   Response shape (`packages/acp-type-covenant/capabilities/auth/get-access-token.ts`):

   ```ts
   { accessToken: string;            // required
     expiresAt: string;              // required ISO-8601, MUST be > now + 3min
     profileArn?: string;            // SHOULD; missing -> region falls back us-east-1 + warn
     authMethod?: string;            // 'external_idp' -> TokenType header; else 'acp_callback'
     provider?: string; }            // governance classification (see below)
   ```

Required fields either way: **`accessToken`** + **`expiresAt` (delivered ≥ now+3min)**.

The vault's answer always carries `authMethod`. The engine keeps the last one it was
given when an answer has none, so after a switch away from a Work account during a turn
the new token would go out under the old token type. A sign-in with no token type sends
`acp_callback`, the value the engine itself uses when it was never given one; it adds no
header.

### Identity classification — the `provider` field

`provider` drives KAS governance (`governance-service.ts`) and the `X-Kiro-Idp`
header. Getting it wrong misroutes governance and can fail-closed. Mapping:

| Kiro Crew login | `provider` value | governance-enterprise? | notes |
|---|---|---|---|
| AWS Builder ID | `BuilderId` | no | MUST be set; empty → misclassified. `profileArn` is the fixed Builder ID ARN (below) |
| Social — Google | `Google` | no | |
| Social — GitHub | `Github` | no | |
| IAM Identity Center | `Enterprise` | **yes** | `profileArn` mandatory (region routing) |
| External IdP federation | `ExternalIdp` | **yes** | `authMethod: 'external_idp'`, needs `tokenEndpoint` for refresh |
| Amazon internal | `Internal` | no (but admin-billing) | an IAM Identity Center sign-in whose recorded start URL is exactly `AMZN_START_URL` |

`provider` for Amazon internal: the vault stores `Enterprise` for every IAM Identity
Center sign-in, and `auth/provider.kas_provider` gives the engine `Internal` when the
start URL the sign-in recorded equals `AMZN_START_URL` (`auth/login/endpoints.py`), on
every engine-facing read: `getAccessToken`, `readToken` and `resolveRequestCredential`.
kiro-cli's `builder_id_callback_token` sends the same value for that start URL. The
engine then makes no organization read for the sign-in, so neither a failed read nor
an organization's MCP registry turns Crew's own MCP servers off. Like the Builder ID
ARN it is applied when the reply is built, so a sign-in made before the change works
without signing in again. The match is equality with the canonical form the sign-in
stores (`auth/service._canonical_start_url`), stricter than kiro-cli's prefix match: a
start URL on any other host, or one stored without a start URL, stays `Enterprise`.

`profileArn`: mandatory for enterprise/IdC (feeds `X-Kiro-Profile-Arn`, and its 4th ARN
segment is the region source). Social device-flow uses a shared default profile ARN,
returned by the poll. The engine accepting a reply without one does NOT make it
optional: the Kiro runtime refuses every request that names no profile with HTTP 400
`ValidationException` "profileArn is required for this request" (model list, chat,
remote tools). Builder ID has no profile of its own (`ListAvailableProfiles`
answers it `AccessDeniedException`), so the vault stores none for it, and
`auth/provider.kas_profile_arn` gives the engine kiro-cli's fixed Builder ID ARN
(`BUILDER_ID_PROFILE_ARN`, the value kiro-cli's `builder_id_callback_token` sends) on
every engine-facing read: `getAccessToken`, `getProfileArn` and
`resolveRequestCredential`. It is applied when the reply is built, not stored at
sign-in, so a Builder ID sign-in made before the change works without signing in
again. Every other identity sends the ARN its sign-in stored.

### Workload identity in place of a sign-in

A team Crew deployed as a workload (an EKS pod with workload identity) signs in
with its own JWT-SVID, with no person sign-in, kiro-cli login or crew API key.
`KIROCREW_WORKLOAD_IDENTITY=spiffe` turns it on. A sidecar such as `spiffe-helper`
fetches the JWT-SVID for the Kiro audience from the SPIFFE Workload API, writes it
to `KIROCREW_WORKLOAD_IDENTITY_SVID_FILE` and keeps it fresh; Crew reads that file
for each use and speaks no Workload API itself. `..._AUDIENCE` (the Kiro runtime
URL) and `..._PROFILE_ARN` are required (`kiro_crew/workload_identity.py`); a
missing audience is named. Crew does not derive the audience, since the profile
ARN names no stage and the sidecar needs the same value; the Helm chart derives it
for both (`deploy/helm/kiro-crew/README.md`, "Kiro stage and Region"). The
file is opened non-blocking and must be a regular file (a symlink is followed, as a
mounted secret is one), and the claims are checked (`sub` is `spiffe://`, `aud`
names the audience, `exp` a finite time before the year 10000 with at least 3
minutes left); the signature is the relying party's to check. While the switch is
set, even to a bad value:

- `answer_get_access_token` answers `{accessToken, expiresAt, profileArn,
  provider: "Enterprise"}` from the file, with no `authMethod`, so the engine
  sends no `TokenType` header. A file that cannot be used answers `workload
  identity unavailable`; the local log names the cause, never the token.
- `auth/bridge.vault_holds_identity` answers `True` without reading the vault, so
  every KAS spawn is Crew-owned and never falls back to kiro-cli's account, and
  the KAS route (`acp/kas_route.py`) counts the workload as Crew's usable sign-in.
- Nothing reads, renews or writes the person vault: `sign_in_refused` answers
  False, the gateway's sign-in refresher does not run, the turn gate
  (`kiro_readiness.kas_crew_signin_ready`) asks whether the file holds a usable
  JWT-SVID for a turn on KAS (on any route, live or cold; a turn on another
  harness keeps the kiro-cli gate), the kiro-cli readiness probe stays kiro-cli's
  own answer, because a kiro-cli turn cannot use the JWT-SVID, while
  `GET /api/kiro-prerequisite` answers `ready` when a new turn would start on KAS
  with a usable JWT-SVID (`kiro_readiness.workload_turns_ready`), so the people a
  relay brings in to a fresh pod reach the chat instead of the owner-setup screen, the
  model catalog is keyed by the profile ARN, the usage refresh
  (`dashboard/handlers/sessions._refresh_from_vault`) publishes no reading and
  no sign-in prompt before any vault read, and `fetch_local_identity` answers
  `None` (unknown), so the Remote Crew launch form asks for a target.
- `GET /api/models` serves the engine's recorded list
  (`models_kas_bundle.api_models_kas_workload`), never kiro-cli's
  `--list-models`, which needs kiro-cli's own sign-in. It starts no probe, so a
  cold answer is marked `"cold": true` and the page reads again (see
  common/model-selection.md).
- The relay lease reads `tunnel.relay_lease_credential` as a JWT-SVID only when
  it names the file `KIROCREW_WORKLOAD_IDENTITY_SVID_FILE` names
  (`RelaySettings.uses_workload_identity`); any other file and a `secret://`
  reference stay a crew key. It reads the SVID with the same checks
  (`workload_identity.lease_bearer`), so a token the engine would refuse is never
  sent. The call carries it as its bearer with no `TokenType`, whatever
  `tunnel.relay_lease_token_type` says (a copied team config is logged and
  ignored), and no `profileArn`. A refused sign-in (HTTP 401, after
  one re-read) or a `ValidationException` waits 15 minutes and tries again
  instead of stopping, since a stage that does not admit the JWT-SVID yet refuses
  it that way. An empty credential is refused by name, never the sign-in lease.
  With no `tunnel.relay_lease_url`, a JWT-SVID lease goes to the built-in lease
  service of `tunnel.relay_lease_region`, else us-east-1, as a crew key does; the
  profile ARN does not pick the Region.

Known limit: where the agent runs unsandboxed (a Restricted pod has no user
namespaces), the agent can read the JWT-SVID file, as it can any file the
gateway reads there.

## Login flows (four identities × two transports)

The wire contract below is reverse-engineered from kiro-cli source
(`crates/chat-cli/src/auth/{portal.rs, social.rs, builder_id.rs, external_idp.rs,
oauth_callback.rs, pkce.rs, consts.rs}`) and **validated end-to-end for social device
flow** (a real Google token was obtained with a stdlib-only client, no kiro-cli — see
PoC note below).

### Transport selection (per install shape)

The single most important design rule: **detect the install shape and pick the
transport that can receive the result.** kiro-cli already does this with `is_remote()`.

| Install shape | Browser vs gateway | Transport | Rationale |
|---|---|---|---|
| Desktop app / native local | same machine | **loopback callback** | browser hits `localhost:<port>`, gateway is listening there |
| Local container (Docker) | browser on host, gateway in container | **loopback callback**, requires `-p 127.0.0.1:<port>:<port>` mapping | callback must be port-mapped into the container |
| Remote host (VPS / cloud / remote desk) | browser on laptop, gateway remote | **device code** | remote `localhost` ≠ laptop `localhost`; device flow needs no callback port |

`detect_shape` reads a shell as remote when it was reached over SSH (`SSH_CONNECTION` /
`SSH_CLIENT`) or AWS Session Manager, which sets neither and is found from the process
ancestry (`dashboard.urls.is_remote_session`); `KIRO_AUTH_INSTALL_SHAPE` overrides it. The
ancestry read runs off the event loop (`KasLoginService.status`, `begin_loopback`).

**The browser is asked too.** A service on a remote host has none of those signs, and an
`ssh -L` forward puts its dashboard on `localhost`, so both the shape and the page's own
address say "same machine" there. So `POST /api/kas-login/loopback` also answers
`reach_check`, a random value made for that one question, and before it opens the
sign-in page the dashboard GETs the begin's `reach_url`, `/reach-check` at the very host
and port the sign-in returns to (`localhost` and `127.0.0.1` can lead to different places)
(`website/src/utils/browserReach.ts`). The listener answers the value once, and only to
the `Origin` the begin request came from (`auth/login/reach.py`); any other caller gets
"Not found.". The value is no credential, and shares nothing with the sign-in's `state`,
PKCE pair or code. On a wrong or missing answer no tab opens and the listener is
released: the sign-in takes the device code, with no "couldn't come back" line, including
Work accounts when the organization's identity provider supports sign-in with a code.
A begin with neither field (an older gateway) asks nothing, and the tab opens unchecked.

Fallback rule: if the loopback bind fails or the shape is remote/headless, use device
code. Device code works everywhere, so it is the safe default when detection is
uncertain.

### Poll failure classification

A poll is the longest-lived request in a login: one every few seconds for as long as
the user takes to approve in their browser. The dashboard treats the poll route's 502
as terminal: it stops polling and offers Start over, so a poll must report a failed
login only when the login has actually failed.

The transport budget below is shared by both device flavors; the two rows marked
by-flavor are not.

| What the poll sees | Answer | Why |
|---|---|---|
| `authorization_pending` / `slow_down` | `pending` | the user has not finished yet |
| a body that cannot be read at all (unreadable, undecodable, mislabelled charset) | `pending`, no budget charged | the issuer answered; the flow's own expiry bounds retries |
| no answer at all (dropped connection, DNS blip, connect timeout), up to `MAX_POLL_TRANSPORT_FAILURES` in a row | `pending` | says nothing about the login — the device authorization is still valid at the issuer |
| no answer at all, past that budget | raise → coded 502 | a sustained outage is real and is reported as such |
| `expired_token` | `expired` | terminal |
| a refusal that names the organization's own rule (below) | `error`, code `organization_blocked` | terminal; an admin can fix it, a new sign-in can't |
| anything else | `error` | terminal |

An organization's own network or key rule can refuse Kiro. `auth/organization_block`
tells it by the typed `reason` beside the error code, in an SSO-OIDC or a profile list
answer, and never reads the message. A declined sign-in, an expired code and a revoked
grant name no such reason and keep their answers. The text shows
everywhere (`ORGANIZATION_BLOCKED_TEXT`): connect to the organization's network or VPN and
try again, else ask the admin.
Limit: a rule first met by a chat, with a token that needs no renewal, has no typed reason
here and keeps its own error.

Two rows differ **by flavor**, so read them per poll rather than as one rule:

| What the poll sees | Social device poll | SSO-OIDC token poll |
|---|---|---|
| HTTP 5xx whose body decodes but carries no recognized code (e.g. `{"__type":"InternalServerException"}`) | `pending` — any non-200 is a hiccup | `error`, terminal — an unrecognized `error` is a rejection (`BuilderIdAuthError`) |
| a 200 whose body is valid JSON but not an object | `pending` | `error`, terminal (`CreateToken returned a non-object body`) |

The budget is per pending login and counts **consecutive** failures that never reached
the issuer. A poll that got an answer clears it — including one whose answer could not
be read, because that answer still proves the service is up — so only a sustained
outage crosses it, and the count disappears with the login entry. The IdC profile-ARN
resolution that follows an approved token carries **no** budget — its device code is
already redeemed, so a later poll cannot re-obtain the token and `pending` would only
loop until expiry.

Every request on the shared auth session is bounded by an explicit `ClientTimeout`
(`total=30s`, `connect=10s`). aiohttp's own default is five minutes, which on a
black-holed route holds a poll far past its own cadence.

### Social (Google / GitHub)

Brokered entirely by Kiro's servers — there is **no independent OAuth client** we can
stand up, but there is also **no per-app secret to obtain**. The only client
identifier sent is the literal User-Agent `"Kiro-CLI"`. We replicate the flow by
driving Kiro's own portal/service exactly as the CLI does. This works only as long as
Kiro's server keeps accepting the `kirocli` portal contract and the allowlisted ports.

Endpoints (host: `https://prod.us-east-1.auth.desktop.kiro.dev`, portal:
`https://app.kiro.dev`; both overridable — `KIRO_AUTH_SERVICE_URL` for the service,
`KIRO_AUTH_PORTAL_URL` for the portal):

- **Loopback:** open
  `GET {portal}/signin?state=…&code_challenge=…&code_challenge_method=S256&redirect_uri=http://localhost:<port>&redirect_from=kirocli&state_ext=amp1&signin_methods=<google|github>`
  (`signin_methods` is the clicked button's provider, so the page offers only that one);
  listen on a **Cognito-allowlisted port** (see below); portal redirects to
  `/oauth/callback?login_option=<google|github>&code=…&state=…`, where `state` is the
  sent state, or `<sent state>.<base64url(device id)>` when the portal answers the
  `state_ext=amp1` opt-in with its analytics device ID. `portal.split_callback_state`
  splits at the last `.`; the part before it must equal the sent state exactly, as
  before, and a missing, empty or undecodable suffix is ignored. The decoded device ID
  is handed to the exchange in memory only (`callback["amplitude_device_id"]`), never
  logged or saved, and the callback listener writes no access log line. Then
  `POST {host}/oauth/token` with `{code, code_verifier, redirect_uri}` where
  `redirect_uri` MUST equal `http://localhost:<port>/oauth/callback?login_option=<p>`
  (path + login_option query, exactly as rebuilt in portal.rs). The tab's reply to a
  valid callback waits for that exchange (`wait_for_callback` runs it as its own task,
  so a tab closed early does not stop it): it says "Login complete" only once the
  exchange has succeeded, and a failed or timed-out exchange, or a sign-in cancelled
  mid-exchange, gets a fixed failure page sending the user back to the dashboard's
  code. A callback carrying
  `error` with this sign-in's `state` fails the sign-in at once, and the
  tab names the reason in fixed words for each RFC 6749 §4.1.2.1 code
  (`_PORTAL_ERROR_REASONS`); nothing the request carries, `error_description`
  included, reaches the page. Every page the tab can land on (signed in, failed,
  already finished, replaced, wrong address) is one titled HTML page, "Kiro Crew
  sign-in", whose line sends the user back to Kiro Crew (`_page`); a
  stray hit without this sign-in's `state` gets a plain-text "Not found.". A callback with no
  `state`, or another's, never ends or changes a sign-in: any page in the browser can send one.
- **Device code:** `POST {host}/oauth/device/authorization`
  `{clientId:"Kiro-CLI", loginProvider:"Google"|"Github"}` →
  `{deviceCode, userCode, verificationUri, verificationUriComplete,
  expiresInMilliseconds, intervalInMilliseconds}`; user approves
  `verificationUriComplete`; poll `POST {host}/oauth/device/poll`
  `{deviceCode, clientId:"Kiro-CLI"}` until `status:"authorized"`.

Response (camelCase): `{accessToken, refreshToken, expiresIn, profileArn}`. A non-empty
`profileArn` is mandatory. **Device poll may omit `expiresIn`**: the sign-in is saved with
3600s, then renewed once at once, and the renewal's `expiresIn` is the real lifetime
(`KasLoginService._learn_lifetime`). A failed renewal keeps the saved sign-in and leaves
no refresh-rejected marker and no hold, so the usual renewal asks the issuer.

**Allowlisted callback ports (do not change without auth-service coordination):**
`[3128, 4649, 6588, 8008, 9091, 49153, 50153, 51153, 52153, 53153]`.

### AWS Builder ID / IAM Identity Center — fully independent

Standard AWS SSO-OIDC. **No Kiro-controlled gate.** Runtime dynamic client
registration (`RegisterClient` with `clientType: "public"` and `clientName` = `OIDC_CLIENT_NAME`, `"Kiro Crew"`) →
returns `client_id` + `client_secret`; PKCE authorization-code on an arbitrary loopback
port (or device code via `StartDeviceAuthorization`); `CreateToken`. Endpoints:
`https://oidc.<region>.amazonaws.com` (Builder ID region `us-east-1`). Scopes:
`codewhisperer:completions|analysis|conversations`. Start URLs: Builder ID
`https://view.awsapps.com/start`; internal `https://amzn.awsapps.com/start`.

On a local install the dashboard signs in to **AWS Builder ID and Company SSO in the
browser** (`auth/login/oidc_browser.py`, `POST /api/kas-login/loopback` with `provider`
`builder_id`, or `idc` with `start_url` and an optional `region`):

```
RegisterClient: grantTypes authorization_code, refresh_token, device_code;
                redirectUris http://127.0.0.1/oauth/callback; issuerUrl <start URL>
-> https://oidc.<region>.amazonaws.com/authorize?response_type=code&client_id
        &redirect_uri=http://127.0.0.1:<port>/oauth/callback&scopes&state
        &code_challenge&code_challenge_method=S256
-> http://127.0.0.1:<port>/oauth/callback?code&state
-> CreateToken: grantType authorization_code, code, codeVerifier, redirectUri
```

`scopes` are joined with a space, written `%20`. A sign-out while AWS registers the client
answers 409 `signed_out_during_login`, and nothing else starts.

It goes straight to AWS, not through Kiro's page, and uses the same listener, ports and
state rules as Google and GitHub. Each browser sign-in registers its own client, before a
port is held; AWS not doing so answers 409 `loopback_unavailable`, and the device code
takes over, as for any other failure. The stored token is the device flow's, so it renews
the same way. No sign-in with a real account has been completed this way.

Company SSO adds:

- **A device code is asked for first, and thrown away.** AWS registers a client for some
  portals that do not exist, and then says so only on its own page. A refused start URL or
  Region, malformed ones included, answers the same 409; the device sign-in the page then
  begins, with the same start URL and Region, says what is wrong in the form. Any other
  failure of that question (a 429, a 5xx, a timeout, a dropped line) says nothing about
  the start URL: its status and error name are logged, and the page opens.
- **The Region is the device flow's**, for every AWS host of the sign-in, and the profiles
  are read from that Region's partition only.
- **Profiles are read in the listener task** (`auth/login/profile_listing.py`), so the tab
  says when one must be chosen, or when there is none. The poll then answers
  `choose_profile`, `no_kiro_profile`, `profile_lookup_failed` or
  `profile_lookup_throttled` as on the device flow. A lookup
  whose host never answers is `profile_lookup_failed` too. After a failed lookup the
  device code takes over, because Kiro may take the token a code gives; with no profile,
  none does. The organization's own rule (`organization_blocked`) is named too, whichever
  step meets it, and no code takes over: the registration and the device code answer a
  coded 400, the token and the profiles the poll.
- **With one profile the tab says the company account is confirmed**, not "Login
  complete", for Work account too: the poll saves it afterwards, unless a newer sign-in or
  a sign-out came first.
- **A start URL with a registered profile** (`idc_profile`) always takes a code. Its 409
  has `reason` `code_only`, so the code screen explains no switch.

A device sign-in reuses the registration its own slot's stored token carries, as kiro-cli
does, instead of calling `RegisterClient` again (`builder_id.stored_client`): only
one from the same region whose `client_secret_expires_at` is more than
`REUSE_MARGIN_SECS` (a week) away, because the new sign-in keeps that lapse and every
refresh after it is refused. A lapsed one, one in its last week, one from another
region, an entry stored before the expiry was kept, and an empty slot all register a
new client. So does any `StartDeviceAuthorization` error on the stored client other
than `StartUrlRejectedError`, so a registration AWS refuses never blocks a
sign-in. Sign-out deletes the token and its registration with it; slots never share
one. The registration's scopes are not recorded, so changing `OIDC_SCOPES` must also
stop this reuse.

An Identity Center start URL is canonicalized before `StartDeviceAuthorization`
(`auth/service._canonical_start_url`, through the cloud login target's
`normalize_start_url`, so the vault and a cloud target record the same string): a
missing `https://` is added and a `#/...` fragment is dropped, because SSO-OIDC
answers `Invalid start url provided` to `<org>.awsapps.com/start`. A missing path
becomes `/start` on an `<org>.awsapps.com` or `<org>.awsapps.cn` host only:
SSO-OIDC gives that same answer to `https://<org>.awsapps.com`, and also to an
instance-named portal (`https://ssoins-<id>.<region>.portal.amazonaws.com`,
`https://ssoins-<id>.portal.<region>.app.aws`) once `/start` is added, so those
hosts are sent with no path. With no Region typed, the sign-in uses the one the host
names: such a portal, or `start.<region>.us-gov-home.awsapps.com`.
`start.us-gov-home.awsapps.com` names none and starts in `us-gov-west-1`, and any
other host in `us-east-1`. The company SSO form's Region is a list that also takes a
typed name. While no Region is chosen it shows the one the host names
(`website/src/utils/portalRegion.ts`; `test/fixtures/sso_portal_regions.json` is run
against both), with a line saying it came from the URL, or, for
`start.us-gov-home.awsapps.com`, that it is a default and which one to try next. The shown Region
is not sent, so the gateway still picks it, and a chosen one is never replaced. A path the user typed is kept. A URL it cannot
canonicalize (`http://`, a port, shell characters, which include a query's `?`) is
refused with `invalid_start_url`
before AWS is called; the message says what is wrong in plain words ("That does not
look like a web address."), then shows the access portal URL's shape, and the
answer's `reason` names the broken rule (`characters`, `not_a_url`, `not_https`,
`credentials`, `port`, `hostname`), carried from `LoginTargetError.reason`.
A Region in an AWS partition Kiro does not run in (`kiro_cps_hosts.is_served`: China,
the ISO partitions, the European Sovereign Cloud) is refused with `region_not_served`
before AWS is called, for every sign-in that takes a Region. A China portal is refused
with `invalid_start_url`, `reason` `region_not_served`, whatever Region is typed. A
commercial Region without a Kiro control plane is not refused.
A `400 invalid_request` from `StartDeviceAuthorization` for a company start URL is
`StartUrlRejectedError` (HTTP 400, not the 502 of an auth-service failure): its
message says to use the access portal URL when AWS names the start URL
(`invalid_start_url`), and otherwise to check the start URL first and then the Region
field, since a portal that does not exist and a portal looked up in the wrong region
both answer a bare `Invalid request`; that answer names neither field, so it is
`start_url_or_region_rejected`; AWS's own refusal of the start URL answers
`invalid_start_url` with `reason` `aws_rejected`. The dashboard's company SSO form
reads the code, not the text: `invalid_region`, `region_not_served`, `invalid_start_url` and
`start_url_or_region_rejected` get a headline naming the Region, the start URL or
both, and those inputs are marked `aria-invalid` and described by the error; every
other begin error keeps the "Check your connection" headline. Under the headline the
form says the refusal in its own catalog sentence (plain words that call the field
"the URL", not the gateway's wording), in the user's language and without AWS's raw
answer; an `invalid_start_url` whose `reason` it has no sentence for shows the
gateway's text. The `error` text is unchanged, so
`kirocrew kas login` and the audit log still carry AWS's answer.

The company SSO form starts filled in from `GET /api/kas-login`'s `company_sign_in`
(`{start_url, region}`, both `""` when nothing supplies one;
`auth/company_sign_in.company_sign_in_default`): the saved `agent.kas_sso_start_url` /
`agent.kas_sso_region` pair first, then the edition's
`DashboardContributor.company_sign_in_defaults()` (the public default supplies none).
The pair travels together, and each value is checked the way a submitted one is, so
a URL sign-in would refuse fills nothing. The form stays editable. The browser
remembers a company sign-in's pair only once that sign-in's own poll answered
`authorized`, and that confirmed pair (URL and region both) comes first. A
remembered pair no sign-in confirmed (one the Remote Crew form wrote on launch)
fills the form only when the gateway supplies no default. A remembered pair AWS
refuses is forgotten: on `start_url_or_region_rejected` only when the refused
region matches too, on `invalid_start_url` / `aws_rejected` whatever the region
(`website/src/utils/companySignIn.ts`).

An approved IdC token carries no profile ARN, so `_poll_oidc` resolves it with the
control plane's `ListAvailableProfiles` (`auth/login/control_plane.py`). The Identity
Center region does not name the control plane that serves the profile (a `us-east-1`
instance can hold an `eu-central-1` profile), and one account can hold profiles on
two, so every company sign-in asks every host of its AWS partition, one after another,
the login region's own first: a token from an EU sign-in reaches the `us-east-1` host
too. The hosts are the ones kiro-cli's `cps_for_region` names, kept in one table both
sign-in and the usage pill read (`kiro_cps_hosts.py`, which imports nothing so the
dashboard can read it without loading `kiro_crew.auth`). The commercial partition is
`us-east-1`, `eu-central-1` and `eu-west-1` (served by the Frankfurt host); AWS GovCloud
(US) is `us-gov-west-1` and `us-gov-east-1`. A token never leaves its partition, as
kiro-cli's `token_stays_in_partition` holds: a GovCloud sign-in asks only the GovCloud
hosts, a commercial one never a GovCloud host, and a region with no host of its own
falls back to its partition's default (`us-east-1`, or `us-gov-west-1`), never to the
other partition. The relay lease Regions (`CONTROL_PLANE_REGIONS`,
`tunnel.relay_lease_region`) stay commercial, since the relay has no GovCloud host, and a
`KIRO_API_KEY` usage read, whose key names no partition, asks the commercial hosts only.
An operator-set `tunnel.relay_viewer_cps_url` is asked for profiles and Crews only
when its partition matches the sign-in's: GovCloud accepts only the fixed
GovCloud endpoints (ignoring one trailing slash); commercial sign-ins refuse any
host with a `us-gov-` label, and loopback counts as commercial. An explicit viewer
credential with a refused override stops without contacting any host. A personal Crew's GovCloud
sign-in cannot host because the relay has no GovCloud Region. Hosting holds without
sending a lease and checks for a later commercial sign-in. A kiro-cli or SSO cache
token whose store names its Region is offered to that partition's host or to none.
A token that nothing ties to a Region is not sent at all, whatever profile is expected.
The SQLite token and Region are read in one transaction, so a concurrent sign-in
cannot mix their snapshots.
When a token's own row or file names no Region, only data of the same sign-in supplies it:

| Token | Region from |
|---|---|
| kiro-cli organization (External IdP) | the profile ARN in the `state` row `api.codewhisperer.profile`, which kiro-cli saves at that sign-in and picks its own hosts from |
| kiro-cli SSO-OIDC | the `state` row `auth.idc.region`, else `us-east-1`: with neither it is a Builder ID token, which kiro-cli renews there |
| kiro-cli Google or GitHub | `us-east-1`, the service has no GovCloud side |
| SSO cache file | its `profileArn`, else `us-east-1` for a social sign-in |

An organization sign-in follows the Region the person typed, `us-east-1` when they typed none.
While the relay viewer is on, its own host is asked before a commercial sign-in's, and a listing
there with any profile is final. A listed profile whose ARN is in the other partition is dropped,
at every host, so a viewer that lists only such profiles counts as listing none. Each host's listing reads every page (`nextToken`,
at most `_MAX_PAGES`), and the result is every profile read, deduped by ARN in
first-seen order, so its first entry is the first profile of the first host that lists one.
A host that refuses, sends an unreadable answer or cannot be reached (refused, reset,
timed out, a TLS or name lookup failure) is logged (type only for a transport error) and
skipped, and the next host of the partition is asked, so one dead host never fails a
sign-in whose profile is on another. Once a profile has been read, at that host or an
earlier one, any failure only ends that host's listing and the profiles already read stay.
When no profile was read, the first failure decides the answer, the login region's own
host first (a viewer host that could not be reached comes last): a refusal ends the poll
as `error`, and a connection failure raises out of it as the `502`
`auth_service_unreachable`, dropping the login, since the code is spent and another poll
would only present it again. Nothing is stored, and a failed host is never read as
`no_kiro_profile`. A host that accepts the connection and never answers costs up to the
30 s total of `HTTP_TIMEOUT` (`auth/refresh.py`) before the next one is asked.

A page is rate-limited when its status line says 429, which is read before the body
(the body of a 429 is never read), or when its error body's `__type` is
`ThrottlingException`, whatever the status: the control plane has answered that type
with HTTP 400. No page is asked again. Whether a wait of seconds gets past the
service's limit is not known, and each further try is one more request to a service
that is already refusing.

`list_available_profiles` is the one place that names a failed listing rate-limited.
Once a page was refused as rate-limited and no profile was read, it raises
`ControlPlaneThrottled` whatever else failed, at a host asked before that page or
after it: another host's refusal, a malformed answer, a timeout or a connection
error, at a prod host or the relay viewer's. Of several rate-limited pages, the
first one's refusal is raised. The poll then ends as `error` with code
`profile_lookup_throttled` instead of `profile_lookup_failed`. The approved token
is dropped as on any failed lookup, so another try needs a new approval. The card
shows its own headline for this code, not "Sign-in failed". Both the card and
`kirocrew kas login` say that this sign-in did not finish. No header of the refusal is read.

A refused page's log line and exception text carry the HTTP status and the error
type, and never the body. The type is a bare name taken from `__type` by
`relay_client.lease.error_type`, which also reads the relay lease's refusals.

`ControlPlaneError` holds the same two as `status` and `kind`. An answer that came
as a 200 and could not be used as a listing (not JSON, not the listing's shape, a
page token that repeats, more than the page bound) carries the status alone; a
failure with no answer, such as a relay viewer host that timed out, carries
neither. The poll passes them on as `refusal`, on both lookup codes:

```json
{"status": "error", "code": "profile_lookup_failed", "refusal": {"status": 400, "type": "AccessDeniedException"}}
```

`type` is left out when the answer named none, and `refusal` when there was no
answer. Nothing else of Kiro's answer leaves the gateway: not the body, not a
header, not the token. The card picks its headline from the status: a 4xx is a
refusal, a 5xx an error of Kiro's own, a 2xx an answer that could not be read, and
the request limit keeps its own ("Kiro answered: too many requests"). The first
three share one sentence; the request limit says instead that nothing is wrong with
the account and to try again later, and its button reads Try again (it starts a new
sign-in, as Start over does). Under the sentence, inside the same notice, the card shows the status and the type as they came
(`HTTP 400 · AccessDeniedException`), which is the same in every language. The
poll answered, so no request failed: the notice's hand-off to the agent is given a
`system` report with the poll's code, the headline and that line.
`kirocrew kas login` prints one line with the
same two, on its rate-limited line too when `refusal` is there. A `profile_lookup_failed` with no `refusal`, or with a status outside
those three classes, keeps the "Sign-in failed" screen and the CLI's plain text.

One poll of an SSO-OIDC login runs at a time (`_PendingOidcLogin.polling`): while one
is between the token call and its answer, another poll of the same login answers
`pending` and calls nothing. The first may already have redeemed the device code and
be waiting on the lookup, and a second token call would present the spent code, be
refused, and drop the login under it. For the same reason a login with a poll in
flight is not dropped as expired, by a poll or by the sweep a new login runs
(`_poll_in_flight`): the code may have been redeemed just before it expired. A cancel
or a sign-out still wins.

With one profile the poll stores it and answers `authorized`. No listed profile
answers `no_kiro_profile`, which the card and `kirocrew kas login` word as "ask your
administrator": the organization assigns profiles. With several it stores
nothing yet: it holds the approved token on the pending login (out of its repr) and
answers `{"status": "choose_profile", "profiles": [{arn, name, region}],
"selected": <arn>}`, token-free. `selected` is the profile the slot's stored sign-in
carries when it is listed (an unreadable store reads as none), else the first. A poll
of a waiting login never polls the redeemed device code again: without `profile_arn`
it repeats the same answer; with a listed one it stores that profile through the same
`_persist_and_finish` as any poll, so a cancel, a sign-out in this process (404) or in
another (`signed_out_during_login`, 409) wins exactly as there. A sign-in that finished
during the wait, in any process, wins too: the poll that redeemed the code read the
vault's sign-in generation, and the pick compares it in the same locked compare as the
sign-out generation; a moved one stores and removes nothing and answers
`signed_in_during_login` (409). An ARN the login did not offer answers
`400 unknown_profile`, stores nothing and leaves the login waiting.
`profile_arn` on a login that is not waiting is ignored. The wait lasts
`PROFILE_CHOICE_WAIT` (10 minutes) from approval, never past the held token's
`expires_at`, and replaces the device code's deadline for that login, so the poll's
expiry check and the stale-login sweep in `_register_pending` read it: a login nobody
picks for is forgotten on its next poll or the next begin, with no timer. That poll
answers `expired` with `code` `profile_choice_expired`: the approval was in time, so the
dashboard offers to start over and no code takes over a browser sign-in. The dashboard
shows the profiles as a step of the sign-in (`components/KasProfileChoice.tsx`);
`kirocrew kas login` never prompts and polls once more with `selected`, then names the
profile it used. On an LTS build, picking a profile other than the one a running
gateway started with is an account change and gets the existing account-changed answer.

**Profiles whose organization turned off sign-in with a code.** A company sign-in made
with a code is kept off them (`auth/login/device_code_setting.py`). It is marked in
`KasToken.extra["signed_in_with_code"]`, which a renewal keeps. For a marked sign-in
`usable_profiles` asks each listed profile's own effective setting
(`device_code_sign_in.enabled`) at the control plane that listed it (the relay viewer's
own when that one answered, else the one of its Region), all at
once, no redirect followed, 10 s at most. When that setting is missing or cannot be
read, the list's own mark (`optInFeatures.deviceCodeSignIn`) decides, and a profile with
neither is allowed; the failure is logged by HTTP status or error type only. The check
runs before the only profile is taken, before a choice is offered, and on a profile
change. The profiles left out are counted as `hidden_profiles`, only when above zero,
on the `choose_profile` and profile-change answers, and none of them can be picked by
its ARN. When one remains, sign-in finishes without a choice and includes the count on
its `authorized` answer. The terminal says how many were hidden with its existing line.
The dashboard keeps the count of the last landed sign-in in one place in memory
(`lib/hiddenProfilesNotice.ts`) and says it in one dismissible app-level notice
(`HiddenProfilesNotice`), beside the engine notice and in chat embeds and chat, artifact,
and app popout frames. Sign-in completion runs as for any other sign-in. The next landed sign-in replaces
the count, 0 included; a dismiss, a sign-out and a reload clear it.
With none left the poll ends as `device_code_sign_in_off` and stores nothing, or as a failed
lookup when a control plane failed, since that one may hold a profile; a profile change
answers the same code as a `409` and keeps the profile in use. The words suggest
a browser sign-in on the gateway's own computer only where `transport` is `loopback`:
elsewhere (a container, a gateway started over SSH) that computer would ask for a code
too. The terminal reads its own shell for this. The filter runs only for sign-ins
marked as made with a code.

**Changing the profile after sign-in.** `POST /api/kas-login/profiles`
(`begin_profile_choice`) puts a stored company sign-in (IAM Identity Center or External
IdP, whose listing sends `TokenType: EXTERNAL_IDP`) back into that same
wait, with no device code and no browser approval. It lists the profiles with the
stored sign-in's own access token (renewed first through `ensure_fresh` when it is
due), by the same `list_available_profiles` call, and answers the `choose_profile` body
plus a `login_id` and `current` (the profile in use, `""` when it is not one of those
listed, so the dialog can mark it **In use** and hold **Change profile** until another one is picked). The existing poll with `profile_arn` stores the pick through
`_persist_and_finish`, and the existing cancel drops it, so there is no second write
route: an unlisted ARN is `400 unknown_profile`, and a cancel or a sign-out wins as
above. The save differs from a sign-in's in one way. It writes only the profile ARN,
onto the token the slot holds at that moment (`TokenStore.set_profile_arn`, under the
refresh lock), so a refresh that landed during the choice is kept. A profile-only write
keeps any refresh-rejected marker, because it does not replace the credentials the
issuer refused. It still moves the
sign-in marker first, so the identity fingerprint reads the new profile as an account
change: a chat that is already running has its agent process retired before its next
turn and started on the new profile, a process still mid-turn gets the new profile ARN
on its next token callback, and the credit reading goes to the new profile's Region.
The pick is refused as `{"status": "error", "code": "sign_in_changed"}`, storing
nothing, when the sign-in marker moved after the profiles were listed (another sign-in,
or another profile choice, landed first). No choice is offered, as a coded `409`, when
the stored sign-in is not a company one (Identity Center or External IdP), an edition pins its profile, or the
build is LTS, where the account lock holds the profile the gateway started with
(`profile_not_changeable`; `GET /api/kas-login`'s `can_change_profile` says so before
the card offers it); when the sign-in can no longer be renewed (`sign_in_expired`);
when the lookup is refused, or lists fewer than two profiles while a control plane
failed or stopped early, since that one may hold the other profile
(`profile_lookup_failed`), except when filtering removed profiles and the sole usable
one differs from the profile in use, which is offered; and when no control plane failed
and none is listed
(`no_kiro_profile`); and when every listed one turned off sign-in with a code and this
sign-in was made with one (`device_code_sign_in_off`). One listed profile is offered as a list of one. A control plane that cannot be reached is the `502`
a begin gives. The wait lasts `PROFILE_CHOICE_WAIT` and holds no device code.
The profile change is host owner only. `POST /api/kas-login/profiles` and the poll
that stores a profile change take the sign-in routes' owner gate (`_require_owner`)
and then ask for the machine owner (`is_host_owner_dashboard_request`): a Shared Crew
teammate with owner rights gets an audited `403 owner_only` on both, nothing is listed
or stored, and `GET /api/kas-login` answers them `can_change_profile: false`, so their
card offers no control. Signing the Crew in and out is the machine owner's the same
way, since it decides which account, and so which credit pool and Region, every session
runs as: `POST /api/kas-login/device` (its `replaces`, which Switch account sends,
included), `POST /api/kas-login/loopback` and `POST /api/kas-login/logout` take the owner
gate and then ask for the machine owner (`kas_login._require_machine_owner`), so a
teammate gets one audited `403 owner_only` ("Only the Crew's owner can sign this Crew in
to Kiro or out of it.") before anything is started or removed. The status read, the poll
and the cancel stay on the owner gate. Each listing and each stored pick is audited
under the caller's own name.
Settings > Kiro account shows **Change Kiro profile** under the line that names the
profile's AWS account and Region (`pages/developer/KiroProfileChange.tsx`), with the
sign-in's own `KasProfileChoice` in a dialog. A stored pick closes open relay Crew
windows, as Switch account and Sign out do, because the relay viewer calls the control
plane with the stored profile. `kirocrew kas login` is unchanged.

**Edition sign-in profiles (`crew_client` preview, default off, off on LTS).** While the
preview is on, `auth/login/endpoints.edition_idc_profiles` asks the edition's
`DashboardContributor.idc_sign_in_profiles()` for `{start_url: {scopes, grant_types,
issuer_url, profile_arn}}` (the public default returns `{}`; an entry missing scopes,
grant types or an issuer is dropped, and a contributor that raises reads as `{}`).
An Identity Center sign-in on one of those start URLs always registers its own
SSO-OIDC client with that form, reusing no stored registration, and takes the pinned
`profile_arn` instead of calling `ListAvailableProfiles`. A sign-in made with a code
reads that profile's effective code-sign-in setting before saving it, through the same
setting reader used for listed profiles. While the stored sign-in is on
such a start URL (`stored_sign_in_registered`), no local agent runs: the KAS spawn
raises `LOCAL_AGENT_UNAVAILABLE` before any route is chosen, the turn gate refuses the
turn (`kiro_readiness.kas_turn_verdict`), and the usage poll makes no call. The sign-in
form warns before sign-in when the portal is one of these.

### External IdP (enterprise SSO) — independent

Portal returns IdP metadata (`issuer_url`, `client_id`, `scopes`, `login_hint`,
`audience`); run standard authorization-code against the customer's own IdP; refresh at
the token's own `tokenEndpoint` with `grant_type=refresh_token`. Ensure
`offline_access` scope for refresh.

The dashboard runs it as the fifth sign-in choice, named "Work account" on the button
("Work account — sign in with my work email"), the open form's heading, the waiting
screen and a stored sign-in, with "Signs in directly with your organization's identity
provider, not through AWS IAM Identity Center" as the helper line under the form
heading only (the Work account button has no caption under it, like the AWS Builder ID
and Company SSO buttons),
through `POST /api/kas-login/loopback {provider: "external_idp"}` with the
optional portal lookup hints `external_idp_domain` (a work e-mail domain; a whole
address is cut to its domain), `external_idp_start_url` (an HTTPS Kiro start URL; a `kiro.dev/start/<slug>` one
pasted without its scheme and with no `@`, as Kiro's profile page copies it, gets
`https://` from the Identity Center start-URL normaliser, and the form sends it as a
start URL; a value with an `@` stays an e-mail address) and
`region` (the control-plane region the profile is resolved in; when empty, the callback's
`external_idp_region`, or its partition's default Region when `kiro_cps_hosts` does not
list it, or `us-east-1` when the callback names no Region; a typed one wins,
but when the callback names any Region in the other AWS partition the sign-in ends
before discovery, so no code is exchanged and no token exists. A typed GovCloud Region
also ends it there when the callback names no Region. An organization in both
partitions needs the GovCloud Region and the work e-mail filled in):

```
{portal}/signin?state&code_challenge&redirect_uri=http://localhost:<port>
        &redirect_from=kirocli&signin_methods=external_idp[&external_idp_*]
        (no state_ext: this sign-in does not ask for the device ID; a suffixed
         state on this leg is still split and accepted, and no device ID is used)
-> http://localhost:<port>/signin/callback?login_option=external_idp&state
        &issuer_url&client_id&scopes[&login_hint][&audience]
        [&external_idp_region]                                    (no code)
-> GET {issuer_url}/.well-known/openid-configuration
        (no redirect followed; body at most 1 MiB;
         issuer must equal issuer_url; HTTPS authorization/token endpoints;
         issuer, endpoints and start URL use connections.l0_probe's validators)
-> 302 to authorization_endpoint, its own query kept
        (fresh PKCE pair, fresh state, scopes + offline_access)
-> http://localhost:<port>/oauth/callback?code&state
-> token_endpoint (form, client_id + code_verifier, no client secret)
-> ListAvailableProfiles with TokenType: EXTERNAL_IDP -> profile ARN
        (several: the tab says to finish in the dashboard, and the poll holds the
         token and answers choose_profile, as IdC does, until PROFILE_CHOICE_WAIT
         from approval, a first poll past it answering expired; none: the tab and
         the poll's no_kiro_profile both say to ask the administrator)
-> KasToken(identity=external_idp, provider=ExternalIdp, auth_method=external_idp,
            token_endpoint, scopes (as granted), audience, profile_arn, region)
```

`portal.wait_for_callback(on_idp_handoff=...)` serves both legs: the first hit must be
the portal's hand-off with the portal state and no code; after it only the IdP leg's
state is accepted, and a code before the hand-off fails the login. The hand-off leg
again with the portal state and no code (the wait screen's "open the sign-in page
again" replays the first portal URL) gets the same 302 to the already-issued IdP URL,
with no new discovery, and the login goes on. The endpoints come
from the issuer's own discovery document, never from the redirect. The stored scope is
the one the token response granted (the requested one when the response names none);
the refresh repeats it and the `audience`, and keeps a narrower scope a refresh grants.
The refresh also asks for `offline_access` when the stored scope lacks it, since every
Work account sign-in asked for it and a provider may leave it out of the scope it names.
If the provider answers that refresh with a 4xx other than 429, it is asked once more
with exactly the stored scope, and only the second answer is recorded or held. A 429, a
5xx, or an answer naming `slow_down`, `temporarily_unavailable` or `expired_token` starts
no second request. An answer that names no scope stores the scope that was sent.

When the Kiro page already has a session it can answer the first leg with an AWS
choice instead: `login_option=internal|awsidc|builderid`, the portal state, an
`issuer_url` start URL and an optional `idc_region`, and no code. The work-account
listener and the Google/GitHub listener both take it through
`wait_for_callback(on_aws_choice=...)`: the start URL and Region pass the checks
Company SSO uses (`_register_aws_client`) before any client is registered or the tab
is moved, then the tab gets a 302 to the AWS authorize URL with a fresh PKCE pair, a
fresh state and `http://127.0.0.1:<port>/oauth/callback`. From then on only that
state finishes, once, and the code goes to AWS's token endpoint as a Company SSO or
Builder ID sign-in does, profile listing included. A URL or Region that fails the
checks ends the login with the checks' own words, and the tab is never sent to AWS.
The destination (start URL and SSO Region) is resolved once, by
`KasLoginService._aws_destination` as Company SSO does, and the partition check, the
registration and the AWS sign-in page all use that pair. On the work-account listener
a Region typed on the form must be in its AWS partition (`external_idp.check_partition`,
the same check and words as the organization leg). Builder ID counts as commercial; a
destination counts as confirmed when the choice names an `idc_region` or the start
URL's host names a Region, and a typed GovCloud Region with neither is refused. Reopening the sign-in page replays the 302 only for the same
`login_option`, start URL and Region; another company picked there is not sent to the
first one's page. A hand-off still registering when the login is cancelled or expires
is stopped with the listener. An organization rule met there stays `organization_blocked`. Once the person picked an
AWS account this way, a failed or expired poll answer carries `aws_choice: true`: the
dashboard then shows the problem screen with Start over instead of a code for the
button first pressed, and the tab no longer points at a code. On the Google/GitHub
listener a Kiro code that names an AWS option, with no hand-off before it, is still
exchanged at Kiro.

A profile lookup that Kiro refuses after the approval ends the poll as the company
sign-in's does: `profile_lookup_failed` or `profile_lookup_throttled`, with `refusal`.
A lookup that gets no answer, from a relay viewer host included, stays `loopback_failed`
with the text that names it.

The browser has `EXTERNAL_IDP_TIMEOUT_SECS` (10 minutes) to come back. Google and GitHub
keep `LOOPBACK_TIMEOUT_SECS` (5 minutes), after which they show a code instead.

**With a code, where the browser cannot come back** (`auth/login/external_idp_device.py`).
The choice is always offered, except on an LTS build. When the gateway's transport is not
`loopback`, or the dashboard is not served from a loopback address, the form requires the
work e-mail or the Kiro start URL and begins with `POST /api/kas-login/device
{provider: "external_idp", external_idp_domain | external_idp_start_url, region?}`. On an
SSH tunnel both look local, so the browser flow begins, its listener is not reached, and
the same input goes on to a code; without that input the form asks for it. A browser flow
that did open its page never falls back to a code. `kirocrew kas login --provider
external_idp --email you@example.com` (or `--start-url`) does the same from a terminal.

```
POST {control plane}/GetLoginMetadata {domainName | startUrl}    (no token)
        (the typed Region, else us-east-1, eu-central-1, us-gov-west-1, us-gov-east-1;
         a 4xx is "not here", the first 200 wins, a 429, a 5xx or an unusable answer ends it)
-> GET {issuerUrl}/.well-known/openid-configuration              (as above)
-> POST device_authorization_endpoint (client_id, scopes + offline_access[, audience])
-> the code and verification_uri_complete, else verification_uri
-> POST token_endpoint (device_code grant), at the provider's pace
-> the profile step, the check for profiles that turned codes off, and the save of a
   Company SSO sign-in with a code
```

Kiro is sent only the e-mail's domain. A start URL is sent without its scheme, with a lowercase
host and an uppercase `K-` part. Every address is HTTPS, never an IP literal or a local name,
and no redirect is followed, including when a sign-in made with a code is renewed.
Browser sign-in renewals keep their existing redirect behavior. The complete address is shown only when it is on the same site
as the plain one. The pace is the provider's `interval` (5 s when it names none) held to 1 to 60 s,
plus 5 s after each `slow_down`; a poll that comes earlier, the first one included, asks nobody. The code lives as
long as the provider says, one hour at most. An outage, a 429 or a 5xx during the wait stays
`pending`. No answer is logged: an error carries the HTTP status and a known OAuth error name.

| Answer code | When |
|---|---|
| `invalid_external_idp` | no e-mail or Kiro start URL, or not one |
| `organization_not_found` | no Region knows it |
| `organization_lookup_failed` | a Region failed to answer |
| `work_account_code_not_offered` | the provider's document names no usable device endpoint |
| `work_account_code_not_enabled` | the provider refuses the app (`unauthorized_client`, `unsupported_grant_type`, or `invalid_client` with integer `7000218` in an `error_codes` list), at the begin or at a poll |
| `device_code_sign_in_off` | the organization turned codes off for its Kiro profile |
| `device_authorization_failed` | any other failure to get a code |

A cloud Crew cannot be launched with a Work account.

## Refresh

Each identity refreshes on its own endpoint; the module owns the refresh and the
cross-process lock (KAS just re-reads / re-callbacks):

| Identity | Refresh endpoint | Protocol |
|---|---|---|
| Social + Builder ID (social path) | `POST {host}/refreshToken` | JSON `{refreshToken}` → `{accessToken, refreshToken?, expiresIn, profileArn?}` |
| IAM Identity Center | AWS SSO-OIDC `CreateToken` | needs stored `{clientId, clientSecret}` from RegisterClient; its `clientSecretExpiresAt` is kept as `client_secret_expires_at` |
| External IdP | token's `tokenEndpoint` | OAuth `grant_type=refresh_token` |

Refresh window: KAS enters its refresh buffer at **now + 3min**. The module MUST ensure
a token satisfying `expiresAt ≥ now+3min` whenever queried. Use a **single-flight
cross-process lock** (mirror kiro-cli's `refresh_coordinator`) so concurrent sessions
don't stampede the refresh endpoint; re-read the store inside the lock and skip the
HTTP call if a peer already refreshed.

Three callers renew a stored identity, all through `auth/refresh.ensure_fresh`, so
the lock above orders them: the engine's `_kiro/auth/getAccessToken` callback
(`KasAuthProvider.current`), a code sign-in that named no lifetime (above), and a
gateway tick
(`dashboard/sign_in_refresher.run_sign_in_refresher`, started beside the
stale-asset watchdog) that sleeps until the highest-priority stored identity
enters the margin and renews it then, so the stored expiry the sign-in card and
`kirocrew doctor` read does not freeze while no agent turn runs. A caller-specific
executor may run `KasAuthProvider`'s initial `store.resolve`, but `ensure_fresh`,
its lock-held store work and a temporary refresh HTTP session stay on the event
loop's default executor. A pool whose identity-marker reads can wait on the
store-wide sign-out lock is therefore never needed to finish the refresh that
unblocks that sign-out. The
tick never renews a token outside the margin, does not retry while the
refresh-rejected marker stands (a new sign-in clears it), backs off from 30s to
5min on a transient failure, and does not import `kiro_crew.auth` until the vault
file exists. It renews while the gateway is idle too, so a refused renewal
surfaces without waiting for a chat turn. Each renewal request is capped at
8s, and gateway shutdown waits up to 9s (alongside, and inside, the graceful
shutdown budget) for an in-flight renewal to finish
(`drain_sign_in_refresher`), so a rotated refresh token is persisted rather
than consumed at the issuer and lost to the hard exit.

The callback (`acp/kas_host_auth.answer_get_access_token`) retries a renewal
that failed in transit (an aiohttp connection error such as DNS or connect, or a
timeout) or that the issuer answered with a 5xx or 429 (`RefreshError.status`),
twice, 0.5s then 1.5s later, and starts no retry 10s past the first try. A
refused or blocked renewal, or any other 4xx, is never retried. When the last
try failed in transit or on a 5xx/429, the engine is told the sign-in service is
unavailable and the login was kept; another 4xx names its status and says the
login was kept. Neither records a refusal marker; a kept 4xx clears any existing
marker for that identity under its refresh lock. A 4xx that kept the login is
answered from memory for 30s (`refresh.KEPT_FAILURE_HOLD_SECS`, keyed on the
refresh token), so an engine re-asking about twice a second does not reach the
issuer each time. The callback keeps a 5xx or 429 the same way once its tries are
spent, and does not retry an answer that came from memory. When the issuer
names a `Retry-After` in seconds (`RefreshError.retry_after`, capped at 300s),
the callback's next try waits at least that long, a wait that does not fit the
10s window ends the tries, and the kept 5xx or 429 is held that long when it is
over 30s. A network failure is not kept. A proxy's own answer (`aiohttp.ClientHttpProxyError`) is
classed by its status the same way and is never a refusal, and an error page
that does not decode keeps its status.

A renewal is refused (`RefreshRejected`) only on proof the grant is dead. For
SSO-OIDC and an external IdP that is a 4xx (not 429) naming `access_denied`,
`unauthorized_client`, `expired_token`, `invalid_grant` or `invalid_client`, read
from the OAuth `error`, the `__type` or the `x-amzn-ErrorType` header, the five
kiro-cli treats as a refused login; a proxy's 403, `invalid_request` or
`invalid_scope` keeps the login. One that names the organization's own rule
(`RefreshBlockedByOrganization`) keeps it too, whatever its code: the same grant renews
once the rule allows Kiro. It is held for `BLOCKED_HOLD_SECS` (2 s), so a
try right after connecting asks the issuer. The verdict belongs to that answer, fresh or
held, and a later renewal has its own: the callback's `HostSignInNotRenewed.organization_blocked`,
and for a pod on its host's sign-in the `organization_blocked` field of the host's `refused` answer
or that code on its `token` refusal. The pod repeats that refusal for 2, 4, 8, then 15 s while one
block follows another (`create_rate_limit` allows a pod 30 requests in 300 s). A turn that
such a renewal ends then carries `AcpError.organization_blocked` in place of the sign-in tags, and
its row (notice `organization_blocked`) offers no sign-in. The social service names no OAuth error, so
there a 400/401 is refused only if its body is readable and does not ask the client
to wait. A 403 is kept: that service answers 401 for a refresh token it does not know.

A renewal that failed without a refusal (`provider.renewal_may_work_later`) makes the
callback raise `HostSignInNotRenewed`. The engine words every failed callback as
signed out, so the runtime remembers which kind the last one was
(`_kas_sign_in_not_renewed`) and `kas_machine.raise_turn_error` raises the turn's
error as `host_auth.KAS_SIGN_IN_NOT_RENEWED`, tagged `sign_in_not_renewed` and with no
sign-in tag. A start that fail-closed its governance read for the same reason
(`KasGovernanceOffError`) carries that text and tag too, and so does the refusal of
an edit or rewind (`kiro_readiness.kas_turn_verdict`). The chat row carries the
`sign_in_not_renewed` notice and no sign-in button. Each of these places says
`organization_blocked` instead when the last renewal met the organization's own rule
(`host_auth.renewal_failure`). Known limit: a pod on its host's
lent sign-in still reads the host's failed renewal as signed out.

The engine caches the token it was served until that token's expiry. After
Kiro rejects it, the engine asks again with `{"forceRefresh": true}`; the
runtime keeps a one-way digest of the last token it served (never the token)
and hands it to the callback with that request, which renews the token through
`rejected_access_token` while the vault still holds it (under the refresh lock,
so many runtimes refused at once make one refresh; a token a peer already
replaced is served as it is). A pod that borrows its host's sign-in does not
pass the hint to the host. When a Crew-owned start fails because the host fail-closed
its governance read (`KasGovernanceOffError`),
`kas_host_auth.sign_in_refused` renews that token
(`rejected_access_token`, under the same lock, so many starts at once make one
refresh) and the retried start draws the new one. When the vault is empty or the
renewal is refused (or cannot be attempted, `RefreshBlocked`, for a token already
past its margin), the start fails at once with `AcpAuthRequired` and the
KAS signed-out message instead of the retryable governance error. A network
failure on that renewal keeps the governance error. Governance fail-close itself
is unchanged. Known limit: the renewed token reaches the retried start because
each start gets its own engine process by default. Sessions that share one
engine process (the `chat_runtime_sharing` preview, or a subagent inside its
parent's process) keep the engine's cached token until it expires.

A **prompt** the engine answers with a refused credential is checked the same way
before it reads as signed out (`acp/kas_refused_sign_in.raise_prompt_error`), because
one sentence covers a dead sign-in, an account whose subscription is not active yet and
a token refused before its expiry. Only an engine on Crew's sign-in is checked; a
machine-mode, workload-identity or API-key engine keeps its error.

A company sign-in's chosen profile can be deleted, and Kiro refuses that with the same
sentence. So before any renewal `acp/kas_refused_profile.profile_gone` reads the sign-in's
profile list, once per refused turn and for at most 10 s. A complete, non-empty list without
the profile in use, read from Kiro's own hosts while the stored sign-in and profile stayed the
same, ends the turn with `KIRO_PROFILE_GONE_TEXT`, tagged `kiro_profile_gone`
beside `signed_in_refused` (notice `kiro_profile_gone`). Any other answer proves nothing and
the turn goes on below. The dashboard opens Settings > Kiro account's own chooser over that
row by itself, once, for whoever may change the profile (`KiroProfileGoneChooser`); Resume
then sends the message again on the new profile. If this automatic chooser answers
`device_code_sign_in_off`, it offers no agent hand-off on the Kiro Agent engine: that
chat would still use the deleted profile. A manually opened change keeps the hand-off.
A profile an edition pins, a social sign-in
and an LTS build are not checked: nothing can be chosen there.

| After the one renewal | The turn |
|---|---|
| Refused, or nothing stored | Ends signed out, with the sign-in card |
| Crew holds another token than the engine was served | Runs once more on a new engine (session.md, the lost-session path) |
| No newer token (the issuer was not reached) | Ends with `KIRO_REFUSED_TEXT`, which never says to sign in |

The token a refusal led to is not renewed again for `RENEWED_TOKEN_SECS` (120 s): refused
too, it ends the turn with `KIRO_REFUSED_TEXT`. That holds whoever asked for the renewal.
When the engine did (`forceRefresh` above), the callback records the new token
(`note_renewed`), so Crew neither renews nor runs the turn again; and a `forceRefresh`
for a recorded token is answered with the stored one, so other engines refused with it,
a chat title's included, make no renewal. Both read the vault, so a new sign-in is
served at once. The error then carries
`AcpError.signed_in_refused` and none of the sign-in tags. The text says to send
the message again; a dashboard row with a Resume button says to press it instead
(`RESUME_KEY` in `gatewayNotice.ts`). On the dashboard, Resume on that row sends the
refused message again, attachments included
(`turn_failures._unsent_resend`), because nothing shows whether the engine kept it; a
turn that had already streamed an answer keeps the usual Resume body. Readers that act on a refused
account rather than offer a sign-in (the `auth` trigger of `agent.acp_failover`, the cron
failure count, the task queue) treat it as they treat a sign-in error.

### Proxy

This section is about the gateway's own requests. What the engine itself sends with
`fetch` goes through the same proxy by a preload of its own, `acp/kas_engine_proxy.py`
([mcp](../../architecture/mcp.md), "Behind an HTTP proxy").

Every request this module sends to the sign-in service (device authorization and
its polls, the portal and external IdP code exchanges, SSO-OIDC registration,
device authorization and token polls, the control-plane profile lookup, and all
three refresh paths) passes `proxy=resolve_proxy(url)` from
`kiro_crew.http_proxy`. `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY` and `NO_PROXY`
apply; when no proxy variable besides `NO_PROXY` is set (a lone `NO_PROXY` is
only a bypass list), Windows and macOS system settings apply, and a host on
`NO_PROXY` or the system bypass list is reached directly. Of the Windows and
macOS settings only a static proxy is read and a setup (PAC) script is not run, so
with a setup script alone those requests go direct and the gateway logs one
startup warning naming `HTTPS_PROXY` and `NO_PROXY`
(`http_proxy.warn_pac_only_proxy`). `kirocrew kas login` prints the same notice
(`http_proxy.pac_only_notice`) in place of its "Check your network connection"
advice when it cannot reach the sign-in service. A
configured route whose scheme is not HTTP or HTTPS raises a credential-redacted
`ProxyUnavailable`, which follows the same transport-error contract as an
aiohttp connection failure, except that the person is told which proxy it is: the
sign-in routes answer `502` `proxy_unsupported` with `proxy` (scheme, host and port;
`""` when it cannot be parsed) in place of `auth_service_unreachable`, the card says it
in the user's language, and `kirocrew kas login` prints it in place of its network
advice. macOS reports a SOCKS setting as `http://`, so that route is named `socks://`. The sessions keep aiohttp's `trust_env` off and
never pick up `~/.netrc` credentials. Every session that sends them is bounded by `refresh.HTTP_TIMEOUT`
(30s total, 10s connect): the login service's shared session, the temporary
session `KasAuthProvider` opens for an engine callback, and the gateway tick's
own 8s cap. A proxy's own refusal on the engine's side (a line naming the proxy,
its tunnel or the `CONNECT` request, with a 401/403/407 or a tunnel failure) is a
network error, not a sign-out: `acp/transport_errors._is_proxy_refusal` keeps it
out of the signed-out latch and the chat says the proxy blocked the request. A
bare `status code 403` cannot be told from Kiro's own rejection and still reads as
signed out.

## Storage

Context: kiro-cli does **not** encrypt its tokens — they live plaintext in a SQLite
`auth_kv` table protected only by `0600` file perms. Kiro Crew deliberately does
better, because it faces a threat kiro-cli does not: its own AI agent reads files on
the same machine.

KAS tokens live in a **dedicated `SecretVault` instance** rooted at
`<data_home>/kas` (store `kas/.vault/secrets.enc`, key `kas/.vault/.vault_key`):
per-entry **AES-256-GCM** with per-entry AAD (entry transplant fails decryption),
atomic replace + fsync, cross-process flock, owner-only modes / Windows ACLs — all
provided by `kiro_crew.secrets.SecretVault`, not reimplemented. Entry name = the
identity kind (`social` / `builder_id` / `identity_center` / `external_idp`), value
= the token JSON.

Each sign-in's save (`KasLoginService._save_token`) writes a fresh random
`KasToken.extra["login_nonce"]` (`auth/store.py` `LOGIN_NONCE_EXTRA_KEY`); it is made
from no credential. A refresh copies `extra`, so the nonce stays when the refresh token
rotates, and the first refresh of a token stored before the nonce existed adds one in the
save it makes anyway (`refresh.ensure_fresh`). The managed-environment lane binds its
ledger rows to it, beside the sign-in id it keeps (`managed_env/guard.py`).

This is deliberately NOT the user-facing secrets vault (`config_dir()`): login
credentials are auto-refreshed session state managed by the login/logout UI, not
user-provided integration secrets. A separate store path and key keeps them out of
the `/api/secrets` panel and keeps delete semantics distinct (logout vs
disconnect-integration).

Defense in depth: the whole `kas` directory (vault included) is a keystone leaf in
`security._CREW_SECRET_LEAVES`, so the agent can neither read nor write its own
credential store — the denylist blocks the tools, and encryption at rest means a
ciphertext-only leak (backup, sync, accidental read) discloses nothing without the
key file. The directory is also an OS-level sandbox mask, and because the store
creates it on the first sign-in, `kas` is in
`sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES`: it exists (empty, 0700) before every
Linux namespace spawn, so a sandbox started before that sign-in still has it masked.
Do not weaken either layer. The threat model is honest about its limits:
a same-UID attacker who can read the key file can decrypt — the vault defends
against agent reads and ciphertext-only leaks, not same-UID malware (same position
as sops/age key files and Ansible vault-password files).

Error split at the store API: an unknown identity kind raises `ValueError` (HTTP
400 at the API layer); a vault read/write failure raises `TokenStoreError` (coded
HTTP 500) — a logout that could not remove the credential never reports success.

A vault no key can open again is replaced by the next save (a sign-in, or a
refresh), never deleted (`TokenStore._set_aside_unopenable_vault`). Unopenable means `secrets.enc` exists
and `.vault_key` is missing or not 32 bytes, or the store is not a vault envelope.
`SecretVault` refuses to mint a key over an existing store, so before this every
later sign-in failed with `token_store_failed` and the sign-in card said only
"Could not check the sign-in stored in Kiro Crew". When `save` hits that refusal it
renames `secrets.enc` (and a wrong-length key) to `<name>.corrupt-<UTC time>`
beside the vault, under the vault's flock, and writes a new vault. A wrong-length
key moves before its store, so a rename that fails part way leaves a store with no
key, which the next save recovers. A key file that
exists but cannot be read (a lock, a privacy prompt) is not lost: the files stay and
the save fails as before. The card's notice for an unreadable store says to sign in
again, which is the way forward with no terminal.

Priority when multiple credentials exist (`store._PRIORITY`, mirroring kiro-cli
`auth/mod.rs`): **External IdP > Builder ID > Identity Center > Social**, then
`KIRO_API_KEY` env as final fallback.

## Module shape

New subsystem `src/kiro_crew/auth/` (implemented):

```
auth/
  __init__.py
  provider.py        # KasAuthProvider: implements the IAuthProvider contract
  bridge.py          # KAS seam: acp-callback handler + IAuthProvider-shaped mapping
  refresh.py         # per-identity refresh + cross-process single-flight lock
  store.py           # SecretVault adapter (kas/.vault) + identity priority resolver
  service.py         # KasLoginService: begin/poll/cancel/logout state machine for the API
  sign_in_input.py   # checks on typed start URLs, e-mail domains and Regions
  shape.py           # install-shape detection -> transport selection
  login/
    endpoints.py     # endpoint constants (mirror consts.rs; env-overridable)
    portal.py        # loopback callback flow (PKCE + allowlisted-port listener)
    device.py        # social device-code flow (no callback)
    builder_id.py    # AWS SSO-OIDC RegisterClient + device-code
    oidc_browser.py  # AWS SSO-OIDC in the browser (authorization code + PKCE)
    profile_listing.py # the profiles an approved company or organization sign-in offers
    external_idp.py  # customer IdP authorization-code
    control_plane.py # ListAvailableProfiles: resolves the profile ARN for IdC sign-in
```

Wiring: the KAS bridge answers `_kiro/auth/getAccessToken` (acp-callback) from
`KasAuthProvider`. Handing `KasAuthProvider` to `KiroAgentOptions.authProvider` for an
in-process KAS is unbuilt design. Refresh tokens never leave Kiro Crew; KAS only ever sees an
access token.

## Security invariants

- Token store paths join `security._SENSITIVE_HOME_DIRS`; agent cannot read/write them.
- Refresh tokens and access tokens never appear in chat surfaces or logs (extend the
  existing credential-redaction floor).
- The child process running any browser-open MUST bind the callback listener to
  `127.0.0.1` only.
- `GET /api/kas-login` takes the same owner gate as the poll, the cancel and
  `GET /api/kas-login/sources` (`dashboard/handlers/kas_login._require_owner`, i.e.
  `is_owner_dashboard_request`: the owner and Shared Crew teammates with owner rights);
  the sign-in starts, the sign-out and the profile change also ask for the machine
  owner (`is_host_owner_dashboard_request`), as the profile change paragraph says.
  Anyone else, an app token included, gets an audited 403 `owner_only` before the
  store or the config is read. A dashboard session signed before the owner was
  configured gets the audited 401 `stale_session_reauth` instead
  (`_owner_denial_response`), as on the other owner gates.
- The loopback sign-in listener (`auth/login/portal.py:bind_allowed_port`) claims its
  port per platform: `SO_REUSEADDR` on POSIX (a rebind through `TIME_WAIT`; a live
  listener still refuses it) and `SO_EXCLUSIVEADDRUSE` on Windows, where two listeners
  that both set `SO_REUSEADDR` share one address and the browser's callback can reach
  either. A held port then fails the bind and the loop takes the next allowlisted port.
  `test/test_reuseaddr_platform_branch.py` fails any production `SO_REUSEADDR` set
  outside a platform branch.
- `KIRO_API_KEY` remains a supported headless path (matches KAS `EnvAuthProvider`). Its
  ApiKey identity has no SSO/OIDC bearer, so the `GetUsageLimits` API is skipped for it
  (that call can only answer 403); credit usage comes from the `/usage` scrape instead,
  which kiro-cli answers locally for the signed-in key.

## Sign-in from a shell, and on a remote crew

The dashboard card is one driver of `KasLoginService`; `kirocrew kas login | whoami |
logout | route` (`cli_kas_login.py`) is the other, for a host with no browser and no
dashboard session. It exists because on the bundle route the vault is the engine's
ONLY credential and kiro-cli is not installed, so `kiro-cli login/whoami/logout` have
nothing to act on there. The verbs deliberately speak kiro-cli's vocabulary:

| Verb | Does | Output / exit |
|---|---|---|
| `kas login [--provider builder_id\|idc\|google\|github] [--start-url] [--region]` | device-code sign-in (the one transport that needs no callback to reach the host), polls until approved, saves to the vault | prints `Open <verification URL>` and `code: XXXX-XXXX`, then once stored `Signed in to Kiro Crew with <method>.`, the method in plain words (`AWS Builder ID`, `IAM Identity Center (<start URL>)`, `Google`, `GitHub`; a provider class with no name there is printed as is), and exits 0; on a vault that already holds a usable identity prints `already signed in` and exits 0 (switching is `logout` then `login`). `--start-url` is only consumed by `idc` and `--region` only by the AWS providers (`builder_id`, `idc`); passed beside a provider that would ignore it, each is reported ignored on stderr and the sign-in proceeds with the chosen provider, rather than silently dropping the flag |
| `kas login --api-key-stdin` | signs Crew's own engine in with a Kiro API key read from standard input (`cli_kas_api_key.py`): one line, read with `getpass` (no echo) on a terminal, refused with exit 2 and nothing read when that terminal cannot turn echo off (`getpass.GetPassWarning`); saved by the rules of `POST /api/kas-login/api-key` (`dashboard/handlers/kas_api_key_save.py`: the same refusals, `.env` at 0600 under its cross-process lock, then the same `agent.*` settings, the config put back when the `.env` write fails) | `Signed in to Kiro Crew with a Kiro API key.` and `__KIROCREW_API_KEY_SAVED__`, exit 0, or, when a new chat's engine still signs in another way (`agent_sdk.engine_sign_in`: machine mode, the workload identity or a stored sign-in first), `Saved the Kiro API key; the engine still signs in with <that>.` (`SAVED_NOT_USED_LINE`) in place of the first line; an empty read or a key `key_problem` refuses exits 2, any other refusal (`locked`, `local_override`, `key_from_environment`, `host_unsupported`, a failed write) exits 1 with the route's sentence and code. A gateway on the host reloads the config and reads `.env` on its next spawn. The key is never printed |
| `kas login --api-key-receive` / `--api-key-sealed` | the host's half of the cloud launcher's key hand-over ([cloud](cloud.md#sign-in-with-this-computers-kiro-api-key)): `--api-key-receive` writes a one-time X25519 private key to `<data home>/run/kas-api-key-receive.key` (0600, and an owner-only ACL on Windows: `atomic_write(..., restrict_to_owner=True)`) and prints `api-key-receive: <public key>`; `--api-key-sealed` reads the sealed key, one line, from standard input, deletes that private key, opens the key with it and saves it as `--api-key-stdin` does; when the sealed text is the JSON bundle that also carries the key saved for pods, it then saves that key and `pods.sign_in` as `POST /api/pods/sign-in` does (`cloud/pod_key_seam.py`) | as `--api-key-stdin`; with no receive key, exit 1 and nothing saved; a pod key that was saved adds `__KIROCREW_POD_KEY_SAVED__`, and one that was not adds a warning on stderr while the exit stays 0 |
| `kas whoami [--format json]` | who the vault is signed in as: `KasToken.is_usable` (the predicate the spawn reads; an expired SSO-OIDC token whose client registration is past `client_secret_expires_at` is not usable, since its refresh is refused) AND no refresh-rejected marker on the slot, so a sign-in doctor and the card call "expired -- sign in again" reads as signed out here too and `kas login` replaces it | exit 0 + text `Signed in to Kiro Crew: <accountType> (...)`, `  start URL: <url>` when recorded, `  profile:   <ARN>` when the vault holds a profile ARN (a Builder ID sign-in stores none), and a last line when `agent.kas_api_key_first` has new chats sign in with `KIRO_API_KEY` over the stored sign-in; `--format json` prints the `kiro-cli whoami --format json` keys (`auth/whoami.whoami_document`: `accountType`, `provider` for a social sign-in (kiro-cli's spelling, `Google` / `GitHub`), and `startUrl` when recorded -- no profile key, never a token or e-mail); exit 1 when signed out |
| `kas logout` | removes every stored identity (`KasLoginService.logout`) and bumps the store's **sign-out generation** (below) | a running gateway retires its agent processes on the next turn: the vault is in its identity fingerprint and the pre-turn identity-change check runs the same sweep the dashboard's sign-out runs; a dashboard login pending at that moment is refused when its code is approved; when the built-in engine still signs in with `KIRO_API_KEY` after it (`agent_sdk/engine_sign_in.py` `engine_sign_in()` answers kind `API_KEY`, as the CLI's own environment and the data home's `.env` show it), a second line says so and names `kirocrew config set agent.kas_api_key_sign_in false` |
| `kas route` | which program owns the Kiro sign-in on this host | `kas-bundle` for any config it can read, whatever `agent.acp_backend` names: every KAS spawn runs Crew's own engine on Crew's own sign-in (`acp/kas_route.py`) and no harness runs kiro-cli, so Crew owns the Kiro sign-in on every host (`agent_owns_sign_in` answers True; machine mode answers `kas-bundle` too); a config that cannot be read -- a load that raised, OR one the loader returned as defaults with `_base_unreadable` / `_overlay_unreadable` set (`auth/whoami.load_sign_in_owner_config`) -- is a plain-language error naming the path and the fault, exit 1: the owner is then UNKNOWN, never kiro-cli, so a remote script neither runs a kiro-cli branch on a bundle-route box nor signs the wrong store out. The predicate itself is `auth/whoami.agent_owns_sign_in(agent)`, the one in-process spelling |

`accountType` is spelled as kiro-cli spells it (`BuilderId`, `IamIdentityCenter`,
`ExternalIdP`, `Social<Provider>`), so `cloud/login_target.parse_whoami_output` and
`identity_matches_target` read a vault identity and a kiro-cli one through one parser.
An SSO-OIDC sign-in records the start URL it was begun against on the stored token
(`KasToken.extra["start_url"]`, written by `_poll_oidc`): it is configuration, not a
credential, and it is the one field that tells one organisation's Identity Center
sign-in from another's. Every refresh (`auth/refresh.py`'s three builders) carries
`extra` onto the renewed token, so the claim survives the token it was recorded on. Tokens stored before it was recorded carry none, and a
`whoami` without it is read as "an Identity Center sign-in of an unknown
organisation", never as Builder ID.

**Sign-out generation.** The service's in-memory epoch stops a login begun in THIS
process from re-filling a vault a sign-out in this process emptied. `kirocrew kas
logout` is a second process over the same vault, so the store carries a marker beside
the refresh-rejected ones (`TokenStore.signout_generation` / `bump_signout_generation`,
`kas/signed-out`, a fresh random value per sign-out): every `begin_*` snapshots it, every
sign-out bumps it after the slots are deleted, and `_persist_and_finish` compares the
two before it writes. Compare-and-save (with the `replaces` slot deletions of an
account switch) and delete-all-and-bump each run under one store-wide flock (`TokenStore.with_signout_lock`, `kas/signout.lock`, taken outside any
identity's refresh lock), so a sign-out cannot land between a login's compare and its
write. `kirocrew kas logout` runs the same sign-out over an empty vault too, so the
generation moves even when nothing was stored. A mismatch is terminal for that login
(`{"status": "error", "code": "signed_out_during_login"}`, the entry is dropped);
`POST /api/kas-login/poll` answers it as the same coded 409 the begin handlers answer
for the in-flight case, so the card ends the sign-in and offers Start over instead of
restarting the provider on the device flow as it does for an ordinary terminal loopback
answer. Unlike the refresh-rejected marker this one is not best-effort: it is the
fence itself, so a bump that cannot be written raises `TokenStoreError` and the
sign-out reports failure rather than publishing "signed out" while a pending approval
can still undo it.

**Sign-in generation.** Two accounts of one kind (Google A, then Google B) can come
back with the same `profileArn`, so none of the claims `auth/bridge.vault_identity_fingerprint`
hashes tells them apart. The store carries a second marker beside the sign-out one
(`TokenStore.signin_generation` / `bump_signin_generation`, `kas/signed-in`, a fresh
random value per sign-in) that `_persist_and_finish` bumps right before it saves the new
credential, inside the same flock; a token refresh does not bump it. The fingerprint
folds the marker in when it is set, so both of its readers (the KAS bundle-route model
catalog and the pre-turn identity sweep) see every completed sign-in as an account
change; a same-account re-sign-in therefore turns the catalog cold and retires sessions
once. A vault no sign-in has marked yet keeps the fingerprint it had. A company
sign-in waiting for a profile pick reads the marker at approval and saves the pick
only while it is unchanged (above), so the marker is that wait's fence too. The bump is
not best-effort: a marker that cannot be written fails the login with
`token_store_failed` before the credential is saved, since a saved sign-in the
fingerprint cannot see would keep serving the previous account's state; a save that
fails after the bump leaves only a moved marker, which reads as an account change.
The fingerprint reads the token and the marker together under the sign-out lock, so
it never pairs the previous account's token with a marker a login has just moved.

The remote crew uses exactly these verbs: `kirocrew cloud login|logout` and the
launch wizard run their sign-in scripts on the instance over SSM, and every script
asks the box's own `kirocrew kas route` which program to drive
([cloud.md](cloud.md) § `login_vault.py`). The local machine never reads the remote
config and never holds the remote credential. The crew container has no
sign-in surface of its own -- its identity arrives from Secrets Manager into the
vault -- and on the bundle route it skips kiro-cli's store seed and requires the
engine instead ([cloud.md, "The crew container runtime"](cloud.md#the-crew-container-runtime)).

## What a sign-in change does to running work

This is today's behaviour on the KAS harness when Crew owns the credential (the
bundle route, or a relay spawned Crew-owned), outside KAS machine mode and
workload identity, which do not read the vault (§ Workload identity in place of a
sign-in). The vault resolves to one account,
and every Crew-owned KAS process gets its token from it through the
`_kiro/auth/getAccessToken` callback, so every new KAS process draws on the one
account the vault holds; a process already running can still hold the previous
account's token (below). Nobody is asked before work moves to a new account:
Switch account opens the sign-in dialog directly, Sign out is a single press
(`pages/developer/KiroSignInCard.tsx`), and the identity check below recycles
processes without refusing the send.

**What changes the account.**

- **Switch account** in Settings > Kiro account begins a sign-in that names the
  slot in use as `replaces` (`hooks/useKasLogin.ts`). Once the new sign-in is
  approved, `_persist_and_finish` moves the sign-in marker, saves the new token and
  deletes every other slot, all under the sign-out flock (above). A switch that
  fails or is abandoned keeps the previous account.
- **A sign-in that names no `replaces`.** It began while nobody was signed in, or over
  a slot that no longer works. Another sign-in can still finish while it waits (a
  `kirocrew kas login` in a shell, then a dashboard sign-in). The one approved last is
  the one in use: after the save, under the same flock, every slot that outranks it is
  deleted, a live one included. A slot below it hides nothing and stays. One that cannot
  be deleted makes the poll answer `previous_identity_not_removed`. Approval is when
  the token arrives, which can be long before the save (a profile lookup, a profile
  pick, a hidden tab that does not poll). The sign-in marker is read then, and when it
  has moved by the save, nothing is stored and the poll answers `signed_in_during_login`.
  A 400 whose OAuth `error` is `slow_down` or `temporarily_unavailable` is a
  transient refresh failure, not a refusal, so it records no marker.
- **Change Kiro profile** stores only a new profile ARN, and moves the sign-in
  marker the same way (§ Changing the profile after sign-in).
- **Sign out** (`POST /api/kas-login/logout`, or `kirocrew kas logout`) deletes
  every slot. A Google or GitHub sign-in made in the browser is then revoked at the
  sign-in service (`POST {host}/logout` `{refreshToken}`,
  `portal.revoke_sign_in`), with the token the delete returned. One made with a
  code never is: it can share its session with the browser page that approved it, so
  revoking it would also end the person's Kiro website sign-in in that browser and every
  other machine approved from it. A browser sign-in has its own session.
  `portal.exchange_code` marks it (`BROWSER_SIGN_IN_EXTRA_KEY` in the token's `extra`,
  kept by a renewal, never sent anywhere); a sign-in stored without the mark is only
  deleted. The call runs after the local sign-out, in its own task,
  for at most `REVOKE_TIMEOUT` (5s); any failure is only logged, without the token. The
  shell command waits for it before it ends. A switch, a new sign-in over the same slot
  and the crew container's seed remove a social token without revoking it. `kirocrew kas login` on a vault that already holds a usable sign-in
  prints `Already signed in to Kiro Crew` and tells you to log out first, so from
  a shell a switch is `logout` then `login`. A check that runs between the two
  (and between a dashboard Sign out and the next sign-in) sees a sign-out, not a
  switch, and takes the sign-out column below.

**When running work notices.** Storing a new sign-in retires nothing by itself:
the dashboard's poll handler only audits it and closes relay Crew windows
(`api_kas_login_poll`). The vault is one component of the gateway's identity
fingerprint, with the sign-in marker folded in (§ Sign-in generation), so every
completed sign-in reads as an account change. The check that acts on it runs
before each dashboard chat turn claims its session (`turn_admission.py`), and
before every other session acquire, such as a channel turn, a task step, a
workflow node, a sub-agent completion or an agent cron run
(`account_identity.install_acquire_identity_check`). A dashboard Sign out also runs
the sweep at once (`_retire_runtimes_after_sign_out`). `kirocrew kas logout` runs
in another process, so it leaves the sweep to the gateway's next check (when nothing at all is left signed in, an unattended check sweeps only if its read proves that; otherwise only a dashboard chat turn sweeps). Until a
check runs, idle processes stay up on the old account and run no turn, with two
exceptions: Crew's background helper turns (chat titles and other one-shot
prompts) take the shared background process without running the check
(`session_background.py`), and the check is best-effort, so a dashboard turn
whose check raises (`account_identity.py`) and any other acquire whose check
fails or takes over 30 seconds (`session_parts/claims.py`) goes ahead on the
process it finds, which can still hold the old account.

**What the sweep does** (`retire_kiro_identity_sessions`; the mechanics are in
[session.md](session.md) § Live-children deferral):

| Holder | After a switch to another account | After a sign-out |
|---|---|---|
| Idle dashboard chat or cron session | Retired. Its native conversation pointer is dropped and its transcript is kept; its next turn starts a new agent on the new account | Retired the same way |
| Session in the middle of a turn (a reply, a cron run), and a channel member, which holds its lease for the channel's life | Not stopped. It is flagged `retire_on_identity_change` and its native conversation pointer is dropped; it finishes the turn, and its next claim replaces it | The same |
| Idle parent whose sub-agents are still running or queued | Not retired and its sub-agents are not cancelled. It is flagged, and it is retired at its own next turn, or once no sub-agent work is owed to it | Retired, and its sub-agents are cancelled |
| A sub-agent's own process | A busy one whose spawn stamp proves the old account keeps running: it is taken out of the slot new sub-agents claim and ended once idle, so a new sub-agent starts on a new process. A busy one with no stamp (a spawn whose identity read failed) stays claimable until a sweep finds it idle. After a Kiro API key replaced while it was in use (the stamp gate cannot see that), the sweep takes a busy one handed the old key out of that slot the same way, when both its spawn-time and the live account readings include the key. A busy one a launch now would sign in otherwise is taken out too (below) | Ended with an idle parent the sweep retires. The sub-agents of a parent that was mid-turn keep running while its turn lasts; the sign-out sweep stays incomplete, so the next check that sweeps after that turn retires the parent and cancels them (an unattended acquire within a minute of a pending sweep can take that sweep's result instead, and the parent's own eviction does not cancel them) |
| A sub-agent session inside its parent's own engine process | Holds that process while it runs, so retiring the parent does not end it (`hold_shared_session`) | The same, unless its parent is retired with its sub-agents cancelled |
| A sub-agent a parent starts after the change while the parent is still mid-turn, or a queued sub-agent of a deferred parent | Once the sweep has flagged the parent, the parent cannot share its process (`session_allocation_parts/companions.py` `is_session_sharing_eligible`), so the sub-agent starts on a dedicated process on the new account; one already planned onto the parent's process starts on the parent's companion process instead (`subagent_manager/run_start.py` `_create_shared_session_impl`), and one whose session opens there after the flag, or after the parent's next turn replaced the flagged parent, is ended before its first turn and opened again on the companion or the parent's new process (`subagent_manager/turn_session.py` `_start_session`). Before that, when the parent's own process can host it, it starts there with no account check of its own and uses the token that process holds, which can still be the old account's | The same; a new process finds no sign-in |
| Warm-pool processes | Discarded | Discarded |
| Crew's shared background process (helper turns such as chat titles) | When its spawn stamp proves the old account, the first account check of any kind takes it out of the slot and it is ended once idle. One with no stamp is retired by a sweep that finds it idle; until then helper turns, which run no check, can still use it. After a Kiro API key replaced while it was in use, the sweep takes a busy one handed the old key out of the slot when both its spawn-time and the live account readings include the key, and it is ended once idle or past the background drain's limits. A busy one a launch now would sign in otherwise is taken out too (below) | Taken out by the sweep when a launch now would sign it in otherwise (below), else retired by a sweep that finds it idle; until a sweep runs helper turns can still use it |

**A launch now would sign it in otherwise.** A spawn stamp cannot prove every change: a
removed key, a stored sign-in added or removed beside a saved key, and a sign-out each leave a
busy process whose stamp names no other account. The sweep therefore also asks the spawn's own
rules what a process started now would sign in with (`agent_sdk/engine_sign_in.py`
`launch_signs_in_otherwise`), and compares that with what the process's launch recorded. A busy
shared background process or sub-agent process (a task run's own among them) that differs leaves
the slot new work claims and ends once idle, and a Kiro chat process that differs takes no new
chat. A matching spawn stamp does not spare one that differs. A process started with its own
`KIRO_API_KEY`, a machine-mode process and one with no record are left alone, and an unreadable
`.env` proves nothing. When a credential is added or removed, each companion still starting is checked
under its own lock once it publishes, without holding the sweep. The knowledge base's extraction process asks the
same question.

**A process that keeps running keeps its token for a while.** The engine caches
the access token it was last served until that token's own expiry (§ Refresh) and
never receives a refresh token. When it asks again, the callback reads the vault as
it is then (`answer_from_vault`). So after a switch, a turn, a sub-agent or a cron
run that was already running continues on the old account until that cached token
expires and then asks for, and is served, the new account's token: one run can be
billed to both. How long that is depends on how much life the cached token had
left; Crew does not cut it short. What the engine does when the account changes
in the middle of a conversation has no Crew test, and the turn may fail instead:
Crew itself drops a retired session's conversation pointer because a conversation
minted under one account can be refused under another. After a sign-out the
callback answers `not signed in to Kiro Crew` instead; what the engine does with
that answer in the middle of a turn has no Crew test either.

**What replaces a retired process after a sign-out** depends on the route. On the
bundle route a new process still asks the callback and finds nothing, so a KAS
turn fails with the Kiro sign-in prompt until someone
signs in again; the failure comes at session start or at its first prompt (`acp/harness/kas.py` `resolve_spawn`, `acp/runtime_session_load.py`, § Refresh; ordinary sends are not gated,
`dashboard/kiro_readiness.py`).
Two exceptions: with `agent.kas_api_key_sign_in` on (the default) and `KIRO_API_KEY` set, the new
process signs in with the key, and new work runs on the key's account; and a bundle
engine in a pod given its host's sign-in socket is answered with the host's sign-in
(`pod_host_sign_in`: the Feature Preview, or the owner's own choice of `host_login` for
pods, `pods.host_login_allowed`). On the relay
route the spawn reads the vault (`vault_holds_identity_off_loop`), finds it empty
and spawns cli-owned, so new work runs on kiro-cli's own sign-in when kiro-cli is
signed in.

**Keeping work on one account today.** There is no per-session account. To keep a
run on the account it started on, change the sign-in only when no chat is
replying, no sub-agent, task or workflow is running and no cron job is running, and
pause cron jobs
that belong to the old account (`kirocrew cron pause <id>`) before the switch:
after an account check, every later fire and chat turn, and every sub-agent
started in a new process, runs on whatever account the vault holds then.

## Validation status

- Builder ID **device-code** flow through the vault, from a shell (`kirocrew kas login
  --provider builder_id` in an isolated data home, no kiro-cli): `RegisterClient` and
  `StartDeviceAuthorization` were accepted by the live `oidc.us-east-1.amazonaws.com`
  and the verification URL + user code were printed. The approval half (a human
  signing in to the printed URL) and the resulting `CreateToken` have NOT been run
  live; IdC and External IdP remain unit-tested only.
- Social **device-code** flow: **validated end-to-end** — a stdlib-only Python client
  (no kiro-cli) obtained a real Google `{accessToken, refreshToken, profileArn}` via
  `/oauth/device/authorization` → user browser approval → `/oauth/device/poll`. Confirms
  the portal/service accept a non-CLI caller identified only by `User-Agent: Kiro-CLI`.
- Social **loopback** flow: portal `GET /signin` accepts our params (HTTP 200) and
  renders the login page; full loopback token exchange not yet run end-to-end.
- Builder ID / IdC / External IdP: contract implemented from source and covered by unit
  tests with a mocked HTTP session; **not yet exercised against the live endpoints**.
- Unit tests: `test/test_kas_auth_store.py`, `test/test_kas_auth_device.py`,
  `test/test_kas_auth_flows.py`, `test/test_kas_auth_helpers.py`,
  `test/test_kas_auth_shape_idp.py` and `test/test_kas_auth_whoami.py` cover the
  store (perms, priority, expiry, invalid-token drops), the device state machine, SSO-OIDC
  polling, all three refresh paths + the single-flight lock + peer recovery, the
  KasAuthProvider contract (incl. the refresh-token-never-leaks assertion), PKCE/URL
  construction, shape→transport selection, external-IdP authorization/exchange, the
  vault's `whoami` document, and the bridge seam. black / isort / flake8 / mypy clean.

## Not yet done

- Live-endpoint validation of the approval and token half of Builder ID, and of IdC /
  External IdP end to end (only the social device flow is proven against the real
  service; Builder ID is proven up to the device prompt).
- The loopback flow has a dashboard driver: `POST /api/kas-login/loopback`
  (`api_kas_login_begin_loopback`) starts the PKCE loopback sign-in and returns the
  portal URL plus the polling handle. A coded 409 `loopback_unavailable` (the install
  shape does not support loopback, or every allowlisted port is busy) sends the client
  to the device flow, and so does a timeout or a failure poll answer other than
  `token_store_failed` and Company SSO's profile answers. The code screen then says why in one line chosen by the
  poll's code: `loopback_wrong_address` (the browser came back with this sign-in's
  state to a path the listener does not serve), `loopback_exchange_failed` (the code
  exchange failed, an unreachable auth service included), `account_refused` (a 401 on
  that exchange whose message links to Support: the line links there too, since only
  Support can lift it when the code does not work either) and `loopback_failed` (any
  other listener failure, such as the sign-in page returning an error) each name what
  happened in an error notice, since the browser did come back; a `loopback_timeout`,
  the 409 and the user's own "Use a code instead" keep "couldn't come back to this
  computer directly" as a status line. `POST /api/kas-login/cancel` abandons a
  pending sign-in and releases the loopback callback port at once instead of at its
  deadline. Start over re-binds that same port, so a tab of the replaced sign-in can
  come back to the new listener: a callback carrying another sign-in's `state` gets a
  "replaced by a newer one" page and changes nothing, and neither does one
  with no `state`. After a successful sign-in the listener keeps answering until the
  attempt's deadline, so a second tab gets an "already finished" page rather than the
  browser's error for a closed port. A new sign-in inside that window retires it first,
  as it does an older pending one, so it can take the same port; a sign-out does not
  cut that window short: the listener only answers pages and changes nothing.
- Wiring `KasAuthProvider` to the running engine is done through the kiro-cli relay
  (`acp/kas_host_auth.py` + the `_kiro/auth/getAccessToken` handler on
  `AcpRuntime`'s reader loop). Verified end-to-end against a real kiro-cli release
  (2.21.0, isolated `HOME` so kiro-cli's own store was empty): `kiro-cli acp
  --agent-engine v3` with no `--auth-method` → the engine's credential request is the
  first frame the host receives → host answers with a real OIDC credential →
  `initialize`, `session/new`, `session/prompt` complete with `stopReason=end_turn`
  and the model's reply (`getAccessToken_calls=1`). The no-flag shape was measured
  client-owned on 2.21.0 and 2.35.1. On 2.35.2 and later an omitted flag is
  cli-owned, and `--auth-method client` is the shape that forwards the request:
  `client` parses on 2.35.2, and on 2.37.1 and 3.0.0, signed out in an isolated
  `HOME`, `_kiro/auth/getAccessToken` is the first frame the host receives.
  `--auth-method client` with kiro-cli signed in has not been measured.
  The refused path was measured
  the same way: with the host answering every callback `-32000 "not signed in to
  Kiro Crew"`, the engine does not wedge — `initialize` and `session/new` still
  complete, it re-asks on each attempt (about twice a second; the runtime logs the
  first refusal of each reason at WARNING and the repeats at DEBUG until a callback
  is served, `_kas_host_auth_failure_logged`), and `session/prompt` fails `-32000` with its
  own "not signed in … Please sign in and retry" (`ModelRegistryUnauthenticatedError`
  / `TokenExpiredError`), which `acp/transport_errors_classification.py`'s auth-failure vocabulary now
  recognizes so the dashboard renders the sign-in prompt rather than a raw error.
  A credential the Kiro service refuses reaches Crew as KAS's fixed
  `AccessDeniedError` text, "Access denied. Please check your authentication.
  (Request ID: …)", with no status code or expiry wording; `_RE_SESSION_EXPIRED`
  carries that exact sentence, so it gets the same signed-out message (which names
  where to sign in), the `sign_in_needed` / `auth_required` tags and the request id
  after the message (`test/test_kas_access_denied_sign_in.py`).
- A Crew sign-out deletes the vault entry under the identity's refresh lock and
  retires running identity-store processes (`dashboard/handlers/kas_login.py`), so
  neither a refresh in flight nor a process holding the old access token in memory
  outlives the logout. The bundle-route model picker needs nothing from the
  sign-in service: its recording carries the vault identity fingerprint the
  producing session's request went out under, and it is served only while the
  vault still names that account, so a sign-in or sign-out from the dashboard
  or from `kirocrew kas login` / `kas logout` (`cli_kas_login.py`) turns it cold
  ([model-selection.md](../common/model-selection.md)). The dashboard drops its
  own copy as well: the sign-out (`useKiroSignOut` in
  `pages/developer/KiroSignInSources.tsx`, behind the card's Sign out and "Use
  the Kiro CLI account") and the authorized sign-in (`components/KasLoginGate.tsx`) drop the browser's
  model-list caches (`clearCachedModels`, a reset of `['available-models']`),
  because that query is otherwise refetched only when a session spawns. The
  authorized sign-in also asks for a fresh credit reading
  (`POST /api/sessions/usage/refresh`) and writes it into the top bar's
  `['kiro-usage']`, because the GET serves only the loading state while it
  refreshes and the bar's next poll is 30 s away; a 409 or refused refresh falls
  back to re-reading the GET. It re-reads the Team Crews list
  (`RELAY_VIEWER_CREWS_KEY`) at once too, which otherwise holds its signed-out
  refusal for its 60 s poll.
- The device-code screen (`DeviceWaiting`) does not open a browser. On the
  full-screen gate it shows the verification URL as a link with a labelled Copy
  link beside it, and the user code as large, selectable text with its own Copy
  code, so a host with no browser to open (a Linux desktop, a remote gateway) can
  still finish. In card chrome (Settings and the sign-in dialog) it renders
  `DeviceCodeCard` instead, whose code has no copy control (see below). A Copy that reaches no
  clipboard says Copied nowhere and shows an inline `ErrorNotice` under the steps
  ("Couldn't copy the code. Select it and copy it by hand.", or the link's form);
  the attempt keeps polling, and the next copy that works clears it.
- The dashboard surfaces that NAME the signed-in account read the vault, never
  `kiro-cli whoami`, whenever a session here runs on KAS (the main harness or a Bot,
  `crewmate_harness.kas_runs_here`, whatever the vault holds -- the usage poll's
  `_vault_owns_usage` verdict): the credit reading's `account_type`
  label and the identity door `fetch_local_identity` both come from
  `auth/bridge.vault_identity_claims`, one `resolve()` that yields the identity
  fingerprint and the token-free slot, provider and recorded start-URL claims
  together, rendered by `auth/whoami.whoami_document_for` -- the same writer
  `kirocrew kas whoami` prints -- and mapped onto the dashboard's field names by
  `dashboard/handlers/kiro_vault_identity.py`. So a Crew sign-in shows its
  provider kind and, for an Identity Center sign-in that recorded one, its portal
  host (a token stored before the start URL was recorded shows it after one
  re-login). The vault stores no e-mail: the vault-credential `GetUsageLimits`
  call sends `isEmailRequired: true`, as kiro-cli does, and the reading carries
  `userInfo.email` as `email` (the discovered-candidate path does not ask; its
  e-mail is whoami's). A 400 answer to that call is retried once without the
  flag, so a service that refuses it loses only the e-mail, not the reading. The
  identity door keeps whoami's three-way answer: `{}` (nothing to inherit) only
  for a vault `TokenStore.holds_no_identity` proves empty, `None` (unknown) for
  one that did not read or holds an entry that will not decrypt, so an unreadable
  vault never proposes the default Builder ID target to an Identity Center
  operator. Spec: learn-cron-dashboard.md, GET `/api/sessions/usage`.
- Known limit, by decision: the spawn-time probe (`auth/bridge.vault_holds_identity`)
  accepts a stored identity whose access token is live or which carries a refresh
  token; it cannot know without a network call that an issuer will reject that
  refresh token, nor does it check the local inputs a refresh needs
  (`KasToken.refresh_blocker`: stored client credentials, a token endpoint) -- a
  refresh that cannot even be attempted raises `auth/refresh.RefreshBlocked`, as
  permanent as a rejection but with no issuer asked and so no marker recorded.
  When a refresh IS refused (the issuer names a dead grant,
  `auth/refresh.RefreshRejected`; see the callback paragraph for the rule), the refresher records a token-free marker beside
  the vault (`TokenStore.mark_refresh_rejected`, cleared by any new credential
  landing in the slot), and that marker is what `kirocrew doctor` (`crew vault:`
  line), `KasLoginService.status()` (`refresh_rejected`) and the dashboard's
  Kiro sign-in card report as "sign-in expired -- sign in again". A Builder ID /
  IdC entry whose `client_secret_expires_at` has passed gets its cause on that
  doctor line ("client registration expired on <date>", verdict `cannot renew`
  until the refused refresh records the marker), since SSO-OIDC refuses the
  refresh with a bare `invalid_client`. It is not a
  `refresh_blocker`: the refresh is still attempted, so the refusal still records
  the marker the card reads. The marker does
  NOT feed the spawn decision: a lapsed Crew identity is told to the user (the
  card, and the agent's "not signed in" error row with its sign-in deep link),
  never silently handed back to whatever `kiro-cli login` holds. Automatic
  demotion to cli-owned after a persistent refresh failure is therefore not a
  gap to close but a behaviour deliberately not built. The spawn
  owner is the shared sign-in resolver's pick (RFC crew-lts-edition D4,
  `oss` order): any stored vault entry, including one whose access token has
  expired with no refresh token, and a vault that cannot be read, keeps the spawn
  Crew-owned and reports "not signed in"; only an empty vault hands it to
  kiro-cli. Removing the Crew sign-in (`kirocrew kas logout`) is how a user goes
  back to kiro-cli's. For a vault that cannot be read, doctor's `crew vault:` line
  (`auth/bridge.describe_vault_identity`) reads `sign-in vault could not be read ->
  NOT usable -- sign in again or sign out`, so the cause is not left to a log record.
  From a confined shell (an agent's shell: the sandbox hides the `kas` leaf, which on
  macOS refuses the read) a refused vault read is not that verdict: the doctor's KAS
  vault rows, the `kas auth:` row and the LTS `sign-in:` row print the
  `⏭  skipped — <file> is not readable from this shell` row instead, with no sign-in
  or sign-out remedy and no issue (`doctor_checks/confinement._crew_vault_hidden`).
- The Kiro account tab is about the account signed in to Kiro Crew. On any harness
  but Kiro CLI the card names only that sign-in and says nothing about a kiro-cli
  sign-in on the same computer, whether sessions run on it or not: with a sign-in
  stored here it shows that account, and with none it is the plain "Sign in to
  Kiro" chooser. The Credits card is then hidden too
  (`website/src/pages/developer/kiroCreditsVisibility.ts`), since its reading would
  be kiro-cli's login. A `KIRO_API_KEY` the built-in engine signs in with counts as
  Kiro Crew's sign-in there, so Credits still shows the key account's balance. Kiro Agent sessions still run on that login, and spend its
  credits, when nothing is stored here; the top bar's credits and the account
  avatar still show that login, and the Kiro Agent row on Agent Harness still says
  "Using your Kiro CLI sign-in".
- The card reads
  `GET /api/kas-login/sources` (`dashboard/handlers/kas_login_sources.py`), which sits
  on the dashboard listener behind the same token check as `GET /api/kas-login` and
  the same owner gate as `GET /api/kas-login` (`is_owner_dashboard_request`: the owner
  and Shared Crew teammates with owner rights; anyone else gets an audited 403 `owner_only`,
  or 401 `stale_session_reauth` for a session signed before the owner was configured,
  before any store read or `whoami`), and changes nothing: it reports both stores by presence
  (`lts_sign_in.stored_sign_ins`) and which of the two a new session uses. It
  compares no accounts. The answer names kiro-cli's account by its kind, its
  portal host and, for the dashboard owner only, the e-mail
  `kiro-cli whoami` reports. It
  carries no token, ARN or other identifier, and the e-mail is never logged.
  `whoami` is slow, so it runs outside the request: the first answer for a stored
  kiro-cli sign-in is `name_pending`, the reading is kept for the process against that
  stored entry, and a read that fails names nothing and sets `name_unreadable`
  (whoami answering that it names no one is not a failure). Whether kiro-cli is signed in
  comes from the store read alone, so a slow or failed `whoami` is unknown, never
  "signed out". With no vault sign-in and a kiro-cli one that the relay would run on
  (`kas_route.relay_runs_on_kiro_cli_sign_in`), `active` is `kiro_cli`. Usable follows
  the edition: on oss a stored kiro-cli sign-in counts, the presence rule the relay
  itself decides by (`kas_route.kiro_cli_signed_out`), because kiro-cli renews its own
  access token when it runs; on an LTS build its access token must be live, because
  the gate presents that token as stored and Kiro Crew never renews it. When the main harness is Kiro CLI (`agent.acp_backend` loads
  as `kiro`: a Kiro CLI pick the gateway has not moved onto KAS, so sessions start
  kiro-cli's v2 launch, which never asks Crew for a credential), the answer carries
  `kiro_cli_harness: true` and `active` follows kiro-cli's own login alone, whatever
  the vault holds. The checks run in order: a `KIRO_API_KEY` that reaches kiro-cli
  (`kas_route.kiro_cli_api_key_set`) means `kiro_cli`; a relocated kiro-cli data home
  (`agent_sdk.kas_bundle.kiro_cli_identity_store_is_relocated`, the same check as
  `kas_route.kiro_cli_signed_out`) means `unknown`, even if the fixed default store
  holds a leftover login. No redirected credential path is read. Otherwise a login
  in the default store means `kiro_cli`, an unreadable store means `unknown`, and
  `none` is returned only when `kas_route.kiro_cli_signed_out` proves it signed out;
  anything else is `unknown`. On this harness,
  the default stored login is named only when no `KIRO_API_KEY` reaches kiro-cli,
  its data home is not relocated, and the default store holds a login. An API key,
  relocated home or unknown login environment publishes no `account_type`,
  `portal_host` or `email` in `kiro_cli`, starts no `whoami` read, and leaves both
  `name_pending` and `name_unreadable` false. The notice uses its unnamed
  body, and the header does not take an account name from the `kiro-usage` cache
  when sources names none. The KAS path keeps its existing name and usage reads,
  except where nothing runs kiro-cli (`crewmate_harness.kiro_cli_outside_installation`,
  [acp-client.md](acp-client.md) § KAS bundle route): there no session runs on
  kiro-cli's sign-in, so the stored one is reported by presence only, with no
  `whoami` read and both `name_pending` and `name_unreadable` false.
  The relay check still runs on every harness and the answer reports it as
  `relay_runs_on_kiro_cli`: the Kiro Agent row on Agent Harness says "Using your Kiro
  CLI sign-in" on the Kiro CLI harness only when that is true (a configured bundle,
  say, makes it false and the row says "Not signed in"). The
  card then says the agents run as the Kiro CLI account, that only Kiro Agent uses a
  sign-in made on the card, and links to Agent Harness to switch; with kiro-cli
  signed out it says the agents cannot start, leads with choosing Kiro Agent (the
  dashboard way forward, which runs on the card's sign-in) and names `kiro-cli login`
  second, since the dashboard has no control that signs kiro-cli in. On that harness,
  with nothing stored here, the header names the kiro-cli account and the Credits
  card shows its reading. A `name_unreadable` answer renders an error notice
  beside the notice; the sign-in status and controls stay as they are. A kiro-cli
  store that cannot be read answers `kiro_cli.stored: null` (`false` means none is
  stored); the card then shows a "could not check the Kiro CLI sign-in" error of its
  own, whatever the vault holds, and never calls kiro-cli signed out. The card
  re-reads sources every 2 s while `name_pending` and every 60 s after, so a
  `kiro-cli login` or a sign-in finished elsewhere shows without a reload, and it
  re-reads on every completed sign-in, including a switch that leaves the status
  unchanged and a completion found during cancellation. A failed sources request
  renders an error notice without disabling sign-in controls.
  `lts_sign_in.same_account` drives the one oss log warning when the vault and
  kiro-cli hold different accounts, so a Builder ID in the vault beside another
  kiro-cli account is warned about too; the LTS refusal still needs two profile
  ARNs that differ. The spawn-time probe (`auth/bridge.vault_holds_identity`,
  through `lts_sign_in.vault_selection`) runs that check only with `warn=True`
  beside a vault entry; a `warn=False` probe (the usage poll among them) reads no
  kiro-cli store.
- The product entry point for the flow is the **Kiro sign-in** card, the whole
  Settings > Kiro account tab (settings tab key `kiro-account`,
  `website/src/pages/developer/KiroSignInCard.tsx`). The tab shows on every
  harness while the build offers Kiro sign-in, and is hidden when the build's
  `agent.acp_backend` choices do not list KAS (`useKiroSignInOffered`, the tab
  filter in `website/src/pages/SettingsPage.tsx`). The Kiro Agent row of the
  Agent Harness tab keeps one status line and a link to the tab. The card embeds
  the same views `KasLoginGate` renders (`KasLoginEmbedded`, card chrome instead
  of the scrim + aside door; in that chrome the provider choices are
  outlined and sit in a two-column grid, none accent-filled, because the detail's
  own primary button is "Use {{name}}", from
  `components.kiroPrerequisiteGate.use_agent`; in both chromes every provider
  choice is a plain button with no caption under it). The tab is one centered
  column (the tab sets `ownHeader` on its `SidePanelTab`, so `SidePanelLayout`
  draws no title row and the column's own header is the page title) that shows
  only what the state needs. Signed out: the Kiro ghost (`LookingGhost`, whose
  eyes follow the pointer on desktop and stay still on a phone and under reduced
  motion), "Sign in to Kiro", one line, and the choices in a column at most
  320 px wide; the Credits card only when there is a real reading (sessions on
  kiro-cli's own login still have a balance). Signed in: an account header (initials avatar,
  the account's name as the title -- an e-mail blurred by default beside the
  account popup's show/hide toggle -- "Signed in with <provider>", Switch
  account and Sign out, neither red; gray placeholders while the name may still
  arrive with the `['kiro-usage']` reading, `useSignedInAccount().pending`), then
  the Credits card (`KiroCreditsCard`), whose no-reading state is one gray line
  with a small Refresh; the card names the account itself unless the header
  already does. A lapsed sign-in says so in the header, with Sign in
  again as its one filled button, and the Credits card shows only for a real
  reading. A live sign-in with no refresh token says, in one muted line, that it
  cannot renew itself. A company sign-in (IAM Identity Center or External IdP)
  says in one muted line which AWS account and Region its Kiro profile is set up
  in: `GET /api/kas-login`'s `profile` (`control_plane.profile_location` of the
  stored profile ARN; `null` for a social or Builder ID sign-in, whose profile is
  Kiro's own). Never the ARN, never a token. It is
  reachable from the chat error row an `AcpAuthRequired` turn produces
  (`chat_utils.AUTH_REQUIRED_KIND` → "Sign in to Kiro", navigating to
  `KIRO_SIGN_IN_PATH` = `/settings/kiro-account?highlight=key:kiro-sign-in`
  with the colon percent-encoded, from `pages/developer/kiroSignInLink.ts`,
  whose `highlight` rings the card through the `useSettingHighlight` hook
  SettingsPage mounts; the card's older home, `/developer?tab=agent-backend`,
  is forwarded there by the `/developer` redirect, and old Agent Harness sign-in
  links by SettingsPage, with the `highlight` kept) and from the KAS remedy
  strings in `agent_sdk/host_auth.py`. Once the sign-in works (`/api/kas-login`
  reads authenticated, not `expired` and not `signInLapsed`, from a read taken
  after the row appeared), the chat page's newest error row, when it is an
  `auth_required` row naming this sign-in (notice `kas_signed_out`; the launcher
  form naming `kiro-cli login` and the relay's `kiro_cli_sign_in` row do not), no
  request was sent after it and its turn can be resumed, keeps its Sign in
  button and offers Resume on its own row under it, its line reading
  "Signed in to Kiro — resume to send your message again.", so the
  failed turn reruns in the same chat instead of being typed again; a later read
  that fails withdraws Resume, so the row returns to its signed-out shape. The row
  re-reads the status every minute while it stands, so a frame signed in from
  another window gains Resume too. The button
  stays because the status can read signed in while the engine still refuses the
  token (a revoked session). Embed and popout, which carry no button, offer
  Resume alone; a pane's row is unchanged. When that read fails, the popout
  and embed frames (`/popout/*`, `/embed/*`), which mount no app-level sign-in
  notice, show it on the row (an `ErrorNotice`
  with no agent hand-off, since the agent runs as the sign-in the row says
  failed), except a failure while the dashboard is offline, which the offline
  state already reports (`useOutageFailure`, as the app-level notice does); the
  dashboard window, a chat embedded in one of its pages (an artifact's companion
  chat) included, leaves it to that app-level notice, which reads the same
  endpoint. A read refused as `owner_only` (a caller who is not the owner) is shown
  in no frame and is not polled again, so that caller's row never gains Resume; the
  composer's Resume, or sending the message again, still reruns the turn.
  Its intro sentence says Kiro Agent and
  other Kiro features run as this account whichever harness is picked. It is deliberately NOT on Settings >
  Overview: a provider chooser on the landing page read as a required step to
  every user, first-run installs included. Overview links to it from its health
  line only, and only while the main agent runs on KAS and cannot reply for want
  of a working sign-in (`kasAgentsSignedOut` in `pages/OverviewPage.tsx`: a
  stored sign-in not `usable` or refused (`signInLapsed`); or none stored
  while `GET /api/kas-bundle` says `chat_needs_sign_in`, the gateway's own
  verdict described under "The chat asks before a message fails" below, so a
  relay that kiro-cli's own login starts reads healthy). The line then reads
  "Kiro sign-in needed: agents can't reply" beside a warning dot, with an
  "Open sign-in settings" link to `KIRO_SIGN_IN_PATH`, instead of "All systems
  running". Settings search finds it by "sign
  out" and "switch account". The full-screen `KasLoginGate` form is mounted only
  by the LTS sign-in-only gateway and the first-run hold below.
- **One sign-in flow, many places.** The flow's state and actions (status read,
  begin loopback or device code, poll, the loopback-to-device fallback, cancel and
  its settle, the landed result) live in `website/src/hooks/useKasLogin.ts`
  (`useKasLoginFlow`, plus `useKasLoginStatus` and `KAS_LOGIN_STATUS_KEY`, the one
  `['kas-login']` cache entry every surface reads). `KasLoginGate.tsx` only renders
  it, in gate chrome (`KasLoginGate`, onboarding's organisation-only door) or card
  chrome (`KasLoginEmbedded`). Its shared content is `KiroSignInFlow` in
  `components/KiroSignInDialog.tsx`. Settings > Kiro account shows it in the card
  while signed out: the choices and the device-code screen sit in place, with no
  Sign in button and no dialog. The card keeps that one flow mounted when a
  sign-in lands and renders its signed-in summary through the flow's
  authenticated slot, so the landed result settles before the summary shows. Every other surface opens it in one dialog,
  `KiroSignInDialog`, which only wraps that content: the card's Switch account and
  Sign in again, the app-level notice, the chat's `KiroSignInPrompt` and the chat's
  signed-out rows. A flow that goes away (a closed dialog, a left page) while a
  begin request is still in flight cancels the login that request returns and
  opens no browser tab for it.
  In both places the choices are Google, GitHub and AWS Builder ID with their
  marks (`assets/google-mark.svg`, `assets/aws-mark.svg`, the shipped GitHub mark),
  then "or", then company SSO and, where a loopback sign-in can land, the
  organization (external IdP) choice after it. Its device-code screen (`DeviceCodeCard`, card
  chrome) is ONE component in both hosts: a heading ("Finish in your browser")
  and a one-line hint, a full-width "Open sign-in page" button, a "Copy link" text
  button under it, the code in a box the same width with no copy control (it is
  only compared by eye, never typed), and one waiting line with the expiry. The
  host takes the way back to the choices through `SignInBackContext`: the dialog
  puts it in its header as a back arrow, Settings as "Use another way" above the
  screen. The screen sets and clears that slot in layout effects, so the host's
  header and back control change in the same paint as the screen, never one
  frame later with the chooser's header. The one difference between the hosts is the slot's `ownsHeading`:
  Settings sets it, because its centered header already says "Finish in your
  browser" with its own hint, so the screen leaves its heading out; the dialog,
  whose header says "Sign in to Kiro", leaves it unset and the screen draws it.
- **The chat asks before a message fails.** `KiroSignInPrompt`, above the
  composer (`ComposerDockView`), shows one line and a Sign in button that opens
  `KiroSignInDialog` while
  `GET /api/kas-bundle` says `chat_needs_sign_in` (the install reply carries it
  too, because the dashboard stores both in one cache entry). The gateway decides it
  (`dashboard/handlers/kas_bundle._chat_needs_sign_in`): true only for a caller who
  passes the owner gate (`is_owner_dashboard_request`, a Shared Crew teammate
  included, since it is the Crew's state that Overview's health and the tour read too),
  with KAS as `agent.acp_backend`, when `acp/kas_route.bundle_route_lacks_sign_in`
  finds the next spawn on the bundle route and no usable Crew sign-in, never in KAS
  machine mode, whose engine reads the host's token file; false when any of that
  cannot be worked out. A relay that kiro-cli's own login starts never
  gets the prompt, also when a sign-in would move new chats to the built-in
  engine (`sign_in_moves_to_engine`): Settings offers that sign-in.
  `sign_in_moves_to_engine` is the machine owner's alone
  (`is_host_owner_dashboard_request`), since it feeds only sign-in offers; a
  teammate's prompt strip shows `components.kasLogin.crew_owner_only` in place of
  Sign in.
  When the same reply says `api_key_ignored` (a `KIRO_API_KEY` is set and the
  engine is started without it), the strip also shows the line Settings shows
  (`ApiKeyIgnoredText` in `pages/developer/KiroSignInSources.tsx`): set
  `agent.kas_api_key_sign_in` to true and restart, since the dialog has no way to
  enter a key (Settings > Kiro account has the form).
  It leaves as soon as the shared status reads authenticated.
- **First run offers the full-screen sign-in, with a Skip.** On a page load whose
  first resolved `GET /api/kiro-prerequisite` (one the LTS paths do not answer with
  their own screen) reported `initial_setup_complete: false`, `KiroPrerequisiteGate`
  renders every admission through `FirstRunSignInHold`
  (`website/src/components/FirstRunSignInHold.tsx`), which reads that same
  `chat_needs_sign_in` and, while it is true, shows `KasLoginGate` with a **Skip
  for now** over the app, which stays mounted and hidden behind it. It reads the
  field when the gate first renders the app from a resolved status with the agent
  known, and decides only from an answer fetched from then on, never one cached
  while a setup screen was up. The first-run reading is latched for the load, so
  the gate's own marker write does not drop it, and a returning user is never
  held, signed out or not: the prompt above stays their way in. The hold lets go,
  for the rest of the load, on a stored sign-in, on a sign-in status that cannot
  be read at all, on Skip, on a `false` answer, or once `useViewerIsNotOwner` says
  the viewer is a Shared Crew teammate, who is never held; a failed `GET /api/kas-bundle`
  holds nothing. The app stays mounted in every pass, its own tree and its local
  overlay container hidden while held (`useFirstRunSignInHeld`), so what the user
  entered before the answer (an unsaved onboarding answer, say) is still there
  after a Skip or a sign-in. Skip saves nothing: no config key, no browser flag.
  While `chat_needs_sign_in` is true the tour's last card
  (`components.onboardingFlow.pop_chat_body_sign_in_first`) names Settings → Kiro
  account instead of saying the agent is ready; with the built-in engine on it
  says "Almost ready" and points at the one sign-in strip above the message box
  (`pop_chat_body_almost_ready`). Decision:
  [2026-11-13](../../decisions/2026-11-13-first-run-offers-the-kiro-sign-in-with-a-skip.md).
- **With the built-in engine on, first run asks for a harness first.** When that
  same read says the built-in engine is on (`engine_choice: "engine"` on
  `GET /api/kas-bundle`, always so, since every KAS spawn runs Crew's own
  engine) and the caller may do setup (`setup_allowed`), the hold shows
  `FirstRunHarnessSetup` instead of `KasLoginGate` (a Shared Crew teammate, who
  passes `setup_allowed`, is never held there either). Its first screen carries the
  shared `KiroSignInFlow` choices inline; a sign-in that lands there saves the
  built-in harness, then "You're all set" (with a sign-in already stored, one
  "Continue with Kiro" does the same). With Kiro CLI installed and signed in, a
  "Continue with Kiro CLI" saves it in one click. "Bring your harness" shows one line
  naming what only a Kiro sign-in gives (the built-in harness and Kiro models,
  the rows of `KiroAccountUnlocks`), then one list: Kiro CLI first and always
  listed, with its install command while it is missing and Continue off while it
  is picked, then the rest, from the same `harnessList` and `HarnessPickerList`
  Settings > Agent Harness uses, so a harness the deployment's policy denies
  gets no row. The list starts on a harness saved before the first chat (the
  saved `agent.acp_backend`, when it has a row there), else on Kiro CLI when it
  can run, else on nothing. Back returns to the first screen. Where the built-in harness cannot
  run here (`host_unsupported`, whose text replaces that line) or KAS is denied
  (then Kiro CLI is saved as itself), the step opens on the list with no Back.
  The pick is saved with the keys
  Settings writes (`agent.acp_backend`, and `agent.kas_bundle`, which the gateway
  ignores); no chat exists yet, so there is no restart prompt.
  As in Settings, a 503 `setup_marker_write_failed` on a harness saved as itself
  (saved, first-run setup not recorded) shows the server's message on the list,
  not "Couldn't save"; a two-key save it stops keeps "Couldn't save", since its
  second key was never written. Every save re-reads `/api/acp-backends`.
  A failed save stays on its screen with its error, naming the button that
  retries it, and neither the pick nor the screen can change while it saves ("Set up later" included); a picked harness that is not usable yet gets Check again.
  "You're all set" centers the ghost under one burst of confetti
  (`FirstRunConfetti`): it plays once and ends still, throws the same pieces
  every time, uses theme colours only, and renders nothing under
  `prefers-reduced-motion`. Kiro CLI picked here gets no Kiro Crew sign-in offer
  on "You're all set": the person chose it. "Set up later" admits as Skip does. With the engine off, the hold is exactly
  the sign-in above. Until the hold has decided (status or agent unknown on a
  browser that never finished setup, or the read in flight) the app stays hidden
  once an early read, under its own query key, says the engine is on, for at
  most 4 s; off, unreadable or not answered yet, the app paints as on main. Nor is it
  hidden for that wait once the session list names a chat that holds a message
  (`useHomeInUse` in `KiroPrerequisiteHomeInUse.ts`): the gateway counts such a home
  as set up when it starts, and its chat is on screen by then. A setup screen the
  gateway still asks for replaces the app as before (the chat was written on a host
  whose setup never finished, and the gateway has not started again since).
  In every home first run's own chapters wait from the page's first render until the
  hold has decided, for at most 30 s (`SetupUndecidedContext`, read by
  `shell/boot/firstRun.tsx`): longer than the app stays hidden, because a slow
  computer answers only after 5 to 9 s on its first start. Their flags come with
  `/api/theme/boot`, which the page asks for before its code loads, so they are there
  before any of the hold's reads: the settings import opened on them would paint and
  then vanish under the step. In a browser that never finished setup the reads the gate
  decides on (status, config, harness probe, both engine reads) and the sign-in status
  its setup screen shows go out with the first screen's reads and ahead of the others
  (`setupRead` in `api/setupRead.ts`).
  Decisions:
  [2026-11-24](../../decisions/2026-11-24-first-run-asks-for-a-harness-when-the-built-in-engine-is-on.md),
  [2026-11-25](../../decisions/2026-11-25-first-run-offers-the-kiro-sign-in-or-bring-your-harness-when-the-built-in-engine-is-on.md),
  [2026-11-29](../../decisions/2026-11-29-first-run-bring-your-harness-starts-on-a-harness-saved-before-the-first-chat.md).
- **A signed-out chat names every sign-in that can fix it.** The row follows
  where the turn ran, read from the route the last KAS spawn recorded
  (`kas_route.last_spawn_route`); which sign-in the relay draws is unchanged.
  - The Kiro CLI harness on its own launch (no relay) is tagged `kiro_cli_sign_in`
    (`AcpError.kiro_cli_sign_in`, row kind `chat_utils_injected_rows.KIRO_CLI_SIGN_IN_KIND`)
    and never `auth_required`: only kiro-cli's own sign-in fixes it.
  - kiro-cli's relay, from a KAS pick or a stored Kiro CLI pick, runs on Crew's
    sign-in when the vault holds one and on kiro-cli's otherwise (on kiro-cli 3.x;
    an older kiro-cli takes its own only). Its `auth_required` error becomes a
    `kiro_cli_sign_in` row with `crew_sign_in: true`
    (`agent_sdk.kas_bundle.last_relay_takes_crew_sign_in`), keeping its `kas_signed_out`
    notice. A relay pinned to kiro-cli's launcher that Crew's vault does not answer
    runs on kiro-cli's sign-in alone, so its row leaves `crew_sign_in` out.
  - The bundle route keeps `auth_required` and Crew's Sign in button alone.
  - Any other harness that reports itself signed out
    (`llm_helpers.acp_error_needs_sign_in`) gets the row kind `sign_in_required`
    (`chat_utils_injected_rows.SIGN_IN_REQUIRED_KIND`), so a consumer can tell a
    sign-in stop from other errors without matching the prose. The dashboard draws
    it as a plain error row with the harness's own remedy, as before.

  The dashboard draws the `kiro_cli_sign_in` row as one line and the welcome
  screen's two labelled commands with copy buttons
  (`components/KiroCliSignInCommands.tsx`, shared with `KiroPrerequisiteGate`) and
  its Check sign-in again, read through the welcome screen's own status hook
  (`hooks/useKiroPrerequisite.ts`, `GET /api/kiro-prerequisite`); the commands show
  only while it says kiro-cli is installed and not signed in. With `crew_sign_in` the
  row adds the Sign in button that opens `KiroSignInDialog`, beside Check sign-in
  again, whatever the cached kiro-cli status says. The row never renders nothing: it is the
  failed turn's record, and the status is only re-probed at boot and on Check
  again, so a status that cannot name the commands or still reads signed in keeps
  the row's own text, with Check sign-in again where kiro-cli is installed.
  Once the row's own Check sign-in again reads kiro-cli installed and signed in, the
  row is one line in place of its text and buttons: signed in, send the message
  again. The turn is not re-sent for the person. With `crew_sign_in` the outlined
  "Use the Kiro Crew sign-in" button (a teammate's owner notice) stays under that
  line, since the sign-in that failed may be Kiro Crew's own. The line appears inside
  a polite live region the row keeps mounted, so a screen reader announces it.
  A Check sign-in again that fails keeps the last answer and shows an inline
  `ErrorNotice` saying the check did not run.
  The request id behind the strip's copy button is shown as selectable text in an
  inline `ErrorNotice` when the copy fails.
  The kiro-cli row reads and acts on this gateway's own sign-in, so only a surface
  that offers it (the transcript's `onOpenSignIn`) draws it; a crew window showing a
  peer's row keeps the row's own text. Every surface withholds that row's Continue,
  as for `auth_required`: resuming meets the same signed-out wall.
- An unfinished sign-in is said in plain words. The loopback wait screen opens the
  portal tab with `noopener`, so the page cannot tell a closed or blocked tab from
  a slow one; after 30 s it says the sign-in has not finished and offers Start
  over in that notice (a tab that never appeared is the "Open the sign-in page
  again" button's case). Start over, there and on the failure screen, cancels the
  attempt (`POST /api/kas-login/cancel`, settled before anything new starts) and
  begins a new one for the same provider on the same transport, Company SSO's
  start URL and region included. During an account switch the old credential is
  still stored after the cancel, so only a changed `identity` or `expires_at`
  between a status read taken right before the cancel and one after it counts as
  the attempt having landed (a cached read can predate a token refresh, which
  moves `expires_at` too). An attempt still pending when a status read says
  signed in with no switch running (another tab or the CLI finished first) is
  dropped, then cancelled through the same settle, so its poll stops. When that
  cancel does not settle, the signed-in view says so with a notice that offers
  Try again. "Use a different sign-in" is the smaller link back to the chooser.
  The code screen shows when the code stops working, from the begin answer's
  `expires_at`. A poll the gateway never answered (a fetch rejection, or a
  502/503/504 with no `code`, from a fronting proxy: a restart or a dropped link,
  `api/queryClient.ts` `isUnansweredRead`) ends on the failure screen with a
  sentence saying the connection to Kiro Crew was lost and to start over, never
  the browser's "Failed to fetch"; a coded answer, such as the poll's 502
  `auth_service_unreachable`, keeps its own text, except `proxy_unsupported`, which
  has its own sentence.
- The persistent signal for a lapsed sign-in is the app-level **Kiro sign-in
  notice** (`website/src/components/KiroSignInNotice.tsx`, mounted in `App.tsx`
  above every route beside `CrashReportNotice`), because the card above lives on
  a page nobody keeps open. It is a banner, not a top-bar control: the top bar's
  action groups are at the two-control cap. It renders only while
  something runs on KAS (`kasInUse`) or the build offers Kiro sign-in
  (`useKiroSignInOffered`), a sign-in is stored, and the card's own verdict
  (`signInLapsed` in `pages/developer/kiroSignInState.ts`, shared by both:
  `!usable || refresh_rejected`) calls it lapsed; it is hidden on Settings >
  Kiro account itself, where the card shows the same state. A key serving chats does
  not suppress a stored account's lapse: the notice keeps its Sign in action for
  account features such as Remote Crews, says chats still use the API key, and keeps
  the agent hand-off because the key can serve it. With no lapse it stays hidden.
  Every lapsed shape
  it draws is an `ErrorNotice` with the agent hand-off, a "Sign in" button that
  opens the shared sign-in dialog (`KiroSignInDialog`) and dismiss, so an expiry with nothing to renew it and a renewal Kiro
  refused read at the same weight (in both the agents' credential requests are
  refused, or will be). Once the access token is `expired`, either cause shows
  the same two lines and no cause: "Sign-in expired." and "Sign in again to
  resume sessions and agent work.", or, where nothing runs on KAS (`kasInUse`
  false, so only the features that use the Kiro account stop), "Sign in again
  to use features that need your Kiro account."; the Settings card's lapsed
  summary says the same and shows no reason line. Because the renewal tick only
  asks Kiro inside the refresh margin, a refusal is usually recorded on a token
  that is already `expired` (while `usable` stays true, since a refresh token is
  stored); only a refusal on a token outside the margin keeps its own "Kiro
  refused to renew your sign-in" title, saying the agents (or Bots, or account
  features) will stop. The button opens that dialog over the current page, which is not left,
  so the page's leave guard is not asked; dismissing hides the notice for the current cause
  and whether chats use the API key until the page reloads. A refusal that has since expired,
  or chats no longer using the key, shows the notice again. A
  failed status read, on a gateway that runs KAS or offers Kiro sign-in,
  renders the same way under "We could not
  check sign-in status", with a plain-language line saying to sign in again
  if the sign-in stopped working or to ask the agent (the
  server's error goes to the hand-off, not the visible text), since the
  sign-in then goes unchecked. A read refused as `owner_only` (a caller who is not
  the owner, see Security invariants) is not a failure: the client does not journal
  it on the status or the sources read, neither read polls it again, the notice
  shows nothing, and the Settings card, the sign-in dialog and the Kiro account popup
  show `components.kasLogin.owner_only` in place of the sign-in choices or an error.
  A Shared Crew teammate (`useViewerIsNotOwner`) reads the status but is not offered
  a sign-in: the card and the dialog show `components.kasLogin.crew_owner_only` ("Only
  the Crew's owner can sign this Crew in to Kiro or out of it.") in place of the
  choices and of Sign in again, Switch account and Sign out (the account line and
  `CrewAccountNote` stay), the lapsed notice and the sign-in strip (`KiroSignInStrip`:
  a failed turn's and the composer prompt's) show it in place of their Sign in, the
  card's signed-out heading and the strip's sign-in title read
  `components.kasLogin.crew_signed_out` ("This Crew isn't signed in to Kiro"), the
  kiro-cli row shows the notice in place of its Kiro Crew sign-in, the lapsed notice,
  the lapsed card, the unlocks card's lapsed rows, a failed status read's notice and the
  unreadable Kiro Crew store's hint read
  `components.kasLogin.crew_ask_owner` ("Ask the Crew's owner to
  sign this Crew in again.") in place of their "Sign in again" line, the card's
  kiro-cli, KIRO_API_KEY and signed-out Kiro CLI harness lines end before their
  sentences about signing in here (`*_teammate` keys), the card drops its
  no-refresh line, the kiro-cli relay row reads `components.kasLogin.crew_signed_out`
  in place of the turn's text and shows them no terminal commands, the first-run hold never
  holds them, the top bar's **Sign in to Kiro** segment and the phone drawer's row
  do not show (`kiroUsageReadout`), and the popup's link only names the Kiro account
  page.
  A failed status read is not re-read when another `useKasLoginStatus` reader mounts
  (`retryOnMount: false`): it stays on its error and Check again until the next poll,
  since re-reading on mount, with the card swapping its spinner for the sign-in flow
  (a new reader), would loop between the two.
  A config read that fails before any good read
  shows "Could not read the dashboard settings" with the hand-off and no
  sign-in button or sign-in claim: it cannot say whether KAS runs the agents,
  and kiro-cli and Claude have no Kiro sign-in. It stays hidden while the
  gateway is offline or asks for a token, since the offline capsule and the
  token banner already name that cause and its fix. Off KAS, a config-schema
  read that fails with no answer (so nothing says whether the build offers the
  sign-in) shows the same notice under the same guards, rather than leaving the
  sign-in unchecked in silence. A failure after a good read
  shows nothing, since the query keeps that read's backend, so a KAS gateway
  goes on reading the status. If the notice itself fails to load or render,
  its error boundary shows "Part of the dashboard could not load" with the
  hand-off (`KiroSignInNoticeFallback`, outside the notice's lazy chunk). It
  reads the same
  token-free `GET /api/kas-login` status under the same `['kas-login']` query
  key the card and flow use, polling once a minute only on a KAS gateway
  (another backend never reads it), so the refusal marker the renewal tick
  records shows on the next read and a new sign-in or a successful renewal
  clears it.
