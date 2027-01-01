# Ask Kiro Crew is its own Mac app, opened from a button in Computer Use settings

Summary: The macOS desktop agent is a separate Mac application named `Ask {{productName}}` (Ask Kiro Crew on the public build) that the person clicks to open, and Settings, Computer Use holds a button that opens it beside the Computer Use switch, not in its place.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-16

## Decision

The macOS desktop agent is a separate Mac application named `Ask {{productName}}` (Ask Kiro Crew on the public build) that the person clicks to open, and Settings, Computer Use holds a button that opens it beside the Computer Use switch, not in its place.

## Why

- The maintainer's direction: the desktop agent opens as its own Mac application when the person clicks it, under a name of our own and not the name of the product it was studied against, from a button in the Computer Use settings panel.
- The name matches the labels the desktop agent already ships with ("Screenshots from Ask {{productName}} requests").

## Evidence

- [#54695 (comment)](https://github.com/kirodotdev/KiroCrew/pull/54695#issuecomment-7798379027) -- the maintainer's decisions.
- [rfc-computer-use-ask-app.md](../request-for-change/rfc-computer-use-ask-app.md) -- the design built on them.
