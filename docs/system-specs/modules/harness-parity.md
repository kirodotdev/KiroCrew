# Harness parity: Kiro first, everything else adapted

A *harness* is the agent process Kiro Crew drives over ACP. Kiro Crew has one
first-class harness — `kiro-cli` (`ACP_BACKEND_KIRO`, spelled `""`) — and a
growing set of adapted ones: Claude Code (`ACP_BACKEND_CLAUDE`), `KAS`
(`ACP_BACKEND_KAS`), Codex (`ACP_BACKEND_CODEX`), OpenCode
(`ACP_BACKEND_OPENCODE`), MiMo Code (`ACP_BACKEND_MIMOCODE`), Pi (`ACP_BACKEND_PI`),
goose (`ACP_BACKEND_GOOSE`), DeepSeek Harness (`ACP_BACKEND_DEEPSEEK`), GitHub Copilot CLI
(`ACP_BACKEND_COPILOT`), Strands (`ACP_BACKEND_STRANDS`) and Google Antigravity
(`ACP_BACKEND_ANTIGRAVITY`), plus whatever a bring-your-own (BYO) adapter registers
next.

Kiro, Claude Code, KAS, Strands, Codex, OpenCode, MiMo Code, Pi, goose, DeepSeek, Copilot
and Antigravity are selectable on a plain public build. Claude Code in particular is
a shipped harness and not a dormant seam: `acp/harness/claude.py` owns the
whole Claude launch and the adapter is a public npm package, so leaving it out
of the baseline would remove only the switch, never a capability. Whether the binaries are INSTALLED on a given machine is a different
question, answered by `agent_sdk/backend_install.py`'s probe rather than by
selectability.

`BASELINE_SELECTABLE_BACKENDS` is otherwise `ACP_BACKENDS_KNOWN`, so an id this
core can spell is an id an operator can choose unless something states the
exception — pinned by
`test_agent_backend_editable.py::test_baseline_ships_every_known_backend`, which
guards against an undocumented NARROWING rather than a widening.
There is no exception: `NOT_SHIPPED_SELECTABLE` (in that test module) is empty. An
id leaves it only through both halves of the bar: an install probe in
`backend_install.py`, so the install row names the missing component and its command
instead of reading `unknown`, and tool calls that reach Crew's PreToolUse gate. For a
harness whose own sandbox decides its tool calls (DeepSeek), the routing half is met by
composing Crew's gate plugin into the harness and reading the plugin's load marker back
before the first prompt (`Routing.VERIFIED_GATE_EXTENSION`,
`agent_sdk/backends_routing.py`).

Read the invariants below against that tree: twelve harnesses can serve a real
session, so a site that spells "kiro" by exclusion is wrong on eleven of them.

*Parity* here does not mean equal treatment. It means the opposite, stated
precisely: **an added harness may only adapt itself to the seams the Kiro
harness already runs through. It may not move, widen, generalize, or add a
branch to those seams.** A harness that cannot be adapted without changing the
Kiro path is not ready to land.

The failure mode this file exists to prevent is not a broken adapter — that
fails loudly on its own first session. It is the *silent capture* of the Kiro
path: a call site that spells "kiro" as `not is_<other>_backend`, so harness
number three inherits a capability, a sandbox waiver, or a session label that
nobody granted it, and the Kiro user who never chose another harness pays for it.
`AcpProvider.is_session_sharing_eligible` and the launch's `is_kiro_cli` are
the classic sites of this shape: each reads as correct until you count the backends.

The transports these invariants constrain are specified in
[acp-client.md](acp-client.md) (framing, timeouts, the backend seam) and
[providers.md](providers.md) (the `LLMProvider` surface). The edition-level
registration seam is in
[platform-context.md](platform-context.md). This file only catalogs the
invariants and names what pins each one.

## How to read a row

- **Guarantees** is the property that goes RED when broken, not the
  implementation that happens to satisfy it today.
- **Pinned by** names the test module and function. Test modules live at `test/`
  in the repo root; sources live at `src/kiro_crew/`. A row marked
  *review-only* has no deterministic test — it is enforced by the
  `harness-parity` rule in `AUTOSDE.yaml`, which every AI review lane reads.
- An invariant is *closed* by its test, not by this document. If a row
  disagrees with the named test, the test is right.
- The ids are stable. Source docstrings and review findings cite them bare
  (`H4`, `H6`), so the id is the lookup key. `scripts/docs_lint.py` validates
  citation-shaped source comments (`# H6:` and `(H13)`) against this table, so
  a bare ID cannot silently name a row that does not exist.

## Group A: Kiro is the default and the floor

These break by *addition*: a harness lands, nothing at these sites is edited,
and Kiro stops being the guaranteed path.

