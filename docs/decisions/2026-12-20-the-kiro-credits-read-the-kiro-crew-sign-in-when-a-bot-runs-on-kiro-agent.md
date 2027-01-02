# The Kiro credits read the Kiro Crew sign-in when a Bot runs on Kiro Agent

Summary: When a session runs on Kiro Agent (the main harness, or a Bot on Kiro Agent beside a main on another harness), the top-bar credits read the account Kiro Crew's own engine signs in with (the stored Kiro Crew sign-in, or `KIRO_API_KEY` where it signs Kiro Agent in) and Settings > Kiro account's Credits card does so for a stored sign-in; on a Claude Code main with nothing on kiro-cli the refresh after a Kiro Crew sign-in answers "no reading" instead of failing; a signed-out mixed setup keeps the quiet "Sign in to Kiro" segment, and a failover member alone does not count.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

When a session here runs on Kiro Agent (the main harness, or a Bot on Kiro Agent beside a main on another harness, the rule the dashboard offers the Kiro sign-in by), the top-bar credits segment reads and names the account Kiro Crew's own engine signs in with (the stored Kiro Crew sign-in, or `KIRO_API_KEY` where it signs Kiro Agent in), Settings > Kiro account's Credits card does so for a stored sign-in, and on a Claude Code main with nothing on kiro-cli the refresh posted after a Kiro Crew sign-in answers "no reading" instead of failing; a signed-out mixed setup keeps the quiet "Sign in to Kiro" segment, and an `agent.acp_failover` member alone does not count.

## Why

- Kiro Crew runs only its own engine for Kiro Agent, so its sign-in is the only Kiro account a session here spends; a reading keyed on the main harness alone showed nothing for the account a Bot on Kiro Agent uses.
- With this reading the same setup also: preselects Kiro Crew's own identity in the Remote Crew launch form; names the owner by that sign-in's email on a Shared Crew (a signed-out reading carries none, so the owner name falls back to the machine's); answers `/usage` in the Bot's Kiro Agent chat with that balance or "sign in again"; sends the opt-in plan-credit alerts (`telemetry.plan_alert_pcts`) for that account; and reads the balance from the Kiro service once per refresh interval, as a Kiro Agent main does. Where `KIRO_API_KEY` signs the Bot's Kiro Agent in, Kiro Agent's model list, `kirocrew kas whoami` and `kirocrew setup` also count the key as the sign-in.
- Beside a Bot on Kiro Agent a signed-out setup shows the quiet "Sign in to Kiro" segment in place of the credits dash. A stored Kiro Crew sign-in that can no longer be refreshed keeps its dash, whose popup says to sign in again, and the other no-balance readings (a key whose balance was not read, no reading yet, a failed read) keep their dash, as on a Kiro Agent main.
- Not changed: which account an install whose main harness is Kiro Agent reads; a Claude-only install's screen; another main where neither the main harness nor a Bot runs on Kiro Agent keeps the refusal of that refresh; the Credits card stays hidden while nothing is stored (`2026-12-11-the-kiro-account-tab-shows-only-the-account-signed-in-to-kiro-crew.md`); Settings > Kiro account counts `KIRO_API_KEY` as the sign-in only beside a Kiro Agent main, so beside another main a key alone keeps the plain sign-in card there (the follow-up issue below).

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55110#issuecomment-7879811388 -- the maintainer's decision on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/55110 -- the issue.
- https://github.com/kirodotdev/KiroCrew/issues/56222 -- the follow-up: Settings > Kiro account with `KIRO_API_KEY` beside another main.
