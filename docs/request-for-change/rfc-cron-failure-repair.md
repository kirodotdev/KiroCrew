---
title: Cron failure repair -- one repair step for a failing scheduled job, with the fix on a card the owner approves
summary: "Nothing built; it changes no code. Verified at `2c8c08c2ae`: a failed scheduled job only alerts (`_alert_cron_failure` and `_cron_single_failure` in `slack/gateway_runtime/cron_failure.py`); this proposes one repair step for a failing job, with the fix on a card the owner approves."
status: draft
author: jingchaodev
created: 2026-12-23
last-audited: 2027-01-01
audited-at: 2c8c08c2ae
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Cron failure repair

- Status: draft. Nothing on main. Acceptance requested from a maintainer.
- Implementation: not started. One PR follows acceptance (section 6).
- Code read at `2c8c08c2ae`.

## Summary

A scheduled job can opt in to repair. When such a job fails, Kiro Crew runs one
repair step for it: one model call with no tools, which gets the failure reason, the
job and its script. The step's only output is one note in the dashboard chat that
owns the job: the diagnosis, the fix it proposes, and what the owner must do. The
step raises no card and can change nothing, because it has no tools. When the owner
asks for the fix in that chat, that chat's own agent offers it as one card, which
applies only on the owner's press, in every approval mode. A change card is raised
only on a turn a person asked for (section 5), so the card costs the owner one
message. In that turn the agent's ordinary tools work as in any turn the owner sends
(section 8). The step runs only on a backend that refuses a tool call a tool-less
spec does not mount; on any other backend no step runs, and the alert only adds a
line that says why. A job gets one repair step per failure streak, and at most one a
day. The switch is per job and off by default, so a job that never opts in works as
it does on main.

## 1. Problem

When a run fails today, Kiro Crew only tells the owner. Two functions in
`src/kiro_crew/slack/gateway_runtime/cron_failure.py` ring the bell and send the
reason to the job's channel or the owner's DM: `_alert_cron_failure`, for a script or
command run and for an agent run's refusal, early stop or timeout
(`_alert_cron_timeout` sends a timeout there), and `_cron_single_failure`, for an
agent turn that raised. After 5 failures in a row by default
(`auto_pause_after_failures`), the job pauses itself (`CronJob.auto_pause_limit` in
`src/kiro_crew/cron_service/model.py`).

The repair is then manual. The bell note's Fix with Crew button
(`NotificationDetailPanel`) opens a new chat with the note in its composer, or the
owner opens the chat that made the job and asks its agent to look. Either way, the
work starts only when the owner reads the alert. A nightly script job that breaks
waits until the morning, and only then does anyone look at the cause.

The alert is a bell plus a message on purpose. Its docstring says it is never an
injected turn: a job failing on its own schedule must not spend a model turn per
failure, and an injected turn is how a failing job would amplify itself. This RFC
keeps that rule. A job that does not opt in gets nothing new. A job that opts in gets
one model call per failure streak and at most one a day, never one per failed run,
and that call runs no tools and starts no turn in any chat.

## 2. Goals and non-goals

Goals:

- One repair step per failure streak, and at most one a day, for a job whose switch
  is on.
- The step changes nothing and raises no card. The card for its fix is raised only on
  a turn that carries the owner's request in the owning chat, and only the owner's
  press applies it.
- A changed script passes the same checks as any script (`_vet_script_contents` and
  the fire-time vet) and runs in the same sandbox.
- No repair step for a failure that no job edit fixes: an expired sign-in, a
  usage-limit hold or a policy refusal.

Non-goals:

- Applying a fix without the owner.
- An automatic agent turn for the repair, or a card that no person asked for
  (section 5).
- Running the job again after the fix. The owner presses Run now, or the next run
  comes on schedule.
- Repairing an app's job or a desktop-agent routine. An app's script ships from the
  app's repository, and a card's change ends a routine (section 3, Switch).
- Changing the alert threshold, the dedup window, the auto-pause rules, or what Trust
  and YOLO answer.

