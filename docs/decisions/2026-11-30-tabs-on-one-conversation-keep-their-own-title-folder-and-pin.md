# Tabs on one conversation keep their own title, folder and pin

Summary: Tabs on one conversation keep their own title, folder and pin, like tags and colour, so a sidebar rename, move or pin changes its own tab only; a tag the agent sets with the `chat_tag` directive applies to every open tab, and a rename sent from a channel thread to every open tab running on that thread (only a mirrored chat's own tab while it is open).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

Tabs that share one conversation keep their own title, folder and pinned
state, like their tags and colour, so a rename, folder move, pin, tag edit or
colour change made in the sidebar applies to its own tab only; two paths reach
more than one tab: a tag the agent sets on its own chat with the `chat_tag`
directive applies to every open tab on that conversation, and a rename sent
from a channel thread renames every open tab running on that thread, or only
the chat's own tab while a dashboard chat sent to that thread has its tab open.

## Why

- Each tab is its own sidebar row with its own title, folder placement and
  pin, so sharing these would make a change to one row change another.
- A workflow run's title is what tells apart runs that share one conversation
  (`2026-11-25-a-workflow-result-tab-keeps-a-closed-chats-saved-title-and-folder-unless-the-run-names-them.md`).
- What the shared session runs with is shared instead: the project, the
  compaction threshold and the turn time limit, and the agent binding and the
  model and effort (`2026-11-29-tabs-on-one-conversation-share-one-agent-binding.md`,
  `2026-11-30-tabs-on-one-conversation-share-one-model-and-effort.md`).
- The conversation's saved settings hold one title, folder and pin, so they
  take the values of the tab that saved last; a reopen from History with no
  tab open, or a restart, restores those.
- For a template chat, the folder guidance the shared session runs with comes
  from the tab that started the session or was last moved, until the next new
  session.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/7497#issuecomment-7295242676 --
  the maintainer's decision and the per-field list.
- https://github.com/kirodotdev/KiroCrew/issues/7497 -- the issue.
