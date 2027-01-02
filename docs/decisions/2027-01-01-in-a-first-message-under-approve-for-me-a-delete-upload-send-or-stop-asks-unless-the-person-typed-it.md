# In a first message under Approve for me, a delete, upload, send or stop shows its card unless the person typed it

Summary: On Approve for me, a command that a chat's first message leads to and that deletes, uploads, sends or stops something shows its card, unless the person typed that command in the message; "delete X" in words alone shows a card too, and every other command, also a script whatever it does, follows Kiro Agent's check as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2027-01-01

## Decision

On Approve for me, a command that a chat's first message leads to shows a card when it deletes, uploads, sends or stops something and the person did not type it in that message. A request in words alone ("delete the folder old") shows one too. No other kind of command gets a card from this decision.

So a push, a pull request, a reply on an issue, a publish, an upload and an undo that the message asks for in words show a card. An undo (`git restore`, `git reset --hard`) counts as a delete, because it throws away content that is not committed.

What a script or a build target does once it runs, and a command that is decoded while it runs, is not read: it follows the check. The owner was told so and accepted it as a known limit.

## Why

- #62990 lets Kiro Agent's check read the words of a first message. The check does not read the files and pages that the agent reads, so it cannot tell a delete that the person wants from one that is written in such a file.
- The owner had three ways to choose from: keep #62990 and add this rule, take #62990 back now and bring it back together with the rule, or only take it back. The owner was told that the rule is a new reason for a card, and that it was not yet measured how many more cards everyday use shows. The owner chose to keep #62990 and add the rule.
- Later the owner saw how often a card shows for each of these requests in words, with the rule and without it. The other two ways were to let an undo follow the check, or to let uploads and sends follow it. The owner kept the rule for all of them.
- This is the owner's word that [only the owner adds an approval card](2026-12-22-only-the-owner-adds-an-approval-card.md) asks for. That entry stays as it is.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63700#issuecomment-8289721761 -- what the owner was asked, and the three answers, translated. An agent posted this record from the owner's account and says so in it; the owner did not write the comment.
- https://github.com/kirodotdev/KiroCrew/issues/63652 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/62990 -- the change that let the check read a first message.