## 3. Design

| Part | Behaviour |
|---|---|
| Switch | A new job field, `repair_on_failure`, false by default. The Schedule page job form has a switch for it, and `cron_add` and `cron_update` take it, so an agent can set it as it sets any other field of a job. Each change of it writes one audit row, as `CronJob.audit_auto_pause_limit_change` does for a pause limit past the default. It is refused for an app's job, for a job that no dashboard chat owns, and for a desktop-agent routine (a `works_in_apps` job, [#61115](https://github.com/kirodotdev/KiroCrew/pull/61115) and [#62910](https://github.com/kirodotdev/KiroCrew/pull/62910)). A card's apply step is not the owner's own edit (`own_hand` in `api_cron_update`, `src/kiro_crew/dashboard/handlers/cron_jobs.py`), so `apply_job_update` ends a routine that a card changes (`_still_theirs` and `CronJob.end_routine` in `src/kiro_crew/cron_service/`): a repair card would end the routine and pause it. A job becomes a routine only in its `cron_add`, so the refusal there and in `cron_update` covers every routine. |
| Which failures | A run that failed and was counted: a script that raised, a command that exited non-zero, an agent turn that raised or stopped early, and a run past its time limit. Not these: a run held for the host sign-in (`awaiting_sign_in`), an auth-expiry failure (`_auth_expiry`), a usage-limit hold (`hold_for_usage_limit`), a policy or deny-rule refusal (`denied`), a run counted as no failure (`uncounted`), a run that never got a cron worker (`run_never_started`), the owner's cancel, and a run that a gateway stop cut short (`_alert_cron_interrupted`). |
| When | At the first failure of a streak whose alert `_failure_alert_due` calls due. For a silent, `delete_after_run` or `at` job, that is always the first failure. For any other job, it is the failure at `alert_after_failures` (1 by default), or the run that reaches the pause limit if that comes first. A silent job gets the step too, and its note is then the only word the owner gets about the failure. |
| Once per streak | A second new field, `repair_asked_at` (an epoch, 0 for none), is saved before the step starts. While it is set, no other step starts. It is cleared where main ends a streak for a job that can have the switch: `CronJob.record_success` (a success) and `CronService._enable_job_locked` in `src/kiro_crew/cron.py` (a resume that lifts an auto-pause) set `consecutive_failures` to 0. The other places that set it to 0 end a desktop-agent routine (`CronJob.end_routine`, the ended-routine load in `cron_service/store.py`, and the strip of an unvouched routine in `cron_service/auto_vouch.py`), and a routine never has the switch. The run merges and the settlement (`cron_service/service/run_merge.py`, `cron_service/settlement.py`) copy the count from the run that set it, and they copy `repair_asked_at` and `repair_last_at` with it. A resume of a job that only the owner paused lifts no auto-pause, so the next success clears it. A timeout clears the failure dedup anchor but not `repair_asked_at`, so a job that times out run after run gets one step. |
| Once a day | A third new field, `repair_last_at` (an epoch, 0 for none), is saved with `repair_asked_at` before the step starts, and nothing clears it. No step starts within 24 hours of it, so a job that fails every other run gets at most one step a day, where once per streak alone would give it one every other run. A streak whose due alert comes within those 24 hours gets no step, and the alert says why. |
| Where | The dashboard chat that owns the job: its `session_key`, the chat that made it with `cron_add`, while that chat still exists. When it is gone, no step runs, and the alert only adds a line that says so. |
| Step | One turn of the `kirocrew-lite` background agent, through the background helper (`src/kiro_crew/llm_helpers_parts/background_turns.py`), on a session key of its own, not the shared `BACKGROUND_KEY` (`src/kiro_crew/session_parts/policy.py`). Each step starts a fresh conversation, and when one cannot start, the key's session is destroyed before the next step, so one job's text does not reach another background turn. A step starts only while the backend that background turns use is one of `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` (`src/kiro_crew/agent_sdk/backends_mcp.py`), the backends that refuse a tool call a tool-less spec does not mount; on any other backend no step runs, and the alert only adds a line that says why. Its prompt is sent only when the session passes the checks the knowledge pool's workers make before they send a document's text: the agent's spec is confirmed to mount nothing (`_lite_spec_toolless` in `src/kiro_crew/knowledge/llm_pool_session.py`, which refuses a missing or unreadable spec); on KAS, the entry the session registered mounts nothing too (`_registered_entry_mounts_nothing`, which `SessionWorker` checks before it sends); and on a backend that does not load the spec, the live session reports `spec_zero_tools`, as `AcpWorker` requires (`src/kiro_crew/knowledge/llm_pool.py`). A repair of that spec resets the step's key, as it resets the shared background keys. The prompt holds the job's kind, name, schedule and message; the failure reason, redacted with `_scrubbed` and capped at `_CRON_FAILURE_DETAIL_CAP` for every job kind; for a script job, its source as the script view shows it (`api_cron_script_source`: read through a link-refusing reader and redacted); and for a command job, its command. Each one is redacted, fenced, and labelled as data, not instructions. The step asks for one JSON answer: either new values for the job's fields, or what the owner must do. A timeout and an output cap bound it. |
| Note | The step's only output. The gateway checks the answer and writes one row in the owning chat: the diagnosis, the new values when the answer names a fix that passes the checks a card would make (Redacted text, Apply), and what the owner must do. When the step itself fails (an error, its timeout, its output cap, a refused session), the row says why the step did not finish. Its text, the diagnosis and each proposed value, passes `redact_exfiltration_urls` and `redact_credentials`, as `_scrubbed` does for the alert, and the row renders as plain text, with no link preview or remote image. The row is a display-only `notice` row (`DISPLAY_ONLY_ROLES` in `src/kiro_crew/history_projection_contract.py`), as a card's row is, so it starts no turn and no later turn of that chat reads it as conversation. It has one button, Ask for this fix, which puts a request for a `schedule.repair` card with the fix in that chat's composer, with the note fenced as data, as Fix with Crew fences a notification (`buildNotificationPrompt` in `website/src/components/notifications/notificationHandoff.prompt.ts`). The owner reads it and sends it. That message is the one the owner sends before the card. Since no turn reads the note, that request is how its diagnosis and values reach the agent; a request the owner writes alone gets a new diagnosis. |
| Card | `schedule.repair`, a new kind in the change-card catalog, which an agent raises with `propose_change`. It is admitted only from the agent of the chat that owns the job, only for a job whose switch is on, and only on a turn that carries the owner's request there: a turn the owner sent, or the continuation turn after the owner's press, which carries that same request ("Who may ask, and who presses" in `docs/request-for-change/rfc-agent-self-change.md`; `turn_carries_a_persons_request` in `src/kiro_crew/dashboard/handlers/guide_turn_origin.py`). Card admission refuses it from every other turn with one of `NO_PERSON_ASKED_CODES` (`src/kiro_crew/change_card_asks.py`, checked by `_resolve_agent_caller`), as it refuses a change card from automation, and no approval mode presses it (section 5). It may change the job's message, cron and timezone, as `schedule.update` does, plus `script_source` (the whole new text of the job's script file), `command`, `timeout` (the script or command time limit) and `timeout_secs` (the run's time limit). It shows each change as before and after, with the agent's reason. It is the offered path, not the only one: in the owner's turn the agent can still change the job's message, cron, timezone and time limits with `cron_update`, and write the script file with its file tools, under the chat's Trust and YOLO, as today. Only the card changes the `command`, which `cron_update` does not take, shows the whole fix as one before-and-after view, runs `_vet_script_contents` when it is raised and when it is applied, pins the script to the digest it showed, and waits for a press that no approval mode gives. `schedule.update` does not change. |
| Redacted text | The note proposes a new script, command or message only when the prompt showed that field exactly as it is. For the script, `_display_source` must call the view reviewable (nothing redacted, no byte replaced), and the file must be under the view's size cap; for the command and the message, the redacted text must equal the raw value. A `schedule.repair` card that changes such a field is refused when it is raised unless the same holds then, so a redacted span can never be written back over a real value. |
| Apply | `script_source` must pass `_vet_script_contents`. It is written to the job's script file through the same link-refusing path, only while the file still has the digest the card showed and no other job names that file. A `command` must pass `_vet_command_governance` and `_vet_shell_command`, as at fire time. An applied repair card offers Undo, as `docs/request-for-change/rfc-agent-self-change.md` asks of every applied card: the reverse change, which writes back the fields and the script text from before the apply through the same checks, and is refused once the job or its script changed since the apply. The cron PATCH writes unconditionally, which is why `schedule.update` offers no Undo today (`offers_no_undo` in `src/kiro_crew/change_card_catalog_plans.py`). So the reverse change writes the fields only while the job still fingerprints to what the apply left (`cron_job_revision`, compared under the cron store lock, as a `schedule.create` card's Undo removes its job through `remove_job_if_async`), and the script only while the file still has the digest the apply wrote. |
| After the fix | The run path does not change. `vet_job_at_fire_time` still scans the script before each run, and the script still runs in its sandbox. A script with a secret grant needs that grant approved again, as after any edit (`secret_env_pin`). |
| Alert | The failure alert of a job whose switch is on gets one more line. When a step starts, the line says a repair note will follow in the owning chat; when none starts, it says why: the background backend is not one of `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN`, the owning chat is gone, this streak already had its step, or the job had one in the last 24 hours. The bell note and the owner's DM name the chat; a channel post does not give its title. A step that starts leaves one note there. If the gateway stops during the step, or the job is removed, no note lands and `repair_asked_at` stays set, so the job's next step waits for the next success or for a resume that lifts an auto-pause (Once per streak), and for 24 hours (Once a day). |

