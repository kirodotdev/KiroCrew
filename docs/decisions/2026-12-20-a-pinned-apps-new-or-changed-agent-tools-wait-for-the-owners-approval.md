# A pinned app's new or changed agent tools wait for the owner's approval

Summary: An app that moved to its own repository lists with no approval only the agent tools equal to the block its pin row froze; its changed and new tools, and every tool of a folder or fork install, wait for the owner's per-tool approval on the app's page.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

An app that moved from Kiro Crew to its own repository lists, with no approval, only
the agent tools exactly equal to the block its adoption pin row froze; every other tool
it declares, changed or new, and every tool of a copy installed from a folder or a fork,
is listed only once the owner approves it on the app's page, through the same per-tool
approval a third-party app's tools use.

## Why

- The goal: "这些都要API access这样普通session对话就能用devFleet去做实机验证" (all of
  this needs API access, so that an ordinary chat session can use Dev Fleet to do
  real-machine verification).
- The frozen block can never move: the release tool re-derives it from the copy the
  deletion removed. Before this, every tool Dev Fleet changed or added after its copy was
  deleted listed on no host, and no core release could fix that.
- The frozen block is the one Kiro Crew reviewed and shipped, so it keeps listing with no
  approval. Anything else is the app author's text, which every agent reads as an
  instruction, so it needs the owner's yes, re-asked on every change.
- The frozen block and the release tool stay as they are, so an app release that changes
  its tools needs no Kiro Crew release.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57079#issuecomment-7947144707 -- the
  maintainer's decision, restated for the record on the pull request that adds this entry. An
  AI agent posted it from the maintainer's account on the maintainer's instruction; the
  maintainer did not type it.
