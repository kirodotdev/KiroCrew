# Agent Self-Change Implementation Plan

> **Nothing implemented.** Its spec is
> [`../rfc-agent-self-change.md`](../rfc-agent-self-change.md) (Chinese:
> [`../rfc-agent-self-change.zh-CN.md`](../rfc-agent-self-change.zh-CN.md)). Read both
> before any task. The code facts below were mapped at `cbd6216dcbb`; re-check each
> one against the latest `origin/main` before the task that uses it.

> **For agentic workers:** implement task by task, test first. Steps use checkbox
> (`- [ ]`) syntax for tracking. Checkbox state is a progress record, not a status.

**Goal:** A person asks in a chat for Kiro Crew to gain or lose something; the agent
raises one card in that chat; the person's press applies it live and the chat carries
on by itself; only a change nothing else can load raises a restart card, whose press
restarts Kiro Crew with every chat, permission and piece of work kept.

**Architecture:** Every change stays a typed change-card kind applied by the person's
press through the existing hooked routes (`change_card_middleware`). Four seams are
added: a continuation turn after a card's outcome (the pattern of
`terminal_run_wake.py`), a server-side press for channel buttons, live appliers and
part restarts for the restart-marked settings (with a daemon frame that admits a new
MCP target), and a gateway-raised restart card whose press writes, saves the session
yeses and the asking chats' notes in signed records, and restarts.

**Tech stack:** Python 3.10+ aiohttp backend (`src/kiro_crew/`), React + TS SPA
(`website/`), Electron host (`website/electron/`), pytest + xdist, vitest.

---

## Global constraints

- Every rule in the root `AGENTS.md` holds; the ones this campaign hits most:
  - **Five PRs (0, A, B, C, D), each one theme, each useful alone, none waiting for
    another**; never `git stash`; commit and push only inside the loop the user
    authorized for this campaign.
  - **No file over 2,000 lines; a file past 1,600 gets no new section.** Already past
    1,600: `dashboard/handlers/change_cards.py` (1908), `dashboard/chat_runner.py`
    (1962), `change_card_catalog_kinds.py` (1973), `change_card_catalog_plans.py` (1841),
    `dashboard/change_cards_readers.py` (1745), `config/live.py` (1722). New code goes in
    new sibling modules; these files get at most a delegating line.
  - **Only the owner adds a card** (2026-12-22): every new card kind and the rule that no
    approval mode presses a card land with the decision entry PR 0 writes.
  - **YOLO and Trust stay unbound**: a new turn kind (the continuation, the restart note)
    follows the 2026-12-21 table from its first version.
  - **Teammate exceptions live in one table**: every owner-only press is a row in
    `shared_crew/teammate_rules.py::OWNER_RULES`, never a check in a handler or a page.
  - **The sandbox's scope does not change.** No seal, mask or refusal is added or removed.
  - **MCP tools are stateless**; a new agent-facing tool has no module global.
  - **Never hardcode a model id.**
  - **Tests need a fake `HOME` as well as `KIROCREW_HOME`**, on this host and on every
    test machine. Never touch `~/.kiro` on this host.
- From the RFC:
  - The agent never writes a gateway-trusted file; its sandbox keeps them read-only.
  - Trust, YOLO and Approve for me never press a card. The model is told the outcome of
    its request, never the chat's mode (2026-12-27).
  - Only a turn that carries a person's request raises a card. A person's own turn
    qualifies, and so do the continuation and the restart-note turn that carry that
    request. Every automation turn is refused, and its tool result says a person has to
    ask.
  - Pressers are the owner or a teammate; a `widen` card is the owner's alone, and a
    teammate may press the restart card.
  - A restart-needing change is written only at the press. There is at most one pending
    restart card per gateway, and its press does not wait for other chats.
- Copy: every user-facing string goes through the i18n catalog
  (`website/src/i18n/locales/en.manual.json`, `components.changeCards.*`) and follows
  "UI copy: show, don't describe". Text the model reads (tool results, turn prompts) is
  English in code.

## Review focus

1. **A press arrives twice**: two tabs, a Slack button and the dashboard, or a retry
   after a timeout. Exactly one apply runs and the second answer is the first outcome.
   *B1, `test_a_second_press_from_another_surface_applies_nothing`.*
2. **The chat moves on before the outcome**: the person writes, presses Stop, closes the
   chat or the gateway stops. No continuation starts, and the outcome reaches the next
   turn through `[CHANGE CARD RESULTS]`. *A1 tests.*
3. **The world changed between preview and press**: an app's tool hashes, a cron's
   revision, an MCP entry. The press refuses `changed_since_preview` or holds the changed
   tool, never applies what the person did not see. *C1 and C3 tests.*
4. **The restart never happens or happens twice**: the exec fails, the machine crashes
   after the write, or the overnight update lands first. The change is not lost, nothing
   is applied twice, and a crash drops the session yeses. *A3 tests and chaos C2/C3.*
5. **A channel button is pressed by someone other than the owner**, or a press token is
   replayed, edited or reused for another step. It is refused and audited. *B1 tests.*

## Code the plan builds on (verified at `cbd6216dcbb`)

