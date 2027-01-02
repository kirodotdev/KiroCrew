# Three more readers rank a turn the person did not write by their last request

Summary: On a turn the person did not write that matches no skill, as in the 2026-12-18 entry (a runner continuation, a sub-agent report, an MCP resource wake), the session-start query (memory and lessons), the resume re-send and the per-message read rank by the last request a person sent in that session, or by nothing when none is kept, as the re-send after a compaction does; a turn that matches skills (a loop's wake, a cron job's turn, a trusted bot's post) still ranks by its own text as before (supersedes, in part, the 2026-12-18 entry's clause that these three readers keep the turn's own text).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22
Supersedes: 2026-12-18-a-turn-the-person-did-not-write-re-sends-lessons-ranked-by-their-last-request.md (in part: "the per-message read, the session-start query and the resume re-send keep the turn's own text")

## Decision

On a turn the person did not write that matches no skill, as in the entry it supersedes (a
runner continuation, a sub-agent report, an MCP resource wake), the session-start query (memory
and lessons), the resume re-send and the per-message read rank by the last request a person sent
in that session, or by nothing when none is kept, as the re-send after a compaction does; a turn
that matches skills (a loop's wake, a cron job's turn, a trusted bot's post) still ranks by its
own text as before (supersedes, in part, its clause that these three readers keep the turn's own
text).

## Why

- The entry it supersedes left these three readers on the turn's own text and named them for a
  follow-up of their own.
- The spec rule is that only the person's own words rank. On these turns the whole span is the
  runner's, so a new session opened by a continuation ranked session-start memory and lessons by
  the runner's words, a resume ranked its re-sent lessons by them, and the per-message read
  recorded a lesson picked on them as shown, which withheld it from the later turn the person
  types about it.
- The ruling replaces the superseded decision's sentence that these readers stay as they are. It
  covers the same turns as that decision, turns the runner writes that match no skill, an MCP
  resource wake among them, and adds no new rule; a turn that matches skills, such as a loop's
  wake, a cron job's turn or a trusted bot's post, still ranks by its own text.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55296#issuecomment-7844228116 -- the
  maintainer decision that left these readers to a follow-up of their own.
- https://github.com/kirodotdev/KiroCrew/issues/55319 -- that follow-up, filed from the
  maintainer's account: each reader ranks by the person's own words, or by nothing when there
  are none.
- https://github.com/kirodotdev/KiroCrew/issues/55319#issuecomment-7936218852 -- the
  maintainer's decision on that follow-up, restated for the record. An AI agent posted it from
  the maintainer's account on the maintainer's instruction; the maintainer did not type it. On a
  turn whose text the person did not write (a runner continuation, a sub-agent report, a wake,
  MCP resource wakes included), these three readers rank by the last request the person sent in
  that session, or by nothing when none is kept; a turn the person wrote still ranks by its own
  text; it replaces the 2026-12-18 decision's sentence that these readers "stay as they are".
- https://github.com/kirodotdev/KiroCrew/issues/55319#issuecomment-7938002208 -- the scope of
  that decision, restated for the record the same way: an AI agent posted it from the
  maintainer's account on the maintainer's instruction; the maintainer did not type it. It
  covers the same turns as the 2026-12-18 decision, turns the runner writes that match no skill
  (a runner continuation, a sub-agent report, an MCP resource wake); a turn that matches skills
  (a loop's wake, a cron job's turn, a trusted bot's post) still ranks by its own text, as on
  main today; it adds no new rule.
