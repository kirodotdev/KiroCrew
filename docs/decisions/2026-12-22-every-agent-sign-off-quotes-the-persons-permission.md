# An agent asks, and on the person's yes signs off any overridable review, stating that yes; no grant entry is needed

Summary: An agent asks, and on the person's yes signs off any gate a person can override, for the account it posts from, as a labelled agent sign-off whose `Human permission:` line quotes the yes and the question; it posts it itself, and no grant entry is needed. Supersedes the 2026-12-18 sign-off design.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22
Supersedes: 2026-12-18-agents-sign-off-from-the-owners-account-under-a-grant.md

## Decision

An AI agent may override or sign off any review gate that a person can override
(an `/ai-review override` of any class, a Sensitive Change review record, a
`/pr-size approve`, and a waiver label or body line) for the person whose account
it posts from, after asking that person and getting a yes, only as a labelled
agent sign-off whose `Human permission:` line states the yes and the question it
answered, in English and never as the person's words verbatim; the agent posts it itself, so the person never pastes it, and no
`Agent sign-off grant:` entry is required any more.

## Why

- The owner's request, 2026-12-22: allow an AI agent to override a review on the
  submitter's behalf with the human's permission attached, and allow the same for
  every other CI gate a person can override.
- The owner's follow-up the same day: automate it, so people never paste anything
  by hand.
- The owner's ruling on the grant entry: drop the rule that an account needs a
  grant entry under docs/decisions/; the agent asks whether it may override, and
  the person's yes is enough.
- The owner's ruling on wording: on this public repository the permission line is
  an English summary of the yes, never the person's chat words verbatim.
- The 2026-12-18 design stays as it was otherwise: the marker naming the poster,
  refusal on a fork pull request and for lane `all`, and a sign-off is never an
  approval. Existing grant entries stay, unread; a marker that still links one is
  accepted. The unlabelled `agent:` override reason is
  retired: an agent's override is always a labelled sign-off.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57295#issuecomment-7973996324 --
  the owner's decisions, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/issues/57293 -- the issue.
