# An approval card whose limit passed while the computer slept stays open and can still be answered

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28

## Decision

The time a computer sleeps does not use up the limit of an approval card: a card whose limit passed during the sleep is still open after it, and a person can still answer it.

## Why

- A person who closes the laptop comes back to a card that can still be answered. The call runs only on that person's yes.
- The dashboard's cards and the Webex and Teams cards already work this way on Linux and macOS, because the timer that ends the wait stops during a sleep there.
- Windows counts the sleep, so a card can end when the computer wakes. Slack, Telegram and Discord cards that stay open after their turn went on count it on every system. Making every place the same touches each of those waits and needs a test on Windows, so it is a change of its own and stays open on the issue.

What this does not change: YOLO's own timer and a kept yes that is older than an hour still count the sleep, so neither lives longer than its real time.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/61694#issuecomment-8173358947 -- the decision, and what each system does now. The owner made it in a chat with an agent. The agent posted this record in English from the owner's account and labelled it as an agent's; the owner did not write the comment.
- https://github.com/kirodotdev/KiroCrew/issues/61694 -- the question it answers.
- https://github.com/kirodotdev/KiroCrew/issues/59803 -- the Windows side.
