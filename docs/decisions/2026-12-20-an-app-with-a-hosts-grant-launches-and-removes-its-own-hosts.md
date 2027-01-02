# An app with an owner-approved hosts grant launches and removes its own remote hosts

Summary: An enabled app with an owner-approved `permissions.hosts` grant lists, launches and removes remote hosts through core's cloud launcher for an agent tool call, only hosts it launched, inside the owner's `app_hosts` limits (hosts at once, a lifetime after which the gateway removes the host, a size allowlist), each call in the Security Event Log; the agent's own shell stays refused.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision
An enabled app that holds an owner-approved `permissions.hosts` grant may list, launch and
remove remote hosts through core's cloud launcher on behalf of an agent tool call, only
hosts it launched and inside limits core enforces (hosts at once, a lifetime after which
the host is removed, a size allowlist), with every call in the Security Event Log.

## Why
Dev Fleet's agent tools must let an ordinary chat session add a host from an AWS profile
so that the chat can do real-machine verification
by itself. In the maintainer's words: "这些都要API access这样普通session对话就能用devFleet去做实机验证"
(these all need API access, so that an ordinary chat can use Dev Fleet for real-machine
verification). The launcher's routes
stay the owner's, and the agent's own shell stays refused: the agent reaches hosts only
through the app's tool, the grant and the limits.

## Evidence
- https://github.com/kirodotdev/KiroCrew/pull/57096#issuecomment-7948695443 -- the
  maintainer's decision, stated on the pull request that adds this entry. An AI agent
  posted it from the maintainer's account on the maintainer's instruction; the
  maintainer did not type it.

Implementation:
`apps/hosts_sdk.py`, `apps/hosts_grant.py`, `dashboard/cloud_launch_start.py`,
`dashboard/cloud_app_hosts_sweep.py`, `config/sections_app_hosts.py`.