| Id | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| H1 | An `agent.acp_backend` that is absent or `""` holds no choice and defaults to `ACP_BACKEND_KAS`. `ACP_BACKEND_KIRO` remains the selectable floor in an `oss` build; in an LTS build the floor is `ACP_BACKEND_KAS` (`governance_floor_backend()`, read from the build-time `kiro_crew.edition` only, RFC `rfc-crew-lts-edition.md` D6), so there the Kiro CLI harness is selectable only when the remote policy allows it. A manual choice is stored; Kiro CLI is stored as `"kiro"` (`STORED_BACKEND_KIRO`, the policy id) and mapped to the runtime id `""` at the config boundary only (`backend_from_stored` / `backend_to_stored`). An explicit Kiro CLI pick runs on `KIRO_SELECTION_BACKEND` (KAS) once this process confirmed the host's kiro-cli offers its v3 engine (`confirm_kiro_cli_offers_kas`, positive evidence only: for a stored pick, help that lists v3 AND one v3 start kiro-cli did not refuse, `kas_engine_start_verdict`, run on the pinned install only, so a kiro-cli reached only through `PATH` keeps its help verdict unless a refusal is on record for it; a KAS start that kiro-cli later refuses withdraws it, `revoke_kiro_cli_offers_kas`; the help verdict the gateway floor records when no pick is stored moves a Bot's Kiro CLI pin, `kiro_cli_listed_backend`, but not a pick saved later, which the gateway gives the start check a boot with it stored runs, `_watch_saved_kiro_pick`) and while KAS is selectable, because kiro-cli serves `acp` on v3 and only the KAS path drives it; the stored pick is read as KAS at config load (`_read_backend_choice` → `kiro_cli_pick_backend`), never at the gate, so every capability set reads KAS's membership, no call site tests "picked Kiro", and a Kiro CLI id the gate already answered (a degraded member floor) is never moved again. The gateway's KAS floor confirms the evidence at boot and reloads the live config so the provider factory follows the verdict; a non-gateway process that spawns an ACP agent (`kirocrew chat`, the eval runner, the task runner, history consolidation) confirms it the same way before its config load, via `ensure_kiro_cli_kas_verdict`, which runs the one bounded probe only for a stored Kiro CLI pick off the bundle route (`docs/decisions/2026-10-28-a-kiro-cli-choice-runs-on-kas.md`). On a defaulted or chosen KAS off the bundle route (`acp_backend_stored_runs_kas`) it starts nothing and reads the data home's v3 start record instead (`kas_engine_start_verdict(start=False)`), as the gateway floor does when no pick is at stake: a refusal an earlier process met marks KAS unservable (not where KAS is the governance floor, nor where the next KAS spawn takes the bundle route automatically, `agent_sdk.kas_bundle.kas_route`, asked only once a refusal is on record) and logs the floor's notice, so the load runs Kiro CLI rather than the relay kiro-cli refused. Without that confirmation (an unknown probe, a kiro-cli without v3, the bundle route, a policy that denies KAS) the pick keeps the v2 Kiro CLI launch, and a pick that resolves to Kiro CLI never refuses a session. In an LTS build a Kiro CLI pick the remote policy does not allow resolves to the KAS floor (H3) and is then judged as a KAS session. The floor a degraded value takes (H3) is not a pick and stays the Kiro CLI launch. A requested `backend: "kiro"` (`spawn_run`, `session_create`, `work_dispatch`, a child inheriting its parent's created harness, and a workflow step's `backend`) is read by one rule, the way a Bot's Kiro CLI pin is (H17; `agent_sdk.backends.requested_kiro_pick`; at spawn admission through `messaging_api/spawn.py` `_kiro_cli_pick`, inside `_requested_backend`, and for a workflow step in `workflows/agent_exec.step_backend_kwargs`): it runs on KAS when `kiro_cli_listed_backend()` answers KAS and KAS can start on this host, and keeps the Kiro CLI launch otherwise. The Knowledge Library extraction pool's own `knowledge.extraction_backend` holds a choice in the same vocabulary (absent, blank or a non-string is none, read as the config view loads it by `extraction_backend.stored_pick`, and that pool then reads `agent.acp_backend` as before) and is read like a stored `agent.acp_backend` pick, at the same point, on the stored value before the gate (`knowledge/extraction_backend.py` `selection`): a stored `"kiro"` there runs on KAS only where `kiro_cli_pick_backend()` answers KAS and the pool can run KAS on kiro-cli's relay (its one KAS path for that pick, the background runtime, is held there by a stored `agent.acp_backend: "kiro"`, or by an edition's background backend policy that moved the background runtime onto KAS, [session](session.md) "The background backend"; the pool's own KAS process runs a `"kas"` pick only), and keeps the Kiro CLI launch otherwise. | `test_harness_parity.py::test_kas_is_the_default_backend`, `::test_kiro_is_always_selectable`, `test_acp_backend_kas.py::TestAKiroCliPickRunsOnKasOnceV3IsConfirmed`, `test_acp_backend_kas.py::TestAProcessOutsideTheGatewayReachesTheSameVerdict`, `test_cli_chat.py::test_a_stored_kiro_pick_runs_on_kas_in_cli_chat`, `::test_a_refusal_on_record_moves_cli_chat_off_kas`, `test_kas_cli_floor.py::TestDefaultNoticeWording::test_a_v3_kiro_cli_moves_the_pick_onto_kas`, `::test_no_positive_verdict_keeps_the_pick_on_kiro_cli`, `::test_a_v3_kiro_cli_that_refuses_the_engine_keeps_the_pick_on_v2`, `test_kas_cli_floor_saved_pick.py::TestAKiroCliPickSavedWhileTheGatewayRuns`, `test_kas_engine_refusal.py::test_the_refusal_moves_new_sessions_off_kas`, `test_spawn_backend.py::TestKiroFollowsTheKiroCliPick`, `test_llm_pool_extraction_backend.py::TestAKiroCliPick` | `config/sections_agent.py` (`AgentConfig.acp_backend`), `agent_sdk/backends.py` (`DEFAULT_ACP_BACKEND`, `KIRO_SELECTION_BACKEND`, `GOVERNANCE_FLOOR_BACKEND`, `LTS_GOVERNANCE_FLOOR_BACKEND`, `governance_floor_backend`, `resolve_selected_backend`, `ensure_kiro_cli_kas_verdict`) |
| H2 | A harness is chosen at `agent.acp_backend`. `agent.provider` stays `enum=["acp"]`: there is one provider and it is never the harness selector, because a second provider value would route around every invariant below. | `test_harness_parity.py::test_provider_enum_is_acp_only` | `config/sections_agent.py` (`AgentConfig.provider`), `config/loader.py` (`build_provider_factory`) |
| H3 | An unknown or unselectable explicit backend degrades to the build's floor (`governance_floor_backend()`: Kiro CLI in `oss`, KAS in LTS, D6) with a logged reason. Only "no choice" (absent or `""`) selects KAS, and it selects the floor silently when KAS is unavailable. It never raises and never survives — including the non-string shapes a hand-edited `config.json` can hold. There is exactly ONE resolution gate, and it reads `selectable_backends()` per call, so registering a backend is what makes a persisted value survive. It must never read the platform context because that would re-enter config loading. Two values are checked before this gate and refused there, never here: a Bot's own harness pin (H17), and an app run's required pick (`required_harness.required_backend_pick`, which hands the gate a `StartableRequiredPick` or raises `RequiredHarnessUnavailable`, code `no_enforcing_harness`, before any process exists; `rfc-app-run-tool-enforcement.md`). The gate returns a required pick's backend as is, ahead of every other input, and never raises for it. In an LTS build a gateway session whose RESOLVED backend is KAS is refused after this gate and before any process exists when the gateway's boot proved KAS cannot start on the route it would take, on the relay or the engine bundle (the record is made only by the gateway, so another process that spawns an ACP agent is not refused this way and its spawn's own error names the cause; `lts_boot.refuse_unstartable_kas`, called from `create_provider_factory` only when the backend is KAS, same refusal code as H17); a session whose resolved backend is Kiro CLI is never refused or altered by it, and the gateway start is refused only when the main backend runs KAS (`lts_boot.require_kas_harness`). A `kirocrew-lite` background session reaches this gate with a `backend_override` only when an edition's background backend policy answered a selectable backend other than the chats' (`background_backend.background_backend_for`; the public core registers none). That override is an input to this gate, not a second one, and with no policy every background session reaches it as before. | `test_harness_parity.py::test_unselectable_backend_degrades_to_default`, `::test_registering_a_backend_makes_it_survive_load`, `::test_config_load_never_reads_the_platform_context`, `test_lts_harness_floor.py` (the LTS floor, the start refusal and the per-session KAS refusal), `test_required_harness.py::TestTheGate::test_the_gate_never_raises_for_a_required_pick`, `test_background_backend.py` (the background override) | `agent_sdk/backends.py` (`resolve_selected_backend`), `required_harness.py` (`required_backend_pick`, `StartableRequiredPick`), `config/sections_agent_fields.py` (`_normalize_acp_backend`), `config/validation.py` (`validate_config_data`), `background_backend.py` (`background_backend_for`) |
| H4 | Selectability has exactly ONE gate, and it logs. `AgentConfig.acp_backend` carries no static `enum`: a literal was frozen at import, before an edition registers a backend, and `validate_config_data` *deletes* an out-of-enum value before the loader sees it — so a registered preview harness was stripped from `config.json` with no degrade log at all. `resolve_selected_backend` is the gate; `GET /api/config/schema` supplies the live values the dashboard renders. | `test_harness_parity.py::test_selectability_has_one_logged_gate` | `config/sections_agent.py` (`AgentConfig.acp_backend` metadata), `config/validation.py` (`validate_config_data`), `dashboard/handlers/agents.py` (`_supply_live_enum`) |
| H17 | A Bot's own harness pin (`agents.<name>.acp_backend`) is the one narrow exception to H3's degrade, and it is taken BEFORE the gate, never inside it. A pin this gateway cannot start (unknown, denied by policy, or dropped from `selectable_backends()` after it was saved, e.g. by `apply_selectable_denials` or `mark_backend_unservable`) refuses that Bot's sessions, its DM chat and the workers it opens, with `CrewmateHarnessUnavailable` (`crewmate_harness_unavailable`) before any process exists, and never falls back to Kiro or KAS: running the Bot on a harness it was moved away from is what the pin exists to prevent. A pin this gateway CAN start but that cannot run a full Bot (outside `crewmate_harness.CREWMATE_CAPABLE_BACKENDS`, no Bot chat or no worker kit: goose, opencode, strands, deepseek, copilot, mimocode, antigravity) is not refused: that Bot's DM chat and workers run on KAS, with an error log line and an error bell note naming the Bot, the pinned harness and the harness it lands on (`rfc-crewmate-harness-follows-settings.md` 5.8). That KAS still crosses the gate, so D6, policy denials and the per-session KAS refusal apply to it; when the gate degrades it to the floor (Kiro CLI in an oss build whose policy denies `kas`), the error names the floor. The refusal is the pre-gate check `crewmate_backend_pin`, which every `select_provider_backend` caller evaluates as its `crew_backend` argument (only that call or `None`), and every caller also names `required_pick` (the second pre-gate value, H3: the provider factory's `required_pick`, `None` everywhere else). A required pick never overrides a pin: an app run started from a Bot's session has that pin as its only candidate, and a pin with no claim refuses it with `no_enforcing_harness`. The gate receives a `StartableCrewPin` already confirmed, returns its backend as is, and never raises. A stored `kiro` pin moves onto KAS at that check on kiro-cli's help verdict, without the v3 start a stored `agent.acp_backend` pick waits for (`kiro_cli_listed_backend()` off the KAS bundle route, `docs/decisions/2026-10-28-a-kiro-cli-choice-runs-on-kas.md`), never inside the gate. `agent.acp_backend`, `agent.member_acp_backend`, `knowledge.extraction_backend` (where a blank or non-string value is no choice, H1), a `spawn_run(backend=...)` override and a `session_create(backend=...)` pick (passed as the same `backend_override`, through `members.session_backend_pick`) keep H3's degrade-with-a-logged-reason unchanged. | `test_crewmate_harness.py::TestThePreGateCheck::test_an_unstartable_pin_refuses_instead_of_falling_back`, `::TestThePreGateCheck::test_a_harness_that_stopped_being_selectable_refuses`, `::TestThePreGateCheck::test_the_provider_factory_refuses_before_the_gate`, `::TestSelectionGate::test_the_gate_never_raises_for_a_crew_pin`, `::TestEveryCallerPassesThePin::test_every_select_provider_backend_call_names_crew_backend`, `test_required_harness.py::TestTheBotPin::test_a_pin_with_no_claim_refuses`, `::TestWorkerBackend::test_an_unstartable_pin_refuses`, `::TestAKiroPinOnAV3KiroCli::test_confirmed_v3_runs_the_dm_and_the_worker_on_kas`, `::TestAKiroPinOnAV3KiroCli::test_the_kas_bundle_route_keeps_the_kiro_cli_launch` | `crewmate_harness.py` (`crewmate_backend_pin`, `CrewBackendPin.checked`, `StartableCrewPin`, `pinned_backend`), `members_parts/member_sessions.py` (`select_provider_backend`), `config/loader_config.py` (`create_provider_factory`), `mate_worker.py` (`crewmate_worker_backend`) |

## Group B: identity is tested positively

The whole group is one rule with several faces: **no call site may express
"this is the Kiro harness" as the absence of another harness.** A negative test
is correct only while one harness can start, and it fails *open* — the other
harness is treated as Kiro. Several are selectable today, so `not
is_claude_backend` is not a rule waiting on a future harness to break it: it
already reads TRUE for KAS on a plain public build.

| Id | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| H5 | Harness identity is a positive comparison against a named constant, or membership in a named set. `not is_claude_backend`, `!= ACP_BACKEND_KAS`, and `== "kas"` (bare literal) are all forbidden; `is_kiro_backend` and `backend in ACP_BACKENDS_<CAP>` are the forms. Enforced on the lines a change ADDS, not whole-tree — see the gate doc for why. | `scripts/check_harness_parity.py` (seven rules, self-tested), `test_harness_parity.py::test_added_line_gate_self_test_passes`, `::test_added_line_gate_flags_a_planted_negative_test` | every module reading `AcpClient.backend` / `AcpProvider.is_*_backend` |
| H6 | A capability is granted by opt-in membership, never by negation. `is_session_sharing_eligible` reads `ACP_BACKENDS_SESSION_SHARING` and `supports_steer` reads the steer tables described below, so a harness that has not demonstrated the capability does not inherit it from a set it was never added to. The per-session model is one more such answer: a model-pinned sub-agent takes a session on its parent's process only where `SessionCapabilities.takes_model_per_session` (`ACP_BACKENDS_MODEL_PER_SESSION`) says the model request names its session, and never because the backend is in the sharing set. Codex and KAS are each PRESENT in both the sharing set and `ACP_BACKENDS_SESSION_EVICTION`, and the two answers have different owners — which is why they are two sets, and why each harness earns them on separate evidence. Eviction is the harness's own property, earned by measurement: the teardown Crew sends it is the standard `session/close` as a request, after which the sessionId stops answering (it was excluded while that verb was `session/cancel`, which frees nothing; the same `close` sent as a notification is ignored, so the delivery is part of the fact). That one membership is what admits codex to the create-and-destroy paths on the shared process at once — the high-churn background handles and the entitlement probe — instead of each path gating codex by name. A fresh conversation on a live codex process is the exception: the closed session's stdio MCP servers from `config.toml` keep running, so `AcpSessionProvider.new_conversation` refuses codex (`close_leaves_mcp_servers`) and warm pooled reuse and a chat's fresh conversation kill and respawn the process instead. Sharing is granted, and on a fact the eviction answer does not contain: the thread codex persists under `CODEX_HOME` SURVIVES that evicting close, so a restore of the closed id brings the conversation back — measured with `session/load` and with the `session/resume` codex restores with, on the same adapter and from a restarted adapter process, which is the shape a `spawn_continue` actually takes. Teardown is unchanged by it: a shared subagent session is closed like any other, because one left resident would hold its own MCP fleet on a runtime nobody is using. KAS is the harness that shows why the two sets cannot be one — its teardown verb `_kiro/session/delete` frees the session (eviction) by removing the record a continuation would load, so its sharing rests on a different verb: a shared KAS sub-agent's teardown (`AcpSessionProvider.shutdown`) destroys the handle inside `keep_record_on_teardown` whenever the transcript is kept and the runtime `can_release()`, so the session leaves with `session/close` and keeps the record `spawn_continue` loads, and the tombstone pruner deletes it once no other run folder holds it back. KAS membership is necessary, not sufficient: `is_session_sharing_eligible` has a KAS branch that also asks `acp.kas_subagent_sharing.runtime_hosts_subagents` whether the parent's own process qualifies (`session/close` advertised through `can_release`, an engine at or above `KAS_CHAT_SHARING_MIN_ENGINE`, no machine mode, no looser `agent.sandbox` tier, no chat lease), and otherwise its sub-agents keep the dedicated path. A task run's sessions read the same floor: `open_task_session` gives each its own process when the KAS run runtime's recorded engine fails `engine_shares_chats`. **Both drivers answer from the tables, not one of them:** `AcpSessionHandle.supports_steer` reads them through the runtime's own backend id, because a constant that was true while `AcpRuntime` served a single host becomes a claim about the second host the moment one is added — and an advertised steer is met with `-32601` at the user's mid-turn correction. Steer is three tables because it is three verbs and two questions: kiro-cli's fire-and-forget `_session/steer` (`ACP_BACKENDS_STEER`), an awaited steering request (`ACP_BACKENDS_STEERING_REQUEST`): the `_session/steering` request of codex-acp and claude-agent-acp, whose answer (`injected` / `startedNewTurn` / `failed`, and claude's `promptRequired`) is the delivery evidence, and goose's `_goose/unstable/session/steer`, which only `AcpClient` speaks (`_CLIENT_STEERING_REQUEST_METHODS`); and opencode's second `session/prompt`, which joins the running loop and is answered at the same idle as the turn (`ACP_BACKENDS_STEER_CONCURRENT_PROMPT`, spoken only by `AcpClient`). The handle speaks `_session/steering` for codex; `AcpClient` speaks it for claude, which runs one adapter per session, so the turn's own read loop reads the answer. claude earns membership on its own evidence, driven live on 0.65.0 and 0.89.1 (real adapter, Agent SDK and `claude` binary, model API served locally): the adapter advertises `initialize._meta.steering.supported`, pushes the text into the running Agent SDK turn and holds that turn open until a result answers the steer, so the model's next request carries the steered text and the `session/prompt` terminal follows its reply; a request sent with `idleBehavior: "promptRequired"` to a session whose turn has settled runs nothing and answers `promptRequired`. 0.64.x answers `injected` and then ends the turn without running the text, so `AcpClient` speaks the request only from 0.65.0 (`CLAUDE_ACP_STEERING_MIN_VERSION`). So a claude steer sent straight away is True only for `injected` into the same still-running turn; one that arrives while a tool call of the turn is open, or behind a held one, is held and returns True. A call is open from its `tool_call` frame until a frame for it carries a terminal status, and on claude (`ACP_BACKENDS_SETTLED_TOOL_CALL`) that `tool_call` frame itself counts: the adapter reports a refused sub-agent launch, and a `SendMessage` it did not deliver, as one `tool_call` with its final status and no update after it. `_send_held_steers` sends the held steers oldest first once no tool call is open, because claude moves a running tool to the background on a steer and ends the turn early. Any claude steer is reported consumed at a clean `end_turn` and is queued on every other answer or ending -- including a turn that ends before the steer lands or is sent -- and a held steer whose delivery is unresolved at the turn's end (`held_steers_possibly_delivered`) is queued marked possibly delivered. A Stop (a cancel, or a `cancelled` stop reason) is the one exception, and the shared runtime's own watchdog cancel counts as one (a stalled tool, answered or not, and a stale probe nobody answered, through `_close_after_own_cancel`; a stale probe the agent answered ends at the prompt's own terminal, which releases them too): it reports the steers a model cycle had already started on, because claude keeps them through `session/cancel` (`acp.steering_wire.ClaudeSteerRuns`: the steer's `injected` answer, then a cycle result, then that session's own text, thought or tool call). A claude session below 0.65.0, or one whose handshake did not advertise the request, takes no steer and its steer queues; the harness card's `mid_turn_steer` line reads membership only, so a new dashboard chat whose adapter reports a release below its steer floor (claude-agent-acp 0.65.0, or goose 1.38.0, the first release with `_goose/unstable/session/steer`, block/goose#9560) gets one notice row naming the installed version, the minimum and the upgrade command (`steer_version_issue`, read through `AcpProvider.steer_upgrade_notice`). The session still runs; a session that reports no readable version gets no notice, as pi's floor reads it. A goose outside the release Crew tested it on (1.62.x, the recorded binary of the goose captures and the VERIFIED RANGE beside `ACP_BACKEND_GOOSE`) gets one more notice row naming the installed version, the tested range and the command that installs 1.62.0 (`untested_version_issue`, read through `AcpProvider.tested_version_notice`); it is a warning, and the session runs. A codex-acp outside the major the Real Adapter Contract lane runs (2.x, the 2.3.0 pin in `test/real_adapters/package.json`) gets the same row, naming the command that installs that major. A claude-agent-acp outside 0.115.x and a pi-acp other than 0.0.35, the lane's pins for each, get the same row, naming the command that installs the pinned release. A kiro-cli outside 2.27.0 to 3.x (`KIRO_CLI_TESTED_RANGE`: from the highest kiro-cli version gate to the end of the newest captured major, which `test_real_adapter_fixture_pins.py` holds every live kiro and KAS capture inside) gets the same row; an older one is told to run `kiro-cli update`, a newer major that a Kiro Crew update moves the range. A KAS on the relay route gets the row for the kiro-cli it runs under (`KasHarness.untested_version_notice`); the bundle route runs the pinned engine and gets none. A dsh outside 0.2.x (the lane pin `@deepseek-ai/dsh` 0.2.2-rc.5) gets the same row, naming the command that installs it; dsh-acp reports `agentInfo.version` 0.0.1 on every release, so the version is read from dsh's own npm manifest when a per-session client spawns it (`TESTED_VERSION_READ_AT_SPAWN`, `harness_installed_version`), and an unreadable manifest gets no row. Crew's claude reject is a `deny` without `interrupt`, which does not end the turn, so a denial drops no claude steer; a cancel still can, which is why claude is in `steer_needs_loss_recovery` with codex. `AcpClient` sends no claude steer while its turn is parked on an approval either: nothing reads the answer until the approval is answered, so the steer is queued. A user's steer reads any of them (`supports_steer` on the handle is the union of the first two, and on the client and the card's `mid_turn_steer` line the union of all three); a deny notice steered into a refused turn reads `ACP_BACKENDS_STEER` alone through `supports_refusal_steer`, and taking back a steer the turn has not read reads `ACP_BACKENDS_STEER_RETRACT` through `supports_steer_retract` (kiro-cli's `_session/steer/clear`; KAS answers the same request but names steers its turn already read, so it is not a member), because codex's approval answer cancels the turn and drops what was injected into it. For the same reason the handle sends no codex steer while a turn is parked on an approval; the steer is queued instead. A steer codex accepted is not safe from a LATER denial or a cancel either: codex drops it with the cut turn. So a codex steer is reported consumed only when its turn ends cleanly, with no denied approval, no cancel and no refusal; on any other ending nothing is reported and the composer's pending entry is queued by the turn's teardown, so the text runs as its own turn instead of being lost. Only the dashboard composer keeps such an entry, so only it steers codex: `steer_needs_loss_recovery` makes `AcpProvider.supports_steer` False and `AcpProvider.steer` refuse, which sends the messaging channels and Side Chat down their queue paths, and `spawn_steer` refuses with `steer_unsupported` in favour of `mode='follow_up'`. The composer's wait for codex's answer is bounded below the browser's send abort, and a slower answer takes the queue path. An opencode steer follows the same consumed-only-at-a-clean-end rule with different evidence: the turn's clean `end_turn` must come with the steer's own `end_turn` answer within a short grace and with no other loop's output before it, and no approval in the turn may have been denied, because a denial ends opencode's loop before it reads what came after it. A steer whose turn ended first runs a loop of its own; the client cancels it and drains its frames, at the turn's end or before the next prompt, so none reach another turn, and the composer queues the text. An opencode build that refuses a second prompt answers it with an error, which is the same queue path. A codex steer is at-least-once: codex-acp orders the steering answer against the prompt's terminal in no way and sends no consumption echo, so an `injected` answer read after the terminal, or a steer codex acted on before a later cut, leaves the steer queued as well, and it runs a second time as its own turn. goose earns the same membership on its own wire, measured on a live goose 1.54.0: the steer names the run goose announced in `session_info_update._meta.goose.activeRunId`, the answer `{runId, messageId}` means queued for that run, and goose echoes the steer as a `user_message_chunk` marked `_meta.goose.steer` with the same `messageId` once the turn reads it; that echo, matched by id, is the only thing reported consumed. A steer still queued when the run ends is discarded by goose (a cancel after the answer leaves no echo and no model call sees the text), so the composer's pending entry is queued by the teardown, and `steer_needs_loss_recovery` routes every other surface to its queue path, as for codex. No goose steer is sent between turns, before the run id arrives, or while an approval is open. `store_session_config` is the same case for a model list: a host whose models arrive as a `model` select in `configOptions` rather than as a `models` object has them folded in by `session_models_envelope`, gated on `ACP_BACKENDS_ADVERTISED_MODEL_SELECTION` and read by BOTH the session-init capture and the entitlement probe, or its picker is empty on the runtime path while full on the client one and the probe cannot heal a degraded snapshot. **A COMPLETENESS gate backs all of these, because the per-site pins above only catch the sites that exist.** Two halves in `test_harness_parity.py`: every runtime-path per-host answer is asserted equal to its table for every backend in `ACP_BACKENDS_KNOWN` — not only for the hosts the site was written against, so a divergence is caught before a third host is admitted — and every backend-identity comparison in `acp/runtime.py`, `acp/session_handle.py` and the runtime and session_handle owner modules their code moved to must appear in `_DECLARED_IDENTITY_TESTS` with a reason, so a NEW site answering from identity goes red until its author either points it at the table that already answers it or records why identity is honest there. The declaration list is pruned by its own test, so it cannot rot into a blanket pre-approval. One gate run answers for every site and every known host at once, which is what a per-site pin cannot do. Every *tuning channel* follows the same rule, one set per channel because a harness can implement one and not another: `ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION` (model switch), `ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION` (effort push), `ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS` (whether an advertised `<model>[<effort>]` id is applied as two config-option writes -- and, with it, whether a refusal of an advertised id reads as an adapter mismatch rather than an entitlement verdict), and `ACP_BACKENDS_KIRO_SLASH_COMMANDS` — membership in the last decides who is sent `_kiro.dev/commands/execute`, `/effort` included. Which fact says a level applies at all is its own opt-in set too, not a channel: `ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION` hands the question to the advertised option for every session, and `ACP_BACKENDS_DEFAULT_PSEUDO_MODEL` (claude) hands it over only while the session serves no concrete id (the head of the advertised list, or none), where the registry cannot name the model; a concrete id there keeps the registry answer. The two effort channels are disjoint sets (a test pins it): KAS is outside the command set because it refuses the verb with `-32603` (`test/fixtures/acp_frames/kas/commands-refused-live.jsonl`) and takes effort as a config option only. Every effort site reads the channel through `capabilities_for(backend)` (`effort_via_config_option` / `effort_via_slash_command`), never raw set membership. The kiro-cli-or-KAS branch of the effort live path (`clear_effort`, the unpinned re-apply) reads `ACP_BACKENDS_KIRO_FAMILY` instead, a family set rather than a capability; the workspace `cli.json` **effort** keys have their own narrower reader set, `ACP_BACKENDS_EFFORT_OVERLAY` (kiro-cli only), which every site that writes, reads back or clears them is gated on, because KAS never opens the file and the file is shared by every session in the work dir; the Tool Search keys in that same file have a narrower reader set too, `ACP_BACKENDS_TOOL_SEARCH_OVERLAY` (kiro-cli only), because KAS takes that setting from `initialize`'s `_meta.kiro.settings` instead — `ACP_BACKENDS_CLIENT_META_SETTINGS`, read by the harness's `client_meta_settings` and filled by `AcpRuntime._handshake_client_capabilities`. A harness in none of these must not inherit a channel that answers `-32601`, nor collect an overlay it never reads and the membership-gated clear can never remove, nor have a settings channel it never opened filled for it. Running on the shared `AcpRuntime` does not imply reading that overlay: `AcpProvider.is_acp_runtime_backend` reads `ACP_BACKENDS_ACP_RUNTIME` and answers the TRANSPORT question only, so the overlay sites key off the overlay's own reader sets (`ACP_BACKENDS_EFFORT_OVERLAY`, `ACP_BACKENDS_TOOL_SEARCH_OVERLAY`) rather than off it — codex and KAS run on the runtime, read no `cli.json`, and take effort over `session/set_config_option`. `ACP_BACKENDS_MCP_CONFIG_HOT_RELOAD` follows the same rule for a *skip*: membership is what lets the dashboard's MCP sync leave running sessions alone after a config write, because the harness reconciles the agent file itself (kiro-cli, from the release its reconcile was verified on; `mcp_hot_reload.py` holds every live process to that floor, read from its own `initialize` handshake). A harness that never demonstrated the reconcile would otherwise have its users' freshly installed servers stay unmounted with nothing red to say why. `ACP_BACKENDS_MCP_WIRE_REINJECT` is the OTHER way that same skip is earned, and it is a separate set because it is a separate property: KAS's servers travel inside its projected agent and the engine registers the batch once, so no file watcher applies a change there; Crew re-sends the projection at the session's next turn boundary (`session/close` of the resident session, `session/load` of the same id with the new batch, `session/set_mode` -- measured in `test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl`; a re-sent `set_mode` and a load of a resident session were both measured ignored). `AcpSessionProvider.mcp_config_wire_reinject` declares it, `mcp_hot_reload.live_sessions_apply_mcp_live` reads both sets, and the mark that makes the skip correct (`mark_mcp_config_changed`) is handed only to members. The added path adapts to the seams the first load already runs through -- `AcpRuntime.load_session` with every guard it carries -- and adds nothing to the kiro-cli path, which keeps its own watcher. `ACP_BACKENDS_TEMPLATE_ADDITIONS_AT_SPAWN` is the same rule for a template Crew does not own: membership is what lets a server the user approved for it reach its sessions without Crew writing the spec, because the member reads the spec per session (KAS over the wire, claude and codex through the `session/new` array, each with a live capture of a spec-declared server running); kiro-cli loads that template off disk with no per-session channel and is not a member, so `template_mcp_additions.addition_support` answers unsupported there rather than writing a file Crew does not own. `ACP_BACKENDS_POD_HOME_REMAP` is a further instance and the clearest illustration of why one set per capability matters: it decides whose pod-spawned child has its ambient `HOME` relocated so the harness's `$HOME`-derived OAuth grant store stays pod-scoped (`acp.client_spawn_env._apply_pod_home_remap`). Its membership is identical to `ACP_BACKENDS_INTERNAL_SANDBOX` today, and reusing that set would still be wrong — "carries its own OS sandbox" and "relocating `HOME` moves its credential store" are different properties, so a harness added there for sandbox reasons would silently inherit credential relocation it never opted into. A channel's option ID is a per-harness spelling rather than a membership question, so it is resolved through `effort_config_option_id(backend)` (default `effort`, which claude and opencode take; `EFFORT_CONFIG_OPTION_IDS` names the exceptions: `reasoning_effort` for codex and deepseek, `thinking_effort` for goose, `effortLevel` for KAS, `thought_level` for pi) and read at every effort site; a site naming one spelling writes an option the other adapter answers "unknown config option" to, which each caller reads as "no effort selector" and skips, so the failure is silent and the session runs a level the UI does not report. `ACP_BACKENDS_SIDE_READONLY` gates whether a Side Chat turn may execute read-only tools under `READ_ONLY` at all: a harness's own pre-approval surface is one the host gate cannot see, so a member confines its side session where that surface cannot reach a write (kiro-cli through the derived `<agent>--readonly` spec read off disk, KAS through the same spec received as a projected custom agent with its `permissions` emptied, claude through a session started with only its read built-ins and pinned to `default` mode, goose through a goose home of its own under the session's scratch window with no `permission.yaml` and no MCP server, and deepseek through Crew's verified gate plugin with stock-tool ownership proved per call), and off the set the side turn runs `REJECT_ALL` (see `side.md`). A KAS member proves the same reads as kiro-cli: its tool_call frame names no tool, so the gate reads the permission frame's engine-written `_meta.kiro.toolId` under its kiro-cli policy name, on KAS alone (`kas_builtin_ids`), and five ids reach the host read-only allowlist (`read_file`, `list_directory`, `grep_search`, `file_search`, and `remote_web_search` under `web_search`, as kiro-cli's `web_search` does); an MCP tool that calls itself `read_file` carries a server and is refused (`test_side_readonly_kas.py`). A goose member proves a read from the (extension, tool) pair goose stamps, as written: `(developer, tree)` and `(developer, read_image)` only, so a server named `developer` serving `tree` (stated `developer__tree`) is refused (`test_side_readonly_goose.py`). A deepseek member proves only stock dsh-owned `read`, `grep` and `glob`: the verified gate plugin turns stock tool allows into asks, the cached tool name maps to the read-only policy identity only on a READ_ONLY turn, and unknown, shadowed, MCP, pathless, relative-path and command tools remain refused (`deepseek_read_only_owner_issue`, `test_side_readonly_deepseek.py`). `ACP_BACKENDS_MARKDOWN_AGENT_SPECS` (read through the harness seam `reads_markdown_agent_specs`) says which hosts load the markdown agent form Crew's roster lists for every backend; a non-member is never refused before its spawn -- the existing activation guard is where a markdown-only agent already fails, and membership only decides whether that refusal explains the markdown file or the missing JSON one. The same membership reaches the agent pickers as data, never as a gate: `GET /api/agents/catalog` sends `markdown_spec_backends` (the set, config spelling), `markdown_refused_backends` (the `Routing.AGENT_SPEC` hosts outside that set, which are the hosts whose activation guard refuses; a test pins this to the harnesses' `verifies_agent_activation` and `reads_markdown_agent_specs` answers) beside the asking chat's `session_backend` and a per-row `markdown_only`. A picker badges such a row "KAS only" only on a refusing host, and leaves it selectable.| `test_harness_parity.py::test_session_sharing_is_opt_in`, `test_kas_subagent_sharing.py`, `test_harness_parity.py::test_steer_is_opt_in`, `::test_model_switch_channel_is_opt_in`, `::test_effort_channel_is_opt_in`, `::test_only_overlay_readers_are_written_to`, `::test_mcp_config_hot_reload_is_opt_in`, `::test_mcp_wire_reinject_is_opt_in`, `test_kas_mcp_live_reinject.py`, `test_acp_pod_home_remap.py::TestTheCapabilitySetIsItsOwnDecision`, `test_acp_codex_harness.py::TestTheEffortChannelIsReadFromItsOwnTable`, `::TestWhatTheHandleAdvertisesForCodex`, `test_acp_kas_effort.py`, `test_codex_steering_request.py`, `test_claude_steering_request.py`, `test_settled_tool_call.py`, `test_steer_requeue.py::TestSteerRequeueOnTurnDeath`, `test_goose_steer_request.py`, `test_opencode_concurrent_prompt_steer.py`, `test_harness_parity.py::test_steer_advertisement_matches_the_steer_table`, `::test_agent_activation_by_mode_matches_the_routing_table`, `::test_the_model_select_fold_matches_the_advertised_selection_table`, `::test_the_session_mcp_array_is_mirror_built_for_exactly_the_mirrored_hosts`, `::test_every_runtime_path_identity_test_is_declared`, `::test_the_identity_test_declarations_are_all_still_live` | `providers/acp.py` (`AcpProvider.is_session_sharing_eligible`), `acp/kas_subagent_sharing.py` (`runtime_hosts_subagents`), `providers/acp_model_effort.py` (`change_effort`, `clear_effort`, `_apply_initial_effort`), `providers/acp_cli_overlay.py` (`_apply_effort_overlay`, `_apply_tool_search_overlay`), `providers/acp_turns.py` (`stream_command`), `acp/client_class.py` (`AcpClient.supports_steer`, `steer_needs_loss_recovery`, `held_steers_possibly_delivered`), `acp/_dispatch_parts/tool_result_events.py` (`settles_on_arrival`), `acp/client_turn_control.py` (`_steer_via_steering_request`, `_release_held_steers`, `_send_held_steers`, `_send_steering_request`, `_steer_via_request`, `_steer_via_concurrent_prompt`, `_settle_concurrent_steers`), `dashboard/chat_turn/steer_queue.py` (`_mark_held_steers_possibly_delivered`), `dashboard/chat_turn/turn_entry.py` (`_turn_release_handles`), `acp/client_spawn_env.py` (`_apply_pod_home_remap`), `acp/session_handle_class.py` (`AcpSessionHandle.supports_steer`, `supports_refusal_steer`), `acp/session_handle_steering.py` (`_steer_via_steering_request`), `acp/session_handle_model_selection.py` (`store_session_config`, `models_from_config_options`), `acp_backends.py`, `mcp_hot_reload.py` (`mcp_hot_reload_supported`, `live_sessions_apply_mcp_live`), `acp/session_provider_mcp_reinject.py` |
| H7 | `is_kiro_cli` is a positive Kiro test at every call site. It drives internal-sandbox delegation: macOS skips Kiro Crew's seatbelt because Kiro's sandbox cannot nest inside it, and Windows permits the official Kiro backend to run despite having no Kiro Crew OS wrapper. Passed for a harness with no internal sandbox, it hands isolation to a layer that never starts; this is the only Group B row that is also a security invariant. **Windows requires `is_kiro_cli is True` exactly** — `None` and `_spawns_kiro_cli` basename inference can never grant the backend-less-host exception. On macOS a site may grant membership explicitly or pass `None` to defer to the positive basename test. The verdict is `spawn_delegates_to_internal_sandbox`: `ACP_BACKENDS_INTERNAL_SANDBOX` on every route, or `ACP_BACKENDS_RELAY_INTERNAL_SANDBOX` when the spawn plan states `kiro_cli_internal_sandbox` -- KAS's relay route is the kiro-cli process and starts kiro-cli's seatbelt on macOS with its switch on, while its bundle route runs Node and keeps Crew's layer. The KAS relay never claims it on Windows: measured there (kiro-cli 2.35.1), its KAS child runs unconfined with the switch on or off, so Windows keeps the no-backend path for KAS. The runtime driver decides it from the plan, after the plan is resolved, and every reader (the wrap flag, the verified workspace, the voice-runtime guard) takes that one answer. | `test_harness_parity.py::test_is_kiro_cli_is_positive`, `::test_kas_bundle_route_keeps_crew_sandbox`, `test_sandbox_argv.py::TestKiroInternalSandboxExclusion` | `acp/launch.py` (`launch`, the one tail both drivers take, for every known host), `acp/runtime_spawn_launch.py` (`_spawn_admitted`), `acp/client_spawn_env.py` (`apply_pod_bundle_spawn`), `agent_sdk/backends.py` (`spawn_delegates_to_internal_sandbox`), `sandbox_wrap.py` (`wrap_argv`), `sandbox_delegation.py` (`_spawns_kiro_cli`) |
| H8 | New harness identifiers live in `agent_sdk/backends.py` — a LEAF module behind the agent-SDK boundary, so every consumer can name the constants rather than copy them — and are added to `ACP_BACKENDS_KNOWN`; every capability set is defined there or in one of the leaf `backends_<role>.py` owners that `VOCABULARY_PATHS` lists and the module re-exports, and is a subset of it; and `AcpProvider.__init__` rejects anything outside it. `ACP_BACKEND_KIRO` is the empty string, so a value that falls through every identity check spawns `kiro-cli` under a foreign label. `acp/types.py` and the `acp_backends` shim both re-export the vocabulary and remain import sites for existing callers. | `test_harness_parity.py::test_capability_sets_are_subsets_of_known_backends`, `::test_unknown_backend_rejected_at_construction`, `::test_codex_is_selectable_and_answerable` | `agent_sdk/backends.py` (`ACP_BACKENDS_KNOWN`), `providers/acp.py` (`AcpProvider.__init__`), `scripts/check_harness_parity.py` (`VOCABULARY_PATHS`) |

The memory pin (`userMemoryOptIn: {"enabled": false}` while a memory provider replaces Crew's memory, `memory_provider.harness_pin`) follows H6: it rides the same settings channel inside the same `client_meta_settings` branch, so a harness is pinned by that positive membership and a harness without the channel is sent nothing.

The value that clears an effort level LIVE is per-harness vocabulary, like the
effort option's id: `effort_config_option_clear_value(backend)` reads it from
`EFFORT_CONFIG_OPTION_CLEAR_VALUES`. Only claude has a row (`default`, measured in
`test/fixtures/acp_frames/claude/effort-clear-live.jsonl`). `clear_effort` writes
it when the session advertised it and nothing is inherited, and every backend
without a row keeps the session reset, as does a claude session that did not
advertise the value, refused the write, or inherits a level. The factory computes
`inherited_effort` only for a backend with a row, and the kiro-family branch never
reads it or `every_model`.

`ACP_BACKENDS_MEMBER_CAPABILITIES` is the H6 opt-in for loading an enrolled
member's saved agent spec. Kiro and KAS belong natively (kiro-cli reads the
saved file at spawn; KAS receives it whole as `_meta.kiro.customAgents` and
activates it by `session/set_mode`). Claude, Codex and DeepSeek confirm the
exact spec consumed by their MCP projection after session creation or load
(Claude's projection must also be governed). pi confirms the same way with no
mirror: the consumed spec is the parse its member mounts and zero-tool answer
come from (`AcpClient._mirrorless_member_mounts`). A pi crewmate DM session
carries its spec's own MCP servers too, the same set a mirrored harness builds
from the same spec, held to the spec's `tools` allowlist; a server with a
switched-off tool is withheld whole, because pi has no per-call deny channel to
refuse the switched-off tool while keeping the server. Any other pi session (the
main chat, a worker it opens) carries only Crew's own control plane (`kirocrew-core`,
`kirocrew-cron`) from that set, when its spec's `tools` names them or the agent has no
spec file Crew can use (missing or refused), with its own identity and under the same
whole-server withhold. On a member session pi's
pooled stubs pass the spec's `tools` allowlist, as a mirror's do. strands is outside every
member-facing set (`ACP_BACKENDS_MEMBER_CAPABILITIES`, `ACP_BACKENDS_MEMBER_DISPATCH`,
`ACP_BACKENDS_MEMBER_PANEL`, `ACP_BACKENDS_MATE_WORKER_KIT`): a member or worker
session's Crew servers (`kirocrew-core`, the dashboard and panel mounts) are stdio
children inside its sandbox, and the enforced credential mask hides the gateway
credential from them, so their gateway-backed calls would be refused. Its mirror
already confirms a saved spec (`strands/saved-spec-projection-live.jsonl`, recorded
with no mask); it joins once a host-side control-plane transport exists.
`ACP_BACKENDS_MEMBER_TOOL_LIMITS`
(Kiro, KAS, claude) says which honour a saved spec's per-tool `disabledTools`; on any
other backend such a spec is refused before spawn with
`capability_tool_limits_unsupported`. kiro-cli reads the field off the saved
file. KAS's wire discards it from the server entry, so the projection carries
each switched-off tool of a launched server as `@<server>/<tool>` in the
agent's `excludedTools` (`kas_tool_limits.disabled_tool_exclusions`), the carrier
the Bot worker uses; KAS tags each MCP tool `@<server>/<tool>` and drops
one whose tag equals an `excludedTools` entry. The harness adds the global
`~/.kiro/settings/mcp.json` switches the same way (`kas_tool_limits.with_switched_off_tools`):
the dashboard's tool-off action (`api_mcp_toggle_tool`) writes there, and the spec rebuild
never copies one onto Crew's own servers. claude carries each one as a
`permissions.deny` rule in the settings Crew governs, the authored seed or the
inline settings beside a project-owned file (`session_mcp_deny_rules`). The rule
is spelled the way Claude Code names the tool, each character outside
`[A-Za-z0-9_-]` written `_` (`claude_mcp_names.claude_mcp_tool_name`), because a
rule naming `dot.probe` raw matches no tool. A session whose settings Crew does
not govern gets no MCP array at all, so the limit never rides on an ungoverned
surface. The captures are `claude/member-tool-limits-live.jsonl` and
`claude/member-tool-limits-inline-live.jsonl`: the switched-off tools never reach
the model's tool list while their siblings ask and run, and
`claude/member-tool-limits-raw-spelling-live.jsonl` shows a raw dotted rule
letting its tool run. A member DM whose
`agent.member_acp_backend` is `kiro` runs on KAS (the loader reads it so), so
it honours them too. A Bot's WORKER runs a spec built per session
from the worker base plus that Bot's file (`mate_worker.worker_session_spec`,
the one harness-neutral seam), carried the way a member chat's saved spec is.
`ACP_BACKENDS_MATE_WORKER_KIT` (KAS, claude, codex, pi) names the hosts that
carry it: KAS's projection reads the seam; the mirrored hosts read it through the
session MCP projection, keyed by the session (`acp.session_mcp._crewmate_worker_spec`),
and so does pi, which has no mirror: Crew's own resolver
(`AcpClient._mirrorless_member_mounts`) reads that projection by the worker's key,
mounts its servers (`_broker_only_spec_mounts`) and passes the pooled stubs through
its `tools` allowlist on a session `members.is_crewmate_worker_session` names, and the
per-session handoff carries them to the gate extension.
kiro-cli is a member backend but not in the set: it reads `--agent` off disk from
`~/.kiro/agents/`, where the worker spec is not, and has no per-session channel. A
worker takes its Bot's backend (`members.select_provider_backend` routes a
key `mate_worker.note_worker_session` published, identified positively by its
record: a `template` selection on `kirocrew-mate-worker` with a member id), and it
is refused with the member chat's codes: outside `ACP_BACKENDS_MATE_WORKER_KIT`
(`capability_harness_unsupported`, at `session_create` and before spawn through
`mate_worker_kit_supported`), and, when the Bot's file turns off
single tools (an entry's `disabledTools`, or a server or native tool its own
`excludedTools` names, as a copied kit keeps them;
`mate_worker.crewmate_tool_limited_servers`),
outside `ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS`
(`capability_tool_limits_unsupported`, before spawn). That set is the worker's
own because the worker's limits travel differently from a member chat's: the
worker spec rewrites every switched-off tool into `excludedTools`, which KAS
projects, so KAS (the default backend) honours them and is in the set. claude
honours their MCP half and the native tools its table maps, not all of them, so it
is in `ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS` (KAS, claude) and not in the whole
set: a `disabledTools` entry, an
`@server/tool` and a whole `@server` become `permissions.deny` rules derived from
the worker's own spec, keyed by the session
(`acp.session_mcp_crewmate.crewmate_worker_deny_rules`, the read its array is
built from). claude is also in `ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS` (KAS,
claude): a native-tool exclude its built-in table covers (`shell`, `fs_write`,
`@builtin/<tool>`, a tag such as `write`;
`agent_sdk.claude_worker_tools.CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL`) rides the session's
`tools` option as an allow-list of the built-ins of the native tools the worker
keeps (`claude_worker_builtin_tools`, carried on `SessionProjection.builtin_tools`),
so a built-in the table does not list is withheld too, and no settings file can
add one back. The same option carries a named agent's own `tools` list outside a
Bot: an agent whose spec Crew does not write and whose list leaves out a row keeps
only the built-ins of the rows it grants (`claude_agent_builtin_tools`, the same
table read as an include list), so a spec that lists only `read` runs no shell or
write built-in on claude either. Any other native entry (`use_aws`, a bare `@builtin`), a wildcard, or a
`disabledTools` that is not a list of tool names (`mate_worker.uncarried_tool_limits_of`)
is still refused. The captures are `claude/worker-tool-limits-live.jsonl`, where each of the
three MCP limits kept its tools out of the model's list while their siblings asked
and ran, and `claude/worker-native-tool-limits-live.jsonl`, where a worker excluding
`shell` and `fs_write` was offered no command-running or file-writing built-in, its
deferred MCP tool still loaded and ran, and a subagent it started had the same tools. codex is in none of the three sets:
its worker capture shows no single-tool limit held. codex is in the kit set on its own live capture
(`codex/worker-kit-live.jsonl`): its mirror hands the session key to the
projection, so the worker's array carried the Bot's server and the worker
called it. pi is in the kit set on its own live capture too
(`pi/worker-kit-live.jsonl`): the handoff for the worker's key carried the Bot's
server (the same resolve with no key carried none), and the worker called it
through the gate. pi is in none of the three limit sets: it has no per-tool deny
channel, so a limited worker is refused there before spawn, and a worker whose kit
cannot be read or whose limits it cannot carry is refused by its array's own read
rather than run as plain chat. deepseek builds its array through the same projection but is outside
`ACP_BACKENDS_MATE_WORKER_KIT` until a live capture of a worker session lands, so
a worker there is refused. Both providers answer `mate_worker_kit_supported`,
`mate_worker_tool_limits_supported` and `mate_worker_mcp_tool_limits_supported`
from the three sets. The worker's prompt (its
principles, then its Bot's) rides the `[AGENT SYSTEM PROMPT]` block only on
`ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT` (claude, codex, pi), the kit
hosts whose mirror rules `Concern.PROMPT` `WITHHELD`, and pi, which has no mirror
and reads no Crew spec prompt; KAS's wire spec carries it.
Which channel a worker session uses is its live provider's answer
(`mate_worker_prompt_in_context`), recorded at allocation, so a later change to
`agent.member_acp_backend` does not move a running worker's prompt. The
single-tool refusal is decided again inside the projection, on the same read of
the Bot's file the worker spec is built from (`resolve_worker_spec`
`refuse_tool_limits`); the allocation's earlier check is a fast path. What reaches the worker
past that is what the member path carries on that host: the mirrored hosts
report `excludedTools`, hooks, `toolsSettings`, native-tool restrictions and
auto-approval shortcuts as projection gaps
(`agent_capabilities_consumed.projection_gaps`). On KAS a worker spec with no
`prompt` goes out as `"prompt": ""`, which KAS runs on its own default prompt, as
kiro-cli does; Crew's background-worker brief is `kirocrew-lite`'s alone (
[acp-client](acp-client.md) § v2 parity of the projected entry). Pinned by
`test_harness_parity.py::test_the_mate_worker_takes_the_member_rule` and
`test_mate_worker_harnesses.py`.
This is separate from session sharing and per-session member dispatch. Both `AcpProvider` and
`AcpSessionProvider` answer `member_capabilities_supported` from this set.
Support alone does not prove a template is loaded: dedicated runtime ownership,
liveness, native activation or projection consumption, saved-version checks and
MCP readiness still apply. The projecting backends report unsupported native tool restrictions,
per-tool mounts, hooks, toolsSettings, excludedTools and auto-approval shortcuts as projection gaps; those
sessions start but remain unverified rather than claiming full-spec parity. Pinned by `test_harness_parity.py::test_member_capabilities_are_opt_in`
and `test_session_capabilities.py::test_real_session_provider_member_support_is_explicit`.

