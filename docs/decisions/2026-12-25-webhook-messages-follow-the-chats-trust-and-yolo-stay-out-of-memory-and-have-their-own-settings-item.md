# Webhook messages follow the chat's Trust and YOLO, stay out of memory, and webhooks have their own Settings item

Summary: A program's webhook message to a chat or a Bot starts a turn that follows the chat's Trust and YOLO with no card of its own, nothing from that turn is written to memory, and webhooks are their own Settings item, no longer a feature preview.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-25

## Decision

A message a program sends to a chat or a Bot over a webhook starts a turn that follows the Trust and YOLO that chat already has, nothing from that turn is written to memory, and webhooks are a Settings item of their own instead of a feature preview.

## Why

The maintainer's words, unchanged:

> 外部消息触发的时候，沿用聊天已有的 Trust 和 Yolo

> 外部事件不写入记忆

> webhook 简化以后单独列在 setting 里面 从 preview feature 里面拿出来

In English: when an outside message triggers a turn, it keeps using the Trust and YOLO the chat already has; external events are not written to memory; once simplified, webhooks are listed on their own in Settings and taken out of the preview features.

How it reads where the words are silent; this part describes the change that builds it and is not the maintainer's ruling:

- "Follow" means the table of `2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`: what that entry still asks for under Trust or YOLO is asked for in this turn too, and a chat on Normal asks as usual. No new card, cap or condition is added, as `2026-12-22-only-the-owner-adds-an-approval-card.md` requires.
- The message itself approves nothing and changes no permission. While the Shared Crew preview is on, a background turn does not take the chat's Trust or YOLO, and this turn is one.
- A connection an app made is outside the words, which are about the chats the person's own connections wake. Its turn does not take the chat's Trust or YOLO, and it stops delivering while the app is off or lost the permission. A connection the chat's own agent made, in a turn that followed the chat's mode, sends to that chat alone and follows its mode.
- A new chat a message opens is the person's chat: it starts in the mode every new chat starts in and follows its own Trust and YOLO from then on.
- What waits in a chat's queue is dropped once its connection is removed, paused or expired, or webhooks are switched off, so a leaked token's messages do not run under the chat's Trust after the person cut it off.
- "Not written to memory" covers the message, the tool results and the answer of its turn, and the sub-agents it starts. The transcript keeps them. The person can ask for something to be remembered in a message of their own.
- The words cover a webhook that sends into a chat, a Bot or a new chat. The older one-shot run (`POST /api/hooks/agent`) is unchanged: `2026-11-24-a-webhook-call-that-reuses-a-session-key-starts-a-fresh-conversation.md` stands.
- The item is Settings > Webhooks, shown to everyone with no switch in Feature Previews.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/59190#issuecomment-8060906537 -- the maintainer's decision, posted by an AI agent from the maintainer's account on the maintainer's instruction; the maintainer did not type it. It states the three points above and nothing under "where the words are silent".
- `src/kiro_crew/docs/inbound-webhooks.md` -- what the user is told.
