# A click on a bot on another crew opens that crew's window on the bot's own page

Summary: A click on a bot in the Bots page's other-crews section switches to that crew's window, then sends it a message naming the bot, which opens the bot's page there without a reload; no capability is read, so a crew on an older build opens its window as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

A click on a bot in the Bots page's other-crews section switches to that crew's window as its tab does, then sends the window one message naming the bot, which opens that bot's page there without a reload; no capability or version is read, so a crew on an older build, which ignores the message, opens its window as before.

## Why

- The window keeps what is open in it: a page change inside the window replaces nothing, where reloading it on the bot's page would throw that away.
- A crew on an older build has no listener for the message, so the old behaviour is kept without asking the crew what it supports; the crew deep link already relies on the same fact.
- The message carries only the bot's name, so the hub can open nothing on the crew but that bot's page.
- It completes the 2026-11-23 entry for the other-crews section, which left landing on the bot's own page to this follow-up; nothing in that entry changes.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/41490#issuecomment-7238512338 -- the maintainer's decision comment.
- https://github.com/kirodotdev/KiroCrew/issues/41490 -- the request this decision answers.
- https://github.com/kirodotdev/KiroCrew/issues/39808#issuecomment-7110600695 -- the decision that split it out.