| Need | Existing seam |
|---|---|
| Who may raise a card | `dashboard/handlers/guide.py::_resolve_agent_caller` (224); `_USER_TURN_OPERATIONS` (170); `slot._turn_user_sent` set in `chat_turn/turn_entry.py::_turn_open` (393) |
| A turn the gateway starts in an idle chat | `dashboard/terminal_run_wake.py` (idle wait, `enqueue_or_run_prompt(..., _turn_actor="gateway", gateway_prompt_kind=TERMINAL_RUN_KIND)`); `dashboard/mate_welcome.py::dispatch_hidden_turn` (381) |
| A card's outcome at the next turn | `CardStore.take_unreported` (`dashboard/change_cards.py`) → `[CHANGE CARD RESULTS]` (`context_blocks.py::render_change_card_results`) |
| A Bot thread woken by a press | `mate_user_actions.note_card` (279) → `mate_thread_wakes.queue_user_action` (619) |
| Card press and recording | `change_card_middleware` (1310) → `_run_card_step` (1389) → `_complete` (1815); `_note_card_step` (1357) |
| Owner checks on a press | `_is_owner_browser` / `_is_host_owner_browser` (1293-1306); `teammate_access.teammate_may_run_plan` |
| Channel cards | `messaging/cards/` (spec + Slack renderer, phase 1 of `rfc-channel-card-catalog`); `channel_host/card_notice.py` (link line today) |
| Channel owner identity | `messaging/commands.py::is_channel_owner` (335); `slack/handler_runtime/access.py::is_owner` (181); `discord/transport_dispatch.py::_is_owner` (1495) |
| App install and tool approval | `apps/routes.py` (265-317); `POST /api/apps/{name}/enable` with `grantsConsent.agentTools` → `manager_activation.enable_app` (185) |
| Skill install | `POST /api/skills/-/discover/install` (`dashboard/handlers/discover.py`, human only, clears the loader cache) |
| Plugin import | `apps/plugin_import.py::convert_plugin_package` (1402); CLI only |
| Live config | `config/live.py` (`subscribe`, `watch_section`, `watch_object`, `bind`; `_refuse_restart_marked` 199); `config/schema.py::_RESTART_PATHS` (470) |
| MCP daemon frames | `mcp_gateway/daemon/control.py::_serve_control_frame` (1055): `replace-targets` (943), `recycle-server` (847); gateway side `mcp_gateway/target_replace.py` |
| Broker restart that resets chats | `slack/gateway_runtime/mcp_broker.py::_apply_mcp_stub` (1210) → `sessions_parts/restart.py::reset_sessions` |
| Restart | `updates_apply.py::_start_gateway_restart` (925) → `_restart_gateway` (226, the 23 ordered steps) |
| Signed records kept over a restart | `kept_grants.py` (`write_record` 262, `read_record` 464, `boot_verdict` 587); `owner_actions/notes.py` (`keep` 247, `take_kept` 284) |
| In-memory session yeses | `dashboard/session_approvals.py` (`slot._session_approvals`); `aws_vend/state.py` (`_confirms` 102, `_mode_confirms` 104) |

## How every PR is run

- [ ] Load `kirocrew-worktree-dev`, `kirocrew-prepare-pr` and `writing-tests` from
      `src/kiro_crew/builtin_skills/kirocrew-dev/` at the latest `origin/main`, plus the
      "Read before you touch" docs for each row the PR touches.
- [ ] Make a fresh worktree from the latest `origin/main`; re-check this plan's code facts
      there.
- [ ] Reproduce on the base on a real machine (for a feature: show the missing behaviour),
      with the command recorded.
- [ ] TDD: write the failing tests named in the task, see them fail, implement, see them
      pass.
- [ ] Update the owning specs in the same commit.
- [ ] Run the gate (`AGENTS.md`, "The gate before you commit") and
      `scripts/check_file_line_cap.py`.
- [ ] Open the PR with the template's headings, verify the head on the same machine while
      CI runs, drive the PR to green, then clean up the machine and write
      `## Real-machine verification`.

---

## PR 0: Land the design

- [ ] Commit `docs/request-for-change/rfc-agent-self-change.md` and `.zh-CN.md`.
- [ ] Add an index row to `docs/request-for-change/README.md` (status `draft`), and add
      this plan with its row in `plans/README.md`.