`ACP_BACKENDS_COMPACTION_REPORTED` is the H6 opt-in for anything Kiro Crew sends
once per engine conversation and sends again when the conversation may have lost it. It is
`ACP_BACKENDS_SENT_IMAGE_RECORD` under the name of what it means (one list, defined
from it in `agent_sdk/backends_turns.py`): the harnesses whose compaction, started
by Kiro Crew or by the harness itself, sends a frame this client reads (kiro, kas,
codex, claude). Its reader is the reply-format rules block: the context builder
asks the turn's provider (`LLMProvider.reports_compaction`, False on the base
class) and binds the block as the provider's delivery envelope only on a True.
A harness outside the set, a provider that does not say, and a turn with no
provider all get the rules on every message, so a harness that has not been shown
to report its compaction never inherits the saving
(`test_reply_format_once.py::TestEveryMessageWhereTheBlockCannotBeTakenOut`, a
table over every selectable harness).

`ACP_BACKENDS_NATIVE_TODOS` is the H6 opt-in for the harness-native `/todos`
command. Only Claude belongs today. Before acquisition, the dashboard asks a
positively live provider's `SessionCapabilities.supports_native_todos` field;
otherwise it asks `capabilities_for(select_provider_backend(session_key,
member_acp_backend, acp_backend))` for every provider axis. The acquired provider's
capability is the final confirmation, so an unknown backend and a newly registered
backend both fail closed until their adapter explicitly joins the table.
The public schema admits only `agent.provider = "acp"` (H2); a dormant
`"claude_code"` provider label does not select the Claude harness or grant native
`/todos`. The public factory selects through `select_provider_backend` even if
a caller injects that unsupported label. An edition adding a provider seam must
define its allocation and capability authority rather than inherit a label-based
exemption.
`ACP_BACKENDS_HARNESS_OWNED_SLASH_COMMANDS` is the H6 opt-in for forwarding ANY
leading-slash word to the harness raw, not only kiro-cli's command names: Claude
Code resolves `/review`, `/init`, `/security-review`, `.claude/commands` and skills
by name inside `session/prompt`. Only Claude belongs today. The slash gate and the
app-grant send refusal both ask `_harness_forward` (the refusal through `_forwards_harness_command`), which reads `SessionCapabilities.runs_own_slash_commands`
from the backend the `/todos` gate resolves (a positively live provider first, else
the member-aware `select_provider_backend`), so a member pinned to another harness
is not misrouted by the default. The dormant `"claude_code"` label still grants the
same rule. A quick-prompt macro and the dashboard's local commands win first. Only a
leading-slash word outside kiro-cli's command names triggers the backend lookup, so
plain text and kiro-cli's own commands take the path they took before. On a backend
in `ACP_BACKENDS_ADVERTISED_PROMPT_COMMANDS` (KAS), the same predicate also forwards a
message that is exactly `/<name>` of a row the live session advertised with
`_meta.kiro.type: "prompt"`; skill, steering and custom-agent rows, text after the
name and unadvertised names keep the prompt path, and a row a skill, steering file
or agent also lists under its name is not kept as a prompt. The app-grant refusal
reads the forward as it reads claude's, and an app's turn (`_turn_actor == "app"`)
never takes it: the refusal judged the send on arrival, maybe before the session
advertised the prompt, so the words stay text. Nor does a turn restored from disk,
whose entry names no actor. Forwarding
and mirroring are separate: a word only this set forwards still mirrors its echo
and reply to linked surfaces, so a Slack sender hears the answer.
An unsupported pre-acquisition answer refuses without cold-starting or waiting
for a provider. Refusal preserves
live Slack OPTIONS and the context owed by a first claim, including speculative
resume, while completing that claim's session-start bookkeeping. The sibling
`/compact` gate may refuse before acquisition; when no positively alive provider
exists, it uses the factory's member-aware `select_provider_backend` authority.
`GET /api/slash-commands` lists for the chat the composer names (`?slot=`): its
backend comes from the same `_slash_command_backend` the gate uses
(`agents_session_commands.menu_backend`), so a member or crewmate session routed
to a different harness gets that harness's list. A request with no slot, or with a
slot an app caller may not read as its own session, gets the default
`agent.acp_backend`. That backend decides whether the list keeps `/todos`, and it
decides the rest of the list on a harness in
`ACP_BACKENDS_LOCAL_HARNESS_COMMANDS` (KAS, Strands): the list keeps only the
commands the dashboard serves there (`/agent`, `/clear`, `/compact`, `/goal`,
`/prompts`, `/side`, `/workflow`, plus `/code`, `/context`, `/help`, `/hooks`,
`/mcp`, `/model`, `/tools` and `/usage` on KAS alone;
`kas_local_commands.local_harness_menu`), because the slash
gate reads the same set and answers every other harness command with a notice
naming the harness. A harness with a row in `ACP_BACKEND_PROMPT_HANDLER_COMMANDS`
gets the same rule, except for the harness commands in its row. Those reach the
harness as typed. Codex's row is `/compact` and `/mcp`, because codex-acp's
`classifyPrompt` runs only those of Crew's harness commands and sends any other name
to the model. On Codex the list is `/agent`, `/clear`, `/compact`, `/goal`, `/mcp`,
`/prompts`, `/side` and `/workflow`. A `/help`, `/context`, `/tools` or other
kiro-cli word typed on Codex gets the "doesn't work with OpenAI Codex. It was not
sent to the agent." notice. Codex's own built-ins (`/status`, `/review` and the
others) are not Crew harness commands, so they are not listed and stay prompt text.
The other non-kiro harnesses have rows read off their own prompt handlers: opencode,
MiMo Code and DeepSeek `/compact`; Pi `/changelog` and `/compact`; goose `/clear`
and `/compact`; Copilot `/compact`, `/context` and `/usage` (its prompt-command
allowlist); Antigravity `/usage` (the same allowlist). Their menus list the row plus
the dashboard's own commands.
On KAS, `/model`, `/tools`, `/mcp`, `/context`, `/usage`,
`/help` and `/agent` (bare or `list`) are answered by
`dashboard/kas_local_commands.py` from state
the dashboard already holds, never by the model and without a turn: `/model`
shows the slot's pin and the session's advertised list (else the recorded KAS
catalog), and `/model <id>` runs the picker's own transaction
(`slot_model.switch_slot_model`, as the slot's own turn, so a busy session defers
the pick exactly as the picker does); `/tools` reads the agent entry the session
registered with KAS (`kas_registered_agents`: `tools`, `excludedTools`, the
`allow` rules still in force, the built-ins Crew answers); `/mcp` reads the slot's
MCP session report; `/context` reads the context meter's reading (percent, and
tokens when measured); `/usage` reads the credit counter's cached reading and never
fetches one, and drops a reading published for another sign-in exactly as
`GET /api/sessions/usage` does (both read `sessions._reading_not_servable`);
`/help` lists the same `local_harness_menu` set with its descriptions; `/agent` shows the chat's
agent and `pickable_agent_names`; `/hooks` lists the hooks a turn fires (the
Hooks page's store, then the agent spec's own from `spec_hooks.turn_spec_hooks`)
by name, event and matcher, never by command. `/context add|remove|clear`, `/knowledge` (`show`, `add`, `remove`,
`update`, `clear`, `cancel`) and `/code` (`status`, `init`) are sent to KAS's own
verbs (`_kiro/session/context`, `_kiro/knowledge`, `_kiro/codeIntelligence`)
through the session handle's `kas_command_call`, which sends only those three,
only to KAS, and only when `initialize` listed the method in
`_meta.kiro.extensionMethods`; otherwise the reply says the KAS version lacks it.
A path is made absolute against the session's folder, and one to be read (`add`,
`update`) must pass `sensitive_path_refusal` first; a wildcard is refused, as each
match cannot be checked; more than 60 paths at once is refused before any is
sent. `/knowledge` is not in the `/` menu, so a user quick prompt may keep that
name. `/knowledge`, `/effort`, `/plan` and `/rewind` are
kiro-cli commands but not Crew harness commands (`_SLASH_COMMANDS`), so the gate
takes them on KAS alone (`KAS_KIRO_CLI_ONLY_COMMANDS`; a user quick prompt of
that name keeps the text path); the last three get the notice rather than
reaching the model. The other `/agent` subcommands, `/tools <argument>` (`trust`
and the like) and the other `/code` subcommands keep the notice
(`kas_local_commands.answers_locally`). Only names are shown: a server's `env`,
`headers`, `command` and `args` are never read, and the reply is redacted.

