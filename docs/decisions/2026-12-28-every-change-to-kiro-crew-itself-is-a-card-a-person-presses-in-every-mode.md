# Every change to Kiro Crew itself is a card a person presses, in every mode

Summary: Every change the agent makes to Kiro Crew itself through a change card (the catalog's kinds, and the app, skill, plugin-import and restart kinds) applies only on a person's press, in every approval mode; only a turn a person asked for raises one, a Bot's thread keeps its own-work and gateway-servers-only capabilities cards, other automation is refused, and the agent's ordinary tools (cron, skill files, memory) keep the 2026-12-21 table; a restart card writes and restarts on one press without waiting or a dialog, lists the work it cuts, keeps every chat's mode, and gives each asking chat one turn with its note after the restart; the same for a chat, a conductor and a Bot (supersedes the 2026-11-24 restart warning entry in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28
Supersedes: 2026-11-24-the-restart-warning-names-the-work-it-would-cut.md (in part: pressing a restart card shows no "Work is still running" dialog; the card itself lists the running work the restart cuts)

## Decision

When the agent changes Kiro Crew itself through a change card (every kind of the change-card catalog, and the app, skill, plugin-import and restart kinds this adds), only a person's press applies it, in every approval mode: Trust, YOLO and Approve for me never press a card. Such a card is raised on a turn a person asked for: a dashboard chat turn of the owner or a Shared Crew teammate, a channel turn whose sender is the owner, or the turn that continues one of those. A Bot's thread keeps what it may raise today from a turn the user did not send (its own-work cards, and a capabilities card that only adds servers the gateway already runs), each still waiting for the press. Every other automated turn is refused: a cron run, a workflow step, a loop, nudge or job wake, a sub-agent, a conductor's worker, a webhook or MCP event, an app, and a channel sender who is not the owner. The agent's ordinary tools are not change cards and keep the 2026-12-21 table: its own schedules through the cron tools, writing a skill file directly, memory and a Bot's `update_self`. A change that needs a restart makes the card a restart card: one press writes the change and restarts at once, waiting for no other chat, with every chat's mode kept; after the restart each asking chat gets one turn with the note its agent wrote when it raised the card. The same mechanism serves a plain chat, a conductor and a Bot. This holds from the pull request that builds it (tracked in #61005); until then the current behaviour stands.

## Why

- The owner's words: "所有对 kirocrew 本身的改动在任何模式下都得弹卡 因为这是用户明确要求的用户应该确认，automation 和无人值守不应该改变 kirocrew 本身" (every change to Kiro Crew itself shows a card in every mode, because the user explicitly asked for it and should confirm; automation and unattended runs must not change Kiro Crew itself).
- On the restart: "重启应该弹卡片让用户自己点击重启 点击了就不用等其他 session 了 他们应该会自动 resume 吧 ... 重启后激活 session 要自动 pick up 之后的任务" (a restart shows a card the user clicks; after the click it need not wait for other sessions, which resume by themselves; after the restart the session picks up the rest of its task by itself).
- On one mechanism: "session，conductor,bots 应该用同一套机制" (sessions, conductors and Bots use one mechanism).
- The card is the person's request made concrete, so it adds no card the owner did not ask for under the 2026-12-22 entry; a turn that only continues after a press follows the chat's Trust and YOLO like any other turn of that chat.

## Evidence

- The owner's ruling, restated on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/61009#issuecomment-8137384658
- The design: `docs/request-for-change/rfc-agent-self-change.md`.
- `docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md` -- the rule this entry is written under.