## 4. Why per job and off by default

- A repair step spends a model call, often for a script job whose owner chose a script
  to spend none. Only the owner knows which jobs are worth that.
- Off by default keeps the rule the alert follows today for every job that does not opt
  in, so no default changes.
- A switch per job lets a noisy job stay as it is while a nightly job gets repaired.

## 5. Alternatives

- **The gateway raises the card from the step's answer**, through the path it uses for
  the cards it raises itself (`propose_in_slot`), so the fix is ready to press when the
  owner first looks. Not chosen: a change card is raised only on a turn a person asked
  for, and Trust, YOLO and Approve for me never press one
  (`docs/decisions/2026-12-28-every-change-to-kiro-crew-itself-is-a-card-a-person-presses-in-every-mode.md`,
  decided by Bolin Chen). `docs/request-for-change/rfc-agent-self-change.md` refuses a
  card from a cron run ("Never from automation"): a finding reaches the person's chat,
  and the agent there asks. This design follows both, at the cost of one owner message
  before the card.
- **A repair turn of the owning chat's own agent.** Not chosen. Like every turn of that
  chat, it would take the chat's Trust and YOLO
  (`docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`),
  and only the owner may decide that a kind of turn does not
  (`docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md`). The chat's own
  spec also lets the backend approve its `allowedTools` before Kiro Crew's gate sees the
  call (`src/kiro_crew/agent_materialization/auto_approve.py`). So an instruction
  injected in the failure text would run with the chat's grants, and no person would
  have asked for the turn, so it could not raise the card either. The design keeps that
  agent for the card, in the turn the owner sends after reading the note.
