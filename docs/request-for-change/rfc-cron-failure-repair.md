---
title: Cron failure repair -- one repair step for a failing scheduled job, with the fix on a card the owner approves
summary: "Nothing built; it changes no code. Verified at `430ca0d4fc`: a failed scheduled job only alerts (`_alert_cron_failure` and `_cron_single_failure` in `slack/gateway_runtime/cron_failure.py`); this proposes one repair step for a failing job, with the fix on a card the owner approves."
status: draft
author: jingchaodev
created: 2026-12-23
last-audited: 2026-12-23
audited-at: 430ca0d4fc
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Cron failure repair

- Status: draft. Nothing on main. Acceptance requested from a maintainer.
- Implementation: not started. One PR follows acceptance (section 6).
- Code read at `430ca0d4fc`.

## Summary

A scheduled job can opt in to repair. When such a job fails, Kiro Crew runs one
repair step for it: one model call with no tools, which gets the failure reason, the
job and its script. The answer lands in the dashboard chat that owns the job, as one
card that proposes a fix, or as one note that says what the owner must do. The step
itself can change nothing, because it has no tools, and nothing changes until the
owner presses the card's button. The step runs only on a backend that refuses a tool
call a tool-less spec does not mount; on any other backend the alert is as on main. A
job gets one repair step per failure streak. The switch is per job and off by
default, so a job that never opts in works as it does on main.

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
one model call per failure streak, never one per failed run, and that call runs no
tools and starts no turn in any chat.

## 2. Goals and non-goals

Goals:

- One repair step per failure streak, for a job whose switch is on.
- The fix reaches the job only through a card the owner approves.
- A changed script passes the same checks as any script (`_vet_script_contents` and
  the fire-time vet) and runs in the same sandbox.
- No repair step for a failure that no job edit fixes: an expired sign-in, a
  usage-limit hold or a policy refusal.

Non-goals:

- Applying a fix without the owner.
- An agent turn with tools for the repair (section 5).
- Running the job again after the fix. The owner presses Run now, or the next run
  comes on schedule.
- Repairing an app's job. Its script ships from the app's repository.
- Changing the alert threshold, the dedup window, the auto-pause rules, or what Trust
  and YOLO answer.

## 3. Design

