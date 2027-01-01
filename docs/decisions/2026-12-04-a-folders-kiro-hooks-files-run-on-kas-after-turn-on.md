# A folder's .kiro/hooks files run on KAS after Turn on, shown in the folder hooks row

Summary: On KAS, a folder's own `.kiro/hooks/*.json` files run under a project agent file's trust (the owner's Turn on, bound to a fingerprint, or kiro-cli's trust); the "do not run in this session" notice is no longer written and the folder hooks row lists the files; a turned-on folder with an unreadable file refuses its tool calls and its row names the file and the reason, unblocking once the file reads again (supersedes in part the 2026-11-22 entry).
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-04
Supersedes: 2026-11-22-the-project-hook-files-notice-is-dismissed-per-folder.md

## Decision

This supersedes in part the 2026-11-22 ruling on #37944.

- On KAS, a folder's own `.kiro/hooks/*.json` files run under the same trust as a project agent file's hooks (#33578, decision C): the owner's **Turn on** in Kiro Crew, bound to a fingerprint of the hooks, or kiro-cli's trust of the folder.
- On KAS the "hook files in .kiro/hooks that do not run in this session" notice is no longer written. The folder hooks row (Turn on / Turn off, Show commands) lists the hook files too, in its existing states, with `agent file` dropped and the verb agreeing with the subject (`gives` for one source, `give` for two). Rows already in a chat's history keep their Dismiss link.
- When a turned-on folder has a hook file Kiro Crew cannot read, its tool calls are refused with `the project's {path} could not be read: {reason}`, and the row reads `Kiro Crew can't read {path}: {reason}. Tool calls here are blocked until it can. kiro-cli is not affected.` `{path}` is the first file that did not read, relative to the folder; `{reason}` is the operating system's short reason (for example `Permission denied`), and the `: {reason}` part is left out when there is none.
- Turn off stays as a control, but the row does not point to it: it names the cause, and the folder unblocks by itself once the file reads again.
- Known limit, as in decision C: an agent that can write kiro-cli's trust record can turn a folder's hooks on without a click. `mcp.protect_kiro_permission_rules` keeps the agent's file-edit tools from writing that record.

## Why

- The 2026-11-22 notice says the files do not run in this session; that sentence is no longer true on KAS.
- Running them under kiro-cli's trust matches kiro-cli, which runs them in a trusted folder.

## Evidence

- The decision: https://github.com/kirodotdev/KiroCrew/issues/26568#issuecomment-7404940479
- The blocked row's wording, changed after that review: https://github.com/kirodotdev/KiroCrew/issues/26568#issuecomment-7407580488
- The change: https://github.com/kirodotdev/KiroCrew/pull/46918
