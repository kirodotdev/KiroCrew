# Monitor a pull request

Use a pull-request monitor when you want Kiro Crew to keep checking a GitHub,
GitLab, Azure DevOps, or Bitbucket Cloud pull request without spending a model
turn on every poll. Kiro Crew wakes the owning conversation when a new revision
needs action, and once when a pull request that is still pending finishes its
checks green outside draft or, on GitHub, hears from a person other than its
author.

## Before you start

A structured monitor supports GitHub pull requests, GitLab merge requests,
Azure DevOps Services pull requests, and Bitbucket Cloud pull requests for the
`review_ready` objective. Self-managed GitLab hosts must be present in the
operator's `dashboard.gitlab_hosts` allowlist; Azure DevOps Server and Bitbucket
Data Center are not supported. Start the monitor from a dashboard, Slack, or
Discord conversation.

Channel-bound GitHub and GitLab monitors retain the existing authenticated `gh`
and host-authorized `glab` behavior. They do not use the operator's protected
Azure or Bitbucket credentials: Bitbucket Cloud can monitor a public pull request
anonymously from a channel, while private Bitbucket pull requests and Azure DevOps
pull requests that need operator authentication must be started from a dashboard
conversation.

A monitored kind that an installed edition adds follows the same fail-closed rule
by default: started from a channel or chat, it probes without the owner's
credentials. The edition can opt that kind in to the GitHub and GitLab behavior,
and should only do so when its reads use the owner's own local sign-in on this
computer, the identity the owner's own command-line tools already use. A kind
that opts in must accept links on its own host only, as the GitHub and GitLab
kinds do, so a watch started from a chat cannot probe another host with the
owner's sign-in.

For a private Bitbucket Cloud pull request, put one of these in the operator's
`.env`:

| Credential | Sent as |
|---|---|
| `BITBUCKET_ACCESS_TOKEN`, a workspace or repository access token | `Authorization: Bearer` |
| `BITBUCKET_EMAIL` with `BITBUCKET_API_TOKEN`, a personal Atlassian API token | `Authorization: Basic` |

When both are set, the access token is used.

Use a finite legacy loop instead when the decision depends on generic comments,
advisory findings, another forge, a deployment, a ticket, or a custom objective.

## Start the monitor

1. Open the conversation that should own the watch.
2. Ask Kiro Crew to monitor the full pull-request URL until it is review-ready.
3. Let the turn end: the watch is set up by then. The agent can do other work the
   request still needs before that.
4. Confirm the active monitor in the dashboard.

The tool reply is an application request, not proof that the monitor started.
The owning session applies it by the end of the turn. At the start of a later
user turn or monitor wake, the agent can call `monitor_inspect` to read the
authoritative retained state.

Unless you choose different limits, the monitor uses:

| Limit | Default |
|---|---:|
| Probe interval | 5 minutes |
| Runtime | 4 hours |
| Completed agent turns | 0 (no limit) |
| Reported aggregate input and output tokens | 250,000 |
| Failed reads before an extra pull request is dropped | 3 |

A network outage or a provider rate limit does not end the monitor. Kiro Crew
retries, at most five minutes apart, until a read succeeds or the runtime is
spent. A watch on MCP events waits longer when its event server asks it to. A failure that a retry cannot fix (sign-in, permission, not found, setup)
stops the monitor at once.

The token cap applies only to usage reported by the model provider.
`token_usage_known` tells you whether every completed turn included usage. The
runtime limit is the hard fallback when usage is unknown; it always applies. The
completed-turn limit is a fallback only when it is a positive number -- pass 0
to mean the monitor is never retired on a count of wakes. Every other limit must
be positive. In the dashboard, a wake turn that ends before the model provider
sends its end of turn (an error such as a spent usage limit, or a cancel) counts
as one agent turn, plus any tokens the provider had already reported, and the next
probe follows the usual interval. A turn Kiro Crew ends itself (a stalled tool, or
a stop the provider never confirms) keeps the monitor waiting for up to about two
hours, and the monitor then ends.

## Understand when the agent runs

Kiro Crew probes and compares provider facts before it invokes the conversation:

| Observation | Agent turns |
|---|---:|
| No material change | 0 |
| Checks still pending, and no person wrote | 0 |
| Provider retry | 0 |
| Review-ready success or terminal blocker | 0 |
| New actionable fingerprint | At most 1 |
| Checks finish green while the pull request waits for review | 1 |
| A person other than the author comments, or reviews with text, while the pull request is pending, not blocked on its author (GitHub) | 1 |

An actionable wake includes a compact summary. The agent can then fetch only the
logs, comments, or diff needed for that change. Kiro Crew retains accepted
fingerprints across restart, so the same revision is not handled twice.

Terminal success does not wake the conversation. The dashboard instead reports
success, a terminal blocker, an exhausted budget, or an unavailable owning
session. Use a finite legacy loop when you require a final conversational report
even if the pull request needs no action.

## Inspect or change a monitor

Use `monitor_inspect` on a later turn to see the target, objective, next probe,
limits, latest classification, usage, and final outcome.

You can change the cadence, positive limits, and wake instructions without
discarding the comparison baseline. Changing the target or objective starts a
new baseline and is refused while an action is in flight.

Monitoring never grants extra tool authority. An action turn uses the normal
governance and approval policy of its conversation.

## Stop or restart a monitor

Stop the monitor from the dashboard or ask the agent to stop it. The stop is
durable: inspection retains a `user_stop` outcome instead of deleting the
evidence. Success, provider or authentication blocks, exhausted budgets,
unavailable sessions, and missing completion evidence also retain specific
terminal reasons.

Terminal records are read-only. Choose Restart in the dashboard or ask the agent
to start a new watch.

## Use a finite legacy loop

For unsupported evidence or targets, ask Kiro Crew to run a same-session goal
loop with a positive interval, cycle cap, and runtime limit. Every delivered
cycle is a full agent turn, extends the conversation, and spends model and tool
tokens even when nothing changed.

The acknowledgement is only an arm request, so confirm the active goal loop in
the dashboard. Stop it when the objective is met, the target becomes terminal,
or a person must decide. Normal approval rules still apply; an unattended action
may request approval, be rejected, or time out.