- [ ] Write the decision entries, each quoting the owner's words from the design
      conversation, with the evidence link set to the owner's "yes" on this PR:
  - superseding `2026-11-23-a-change-card-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md`
    and `2026-11-23-add-abilities-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md`;
  - superseding in part `2026-12-20-a-pinned-apps-new-or-changed-agent-tools-wait-for-the-owners-approval.md`
    (the install card's press is the per-tool approval);
  - superseding in part `2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`
    and `2026-11-29-one-yes-for-an-aws-account-and-role-covers-every-chat-until-kiro-crew-restarts.md`
    (a planned restart keeps a session's yeses);
  - a new entry under `2026-12-22-only-the-owner-adds-an-approval-card.md`, covering:
    - the new kinds: apps, skills, plugin import and restart;
    - every change to Kiro Crew is a card in every mode;
    - no approval mode presses a card;
    - automation never raises one;
    - the continuation and restart-note turns.
- [ ] Run `./scripts/docs-lint.sh`.
- [ ] The code PRs do not wait for this one: they start the same day and rebase once it
      merges.
- [ ] Real-machine verification: `N/A -- docs only`.

## PR A: Cards in the chat

Everything that happens in the chat that asks: who may raise a card, who presses it, the turn that continues after the press, and the restart card. A1 to A3 are one PR because A3 runs on A1's turn and A2's rules.

### A1: A card's outcome continues the asking chat

**Files:**
- Create `src/kiro_crew/dashboard/gateway_wake.py`: the idle wait that
  `terminal_run_wake.py` owns today (`_free`, `_idle` and the `_wake` loop), moved
  whole so the two wakes share it.
- Create `src/kiro_crew/dashboard/card_continuation.py`.
- Modify `dashboard/terminal_run_wake.py` to use `gateway_wake`, with no behaviour change.
- Modify `dashboard/chat_utils_injected_rows.py`: add `CARD_RESULT_KIND = "card-result"`.
- Modify `dashboard/handlers/change_cards.py::_note_card_step`: its call to
  `mate_user_actions` becomes one call to `card_continuation.after_outcome`.
- Tests: `test/test_card_continuation.py`, `test/test_gateway_wake.py`; the existing
  `test_terminal_run_wake*.py` and `test_mate_user_actions.py` stay green unchanged.

**Interfaces:**
- `gateway_wake.start_when_idle(state, slot, *, still_needed: Callable[[], bool], held: Callable[[], bool], on_held: Callable[[], None], start: Callable[[], None]) -> None`.
  It keeps one pending wake per slot; a later call while one is pending is joined.
- `card_continuation.after_outcome(state, card: dict[str, Any], outcome: str) -> None`.
  `outcome` is one of `applied`, `apply_failed`, `undone`, `undo_failed`, `declined`.
  - A Bot's own thread (`slot.mode == members.DM_SLOT_MODE`) keeps
    `mate_user_actions.note_card` exactly as today.
  - In every other chat, `declined` starts nothing (my call: the person is present and
    the result reaches their next turn). Every other outcome calls `start_when_idle`, with
    `still_needed` meaning "an unreported outcome is still in `take_unreported`".
- `card_continuation.PROMPT`: "[Change card result] A change card in this chat was
  answered. Its outcome is in [CHANGE CARD RESULTS]. If it applied, use or check what
  changed and finish the request. If it failed, undo or fix what you started and tell the
  user why in one sentence."
- The turn runs as `enqueue_or_run_prompt(PROMPT, partial(_run_chat, _turn_actor="gateway", _synthetic_payload=True, _text_injected=True), state, gateway_prompt_kind=CARD_RESULT_KIND)`.
  Later PRs read the kind on the turn as `slot._turn_gateway_prompt_kind`. If the turn
  does not carry it yet, set it in `turn_entry._turn_open` from the queue entry, adding
  no `_run_chat` keyword.

- [ ] Tests first (`test_card_continuation.py`):
  - `test_an_applied_card_starts_one_turn_in_the_asking_chat_once_idle`: one turn, kind
    `CARD_RESULT_KIND`, and `slot._turn_user_sent is False`.
  - `test_a_failed_apply_and_an_undo_start_the_turn_too`.
  - `test_a_declined_card_starts_no_turn`.
  - `test_a_message_the_person_sends_first_takes_the_result_and_no_turn_starts`.
  - `test_no_turn_after_stop_at_a_spent_limit_in_a_closed_chat_or_a_stopping_gateway`.
  - `test_two_cards_answered_together_share_one_turn`.
  - `test_the_turn_follows_the_chats_mode`: a Trust chat's turn reads Trust and a YOLO
    chat's reads YOLO.
  - `test_a_bot_thread_keeps_its_user_action_wake`: `note_card` is called and no generic
    wake starts.
  - `test_a_channel_linked_chat_answers_in_its_thread`.
- [ ] Tests (`test_gateway_wake.py`): never into a running turn, a queued message, an open
      approval or a Pause; one pending wake per slot.
- [ ] Implement; the terminal-run tests pass unchanged.
- [ ] Specs:
  - `docs/system-specs/common/injected-messages.md`: new envelope `[Change card result]`.
  - `learn-cron-dashboard.md`: change cards.
  - `crew-mode.md`: "The user's answer reaches the Bot", which now names every chat.
  - An amendment in `rfc-bot-hears-user-card-answers.md` pointing here.
- [ ] Real machine: apply an `mcp.install` card in a plain chat and in a conductor chat.
      On the base the chat stays silent; on the head it continues and calls the tool.

### A2: Who may ask and who presses

**Files:**
- Create `src/kiro_crew/dashboard/handlers/guide_turn_origin.py`.
- Create `src/kiro_crew/dashboard/handlers/change_cards_press_rules.py`.
- Modify `guide.py::_resolve_agent_caller`: the `not_user_turn` check (335) asks
  `turn_carries_a_persons_request`.
- Modify `mcp_guide.py` (`_OFF_DASHBOARD_CODES`, 107) and `mcp_mate.py` (98): the refusal
  text.
- Modify `shared_crew/teammate_rules.py`: two `OWNER_RULES` rows.
- Modify `handlers/change_cards.py::_run_card_step`: one call to `press_refusal`.
- Frontend: a widen card's Apply reads `useOwnerOnlyAction("change_card.widen_press")`.
- Tests: extend `test/test_guide_admission.py`; create `test/test_change_cards_press_rules.py`
  and `test/test_no_mode_presses_a_card.py`.

**Interfaces:**
- `turn_carries_a_persons_request(slot) -> bool`. It is true when:
  - `slot._turn_user_sent is True`, or
  - the turn's gateway prompt kind is `CARD_RESULT_KIND` (or `RESTART_NOTE_KIND`, from
    A3) and the card it continues was raised on a turn that carried a person's request
    (record `raised_on_person_turn: bool` on the card at propose time).
- `press_refusal(request, card) -> str | None`. It returns `"owner_only"` when
  `card["risk"] == RISK_WIDEN` and the request is not `_is_host_owner_browser`. A
  teammate may press the restart card, as a teammate may restart today (`POST /api/restart`
  answers the owner or a teammate). It reads the rows; it never names a path itself.
- `OWNER_RULES` row: `change_card.widen_press`, with
  reason `SECURITY` and `held_in` naming `change_cards_press_rules`.
- Refusal text the agent reads, for `not_user_turn`, `unattended_caller`, `subagent_caller`
  and `app_caller`: "Only a person can ask for a change to Kiro Crew. Tell the user what
  you found and let them ask in a chat."

- [ ] Tests first:
  - Each of these is refused with its code: a cron run (`cron-`), a workflow step
    (`workflow-`), a job wake, a loop or nudge self-wake, a sub-agent key, a conductor's
    worker turn the conductor started, a Bot check-in raising any kind other than its
    own-work cards and the gateway-servers-only capabilities card (those two stay
    admitted, as today: `member_self.OWN_GOAL_PROPOSALS`, `_gateway_servers_only`), an
    MCP event or webhook wake, a Dashboard card's reply (`_card_origin`), and an app
    caller.
  - `test_a_card_result_turn_may_raise_the_next_card`.
  - `test_a_card_result_turn_of_a_card_no_person_asked_for_is_refused`.
  - `test_a_conductor_chat_and_a_bot_thread_ask_the_same_way_as_a_plain_chat`.
  - `test_a_teammate_press_on_a_widen_card_is_refused_and_the_owners_applies`.
  - `test_a_teammate_may_press_the_restart_card`.
  - `test_no_approval_mode_applies_a_card`: a card proposed in a chat on YOLO, on Trust
    all tools and on Approve for me is still `pending` after the turn ends and after a
    job wake.
- [ ] Implement.
- [ ] Specs:
  - `shared-crew.md`: the row.
  - `learn-cron-dashboard.md`: "Registered-action guides".
  - `docs/architecture/mcp.md`: the card agent half.
- [ ] Real machine: a cron job whose prompt asks to install a server gets the refusal
      text; a teammate's browser cannot press a widen card.

### A3: The restart card

#### A3a: The card, its single pending record and the asking chats' notes

**Files:**
- Create `src/kiro_crew/change_card_catalog_kinds_restart.py`, kind `restart.gateway`.
- Create `src/kiro_crew/dashboard/pending_restart.py`.
- Create `src/kiro_crew/dashboard/restart_notes.py`.
- Add `RESTART_NOTE_KIND = "restart-note"` in `chat_utils_injected_rows.py`.
- Add `/api/restart` to `HOOKED_ROUTES`.
- A boot hook in `server_runtime/session_restore.py`, after slots restore.

**Interfaces:**
- `pending_restart.join(state, slot_key: str, steps: list[dict], note: str) -> str`
  returns the one pending card's id.
  - A `setting.change` on a path `requires_restart` marks when the card is proposed (D3 shrinks that set; the card works with either), and an update of Kiro
    Crew, join the pending card instead of applying; nothing is written.
  - Each asking chat gets a card row pointing at the same id.
  - Its plan is the joined writes, then `POST /api/restart {"force": true}`.
- Before the card shows, `GET /api/restart` decides whether this gateway can restart in
  place. If it cannot, the card names why and has no Apply.
- `propose_change` accepts `after_restart_note` (at most 1,000 characters) for a kind that
  joins.
- At the press, `restart_notes.keep(notes: dict[str, str])` writes the
  `kept_grants.write_record("restart_notes.json", "restart_notes", ...)` record.
  `restart_notes.take() -> dict[str, str]` reads it at boot (30-minute freshness).
- At boot, each asking slot gets one hidden turn (`dispatch_hidden_turn`,
  `gateway_prompt_kind=RESTART_NOTE_KIND`) carrying its note. A slot `restart_resume`
  resumes because it was cut mid-turn gets its note in that resumed turn instead, so
  every asking chat gets exactly one turn. A2's helper admits it to raise a further card.
- At boot, the card turns `restarted`, with each joined write checked against the loaded
  config.

- [ ] Tests first:
  - `test_a_restart_needing_change_writes_nothing_before_the_press`.
  - `test_two_chats_asking_share_one_restart_card_and_one_press_restarts_once`.
  - `test_the_press_restarts_under_running_work_without_the_work_dialog`.
  - `test_each_asking_chat_continues_with_its_note_after_the_restart`.
  - `test_an_asking_chat_cut_mid_turn_gets_one_turn_carrying_its_note`.
  - `test_a_note_older_than_30_minutes_or_tampered_is_dropped`.
  - `test_the_card_reads_restarted_with_the_outcome`.
  - `test_a_gateway_that_cannot_restart_in_place_says_so_before_the_press`.
  - `test_the_overnight_update_and_a_pending_card_restart_once`.

#### A3b: A planned restart keeps the session yeses

**Files:**
- Create `src/kiro_crew/dashboard/kept_session_yeses.py`.
- In `updates_apply._restart_gateway` and in Slack's own restart sequence in
  `slack/events_slash.py`: `capture(state)` before `close_sessions_for_restart`, and
  `save_before_restart(captured)` as the last step before the exec, so a crash anywhere
  before that writes nothing.
- One call at boot in `server_runtime/session_restore.py`.

**Interfaces:**
- `capture(state) -> dict` copies the yeses out of memory.
- `save_before_restart(captured: dict) -> None` writes `kept_grants` record
  `"session_yeses.json"`, kind `"session_yeses"`. Its body is
  `{at, chats: {slot_key: [kind, ...]}, aws_mode: [[identity, session, mode]]}`. A person's AWS yes (`_confirms`) is not saved: its card says it ends at a restart.
- `restore_at_boot(state) -> None` refills `slot._session_approvals` and
  `aws_vend.state._mode_confirms`, then removes the record.
  - The user-stop boot verdict wipes it, as it wipes the other kept grants.
  - Freshness is 30 minutes.
  - A crash writes nothing, so it drops the yeses.

- [ ] Tests first:
  - `test_a_planned_restart_keeps_each_chats_trust_answers_and_mode_aws_confirms`.
  - `test_a_persons_aws_yes_still_ends_at_a_planned_restart`.
  - `test_a_crash_drops_them`.
  - `test_a_crash_after_the_config_write_and_before_the_last_step_drops_them`.
  - `test_a_user_stop_drops_them`.
  - `test_a_tampered_record_grants_nothing_and_is_removed`.
  - `test_a_chat_closed_before_the_restart_gets_nothing_back`.

#### A3c: The person stays where they were

- Files: `website/src/cards/RestartCardBody.tsx`, which lists the joined changes, what the
  press interrupts and the asking chats.
- While restarting, the card uses `lib/gatewayRestart.ts::noteGatewayRestart` and the
  reconnect in `hooks/websocket/connection.ts`; then it reads "Restarted". Apply sits in
  `<OwnerOnly>`.
- [ ] Tests: `RestartCardBody.test.tsx` (pending, restarting, restarted, cannot restart
      here), and `useWebSocket.updateRestartReload` stays green.

#### A3d: Every way Kiro Crew runs

- [ ] The card's press restarts through each launcher:
  - a terminal (`execv`);
  - a systemd user service and launchd;
  - the desktop app hosting the gateway (the `gateway:restart` supervisor path, which
    `_start_gateway_restart` must reach when `hosted_by_desktop()`);
  - Windows, where `execv` starts a new process.

  Test each with `test_the_restart_card_on_<launcher>` where the launcher can be faked,
  and by real machine for every one.
- [ ] Specs:
  - `learn-cron-dashboard.md` § "Gateway restart".
  - `session.md`.
  - `security.md` ("Grants kept across an exit").
  - `owner-actions.md` (the existing `gateway.restart` owner action is a different path
    and stays as it is).

## PR B: Cards in channels

The same cards in Slack and Discord, pressed there. B touches `_resolve_agent_caller` only at its `channel_caller` branch, through its own module, so it does not wait for A. A channel press is always the owner's, so A's press rules pass it whichever merges first.

### B1: Slack

**Files:**
- Create `src/kiro_crew/dashboard/change_card_channel.py`: the card as a
  `messaging/cards` spec, post it and update it.
- Create `src/kiro_crew/dashboard/change_card_press_token.py`: mint, verify and spend.
- Create `src/kiro_crew/dashboard/change_cards_channel_press.py`: runs a press without a
  browser.
- Create `src/kiro_crew/slack/change_card_actions.py`: the button handler.
- Create `src/kiro_crew/dashboard/handlers/guide_channel_origin.py`: admit an owner's
  channel turn, with one call at the `channel_caller` branch of `_resolve_agent_caller`.
- Modify `change_cards_propose.py::propose_in_slot` and the card broadcast (`_broadcast`)
  to post and update the channel card.
- Modify `source_providers.py::is_host_owner_dashboard_request` to honour a verified
  press grant for its one step.
- Load `builder-security` first (this edits code that serves a network) and read
  `dashboard-token-auth.md`.
- Tests: `test/test_change_card_channel_slack.py`, `test/test_change_card_press_token.py`.

**Interfaces:**
- `channel_turn_sender_is_owner(slot) -> bool` (in `guide_channel_origin.py`): from the
  sender the turn carries on its row (`sender_label.SENDER_META_KEY`, the Slack sender),
  checked with `messaging.commands.is_channel_owner`.
  - An owner's channel turn is admitted.
  - A narrowed turn (`_turn_channel_narrowed`) stays refused.
  - A non-owner is refused `channel_caller`.
  - A teammate's channel identity is not linked to a Shared Crew principal today, so a
    teammate is refused `channel_teammate_use_dashboard` and asks from the dashboard (my
    call; PR 0's RFC text says so).
- `change_card_press_token.mint(card_id: str, revision: int, op: str, step: int, method: str, path: str, body: bytes) -> str`.
  - It is an HMAC under a subkey `"change-card-press"` of the persisted token secret,
    over those fields plus a single-use nonce and a 60 s expiry.
  - `verify(request) -> PressGrant | None` checks every field against the request's card
    headers and body digest, and spends the nonce.
  - A middleware ahead of `change_card_middleware` sets `request["card_press_owner"] = True`
    only on a verified grant.
- `change_cards_channel_press.press(state, card_id: str, op: str, presser: ChannelPresser) -> PressOutcome`.
  - It refuses unless `presser` is the channel's owner.
  - It runs each plan step over the gateway's own loopback listener with the card headers
    and `X-Card-Press: <token>`.
  - It records an SEL row `change_card.channel_press`.
- Slack action ids are `kc_card_{op}_{card_id}` (`op` is `apply`, `decline` or `undo`).
  An OAuth step is a URL button; a `secret.save` card shows a link to the one-field page
  (B2).

- [ ] Tests first:
  - `test_an_owners_slack_message_raises_a_card_in_its_thread`.
  - `test_the_owners_press_applies_and_the_message_turns_applied`.
  - `test_a_non_owners_press_is_refused_and_audited`.
  - `test_a_second_press_from_another_surface_applies_nothing`.
  - `test_a_replayed_token_a_token_for_another_step_an_expired_token_and_an_edited_body_are_refused`.
  - `test_a_request_with_the_internal_secret_is_never_a_press`.
- [ ] Implement.
- [ ] Specs:
  - `messaging.md`: "Channel cards".
  - `rfc-channel-card-catalog.md`: the phase this delivers.
  - `dashboard-token-auth.md`: the press grant.
  - `shared-crew.md`.
- [ ] Real machine (test Slack workspace): the owner's DM installs an MCP server from Slack
      alone; a second Slack user's press is refused.

### B2: Discord, transports without buttons, and the secret page

**Files:** a Discord renderer and interactions for the same spec
(`discord/change_card_actions.py`, custom id `c:<card_id>:<op>:<nonce>`); a plain-text
link for transports without buttons, replacing `channel_host/card_notice.py`'s link line
for change cards; and the one-field secret page (`website/src/pages/CardSecretPage.tsx`,
route `#/cards/<id>/secret`, owner sign-in required, posts the `secret.save` step).

- [ ] Tests first:
  - `test_a_discord_owner_press_applies`.
  - `test_a_non_owner_press_is_refused`.
  - `test_a_transport_without_buttons_posts_one_link`.
  - `test_a_secret_is_never_typed_into_a_channel`: the card has no input, only the link.
  - Frontend `CardSecretPage.test.tsx`.
- [ ] Implement.
- [ ] Specs: `messaging.md`.
- [ ] Real machine: a Discord test server.

## PR C: New card kinds, and Undo for every kind

Apps, skills and plugin import as card kinds, and Undo for the kinds that have none. They go through the existing `propose_change` and press path, so C waits for neither A nor B.

### C1: App kinds

**Files:**
- Create `src/kiro_crew/change_card_catalog_kinds_apps.py` (the `KindDef`s and their
  `validate_params` arm).
- Create `src/kiro_crew/change_card_catalog_plans_apps.py` (preview and plan).
- Create `src/kiro_crew/dashboard/change_cards_readers_apps.py`.
- One line each in `change_card_catalog_kinds.py` (`KINDS.update(APP_KINDS)`) and in the
  plans and readers dispatchers.
- Add the app routes to `change_card_catalog.HOOKED_ROUTES`.
- Frontend: `CARD_KINDS`, `CARD_REGISTRY` and `website/src/cards/AppToolsBody.tsx`.
- An agent-facing MCP registry search: `mcp_tools/mcp_registry.py` (`mcp_registry_search`),
  reading the discover route. If that route refuses an agent, add a strict-session read
  route the way `app_store_search` has one.
- Tests: `test/test_change_card_app_kinds.py`, `test/test_mcp_registry_search_tool.py`,
  `website/src/cards/AppToolsBody.test.tsx`.

**Interfaces (kinds and params):**

| Kind | Params |
|---|---|
| `app.install` | `{registry_id, app_id, version?}` |
| `app.update` | `{name, version?}` |
| `app.uninstall` | `{name}` (never purges data) |
| `app.enable` | `{name}` |
| `app.disable` | `{name}` |

- The `app.install` plan is `POST /api/apps/registry/install`, then
  `POST /api/apps/{name}/enable` with `grantsConsent.agentTools` set to exactly the
  `tool@sha256` entries the preview showed.
- The preview lists every agent tool (name, description) and every grant, read from the
  registry entry's manifest. Risk is `code_exec`; it is `widen` when the update would
  trust a repository (`trustRepository`).
- An app from a registry the owner has not added is refused `not_in_a_registry`.
- Undo:
  - `app.install` → uninstall, guarded by the installed version.
  - `app.enable` and `app.disable` reverse each other.
  - `app.update` → update to the previous version where the registry keeps it; otherwise
    it states why there is no Undo.
  - `app.uninstall` → reinstall the same version and enable it with the approvals it had.

- [ ] Tests first:
  - `test_the_install_card_lists_every_agent_tool_and_grant`.
  - `test_apply_installs_and_enables_with_exactly_the_tools_shown`.
  - `test_a_tool_whose_hash_changed_after_the_preview_stays_held`.
  - `test_an_app_outside_every_registry_is_refused`.
  - `test_undo_uninstalls_and_keeps_the_apps_data`.
  - `test_a_trust_repository_update_is_widen` (A2 refuses a teammate's press of it).
  - `test_mcp_registry_search_is_stateless_and_read_only`.
- [ ] Implement.
- [ ] Specs:
  - `app-kit-platform.md`: install from a card.
  - `docs/architecture/mcp.md`: the tool inventory.
  - `learn-cron-dashboard.md`.
- [ ] Real machine: from a plain chat, "install the X app from the official registry";
      the card lists the tools; Apply; the continuation calls one tool; "undo that".

### C2: Skill and plugin-import kinds

**Files:**
- `change_card_catalog_kinds_skills.py` and `change_card_catalog_plans_skills.py`.
- A new route, `apps/routes_import_plugin.py`.
- One `ROUTES` label in `dashboard/route_access.py` (read `route-access.md` first).
- `HOOKED_ROUTES` entries and the frontend registry entries.
- Tests: `test/test_change_card_skill_kinds.py`, `test/test_app_import_plugin_route.py`.

**Interfaces:**

| Kind | Params | Plan | Undo |
|---|---|---|---|
| `skill.install` | `{provider, skill_id, name?, bundle_sha256}` | `POST /api/skills/-/discover/install` | `skill.remove`, guarded by the bundle hash |
| `skill.remove` | `{name}` | the skills delete route | — |
| `plugin.import` | `{source_path, name?}` | import, then enable with the tools shown | uninstall |

- `skill.install` takes effect at once, because the route clears the loader cache. Its
  risk is `code_exec` when the bundle carries scripts.
- `POST /api/apps/import-plugin {source_path, name?}`:
  - It calls `convert_plugin_package` and then `install_app`, and leaves the app disabled.
  - It is gated by `require_owner_dashboard_request(request, "app_import")` and refuses
    the internal secret.
  - `source_path` must resolve, after `realpath`, inside the asking chat's workspace.

- [ ] Tests first:
  - `test_a_skill_card_installs_and_the_next_turn_lists_it`.
  - `test_a_skill_with_scripts_is_code_exec`.
  - `test_a_plugin_path_outside_the_workspace_or_through_a_symlink_is_refused`.
  - `test_an_imported_plugin_is_installed_disabled_until_the_enable_step`.
  - `test_the_import_route_is_owner_only`.
- [ ] Implement.
- [ ] Specs: `memory-skills-hooks.md` (Skills), `plugin-import.md` (the route),
      `route-access.md`.
- [ ] Real machine: install a skill from skills.sh, and import a public Claude Code plugin.

### C3: Undo for every kind that has none

**Files:**
- Each of these routes takes an expected-state field; old callers that omit it behave as
  before.
- `change_card_catalog.build_undo` gains the arms.
- `change_card_catalog_plans.offers_no_undo` shrinks to the owner kinds and the two kinds
  whose own page restores versions (`crewmate.memory`, `crewmate.dashboard_page`), and its
  stale workflow comment goes.
- `test/test_change_cards_undo.py::test_a_card_whose_undo_would_delete_by_name_offers_no_undo`
  becomes the per-kind guarded-undo tests.
- PR 0's RFC text names the exceptions.

| Kind | Guarded undo |
|---|---|
| `schedule.update` | `PATCH /api/crons/{id}` with `expected_revision` (→ `update_job(..., expected_revision)`, 409 `changed_since_preview`) back to the previous fields |
| `mcp.install`, `mcp.add_custom`, `mcp.server`, `mcp.project_server` | `POST /api/mcp/remove` with `expected_digest` (the per-scope digest `_mcp_scopes` keeps) |
| `connection.connect` | `POST /api/connections/disconnect` with `expected_grant` |
| `workflow.save` | `DELETE /api/workflows/definitions/{ref}?expected_id` (exists; hook it) |
| `workflow.update` | new `POST /api/workflows/definitions/{ref}/revert {to_revision, expected_revision}` |
| `trust.app`, `denied_command` (add), `hook.create` | remove by id with the expected fingerprint |

- [ ] Tests first, one per row:
  - `test_undo_restores_<kind>`.
  - `test_undo_refuses_when_<store>_changed_since_the_apply`.
- [ ] Implement.
- [ ] Specs: the owning store's spec for each route.
- [ ] Real machine: apply and undo each kind once.

## PR D: Settings and MCP servers take effect live

The restart-marked settings become live or restart one part, and a shared MCP server loads without a broker restart. A3 reads `requires_restart` when a card is proposed, so it works with the set before or after D, and D waits for nothing.

### D1: Stale restart marks, and the doc list pinned

- [ ] Drop `restart=True` on `agent.start_collect_timeout_secs`,
      `knowledge.extraction_effort` and `whatsapp.db_path`. Update `GATEWAY_RESTART_LEAVES`
      in `test_channel_boot_keys_contract.py`.
- [ ] Regenerate `config-baseline.json` with `scripts/generate_config_baseline.py`.
- [ ] `test/test_config_restart_doc_list.py::test_the_config_spec_lists_exactly_the_restart_paths`:
      the list in `config.md` ("`restart=True` is the single source of restart truth")
      equals `_RESTART_PATHS`. Then fix the list, which is stale today.
- [ ] Real machine: change each of the three in Settings; it takes effect with no restart
      badge.

### D2: Live settings that need a small change (36)

One commit per row, each dropping the marks it makes live. Each adds an applier through
`live.bind`, `subscribe`, `watch_section` or `watch_object`, plus a
`test_<path>_applies_without_restart` that changes the value through
`PATCH /api/config/kirocrew` and asserts the reader sees it. Each updates the single-path
tests that assert the mark, and regenerates the baseline.

| Part | Settings | The change |
|---|---|---|
| D2a | `agent.admit_wait_secs`, `cold_start_concurrency`, `runtime_spawn_concurrency`, `session_start_concurrency`, `task_dispatch_window`, `recovery_backoff_base_secs`, `recovery_backoff_max_secs` | Read at use. `PrioritySemaphore.resize(n)`: a smaller limit admits no new holder until fewer than *n* hold it and cancels nothing. The `SessionStartGate` and `SubagentManager` copies read live |
| D2b | `agent.approval_mode`, `agent.dangerously_skip_permissions` | Every reader moves to the live value in one PR. `test_every_reader_of_approval_mode_reads_the_live_value` scans for a module-level or boot copy |
| D2c | `hooks.confirm_tools`, `mcp.honour_auto_approve` | `subscribe` → `refresh_agent_specs` |
| D2d | `taskrunner.require_verification`, `taskrunner.test_command`; `dashboard.idle_slot_sweep_days`, `loop_stall_exit_after_secs`, `restore_window_minutes`, `surface_channel_sessions`; the `shared_crew` fields other than its listeners; the six `dashboard.tailscale.*` fields; `instances.tunnel_base_port`; `tunnel.relay_handle_email_domains` | Read at each run. The tailnet trust is one holder, swapped whole under its lock, with `test_a_request_during_the_swap_sees_the_old_or_the_new_trust_never_a_mix` |
| D2e | `mcp_gateway.resource_subscriptions.enabled`, `wake_window_secs`, `wakes_per_day`; `event_subscriptions.enabled`; `channel_servers.servers` (outside the Slack relay transport), `auto_event_subscriptions`, `auto_event_sessions`, `inboxes`, `webhook_inbox` | Existing `apply_config` / holder appliers |

- [ ] Specs: `config.md`, and each reader's own spec.
- [ ] Real machine: per part, change each setting while a chat runs a turn. It takes effect
      and the chat is not reset.

### D3: One part restarts instead of Kiro Crew (64)

**Files:**
- Create `src/kiro_crew/config/component_restart.py`.
- In the schema, field metadata `component="<name>"` replaces `restart=True` on the 64
  fields and serializes as `restartsComponent` plus `interrupts`.
- `RestartRequiredBadge.tsx` shows "Changing this restarts <part>".
- The `setting.change` preview names what the press interrupts.

**Interfaces:**
- `register_component(name: str, prefixes: tuple[str, ...], restart: Callable[[ConfigChange], Awaitable[None]], interrupts: str) -> None`.
- `test_every_component_field_has_a_registered_restarter` pins the schema against the
  registry.

| Part | Components |
|---|---|
| D3a | the registry, the badge and the card line, plus the cron pool (`cron.max_workers`: a new pool takes new runs while the old one drains) and the channel connections (`messaging.dm_scope`, `slack.transport`, `channel_servers.wakes`: the dispatcher reconnects) |
| D3b | the KAS engines (the 9 `agent.kas_*` fields and `native_skill_projection`): retire them the way `kas_login._retire_runtimes_after_sign_out` does, idle now and busy at their next turn; the chat carries on |
| D3c | the MCP broker (every other `mcp_gateway.*` field and `mcp.extra_path_dirs`, via the drain `_apply_mcp_stub` uses), and the subscription service (`event_service`, `remote_enabled`, restored from its store) |
| D3d | the extra listeners (`dashboard.entry_port`, `shared_crew.ssm`, `ssm_port`, `tailnet_direct`, `tailnet_direct_https_port`); the instances manager (`instances.enabled`); the shared embedder (11 `memory.*`, through `memory_embeddings._apply_embedding_model`); the tunnel and relay clients (every other `tunnel.*` field). **Deferred to #61310.** These keep `restart=True` and the restart card for now, with `instances.tunnel_base_port` and `dashboard.loop_stall_exit_after_secs`: the tunnel is security-sensitive, a live embedder switch could clear every stored vector, `entry_port` has boot readers, and `instances.enabled` reaches the UI in 14 locales |

`tunnel.relay_enabled` stays restart-marked (my call: it picks the provider when the
platform context is composed, and is security-sensitive).

- [ ] Tests per component:
  - `test_<component>_restarts_alone_and_open_chats_survive`.
  - `test_<component>_restart_failure_reports_and_keeps_the_old_one_running`.
- [ ] Specs: `config.md`, and each component's spec (`mcp.md`, `messaging.md`,
      `learn-cron-dashboard.md`, `memory-skills-hooks.md`, `acp-client.md`).
- [ ] Real machine: per component, change a setting under load (a running chat, a running
      cron job, a Slack thread). Only that part restarts.

### D4: The MCP daemon admits a new target live

The first half is built another way (#61187): `replace-targets` also takes the servers
added to and dropped from the shared set, so there is no `admit-targets` frame. A Bot
worker's new server is taken the same way: the save hands the routed names to
`_apply_mcp_stub`, which sends `replace-targets` first. Only a second launch of a server the
broker already serves cannot be taken in place (`target_replace.plan_swap` holds one launch
per name); for that save the capabilities, worker-kit and **Add abilities** previews show the
`mcp_broker` part rows and a gateway-wide scope before the press, and a save no owner
previewed (an app's `members.create`) never restarts the broker. The files below were not
needed.

**Files:**
- Create `src/kiro_crew/mcp_gateway/daemon/admit_targets.py` (the handler, with an audit
  row).
- One dispatch line in `daemon/control.py::_serve_control_frame`.
- Create `src/kiro_crew/mcp_gateway/target_admit.py` (the gateway side).
- Modify `mcp_broker.py`: in the declaration watch, when the shared set only grew and
  every added launch is approved, admit instead of `_apply_mcp_stub`.
- Modify `agent_capabilities` / `overlay_refresh`: a Bot worker's new server is admitted
  rather than reported as `gateway_restart_required`.
- Tests: `test/test_mcp_gateway_admit_targets.py`, `test/test_mcp_broker_admit_targets.py`.

**Interfaces:**
- Frame `{"type": "admit-targets", "targets": {"KIROCREW_MCP_TARGET_<SERVER>": spec}}`.
  - Reply: `{"type": "targets-admitted", "admitted": [...]}` or
    `{"type": "admit-targets-rejected", "code": ...}`.
  - Refused: a stem that already resolves (that is `replace-targets`), an unapproved
    launch, and any sender other than the owning gateway (`_owner_sender_refusal`).
- `admit_targets(manager, new_env: dict[str, str]) -> AdmitResult`. It replaces
  `manager._spec` only when the daemon admitted every target.

- [ ] Tests first:
  - `test_a_new_server_is_admitted_and_served_without_a_broker_restart`.
  - `test_an_existing_stem_an_unapproved_launch_and_a_foreign_sender_are_refused`.
  - `test_adding_a_shared_server_resets_no_chat_and_the_next_turn_lists_its_tools`.
  - `test_calls_to_other_servers_never_fail_while_a_target_is_admitted`.
  - `test_a_bot_workers_new_server_needs_no_restart`.
- [ ] Implement.
- [ ] Specs: `mcp-gateway-daemon-lifecycle.md` ("Recycling one server" gains "Admitting a
      new server"), and `mcp.md` ("Live reconcile", "Bot overlays").
- [ ] Real machine: while two chats call a shared server in a loop, add another shared
      server by card. No call fails, no chat resets, and the asking chat uses the new
      tool.

---

## Real-machine campaign

Every PR has its own before/after on the machines below, and the use cases, smoke tests
and chaos tests run on the head of each PR they touch. All machines are the campaign's
own; nothing anyone else made is touched or used.

### Machines

| Machine | For |
|---|---|
| Linux x86_64 | every PR |
| Linux arm64 | A, D |
| Windows | A (the restart card), B (the secret page) |
| macOS | A (the desktop app and launchd), D (part restarts) |

Each machine follows
[testing-conventions § Real-machine verification](../../system-specs/common/testing-conventions.md#real-machine-verification):
the verifier's own, no inbound rules, self-terminating, tagged and capped, every
resource recorded the moment it is made, and no credential in a file, log, command
history or PR. A gateway under test binds `127.0.0.1` and is reached through a
port-forward. A Kiro API key reaches a machine only on the stdin of an interactive
session and lives only in the gateway process's environment. The service-manager launcher test
checks the restart, the kept modes and the resumed rows with a non-secret placeholder
key and no model call; every check that needs a model turn runs on a gateway started
from that session. Each machine
installs the PR head as a wheel built from it, with `HOME` and `KIROCREW_HOME` set to
fresh directories.

### Use cases (each on the dashboard; channel ones also in Slack and Discord)

| # | Case | Expected |
|---|---|---|
| U1 | Plain chat: "add the GitHub MCP server" (public registry) | one card; Apply; the chat continues, calls a tool and reports; "undo that" raises the Undo card |
| U2 | U1 in a conductor chat, and in a Bot's thread (the Bot asks for the capability itself) | the same card and continuation; the Bot thread wakes the way it does today |
| U3 | "install the <app> app" from the official registry (kirodotdev/KiroCrewApps) | the card lists the tools and grants; Apply enables; the continuation uses a tool; Undo uninstalls and keeps the data |
| U4 | "install the <skill> skill" from skills.sh | at once; the next turn uses it |
| U5 | "import this Claude Code plugin" (a public plugin repository cloned into the workspace) | it arrives as an app, disabled until the card's enable step |
| U6 | A hook, a schedule, a workflow, a Bot, a template | live; Undo for each |
| U7 | Settings: one per verdict row (a live one, a part restart, a boot-only one, `dashboard.url`) | live / the part restarts / "used at the next start" / restart card |
| U8 | Two chats each ask for a restart-needing change | one restart card in both; one press; both chats continue with their notes |
| U9 | Chat on YOLO, on Trust all tools, on Approve for me | the card waits for the press in every mode |
| U10 | A teammate (Shared Crew) presses a normal card, a widen card, the restart card | applies / refused / applies |
| U11 | Automation asks: a cron prompt, a Bot check-in asking for a setting, a loop, a sub-agent, a webhook message, an app's turn | refused with "a person has to ask"; nothing changes; a Bot check-in's capabilities card for a server the gateway runs still shows and waits for the press |
| U12 | Slack and Discord owner DMs: U1 and U3 from the channel alone; OAuth button; a secret via the one-field page; a non-owner's press | the same as the dashboard; the non-owner is refused |
| U13 | An MCP server and an app from a registry the owner added (not the public ones) | the same flow; the server's tool works in the continuation |

### Smoke tests (each PR head, every machine)

Use `docs/guides/worktree-verification-recipes.md`, Recipes 1, 3 and 5: an isolated
gateway with a fake `HOME`, a chat driven through the API, the card pressed as the owner,
and the outcome and the continuation turn asserted from the transcript. Write them as one
script outside the repository, run with `-I`, so the same command serves Before and
After.

### Chaos tests (the heads of A, B and D)

| # | Fault | Expected |
|---|---|---|
| C1 | SIGKILL the gateway between two plan steps | the card shows the step that failed; Undo removes what was written; nothing half-applied survives a restart |
| C2 | SIGKILL right after the restart card's write, before the exec | the change takes effect at the next start; the card reads restarted; the session yeses are gone (a crash), the modes are not |
| C3 | Press the restart card with 3 chats mid-turn, a background job, a cron run, a sub-agent and a Bot check-in | every chat resumes; the job's chat is woken; the cron run is cut with its notice; YOLO, Trust and the session yeses are back |
| C4 | 50 concurrent shared-MCP calls while a new target is admitted, and while a broker part restarts | admission: no call fails; part restart: calls fail only inside the drain and are retried |
| C5 | Press twice in one tab, in two tabs, and in Slack and the dashboard at once | one apply |
| C6 | Drop the network during a card's OAuth sign-in | the card stays waiting and finishes when the sign-in does |
| C7 | Make the config folder read-only during an apply | the failure reaches the continuation turn; the agent says why |
| C8 | Edit the kept-grants `session_yeses` / `restart_notes` records before boot | rejected, nothing granted, audited |
| C9 | The overnight update fires while a restart card is pending | one restart; the card's changes are written only if it was pressed |

### Cleanup (after each PR's verification and at the end)

- Delete every machine and everything made for it, as testing-conventions says, and
  paste the empty listings into the PR.

## Order, and what the PRs share

PR 0 opens first and merges in a day. A, B, C and D start the same day, each from the
latest `main`, and merge in any order: none imports a name another adds. Where two add
lines to the same place, the second to merge rebases and keeps both:

| Shared place | PRs |
|---|---|
| `change_card_catalog_kinds.py` (the `KINDS` registration), the plans and readers dispatchers, `change_card_catalog.HOOKED_ROUTES`, `website/src/api/cards.ts::CARD_KINDS`, `website/src/cards/cardRegistry.ts::CARD_REGISTRY`, the `components.changeCards.*` keys | A (`restart.gateway`), C (the new kinds) |
| `dashboard/handlers/guide.py::_resolve_agent_caller` | A (the `not_user_turn` branch), B (the `channel_caller` branch); one call each, into its own module |
| `dashboard/handlers/change_cards_propose.py::propose_in_slot` | A (records `raised_on_person_turn`), B (posts the channel card) |
| `dashboard/handlers/change_cards.py` | A (`_note_card_step`, `_run_card_step`), B (the card broadcast); a delegating line each |

Every other file belongs to one PR. Each of the four trips the PR-size gate; the owner's
yes is posted as an agent sign-off with `kirocrew-prepare-pr`'s `post_signoff.py`.