| Part | Behaviour |
|---|---|
| Switch | A new job field, `repair_on_failure`, false by default. The Schedule page job form has a switch for it, and `cron_add` and `cron_update` take it, so an agent can set it as it sets any other field of a job. Each change of it writes one audit row, as `CronJob.audit_auto_pause_limit_change` does for a pause limit past the default. It is refused for an app's job and for a job that no dashboard chat owns. |
| Which failures | A run that failed and was counted: a script that raised, a command that exited non-zero, an agent turn that raised or stopped early, and a run past its time limit. Not these: a run held for the host sign-in (`awaiting_sign_in`), an auth-expiry failure (`_auth_expiry`), a usage-limit hold (`hold_for_usage_limit`), a policy or deny-rule refusal (`denied`), a run counted as no failure (`uncounted`), a run that never got a cron worker (`run_never_started`), the owner's cancel, and a run that a gateway stop cut short (`_alert_cron_interrupted`). |
| When | At the first failure of a streak whose alert `_failure_alert_due` calls due. For a silent, `delete_after_run` or `at` job, that is always the first failure. For any other job, it is the failure at `alert_after_failures` (1 by default), or the run that reaches the pause limit if that comes first. A silent job gets the step too, and its card or note is then the only word the owner gets about the failure. |
| Once per streak | A second new field, `repair_asked_at` (an epoch, 0 for none), is saved before the step starts. While it is set, no other step starts. `CronJob.record_success` and a resume that lifts an auto-pause (`CronService._enable_job_locked`) clear it: those are the two places that reset `consecutive_failures` today. A timeout clears the failure dedup anchor but not `repair_asked_at`, so a job that times out run after run gets one step. |
| Where | The dashboard chat that owns the job: its `session_key`, the chat that made it with `cron_add`, while that chat still exists. When it is gone, no step runs and the alert is as on main. |
| Step | One turn of the `kirocrew-lite` background agent, through the background helper (`src/kiro_crew/llm_helpers_parts/background_turns.py`), on a session key of its own, not the shared `BACKGROUND_KEY` (`src/kiro_crew/session_parts/policy.py`). Each step starts a fresh conversation, and when one cannot start, the key's session is destroyed before the next step, so one job's text does not reach another background turn. A step starts only while the backend that background turns use is one of `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` (`src/kiro_crew/agent_sdk/backends_mcp.py`), the backends that refuse a tool call a tool-less spec does not mount; on any other backend no step runs, and the alert is as on main. Its prompt is sent only when the session passes the checks the knowledge pool's workers make before they send a document's text: the agent's spec is confirmed to mount nothing (`_lite_spec_toolless` in `src/kiro_crew/knowledge/llm_pool_session.py`, which refuses a missing or unreadable spec); on KAS, the entry the session registered mounts nothing too (`_registered_entry_mounts_nothing`, which `SessionWorker` checks before it sends); and on a backend that does not load the spec, the live session reports `spec_zero_tools`, as `AcpWorker` requires (`src/kiro_crew/knowledge/llm_pool.py`). A repair of that spec resets the step's key, as it resets the shared background keys. The prompt holds the job's kind, name, schedule and message; the failure reason, redacted with `_scrubbed` and capped at `_CRON_FAILURE_DETAIL_CAP` for every job kind; for a script job, its source as the script view shows it (`api_cron_script_source`: read through a link-refusing reader and redacted); and for a command job, its command. Each one is redacted, fenced, and labelled as data, not instructions. The step asks for one JSON answer: either new values for the job's fields, or what the owner must do. A timeout and an output cap bound it. |
| Card | The gateway checks the answer and raises one `schedule.repair` card in the owning chat, through the proposal path the gateway already uses for the cards it raises itself (`propose_in_slot`). Like the `GATEWAY_RESOLVED_KINDS`, the kind is the gateway's own: `propose_change` refuses it, so no agent turn can raise it. The card may change the job's message, cron and timezone, as `schedule.update` does, plus `script_source` (the whole new text of the job's script file), `command`, `timeout` (the script or command time limit) and `timeout_secs` (the run's time limit). It shows each change as before and after, with the step's diagnosis as its reason. `schedule.update` does not change. |
| Redacted text | A card may change the script, the command or the message only when the prompt showed that field exactly as it is. For the script, `_display_source` must call the view reviewable (nothing redacted, no byte replaced), and the file must be under the view's size cap; for the command and the message, the redacted text must equal the raw value. Otherwise the prompt still carries the redacted field for the diagnosis, but the answer may not change it, so a redacted span can never be written back over a real value. |
| Note | When the answer names no fix, the fix fails the checks, or the step itself fails (an error, its timeout, its output cap, a refused session), the gateway writes one row in the owning chat with the diagnosis, or with why the step did not finish, and what the owner must do. The row is a display-only `notice` row (`DISPLAY_ONLY_ROLES` in `src/kiro_crew/history_projection_contract.py`), as a card's row is, so it starts no turn and no later turn of that chat reads it as conversation. |
| Apply | `script_source` must pass `_vet_script_contents`. It is written to the job's script file through the same link-refusing path, only while the file still has the digest the card showed and no other job names that file. A `command` must pass `_vet_command_governance` and `_vet_shell_command`, as at fire time. |
| After the fix | The run path does not change. `vet_job_at_fire_time` still scans the script before each run, and the script still runs in its sandbox. A script with a secret grant needs that grant approved again, as after any edit (`secret_env_pin`). |
| Alert | The failure alert that starts a step gets one more line, which names the owning chat. A step that starts leaves a card or a note there. If the gateway stops during the step, or the job is removed, nothing lands, `repair_asked_at` stays set, and the job's next step waits for a success or a resume. |

## 4. Why per job and off by default

- A repair step spends a model call, often for a script job whose owner chose a script
  to spend none. Only the owner knows which jobs are worth that.
- Off by default keeps the rule the alert follows today for every job that does not opt
  in, so no default changes.
- A switch per job lets a noisy job stay as it is while a nightly job gets repaired.

## 5. Alternatives

- **A repair turn of the owning chat's own agent.** Not chosen. Like every turn of that
  chat, it would take the chat's Trust and YOLO
  (`docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`),
  and only the owner may decide that a kind of turn does not
  (`docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md`). The chat's own
  spec also lets the backend approve its `allowedTools` before Kiro Crew's gate sees the
  call (`src/kiro_crew/agent_materialization/auto_approve.py`). So the card would not be
  the only way a fix lands, and an instruction injected in the failure text would run
  with the chat's grants. Such a turn could look further than a call with no tools; the
  owner can still ask the chat's agent in a normal turn after reading the note.
- **The same turn on a derived read-only spec**, as a side turn runs on one
  (`src/kiro_crew/dashboard/side_readonly_spec.py`). Not chosen: it refuses calls that the
  chat's Trust and YOLO allow, which needs the owner's own entry.
- **The job's `Cron: <name>` tab.** Not chosen. The tab is an unattended slot
  (`UNATTENDED_SLOT_PREFIXES` in
  `src/kiro_crew/dashboard/session_control_parts/caller_access.py`), so no card is raised
  there, and a script or command job has no tab.
- **Fix with Crew, sent to the owning chat** instead of a new chat. Not chosen as the
  whole feature: the work starts only when the owner presses it. With the repair step,
  the diagnosis and the proposed fix are ready when the owner first looks. Both wait for
  the owner's press to change anything. It needs no switch and is a cheap follow-up.
- **One repair step per failed run.** Not chosen: a job that fails each minute would make
  a model call each minute, the case the alert's dedup window exists for.
- **One switch for the whole install.** Not chosen: one noisy job would spend calls for
  all of them.

## 6. Plan

