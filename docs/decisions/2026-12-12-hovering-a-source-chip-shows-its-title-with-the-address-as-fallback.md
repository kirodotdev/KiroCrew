# Hovering a source chip shows its title, with the address as the fallback

Summary: Hovering or focusing a message's source chip shows `<label>: <title>` once the item's title is read from its provider, the first time the bubble opens; while it loads, on an empty answer and on a failed read the link's address shows instead.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-12

## Decision

Hovering or focusing a message's source chip (a pull request, merge request,
change or issue link) shows `<label>: <title>` once the item's title is known,
read from its provider the first time the bubble opens; while it loads, on an
empty answer and on a failed read the link's address shows instead.

## Why

- The chip already names the item, so the address in the hover added nothing;
  the title is what a reader wants before opening the link.
- Reading the title when the bubble opens, never on render, keeps a long
  transcript free of provider reads nobody asked for.
- No title-only provider hook: no provider in this repository needs one,
  because a registered provider's full read already carries the title.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/49995#issuecomment-7656732679 --
  the maintainer's acceptance of the design.
- https://github.com/kirodotdev/KiroCrew/issues/49562 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/49773 -- the first build.
- https://github.com/kirodotdev/KiroCrew/issues/49562#issuecomment-7745978061 --
  the decision to finish it in a new pull request.
