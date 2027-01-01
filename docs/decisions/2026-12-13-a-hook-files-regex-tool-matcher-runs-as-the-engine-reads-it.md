# A hook file's regex tool matcher runs as the engine reads it

Summary: In a `~/.kiro/hooks` or turned-on `.kiro/hooks` file Kiro Crew runs on the Kiro Agent backend, a `PreToolUse`/`PostToolUse` matcher written as a regular expression is tested against the one tool id the engine states for the call (no id: `PreToolUse` runs, `PostToolUse` does not, except on a shell command, named by the engine's shell id); it is numbered and fired after its file's other hooks, and a folder turned on before asks once more.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13

## Decision

In a standalone hook file Kiro Crew runs on the Kiro Agent backend (`~/.kiro/hooks/*.json`, a turned-on folder's `.kiro/hooks/*.json`), a `PreToolUse` or `PostToolUse` matcher written as a regular expression loads and is tested, unanchored and case-sensitive, against the one tool id the engine states for the call, as the engine tests it; when the call states no id, a `PreToolUse` hook runs and a `PostToolUse` hook does not, except on a shell command, which Kiro Crew names by the engine's shell tool id. Such a hook is numbered, named, capped and fired after its file's other hooks, and a folder turned on before these matchers loaded asks once more. Agent specs' own `hooks`, the materialized kiro-cli spec and Hooks-page hooks are not changed.

## Why

- Hook files written for the engine use such matchers (AWS AI-DLC's guard on every tool but the reads, its log hook on sub-agent calls), and Kiro Crew dropped them, so a guard the author relied on never ran.
- Testing the one stated id, not every name Kiro Crew knows the tool by, keeps a negative pattern from matching the call it excludes through an alias. A pattern that excludes a name the engine never states (`^(?!web_search$)` on a `remote_web_search` call) matches, as it does in the engine.
- Numbering these hooks last keeps every other hook's policy name and cap slot.
- The folder's Turn on row lists the commands that will run, and these hooks did not run when it was pressed.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46900#issuecomment-7670926582 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/46900 -- the question.
- https://github.com/kirodotdev/KiroCrew/pull/49372 -- the change this builds on.
