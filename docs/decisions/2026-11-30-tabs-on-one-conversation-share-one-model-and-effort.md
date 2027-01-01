# Tabs on one conversation share one model and reasoning effort

Summary: Tabs on one conversation share its model, reasoning effort and routing choice, so a pick through one tab is what every tab shows, runs and saves, and a tab created onto a live conversation keeps its model and effort.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

Tabs that share one conversation share its model and reasoning effort (with the
routing choice that goes with the model), so a pick through one tab is what
every tab shows, runs and saves, and a tab created onto a live conversation
keeps that conversation's model and effort.

## Why

- Every tab on a conversation drives one session, so a model held per tab is
  only a label: a tab that missed a pick showed a model the session no longer
  ran, a cold start through it started on that older model, and its next save
  wrote the older model or effort back to the saved settings a reopen reads.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/7497#issuecomment-7265765584 --
  the maintainer's decision and the rules of the change.
- https://github.com/kirodotdev/KiroCrew/issues/7497 -- the issue.
