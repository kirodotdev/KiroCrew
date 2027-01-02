# Model selection: never hardcode a model id

Never hardcode a model id (`claude-*`, `opus*`, `sonnet*`, `haiku*`, `gpt-*`,
`fable*`) as a default or a fallback. Accounts differ in entitlement and even
`"auto"` is not served in every partition, so a hardcoded id fails at runtime — and
silently, until the first prompt — for anyone not entitled to it.

This spec covers **choosing** a model before the wire. What happens when a model that
was already chosen stops working mid-session is
[model-fallback.md](../modules/model-fallback.md).

## The default is `"auto"`

`agent.model` defaults to `"auto"` in `config/defaults.json`. Do not replace it with a
concrete model. `"auto"` is validated like any other id and is not assumed usable: a
partition that does not serve it makes it as unusable as any other unentitled id.

## Model-name format

The shared spawn, task-batch, cron and session model-name validator accepts an
alphanumeric first character followed by alphanumerics, dots, underscores or
hyphens, optionally ending in one nonempty bracketed qualifier using those same
characters. It also accepts a provider-qualified id, the spelling a backend that
resolves its model from its advertised list uses (OpenCode, Pi): two or more
such segments joined by `/` (`provider/model`, `provider/org/model`), with an
optional `:tag` on the last segment (`ollama/qwen3:8b`), at most 256
characters, the bound `model_registry` keeps on an advertised id. It also
accepts the Bedrock model ARN Claude Code on Bedrock advertises
(`arn:aws:bedrock:<region>:<account>:inference-profile/<id>[1m]`), under the
same 256-character bound, as `BEDROCK_MODEL_ARN_PATTERN` spells it: anchored
piece by piece, never `arn:.*`. The `aws` partition (`aws-cn`, `aws-us-gov`,
`aws-eusc` and the like), the `bedrock` service, a lowercase region, a
12-digit ASCII account (empty only for a `foundation-model`, which has none),
one of `inference-profile`, `application-inference-profile` and
`foundation-model`, and one resource id in the model-segment charset with up to
two `:version` parts (`-v2:0`, `-v2:1:200k`) and the `[1m]` window suffix. Every
segment starts with an alphanumeric, so an id is never an option flag, an
absolute path or a `.`/`..` hop. Empty segments (the foundation model's empty
account aside), a colon anywhere but a trailing tag or an ARN's own fields,
whitespace, control characters (a trailing newline included) and
shell metacharacters are rejected, and so are empty, unbalanced, nested,
repeated or non-trailing bracket qualifiers, another service or resource type,
an uppercase region and a Unicode digit. The existing field length limit
still applies. This format check does not establish entitlement or alter the
separate `MODEL_ID_RE` grammar (the check `AcpRuntime` applies to a `model=`
argument) or ACP
runtime validation. The Settings model pins (`_MODEL_PIN_PATTERN`) build their
qualified and ARN branches from the same `QUALIFIED_MODEL_PATTERN` and
`BEDROCK_MODEL_ARN_PATTERN`, so a picker cannot offer an id one boundary
refuses and a sibling accepts, and a saved `agent.role_models.subagent_light`
pin passes the re-check a light spawn runs on it.

`POST /api/spawn` also checks a qualified id against the backend the request
names (each `spawn_run` batch entry is its own request). A backend that does not
resolve its model from an advertised list refuses it, unless it takes its model
at launch (Strands, whose qualified ids are `<provider>/<model>`) and the id is
its own: such a backend takes it, as `GET /api/models` lists it, and the list
check below applies to it too. An id is Strands' own unless
`strands_model_is_foreign` reads it as another harness's, the id its launch
would drop; such an id gets the same refusal as on any backend that does not
take qualified ids.
Once the named backend has advertised a list, read the way `GET /api/models`
reads it (the newest live session, else the namespace cache), an id missing
from it is refused too. Both
refusals answer HTTP 400 with the `model_unavailable` code the chat model switch
already uses; an empty list cannot be checked and is trusted.
Bare and bracketed names get no membership gate. A request that names no backend
(a continuation runs where the original ran), a cron job, a CLI call and a session
are judged on shape alone, because none of them names a backend when it is
validated.

## Resolve, don't guess

For a model chosen on the caller's behalf — background one-liners, tips, inherited or
cold-start applies — route through
`acp.client.resolve_usable_model(preferred, advertised)`. It answers with a served id,
or `"auto"` only when the backend advertises it, or `""` meaning **inherit the
session's served backend default**. Returning `""` rather than substituting a guess is
the whole point: the wire never receives a model the partition does not serve.

These behaviours of the resolver are worth knowing before writing a call site:

- An **unknown or empty advertised set** means entitlement is unknowable. `"auto"`
  degrades to `""` because it cannot be verified, while a concrete caller-supplied id
  is trusted because there is nothing to check it against.
- A persisted pin can carry a stale `<namespace>::<bare-id>` qualifier while the
  session advertises the bare id. The resolver retries the miss through
  `resolve_pin_spelling` and puts the **advertised** spelling on the wire, not the
  caller's, because the qualified spelling is one the backend never advertised.
- `resolve_pin_spelling` never folds a pin onto a different reasoning-effort
  suffix: a pin's effort half must match the advertised id's.
- A wire site passes the harness it is sending to (`backend=` on
  `resolve_usable_model`, or `resolve_pin_spelling_on` in `acp/runtime_models.py`).
  On an `ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS` harness, a pin the fold could not
  resolve widens to the bare model half, never for a `[1m]` window pin. A caller
  not choosing a wire spelling leaves `backend` empty and keeps the plain fold.

`run_bg_oneliner` adds a one-shot reactive retry on a wire rejection as a backstop.
Treat it as a backstop, not as permission to skip the resolver.

### `""` only inherits a *served* default

`""` promises the session's **served** backend default, and the backend does not
always keep that promise on its own: `session/new` can answer with a
`currentModelId` the account is not entitled to (the classic case is `auto` on a
partition that does not serve it), and the first prompt then fails with "no access
to model". `acp.client.pick_served_default(current, advertised)` closes that gap:
given the backend's current id and its advertised list it returns `""` when the
current id is served (or the list is unknown), otherwise `"auto"` if advertised,
otherwise the first served id. `AcpClient._ensure_served_default` and
`AcpSessionHandle.ensure_served_default` run it on every inherit exit of the
startup model apply and `session/set_model` the pick, correcting only the wire
(`_resolved_model_id`); the session's intent (`_model` as `""`/`"auto"`) is left
alone so the warm-pool re-apply and the slot backfill still read "inherit". The
dashboard carries the corrected id as the slot's `served_model` so the composer
chip names the model a turn will run on instead of `auto`.

A pooled session is checked a second time when `session/set_mode` activates an
agent. kiro-cli puts the session on the model the activated agent's spec pins,
which undoes the first check, and `agent.model` is copied into `kirocrew.json`, so
an unentitled global default reaches the wire this way. `set_mode` answers `{}`;
kiro-cli reports the applied model only in the `_kiro.dev/agent/switched` frame it
sends before that answer (`{"agentName", "previousAgentName", "model", ...}`, seen
on kiro-cli 2.29.1). The reader loop records that `model` per session
(`AcpRuntime._note_switched_model`), and `AcpRuntime._served_default_after_mode`
passes it to `ensure_served_default(activated_model=...)`, which judges it instead
of the stale `session/new` id. The record is cleared before each start-path
`set_mode`, so only that activation's frame counts. The spec file is not read
again: it can change after kiro-cli read it, and only the host knows which copy of
the agent it loaded. No frame, or a frame without a model, is no evidence and
changes nothing. Both `create_session` and `load_session` run it.

The non-pooled `AcpClient._initialize_session` kiro branch sends `set_mode` without
waiting for its answer, so it judges the frame wherever it is read instead.
`_note_agent_switched` records the `model` of the first agent/switched frame after
that `set_mode`, read by the start drain or inside a later prompt, unless a
`session/set_model` went out in between (the session runs that model instead). The
record is judged by `_judge_activated_model`: after the start drain, and in
`ensure_ready` before the next prompt when the frame came later. A served model is
adopted as `_resolved_model_id` with no write; an unserved one goes through
`_ensure_served_default`. Any `session/set_model` write drops a pending record.

A live pooled session switched with `AcpSessionHandle.set_mode` is judged the same
way. The handle clears the runtime's record for the session before sending, and each
`_run_turn` takes the recorded model (`AcpRuntime.take_switched_model`) before the
turn starts and passes it to `ensure_served_default(activated_model=...)`. A frame
not yet read is looked for again at the following turn; a `set_model` that lands
first ends the wait, since the session runs that model.

