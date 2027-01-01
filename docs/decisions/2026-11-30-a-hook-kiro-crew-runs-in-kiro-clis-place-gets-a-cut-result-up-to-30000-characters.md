# A hook Kiro Crew runs in kiro-cli's place gets a result the hold cut up to 30,000 characters

Summary: Where Kiro Crew runs a `postToolUse` hook in kiro-cli's place, a tool result the about 8,000-character hold cut reaches it as the redacted result up to 30,000 characters, with `truncated` true only when that bound cut it; the chat's tool row and Hooks-page hooks keep their bounds (supersedes, in part, 2026-11-29-a-hook-kiro-crew-runs-in-kiro-clis-place-gets-its-tool-output-uncut.md).
Decided by: Bolin Chen (bolichen97), Kiro Crew maintainer
Date: 2026-11-30
Supersedes: 2026-11-29-a-hook-kiro-crew-runs-in-kiro-clis-place-gets-its-tool-output-uncut.md (in part: the about 8,000-character bound for those hooks, and `truncated` reading that hold)

## Decision

Where Kiro Crew runs a `postToolUse` hook in kiro-cli's place (an agent spec's own hooks, the bundled `kirocrew` audit hook and the `~/.kiro/hooks` files among them), a tool result the about 8,000-character hold cut reaches the hook as the redacted result up to 30,000 characters, with `output_length` its length and `truncated` true only when that bound cut it; a result that fits the hold reaches it as before, and the chat's tool row, the stored tool output and Hooks-page hooks keep their bounds.

## Why

- A guard hook that parses an MCP result of one JSON object cannot parse one the hold cut mid-object; the reporter measured 4 of 25 metadata-only ticket reads at 10,179 to 21,796 characters, all under the 30,000 characters they cite for kiro-cli's MCP results.
- Kiro Crew already receives and redacts the whole result it is sent before it applies the hold, so keeping a larger copy for those hooks needs neither a setting nor a check for which turns declare a hook.
- The same redaction runs on the text before any hook sees it; the bound is a size bound, not a security control.
- The bundled audit hook's `audit.log` record of a long shell result carries up to 30,000 characters where Kiro Crew runs the hook, as it carries the whole result on kiro-cli; the 8 MiB rotation still bounds the file.
- Options not chosen: a setting that raises the hold, and the larger copy only on turns whose agent spec declares a `postToolUse` hook.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44776#issuecomment-7269296372 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/44776 -- the request.
