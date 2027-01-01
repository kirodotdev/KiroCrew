# Tabs on one conversation share one agent binding

Summary: Tabs on one conversation share its agent, namespace, conductor stamp, workspace and memory store, so a change through one tab is what every tab shows, uses and saves, and a create or first send onto a live conversation keeps its agent.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

Tabs that share one conversation share its agent binding (agent, namespace,
conductor stamp, workspace and memory store), so a change through one tab is
what every tab shows, uses and saves, and creating a tab or a first send onto a
live conversation keeps that conversation's agent.

## Why

- With one copy of the binding per tab, a tab left stale by an agent switch in
  another tab kept its old workspace, namespace and conductor stamp, and its
  saves wrote them back to the conversation's saved settings, which every
  reopen reads. Only a binding the tabs share as one unit stops a stale tab
  from overwriting the newer values.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/7497#issuecomment-7251708167 --
  the maintainer's decision and the rules of the change.
- https://github.com/kirodotdev/KiroCrew/issues/7497 -- the issue.
