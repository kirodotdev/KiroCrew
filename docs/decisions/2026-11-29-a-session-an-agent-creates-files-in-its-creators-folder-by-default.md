# A session an agent creates is filed in its creator's folder by default

Summary: A session `session_create` or `work_dispatch` opens without `folder` is filed in its creator's folder; on those two tools `./<name>` is below that folder and `/` is the top level; conductor mode, Bot, code channel and app callers keep their own filing; an inherited folder sets no project, a named one still does.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision
When `session_create` or `work_dispatch` is called without `folder` by a session that is filed in a folder, the new session is filed in that same folder; on these two tools `folder="./<name>"` resolves below the caller's folder and `folder="/"` keeps the top level, and conductor mode, Bot, code channel and app callers keep their own filing; a folder the new session inherits this way files it but does not set its project, while a folder the caller names still supplies its project.

## Why
A conductor filed in a project folder scattered its workers across the top of the sidebar, and every create needed a separate move to keep them with the project. A fork already lands beside its source, and the old placement stays one argument away.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/43209#issuecomment-7264348113
- https://github.com/kirodotdev/KiroCrew/issues/43209
- https://github.com/kirodotdev/KiroCrew/pull/43269
