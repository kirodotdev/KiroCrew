# An agent's allow rule for kiro-cli's AWS tool, and its AWS grant settings, no longer block it on KAS

Summary: On KAS an agent's `allow` rule for kiro-cli's AWS tool (`use_aws`, `useAws`, `aws`) is left out alone and named in the session-start notice, and the rest of its `permissions` block applies as in the same agent without it; a Bot's worker carries `use_aws.allowedServices` and `use_aws.autoAllowReadonly` as written, and a moved Bot counts `allowedServices` as a grant; a `deny`/`ask` naming that tool and `use_aws.deniedServices` stay refused by name (supersedes, in part, the 2026-11-02, 2026-11-06, 2026-11-13 and 2026-11-26 entries).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01
Supersedes: 2026-11-02-a-crewmates-worker-carries-its-template-policy.md (in part: "every other `toolsSettings` key, in any form, is refused with its name", for `use_aws.allowedServices` and `use_aws.autoAllowReadonly` only); 2026-11-06-a-bots-worker-carries-its-templates-subagent-allowlist.md (in part: "every other key outside the allowlist are still refused with their names", for the same two keys only); 2026-11-13-a-bots-worker-carries-the-agents-tool-grants.md (in part: "including the refusal of every other `toolsSettings` key", for the same two keys only); 2026-11-26-add-abilities-folds-two-spellings-of-a-tool-and-carries-unread-subagent-keys.md (in part: "Every other part of the three entries stands", for the same two keys only)

## Decision

On KAS, an `allow` rule in an agent's `permissions` block whose capability is kiro-cli's AWS tool (`use_aws`, `useAws` or `aws`) is left out on its own, and the rest of the block applies exactly as it would in the same agent without that rule; the session-start notice names the rule and says "An allow rule for kiro-cli's AWS tool, which this backend does not have (AWS calls run as aws commands in the shell, under its approval rules), or one whose exclude list has more than 64 patterns, is not sent, so what it allows asks for approval." A Bot's worker carries `toolsSettings.use_aws.allowedServices` and `toolsSettings.use_aws.autoAllowReadonly` as written, so Add abilities accepts such an agent, and a Bot moved on upgrade counts `use_aws.allowedServices` as a grant, as it already counts `autoAllowReadonly`; so does the Kiro CLI helper check, which refuses a helper whose own spec sets it for a tool its Bot holds, as it already refuses one that sets `autoAllowReadonly`. A `deny` or `ask` rule naming that tool and `use_aws.deniedServices` are still refused by name, and any other capability KAS does not know still refuses the whole block.

## Why

- KAS has no AWS tool: an AWS call there is an `aws` shell command under the shell's own approval rules. The allow rule grants nothing on KAS, and no engine on a Bot's worker reads the two settings (kiro-cli does, but a worker's policy runs on KAS only), so leaving the rule out and carrying the settings as written allows no AWS call.
- Refusing the whole block for one such allow also withheld every other rule in it, the deny and ask rules included, so the session ran without limits its author wrote, and the block's other allows prompted although an identical agent without the AWS rule gets them. After this decision the two agents behave the same: the governance ceiling and the agent's own deny and ask rules still decide what its other allows grant.
- An ordinary KAS session of the agent already ignores the two settings, so a Bot's worker that carries them as written behaves exactly as that session does, as `subagent.autoAllow` and `subagent.defaultAgent` are carried.
- `use_aws.allowedServices` only lists services kiro-cli runs without asking, so it is a grant; holding every call of a moved Bot for it treated a grant as a limit. An entry that also sets `deniedServices` still limits and is still held.
- Options not chosen: only the ordinary-session half (a Bot's Add abilities would still refuse the agent, which is the reported problem); a docs note telling owners to hand-edit a copy of the agent (every such agent stays unusable on a Bot).

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43731#issuecomment-7301930816 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/43731 -- Add abilities refuses an agent with a use_aws allow rule or use_aws grant settings.
