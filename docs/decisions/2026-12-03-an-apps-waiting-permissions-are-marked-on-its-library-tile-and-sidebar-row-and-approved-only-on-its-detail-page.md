# An app's waiting permissions are marked on its Library tile and sidebar row and approved only on its detail page

Summary: An enabled app whose detail page asks for approval wears a quiet "Permissions waiting for approval" mark on its Library tile and sidebar row, read with that page's banner test; it is not a count, stays out of the tab title and approves nothing, and nothing outside the detail page offers Approve or Review all.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

An enabled app whose detail page asks the owner to approve permissions wears a
quiet "Permissions waiting for approval" mark on its Library tile and its sidebar
row, read with the same test as that page's banner; the mark is not a count,
stays out of the tab title and approves nothing, and approving, or leaving the
request unapproved, stays on the detail page; the later signals (a bell note when
an update leaves permissions waiting, a list on Apps > Updates whose rows open
each detail page, a field on the app list) are separate changes, and nothing
outside the detail page offers Approve or Review all.

## Why

- The request names the gap as discovery and calls the detail page's banner clear
  once found, so the marks only point at it.
- The detail page shows each waiting entry with what it lets the app do, and its
  approval names exactly the entries shown; an Approve outside it would grant what
  the owner did not see.
- Ignoring the request is a choice the banner offers, so the mark mirrors the
  banner, is not a count and stays out of the tab title.
- A disabled app needs nothing until it is turned on, as with the Discover badge
  (2026-11-10-the-discover-badge-counts-only-enabled-apps.md).

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46789#issuecomment-7394328156 --
  the maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/46789 -- the issue.