One implementation PR, after a maintainer accepts this RFC. If review asks, it splits
into a backend PR (the switch in `cron_add` and `cron_update`, the step and the card)
and a Schedule page PR (the switch on the job form).

Exit criteria:

1. A job without the switch gets the alert as on main, with no model call and no card.
2. A script job with the switch that raises on two runs in a row gets one step, and one
   card or note in its owning chat. After a successful run, the next failure starts a
   new step. A job that times out run after run gets one step.
3. A run held for the sign-in, an auth expiry, a usage-limit hold, a policy refusal, a
   run that never got a cron worker, a cancel and an interrupted run start no step.
4. `propose_change` refuses `schedule.repair`. A `kirocrew-lite` spec that mounts a tool,
   a missing spec, a KAS session whose registered entry mounts a server, and a session that
   does not report `spec_zero_tools` on a backend that does not load the spec each refuse
   the step, and a background backend outside `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` runs
   none. The step's prompt never reaches the shared `BACKGROUND_KEY` conversation. A step
   whose fresh conversation cannot start leaves its key's session destroyed, a
   `kirocrew-lite` spec repair resets the step's key, and each change of
   `repair_on_failure` writes one audit row.
5. A repair card whose `script_source` names a credential path is refused when it is
   raised and when it is applied, and so is a card for a script file that another job
   names. An answer that changes a script whose view is not reviewable, or a command
   or message whose redacted text differs from its raw value, gets a note. An approved
   fix writes the file, and the next run passes `vet_job_at_fire_time`.
6. A step that fails or times out leaves a note in the owning chat.
7. A job removed while its step runs gets no card, and a card left from it fails with
   `not_found`.

## 7. Backward compatibility

Additive. Both job fields have defaults, so a job written before them reads as off. An
older build keeps the keys it does not know and writes them back (the unknown-key carry
in `src/kiro_crew/cron_service/store.py`), so a downgrade and an upgrade keep the switch.
An older build does not clear `repair_asked_at` on a success, so after a downgrade and an
upgrade, a job whose step had run waits for one success on the newer build before its
next step. `schedule.update`, `propose_change` and the alert path for a job without the
switch do not change. An older build does not know the `schedule.repair` kind, so a
repair card still pending at a downgrade cannot be applied there.

## 8. Security

- **What moves.** A failure can now start one model call and raise one change card that
  the person did not ask for at that moment. The switch was turned on for that job, by
  the person on the Schedule page or by an agent with `cron_add` or `cron_update`, and
  the change is audited. It stays small: one call and one card per failure streak, one
  kind, one job, and no agent can raise the kind.
- **Untrusted text.** The reason carries subprocess output, and the script is code the
  owner may not have read. Both go to a call on a spec confirmed to mount nothing, on a
  backend that refuses a tool call such a spec does not mount, so an instruction
  injected there cannot run, write, fetch or send anything. It can only shape the answer,
  which the gateway checks against the card kind and the owner reads before pressing. The
  step runs on its own session with a fresh conversation, so the text does not reach a
  later background turn either.
- **Trust and YOLO.** The step makes no tool call, as the tool-less background turns that
  already exist make none (an auto title, a skill judge), so nothing in it waits for
  Trust or YOLO to answer. Whether it still counts as a new kind of background turn, and
  its card as a new approval card, under the 2026-12-22 entry is open question 5.
- **Data.** The prompt carries the job's message, command and script source and the
  failure reason, each redacted as the script view and the alert redact them, to the
  model the background helper uses. A field the prompt could not show exactly as it is
  never gets a change, so no redacted span is written back.
- **The script write.** It goes only to the job's script file under `crons/`, and only
  while no other job names that file. It refuses a link and a file that changed since
  the card was shown, and it runs `_vet_script_contents` first. An app's job never gets
  the switch, so no app bundle script is written. The fire-time vet and the sandbox stay
  as they are.
- **Cost.** One model call per failure streak, for a job whose switch is on.

## 9. Open questions

1. A job that fails every other run makes a call every other run. Should a job also get
   at most one repair step per day?
2. A Bot's job that one of its workers made is owned by that worker's chat. Should its
   note and card go to the Bot's chat instead, as `note_cron_result` sends the Bot's run
   reports there?
3. A job made on the Schedule page has no owning chat, so it cannot opt in. Should the
   switch then name a chat for the repair?
4. The step runs on the background helper's model (`agent.role_models['background']`,
   `auto` by default). Should it use the owning chat's model instead?
5. The 2026-12-22 entry gives Bolin Chen the call on a card that did not show before and
   on a new kind of background turn that does not take the chat's Trust or YOLO, and
   `docs/decisions/2026-11-14-a-repeated-card-proposal-shows-the-waiting-card-again.md`
   calls a waiting change card an approval card. Is the repair step such a kind, and its
   card such a card? If so, the decision needs a new entry under `docs/decisions/` that
   quotes the owner's words, as the 2026-12-22 entry requires, and the implementation
   adds the step's rows to `test/test_trust_yolo_rule_table_children.py`.