- **The same turn on a derived read-only spec**, as a side turn runs on one
  (`src/kiro_crew/dashboard/side_readonly_spec.py`). Not chosen: it refuses calls that the
  chat's Trust and YOLO allow, which needs the owner's own entry.
- **The job's `Cron: <name>` tab.** Not chosen. The tab is an unattended slot
  (`UNATTENDED_SLOT_PREFIXES` in
  `src/kiro_crew/dashboard/session_control_parts/caller_access.py`), so no card is raised
  there, and a script or command job has no tab.
- **Fix with Crew, sent to the owning chat** instead of a new chat. Not chosen as the
  whole feature: the work starts only when the owner presses it. With the repair step,
  the diagnosis and the proposed fix are ready when the owner first looks, and the
  note's Ask for this fix button is that same hand-off inside the owning chat. Neither
  changes anything until the owner acts. The step costs at most one model call per
  failure streak and per day, three job fields, one note row and one card kind; for
  that, the diagnosis and a checked fix are waiting when the owner first looks.
- **One repair step per failed run.** Not chosen: a job that fails each minute would make
  a model call each minute, the case the alert's dedup window exists for.
- **One switch for the whole install.** Not chosen: one noisy job would spend calls for
  all of them.

## 6. Plan

One implementation PR, after a maintainer accepts this RFC. If review asks, it splits
into a backend PR (the switch in `cron_add` and `cron_update`, the step, the note and
the card kind) and a dashboard PR (the switch on the Schedule page job form and the
note's button).

Exit criteria:

1. A job without the switch gets the alert as on main, with no model call, no note and
   no card.
2. A script job with the switch that raises on two runs in a row gets one step and one
   note in its owning chat. After a successful run, or a resume that lifts an
   auto-pause, the next failure starts a new step once 24 hours have passed since the
   last one, and a job that fails, succeeds and fails again within 24 hours gets one
   step. A job that times out run after run gets one step.
3. A run held for the sign-in, an auth expiry, a usage-limit hold, a policy refusal, a
   run that never got a cron worker, a cancel and an interrupted run start no step.
4. A `kirocrew-lite` spec that mounts a tool, a missing spec, a KAS session whose
   registered entry mounts a server, and a session that does not report
   `spec_zero_tools` on a backend that does not load the spec each refuse the step, and
   a background backend outside `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` runs none. The step's
   prompt never reaches the shared `BACKGROUND_KEY` conversation. A step whose fresh
   conversation cannot start leaves its key's session destroyed, a `kirocrew-lite` spec
   repair resets the step's key, and each change of `repair_on_failure` writes one audit
   row.
5. The step raises no card. `propose_change` raises `schedule.repair` on a turn the
   owner sent in the job's owning chat, and on the continuation turn after the owner's
   press there, for a job whose switch is on. It refuses it from
   a cron run, a loop or nudge turn, a sub-agent and a card's reply (one of
   `NO_PERSON_ASKED_CODES`), from another chat, and for a job without the switch, and no
   approval mode presses it. Ask for this fix fills the owning chat's composer and sends
   nothing.
