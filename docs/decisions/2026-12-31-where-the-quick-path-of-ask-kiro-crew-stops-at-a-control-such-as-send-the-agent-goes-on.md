# Where the quick path of Ask Kiro Crew stops at a control such as Send or Delete, the agent goes on

Summary: When the quick path of Ask Kiro Crew (a short desktop task) comes to a control that sends, deletes or does the like, it does not press it and hands the request to the agent of the panel, which goes on from there in that chat's approval mode, instead of ending with "Needs you" and leaving the rest to the person.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

When the quick path of Ask Kiro Crew stops at a control such as Send or Delete, it hands the request to the agent of the panel, which goes on from there in the approval mode of that chat.

## Why

- The owner's answer, 2026-12-31: "都同意" (I agree to all of them), to a numbered list of five points, each with a recommendation. The point was: "快速通道停在发送或删除按钮时，由面板里的 agent 接着做；发送和删除仍由你点。" (When the quick path stops at a button such as Send or Delete, the agent of the panel goes on from there; sending and deleting are still clicked by you.)
- Told with it the same day: the agent goes on in the approval mode of that chat, and a card asks before it really sends or deletes.
- Until then the run ended there, said that it needs the person, and left the rest of the request to them.
- What stays: the quick path itself presses no such control.
- Not part of this decision: in which approval mode which card shows. The entries on the modes and on the cards say that.
- It replaces no entry. `2026-12-30-the-quick-path-judges-the-control-it-would-press-not-the-words-of-the-request.md` says where the quick path stops, and leaves open who goes on. The old rule stood in `docs/request-for-change/rfc-computer-use-desktop-agent.md` ("A Needs-you stop or a person's stop never hands off").

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8273196329 -- the first point, and the owner's answer. An agent posted it from the owner's account and says so in it.
- https://github.com/kirodotdev/KiroCrew/pull/64102 -- the pull request that builds it.
