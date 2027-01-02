# A sub-agent stopped at its turn or child-escalation limit records the credits its cancelled prompt reports

Summary: At its turn or child-escalation limit a sub-agent run cancels the running prompt, reads it to its end, rejecting every later permission request with the same bail reason, and writes the usage that end reports as the prompt's one usage row; a cancel that is not acked, the transport's cancel-grace ending, no terminal or a terminal with no billing writes no row, and the error, failed count and tombstone stay as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

At the turn limit and the child-escalation limit, Kiro Crew answers the request
that crossed the limit, tells the backend to cancel the running prompt with the
provider's `cancel()` (`wait_ack_timeout=0`), reads the same stream to the
prompt's end while it rejects every later permission request with the same bail
reason, and records the usage that end reports as the prompt's one usage row;
if no billed value arrives within the transport's existing cancel grace, or the
cancel is not acked, no usage row is written; the ending is final (Stop hooks
fire as they do for a stopped prompt and cannot continue it, nothing resumes,
recovers or retries it), and the error, failed count, tombstone and partial
result stay as before.

## Why

- A prompt's credits arrive in its terminal, and the limit bails cut the prompt
  before it, so a sub-agent stopped at a limit had no usage row and a notice
  with time only (the issue).
- Option 1 reuses the provider's existing cancel and the existing bounded wait
  for its answer; option 2 would need a new path for frames that Kiro Crew drops
  on purpose once a prompt is cut (the maintainer's comment).
- The issue asked for no 0-credit row when the value did not arrive, because
  downstream it reads as a real 0.
- Not decided here: the dashboard-stop force-kill case, attributing credits at
  session close, and any change to the usage-row format.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/45499#issuecomment-7316392377 --
  the maintainer's decision and the rules of the change.
- https://github.com/kirodotdev/KiroCrew/issues/45499 -- the issue.
