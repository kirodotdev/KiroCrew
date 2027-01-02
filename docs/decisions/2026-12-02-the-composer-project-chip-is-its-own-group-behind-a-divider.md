# The composer's project chip is its own group behind a divider, so a Split View pane shows the branch too

Summary: In the main chat's and a Split View pane's composer, the project chip (the folder, and the branch with its copy button) sits in its own group behind a thin divider after the agent chip, and a pane's chip shows the branch with its copy button as the main chat's does.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-02

## Decision

In the main chat's composer and in a Split View pane's, the project chip (the
folder, and the branch with its copy button) sits in its own group behind a
thin divider after the agent chip, and a pane's chip shows the branch with its
copy button as the main chat's does.

## Why

- Issue #39249 asks a pane's composer to show the same chips as the main chat,
  and names the branch with its copy button.
- `max-two-buttons-per-row` caps one visual group at two buttons. Agent, folder
  and branch copy in one group made three, so a pane left the branch out.
  A separated region is the rule's own exemption, and the composer already sets
  the app session controls apart the same way.
- With the divider the agent group holds one button and the project chip two,
  in both composers. No control, order or click changes.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/39249#issuecomment-7344568109 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/39249 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/41126 -- the pane's project chip,
  merged without the branch for the two-button cap.