KAS sends no `models` object; its list is only the `configOptions` `model`
select, and it defaults a new session to `auto`. On engines 0.66.117 to 0.66.127 the
`session/new` answer carries no `model` select: the engine sends it in a
`config_option_update` about 0.3 s later. Engine 0.66.157 (measured) puts the select
in the answer too and still sends the update, so the wait below has nothing to wait
for. Engine 0.66.173 (measured) again sends it only in the update. A config option update is read by one
reader, `absorb_config_options`, on the live stream and in the start path's
notification drain; on KAS it runs `store_config_options` (served ids, served
model, engine catalog). After its drain, KAS's managed-MCP start step
(`_wait_managed_mcp`, a step the Kiro path does not take) calls
`settle_kas_model_select`: on an engine known to send the select late
(`kas_engine_features.engine_sends_model_select_late`: the bundle route at 0.66.117
or later; the relay route's engine version is unknown), while the select is still
missing, it keeps draining (at most `_KAS_SELECT_WAIT_SECS`, 2 s, or the caller's
`wait_secs`) until the select is in, then runs the pooled check below on it, whether
the drain or this wait read it, before any prompt. The engine builds the select from
its own model-list call, so behind a slow list call it comes seconds later, past
that bound (measured on 0.66.117 with the list answered after 6 s: no select in the
`session/new` answer, the full one in a `config_option_update` at 6 s). The pooled
check asks that select one question: is the session on an `auto` the select does
not list? If so it moves to a listed id. The select never becomes the session's
advertised list, so the picker's entitlement narrowing and the explicit-pick guard
are unchanged for KAS, and a concrete model the session already runs is never moved
off.

The select answers one more question, at the wire: is the pin `set_model` is about
to send listed? KAS accepts any id on `session/set_config_option` and then fails
every prompt with `InvalidModelError` on one the account is not served, so
`AcpSessionHandle.set_model` keeps the select's ids (`_kas_served_ids`) and, when
they name a concrete model, withholds an unlisted pin: the session stays on its
current model and the pin is recorded in `model_pin_refused`, the same read-back
the cold start, the warm-pool re-apply and a live switch already use. A
`<namespace>::` qualifier or case difference is folded first
(`resolve_pin_spelling`). A select listing only `auto` is not judged. A live capture
on kiro-cli 3.1.0 listed the same 34 ids as the v2 engine's `models` block, and
the one `--list-models` row it left out failed the turn with `InvalidModelError`.

The select stays the account's whole served list because Crew declares the
sharedModelPicker client capability (`acp/kas_shared_model_picker.py`, added to
`clientCapabilities._meta.kiro` in `runtime_spawn_launch._handshake_client_capabilities`).
A Kiro user hides models from the model picker and orders it on Kiro Web or in the
Kiro CLI, the choice is stored per account, and the engine applies it to the `model`
select it sends a client that does not declare the capability; a client that
declares it is sent every served model, in the account's order, and the hidden
models as the `modelPickerHidden` row of its connection-level configuration view.
Crew reads that row once after `initialize` (`_kiro/configuration/getState`,
`observer: connection`; `_read_shared_model_picker`) and on each pushed
`_kiro/configuration/state` of the connection view (the reader loop's
`_follow_shared_model_picker`), only from an engine whose `agentCapabilities` carry
the flag and the method (`serves_shared_picker`), and records it beside the catalog
under the vault identity (`kas_model_catalog.record_hidden_models`). The read after
`initialize` logs an INFO line with the number of hidden models when the view holds the
row, and one when the read fails; a view without the row, the answer on every start of
an account that hid nothing, is logged at DEBUG. The bundle-route
picker marks each such model's row `hidden_by_account: true`
(`models_kas_bundle._picker_row`); the chat picker leaves those models out on top of
Crew's own hidden list (`filterInteractiveModels`), the Selectable Models editor
lists them locked and unticked, the row's description line starting "Hidden
through your app.kiro.dev settings" with a link to app.kiro.dev/settings/model
(`MultiSelectOption.lockedReason`), and writes none of them, and the Bot and role pickers keep
every served model, since hiding is a view preference and a hidden model stays
usable. The account's order arrives as the select's order, which the picker keeps
(`withAutoFirst` moves only Auto); the `modelPickerOrder` row is not read, nothing
is written back, and an engine
that states no row (an older one, or a view without it) hides nothing from the
account. On the kiro-cli relay route the picker is `--list-models` narrowed to
what a live session advertises; the same flags go out there, so the account's
hidden models stay in that list, and nothing on that route marks them.

A reopened chat's select is not the account's list. From kiro-cli 3.4 (measured on
3.4.1) `session/load` answers with a select naming one model, the one the session
runs, while `session/new` on the same account lists every served model, and KAS
accepts a `session/set_config_option` for a model outside that one entry. Such a
select (`select_lists_only_its_current_model`: one entry, not `auto`, equal to its
`currentValue`) still sets the served model, but it keeps the `_kas_served_ids` an
earlier response gave and `record_catalog` does not record it, as for a response
with no select. A reopened chat therefore judges no pin before the turn: a pin the
engine does not serve fails that turn with `InvalidModelError`, and every other pick
switches the live session. The bundled engine gives a reopened chat one more such
answer: a `session/load` on an engine process whose model list has not landed yet
(behind a slow list call) answers with `auto` alone, and the full list follows in a
`config_option_update`. So an `auto`-only select never replaces rows recorded for the
same account that name a concrete model (`kas_model_catalog.rows_name_a_model`); on a
cold catalog, or for another account, it records as before, and the picker reads such
rows again (the cold-read bullet below). An account whose served list really shrinks
to `auto` alone keeps the earlier rows until the gateway restarts; a pick of one of
them then fails at the wire.

Auto is a value KAS takes like any other, though it advertises no list to find it
in. `AcpSessionHandle.set_model("auto")` on KAS sends it through
`session/set_config_option` instead of letting `resolve_usable_model` drop it for
want of a list, and refuses it (`model_pin_refused`, the live pick answers
`model_unavailable`) only when the ids it is judged by leave it out
(`kas_select_refuses_auto` over `kas_auto_judged_ids`): the session's own full
select (`_kas_served_ids` naming a concrete model), else, on a reopened chat whose
one-entry select names nothing more, the catalog recorded for the session's vault
identity (`recorded_catalog_snapshot(request_vault_identity)`, the evidence the pin
validators below read) when it names a concrete model. An account whose region
serves no `auto` is therefore never sent it while either list is known: KAS would
take it and fail every later prompt. The dashboard's `_wire_model_id` sends an
Auto pick live on KAS unless the stored `configOptions` leave `auto` out
(`agent_sdk/kas_model_catalog.config_options_refuse_auto`), and keeps the reset
there: a reset reloads the session on the model it ran. On a reopened chat it
sends the pick live and the handle's verdict decides it. Only the literal `auto`
is an Auto pick there: `""` (Inherited, what a crewmate's profile posts) keeps the
reset on KAS, live and deferred alike (`apply_deferred_model_switch` passes the
committed `slot.model`, not `slot.model or "auto"`), so the next cold start runs
the inherited model (`acp_effective_model(agent, "")`: the agent's or Crew's
default, else kiro-cli `chat.defaultModel`). Picking Auto again on a KAS slot that
already holds `auto` while its live session runs a concrete model is not answered
by the same-value shortcut in `switch_slot_model` (`_auto_repick_moves_session`):
it goes live like any Auto pick. Every other harness keeps its `""` and `auto`
handling unchanged.

Residual: with neither list known, a person's Auto pick is not judged, the rule a
concrete pin on a reopened chat already follows (above). That is a reopened chat in
a process that has recorded no catalog for the account yet (the catalog is in
memory only): an Auto pick made after a gateway restart and before any
`session/new` recorded the catalog is sent unjudged. On an account served no `auto`
that turn fails with `InvalidModelError`, and so does every later turn of the
session until the person picks a concrete model. The settle step below never sends
an unjudged `auto` for a value the session already ran under.

A cold start sends nothing for `auto` (`acp_effective_model` reads it as nothing
pinned), so a reloaded session comes back on the model it ran before the pick, and
a KAS start inherits kiro-cli's `chat.defaultModel`. The turn's settle step
(`chat_turn/model_fallback._reassert_explicit_auto`, from `_settle_session_model`)
therefore moves a fresh or reloaded KAS session to `auto` when the slot holds the
picker's literal `auto`, the session runs a concrete model, and `_wire_model_id`
would send Auto live on it. How it is judged depends on when the slot got its
`auto`. Every turn's settle stamps `slot._turn_pick_gen` with `slot._model_pick_gen`
(runtime only, both 0 after a restart), so a generation past the stamp is a pick
made since the session last ran a turn (a pick after a restart, or one the reset
or the deferred path committed). Such a pick follows the live-pick rule: the move
goes through `AcpProvider.set_model`, and the handle's verdict above judges it,
or sends it unjudged when no list is known. A value the session already ran
under (the stored `auto` of a chat reopened after a restart, or after a reload)
moves it only when the ids that judge it are known and list `auto`
(`agent_sdk/kas_model_catalog.session_lists_auto` over `kas_auto_judged_ids`,
read off the dashboard provider's session client: the `AcpSessionProvider` passes
the handle's ids through as `kas_auto_judged_ids`, and a client without that
field, the placeholder before a start, answers unknown); unknown leaves the session on its model, so a reopened chat on an account served
no `auto` keeps working. Picking Auto again (above) moves it then. A refusal or a
switch that sent nothing leaves the session on its model and is logged as such. A
slot holding `""` never picked: it keeps the inherited model, `chat.defaultModel`
included. A slot whose Crew fallback serves it is left to the fallback's restore.
Other harnesses have no settle re-assert.

Saving a pin is judged against the same select before any session sends it:
with no `models` list on the newest live KAS session, the agent and role-pin
validators (`dashboard/core_config_models.py`, `_kas_select_ids`) refuse
an id the recorded select does not list, since the engine fails every prompt on
such an id
with `InvalidModelError`. They read it through `recorded_catalog_snapshot` with the
vault identity the save read off the loop, so a select recorded for another
account is no evidence and the pin is accepted as unknown.

The same select IS the engine's catalog, and the shared-runtime driver records it
as one (`agent_sdk/kas_model_catalog.py`, `record_catalog`, on a positive KAS
identity, from `AcpSessionHandle.store_session_config`; KAS runs on `AcpRuntime`
only):
rows in the `chat --list-models` shape — `model_id` / `model_name` / `display_name`
/ `description`, and `rate_multiplier` from each option's `_meta.kiro.rateMultiplier`
— measured on the bundled engine
(`test/fixtures/acp_frames/kas/bundle-session-live.jsonl`: no `models` object, the
select alone, no structured context-window field on any option). The recording is
process-wide and in memory, like the catalog's prices; a response with no select
clears nothing, and neither does a reopened chat's one-entry select (above). A
select is what ONE account is served, so the next account must
see `auto` alone until its own first session (a cold read starts one in the
background; see the cold-read bullet below): every `session/new` and
`session/load` notes the vault identity fingerprint it WENT OUT under
(`kas_model_catalog.vault_identity`, `auth/bridge.vault_identity_fingerprint`, read
off the loop by the KAS harness as it builds the session payload --
`SessionExtras.vault_identity`, `""` on every other host, so the Kiro construction
path gains no step -- and carried on the handle as `request_vault_identity`),
`record_catalog` keeps it with the rows and refuses a response that carries none,
and `recorded_catalog_snapshot(identity)` yields the rows only to the fingerprint
they were recorded for. The engine answers for the account in the vault when it
was asked (it takes its credential per call through `_kiro/auth/getAccessToken`),
so the stamp is per request, never per process: a long-lived runtime records for
whoever is in the vault at its next session. The picker's handler reads the
vault's fingerprint on every request and again after its one await (the
advertised-store persist), so after an account switch made anywhere on the host
-- the dashboard's sign-in card, or `kirocrew kas login` / `kas logout` in a
shell, which writes the same vault from another process -- it answers cold, and
the rows serve again if the vault comes back to that account. No in-process
notice from the vault's writer is needed, so there is none. The **bundle route** —
`agent.acp_backend == "kas"`
AND `agent.kas_bundle`, the positive two-fact test `agent_sdk.kas_bundle.kas_bundle_route`
— reads it, because that route has no kiro-cli to print a catalog; the relay route's picker
keeps reading `--list-models` exactly as below, except on a relay that starts on
Crew's sign-in alone (entered through `kiro-cli-chat`,
`acp.kas_route.crew_sign_in_starts_spawn`) once kiro-cli's gate refuses:
there `/api/models` serves the same recording and starts no cold probe, so a
model-list read starts no session, and a cold read answers `auto` until the first
chat spawns. No probe means no `models_changed` frame, so that cold `auto` row
carries `"cold": true` (`models_kas_bundle._serve_recording`, for a route that
never starts a probe): the dashboard shows `auto` alone, as the next account
must see, but never saves it as its last-good list, and reads again every 8
seconds with no failure notice. That is `modelListHealth`'s cold flag, kept
apart from `degraded`: the failure notices read only `degraded`, and the
composer chip and the split-pane picker read either before they call a pinned
model unavailable, so a pin keeps its name while the list is cold. The held list
(the browser's last-good copy of the configured list, `kc.acp.models.v1`: 24 h,
stamped with the account tag and with the route, the raw `agent.acp_backend` and
`agent.kas_bundle` the page's config names, dropped on a backend switch or
sign-in change) is also what every picker shows before a page's first answer
arrives (`useAvailableModels`'s `placeholderData`, configured list only), and
only for the route it was saved under: the route the config names once it is
read, and before that the route this browser's config last named
(`kc.acp.route.v1`), so a reload shows it at once and a config answer naming
another route swaps it for that route's list or `auto`. A switch made in this
browser is recorded as it lands, so it never shows the old route's models; a slow
`/api/models` never leaves the picker on `auto` alone, and the live read still
runs and replaces it. A list whose route changed while it was in flight is not
saved, and a failed read never falls back to another route's list. A held list found when the page loads sets the same cold flag
until that first live answer, so it cannot call a pin unavailable either. A failed read
while cold still falls back to the held list, as every failed read does, and
each re-read still goes through kiro-cli's readiness gate, which probes kiro-cli
again at most every 30 seconds. One cold read there keeps the gate's 503
instead: the one whose kiro-cli check only timed out (`kiro_probe_timed_out`), a
failed read the page reports, not a cold list; it passes on a later read. A
workload-identity host's list (kas-auth.md) never starts a probe either, so its
cold answer is marked the same way. The bundle route's cold answer, like other
harnesses', is unmarked: its probe's `models_changed` frame, when one runs,
refills the picker. The bundle route runs no
entitlement narrowing on the recording: the select already lists what the
signed-in account is served, and `_entitled_kiro_models` reads the newest live
`acp`-namespace provider, which can be a retained kiro-cli session after a
backend switch. A route is not a harness, which is
why this is not a capability-set branch: the same `kas` backend answers from
kiro-cli's catalog on one route and from the engine's select on the other.

The claude backend has a different gap on the same exits: the model it reports is
not always the model Claude Code runs. claude-agent-acp resolves an inheriting
session's model from `ANTHROPIC_MODEL` or the user's `settings.model` and reports it
as the `model` option's current value. When that value is the setting verbatim, the
adapter does not pass it on and trusts Claude Code to have read the same setting.
After a resume, Claude Code can instead run its own built-in default while the
report still names the settings model. A custom gateway that does not serve that
default then refuses every turn until the user runs `/model`.
`ClaudeAcpClient._reassert_adapter_resolved_model` runs from `_ensure_served_default` on
the claude backend. It sends the reported id back over `session/set_config_option`,
the same write the picker and `/model` make, which the adapter always passes on.

- **When nothing is sent.** The reported id is the head of the advertised list (the
  adapter's `default` pseudo-model, reported when no setting applies), or the list
  does not carry it.
- **What stays unchanged.** As with the kiro check, `_model` keeps `""`/`"auto"`.
  An explicit pin never reaches this path: it is pushed as the pin.
- **Failure handling.** It is best effort: a refused value or a failed request only
  logs, and a dead process still fails the session.

The INFO line on the inherit exit names the model the backend reports, so a log
shows what an `auto` session was started on.

## A pin belongs to the harness it was chosen in

A stored pin records WHAT was picked and never WHERE. Switching `agent.acp_backend`
changes which adapter the next session starts, so an unscoped pin reaches a harness
that never served it: the adapter refuses the id, the session lands on that
harness's default, and the user reads a warning about a model they did not pick
this turn.

`model_scope.pin_applies(pin, namespace)` decides whether a pin may be applied,
and `model_scope.scoped_pin(pin, namespace)` returns the pin or `""`. The namespace
is the model-registry namespace of the backend that will run the session
(`agent_sdk.backends.model_registry_namespace`), so two harnesses sharing one
vocabulary — `kiro` and `kas`, both `acp` — share pins, and a harness added through
the `ACP_BACKEND_*` seam is covered by having a namespace rather than by a branch.
That sharing is also why a stored Kiro CLI pick that now runs on KAS
([harness-parity](../modules/harness-parity.md) H1) keeps every model pin and role
model it had: the session's namespace is still `acp`, so nothing is re-scoped, and
reasoning effort reaches the engine as KAS's session config option
(`ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION`) instead of the `cli.json` overlay
(`ACP_BACKENDS_EFFORT_OVERLAY`).

A pin is refused only when BOTH hold:

- the session's own harness has advertised a list and the pin is not in it. An
  absence from a warm advertised list is evidence. An absence from the STATIC
  `model_registry.json` index is not: that file names `acp` and `claude_code` only,
  so every other harness is missing from it by construction.
- some OTHER namespace's catalog claims the pin, which is what makes it
  attributable rather than merely unrecognized. An id no catalog claims — a
  regional Bedrock profile, a model newer than every catalog — reaches the wire
  unchanged.

`model_registry.namespace_vocabulary(id, namespace, advertised)` answers the
per-namespace half, and it answers a question distinct from entitlement. "Is this
id in my vocabulary" decides whether a pin was chosen for another harness. "Can
this account run it" belongs to `model_is_unusable`. Conflating them misnames the
cause: a native pin the account is not entitled to would be reported as belonging
elsewhere, and its entitlement warning suppressed.

So PRESENCE is taken from any of three sources while ABSENCE is never proof on its
own:

- the `advertised` list this session's harness sent, which is the freshest and
  sometimes the only source; the wire sites pass theirs for exactly that reason.
- the cross-session advertised cache for that namespace. `kiro` and `kas` are NOT
  members of `ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`, so no `session/new` payload
  fills the `acp` bucket as an advertised list; `GET /api/models` fills it from the
  `chat --list-models` catalog instead, the same rows that seed the window
  authority — or, on the KAS bundle route, from the engine's recorded `model`
  select through the same `refresh_kiro_catalog` admission (ids and prices; no
  windows, the select carries none).
- the static index, but ONLY where the id round-trips through `to_provider_id` to
  itself. An entry can be an ALIAS folding onto a different model — kiro serves
  `claude-haiku-4.5` while the `claude_code` index maps that spelling to Sonnet —
  and reading such an alias as vocabulary lets a pin survive into a silent
  substitution.

A pin that IS one of a namespace's canonical registry keys is native by identity,
checked before the round-trip. `catalog_key` folds a `[1m]` bracket but not a `-1m`
suffix, so `opus-4.8-1m` does not match its own provider id
`global.anthropic.claude-opus-4-8[1m]`; the identity check admits it without adding
a spelling rule. An alias resolves to a DIFFERENT canonical key, so it still takes
the round-trip and is still rejected.

`model_scope.foreign_namespaces(id, namespace)` names the OTHER namespaces whose
vocabulary holds the id, excluding the session's own. The exclusion is
load-bearing: two namespaces list one model family, so without it a harness is
reported as foreign to itself.

### A harness that accepts any model value

The rule above sends an unclaimed id to the wire and lets the harness refuse it.
That relies on the harness refusing. `ACP_BACKENDS_MODEL_SELECT_UNCHECKED`
(`agent_sdk/backends_models.py`) names a harness that does not: MiMo Code 0.1.15
stores any `model` value `session/set_config_option` hands it and then fails every
prompt on one it cannot resolve, with an `end_turn` and no content (measured with an
inherited `claude-opus-5.5` pin). On a member, `AcpClient` judges the value itself
before it writes: with a warm advertised list it writes only
`runtime_models.resolve_pin_spelling_on(pin, advertised, backend=...)`, and a value
the list does not carry takes the refusal path without reaching the wire. A cold
cache has nothing to judge against and keeps the ordinary ladder. This is a
stricter wire check for that one harness, not a scoping rule: `model_scope` still
decides first whether the pin applies to the session at all.

Its labels read `<provider>/<model> (<variant>)`; the picker shows them without
`<provider>/` unless two rows would then read alike (`mimocode_model_rows`).

### One function applies a starting session's model

A session on an `AcpRuntime` is put on its configured model by ONE function,
`apply_configured_model(handle, configured_model, backend=...)` in
`acp/session_handle_model_selection.py`. Start paths that call it include:

- The runtime's first session (`_start_kiro_runtime_impl` in
  `providers/acp_runtime_start.py`), which records the write as its `set_model` phase.
- A sub-agent's session on its parent's runtime (`_apply_shared_start_model` in
  `subagent_parts/model_choice.py`, reached from `subagent_manager/run_start.py`
  through `agent_sdk/drivers/acp.py`).
- A fresh Task Runner session on its run's shared Codex or KAS runtime: planner, step,
  review and lesson (`_apply_task_model` in `session_allocation.py`, through the same SDK driver).

These paths share the model selection steps:

1. `""` or `auto` sends nothing: the harness picks.
2. A pin another harness's catalog owns (`model_scope.pin_applies`, judged with
   the session's own advertised list) is not sent, logs at INFO, and is no refusal.
   A sub-agent whose own spawn pin this drops fails before its prompt with
   `model_unavailable` instead ([subagent](../modules/subagent.md)).
3. A pin the session did not advertise is folded onto the advertised spelling
   (`resolve_pin_spelling_on`). One the fold cannot place earns ONE forced
   revalidation (`refresh_available_models(force=True)`) before it is withheld; a
   withheld pin logs a warning and is recorded in `model_pin_refused`.
4. Anything else goes to `AcpSessionHandle.set_model`. By default a failed
   write is logged and the session starts on its current model.

On KAS a Task Runner session starts as a chat does: a pin or an effort that does not
land is logged and the run goes on with the model the session has, so a refused pin
never ends an unattended run. With no pin it inherits kiro-cli's `chat.defaultModel`.
The effort goes after the model, because KAS offers its effort option only on a model
that takes one.

Task Runner passes `raise_on_error=True` for a configured Codex model pin.
A failed write or a refused pin fails that session's start. Task Runner also
checks that Codex reports the requested model after applying the pin. If model
setup fails, Task Runner shuts down the new session before registering it and
leaves the run's shared runtime available to other sessions.

On KAS the runtime's own first session sends it earlier. KAS answers every
request late while it connects a new session's MCP servers, so a pin sent after
the start's MCP wait could outlast its 10 s bound. `providers/kas_start_pin.py`
starts a task from `create_session`'s `on_mode_set`, once the mode is set. The
task waits for the session's own `model` select to name a concrete model
(`kas_model_select_known`, the evidence `set_model` judges a pin by), which from
engine 0.66.117 comes in a `config_option_update` the MCP wait's drain stores
(`AcpSessionHandle.kas_select_seen`), then runs `apply_configured_model` while
that wait runs, so an unserved pin is still refused before it is sent. A select
that has not come when the wait ends sends nothing early, and the pin goes after
the wait, as on every other start. The served-default switch
(`ensure_served_default`) comes after the pin's write: until the pin's task has
made that check itself (`kas_switch_off_unserved_auto`), the MCP wait leaves it
to the task (`served_default_after_pin`), so the switch never lands on top of the
pin, is never sent twice, and a refusal the pin recorded survives it. The MCP
wait never waits for the pin, whose answer may wait for that wait's end. The
check judges only a session still on `auto`. The start's effort
follows the pin's answer at once (`AcpProvider._apply_initial_effort` with
`client=handle`), because KAS offers `effortLevel` only once a concrete model
is set, and `start()` then skips its own effort push. The config-option writes
read their answers from the runtime, not the session queue, and wait until the
later of 10 s and the end of the MCP wait ([acp-client](../modules/acp-client.md)).
The `set_model` phase then records only the part of the pin's write that ran
after `create_session` returned, without the effort write. A write of the pin's
task still unanswered at that deadline does not hold the start: the task sets
`PinProgress.released`, the start goes on, and the task keeps waiting for each
answer for at most `LATE_ANSWER_BOUND` (120 s, `acp/kas_start_late_answer.py`).
The `set_model` phase then ends at the pin's own answer when the late write is
the effort's, else at the release. Only the pin's write and the effort after it
wait past the deadline. The served-default switch the task makes keeps its own
deadline, so a pin that was never written never leaves the effort to the task.
The engine applies such a write, so an answer in that time ends it as an
on-time one does: the session is recorded on the pin and the effort follows.
The task holds the start's effort from its first step
(`AcpProvider._start_effort_applied`, set by `start_pin_early`), so `start()`
does not push it while the task waits; the task gives it back only when it wrote
nothing. The session's teardown cancels it (`AcpSessionHandle.start_pin_task`). An
answer that lands after a later write of the same option or of the model went
out on the session is dropped (`AcpAnswerSuperseded`, counted per option in
`config_writes_sent`), and the task then sends neither the served-default switch
nor the effort over that write. A write of an unrelated option, such as
`approveForMe`, drops nothing. A start the
organization's sandbox rule refused runs again on a new session
(`retried_over_loopback`) and sets the mode twice. The start holds one pin task
(`EarlyPinSlot`), the live session's: the second `on_mode_set` cancels the
refused session's task and forgets the effort it pushed, so the start waits only
for the session it keeps.