`/mcp add` and `/mcp remove` that the person typed are taken before any harness is
looked up, so every backend answers them the same way
(`dashboard/mcp_typed_command.py`, called from `_turn_slash_gate` ahead of
the backend lookup). The command is read in kiro-cli's own flag spelling (`--name`,
`--command`, `--args`, `--env`, `--url`, `--scope default|global`) and becomes the
`mcp.server` card `request_server` raises (`--scope global` is its `target`
`kiro-cli`), proposed through `handlers.change_cards_propose.propose_in_slot`, the
body the card routes share. Nothing is written until the person applies the card.
Anything else (no name, `--agent`, `--scope workspace`, `--disabled`, `--timeout`,
an unknown flag, a `/mcp remove` with any `--scope`, since the card's remove clears
every file), a messaging-channel turn, or a card the engine refuses gets one
reply pointing at the MCP Servers page. A channel turn ends before the reply
mirror, so the gate also posts that reply into the linked Slack thread, as the other
notices that end a channel turn early do. A wake, a synthetic prompt or a turn with an
actor keeps the existing path; so does every other `/mcp`.

A **route** is not a harness, and is not expressed as one. KAS runs either
through kiro-cli's relay or from Crew's own engine bundle (`agent.kas_bundle`,
or chosen automatically when the relay cannot run: `acp/kas_route.py`, which
names the route by positive facts -- no kiro-cli resolves, or its sign-in is
proven absent -- never by the absence of another harness),
and the dashboard model picker answers differently on the two: from
`kiro-cli chat --list-models` on the relay, from the engine's recorded `model`
select on the bundle (`dashboard/handlers/models_kas_bundle.py`,
[model-selection.md](../common/model-selection.md)). That is a decision over two
facts -- `acp_backend == ACP_BACKEND_KAS` AND the bundle route -- so it is the positive
two-fact predicate `agent_sdk.kas_bundle.kas_bundle_route()`, placed BEFORE the kiro-cli path in
`api_models` and never a capability set: a set keyed on the backend alone would
put the relay route (kiro-cli present, catalog printable) and the bundle route
(no kiro-cli) in one bucket, and widening the kiro-cli path to read the select
would change the Kiro path's own machinery (Group C). What is per HARNESS stays in
a set: the fact that KAS's `model` select is its catalog is recorded on positive
KAS identity in `agent_sdk/kas_model_catalog.py`, whichever route the session runs
on; the bundle route's picker reads the recording, and so does a KAS relay started
on Crew's sign-in alone, but only where kiro-cli's gate has already refused, behind
`backend == "kas"`, so the Kiro path answers as before.

