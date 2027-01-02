# MCP servers from a restored backup arrive switched off, and the restore names them

Summary: MCP servers from a restored backup arrive switched off, as servers added on the page do. The restore names them, and servers that are already there unchanged stay as they are.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-23

## Decision

MCP servers from a restored backup arrive switched off, as servers added on the page do; the restore names them, and servers that are already there unchanged stay as they are.

## Why

- The question asked: "Should MCP servers from a restored backup arrive switched off, as servers added on the page do?" The maintainer's answer: yes, and say which ones; the ones that are the same as those already there stay as they are.
- A second question, on 2026-12-24: "After a restore, should every MCP server whose settings equal the ones here keep its switch?" It was asked because a restore can also replace a file that such a server runs. The maintainer's answer: all of them keep their switch, and the restore result points out that risk.

How it reads where the answer is silent; this part describes how it is built and is not the maintainer's ruling:

- "Unchanged" means that every setting of the server is equal. Its on or off state is then this install's, not the backup's.
- The restore names each such server that is on, and says that a file it runs may be the backup's now. The files are not compared.
- It holds for every restore that installs the backup's server list: a Replace, and a command line merge into an install that has none.
- An entry that only sets a timeout starts nothing and is left as it is.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/58318#issuecomment-8024815130 -- the question and the maintainer's answer, posted by an agent.
- https://github.com/kirodotdev/KiroCrew/pull/58375#issuecomment-8059570005 -- the second question and the maintainer's answer, posted by an agent.
- https://github.com/kirodotdev/KiroCrew/issues/58318 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/58166 -- the change that first switched them off and named them.
