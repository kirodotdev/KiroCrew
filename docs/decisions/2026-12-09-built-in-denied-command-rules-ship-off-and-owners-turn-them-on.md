# Built-in denied-command rules ship off, and owners turn on the ones they want

Summary: Every built-in denied-command rule (edition rules included) ships off in every edition; with no opt-in only the always-on floors with no toggle, governance pins and the owner's own rules are enforced; an owner turns a rule on in Settings > Security or through `enabled_ids` in `denied_commands.json`, and `disabled_ids` or `disable_all` still keep a rule off.
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-09

## Decision
Every built-in denied-command rule, edition-contributed rules included, ships off in every edition; with no opt-in only the always-on floors that have no toggle, governance-pinned rules and the owner's own rules are enforced, and an owner turns a built-in rule on in Settings > Security or by adding its id to `enabled_ids` in `denied_commands.json`, while an existing `disabled_ids` entry or `disable_all` still keeps a rule off.

## Why
Owners who run their agent on their own machine and accounts hit refusals for ordinary work and had to find and switch rules off one by one. The ruling accepts the cost: a prompt-injected agent can run commands those rules used to refuse (cloud deletes, file uploads, `rm -rf`) unless the owner turns them on. That includes the self-protection rows that guard the gateway and the sandbox themselves and have a toggle (`credential-exfil-kirocrew-token`, `self-protection-kill`, `self-protection-dev-mode-out-of-root-confirm`, `sandbox-escape-ssh-self`, `sandbox-escape-git-tar-self`): with them off, an agent can mint a dashboard token, stop the gateway, or reach this machine's own sshd unless the owner turns them on or a governance pin keeps them. The same ruling says new sessions must not turn built-in rules back on by default, or add implicit limits to Trust or YOLO, without a new maintainer decision entry that supersedes this one.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7576674293 (this ruling)
- https://github.com/kirodotdev/KiroCrew/issues/50546 (the proposal)
- https://github.com/kirodotdev/KiroCrew/issues/49727 (the Trust and YOLO decision the ruling also covers)