### The runtime fabric's default lifts follow the session, not only the gateway

The memory and count limits the runtime fabric lifts by default
(`limits_off.OFF_BY_DEFAULT`) and its raised defaults are the gateway's when its
chats share (KAS, by positive identity). A session that arrives on another backend
on such a gateway (a Bot pin, `spawn_run backend=`, a crewmate pin) names its own at
each guard it passes (`limits_off.arriving`), and the lift holds only while that
backend is in `chat_runtime_sharing.SHARING_ON_BY_DEFAULT`. An arrival can only take
a lift away. Pinned by `test_nonkas_lifts.py`
(`test_a_non_kas_arrival_keeps_every_main_limit`,
`test_an_arrival_never_adds_a_lift_the_gateway_does_not_make`).

### Where the vocabulary is defined

The vocabulary H8 names is one import path, `kiro_crew.agent_sdk.backends`, over a
family of files. The module defines the identifiers and re-exports every other name
from the owner for its question, and `VOCABULARY_PATHS` in
`scripts/check_harness_parity.py` lists exactly these files as the places a
definition may live:

| File | Answers |
|---|---|
| `agent_sdk/backends.py` | Which ACP backends this build can serve: the identifiers, `ACP_BACKENDS_KNOWN`, the first-run set, the selectable registry, and the disposition table for every set |
| `agent_sdk/backends_launch.py` | How Kiro Crew launches a harness's process, what confines it, and how it is recognised later |
| `agent_sdk/backends_mcp.py` | Where a harness gets its MCP servers and agent specs, and how its tool surface is shaped |
| `agent_sdk/backends_members.py` | What an enrolled crew member's session may load and mount on each harness |
| `agent_sdk/backends_models.py` | How a harness switches model and reasoning effort, and which registry namespace its model ids live in |
| `agent_sdk/backends_routing.py` | How a harness is made to ask before a tool runs, and which of its requests Kiro Crew answers |
| `agent_sdk/backends_sessions.py` | Which process serves a harness's sessions, and whether a session is shared, evicted, restored or forked |
| `agent_sdk/backends_turns.py` | What a harness does inside a running turn: take a steer, compact, run a slash command, and report how the turn ended |

