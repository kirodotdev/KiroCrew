# Request-for-change assets

## Markdown evidence

This file indexes the Markdown evidence stored in this directory. Binary images
and interactive prototypes remain linked from their owning RFCs rather than
being duplicated here.

- [Autopilot 30-minute stage-timeout evidence](autopilot-stage-timeout-evidence.md)
  — sanitized incident inventory, lifecycle excerpts, provenance hashes, and a
  deterministic reproduction for `rfc-autopilot-stage-budgets.md`. That RFC is
  superseded by [rfc-retire-chat-autopilot.md](../rfc-retire-chat-autopilot.md),
  so the reproduction targets the removed Go All stage loop and applies only to
  the code baseline the appendix records.
- [Windows harness mask probes](windows-harness-mask-probes.md): what was
  measured on one Windows Server 2025 host before
  [rfc-windows-harness-mask.md](../rfc-windows-harness-mask.md) was written: the
  token a de-elevated child needs, the restricted-SID route and why it breaks
  Schannel, and the Low-integrity route.
- [Kiro Memory source: signed-in test kit](kiro-memory-source/README.md): the steps
  and the stdlib probe script (reads, and an opt-in write pass on made-up
  memories) that check
  [rfc-kiro-memory-source.md](../rfc-kiro-memory-source.md) §9 on a throwaway,
  signed-in TEST pod with made-up memories only.
