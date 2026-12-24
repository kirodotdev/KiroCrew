# MCP servers from a restored backup arrive switched off, and the restore names them

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-23

## Decision

MCP servers from a restored backup arrive switched off, as servers added on the page do; the restore names them, and servers that are already there unchanged stay as they are.

## Why

- The question asked: "Should MCP servers from a restored backup arrive switched off, as servers added on the page do?" The maintainer's answer: yes, and say which ones; the ones that are the same as those already there stay as they are.

How it reads where the answer is silent; this part describes the change that builds it and is not the maintainer's ruling:

- "Unchanged" means that every setting of the server is equal. Its on or off state is then this install's, not the backup's.
- It holds for every restore that installs the backup's server list: a Replace, and a merge into an install that has none.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/58318#issuecomment-8024815130 -- the question and the maintainer's answer, posted by an agent.
- https://github.com/kirodotdev/KiroCrew/issues/58318 -- the issue.