6. A repair card whose `script_source` names a credential path is refused when it is
   raised and when it is applied, and so is a card for a script file that another job
   names. The note proposes no new value for a script whose view is not reviewable, or
   for a command or message whose redacted text differs from its raw value, and a card
   that changes one is refused. An approved fix writes the file, and the next run passes
   `vet_job_at_fire_time`. Undo of an applied repair card restores the fields and the
   script. It is refused once the job's `cron_job_revision` or the script's digest
   differs from what the apply left, so an edit saved on the Schedule page after the
   apply stays.
7. A step that fails or times out leaves a note in the owning chat.
8. A job removed while its step runs gets no note, and a card raised for it fails with
   `not_found`.
9. `cron_add` and `cron_update` refuse `repair_on_failure` for an app's job, a job that
   no dashboard chat owns, and a desktop-agent routine.
10. The alert of a job with the switch says whether a step started, and why not when none
    did, and a channel post gives no chat title. The note's text passes
    `redact_exfiltration_urls` and `redact_credentials`.

## 7. Backward compatibility

Additive. All three job fields have defaults, so a job written before them reads as
off. An older build keeps the keys it does not know and writes them back (the
unknown-key carry in `src/kiro_crew/cron_service/store.py`), so a downgrade and an
upgrade keep the switch.
An older build does not clear `repair_asked_at` on a success, so after a downgrade and an
upgrade, a job whose step had run waits for one success on the newer build before its
next step. `propose_change` gets one kind; `schedule.update` and the alert path for a job
without the switch do not change. An older build does not know the `schedule.repair`
kind, so a repair card still pending at a downgrade cannot be applied there, and an
applied one cannot be undone there.