Whether a model-pinned sub-agent takes the shared runtime at all is a separate,
earlier question, answered by a named capability and not by which harness it is:
`SessionCapabilities.takes_model_per_session` (`ACP_BACKENDS_MODEL_PER_SESSION`),
true where the model request names the session it is for. The rule and its other
terms are in [subagent](../modules/subagent.md#session-sharing-shared-acpruntime).
What the shared session is handed is the model the dedicated start would hand the
provider factory, after the same `acp_effective_model` selection, so the role and
routed tiers resolve identically on both.

### Scoping is a read, and every tier takes it

Nothing on disk is rewritten. The stored pin stays as the user picked it and is
simply not read by a harness that cannot claim it, so switching back restores it
with no migration and no second field.

Both resolvers scope EVERY tier and let an out-of-scope tier defer to the next, so
an out-of-scope pin reads exactly like an unset one:

- `KiroCrewConfig.acp_effective_model` — the provider factory's selection, which
  every surface routes through. It takes the per-session `backend` because
  `create_provider_factory` resolves that before the model; a member-DM thread
  auto-routed to another harness is judged against the harness it runs.
- `config.loader.resolve_effective_model` — the default-model ladder, read by the
  model chip and by every new session a caller starts without naming a model
  (`session._session_model`, run inside `get_or_create`). It scopes against the
  configured backend, or against the per-session backend the session layer passes.
  The chip resolves the slot's agent in the namespace the slot was stamped in: it
  sends the slot's `agent_kind` as `kind` on `GET /api/agents/resolved-model`,
  which passes `member` or `template` on as `selection_kind` and ignores any other
  value, so a template chat whose name a Bot also uses names the template's model,
  as its turns run it. A reader that names a Bot on purpose (the Bot editor, Settings >
  Chat) and an unstamped slot send no `kind`, and a Bot's name then resolves to the
  Bot.

The two MUST agree on whether a pin survives, or the chip names a model no turn
runs. `test_model_scope_wire_paths.py` pins that agreement.

The provider factory judges from the catalogs alone because it runs before any
session exists. The three WIRE sites each hold this session's advertised list and
pass it in, so they decide from fresher evidence than the factory can. That split
is deliberate: the factory gives breadth across every surface, the wire sites add
freshness.

The cache is warm for every backend, but from two different sources. For a
backend in `ACP_BACKENDS_ADVERTISED_MODEL_SELECTION` the client captures the
`session/new` list. That list is entitlement-filtered, and a session born in an
entitlement race can advertise a degraded subset, so a list that drops a cached id
is held rather than applied (`refresh_advertised_models(confirm_shrink=True)`):
the cache keeps its ids and takes only the list's additions until the same list is
read again, which replaces it. A real downgrade narrows the cache one session later.
On the shared-runtime feed (`_feed_advertised_model_cache`), a backend in
`ACP_BACKENDS_ADVERTISED_SHRINK_AT_ONCE` (codex) is not held: its list replaces the
cache on the first read, because the hold keeps the picker offering, with no chat
open and after a restart, models the account's list has dropped. The cost is
accepted (read from Codex's source, not measured): a chat whose Codex catalog read
fails lists Codex's built-in models, which can lack some the account has, and drops
them from the cache until the next chat that reads the account's list
(`docs/decisions/2026-11-30-a-codex-model-list-replaces-the-saved-list-on-its-first-read.md`).
For `kiro` and `kas` the `acp` bucket is filled by
`GET /api/models` from the `chat --list-models` catalog — the UNFILTERED rows,
before the deprecation and entitlement narrowing, because a deprecated or
unentitled id is still a kiro id and dropping it would make a native pin read as
foreign. On the KAS bundle route the same endpoint fills it from the engine's
recorded `model` select (`dashboard/handlers/models_kas_bundle.py`), the rows
`kas_model_catalog` shaped like that catalog, through the same admission. That source is kiro's own ground truth and is deliberately NOT a
`session/new` payload: the registry attributes that payload to `claude-agent-acp`,
and a kiro session's list is scoped to the agent that session started. With the
bucket warm, the chip and the provider factory reach the same foreign-pin verdict
the wire does, instead of naming a pin the wire then withholds. The catalog is a
vocabulary, never an entitlement: `model_scope.pin_applies` reads it only for
presence and non-emptiness, and the two readers that fold a pin onto an advertised
spelling (`seed_available_models`, `resolve_wire_model_id`) are gated to the
advertised-selection backends and never see the `acp` bucket for kiro or kas.
Entitlement stays with the live `session/new` list (`_entitled_kiro_models`,
`model_is_unusable`). The cache is cold until the first `GET /api/models` of an
install, and in that window the catalogs alone cannot call any pin foreign; every
send is still a wire decision, so no turn runs the wrong model.

A catalog row's wire id is its `model_id`. kiro-cli prints a `model_id` beside each
`model_name`, and the two can differ: a model can carry a display name that is not
its id. `session/new` advertises the id, and every reader of a picker row (the
entitlement narrowing, the pin validators, `session/set_model`) treats
`model_name` as the id, so `GET /api/models` serves such a row with `model_name`
set to the `model_id` and the printed name kept as `display_name`
(`_fetch_kiro_catalog`). Left under its printed name, the row would never match an
advertised id and the picker would hide a model the account can run.

That live list is revalidated on the read path before it narrows anything. A
`session/new` snapshot is one answer captured at one instant, and an entitlement
lookup racing a token refresh can answer with the free tier; no explicit pick is
ever refused on the picker read path, so the refresh-before-refuse heal never
fires there. `_entitled_kiro_models` therefore first calls the newest kiro
session's `maybe_refresh_available_models(catalog_ids)` and narrows with what it
returns. The ACP handle re-probes only when the snapshot would drop a catalog row
-- judged by `catalog_row_would_drop`, the same per-row verdict the endpoint
applies, and not when the endpoint would fail open to the full catalog -- AND the
snapshot is suspect: never probe-confirmed, captured within
`_READ_PATH_SPAWN_RACE_SECS` of runtime spawn, or advertising only `auto`. The
probe is single-flight per handle and shielded under
`_READ_PATH_PROBE_DEADLINE_SECS` (3s). A deadline miss raises
`EntitlementRevalidating`; `GET /api/models` answers it with
`503 model_list_revalidating`, the client keeps its last-good list and re-polls,
and the shielded probe lands so the next read serves its result. A probe that
fails, rather than times out, fails open: the current snapshot keeps narrowing the list.
Underneath, `probe_advertised_models` keeps two clocks -- a result TTL that
replays a recent non-empty answer and an attempt TTL that replays a recent empty
or failed attempt as no evidence -- and `force=True` (an explicit `set_model`
pick, the spawn-time pin check) bypasses only the failed-attempt replay, so a user
action always earns a real answer. Either replay is served only if its clock is at
least as new as the snapshot the caller holds (`not_before`): a cached broader
answer can never replace a session's newer narrower one, and a failed attempt that
predates the snapshot never stands in for the probe it has yet to receive. The
handle dates the snapshot it stores by the answer's own clock (the runtime's
result clock, `entitlement_probe_result_at`), not by its call time, so its floor
never rises above the data it holds and a replayed answer is never re-dated out
of the spawn-race window it was captured in.

The same snapshot judges three more decisions, and all revalidate before they
trust a denial or a narrowing. A direct-spawn `AcpClient` (one kiro-cli process
per session, no shared runtime) refuses an explicit `set_model` pick and withholds
a startup pin only after `AcpClient.refresh_available_models` agrees, and the
picker read on that same dedicated transport (`AcpProvider.maybe_refresh_available_models`
with a plain kiro `AcpClient`) is served by the same method whenever the snapshot
would drop a catalog row (`catalog_row_would_drop`): that client has no shared
probe cache, so its own snapshot is the cache -- a snapshot a probe confirmed
within `_ENTITLEMENT_PROBE_TTL_SECS` is fresh and is not re-probed, anything else
(a `session/new` capture, an older confirmation) earns one throwaway `session/new`
on a dedicated short-lived probe process of its own (never this session's stream,
so none of its frames can reach this session), overlapping callers share one
in-flight probe, and a failed probe keeps the snapshot's verdict. The picker read
honours `_READ_PATH_REPROBE_MIN_INTERVAL_SECS` against a probe-confirmed list, and
is bounded by the same `_READ_PATH_PROBE_DEADLINE_SECS` (3s) shielded deadline the
shared read path uses: past it the read raises `EntitlementRevalidating` (the
endpoint's degraded response; the probe keeps running and the next read serves its
landed answer) rather than holding a picker poll or a pin-save for the probe's full
`initialize`+`session/new` timeout. A role pin
(`agent.role_models.*`, `agent.fallback_model`, `agent.refusal_fallback_model`,
the `decisions.*` model pins, a crew's `model`) is judged by the synchronous
`_validate_role_model` against the NEWEST live session in the target namespace
(always scoped: the PATCH path resolves the default harness `agent.acp_backend`
and the crew handlers the member's, so a newer session on another harness can
neither admit nor reject the pin)
-- the same session `_entitled_kiro_models` reads, so a session started before a
downgrade cannot keep admitting the model the account lost. Its callers first
await `_revalidate_role_pin_evidence`, which hands that session to the same
`maybe_refresh_available_models` seam the picker uses (the pin judged beside the
rows the snapshot already serves, so a lone pin never reads as the fail-open
namespace mismatch). The seam heals the snapshot in place, so the validator reads
the fresh answer; a deadline miss is a retryable 400, never an acceptance on no
evidence, and a probe failure proceeds on the snapshot as it was. The crew
handlers run it before taking the config lock, so no probe holds the lock.
A crew pin save retries a literal miss through the session start's fold
(`resolve_pin_spelling_on` on the member's harness) and refuses only a pin that
fold cannot place either. The PATCH pins keep the literal check together: they
share one validator call site with no per-key choice, and the refusal-fallback
swap's explicit `set_model` refuses a literal miss on kiro-cli.
The `diagnose_settings` model-pin probe judges a Bot's own pin on the Bot's own
harness (`crewmate_harness.crew_model_pin_backend`) against its cached list, and
a crew row with no member id on its harness pin (or KAS when its worker spec
forces it), else the default harness, where its chats start.

The vocabulary side and the spelling side fold ids with ONE function. A pin can be
native to a harness while spelled in another namespace's provider-id form:
`global.anthropic.claude-opus-4-8[1m]` folds through `catalog_key` onto kiro's
advertised `claude-opus-4.8`, so `namespace_vocabulary` calls it native. The wire
then has to send the ADVERTISED spelling, and `resolve_pin_spelling` answers it:
after the literal match and the one `<namespace>::` peel miss, it folds both sides
with the same `catalog_key` and returns the advertised id, tie-breaking several
candidates through `preferred_advertised_spelling` exactly as `resolve_wire_model_id`
does. Folding the two sides with different functions is how the entitlement
warning came to name a spelling problem. It is a SPELLING fold, never a model fold:
`catalog_key` folds the window marker away, so the 200K `claude-opus-4-8` and the 1M
`claude-opus-4.8` share a key, but the registry lists them as two canonical models
and `same_registered_model` refuses to fold one onto the other -- a pin never
resolves to its neighbour with a different context window. Two ids the registry
cannot both place are unknown, not different, and fold on spelling alone. The
version-less alias fallback below keeps the window too: a pin with a `[1m]` marker
or a 1M served window takes the alias's advertised `[1m]` spelling (`sonnet[1m]`)
over the bare one, the id the seed's deduped list names.

`resolve_wire_model_id` has two fallbacks past the spelling fold. First, an adapter
can advertise a bare family alias (`fable`, `opus`) where a session stored the
dotted provider id, and those share no normalized key. When the key compare
misses, an advertised id that is a VERSION-LESS alias of the stored id's own
registry entry is accepted. Versioned aliases never qualify: an entry also lists
substitution aliases (`claude-haiku-4.5` under Sonnet), and an adapter advertising
one is serving that other model. Second, on `claude_code` a bare `opus` or
`sonnet` that matched nothing takes the newest advertised id of its family,
compared by `claude-<family>-<major>[-<minor>]` (a trailing date is not a minor; a
1M spelling wins a tie), so a versioned-only list is never sent a model it does
not serve. `resolve_wire_model_id` takes the asking session's own list as
`advertised=`. It keeps an id that list spells exactly, ahead of any alias fold, and uses the list
instead of the shared cache for a bare `opus` or `sonnet`. With no session list it
reads the shared cache.

On the `claude_code` provider, `to_provider_id` sends a bare `opus` or `sonnet`
(`SESSION_PICKED_ALIASES`) unchanged, and `haiku` or `fable`
(`CLAUDE_CODE_PASSTHROUGH_ALIASES`) unchanged only when the claude backend
advertised that alias, so the adapter resolves its own current model rather than
the registry's versioned id. A bare `opus` or `sonnet` stays bare until the session's
own list is known: the spawn does not fold it. After that, it resolves against that
session's list in:

- The startup push, the explicit `set_model`, and the shared runtime's `set_model`
  and configured-model push (the provider's usability check included).
- The warm-pool claim, the pool's own pin too. With the session's list known and
  either side bare, the bare side folds onto that list. The two compare equal unless
  the registry places the folded side and the other as spelled as different models,
  so a cold or skewed shared cache does not split a bare and a versioned spelling of
  one model. A 200K pin compares equal to a 1M request only when the shared cache
  folds it onto the id the session serves. A session that lists nothing compares the
  versioned side as spelled. Either case can cost one redundant `set_model`, never a
  different model. A claim whose session list lacks the alias folds it onto the fresh
  probe's list before the usability check.

The settings-seed share check (and the shared-runtime seed in `harness/claude.py`
`prepare_session`) runs before the session exists, so it folds against the shared
cache and never changes the pin.

Fallbacks:

- A cold cache sends the pick from the session's list.
- A session that lists nothing falls back to the shared cache.
- With no id of the family, the alias goes to the wire as it is.
- An unadvertised `haiku` or `fable` takes the registry fold.

The registry marks which row owns a bare `opus` / `sonnet` per backend: the newest
row lists it under `claude_code_aliases`, which only the `claude_code` index reads,
while the older row keeps it in `aliases`, so `acp` (Kiro) still resolves bare
`opus` to Opus 4.8 and `sonnet` to Sonnet 4.6. The website TS loader ignores
`claude_code_aliases`, so the web chip still labels bare `opus` / `sonnet` as 4.8 /
4.6 (known limitation). `is_model_downgrade` does not depend on it: it compares the
served id with the id the run picked for its pin (`SubagentInfo.picked_model`, the
model the session was first sent), and a bare `opus` / `sonnet` is not a version. The
picked id stands in only for a request that is itself a bare `opus` / `sonnet` (a
window suffix, `opus[1m]`, keeps it bare); a versioned or other-vendor request is
compared as asked. On a Claude run pinned to a
bare `opus` / `sonnet` with no picked id, or a bare one, an unknown pick hides only the
version: the family is read off a Claude-shaped served id (`claude-<family>-…`, a
routing prefix allowed, or a Bedrock ARN naming its model after `foundation-model/`
or `inference-profile/`; never a row's alias list, since the Sonnet row lists
`claude-haiku-4.5`), and a served id of another family, or a known
non-Claude model, is still a downgrade. On any run with a bare `opus` / `sonnet` pin, Claude
or not, so is a served id whose registry row has a known window below 1M when the pin or the
pick carries `[1m]` (`is_window_downgrade`; the row decides, never the id's spelling, so
`us.anthropic.claude-opus-5-5` is the 1M row). Only `us.` / `eu.` / `apac.` / `global.` and a vendor
prefix are peeled; any other shape (another region prefix such as `au.`, a path form, an ARN) has no
known window. The window only adds a note: when it is unknown, equal or larger, it decides
nothing and the pin and pick without the `[1m]` suffix decide (the family-only rule on a Claude
run with an unknown or bare pick, the registry rule elsewhere), so a suffix never removes a note
the bare form gives. Only a bare or absent pick drops its suffix; a versioned pick
(`global.anthropic.claude-opus-4-8[1m]`) keeps it. A Kiro run
with no pick takes the registry rule, as before. The spawn, done and snapshot frames
carry the pick as `picked_model`, so the live chip and the report compare with it
([subagent](../modules/subagent.md)).

Every passthrough alias is also listed on a registry row (`haiku` on
`haiku-5.5-1m`, as `opus` and `sonnet` are on their rows), and that row answers
what the bare spelling cannot. It carries the alias's `supports_effort`: a
version-less `haiku` has no version for `effort.haiku_supports_effort` to read, so
the row that owns the alias decides, and a Haiku spelling no row owns stays
refused. And it makes the versioned spellings (`claude-haiku-5.5`,
`claude-haiku-5-5`) the claude backend's own vocabulary, so a pin spelled that way
stays in scope on claude instead of being read as chosen for kiro, translates to
the row's provider id, and reaches an adapter that advertises only the alias as
`haiku` through the version-less-alias fallback above. Without the row the two
checks disagree: the alias pins but drops the effort, and the versioned id keeps
the effort but is scoped out.

Three more sites apply the same rule on the wire, and one on the picker:
`AcpClient._apply_startup_model`, `apply_configured_model` for a session on a
shared runtime (above), the warm-pool post-claim switch in `session_allocation.py`
(through the injected `model_pin_applies` dep), and `_scoped_default` behind
`GET /api/models`. A harness-scope refusal logs at INFO on wire paths and at
DEBUG on display paths, and MUST NOT take the entitlement warning path: harness
ownership and account entitlement are separate
questions, and reporting one as the other names the wrong cause.

**Every site scopes the pin BEFORE translating it into a backend's namespace.** For
an alias that translation is already a substitution — `to_provider_id`
turns `claude-haiku-4.5` into Sonnet's id, because the claude backend serves no
Haiku — so a site that scopes the translated value asks about the substitute and
the pin passes. `test_model_scope_wire_paths.py::TestScopeSeesTheUntranslatedPin`
parses `src/kiro_crew` and fails when any scope call receives a value assigned from
`to_provider_id` / `to_acp_id` / `resolve_wire_model_id` in the same function. It
asserts the property rather than freezing a list of sites, so a legitimate new site
needs no edit.

It tracks both flow shapes a translated value takes: a local name, and an attribute
such as `self._model`. Covering only local names leaves the attribute form
invisible, and the client handshake carries the pin in exactly that form.

This check asserts a property rather than enumerating read sites. It fails when any
scope call receives a translated value, whether that value reaches the call through a
local name or through an attribute such as `self._model`. The property holds for a
future site without registering its name, whereas an inventory only observes names that
already exist.

## An explicit user pick is the opposite

A model the user chose reaches the adapter, which raises `AcpModelUnavailable` when
it refuses every accepted spelling. Never silently swap a model a user picked: the
substitution is invisible, and the user reads the cheaper model's output as the one they
asked for.

The two rules disagree in exactly one case, and the disagreement is deliberate: an
inherited pin the account really can run on this backend, absent from its advertised
list, and claimed by another namespace's catalog is withheld by the scope rule, while
an explicit pick of the same id is sent — an inherited pin is a stale value, an
explicit pick is a live intent. Nothing is written to disk, so the pin returns on
its own once the cache refreshes with a list that carries it.

## Where each choice comes from

- **Pickers** MUST list options from `GET /api/models`, the advertised set, never a
  static in-code list. A hand-maintained list offers models the account cannot run and
  hides the ones it can.
- **A pin's save gate accepts every id its picker offers.** The config PATCH gives
  every validated model pin (`agent.role_models.*`, `agent.fallback_model`,
  `agent.refusal_fallback_model`, the per-app `apps.<name>.model` and the
  `decisions.model_route` tiers) one
  grammar, `_MODEL_PIN_PATTERN` in `dashboard/core_config_schema.py`: a bare id, or the
  provider-qualified `provider/model` form OpenCode advertises, built from the
  same `QUALIFIED_MODEL_PATTERN` the spawn and cron model-name check uses (so
  `ollama/qwen3:8b` saves too), or the Bedrock model ARN Claude Code on Bedrock
  advertises, built from the same `BEDROCK_MODEL_ARN_PATTERN` (its shape is
  above, with the model-name validator). The bare and qualified branches keep
  their 64-character bound inside the pattern; only an ARN may use the pin's
  256-character field (`_MODEL_PIN_MAX_LEN`, `model_registry.ADVERTISED_MODEL_ID_MAX_CHARS`, the model-name validator's bound),
  so nothing else the pins refused before is admitted: no leading `-`, no
  whitespace, no shell metacharacter, no second `/` in the resource id, no
  other service or resource type. A saved ARN reaches the claude backend
  unchanged: `apply_configured_model` finds it in the session's advertised list
  and sends it as the `model` option verbatim, and `_validate_role_model` judges
  it against that list like any other id (an ARN the session does not advertise
  is refused). Every branch refuses shell metacharacters; `_validate_role_model`
  then judges entitlement as above. The chat default `agent.model` uses the same grammar
  (its picker lists the same names) without the entitlement check, and so does
  `knowledge.extraction_model`: its picker lists the default harness's models,
  while the knowledge pool's zero-tool workers may run on another backend
  (`llm_pool._get_acp_backend` falls back to Kiro for codex and claude), so
  neither catalog can judge every id the picker offers. `decisions.nudge_wake.llm_model` keeps the bare-id
  grammar, because the decision gate scrubs any model `is_model_id` refuses. Its picker
  lists the same names less the ones its save refuses: every `GET /api/models` list marks
  such a row `judge_pinnable: false` (`core_config_schema.judge_pin_takes`, the PATCH
  spec's own type, length bound and pattern; `models_kas_bundle._picker_row` on the KAS
  lists), and the Decisions card's judge picker leaves it out while every other picker
  keeps it. The judge picker lists only a live answer's names, never the list the browser
  saved (shown before the first answer and after a failed one), whose rows may predate the
  mark.
- Backends with `resolves_model_from_advertised_list` use their own advertised
  model namespace: their live session's model ids, then their persisted
  namespace cache (`_advertised_cc_models`), so "no session is up" is never read
  as "nothing advertised". Claude labels each advertised row with the backend's
  own name; a row the backend sent without a name of its own shows the
  registry's display name or, for a bare family alias such as `opus`, its own
  id. Live and cached rows pass the same admission: an id over 256 characters,
  or past the 512th, is refused, and a label's name and description are cut to
  400 characters (`ADVERTISED_LABEL_MAX_CHARS`). Claude shows the registry
  unfiltered only when the cache is empty too. When the user's Claude settings
  carry an `availableModels` list, the claude adapter advertises one row per
  literal entry; Crew's session settings also name the newer models that the
  user's own version-prefix entries cover and the user's own `modelOverrides`
  routes, so those get a row too (see claude-code-provider.md, "Session-scoped
  Claude settings"). Other advertised-selection
  backends preserve exact wire ids (including Pi provider/model ids) without
  substituting the Kiro CLI catalog. A cold cache offers `auto` and a scoped
  configured default until that backend advertises its choices.
- A cold read does not wait for a chat. When `/api/models` answers cold for the
  configured harness (an advertised-selection backend with nothing cached, or the
  KAS bundle route with no recording for the signed-in account, or one whose rows
  name `auto` alone, `kas_model_catalog.rows_name_a_model`: served as they are, and
  read again because a reopened chat's answer from before the engine's list landed
  looks the same),
  `dashboard/handlers/models_cold_probe.start_cold_model_probe` opens one
  throwaway background session on the shared runtime (`get_bg_session`, then
  `destroy`) in a background task, and the request answers at once. Its
  `session/new` fills the list through the same capture a chat session uses (on
  KAS's bundle route it first waits, `COLD_PROBE_SELECT_WAIT_SECS`, the engine's own
  30 s model-list bound, for a select the engine sends after the answer, since a
  session destroyed before it lands records nothing), and
  a `models_changed` frame (tier 0, empty payload) makes every dashboard re-read
  `['available-models']`. Nothing persistent is registered, so a later harness
  switch finds no leftover background entry. One probe runs at a time, at most
  one per backend per `COLD_PROBE_COOLDOWN_SECS` (300 s), and no frame is sent
  when the session did not open, so a harness that advertises nothing cannot
  loop. Only the configured harness on a shared-runtime backend is probed; a Bot
  picker asking about another harness (`?backend=`) is not.
- Whether a canonical registry key is a display-only spelling is the backend's
  `model_id_namespace` question, the same field `_wire_model_id` translates
  through: a provider namespace whose registry row carries an id for the key
  accepts it, and the `acp` namespace (kiro, KAS) refuses it
  (`_model_rejected_reason`). A pick is judged on the harness of the slot it
  lands on, so a member DM is judged on `agent.member_acp_backend`.
- A session or crew on another harness than `agent.acp_backend` lists that
  harness's models. `selection-capabilities` (the composer, split panes and the
  model-cycle shortcut) and `GET /api/agents/resolved-model` (the crew editor,
  for the backend that judges the crew's pin) report `models_backend` when it
  reads another model-id namespace, and the picker asks
  `GET /api/models?backend=<id>`. kiro-cli and kas share one namespace, so a kas
  session keeps the configured list. That list keeps no last-good copy, so when
  it fails to load the picker names the harness, says only `auto` (Inherited in
  the crew editor) is offered, and offers Retry. `resolved-model` also reports
  `pin_served_as`: the id a live session on that harness serves the crew's own
  pin as (`""` for none), absent while no session has advertised a list. The crew
  editor shows a stored pin the harness serves as one of its own rows AS that row,
  rather than listing one model twice, and labels a pin no row carries as running
  as that id, or as not offered by the harness.
- Clearing a slot's effort to Default goes live where it can: `clear_effort`
  pushes a kiro-family workspace default, or writes the harness's own clear value
  (`effort_config_option_clear_value`; claude's `default`) when the session
  advertised it and no crew/role/chat level is inherited (the factory's
  `inherited_effort`). A claude session that started on a level Claude Code's own
  settings chose for its model is written that level instead
  (`AcpProvider.harness_default_effort`; claude-code-provider.md, "Clearing effort
  live"). Otherwise, or when that write is refused, it returns False and
  the dashboard resets the session so a cold start runs the inherited level or none.
  The dashboard's clear passes `every_model=True`, so a live clear also drops the
  levels stored for models the session ran before, as the reset would.
- A Default the dashboard records without that live clear still reaches kiro-cli,
  which reads its level from the workspace `cli.json` at spawn. Mid-turn, the
  route defers the push but runs `forget_effort` at once: the stored levels and
  the model's `cli.json` entry go, with no RPC under the turn, and the session's
  recorded override drops. With no live session (or a live clear that raised, a
  model that takes no effort, a rebind), it sets `slot._effort_overlay_clear`,
  persisted beside the effort as `effort_overlay_clear`. The slot's next dashboard
  spawn (`dashboard/effort_overlay_mark.py`) passes it as `clear_effort_overlay`,
  bypasses the warm pool, and the provider's start removes that model's entry
  before it reads the file back (`_clear_default_overlay_entry`); the mark drops
  once that clear lands. A Bot chat's follow clear marks a chat that held a level
  the same way.
  An unpinned (`auto`) session is not covered: it has no model id until kiro-cli
  names one at spawn. A chat that never picked a level is unmarked and still
  mirrors the file.
- A slot keeps a level the serving model does not offer, for a model that does.
  Where the harness advertises its vocabulary (`ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`),
  a live session's `selection-capabilities` answer then adds `effort_unapplied`
  (the slot's level, or with no pick the level it inherits through
  `resolve_session_effort`) and `effort_running`: the effort option's `currentValue`,
  else the level the session resolves, else `""` when the model decides
  (`AcpProvider.effort_left_unapplied`). With no pick the answer also carries
  `effort_inherited: true`, and a chip with no pick trusts only such a pair.
  The composer, split-pane and crew-window chips name the running level
  (`Model decides` when it has no name) and say on their face that the pick is
  not offered (`High · Max not offered`); their title and accessible name say it
  in full, and the picker keeps showing the pick.
  A session start that drops a stored level logs `ACP stored effort not applied`.
  Where the level rides the model (kiro-cli, claude, codex) none of these fields
  is reported: a kiro-cli refusal keeps the slot's level as before.
- A live claude session that started on a level Claude Code's own settings chose,
  with no level inherited, answers `effort_harness_default` with it while it runs
  the model it started on (`AcpProvider.harness_default_effort`). With no
  Settings > Default Reasoning Effort, the composer and split-pane pickers take it
  as the default: the chip and the picker name it (`Default · Low`), and turning
  "Use default effort" off keeps it. A configured Default Reasoning Effort still
  comes first. Absent the field, a session with no level of its own shows
  `Model decides`. Both pickers read the answer again, rather than wait for the
  30 second poll, when it predates the slot's session or none is cached, and
  when the session is not the one a picker last saw (another model or
  incarnation, as after a switch or a reopen in another dashboard); a read on
  its way is left to answer and read once more if it answered without the
  session (`useRereadCapabilitiesWhenServed`).
- The chat composer reads `GET /api/chat/slots/{slot}/selection-capabilities` for
  the active ACP session's backend, effort support, and ordered effort levels. A
  missing session answers `known: false`. Where the level rides the model
  (kiro-cli, claude), it resolves the slot's or crew's effective model so an
  inheriting crew thread still has its effort control before its first turn.
  An `auto` or empty model on a harness whose unpinned session serves a
  pseudo-model (`ACP_BACKENDS_DEFAULT_PSEUDO_MODEL`, claude) answers `null`
  instead: the live session's own effort option decides once it reports
  (see claude-code-provider.md, "Effort on the `default` pseudo-model").
  The cold answer refreshes every two seconds for its first five reads, then every
  30 seconds, and a model or agent switch invalidates it immediately. Where the
  harness carries a session option (goose, pi) or a model pair (codex), a live
  session on that harness runs a model of its own, and its levels can follow that
  model. The session read is the crew's own (a slot that picked that crew, never a
  template slot of the same name), else the newest on that harness; a template
  slot reads the newest. It reports a definite `false` only when its build advertises no effort
  option. An option offering `off` alone, or no level, reports `null` with no
  levels: that is the other session's model speaking (goose does this per model).
  A pair-id harness with the option reports `effort_supported: null` and keeps
  those levels, so each picker judges its current model. With no live session on that harness `null` means unknown,
  and the current model supplies the provisional answer. On `false` the effort
  control is absent and the shortcut says the session takes no effort.
  `resolved-model` gives the crew editor that build answer for a pair-id harness
  (Codex) only, because it holds for any model the editor picks; on every other
  harness the editor judges its unsaved model pick itself. It says the harness
  takes no effort only on a definite `false`. A slot the gateway has not registered yet answers 404
  `slot_not_found`, and the composer reads that the same way
  (`selectionCapabilitiesFailed` in `website/src/lib/effort.ts`): only a real
  fault (any error other than that 404, such as a 403 or transport failure) shows
  the "could not verify effort options" notice and hides the effort control.
  The crew window's read of a peer slot follows the same rule. Every one of these
  reads retries with `retryThroughRestart` (`website/src/api/queryClient.ts`), so a
  gateway restart or a dropped link is re-read (1s, 2s, 4s) before the notice shows.
  Model and effort are ONE
  composer control (`docs/decisions/2026-06-14-chat-composer-model-and-effort-are-one-control.md`):
  the model chip names the level in force, and the model picker embeds the effort
  slider below its model list whenever the capability read reports support, offering
  exactly the advertised levels in their advertised order, whether the backend is
  Claude, Codex, Pi, or another capable ACP harness. A session that reports no
  effort support gets no effort row inside the picker. The composer never grows a
  second, standalone effort control. A model pick first carries a staged effort
  pick (or waits for an effort write already on the wire) and sends the model
  after it; if the effort write is refused, the model pick aborts rather than
  resetting the owner's previous selection.
- The model chip draws the session's harness mark (`HarnessLogo`) before the
  model only when the capability read carries `models_backend`, which
  `own_models_backend` sets only for a harness outside the install's model
  namespace (Kiro CLI and KAS share one). The mark's tooltip and the chip's
  accessible name say `Runs on <harness>` with the `acpBackendName` label. A
  session on the install's harness, or one whose read has not loaded, shows no
  mark.
- The composer chip's marker (`modelChipMarker` in `website/src/lib/model.ts`)
  reads `agent` when a slot with no model of its own shows the model its agent
  sets: `GET /api/agents/resolved-model` answers `agent_model: true` when tier 1 or
  2 (the crew pin, `templates.<name>.model` or the template file's `model`) gave
  its `model`, and the chip's hover and accessible name say the agent set it, not
  the Default Model. It asks with the slot's `agent_kind` too, so on a template
  chat the agent is the template: `agent_model` comes from
  `templates.<name>.model` or the template file's `model`, and `pinned` is false.
  That is display only; which model runs does not change. It
  reads `default` only when the model shown is the Settings default and the slot
  takes it from there through an agent that sets none, and `auto` when the session
  was served a different model for a slot that picked Auto or holds a withheld pin.
  A pin, or a default the surface cannot read, carries no marker. When the config
  read or the agent-pin read fails (`useSettingsDefaultModel` reports `failed`),
  the composer shows an inline "failed to load config" notice instead.
- The Bots list (Customize ▸ Bots, card and list view) shows the model a Bot
  sets itself: each `GET /api/agents` row carries `own_model`, the
  handler-added `resolve_agent_tier_model` answer (the crew pin,
  `templates.<name>.model` or the template file's `model`; `""` for a project
  row), judged on the harness the Bot's chats start on, as the editor's
  resolved-model readout judges it (its harness pin or the KAS its worker spec
  needs, else `agent.member_acp_backend` for a Bot with a member id, else the
  Settings harness), and masked like `model` because a template file is agent-
  and package-writable. It reads Inherited only when `own_model` is
  empty. The row's `model` stays the crew pin alone, which the editor writes
  back; a crew PUT reads no `own_model` key. Beside the rows, the reply
  carries `default_model`, the model a session with no agent and no model
  starts on (the `resolve_effective_model(cfg)` answer, on the Settings
  harness), and `fallback_model` (`agent.fallback_model` as set). Each is
  masked like `model`, and a hub's `crew_list` shows them per crew. The crew
  sends `null` for one it cannot read or one over
  `ADVERTISED_MODEL_ID_MAX_CHARS`, never a cut value, and the hub names it
  unread.
  The guide's `agents.model` target
  (the editor's model field) carries the "switch a bot over to auto" term, so
  "switch this bot to auto" opens the Bot's own field, not Settings ▸ Chat ▸
  Default Model. find_ui needs the content words both sides share to be 60% of
  all the content words either side has, so the third content word ("over")
  keeps "bot auto reply" from matching it.
- When the configured list failed with `kiro_prerequisite_required` (kiro-cli's
  own login is missing or expired; `markModelsAuthRequired` in
  `providers/adapters/acp.ts`), both composer pickers and the Settings ▸ Chat
  model-list banner say so and offer **Sign in to Kiro CLI**
  (`components/KiroCliSignInInTerminal.tsx`). The button runs the prerequisite
  status's `login_command` in the dashboard Terminal panel behind the usual Run
  in terminal confirm, so no one types a command. A harness's own list
  (`models_backend`) never shows the row.
- **A dashboard chat slot with an empty `slot.model` inherits**, and keeps inheriting
  across turns and across a restart: a metadata line whose `model` is `""` restores
  `""`. Only a line with no `model` key, saved before every save wrote one, takes the
  agent's configured model (`metadata_codec._read_model`). When neither the slot nor
  its Bot pins a model, the turn asks
  `get_or_create` for no model and the allocation resolves the ladder itself; the turn
  reads the same resolver over the session manager's config
  (`_inherited_default_model`) only to know which default the slot inherits. Neither
  `slot.model` backfill site writes the provider's served model into such a slot,
  whatever that default is, Auto included (every tier deferring to the backend); the
  composer chip reads it from `served_model` when what the slot inherits resolves to
  Auto, and names the inherited model otherwise, except after an engine promotion: the
  promotion records the served id as the slot's `engine_promoted_model`, and while
  `served_model` still equals it the chip names that model, the one the session runs
  on until its next fresh start. A Bot's thread with no pick of its own
  is the same: it asks for the Bot's model on every turn and `slot.model` stays empty,
  so `slot.model` holds only a person's pick. A settings change to the default or to
  the Bot's model
  rebuilds the provider factory but leaves live sessions alone, so the next turn of an
  inheriting slot compares its live session's allocation stamp
  (`allocation_requested_model`) with the model it inherits now (the Bot's model, else
  the default). When they differ
  it queues the same reset a model pick queues, consumed with `skip_if_busy`, so a
  turn already streaming on that session is never cut. An empty stamp on a chat's
  live session means it was allocated with no model, on Auto, so it takes the same
  reset once the slot inherits a model. The stamp names only the start model, so a
  session Auto or an in-place pick had already put on that model restarts once, as
  one with a recorded start model does. A slot pin never triggers it. An engine
  fallback moves the live session without moving its stamp, so it triggers nothing
  either: the thread runs on the engine's model until its next fresh start, then on
  its Bot's model again. A
  `slot.model` an
  earlier backfill stored is indistinguishable from a person's pick, so nothing
  clears it on its own: it stays until the user picks Auto in that chat, or presses
  **Make my chats follow the default** under Settings > Chat > Model. That action
  (`dashboard/chat_follow_default.py`, owner-only) counts the chats a person started
  that keep a model, through `GET /api/chat/slots/follow-default`. The count also
  answers the saved Default Model (`""` on Auto), the kept models with how many
  chats keep each, and the titles of the first five counted chats, open ones first,
  each redacted for display before it is capped; the confirm names all three, so it
  says where the chats land, which models they leave and which chats change.
  Kept model names are redacted for display too, with counts grouped by display label.
  A chat whose agent template pins a model follows that pin rather than the Default
  Model, as that setting's own hint says. On confirm,
  `POST` clears `slot.model` on exactly the counted set: the request carries the
  count's digest and is refused `409 chats_changed`, changing nothing, when the set
  has moved since, and it answers `500 chats_not_saved` with the counts, never a
  success, when a line cannot be rewritten. A chat being opened at that moment, or
  one whose close is still being saved, is left for the next press. So is a chat
  whose tab the boot restore has not rebuilt yet (or could not read), like one
  being opened. A chat a
  throttle or refusal fallback is serving is not counted, so the press never strands
  it on the fallback: the fallback's restore still moves it back. A chat
  `session_create` made (its line names a `created_by`), a Bot's own chat, and
  app, cron, channel and remote sessions are never counted. Neither is a chat on a
  Bot whose config pins a model: that pin outranks the default, so a cleared chat
  would land on the Bot's model, not the default. A slot kind a person does not start must set a
  non-person origin or a `created_by`: the origin check is the guard that keeps it
  out. Config pins are read, never written. An open chat's clear is saved at once
  and confirmed as a guarded write, so a close waits for it or refuses it. A
  skipped save does not count as changed. A failed save restores
  the model, provided the slot, session key, cleared model and pick generation still
  match and no fallback is serving. A reset this clear queued stays armed and
  restarts the session on the restored model.
  That chat fails the confirm and is counted again on the next press. A replacement
  or a later pick wins and is skipped; other drift fails without rollback, leaving
  the slot dirty for the flush to retry. The press itself resets no live session.
  A chat whose cleared pin or non-empty allocation stamp differs from the Default
  Model setting gets the pick's `skip_if_busy` reset at its next turn, Auto included.
  The pin also covers a session switched in place, which leaves the stamp unchanged.
- Codex advertises `model[effort]` pairs, but its `model` config option accepts the
  base ID and its `reasoning_effort` option accepts the level, so a build that
  advertises no `reasoning_effort` option reports no effort support. The live capability
  marks only backends in `ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS` for pair grouping;
  before the session exists, the configured backend ID supplies the same Codex
  fallback. The pair shape alone is never sufficient. Existing pair pins display
  as their base model; an unset effort control remains Default until the user
  chooses an override. Picking a model stores the base ID; the backend's existing
  effort reapply path keeps a slot override in force. Other backends' model IDs,
  including Claude window suffixes such as `[1m]`, remain intact.
- `dashboard.model_picker_hidden_models` is a presentation preference over that
  advertised set. It filters only the interactive ChatPage and ChatPane pickers;
  `auto` and each slot's active model remain visible. Settings defaults, role and
  fallback selectors, the bulk switcher, crew editors, and app-specific selectors
  continue to receive the complete advertised list. Storing hidden IDs rather than
  visible IDs means a newly advertised model appears by default. The picker links
  to this setting until the first successful visibility save; merely opening
  Settings or a failed save does not dismiss it. The server stores that fact in
  `dashboard.model_picker_configured`, migrating an existing non-empty hidden list
  as already configured. Select-all and deselect-all update the current advertised
  set with one write, keep `auto` selected, and preserve hidden IDs absent from the
  current catalog. Enabling the configured effort default moves the slider thumb to
  that level before the setting write completes.
- **Pin a cheaper model** for the worker roles only through
  `agent.role_models.<role>` (`background`, `subagent`, `subagent_light`, the
  four task-kind roles `subagent_<kind>` below, `optimizer`; `ask_panel` is a role too, see
  "The one shipped preference"), read by `AgentConfig.resolve_model(role)` in
  `config/sections_agent.py`; the prompt optimizer reads its `optimizer` pin
  directly, and unset leaves it on the model the `kirocrew-lite` spec
  resolves. Roles default to
  `"auto"` and deliberately do NOT inherit `agent.model`, so a user's chat model
  does not silently become the price of every background task. The session
  ladder (`_session_model`) still reads a `kirocrew-lite` spec's `"auto"` as
  inherit, so a `background_turn` on that agent (memory consolidation, the skill
  judges), workflow authoring (`workflows/service.py`) and a Bot export's Lessons
  draft (`member_export._draft_turn`) pass their model to the session
  (`llm_helpers.background_session_model`): `templates.kirocrew-lite.model` when it
  is set, the tier above the template's own pin in the ladder, else the model the
  spec is written with (`_background_agent_model`, `resolve_model("background")` of
  the settings in force), Auto included. The skill judges run on `_bg`, which the
  shared start path (`_ensure_background`) builds from the spec before their claim,
  so the model they name reaches `_bg` only when that path did not start it. On the
  `claude_code` namespace, which cannot resolve `"auto"`, a background worker
  (`BACKGROUND_WORKER_AGENTS`: `kirocrew-lite`, `kirocrew-heartbeat`) whose spec pins
  nothing starts on `background_cc_model` (`config/sections_agent_fields.py`): the
  Background pin when it names a model, else `sonnet`. The provider factory
  (`acp_model_selection`) puts that tier after `templates.<name>.model` and reads a
  background caller's `"auto"` as no pin, and the session ladder (`_session_model`)
  answers it for such a worker with no crew and no `templates.<name>.model`, so the
  heartbeat does not inherit the chat model there. Both compute it from the settings
  in memory, never from the agent-state sidecar. On other namespaces an app's
  `run_oneshot` and the heartbeat's start
  (`slack/gateway_runtime/heartbeat_turns.py`) do not yet, and the prompt optimizer
  keeps the ladder on purpose
  ([prompt-optimizer](../modules/prompt-optimizer.md)). The sessions a
  Bot dispatches with `session_create` are the one decided exception
  ([rfc-worker-model-inheritance](../../request-for-change/rfc-worker-model-inheritance.md)):
  they take a copy, made at creation, of the BOT profile's explicit model
  and effort pins (the values the person chose on that Bot's profile, never
  the user's chat model), so a later profile edit does not reach a worker
  already open.
  An empty Bot pin leaves that half unpinned, so the worker's selected agent
  or the global default decides. The per-crewmate cost cap is that
  profile's `worker_model` / `worker_reasoning_effort`, where
  `"auto"` is a real pin on the backend default. `worker_session_defaults` in
  `config/sections_agent_fields.py` resolves the pair, and an explicit argument on the call
  wins. A copied model the picker guard refuses, or one the worker's harness
  does not serve, is dropped and the session starts on the default; the full
  rule is in [session-control](../modules/session-control.md).
  A scheduled turn on the Bot's own worker starts on that same pair
  (`_worker_run_pick`, used by `_acquire_with_model_fallback` in
  `slack/gateway_runtime/cron_fire.py`: the model as `model`, the effort as
  `reasoning_effort_override`, on the first acquire and the model retry), because
  that allocation names no crew for the factory's crew-pin tier to read. When the
  job names its own model, that model is kept and only the profile's
  `worker_reasoning_effort` rides it, as an explicit model does on a hand-off:
  the Bot's own level was chosen for another model, so a Bot with a
  `worker_model` and no `worker_reasoning_effort` pins no level. The pair comes
  from `worker_start_pair`, the helper a hand-off uses, so the carried model
  runs the hand-off's guards; one they refuse, or one the backend
  rejects at start, is dropped and the run starts on the default, and the Bot's
  own effort goes with it. If the backend refuses the model without an error,
  the fire that starts the session asks it to take the profile's
  `worker_reasoning_effort` on the default model. On the Bot's worker, a model
  that the start left off as another harness's model counts as refused here,
  although the session records no refusal for it (`_start_scoped_out`): the fire
  reads `model_pin_scoped_out`, and it asks `model_scope.pin_applies` again with
  the session's own model list, as a sub-agent spawn does for its pin. A run not
  on the worker reads only `model_pin_refused`. The run on the worker reports a
  job's own model that was left off as a downgrade. A later fire on a
  retained session does not change its effort. A level the session does not take, or a
  change that fails, is skipped and the run goes on. A cancellation during the
  change, such as the job's deadline, releases the session's claim before it
  propagates, so the job's next fire does not wait on it. The warning for a refused
  carried model names the job and logs no model value. A run not on the worker
  keeps the factory's chain.
- **A Bot's own chat follows the person's latest choice.** Its `slot.model` and
  `slot.reasoning_effort` outrank the Bot's profile on every turn, and that chat
  shows no model or effort control, so a change of the Bot's `model` clears the
  chat's own model (with `jev_route` and a deferred switch) and a change of its
  `reasoning_effort` clears the chat's own effort (`dashboard/bot_chat_follow.py`).
  A queued `session_set_model` pick stays queued: each save moves only its own
  field's pick generation, so `apply_pending_model_pick` drops that half and keeps
  the other. `PUT /api/agents/{name}` clears a field only when the save changes
  its stored value, so a rename, or a body that repeats the stored model or
  effort, keeps the chat's picks. It clears after it has
  rebuilt the session defaults for a changed effort or a changed model, so a turn
  that consumes the queued reset restarts on the saved values (a Bot that
  inherits a model reaches its session through the session manager's own
  config, which that rebuild replaces); the Bot editor sends
  `model` and `reasoning_effort` only when the person changed them, and the
  Profile card's rows and the Bot's `set_model` card
  go through the same route. A change of `agents.<name>.model` or
  `agents.<name>.reasoning_effort` from any other writer (`kirocrew agent update
  --model`, `kirocrew config set`, a hand edit of `config.json`) clears it through
  the config watcher's `bot_chat.follow` applier, which runs after the session
  manager's applier has rebuilt the factory for a changed Bot effort, and defers
  with it while a section that applier reads is degraded for one load
  (`agents`, `workspaces`), but not for one the loader keeps degraded until a
  restart, since the restarted watcher never replays the edit. Each Bot
  value is followed once: every follow records the value it applied, the watcher
  skips a value already recorded, and a save skips a field already followed to
  the same value after the save began, so a dashboard save never clears twice
  and a `/model` pick made between the two is kept. A
  cleared value that differed from the Bot's, or a save of the Bot's model while
  a throttle or refusal fallback serves the chat (whether or not the chat keeps a
  model of its own), queues the reset a model pick queues, so a
  live session started on the old value restarts at the chat's next turn and
  never during one. A change of the Bot's effort queues it for a chat with no
  effort of its own too (none, or only a queued pick), since that chat's live
  session runs the Bot's old level. So does a change of the Bot's model to Auto
  for a chat with no model of its own, whatever the Default Model is: with the
  Default Model on Auto as well, the turn's stamp check has no inherited model to
  compare the live session's start with (a session already on a concrete Default
  Model restarts once). So does any change of the Bot's model for a chat with no
  model of its own whose live session's allocation stamp is empty, because it
  started with the Bot and the Default Model both on Auto, as the turn's stamp check
  does (a session Auto had already put on the saved model restarts once). A save
  that also changes the Bot's harness
  reloads the open chat onto the saved model and level, and that reload counts as
  the follow of both. A closed chat has its line patched, and a
  tab still open on it (a workflow result tab) is cleared as an open chat is. A
  pick made in the chat afterwards wins until the next save. Only that Bot's
  `mode="member"` slots and the tabs on their line change: other chats, the sessions
  the Bot dispatches and a save of `worker_model` or `worker_reasoning_effort`
  leave every pick alone.
- **A served context window** is declared only through `agent.model_context_tokens`, one
  entry per EXACT model id as `agent.model` carries it (`model_registry.model_window`
  matches it as written, so two servers of the same weights stay distinct). It is an
  operator's statement, never a built-in default for a family and never probed: an id
  nobody declared and no registry tier lists stays unknown and keeps the 1,000,000-token
  reference. See [memory-skills-hooks](../modules/memory-skills-hooks.md) "Model-window
  metadata" for the resolution order.
- **Pin a model for one app** only through `apps.<name>.model` (Settings → Chat →
  Model → Apps, one row per enabled app). Empty inherits, so an app nobody picked
  for resolves exactly as it would without the setting. It applies to the sessions
  the app owns (`slot._app`) and to the app's background spawns that pass no
  `model`, and nowhere else. It sits below the session's own pick, the app's own
  pick (a Research campaign's model and the Spec Builder default ride the slot's
  model) and a model pinned on the agent or crew, and above the global default:
  tier 3 of `config.loader.resolve_effective_model(..., app_name=)` for a session,
  `config.loader.resolve_app_spawn_model` for a spawn, which leaves `model` empty
  when the spawned agent pins its own. Because it fills the spawn's `model`, a set
  value also outranks `agent.role_models.subagent` for that app's spawns. The
  config PATCH matches the path by the manifest's kebab-case name grammar, since
  apps install at runtime, and validates the value like every pin above; a value
  the account later stops serving is withheld at session start like any inherited
  default. It never re-purposes `decisions.model_route`, whose tiers are the Auto
  router's.
- **Pick a model for one agent template** through `templates.<name>.model`, keyed
  by the template's name. Empty or `auto` inherits the template's own pin, so a
  template nobody picked for resolves exactly as it would without the setting. It
  is the template tier of `config.loader.resolve_effective_model`
  (`_template_model`): above the template file's pin, below a crew's own pin and
  the session's own pick, and above `apps.<name>.model` and the global default. It
  reaches every session that launches the template, a template session and a
  crew bound to it that pins nothing alike, and the provider factory's fallback
  (`acp_effective_model`) reads it before the template pin. It is a model setting
  only: a template session still takes no field, model included, from a crew row
  that shares the template's name or from the `default` row. A pick the active
  harness cannot claim defers to the template pin, as every tier does. No
  dashboard control writes it yet; it is set in `config.json`.
- **Entitlement checks** always use the shared predicate
  `acp.client.model_is_unusable(id, advertised)` together with
  `advertised_model_ids(...)`. It is one predicate on purpose: two spellings of "can
  this account use it" eventually disagree. An empty or unknown advertised set means
  **allow** — reading it as "nothing is allowed" would withhold every model on a
  backend that simply does not advertise. Never hand-roll a membership test.
- On a backend in `ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS` (codex) the advertised list
  holds only `<id>[<effort>]` pairs while the model option takes the bare id, so the
  question "is this bare id served" belongs to
  `acp.runtime_models.resolve_pin_spelling_on(id, advertised, backend=...)` (and
  `resolve_usable_model(..., backend=...)`, which calls it), not to a second
  predicate. `AcpSessionProvider.set_model(id)` admits a pick on that verdict and
  hands it to `AcpSessionHandle.set_model`, which applies the model config option
  NON-strictly: an adapter that refuses every spelling leaves the session on its
  default and records the refused id in `model_pin_refused` (reset at the start of
  every call, so the field is always the last call's verdict). Substitute, restore
  and startup callers (`llm_helpers.resolve_substitute_set_model`, the Auto route
  and throttle walk in `chat_runner`, the warm-pool claim) read that as "stay on
  the backend default" and say nothing. The explicit dashboard pick
  (`chat_handlers._try_live_model_switch`) reads `provider_model_pin_refused` after
  the call and raises `AcpModelUnavailable` itself, so the handler answers 400 and
  the slot keeps its old model instead of reporting a switch the session never
  made. The Webex `/model` pick (`webex/transport_dispatch_commands._apply_model`)
  reads `provider_model_pin_refused` after the call the same way and answers a
  refusal with its failed-switch reply ("Couldn't switch this conversation … it
  applies to your next conversation"), keeping the stored preference for the next
  session. While a live session reports serving another advertised row than the
  stored pick, with no fallback in play, a bare `/model` names and marks that
  served model, so a pick the session did not take (a reply was running, or the
  switch was refused or raised) never reads as current; a retiring session, whose
  next message starts fresh on the pick, names the pick. `AcpClient.set_model`
  (dedicated runtime) raises inside the call itself.
  The same raise reaches `session_control.apply_deferred_model_switch` when a pick
  taken mid-turn lands at the turn boundary; with no request left to answer it arms
  the deferred reset instead, and the cold start's withheld-pin handling is what
  tells the user (see "Model switch during a response" in learn-cron-dashboard).
  On a backend that switches through `session/set_model` (kiro-cli),
  `AcpSessionHandle.set_model` waits briefly for the adapter's reply before
  recording the model. An explicit error reply is recorded in `model_pin_refused`
  and the session keeps its model, the same contract as the config-option branch,
  so the dashboard pick answers 4xx instead of resetting. No reply within the wait
  is read as accepted and the model is recorded.
  The Telegram `/model` press (`telegram/dispatch/pickers._apply_model`) and the
  Discord `!model` pick, button or typed name
  (`discord/transport_dispatch_model_picker._apply_model`), read
  `provider_model_pin_refused` after the same call and answer a refusal "Couldn't
  switch this conversation to X — it applies to your next conversation" (`/new` or
  `!new`; a resumed Telegram session: "the resumed session was not changed"), never
  "Now using X".
  A startup pin that a kiro session withholds because the account does not serve
  it (`AcpClient._apply_startup_model` on the dedicated runtime,
  `apply_configured_model` on the shared one) is recorded in `model_pin_refused` the same
  way, so the cron acquire step in `slack/gateway_runtime/cron_fire.py` annotates the result and
  blanks the pinned model on the usage row instead of billing a model that never ran.
  A dashboard turn does the same from the slot's spawn verdict (`slot.model_withheld`):
  its usage row (`turn_stats._on_complete`, and `_persist_abnormal_turn_usage` for a
  turn that ends abnormally) names the model the session served, never the kept pin.
  Both refusals carry `advertised_but_refused` from the same verdict, which selects
  the adapter-mismatch wording; `AcpModelUnavailable` requires `backend=` and shows
  the `kiro-cli whoami` hint only for backends that sign in through the host
  kiro-cli identity store (`host_auth.signs_in_separately`).
- The predicate is only meaningful where the advertised ids share a namespace with the
  id being tested, and callers gate on that. Comparing ids across two harnesses'
  namespaces calls every legitimate model unusable (harness-parity invariant `H12`).
- **A chat's own pick stored in another spelling of a list row** reads as that row in
  the model chips: the selection-capabilities read names the row as `pin_row`
  (`slot_effort._pin_row_field`) when the pick applies to the harness
  (`model_scope.pin_applies`) and `resolve_pin_spelling` finds it in the live session's
  list, else in the harness's last advertised list. A bare `opus` / `sonnet` is first
  folded as the session folds it (`fold_on_session_list`), so the row is the id the
  wire sends. `displayPinnedModel` reads the pick
  as that row while its own list has it; nothing else about the chip changes.

Member create and update validation pass the DM slot's backend to the shared
model-pin check. When the configured default harness (`agent.acp_backend`) and
the member DM harness (`agent.member_acp_backend`) share a model-registry
namespace, the default scopes the entitlement evidence; when they diverge the
member backend does, because the DM thread runs on it. Entitlement evidence then
comes only from live providers sharing that scoped backend's namespace: `kiro`
(runtime id `""`) and `kas` share `acp`. Providers with
unknown identity or another namespace supply no evidence, so a pin the scoped
backend has no live catalog for is treated as unknown (allowed), never rejected
by an unrelated harness's advertised ids. The one exception: when the scoped
backend shares the `acp` namespace and `model_registry.lacks_acp_id` says the
registry knows the model but gives it no kiro id, the pin is refused with no
catalog, because nothing offline can confirm kiro-cli serves it (the registry has
no kiro id to check against). A live catalog is still asked first and accepts the
pin if it advertises it. So a registry row for a model kiro-cli advertises must
carry that id in `providers.acp` (Fable 5.1's row carries `claude-fable-5.1`):
a row without one makes every kiro or KAS pin of that model fail whenever no
live session has advertised a list, after a gateway restart for example. A row
for a model kiro-cli does not list yet carries no `acp` id, so this refusal is
what a kiro or KAS pin of it gets, while the Claude backend stores and sends it.
The id is added once Kiro lists the model for any account, even while it is
turned on account by account (`opus-5.6-1m` and `sonnet-5.6-1m`). On an account
without the model, a session start that has the account's model list withholds the
pin and runs on the backend default (`apply_configured_model`). A start without
that list judges no pin, and a reopened KAS chat is one: see "A reopened chat's
select is not the account's list" above.

## The one allowed concrete fallback

The `claude_code` seam's `cc_model` (`BACKGROUND_CC_MODEL` in `config/sections_agent_fields.py`, `sonnet`) is the one
allowed concrete fallback, because that backend cannot resolve `"auto"`. Keep it off
the default path.

`EVAL_CREW_MODEL` / `EVAL_CLAUDE_MODEL` in `model_registry.py` are benchmark pins,
not fallbacks: `kirocrew eval run --suite tasks` measures every arm on one stated
model on purpose, so it pins that model unless `--crew-model` / `--claude-model` name
another, and refuses `auto` (a run on an alias says nothing about which model ran).
No product path reads them.

## The one shipped preference

A new chat of the Ask Kiro Crew panel starts on Claude Sonnet 5.6
(`ASK_PANEL_MODEL` in `model_registry.py`) while `agent.role_models.ask_panel` is unset. This
is an exception to "The default is `"auto"`", made by the repository owner, who named the
model for this panel ([decision](https://github.com/kirodotdev/KiroCrew/pull/62890#issuecomment-8221362477)):
the panel is for quick requests, mostly spoken, where a large model is slow.

The failure this page guards against, an id that the account cannot run, is kept away by a
condition, not by hope: the id is used only when the account's own list holds it, in that
list's spelling (`dashboard/desktop_chat_defaults.py`). On KAS that is the `model` select
recorded for the signed-in account, elsewhere the newest live session's list for that
account. A list saved earlier does not count: it does not say whose account it was. With no list, or without the id in it, the chat stores no model and starts as any
other chat does. What is left is a list that is out of date: an account that lost the model
after its list was read, or another account signed in on a harness other than Kiro's while a
session of the earlier one is still open. The session's start then judges the pin as it judges
a person's. The low effort goes with this
model alone.

It is a preference and no fallback: nothing falls back to it, and no other code may read the
constant. The person's value wins, for this role a chosen `"auto"` too, which means the chat
default: `coerce_role_models` keeps it for `ask_panel` alone, since unset means something else
there. A person's model that the list does not hold is dropped, and the chat starts on the
default, not on the preference. `agent.role_efforts.ask_panel` wins over the low effort. A new
exception of this kind needs the owner's decision and its own paragraph here.

## The gate

`code-review.yml` fails on a newly added hardcoded model literal assigned as a value
(`= "claude-…"`, `": "gpt-…"`) in a `.py` file under `src/kiro_crew/`, except in
`model_registry.py` (the id source of truth) and on a line that names
`_BACKGROUND_CC_MODEL` or a `_FALLBACK_` map. Tests live outside `src/kiro_crew/`,
so they are out of its reach. It reads only the lines a change adds, so an existing
literal elsewhere in a file does not exempt a new one.

## Per-task-kind roles (`agent.role_models.subagent_<kind>`)

An opt-in, owner-set default model and reasoning effort for a KIND of work. Each
kind is a sub-agent role of its own: `subagent_coding`, `subagent_research`,
`subagent_writing` and `subagent_review` in `agent.role_models` and
`agent.role_efforts`, beside `subagent` and `subagent_light`
(`config.sections.ROLE_MODEL_KEYS`). The kinds are a closed vocabulary
(`config.sections.TASK_KINDS`: `coding`, `research`, `writing`, `review`), and
`task_kind_role(kind)` names a kind's role. All four are empty by default, so
nothing changes until the owner sets one. Either field of a kind may be left
unset, and an unset field defers to the next tier. The code names no model and no
level: values are whatever the owner sets, validated like every other role pin.

**What names a kind.** Only an explicit signal: `spawn_run`'s `task_kind` (batch
wide; a `tasks[]` object may override it), carried as `POST /api/spawn`
`task_kind` into `SubagentInfo.task_kind`. A spawn takes its kind's role the way a
`light` spawn takes `subagent_light`. There is no classifier, and no Decisions
dimension.

**Order, highest first.** A kind's role is the narrower sub-agent role, so for
each field its pin comes before the plain `subagent` pin and before the
`subagent_light` pin a light helper takes. Like those pins it is passed as the
spawn's own pick, so it outranks a crew's, a template's and an app's pin. An app's
background spawn is the one exception in practice: `resolve_app_spawn_model` fills
that spawn's own `model` from `apps.<name>.model`, so there the app's pin is the
caller's pick and still outranks the kind.

| Tier (model) | Tier (effort) |
|---|---|
| explicit per-spawn / per-session `model` | explicit per-spawn / per-session effort |
| **`agent.role_models.subagent_<kind>`** | **`agent.role_efforts.subagent_<kind>`** |
| `agent.role_models.subagent_light` (a light spawn) | `agent.role_efforts.subagent_light` |
| `agent.role_models.subagent` | `agent.role_efforts.subagent` |
| the crew's own `model`, the template's `model` (spec pin), an app's `model` | the crew's own `reasoning_effort` |
| `agent.model` | role default (background workers), else `agent.reasoning_effort` |
| installed agent file / backend default | provider default |

One reader applies the kind tier, `model_choice._kind_role_pins`, and every place
that applies the plain role pin calls it first: the sharing plan
(`run_start._sharing_plan`), which hands the provider factory the spawn's model
and `reasoning_effort_override`; the spawn receipt
(`model_choice._spawn_effective_model`); the light-tier fill in `/api/spawn`; and
the `model.route` skip (`_task_kind_pins_model`). The factory, the session ladder
and the session successor need no kind of their own: they carry the pin the spawn
passed, as they carry the plain role pin. A kind's model outside the start
backend's namespace reads as unset, so the plain role pin keeps its place. Before
that judgment the spawn resolves the worker's start backend from its admitted
execution off the gateway loop, which covers a crewmate worker whose own harness
differs from the gateway default. The admission-only pricing probe cannot perform
that blocking read, so it keeps the plain role model.

**Safety.** The caller names a KIND, never a model or a level: `task_kind` is an
allow-list (a model id or a level is refused), and what a kind runs on is the
owner's pin. The pins are written through `agent.role_models.subagent_<kind>`
(same grammar and entitlement check as the other role models, so an unserved id
fails at write time) and `agent.role_efforts.subagent_<kind>` (the `EFFORT_LEVELS`
enum). Both are card-editable and listed in `_CANNOT_WIDEN_SETTINGS`: they change
which model runs, not what an agent may do. `model_owner_only` (`auto` /
`Auto (decision model)`) is untouched.

**Placement.** A kind's pins are placed like the plain role pins: a model shares
the parent's runtime only where that runtime can put one session on it, and an
effort starts the sub-agent in its own process. A pinned kind also keeps an
otherwise unpinned start out of `model.route`'s derived tiers.