Where new work goes:

- A new harness id (`ACP_BACKEND_<NAME>`) goes in `agent_sdk/backends.py`, with its
  `ACP_BACKENDS_KNOWN` entry.
- A new capability set goes in the owner whose row names its question, plus its
  re-export at the foot of `agent_sdk/backends.py` and its row in that module's
  disposition table.
- A new owner is also listed in `VOCABULARY_PATHS` and imported at the foot of
  `agent_sdk/backends.py`; `test_harness_parity.py` pins the two lists equal.

### pi: what its own channels can and cannot carry

pi-acp drops the `session/new` MCP array, so pi joins
`ACP_BACKENDS_SESSION_MCP_ARRAY` on a different carrier: the launch writes the
array's composition to an owner-only handoff file bound to the session nonce and
sealed with a key only that spawn's environment carries, and
Crew's sealed gate extension registers each entry with pi's built-in MCP support
(`pi.registerMcpServer`, from `PI_MIN_VERSION`). A same-named server in pi's own
`mcp.json`, user-level or a trusted project's, outranks that registration, so the
extension refuses its tools (`acp/harness/pi.py`, `test_pi_gate_extension_mcp.py`).
The spawn of a Bot's worker, a Bot's own chat (`kirocrew-mate-conductor`) or a
conductor whose spec Crew rebuilds to its own servers
(`template_mcp_additions.INSTALLER_MERGED_TEMPLATES`) and its read-back tell the
extension that the session's grant is the handed-off servers, and
the extension then runs pi's MCP support itself
(`createMcpExtension`, exported from `PI_MIN_VERSION` on) with no config of its
own. An extension that registers `/mcp` takes the place of pi's built-in MCP
support, so the built-in one, which reads pi's `mcp.json` files, does not run in
that session, and a same-named entry in them refuses nothing there. Any other chat
keeps it.

pi takes a mid-turn steer without the adapter. pi-acp 0.0.35 serves no steer verb,
and a `session/prompt` sent during a turn is queued and runs as the next turn; pi's
own RPC can steer, but pi-acp owns pi's stdin. So `AcpClient` writes the steer as a
file for the gate extension already running inside pi (`acp/harness/pi_steer.py`,
`acp/pi_steer_turn.py`): one file per steer in the owner-only pi gate directory the
sandbox mounts read-only for pi children, sealed AES-256-GCM under a per-launch key
carried only in that launch's environment, bound to the gate nonce, the pi session id
and a strictly increasing sequence number. At each `turn_end` that did not abort or
fail the extension puts the oldest undelivered steer on pi's steering queue with
`pi.sendMessage(message, {deliverAs: "steer"})` (synchronous while pi streams, and
handed to the model as a user message), read before the next model call of the same
run, and notifies an envelope when pi starts it; that
echo (an `agent_message_chunk` carrying `_meta.piAcp.notify`) is the only thing
reported consumed. The client writes only while its prompt turn is open and removes
every steer file at the turn's terminal under the same lock; the extension retires
every steer still on disk when a run settles. A steer no turn read is the composer's
to queue, so pi joins `ACP_BACKENDS_STEERING_REQUEST` and `steer_needs_loss_recovery`
like goose (`steering-live.jsonl`, `test_pi_steer.py`,
`test_pi_gate_extension_steer.py`).

