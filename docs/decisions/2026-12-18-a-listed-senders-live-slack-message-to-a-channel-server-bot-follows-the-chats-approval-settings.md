# On a Bot connected to Slack through a channel server, a live message from a person whose id is written in `allow_senders` starts a turn that follows the chat's approval settings

Summary: On a Bot connected to Slack through a channel server, a message the Bot's own server proved live, from a person whose id is written in the Bot's `allow_senders`, starts a turn whose tool calls follow the chat's approval settings as a message typed in the dashboard does (the chat's Trust, the Trust a Bot with no mode set opens in included; a live YOLO grant; the always-allow patterns the owner already saved); override cards, confirm-only MCP asks and Approve-for-me are not answered on it, a new "Always allow" is saved only by the owner's own click in the dashboard, and a sender heard only through `*`, an app's post, a message not proven live, an MCP event wake and every Slack turn under the `--approval yolo` launch grant stay untrusted (narrows, for this one case, the "a grant reaching a non-owner is a defect" line of the `yolo-and-trust-stay-unbound` invariant).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-18

## Decision

The maintainer's text, unchanged:

> Maintainer decision, 2026-12-18 (Joe Guo, @iamwhatever), for a Bot connected to Slack through a channel server.
>
> A Slack message that the Bot's own server proved live, posted by a person whose id is written in the Bot's allow_senders, starts a turn whose tool calls follow the chat's approval settings as a message typed in the dashboard does: the chat's Trust, a live YOLO grant, and the always-allow patterns the owner already saved.
>
> Why: the allowed list is my own word on who may use the Bot. When I set Trust, the people I allowed can use it as I do.
>
> What stays as recorded: deny-rule override cards, confirm-only MCP asks and Approve-for-me are not answered on such a turn (2026-12-08, 2026-12-12, 2026-12-13), and a new "Always allow" is saved only by the owner's own click in the dashboard. A sender heard only through "*", an app's post, a message not proven live, and an MCP event wake stay untrusted. While the YOLO grant armed by the gateway's `--approval yolo` launch flag stands, every Slack turn stays untrusted. A Bot that has no mode set opens its chat in Trust, as its Settings page shows; that Trust counts for such a turn too.
>
> This narrows the "a grant reaching a non-owner is a defect" line of the yolo-and-trust-stay-unbound invariant for this one case, and departs from draft RFC #53085, open question 1.

## Why

- The maintainer's reason, from the text above: "the allowed list is my own word on who may use the Bot. When I set Trust, the people I allowed can use it as I do."
- No entry is replaced, so this entry has no `Supersedes:` line. The line it narrows is written in `AGENTS.md` and in the `yolo-and-trust-stay-unbound` rule of `AUTOSDE.yaml`, not in an entry; the 2026-12-08, 2026-12-12 and 2026-12-13 entries that rule names stay as they are.
- Draft RFC #53085, open question 1, recommends that owner authority stays withheld from every channel message in phase 1; the maintainer ruled otherwise for this one case.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/55047#issuecomment-7848904926 -- the maintainer's decision, posted on the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/pull/55047 -- the pull request that makes the change. It was open when this entry was written; until it merges, such a turn stays untrusted.
- https://github.com/kirodotdev/KiroCrew/pull/55137 -- part 1, merged as commit e4f42eeb658f: a channel server message is delivered while the chat is on Trust or YOLO, and its turn stays untrusted.
- https://github.com/kirodotdev/KiroCrew/issues/55020 -- the issue both pull requests answer.
- https://github.com/kirodotdev/KiroCrew/pull/53085 -- the draft RFC this departs from, open question 1.
- `docs/decisions/2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md`, `docs/decisions/2026-12-12-yolo-also-answers-the-held-override-rules.md` and `docs/decisions/2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md`: the entries the `yolo-and-trust-stay-unbound` rule names, unchanged by this one.
