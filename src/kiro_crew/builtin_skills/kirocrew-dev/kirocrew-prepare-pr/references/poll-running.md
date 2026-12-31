# `pr_status.py` exit 10: arming the poll loop

Moved verbatim from the kirocrew-prepare-pr `SKILL.md` core (Phase 3 step 5). The call itself is in `monitor-loop.md`.

   - **10** → still running. In a chat slot, load `kirocrew-core::monitor_start`
     as the `[TOOL NAMES]` block says, request a finite same-session loop, do the
     work of "While it runs" below, then END THE TURN.
     Slot-less subagent, cron, webhook and task-runner turns cannot arm one: use
     bounded in-turn `wait` + re-poll, or a poll job where your rules name
     `start_in_background` (`babysit`, "In-turn wait and poll"), and disclose that
     fallback.

     Arm it with the call in `references/monitor-loop.md` (read it first, swap in the
     real PR URL): `interval_secs=600, max_cycles=144, max_runtime_secs=86400,
     judge=False`. The loop is gated: an unchanged PR costs no turn and any change
     wakes it. Under a merge hold, rewrite its `Exit 0` clause as that file says; a
     hold heard after arming goes in with `monitor_update(message=...)` that turn
     (`references/rationale.md`). Omit `banner` on Slack/Discord/Webex. Loop mechanics
     belong to the `babysit` skill.

     A create-only refusal means a loop may already be active: inspect it on a
     later turn; never start another driver beside it. Missing hosting context
     permits bounded wait/poll. A retained-stop refusal needs the owner, not a
     retry. A manual pause or user stop is preserved; only an authorized budget
     increase revives a budget-paused loop.

     An acknowledgement is only a pending request, applied by the end of the turn. Do
     the ready work of "While it runs" below, then END THE TURN; do not retry
     because no loop is visible before the turn ends. On a later
     turn verify it with `monitor_inspect()` or
     `python3 $SKILL_DIR/scripts/monitor_armed.py --pr <n>` (**0** armed, **20**
     not, **2** unreadable — not proof of absence), and confirm `cycle_count`
     advances. Keep pending cycles to one status poll.

## While it runs

The checks take many minutes, and most of what follows them can be done now, each
only when the request asks for it: run on this head a check that comes after the
merge, prepare the backport on its own branch, draft the release note, verify the
head on a real machine. A problem found now costs one push, found after the merge
a second pull request. Never merge, tag, publish or mark ready early, and never
push to the pull request only to fill the time: a push restarts its checks.

## Which mechanism drives the loop

**Never hand the fix-and-push loop to a cron job or a HEARTBEAT.md task.** Neither
can push a revision, and both report success while doing nothing (why:
`references/rationale.md`). `monitor_watch` sees provider facts only, never reviewer
posts, so this loop stays on `monitor_start`.