pi-acp forwards nothing of a failed model call either: the run ends `end_turn`
with no text. The gate extension records the failure at `turn_end` and, when the
run settles not aborted, notifies a nonce-bound `kiro-crew-model-error` envelope
over the same notify channel, which `AcpClient` never shows as text and fails the
turn on when the prompt answers `end_turn`
([error-handling](../common/error-handling.md#provider-failures-a-harness-writes-as-text),
`model-error-live.jsonl`).

The session's own pi process confirms what it registered: during `session_start`
the extension writes a nonce-bound receipt to the session's writable scratch window
(the gate artifact directory stays read-only) naming how reading the handoff went
(`loaded`, `none`, `unreadable`, `malformed`, or `unsealed` for a seal that does not
open under this session's nonce and key) and, per server, whether it registered it
or why not (`mcp_json`, `mcp_json_unreadable`, `refused`, `replaced`). pi runs
`session_start` handlers to completion before it reads its first RPC command, so
the receipt exists when pi-acp answers `session/new`; the Real Adapter lane
measures that on the pinned pi-acp and pi (`test_pi_real_adapter.py`). The host
reads and removes the receipt after `session/new` or `session/load` and before the
first prompt (`acp/pi_mcp_registration.py`), and sorts each handed-off server into
one of three outcomes, of which only the second is recorded on the MCP report:

- **Registered**: nothing is recorded; its own frames and the mount check speak for it.
- **Confirmed unregistered**: a handoff that did not load, or a per-server cause, is
  a FAILED row naming that cause. The host also logs each server and its cause at
  WARNING, including a same-named entry in pi's own `mcp.json` or an unreadable
  file, so a headless session exposes the cause without a UI notification.
- **Unconfirmed**: no scratch window or no valid receipt is a WARNING log line
  naming the cause and nothing on the report. It never reaches the failed bucket,
  because every reader of that bucket (the subagent spawn notice, which tells a run
  not to retry; the webhook and task result notices, which say "unusable") would
  read an unknown as unavailable. The card shows such a server as not reported, and
  later evidence for it, a frame or a mount-check row, is recorded as usual. The
  version floor is not a pin, so a missing receipt never refuses the session.

The session-open mount check sees only pooled broker stubs, cannot name why one
never arrived, and reports up to its window after the session opens; the receipt
also covers member mounts pi execs directly and is read before the subagent's one
spawn-time reading. A handoff of no servers has nothing to confirm. Each load/new
retry clears the previous child's receipt. The separate routing read-back proves
the extension loaded; it does not prove the session consumed its MCP handoff.

pi's own MCP support holds a session's first prompt at most ten seconds for its
servers, then runs without the late ones. So the extension's `before_agent_start`
holds the first run after each `session_start` until pi lists a tool under the prefix
of every registered handed-off server, at most `KIROCREW_PI_MCP_WAIT_MS`
(`PI_MCP_STARTUP_WAIT_MS`, 8 s; the extension caps any value at 8 s). The cap stays
under the client's ten-second cancel grace because pi applies a cancel sent during
`before_agent_start` only once the run starts. pi tells an extension nothing of a connection, so a handed-off server that
fails or lists no tools holds that run to the cap, then the run goes ahead; the wait
records nothing, so the receipt, the mount check and the spec writer's drop notice
still name such a server as before. Pinned by `test_pi_gate_extension_mcp.py::test_the_first_run_waits_*`.

One card line stays unavailable on pi, on a driven observation:

- **Side Chat tools.** The READ_ONLY gate would have to trust the tool NAME in the
  gate envelope, and on pi a name proves nothing: an extension that registers a tool
  called `read` replaces the built-in one (driven: the gate saw `read` and the call
  wrote a file), and user-level extensions, installed pi packages and a trusted
  project's extensions all load beside Crew's. The known route is a side-chat pi
  process launched with `-ne` (no discovered, configured or built-in extensions;
  explicit `--extension` paths still load) and `--no-approve`, so only Crew's sealed
  gate runs and the built-in names can be trusted, plus a pi tool table for the
  READ_ONLY proof and a refusal of sensitive paths that pi's own settings cannot
  pre-approve. That is a change to how side sessions launch, not a membership edit,
  and it has not been built.

### Strands: the owner, not the name, classifies a call

The Strands CLI's `tool_call` card states a `kind` guessed from substrings of
the tool name, and its permission frame describes the interrupt, not the call.
Crew's gate module therefore writes the call into the interrupt as the gate
envelope with an `owner` read off the tool object (`builtin`, `custom`,
`mcp:<server>`), and the host classifies from owner and name only
(`permission_requests.strands_envelope_identity`). Unlike pi, a Strands name
CAN prove a built-in, because ownership is the object identity the harness's
own factory built, not the name a project registered. A frame that is not the
envelope, or whose owner cannot be read, is refused. A Strands MCP tool meets a
hook matcher by its MCP forms only (`hooks.pre_tool_match_names`), never by its
bare name, so `@docs/web_fetch` does not run a `web_fetch` hook. `ACP_BACKENDS_META_IDENTITY`
does not take strands: its refusal keys on the card, which this harness never
trusts, and the envelope refusal already covers every request.

The same owner proof is what admits strands to `ACP_BACKENDS_SIDE_READONLY`: on a
Side Chat session only the harness's own `read` of an absolute path is named
`fs_read`, and every other call is refused before the gate
(`permission_requests.STRANDS_SIDE_READ_ONLY_REFUSAL`), so no shell command runs there ([side.md](side.md)).

### Heartbeat tools on a harness with no adapter-authored tool identity

The heartbeat agent has no approver behind it, so `_heartbeat_approval`
(`slack/gateway_runtime/turn_approvals.py`) approves a call only on the identity the adapter wrote under
`_meta` — `AcpEvent.mcp_identity_trusted`, `tool_name`, `mcp_server_name` — and
never on the title the model wrote (`slack/gateway_runtime/tool_policy.py`,
`_is_heartbeat_safe_tool`). kiro-cli stamps `_meta.kiro.toolName` on every tool
call, goose writes `_meta.goose.toolCall`, codex-acp marks MCP calls with
`_meta.is_mcp_tool_call`. claude-agent-acp names an MCP call's server on its
permission request (`_meta.claudeCode.mcpServer`), and Crew adopts that pair only for a
server it placed on the session array (`permission_requests.claude_mcp_identity`:
`source` is `dynamic`, the name is a placed one, and `toolName` is exactly
`mcp__<server>__<tool>` as the tool_call frame stamped it), so a heartbeat core read
such as `kirocrew-core` `spawn_list` is approved there. Its built-ins and the servers of
the user's own `~/.claude` config still carry no trusted name. Crew reads the built-in
stamp (`_meta.claudeCode.toolName`) for three things only: the name a hook matcher meets
(`harness_tool_id`, `acp/harness_tool_names.CLAUDE_TOOL_IDS_BY_KIRO_TOOL`) and whether
the call is one of claude's file writes, for the spec write allowlist
(`ToolCall.stated_file_write`), on every session, and the read-only proof, on a Side
Chat session only (`claude-code-provider.md`,
"A Side Chat session"); that key is not a row of `_MCP_IDENTITY_META_CHANNELS`.
opencode sends `kind="other"` and no identity (`acp/_dispatch_parts/tool_call_identity.py`,
`classify_tool_call`), and so does MiMo Code, its fork. On opencode and MiMo Code, and
for those claude calls, every heartbeat tool call that asks is denied and audited
`reason=no_trusted_identity`, with one gateway warning per denied call naming the
backend condition, so an opencode or MiMo Code heartbeat runs as a text-only poller.
MiMo Code's `memory`, `history` and `task` tools never ask
(`ACP_BACKENDS_UNASKED_NATIVE_TOOLS`), so a heartbeat turn there can still run those
three; nothing else. The signal is
per call on purpose: each row is derived from the event itself, so it cannot drift
from what the gate decided, and the positive set a start-time warning would key on
(`ACP_BACKENDS_META_IDENTITY`) deliberately omits kiro-cli -- its live corpus records
four built-ins (`todo_list`, `knowledge`, `subagent`, `goal`) whose `tool_call` carries
no `kind` and no MCP server, and that set's refusal would deny the two that ask
(`knowledge`, `subagent`) -- so a start-time warning keyed on it would fire on the
Kiro CLI harness. This is the
same line as pi's Side Chat above: a name proves nothing on a harness whose channels
cannot carry one, and heartbeat is the one session with nobody to catch a forged
name. Heartbeat tool use on such a harness returns when its adapter's channel joins
the identity table on a recorded corpus, not through a title or `kind` fallback.

## Group C: the Kiro path keeps its own machinery

An adapter that lands by *generalizing* a Kiro-specific step to a
lowest-common-denominator one has degraded the Kiro session even when every
test still passes.

| Id | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| H9 | `kiro-cli` remains the default branch of spawn-argv resolution, keeping its pre-spawn agent materialization (`kiro-cli` discovers selectable modes from `~/.kiro/agents/*.json` at startup, so a later `set_mode` fails with "Mode not found" without it) and its `--model` pin (the only way to run a model outside the agent's provider). A refactor that treats Kiro as one entry among N drops both. The Kiro spawn lives in its own harness on the runtime and in the client's own explicit arm of `AcpClient._spawn`, so no other host shares the code that carries them. | `test_harness_parity.py::test_kiro_spawn_argv_keeps_its_own_branch`, `::test_codex_resolves_its_own_adapter_and_declares_its_own_handshake`, `test_acp_harness_contract.py::test_kiro_spawn_argv_names_the_agent_and_the_model` | `acp/harness/kiro.py` (`KiroHarness.resolve_spawn`) |
| H10 | Protocol version and client capabilities stay per-harness literals. Collapsing them to one handshake that every harness accepts silently downgrades the Kiro session's declared capabilities. The hosts also disagree on the protocol version's TYPE, so one shared handshake would break a host outright. | `test_harness_parity.py::test_handshake_is_per_backend`, `test_acp_harness_contract.py::test_protocol_versions_differ_in_type_not_just_value` | `acp/harness/kiro.py`, `acp/harness/kas.py` (`client_capabilities`, `protocol_version`), `acp/types.py` (`ACP_CLIENT_CAPABILITIES`, `KAS_CLIENT_CAPABILITIES`), `acp/kas_shared_model_picker.py` (`with_shared_model_picker`, the `_meta.kiro.sharedModelPicker` and `configurationState` flags the KAS handshake adds, under `client_meta_settings` only) |
| H11 | The provider label is a closed mapping and an absent label means Kiro. It indexes resume compatibility, session-map persistence, and session-file cleanup routing, so a harness with no `PROVIDER_LABEL_*` of its own persists as a Kiro session and its transcript is pruned for want of a Kiro session file. | `test_harness_parity.py::test_every_known_backend_has_a_label`, `::test_codex_carries_its_own_provider_label` | `acp/provider_labels.py` (`PROVIDER_LABEL_*`), `providers/acp.py` (`provider_label`), `providers/acp_lifecycle.py` (`cleanup_session`), `session.py` (`detect_provider_switch`) |
| H12 | Model pre-flight keeps "empty or unknown advertised set means allow", and never compares ids across harness namespaces. Harnesses advertise ids in their own spelling; one shared membership test across two namespaces calls every legitimate model unusable and withholds the model. | `test_harness_parity.py::test_model_preflight_allows_unknown_advertised_set` | `acp/runtime_models.py` (`model_is_unusable`, `advertised_model_ids`; re-exported by `acp/client.py`) |

## Group D: review-only invariants

Deterministically un-pinnable — they are properties of a change, not of a tree,
and the absence of a mechanism is not something a source scan can see. The
`harness-parity` rule in `AUTOSDE.yaml` carries them to every AI review lane.

| Id | Guarantees | Pinned by | Constrains |
|---|---|---|---|
| H13 | Harness support is additive at the `ProviderRegistry` seam: a v1 addition, no `CONTRACT_VERSION` bump. The Kiro construction path gains no conditional, no new required argument, and no new failure mode in service of an adapter. The shared-process runtime asks its host's harness per request rather than testing an identity, and Kiro's lookup into that table is TOTAL -- the id is a key of a literal beside the class it names, and the class takes no constructor argument -- so no ordinary session gains a way to fail before its process exists. On the per-session client every other host resolves its launch in its own `ProcessAdapter` (`acp/harness/<host>.py`, looked up by `process_adapter_for`), whose table has no entry for kiro-cli, so the client's Kiro arm stays explicit and reaches no adapter step; both arms then take the one launch tail (`acp/launch.py`), which adds no await, no branch on the host and no failure mode to the Kiro path. | review-only (`AUTOSDE.yaml` → `harness-parity`), plus `test_acp_harness_contract.py::test_the_kiro_lookup_is_total`, `::test_the_runtime_resolves_the_kiro_harness_without_spawning`, `::test_the_kiro_client_spawn_never_consults_a_process_adapter`, `::test_the_client_keeps_its_own_arm_for_every_runtime_served_host` | `platform/interfaces.py` (`ProviderRegistry`), `config/loader_config.py` (`create_provider_factory`), `acp/harness/__init__.py` (`harness_for`, `process_adapter_for`), `acp/client_start.py` (`AcpClient._spawn`), `acp/launch.py` (`launch`) |
| H14 | A capability the session layer reads off a provider is declared on `LLMProvider` with a safe default. An adapter never forces a `hasattr` / `getattr` probe onto the Kiro path, and never leaves a Kiro-only attribute reachable through the ABC where a missing one reads as `False`. | review-only (`AUTOSDE.yaml` → `harness-parity`); the `getattr(..., "is_*_backend")` probe shape alone is caught on added lines by `scripts/check_harness_parity.py` (`backend-identity-read`) | `providers/base.py` (`LLMProvider`), `providers/acp.py` (`AcpProvider`) |
| H15 | Interactive stdin ownership never depends on a harness's native shell tool. No backend (kiro-cli `execute_bash`, the Claude harness Bash tool) hands Kiro Crew the child's stdin or a PTY, so a `waiting_input` shown for such a child is a REPORT, never a takeover: the pre-dispatch classifier (`liveness.classify_interactive_command`, [acp-client.md](acp-client.md) § Interactive-command policy) yields the lane slot and names the prompt, and `agent.interactive_command_policy` decides between a non-lethal cancel and a declared wait -- identically on every backend, because it keys on the trusted `AcpEvent.shell_command` rather than harness machinery. The one path where Kiro Crew would OWN the child (a `kirocrew-core` terminal tool holding stdin and a PTY) is a separable capability that does not exist today; a harness that later exposes a stdin-capable shell tool is integrated by an adapter beside it, never by reaching into the harness process. The declared gap per backend is the "blocked on stdin" row of the RFC's platform-evidence table. | review-only (`AUTOSDE.yaml` → `harness-parity`), plus `test_interactive_command_detection.py` (classifier and policy are backend-independent) | `acp/liveness_interactive.py` (classifier), `acp/liveness.py` (evidence table), `acp/session_handle_watchdog.py` (`interactive_command_policy`) |
| H16 | A harness-native subtask (kiro-cli `use_subagent`, KAS `agentSubtaskId` / pipeline stage, the Claude adapter's in-harness Task tool) is COUNTED at its parent session and scheduled NOWHERE ELSE. The parent `AcpSessionHandle.native_child_sessions` (on the per-session `AcpClient`, its own bounded child set) is the only place a native child has a number; it is never charged a `HostBudget` slot (reported under `snapshot()["uncharged"]["native_children"]` via `report_native_children`), never given a lane slot or a taskq row, and the recovery boundary is the parent session — one `session/cancel` on the parent covers every child, a child-routed `kirocrew/status` is rejected (`child_origin`), and a `spawn_continue`-style resume of a child id is refused with `native_child_not_resumable` naming the parent. Per-backend identity: kiro-cli yes (child-routed frames under both `session/update` spellings + the roster it owns), KAS yes (`_meta.kiro.agentSubtaskId`), **Claude yes once declared** — `AcpClient` declares `clientCapabilities.subagents` on the claude backend (`client_native_children.CLIENT_CAPABILITIES_BY_BACKEND`), so claude-agent-acp announces each child on the parent (`subagent_update`) and sends the child's own frames under the child's sessionId; the client turns them into the native cards and keeps the child ids under the same `NATIVE_CHILD_ROSTER_CAP` and overflow count; a child past the cap gets no card, its text is dropped and its tool calls render as ordinary rows. `AcpClient` binds the same `native_child_resume_refusal` over that set, so a resume of a Claude child id is refused with `native_child_not_resumable` naming the parent, and its own `report_native_children` reports the turn's children (plus the cap's overflow) as uncharged residency, as the handle does: the set outlives the turn, so it is not the count. A session that declares nothing gets the Task call as an ordinary parent tool call with no child identity, and the liveness oracle bounds the Claude parent turn exactly as it bounds a kiro-cli parent. **Codex yes once declared**: `CodexHarness.client_capabilities` declares `subagents`, so codex-acp announces each child on the session that spawned it (`subagent_spawned` / `subagent_state_update`) and sends the child's own frames under the child's sessionId; the runtime routes those frames to the announcing session (`_note_announced_child`, capped by `NATIVE_CHILD_ROSTER_CAP`, released on a terminal state), the handle counts each id through `_note_native_child`, and an adapter on ACP SDK 1.x, which drops the declaration, still yields cards from its "Start/Complete subagent" rows. A Kiro Crew `spawn_run` child is a task row with its own handle, so native grandchildren under it are counted on THAT handle only (the Kiro Crew row is the boundary). On a shared runtime with several registered sessions an unannounced child frame names no owner and is dropped (counted), so the number is "observed", never "scheduled". A harness that later exposes per-child cancel/resume is integrated by adding a row adapter, never by teaching the scheduler to pause one child. | `test_native_subagent_boundary.py` (every test; the §10 scenario map is in its module docstring), plus `test_acp_structured_status.py::test_child_routed_frame_status_is_rejected_and_not_reattributed` and `test_claude_native_subagent_cards.py` (the Claude declaration, the child form on `AcpClient`, the cap, the refusal and the report), and `test_codex_native_subagent_cards.py` (the Codex declaration, the announced-child route, the legacy rows, the cap) | `acp/session_handle_class.py` (`native_child_sessions`), `acp/session_handle_native_children.py` (`_note_native_child`, `native_child_resume_refusal`, `report_native_children`), `mcp_gateway/host_budget.py` (`report_uncharged`, `uncharged`), `acp/runtime_reader_loop.py` (child-frame routing), `acp/client_native_children.py` (the Claude child form on `AcpClient`, its refusal and report) |

### The user's own harness permission settings

How a user's own harness permission settings reach a main or member chat: [claude-code-provider.md](claude-code-provider.md) ("Known gap: the user's global `~/.claude` is inherited") for claude, and [side.md](side.md) for the Side Chat posture on claude and goose.

### KAS: a spec's `allowedTools` built-ins run without a prompt

On kiro-cli a built-in the spec lists in `allowedTools` (`fs_read`, `shell`, `grep`,
`glob`, `fs_write`, ...) runs without a prompt. KAS reaches the same user
outcome by a different path, because a KAS allow rule would run the call with no
permission request and so skip Crew's gate. The projection keeps those built-ins at
`ask` (`kas_permissions.WITHHELD_FROM_AUTO_APPROVE`) and records them on the entry
(`CREW_ANSWERED_BUILTINS_KEY`); every call raises `session/request_permission`, and
the gate's `spec-builtin-grant` row answers it after the deny floor, the
sensitive-path check and governance ([security.md](security.md) § KAS spec built-in
grant). A call one of those checks refuses is refused on both engines. `code` is not
answered this way on KAS: each of its calls reaches the same tiers as on kiro-cli,
where only a proven tree-sitter lookup runs without a prompt. The Kiro
path is unchanged: nothing on it sets `AcpEvent.spec_granted_builtins`.

### KAS managed MCP readiness

KAS's harness opts into managed MCP readiness with its session-scoped status and
tool-tag notifications. The runtime asks that declaration before replacing the
best-effort drain with the bounded barrier described in
[acp-client.md](acp-client.md#kas-managed-mcp-readiness). Kiro retains its exact
legacy notification declaration and drain; KAS readiness neither changes its
timeout policy nor introduces a new Kiro startup failure. The notification
contract and outbound-wire parity tests pin both sides. The step that parks a
re-opened session in the start agent
([acp-client.md](acp-client.md#session-resume-via-sessionload)) sits inside the
KAS branch of `load_session` and behind `can_release`, so a `session/load` on
the Kiro harness (`ACP_BACKEND_KIRO`), on any other host, or on an engine
without the release verb is the one request it always was
(`test_kas_reopen_parking.py::TestEveryOtherResume`). A Kiro CLI harness choice
that runs on the KAS path is a KAS session and is parked like any other.

### KAS session head

A dashboard chat of the default agent sends its session-stable blocks as the KAS
agent's prompt instead of in the first message (`session_head.py`,
[providers.md](providers.md)). The gate is positive (H5): `KasHarness` builds the head
only while its own `session_head_sent` holds (a relay whose spawned kiro-cli is at
or above `KAS_AGENT_PROMPT_MIN_KIRO_CLI`, the version the agent-prompt notice
reads), so Crew's bundled engine and every other harness
build none and their first message is unchanged. `agent_prompt_applied` is the
wider fact, that the engine applies a custom agent's prompt: it also holds on
Crew's bundled engine from `KAS_AGENT_PROMPT_MIN_ENGINE`, and it gates only the
record of that prompt (`template://<agent>#prompt`), never the head. The records
it writes are read by an exact match, so a harness that writes none keeps every
block in its message (`test_session_head.py`). The `claude` harness writes the
same record for a named agent whose prompt it sends as `_meta.systemPrompt`
([claude-code-provider](claude-code-provider.md)), read back only for the agent
the current turn runs (`test_claude_spec_prompt.py`). On claude the record is read
only after a compaction: the first message keeps its block for a resume to replay.

### KAS skill scope

A KAS session loads the skill set its kiro-cli twin loads under Crew. kiro-cli
gets there through the native skill view and the workspace `cli.json` overlay;
KAS reads neither and loads the default skill trees for every session, so its
harness adds `skill` deny rules to the projected agent's `permissions` instead
([memory-skills-hooks.md](memory-skills-hooks.md), KAS skill scope). The Kiro
path is unchanged. `test/test_kas_skill_scope.py` compares the skills KAS would
offer for the built payload with the kiro-cli scope and goes red when the rule
is not sent.

### KAS engine sub-agents (the `kas_subagents` feature preview)

With the `kas_subagents` feature preview on (default off) every KAS chat on an agent Kiro
Crew ships or builds (a dashboard chat, a crew member's, a cron run, a messaging
channel's; never a conductor's, a Kiro Crew sub-agent run, a workflow or a heartbeat)
mounts the engine's own sub-agent tool with the shipped `kirocrew-helper` (a copy of
the chat's own agent) and the person's own registered agents reachable
(`acp/kas_engine_subagents.py:engine_subagents_on`), and the entry excludes `spawn_run`
and `spawn_sub_agents`: the engine's tool replaces them in every mounted chat.
In the same
chats on a person's own agent, a file that excludes the sub-agent tool the way a
file run on kiro-cli did is read as kiro-cli read it
(`acp/kas_excluded_tool_cli.py`). The gate is
positive (H5): only `KasHarness.session_extras` reads the switch (through
`acp/kas_native_batch.py`), and the contract renderer names the engine's tool only
for the KAS provider label (`contract_names_engine_subagents`, read through the
agent-SDK facade `agent_sdk/kas_engine_subagents.py`). The KAS `toolsSettings`
translation reads it too, for three `deniedCommands` entries it then sends as
kiro-cli sends them (`acp/kas_deny_cli_forms.py`); no other harness receives that
translation. Every other harness,
Copilot, DeepSeek and Pi included, has no such tool on this path and keeps
`spawn_sub_agents`: a named gap, not parity. `test_kas_engine_subagents_switch.py`
pins that nothing outside those three modules imports the seam. The KAS child is an
H16 native child of its parent (no per-child Stop, no per-child cost row).

With it off or never set the seam adds nothing, so every KAS entry is projected as
before the preview existed. It is KAS-only by where it is read (H5): no other
harness reads the switch, and none gains or loses a tool.
`test_kas_engine_subagents_crew_hold.py` pins the off projection per agent-file
shape.

### H16 on Claude: Workflow agents and a child's Stop

Each agent of a Claude Code Workflow run, read from Claude Code's raw SDK task
messages (`acp/raw_sdk_tasks.py`), is an H16 native child of its session with no
child-routed frames and no conversation. `native_child_resume_refusal` refuses its
card id (`<task_id>:<agent>`, or `native:<task_id>:<agent>`) for every agent the
client has seen (`workflow_card_ids`, bounded by `NATIVE_CHILD_ROSTER_CAP`, kept
past the run's record and `forget_tasks`, as the child id set is), and
`report_native_children` counts the agents the run still runs (`live_card_ids`).
The parent's `session/cancel` stops every background Workflow; a Stop on an
agent's card closes the card alone.

A person's Stop on a running Agent-tool child's card is the one per-child request:
`AcpClient.cancel_native_child` sends `session/cancel` naming that child when its
announce granted `capabilities.cancel` (`ACP_BACKENDS_NATIVE_CHILD_CANCEL`), never
the parent, and no recovery path sends it. Pinned by
`test_claude_raw_sdk_tasks.py::test_a_workflow_agent_is_a_native_child_of_its_session`,
`test_claude_raw_sdk_tasks_lifecycle.py::test_a_workflow_agent_is_refused_after_its_record_goes`
and `test_claude_native_child_stop.py`.

## The CI half

The added-line gate that enforces Group B on a diff is
[../../ci/harness-parity-gate.md](../../ci/harness-parity-gate.md). The
structural invariants (Groups A and C) are pinned by
`test/test_harness_parity.py` and therefore fail in the ordinary test job, not
in a separate gate. Group D reaches the four AI review lanes through
`AUTOSDE.yaml`'s `harness-parity` rule, which every lane's prompt treats as the
source of truth for what blocks.

## Adding or changing an invariant

1. Write the test first: an invariant is its test, and this table is the index.
   A row whose *Pinned by* cell names nothing is a wish.
2. Cite the id in the source docstring it constrains, and add the row here in
   the same change.
3. Never relax a check to make a red invariant green. A parity failure that
   flips GREEN because the Kiro path was made to match the adapter is the
   regression this file exists to catch, not a fix. If a harness genuinely
   cannot be adapted within these invariants, the correct outcome is that the
   harness does not land yet — say so in the PR instead of widening a seam.
4. A new harness adds rows to `ACP_BACKENDS_KNOWN`, a `PROVIDER_LABEL_*`, and
   an explicit decision for every Group B membership set. "Inherited the
   default" is not a decision. `BASELINE_SELECTABLE_BACKENDS` is otherwise
   `ACP_BACKENDS_KNOWN`, so leaving a known id out of the baseline is a
   NARROWING that `test_baseline_ships_every_known_backend` fails on **unless**
   the id is named in that test's `NOT_SHIPPED_SELECTABLE` allowlist together
   with the reason it cannot be offered yet: the id becomes spellable but
   unreachable, and that state needs a stated reason rather than a default.
   The allowlist is empty today. The full sequence a new
   harness walks, and which stage decides whether it lands dormant or
   selectable, is [harness-onboarding.md](harness-onboarding.md).
