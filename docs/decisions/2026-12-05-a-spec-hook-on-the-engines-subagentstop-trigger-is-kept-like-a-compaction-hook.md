# A spec hook on the engine's SubagentStop trigger is kept like a compaction hook

Summary: A hook on the engine's `SubagentStop` trigger, in an agent spec, `agent.kiro_hooks` or a `~/.kiro/hooks/*.json` file Kiro Crew reads, is kept the way a `PreCompact` or `PostCompact` hook is: stored, not sent to kiro-cli, listed as not sent where `agent.kiro_hooks` is shown, and given no number among a spec's hooks; running it is not part of the decision.
Decided by: Bolin Chen (bolichen97), Kiro Crew maintainer
Date: 2026-12-05

## Decision

A hook document on the engine's `SubagentStop` trigger, in an agent spec, in `agent.kiro_hooks` or in a `~/.kiro/hooks/*.json` file Kiro Crew reads, is accepted the way `PreCompact` and `PostCompact` are: it stays in the stored spec, is not sent to kiro-cli, is listed as not sent where `agent.kiro_hooks` is shown, and takes no number among a spec's hooks; running it is not part of this decision.

## Why

- The pinned engine accepts the trigger, so dropping it as an unknown trigger hid a hook written for that engine while the documents beside it loaded.
- On the engine a `SubagentStop` hook can only keep a dispatched sub-agent working, as a `Stop` hook does for a turn; it has no say over a tool call or a permission request, so the reason the `PermissionRequest` entry keeps that trigger out does not apply.
- Kiro Crew does not run the hook and does not hand spec hooks to the engine, so keeping it widens nothing, and giving it no number leaves the numbered policy names of the other hooks unchanged.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/47600#issuecomment-7436285190 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/47600 -- the question.
