# A bulk memory forget asks once, for the number of keys

Summary: `kirocrew memory forget --file <path>` shows every listed key once with a short preview, asks once for the number of keys, and forgets each only if its value is still the one shown; no `learn remove --file`, `--dry-run`, per-line `--superseded-by` or automatic backup.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

`kirocrew memory forget --file <path>` (one key per line, `pref.*` and `lesson.*` keys alike) shows every key once with a short preview, asks one question, which the owner answers by typing the number of keys shown, and forgets each key only if its value is still the one shown, ending with forgotten / not found / failed counts; there is no `learn remove --file`, `--dry-run`, per-line `--superseded-by` or automatic backup.

## Why

- Cleaning up hundreds of stale facts one prompt per key is the problem; one review and one approval is the request.
- A number that changes with each list cannot be typed by reflex the way a fixed phrase can, and it ties the answer to the list just shown.
- The owner-only gate, the interactive terminal and the per-key value check stay as they are, so nothing that changed after it was shown is removed.
- A lesson in the memory store already has an exact identity, its `lesson.*` key, so a second batch command matching rule text would be the loose matching the request wanted to avoid.
- Any answer other than the number forgets nothing, so declining the question is the dry run; `kirocrew memory backup` already makes a backup first.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42839#issuecomment-7239195235 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/42839 -- the request.
