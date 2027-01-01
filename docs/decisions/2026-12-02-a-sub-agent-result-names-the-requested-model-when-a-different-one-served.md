# A sub-agent result names the requested model when a different one served

Summary: When a sub-agent's served model is a different model from its pin, by the card's `isModelDowngrade` rule, the text the parent agent reads says `model <served> (asked for <requested>)` on its digest line or completion event, `spawn_sub_agents` record and `spawn_status`; the run itself is unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-02

## Decision
When a sub-agent's served model is a different model from its pin, by the same rule as the completion card's downgrade chip (`isModelDowngrade`), the text the parent agent reads says `model <served> (asked for <requested>)`: on the member's wave digest line, and for a completed lone run as one line on its completion event, its `spawn_sub_agents` record and `spawn_status`; the run itself is unchanged, with no refusal or warning at spawn time.

## Why
The dashboard already flagged the swap with its amber chip, but the parent agent saw only the served id. The rule is the card's, so an `auto` member or an alias of its pin never reads as a downgrade, and a missed downgrade is safer than a false one. The requested model comes from the caller, so it passes the same display redaction as the served id.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/19735#issuecomment-7358711532
- https://github.com/kirodotdev/KiroCrew/issues/19735
