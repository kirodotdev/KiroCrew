# An app's turn in its own chat, and a webhook turn under the Shared Crew preview, follow Trust and YOLO

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28
Supersedes: 2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md (in part: its "Unchanged" list names a turn an app opened)
Supersedes: 2026-12-25-webhook-messages-follow-the-chats-trust-and-yolo-stay-out-of-memory-and-have-their-own-settings-item.md (in part: what a webhook turn takes while the Shared Crew preview is on)

## Decision

A turn that an app opens in the app's own chat follows the Trust and YOLO of that chat, and so does a webhook turn while the Shared Crew preview is on; both work this way today, this stays, no approval card is added, and the documents that said otherwise are corrected.

What works this way today, which the owner was not asked about in detail:

- An ordinary tool call of such a turn runs with no card while the chat is on Trust, or while YOLO is on for the whole gateway. On Normal it asks, unless a saved always-allow pattern covers it.
- A command that a deny rule blocks is refused there with no override card, whatever the mode. A held Bot limit and a confirm-only ask still wait for a person. Under Trust a dangerous cloud command asks every time, because a yes for the session does not count on such a turn; in an app's chat where no person has ever typed it runs and is written to the audit log.
- YOLO for the whole gateway means the one turned on in Settings; the `--approval yolo` launch grant leaves out a chat linked to a channel, as before. YOLO turned on for one chat alone does not reach a webhook turn under the preview.
- A turn that an app opens through a Crew API grant, a turn of a webhook connection that an app made, and a turn that a Dashboard card's reply or an untrusted channel sender opened take neither, as before.

## Why

- The product and its documents disagreed. A test before 0.18.0 showed the command running with no card, and the documents said that a card would show.
- The owner of the machine is the one who turns on Trust or YOLO. The owner chose to keep the behaviour and to correct the text.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/61813#issuecomment-8173359308 -- the decision. The owner made it in a chat with an agent. The agent posted this record in English from the owner's account and labelled it as an agent's; the owner did not write the comment.
- https://github.com/kirodotdev/KiroCrew/issues/61813 -- the report that the documents were wrong.
- `src/kiro_crew/dashboard/grant_answers.py` -- `turn_grant` answers the ordinary calls, `takes_answers` keeps the rest for a person.