## 8. Security

- **What moves.** A failure can now start one model call and write one display-only
  note that the person did not ask for at that moment. The switch was turned on for that
  job, by the person on the Schedule page or by an agent with `cron_add` or
  `cron_update`, and the change is audited. It stays small: one call and one note per
  failure streak and at most one a day, for one job. No card comes from the step: a
  change card is raised only on a turn a person asked for and applies only on a
  person's press, in every approval mode
  (`docs/decisions/2026-12-28-every-change-to-kiro-crew-itself-is-a-card-a-person-presses-in-every-mode.md`,
  and "Never from automation" in `docs/request-for-change/rfc-agent-self-change.md`). So
  the card waits for one owner message in the owning chat.
- **Untrusted text.** The reason carries subprocess output, and the script is code the
  owner may not have read. Both go to a call on a spec confirmed to mount nothing, on a
  backend that refuses a tool call such a spec does not mount, so an instruction
  injected there cannot run, write, fetch or send anything. It can only shape the note,
  which the owner reads, and the note's text passes the alert's scrub and renders as
  plain text. Ask for this fix fences the note as data in a request for the
  `schedule.repair` card, as Fix with Crew fences a notification, and that card shows
  each change for the owner's press. On Trust or YOLO the owner's turn can still apply
  a fix with ordinary tools and no card, as any turn the owner sends can today; the
  fire-time vet and the sandbox still hold for the script it writes. The step runs on
  its own session with a fresh conversation, so the text does not reach a later
  background turn either.
- **Trust and YOLO.** The step makes no tool call, as the tool-less background turns that
  already exist make none (an auto title, a skill judge), so nothing in it waits for
  Trust or YOLO to answer. Whether it still counts as a new kind of background turn under
  the 2026-12-22 entry is open question 4. The owner's turn after the note takes the
  chat's Trust and YOLO like any turn there, and its ordinary tools keep the 2026-12-21
  table; only the card waits for a press in every mode.
- **Data.** The prompt carries the job's message, command and script source and the
  failure reason, each redacted as the script view and the alert redact them, to the
  model the background helper uses. A field the prompt could not show exactly as it is
  gets no proposed value, and a card that changes it is refused, so no redacted span is
  written back.
- **The script write.** It goes only to the job's script file under `crons/`, and only
  while no other job names that file. It refuses a link and a file that changed since
  the card was shown, and it runs `_vet_script_contents` first. An app's job and a
  desktop-agent routine never get the switch, so no app bundle script is written and no
  card ends a routine. The fire-time vet and the sandbox stay as they are.
- **Cost.** At most one model call per failure streak and per day, for a job whose
  switch is on, and one owner message before any card.

## 9. Open questions

1. A Bot's job that one of its workers made is owned by that worker's chat. Should its
   note go to the Bot's chat instead, as `note_cron_result` sends the Bot's run reports
   there, so the card is asked for there? A Bot's agent job already reports a changed
   reply to that chat, even for a run that stopped early, so such a job may not need the
   step.
2. A job made on the Schedule page has no owning chat, so it cannot opt in. Should the
   switch then name a chat for the repair?
3. The step runs on the background helper's model (`agent.role_models['background']`,
   `auto` by default). Should it use the owning chat's model instead?
4. The 2026-12-22 entry gives Bolin Chen the call on a new kind of background turn that
   does not take the chat's Trust or YOLO. Is the repair step such a kind? If so, the
   decision needs a new entry under `docs/decisions/` that quotes the owner's words, as
   the 2026-12-22 entry requires, and the implementation adds the step's rows to
   `test/test_trust_yolo_rule_table_children.py`.
