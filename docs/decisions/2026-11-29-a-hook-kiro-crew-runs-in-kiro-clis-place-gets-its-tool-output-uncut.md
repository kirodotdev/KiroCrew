# A hook Kiro Crew runs in kiro-cli's place gets its tool output uncut

Summary: Where Kiro Crew runs a `postToolUse` hook in kiro-cli's place (an agent spec's own, a `~/.kiro/hooks` file), `tool_response.output` is the redacted output uncut, up to the about 8,000 characters it keeps of a tool result, with `truncated` true when that hold cut it; Hooks-page hooks keep the 2,000 cut (supersedes, in part, 2026-11-22-a-posttooluse-hook-is-told-when-its-tool-output-was-cut.md).
Decided by: Bolin Chen (bolichen97), Kiro Crew maintainer
Date: 2026-11-29
Supersedes: 2026-11-22-a-posttooluse-hook-is-told-when-its-tool-output-was-cut.md (in part: the 2,000-character bound, for the hooks Kiro Crew runs in kiro-cli's place)

## Decision

Where Kiro Crew runs a `postToolUse` hook in kiro-cli's place (an agent spec's own hooks, the bundled `kirocrew` audit hook and the `~/.kiro/hooks` files among them), `tool_response.output` is the redacted tool output uncut, up to the about 8,000 characters Kiro Crew keeps of a tool result, with `output_length` its length and `truncated` true when that hold cut the result; Hooks-page hooks keep the 2,000-character cut, and every other rule of the 2026-11-22 entry stands.

## Why

- kiro-cli gives the hooks it runs the whole result, so a spec whose `postToolUse` hook checks the result it guards finished on kiro-cli and could not finish on Kiro Crew: a guard over pinned pages of 1.3 to 2.7 KB could verify only those under 2,000 characters.
- `kiro-cli agent migrate` moves a spec's embedded hooks into standalone hook files, so a spec hook and a `~/.kiro/hooks` file get the same payload.
- The same redaction runs on the text before any hook sees it; the cut was a size bound, not a security control.
- A hook still learns when the 8,000-character hold cut a result: the hold marks the result it cut, and `truncated` reads that mark.
- The bundled audit hook's `audit.log` record of a long shell result carries up to about 8,000 characters of output, as it carries the whole result on kiro-cli; the 8 MiB rotation still bounds the file.
- Options not chosen: a Kiro Crew-only spec field for the cap (a key kiro-cli does not know, for a parity case that needs none), and raising the cut for the Hooks page's own hooks (nobody asked for it).

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44640#issuecomment-7263742516 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/44640 -- the request.
