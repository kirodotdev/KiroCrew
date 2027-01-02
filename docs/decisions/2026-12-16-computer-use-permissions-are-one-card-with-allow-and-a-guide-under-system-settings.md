# Computer Use permissions are one card with Allow on each row and a guide under System Settings

Summary: One card lists Accessibility and Screen Recording with an Allow on each row, a prompt appears only after that click, and a small guide sits under System Settings' list with a tile of the app to drag, closing itself once the grant is given or when System Settings closes.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-16

## Decision

One card lists Accessibility and Screen Recording with an Allow on each row, a prompt appears only after that click, and a small guide sits under System Settings' list with a tile of the app to drag, closing itself once the grant is given or when System Settings closes.

## Why

- The maintainer's direction: a permission guide in this shape, with the app tile the person drags into the list.
- We still never click, type or toggle anything in System Settings for the person.

## Evidence

- [#54695 (comment)](https://github.com/kirodotdev/KiroCrew/pull/54695#issuecomment-7798379027) -- the maintainer's decisions.
- [rfc-computer-use-ask-app.md](../request-for-change/rfc-computer-use-ask-app.md) -- the design built on them.
