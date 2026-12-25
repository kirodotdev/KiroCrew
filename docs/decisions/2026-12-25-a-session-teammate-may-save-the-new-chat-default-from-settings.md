# In a session, a Shared Crew teammate may save the new-chat default from Settings, as the owner can

Decided by: Bolin Chen (maintainer, @bolichen97), to be confirmed by him in person on the pull request that adds this entry
Date: 2026-12-25

## Decision

In a session, an admitted Shared Crew teammate who opens Settings' Default Approval Mode row from that session ("Change default mode" in the chat's approval menu) may save the new-chat default (`dashboard.default_approval_mode`), as the owner can; the gateway takes the save only while their access stands and the named chat is a session, the save is audited under their own name, and outside a session, or from a Bot's, app, scheduled or Slack chat, no such save is offered.

## Why

- The maintainer's ruling, on #56814: "Teammates get the same permission settings as the owner in sessions, including Approve for me." The new-chat default is one of those settings.
- The maintainer's request on #56894: "in a session, a teammate's "Set all chats" press also sets the owner's new-chat default (dashboard.default_approval_mode), as for the owner." Settings' row is where that press now lives (2026-12-22-the-chat-approval-menu-sets-this-chat-and-the-new-chat-default-lives-in-settings.md).
- A review of #57083 found that the save from Settings on its own rested only on an agent-relayed ruling, so it is recorded here for the maintainer to confirm.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56814#issuecomment-7932962214 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/pull/56894#issuecomment-7941171157 -- the maintainer's request on "Set all chats".
- https://github.com/kirodotdev/KiroCrew/pull/57083#issuecomment-8070819482 -- the review note that asks for this record.
- The maintainer's confirmation on the pull request that adds this entry.
