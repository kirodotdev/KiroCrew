# Kiro Crew hands a chat AWS credentials only after a person confirms the account and role in that chat

Summary: Every chat is wired for an AWS hand-out by default and is handed nothing until a person confirms the account and role in that chat; no approval mode answers for the person. The confirm is "once" or "no"; "always" ships only with a list and remove.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-11-27

## Decision

Every chat is wired for an AWS hand-out by default, with no setup step, and is
handed nothing until a person has confirmed the account and the role or user in
that chat. No approval mode answers for the person: not Trust, YOLO,
an `auto` job, a hook grant, a trusted pattern or channel trust, and not a mode
switched on while the card waits. The confirm lasts for that chat ("once") or is
refused ("no"). Sub-agents and workflow steps on a chat's own process share that
chat's confirm; another chat never does. A credential with no end time is not
handed out. A host with a governance policy, or with a sandbox floor that raises
the tier, is not served.

"Every chat" differs from the accepted design, which wires a chat whose AWS files
are hidden (`docs/request-for-change/rfc-aws-owner-granted-access.md` §6.2, M6).
Kiro Crew cannot always tell which chats those are, and a wrong "no" left a chat
with no route, which is the blockage the issue reports. Wiring adds one variable
and one small file and sets no AWS variable, so a chat where plain `aws` works
keeps working as it did. The hand-out is used only through the command prefix
the access tool returns after a yes.

This is the recorded acceptance that "Decisions needed" 1 of
`docs/request-for-change/rfc-host-credential-vending.md` asks for, for its AWS
route only. Its SSH route is not decided here.

## Why

- Without a route of Kiro Crew's own, a chat whose AWS files are hidden cannot use an
  account its owner shared, and users go around the mask.
- Handing out by default with nobody asked would give a third-party binary what the
  mask keeps from it. The confirm is what makes the default acceptable: the owner sees
  the account and role the host setup resolves to, not the agent's words.
- "Always" is left out on purpose. With no list of confirmed identities there is no
  way to take one back, so it ships only together with a list and remove.
- The maintainer ruled that the build stay lean and settled the open questions of
  `docs/request-for-change/rfc-aws-owner-granted-access.md` §16 for this build.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43263 -- the issue the route answers.
- https://github.com/kirodotdev/KiroCrew/pull/43318#pullrequestreview-6086476618 --
  the design, accepted as a whole; it leaves this question to the pull request that
  meets it.
- https://github.com/kirodotdev/KiroCrew/pull/44032 -- the pull request that delivers it.
- https://github.com/kirodotdev/KiroCrew/pull/44032#issuecomment-7245929691 -- the
  maintainer's comment on that pull request, restating this decision.
