# A timed-out call whose cancel the engine never answers is not handed back inside the turn; the dashboard chat hands it back after a session reset

Summary: When the engine does not answer a timed-out call's `session/cancel` within the cancel grace, the dashboard chat resets and resumes the session and then tells the model the call timed out, a task-runner step resets and re-runs the step, and the other surfaces that hand the call back inside the turn end that turn as a turn past its prompt timeout; a sub-agent run is unchanged; a caller that streams a prompt itself ends such a turn on stale recovery (supersedes, in part, 2026-11-08-a-non-shell-tool-call-has-its-own-silence-timer.md for that case).
Decided by: Bolin Chen (bolichen97), Kiro Crew maintainer
Date: 2026-12-04
Supersedes: 2026-11-08-a-non-shell-tool-call-has-its-own-silence-timer.md (in part: for a call whose `session/cancel` the engine does not answer within the cancel grace, the surfaces it names that hand the call back inside the turn do not hand it back, and the dashboard chat hands it back after resetting and resuming the session, within its stale-recovery budget, instead of on the same session; a caller that streams a prompt itself outside those surfaces ends such a turn on stale recovery rather than on the tool stall; a sub-agent run is not changed by this entry, and everything else in that entry stands)

## Decision
When the engine does not answer a timed-out call's `session/cancel` within the cancel grace, the dashboard chat resets the session, resumes the same conversation and then tells the model the call timed out; a task-runner step resets the session and re-runs the step, as it does after any stall; and every other surface the 2026-11-08 entry names as handing the call back inside the turn ends that turn as it ends a turn past its prompt timeout.

## Why
- A hand-back written into a turn the engine never closed does not reach the model while the engine holds that turn: in the issue's live case the recovery turn got no event for 1611 s.
- Only the dashboard chat resets and resumes the session before it hands the call back; a task-runner step resets the session and re-runs the step; the other in-turn surfaces have no reset inside the turn, and none of them hands the call back.
- A sub-agent run still sends its tool-stall nudge on the same session, which may still be the turn the engine holds open; this entry does not decide that case.
- An answered cancel closes the turn, so every surface keeps the same-session hand-back then.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/45207#issuecomment-7426822202 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/45207#issuecomment-7427309345 -- the same decision for a caller that streams a prompt itself.
- https://github.com/kirodotdev/KiroCrew/issues/45207#issuecomment-7300021500 -- the plan it refines (the stale-recover route on no answer).
- https://github.com/kirodotdev/KiroCrew/issues/45207 -- the issue.
