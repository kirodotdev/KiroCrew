# YOLO and "Trust all tools" answer a deny-rule override card and a confirm-only MCP ask

Summary: On a person's dashboard chat, on a turn they sent, a live YOLO or "Trust all tools" shows no deny-rule override card and allows each refused call once, every time (except a disk or home wipe, a protected-branch push and a reverse shell), and accepts an MCP server's confirm-only ask with no card; a form asking for values and a URL ask still wait for a person (supersedes the 2026-11-15 entry's clause that only the owner's click answers an override card).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-08
Supersedes: 2026-11-15-the-approval-timeout-note-advises-yolo-only-when-yolo-would-answer.md (its clause that a deny-rules override card is answered only by the owner's own click)

## Decision

On a dashboard chat the owner drives, on a turn the owner sent, a live YOLO that reaches the chat or the chat's own "Trust all tools" shows no deny-rule override card and allows each refused call once, every time with no limit, except for a wipe of the whole disk or home folder, a push the protected-branch rules refuse and a reverse shell, which keep their card for a person; either grant accepts an MCP server's confirm-only ask (a form with no fields) with no card, for a call of the agent's own that YOLO or Trust approved on that turn, while a form that asks for values, a URL ask and a sub-agent's ask still wait for a person.

## Why

- The owner's words, on 2026-12-08 at 14:21 PST: "开 PR 给 YOLO 和 Trust 全方位松绑" (open a PR that fully unbinds YOLO and Trust), and at 14:30 PST: "我作为 KiroCrew team tech lead 我同意安全松绑 作为新的 team decision" (as the Kiro Crew team tech lead I agree to loosen these safety checks, as a new team decision). <!-- brand-ok: the owner's words, quoted verbatim -->
- At 19:00 PST: "开了 YOLO 或 Trust 以后 就不弹卡片了 一律允许 不限次数" (once YOLO or Trust is on, show no card at all, always allow, with no limit on how many times).
- A user running long unattended work with YOLO on lost an hour to a confirm card for a share they had asked for in their first message, and others to override cards they could not answer while away.
- The held rules are the maintainer's chosen set; every other rule's second judgement, transport floor and audit entry are unchanged.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/49727#issuecomment-7534418514 -- the maintainer's ruling, restated on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/49727#issuecomment-7538812126 -- the refinement to no card and no limit.
- https://github.com/kirodotdev/KiroCrew/issues/49727 -- the issue.
- `docs/decisions/2026-11-15-the-approval-timeout-note-advises-yolo-only-when-yolo-would-answer.md`: the clause this narrows.
