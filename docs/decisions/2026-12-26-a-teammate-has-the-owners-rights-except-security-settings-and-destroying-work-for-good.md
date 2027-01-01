# A teammate has the owner's rights, except security settings and destroying the owner's work for good

Summary: On a Shared Crew a teammate has the owner's rights, except security settings (whole-Crew export and import and invites included) and destroying the owner's work for good; one table, `shared_crew/teammate_rules.py`, holds the list and applies with or without a roles file. "Always allow" on the card of a cloud command that cannot be undone is the owner's. Supersedes the 2026-11-01 roles entry and the 2026-12-22 teammate permission settings entry in part.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-26
Supersedes: 2026-11-01-shared-crews-give-each-person-one-role.md (in part: "with no file, every admitted person keeps the equal rights Shared Crew gives them today" no longer covers the two kinds of action below; roles themselves, and what each role gives, are unchanged); 2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md (in part: "Always allow" on the approval card of a cloud command that cannot be undone, which is the owner's; every other card and setting in that entry is unchanged)

## Decision

On a Shared Crew a teammate has the same rights as the owner, except for two kinds of action that stay the owner's: security settings, which include exporting or importing the whole Crew and inviting people, and destroying the owner's work for good; one table, `src/kiro_crew/shared_crew/teammate_rules.py`, holds that list, it applies whether or not a roles file exists, and a new feature follows it.

## Scope

- A new action is open to a teammate unless it is one of those two kinds. Then it gets one row in the table with its reason.
- On the approval card of a cloud command that cannot be undone, "Always allow" is the owner's, because it saves a security setting. A teammate answers that card once at a time.
- Nothing else about what a teammate's turn may do in a chat (YOLO, Trust, Approve for me, "Always allow" on every other card) is decided here. The rest of `2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md`, and `2026-12-22-only-the-owner-adds-an-approval-card.md`, stay as they are.
- `2026-12-06-in-a-shared-crew-only-the-crews-owner-signs-the-crew-in-to-kiro-or-out-of-it.md` stays, and is one of the security settings.

## Why

- Before the table, each route decided for itself, and they disagreed: a teammate was refused the Terminal and invites, but could download the whole Crew's configuration, change the owner's deny rules and delete the owner's sessions.
- A deleted session has no undo, and a downloaded configuration keeps its secrets after the owner removes the person.
- One list lets an owner read in one place what a teammate may not do.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/59956#issuecomment-8090236411 -- the maintainer's decision, restated on the pull request that adds this entry. An AI agent posted it from the maintainer's account with their permission; the maintainer did not type it.
- https://github.com/kirodotdev/KiroCrew/pull/59956#issuecomment-8098305593 -- the maintainer's decision on that one card, restated the same way.
- https://github.com/kirodotdev/KiroCrew/pull/59597#issuecomment-8080876712 -- the same decision, recorded the same way on the pull request that built the table.
- https://github.com/kirodotdev/KiroCrew/pull/59597 and https://github.com/kirodotdev/KiroCrew/pull/59886 -- the change.
