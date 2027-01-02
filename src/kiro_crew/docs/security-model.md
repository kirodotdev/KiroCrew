# Security model: the layers, and where they stop

Kiro Crew runs an AI agent with real shell and filesystem access on your own
machine. That is the point of it, and it is also the risk: the model reads web
pages, repository files, chat history and imported documents, and any of that
text can try to steer the agent the way a person telling it what to do would.
The two outcomes worth defending against are the agent being talked into
**leaking a credential** and into **destroying something** on the host.

No single control stops that. Kiro Crew stacks several, each covering a
different part of the gap. This page explains the layers, what each one
actually protects against, and — the part most security pages skip — **where
they stop**. Read it before you
decide what is safe to run Kiro Crew against: a corporate laptop full of live
credentials is a different trust decision from a throwaway container, and the
honest answer depends on the limits below, not just the protections.

Two ideas run through everything here:

- **The model is untrusted input, not a trusted caller.** Anything the model
  chooses — a command string, a file path, a tool title — could be coming from
  injected text. So the controls key on ground truth (the real command, the
  real resolved path), never on text the model wrote to describe what it is
  doing.
- **You are trusted; the agent is not.** You can widen your own settings. The
  agent must not be able to widen them for you, which is why the files that hold
  your security settings are ones the agent cannot **write** — and the ones that
  carry a live credential it cannot read either (see
  [the trust root](#the-trust-root-the-agent-cannot-rewrite-its-own-limits)).

## The layers

Each layer below covers a different path, and they fail in unrelated ways.
Which of them stand between the agent and a given credential depends on your
settings; see [Where the layers stop](#where-the-layers-stop).

| Layer | What it does | What it protects against |
|---|---|---|
| Interactive approval | Asks you before a tool call runs (on in a dashboard chat and a Slack Code channel, opt-in on other messaging channels) | A surprising or destructive action you did not intend |
| Denied-command rules | Refuses known-dangerous command shapes at Kiro Crew's own gate; the built-in rules ship off and you turn on the ones you want | Credential exfiltration, destructive and self-protection commands |
| Filesystem gate | Refuses file-tool reads and writes of credential and settings paths | A tool reading `~/.aws` or rewriting your config |
| Input validation | Checks every Kiro Crew tool call against a schema | Malformed or oversized tool input, hidden-character tricks |
| Output redaction | Owner switch, off by default: masks credentials in what other people or apps can see | A secret reaching a channel, a teammate, a shared link or an app |
| OS sandbox | Confines the agent subprocess with OS-level isolation | A shell reading a credential file the tool gate does not see |
| Audit log | Records security decisions in a tamper-evident log | Not knowing, after the fact, what happened |

Alongside these sit the request authentication for the dashboard (see
[Dashboard](dashboard.md)), the Slack owner lock (see
[Slack integration](slack-integration.md)), the app trust model (see
[Apps](apps.md)), and — on a managed or enterprise host — a governance ceiling
that your settings cannot loosen, described
[further down](#governance-the-enterprise-ceiling).

The check for suspicious shell commands blocks nothing. `kirocrew security audit` reads
the newest saved replies and tool calls and lists text that looks like a command that removes files, sends
data out, or pipes output into a shell or an interpreter.

One structural point matters more than any single layer: **the denied-command
and governance checks are Kiro Crew's own, not the agent's.** They run in the
gateway, so an agent configuration that omits or edits its own rule list cannot
weaken *them* — a hard deny and an enterprise ceiling hold whatever the agent
config says. This is specifically the deny and governance tier. It is not a
claim that every tool a backend exposes is mediated the same way: the native
tool permissions of an ACP backend (for example the `permissions.deny` rules the
Claude backend seeds from the agent spec) come from configuration the way any
backend's do, so treat Kiro Crew's own gate as the floor, not as a wrapper
around every capability the chosen harness has.

### Interactive approval

Kiro Crew can pause before a tool call and ask you to approve it. The default
depends on where the turn runs. A dashboard chat starts in **Normal**: file reads,
searches, shell commands the gate recognizes as safe look-ups and the tools its agent
pre-approves run without asking, and any other call shows an approval card and waits.
A Git command asks even when it only reads, such as `git log`. The picker in the
message box changes that chat, and **Settings › Chat › Sessions › Default Approval
Mode** the mode new chats start in.

A messaging channel does **not** ask by default: it follows `agent.approval_mode`,
which ships as `auto` and **auto-approves** tool calls. With
`agent.approval_mode="interactive"`, a tool call that is not already trusted asks you
first on a channel that can show the question. Feishu, iMessage, WeCom and Weixin
cannot, so there the call is denied. A Slack Code channel is the exception: it
follows its own chat's mode, which starts at
`slack.code_channel_defaults.approval_mode` (default `ask`). `agent.approval_mode` is
read once when Kiro Crew starts, so a change takes effect at the next restart.

A Bot's chat and its workers follow the Bot's own **Permissions** mode instead,
and a Bot with none set opens in Trust, which approves every call but the few in
[What Trust and YOLO ask](#what-trust-and-yolo-ask).

A mode, a Bot's **Permissions** included, decides only the calls that would ask.
On the Kiro CLI and KAS, a tool the chat's agent pre-approves in its
`allowedTools` runs without asking in Normal, Reads and Trust alike. The default
agent, which dashboard chats and a Bot's own chat are built from, pre-approves,
among others, Kiro Crew's own tools (`@kirocrew-core`: sending messages, the
browser, memory, artifacts and the rest), `web_fetch`, `web_search`, the
schedule tools that list, pause, resume and trigger a job or remove one or all
of them, and the guide and Bot self-service tools; a Bot's own chat also
pre-approves its work-ledger tools. The browser's `js`, `cdp`, `http_get` and
`upload` steps still ask on their own card unless the chat is on Trust or
YOLO ([Browser control](browser-control.md#what-the-agent-can-do-to-a-page)),
and a governance policy that covers a pre-approved tool takes its pre-approval
away. To make Kiro Crew's own tools ask, name one of them in
`hooks.confirm_tools` (for example `@kirocrew-core/send_message`). Once you save
it, every agent Kiro Crew builds, a Bot's own chat included, loses the whole
`@kirocrew-core` pre-approval, and those tools reach the approval prompt like
any other. That covers `@kirocrew-core` only: the schedule, guide and Bot tools
need a pattern of their own.

`workflow_run`, the tool the agent starts a dynamic workflow with, is one of
those `@kirocrew-core` tools. Once one runs, its agent steps run with automatic
approval whatever the chat's mode ([Dynamic workflows](workflows.md#starting-one)).
In a chat on Normal or Reads, and everywhere under the gateway's `interactive` and
`reads` approval modes, the start itself asks
first: a workflow the agent starts or reruns waits for
one approval card unless YOLO, Trust on that chat, a cron job set to `auto` or
`hooks.auto_approve_subagent_spawn` lets it start.

In interactive mode you can approve a call once, trust that exact command, trust
a command pattern, trust read-only commands, or trust everything for the
session. An MCP tool's card can also always allow that one tool: that grant is
saved to your config, applies in every chat, and stays until you turn it off
in **MCP Servers** ([Tool approvals](tool-approvals.md)). A separate ad-hoc
"auto-approve" (YOLO) escalation turns prompting off for the
`agent.yolo_duration` window (6 hours by default, or until you stop Kiro Crew).
The YOLO card at the bottom of **Settings → Security** turns it on, for the whole
gateway or per chat (each local chat's approval picker then offers a red YOLO
item, with a timer of its own), and its Turn off ends it while each chat keeps its
own Normal, Reads, Approve for me or Trust. A chat's own YOLO also reaches the
chats its own agent creates or forks (`session_create`, `session_fork`) and the
chats those create, a Bot's own workers included over their Profile mode, and answers
the cards already waiting there. Nothing is copied: a created chat reads its
creator's live grant, so turning YOLO off, its timer ending, or closing the
creator chat ends the reach at once. A created chat takes nothing when it is an
app's, a cron's, unattended or bound to a channel, when a Shared Crew teammate may
steer it, or when you picked a mode in it. A restart forgets which chat created
which, so those chats ask again. Only the creator chat's own agent, in a turn
that follows that chat's mode, makes the link: a chat created by a sub-agent, a
workflow step, a card, an app, a channel or a turn carrying a Shared Crew
teammate's words takes nothing and keeps its own mode. YOLO also passes the denied-command
rules you turned on, except the few held for you ([What Trust and YOLO
ask](#what-trust-and-yolo-ask)); the always-on floors, the credential and
self-protection rules, and the rules a governance policy pins still refuse. A YOLO grant is kept across a restart, an
update, a crash or a reboot, and so are a chat's trust-everything and
trust-read-only modes; of the ways Kiro Crew exits, only a stop you choose (`kirocrew stop`, Quit in the
desktop app, or Ctrl+C on a gateway in your terminal) ends them early. An Ask Kiro Crew chat on
Approve for me goes on in it after Quit ([Computer use](computer-use.md#the-desktop-agent-mac)). A
declared auto-approve (`kirocrew gateway --approval yolo`,
`agent.dangerously_skip_permissions`) is armed again at every start. Apart
from YOLO and the per-tool grant, trust is scoped to the chat that granted it,
and it is derived from the **actual command**, not the title the model gave it.

Approval never routes a deny through on its own. The deny and
governance checks run first, so neither a trust decision, a YOLO grant nor the
`auto` default can pass a blocked action. The way past a denied-command rule is
its override card, described [below](#denied-command-rules): your own click answers
it, and so does a mode above the rule's scope stop.

### What Trust and YOLO ask

Trust and YOLO show a card for the same few things in every kind of session: your
own chats, a conductor and its workers, a Bot's chat and its workers, a turn that a
loop, a finished sub-agent or a finished background job starts, sub-agents, the steps
of a workflow, and scheduled jobs.

| Call | Trust | YOLO |
|---|---|---|
| An ordinary tool, a browser step, or the first use of an AWS account and role | No card | No card |
| A [cloud command that cannot be undone](blocked-commands.md#cloud-commands-that-ask-once) | One card, then none for that service (such as all of `aws ec2`) in that session | No card |
| A command a [denied-command rule](#denied-command-rules) refuses, when the rule has a card | One card, then none for commands of that kind in that session | No card |
| A call under a limit listed as **Asks you first** on your Bot's Profile | One card, then none for that limit in that session | No card |
| A command a rule held for you refuses | A card on every call | A card on every call |

**A rule held for you** is one of the denied-command rules against wiping a disk or
a home folder (`rm -rf` on a path under `/` or `~`, `mkfs`, `dd` onto a device),
against a `git push` that can reach a protected branch, and against a reverse shell.
They ship off, like every built-in rule. While one is on, Trust and YOLO never answer
its card and never remember your answer. Deleting `/` or your home folder itself is
always refused, with no card.

**What a yes covers under Trust.** The card's button names it: for example **Allow
for this session: file permission changes** on a denied command, **Allow for this
session: all aws ec2 commands** on a cloud command. When one call needs a yes for two
things, the button names both. The yes covers that chat and the sub-agents it starts
while the chat is on Trust, until the chat ends or Kiro Crew restarts. In Normal the
card asks again. To
allow less, open **Always allow** on a cloud command's card and pick the exact
command: the rest of that service still asks. A conductor's worker is a session of its
own, so it asks for itself. A rule held for you offers **Allow once** only.

**Where nobody can answer.** A scheduled job has no override card. Under Trust it
refuses a denied command and tells you; with YOLO on for the whole gateway it runs
the command, unless the rule is held for you
([Cron jobs](cron-and-scheduling.md#a-denied-command-rule-refuses-a-run)). A cloud
command that cannot be undone runs there with no card and is written to the
security log.

**What neither mode answers.** A password, a one-time code or a payment is always
your own step. A question that asks you to type or pick something, a sign-in link,
and an [upload](browser-control.md#what-the-agent-can-do-to-a-page) from a folder
the strict sandbox hides still wait for you. Neither mode answers for a turn that an
app, a card on a Bot's Dashboard tab or an unknown sender on a channel started. On a
turn that a messaging-channel message or a Shared Crew teammate started, a denied
command stays refused in both modes.

### Denied-command rules

Kiro Crew ships built-in rules for command shapes such as reading credential
files into an outbound request, destructive infrastructure and data operations,
publishing to a protected branch, and the agent minting its own dashboard token.
**Every built-in rule ships off.** A rule you turn on in **Settings → Security**
stops its shape at the gate; until then, a
prompt-injected agent can run that shape. You can see the full list, turn
individual rules on and off, move them all with **Set all rules**, and add your own
patterns, which apply as soon as you add them, in **Settings → Security**. Three
things are enforced with nothing turned on: the always-on floors that have no
toggle (the agent restarting, stopping, updating or uninstalling Kiro Crew, and
a push whose target branch cannot be read), any rule a governance policy pins,
and your own patterns.

**You can waive most of these rules yourself, one call or one chat at a time.** When a
denied-command rule refuses a shell command in a dashboard chat, and
`agent.deny_override` is on (the default), the chat shows a card. (With it off there
is no card, and the rules you turned on refuse in every mode, YOLO included.) Under
**Choose how to allow** it offers **Allow once** and **Allow for this session**;
**Reject** keeps the refusal. With the chat on Trust, the card has one button in place
of that menu, such as **Allow for this session: cloud resource changes**, and the yes covers every
rule of the same kind, such as every rule on deleting cloud resources (your own
pattern is a kind of its own). An allow runs the gate again with only the rules it
covers waived, so any other rule the command breaks still refuses it, and each waiver
is written to the audit log (the call is refused if that write fails). A session
answer is kept in memory for that chat only; it ends with the chat or a gateway
restart and never changes your saved rule settings. Your own click on the dashboard
answers the card. The card comes up in the chat that started the work: for a turn you
typed, a conductor's message to its worker, a loop or auto-nudge wake, a sub-agent's
completion, a finished background job, and a call one of the chat's sub-agents makes.
A turn that a finished background job starts in a Bot's chat asks nobody, so there a
refusal stands unless a mode or an earlier session answer allows the call.

**Each rule has a scope stop**, set with its slider in **Settings → Security →
Denied commands** (open the row; the closed row shows the stop as a chip): Off,
Normal, Approve for me or Trust. The rule applies, and its card shows, in
every mode from Normal up to its stop; Reads counts as Normal. In a mode above
the stop, no card is shown: each refused call is allowed once, every time, with
the same second check and audit entry, which names the mode, and a line in the
chat says which rule stepped aside. A rule you turn on stops at Trust, so Trust
shows its card once per kind and session, and YOLO shows none; move it to Approve
for me to have Trust answer it with no card. **Set all rules** moves every rule that
is on and has a slider (a rule you left off stays off, unless you pick Off), after
telling you how many change.

A rule held for you has a switch in place of the slider, and while it is on its row
says **Asks even in YOLO**. **Set all rules** reaches it only with Off. Your
organization's policy can set another rule to ask even in YOLO. Rules with no card
(the always-on floors, the credential and self-protection rules, pinned rules) have
no stop and keep their switch, and they refuse under YOLO as well.

What Trust and YOLO answer covers the chat's sub-agents and background turns too.
Approve for me answers these cards only for the agent's own call on a turn you
sent. A chat's Trust
counts whoever turned it on: you, the session that created the chat, or the Bot's
**Permissions**. A per-command trust rule and the `auto` default never answer these
cards. An answer a mode gives is not kept, so turning the mode off stops it at once;
your own session answer on a card lasts until the chat ends. Turning YOLO on while
such a card waits answers it with **Allow once**, unless the rule asks even in YOLO.
Turning Trust on leaves it for your click.

A chat started by an app, a cron job or a messaging channel gets no card. Neither
does a turn that an app, a [webhook connection](inbound-webhooks.md) an app made, a
card on a Bot's Dashboard tab, a messaging channel or a Shared Crew teammate started, or a call whose exact command text the harness does not
hand to Kiro Crew. A cron run's refusal still tells you: you get a notice naming the job,
the rule and the command, and for a rule with a card you can allow it for that
job on the Schedule page
([Cron jobs](cron-and-scheduling.md#a-denied-command-rule-refuses-a-run)).
Neither mode answers the card, or the question below, on a turn that reads the
end of a workflow run a messaging channel started, or one whose start was not
recorded: there the card waits for your click.

The same two modes also answer an MCP server's confirm-only question (one that
only asks "Approve?", with nothing to fill in) with no card, when it belongs to a
call the mode approved in that chat; a line in the chat shows what
was confirmed. A question that asks you to type or
pick something and a sign-in link still wait
for you. Some refusals are never offered for a waiver: the self-protection and
credential-exfiltration rules, deleting the root or your home folder itself
(`rm -rf /`, `rm -rf ~`), a push whose target the protected-branch check
cannot read, the command-nesting depth cap, any rule a governance policy pins,
and any rule your edition's security overlay adds.

**A loopback port that is a tunnel to another machine can be listed.** The rule
that refuses an ssh back to this machine cannot tell this machine's own sshd from
a port-forward tunnel you hold open on `localhost`. From your own terminal,
`kirocrew security ssh-ports add <port>` lists such a port; an ssh, scp, sftp or
rsync to `localhost`, `127.0.0.1` or `::1` is then allowed when it names a listed
port with `-p`, `-P` or `-o Port=`, carries `-F none` so ssh reads no config
file that could send `localhost` elsewhere, uses no `ssh://`, `scp://`, `sftp://` or
`rsync://` URL, forwards no port and holds no word the shell rewrites, and
each such call is written to the audit log first. The list lives in the
same read-only file as your rule opt-outs, the command refuses to run inside the
agent sandbox, and no agent tool can add a port, because a listed port widens
what the agent's ssh can reach. On Windows the list has no effect: the shell there
reads the command differently, so the rule keeps refusing.
[Blocked commands and credential access](blocked-commands.md) has the details.

This tier has a real and deliberate limit worth stating once here: it reads the
command line a tool call carries, so a program the line only *names* (a script
file, a runtime-assembled string, an `eval` of a variable) is never opened and a
command hidden inside it is not matched. Read it as defense in depth, not the
control of record — for anything irreversible, that is the layer below (which
credentials the session can reach and what the sandbox lets a process do).
[Blocked commands and credential access](blocked-commands.md) covers why that
limit is deliberate, what each refusal tells the agent to do instead, and how to
check your own credential setup.

### Filesystem gate

Kiro Crew's file tools refuse to read or write a set of sensitive paths:
credential directories (`~/.aws`, `~/.ssh`, `~/.gnupg`, `~/.netrc`, `~/.npmrc`,
`~/.git-credentials`, `~/.config/gcloud`, `~/.azure`, `~/.docker/config.json`,
`~/.kube/config` and their kin), the secret vault, and Kiro Crew's own settings
files. The check runs on the fully symlink-resolved path, so a link pointing
into a blocked directory is refused through the link, and it runs before the
file operation, so every file-read and file-edit tool is covered regardless of
how it opens the file.

The limit to keep in mind: the filesystem gate governs Kiro Crew's **file
tools**. A path read by a raw shell command — a `cat`, a `python -c "open(...)"` —
is **not** matched here; the command gate does not path-match shell text either,
so a shell read of a credential directory is the OS sandbox's job, not this
layer's (see below). That division is exactly why both layers exist.

### The trust root: the agent cannot rewrite its own limits

The files that hold your security settings fall into two dispositions, and the
difference is the honest part. The channel credential `.env` and the secret
vault carry live secrets, so the sandbox **hides** them — the agent can neither
read nor write them. The governance policy and profiles, the denied-command
state, and the runtime config are instead **read-only**: the agent can read them
but cannot write them. They are left readable on purpose — hiding a ceiling file
would make it resolve to the *permissive default*, which is the opposite of what
you want — and read-only is enough, because the risk is an agent rewriting its
own ceiling (clearing `enabled_ids` to switch off the deny rules on the next
restart), not reading it. The result, **wherever the Kiro Crew sandbox is
active**, is that your settings and an enterprise ceiling are **un-disableable
from inside the agent**. That write seal is a Kiro Crew sandbox rule, not an OS
file permission, so the legitimate writers — the dashboard, the channel
handlers, `kirocrew config` from your own terminal — run outside the sandbox and
are unaffected. The flip side is the caveat: the seal is only as present as the
sandbox. Under `agent.sandbox: "off"`, and on a path that runs unconfined
(Windows with no backend), the file is writable by a shell again — so an
enterprise host that depends on this un-disableability pins the sandbox on
through the governance `sandbox.min_level` floor rather than leaving it to
config.

One residual belongs here rather than in the reassuring version: the audit log's
signing key is **not** fenced this way (see
[Where the layers stop](#where-the-layers-stop)).

### Input validation

Every tool call to a Kiro Crew tool is checked against a declared schema before
the handler runs: unicode is normalized and hidden control and formatting
characters are stripped (so a credential cannot be smuggled through an invisible
character), fields are range- and pattern-checked, unknown fields are rejected,
lengths are capped, and tool output is truncated at a ceiling so it cannot become
a denial-of-service vector.

### Output redaction

Credential redaction is one owner switch, **Settings → Security → Redaction**,
and it is **off by default**. An administrator's policy can keep it on; where a
policy governs, it stays on unless that policy allows turning it off.

With the switch off, credentials appear as written in what only you see: your
own dashboard session, your Files view, your 1:1 DM with the crew bot (where
Kiro Crew can tell it is one), and the conversation replayed into the model's
prompt. What anyone else can see stays redacted whatever the switch says: a
channel or group with other members, a Shared Crew teammate, an allowlist link
or an app. With the switch on, redaction applies to your own views too. It masks
only values that grant access, including the credential value inside a URL, and
it recognizes credential families in plaintext and in base64. It also matches a
credential with invisible characters inside it, such as a zero-width space or a
soft hyphen.

Redaction is not the request-blocking checks. The credential checks on commands
and URLs run with the switch on or off. A URL the checks flag is a rendering
decision: the dashboard shows a Blocked link card, whatever the switch says.

Redaction's boundary is the human and the wire. It does **not** scrub what the
agent reads during a turn: a command or file result reaches the model as read,
and with the switch on only the earlier conversation replayed into the prompt
is masked. So it is not what keeps a secret the agent read out of the model.

### OS sandbox

The sandbox confines the agent's subprocess tree with OS-level isolation — a
user and mount namespace on Linux, Seatbelt on macOS — hiding credential
directories and scrubbing credential-bearing environment variables before the
process starts. It is the enforcement point for the case the command gate
deliberately does not cover: a plain shell reading a file.

`agent.sandbox` has three values. The per-tier directory lists — exactly which
paths each tier hides — live in one place,
[Configuration → Sandbox](configuration.md); this page describes what the choice
*means* rather than repeating the table:

- **`auto`** (the default) selects the **standard** tier. Where Kiro Crew's own
  sandbox runs (a Linux host with user namespaces, macOS under Kiro Crew's
  Seatbelt profile), standard hides a set of credential and Kiro Crew directories, but it deliberately leaves
  `~/.aws`, `~/.ssh`, `~/.kube` and `~/.config/gh`, plus the credential files
  `~/.npmrc`, `~/.pypirc`, `~/.netrc` and `~/.git-credentials`, **visible**,
  because the `aws` CLI, boto3, `credential_process`, git-over-SSH, `gh`,
  `kubectl`, npm/pip registry auth, `.netrc` HTTPS auth and the git credential
  store all need them, and an agent that cannot reach them cannot debug or
  deploy for you. **Be clear-eyed about the consequence: under the default, a
  shell command such as `cat ~/.aws/credentials` or `cat ~/.git-credentials`
  succeeds, and so does a shell read of a GitHub CLI login.** The file tools
  still refuse every one of those paths but `~/.config/gh` (in `~/.kube`, its
  `config` file), and the credential-shaped commands are still denied, but a
  direct shell read of them is not fenced at this tier.
- **`strict`**, where that sandbox runs, additionally masks every path in that list (`~/.ssh` keeps only
  `known_hosts` readable), at the cost of those same tools inside the agent. Set
  it when the host holds credentials the agent must never read and you accept
  that trade.
- **`off`** skips the Kiro Crew sandbox.

The default is a deliberate trade, not an oversight: tightening it for everyone
on an upgrade would silently break the credential tooling most people rely on.
The tier is yours to tighten, and this page names what the default leaves open
so the choice is informed.

Two further properties:

- **A missing sandbox is a refusal, not a silent downgrade.** If a mode other
  than `off` is set and no sandbox backend is available, Kiro Crew refuses to
  spawn rather than running the agent unconfined — unless you opt in explicitly,
  or you are on a platform (Windows) where no backend can ever satisfy the check
  and the default is to allow with the cost stated.
- **Isolation is sometimes delegated to kiro-cli's own sandbox.** On Windows
  there is no Kiro Crew OS sandbox: only a positively-identified official Kiro
  CLI spawn on its v2 engine would delegate to the CLI's own built-in sandbox,
  and Kiro Crew no longer starts kiro-cli for a chat. Codex, OpenCode, Copilot
  CLI and Strands run behind the Windows credential mask described in the
  [limits](#where-the-layers-stop) section. Every other subprocess —
  including **KAS, the default chat harness**, the **Claude Code** harness,
  and MCP servers, hooks and script cron jobs — runs **unconfined** under the
  Windows default, because an
  undeclared `agent.sandbox_allow_unsandboxed_exec` resolves to allow there. A
  saved **Kiro CLI** choice does not avoid this: it runs on KAS. Those processes can read your home directory,
  `.aws` and `.ssh` included; only the environment scrub and the audit record
  still apply. They take the refusal above only once you declare
  `agent.sandbox_allow_unsandboxed_exec=false`, which refuses a KAS or Claude
  Code chat (including a Kiro CLI choice running on KAS) rather than confining
  it, and
  `agent.sandbox="strict"` changes nothing on Windows. The
  [Windows install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in)
  covers this posture in full. On macOS, only a launch of kiro-cli itself can
  use its internal sandbox. Kiro chats run on KAS, even for a saved `kiro`
  selection. At an effective tier of `off`, they run without a sandbox. On any delegated path — Windows
  or macOS — Kiro Crew's own credential-directory masks do **not** apply; the
  delegated sandbox's confinement is what holds. The
  [limits](#where-the-layers-stop) section returns to this.

### Audit log

Security decisions — a denial, an auto-approve grant, a sandbox delegation, a
sensitive internal read — are written to an append-only, HMAC-chained Security
Event Log, so tampering between the recorder and an external reader is detectable
rather than merely discouraged. The owner can read recent events and verify the
chain over the API. Several of these writes are fail-closed: an auto-approve
grant, a deny exception and a sandbox delegation refuse to proceed if their audit
record cannot be written.

The honest limit here is twofold. The events are queryable over the API, but
there is **no dashboard to browse, filter or alert on them**, so review and
anomaly-spotting are manual today. And the HMAC chain detects tampering only by
*another* party: the signing key itself is readable and writable by a sandboxed
shell (see [Where the layers stop](#where-the-layers-stop)), so a sufficiently
capable agent could rewrite the log and re-sign it. The chain is evidence against
outside tampering, not proof the agent that produced the events did not alter
them.

## Governance: the enterprise ceiling

On a managed or enterprise host, a second control sits above your own settings: a
governance policy, loaded at startup from the trust root, that your
configuration can only make **tighter**, never looser. It is enforced at the
same gate as everything else, so a policy can deny a tool or command even when
the agent's own configuration granted it, and — because the policy files are
read-only to sandboxed code — the agent cannot rewrite the ceiling it runs under
(it can read it, which is deliberate: a hidden ceiling file would resolve to the
permissive default). On such a host the policy can **pin** denied-command rules
so they are on whether or not you turned them on, and you cannot turn them off,
not even with "disable all" — which rules are pinned
is set by the policy's `commands` scope, and composes with your settings on a
tightest-wins basis (the categories an enterprise typically pins are listed in
[Blocked commands](blocked-commands.md)). `kirocrew policy show` and
`kirocrew policy explain` print the ceiling as it is read when you run them. A gateway
already running keeps the one it started with until it is restarted or refreshes from
a central source. Some controls, such as `agent_backend`, change only at a restart,
even after a refresh.

**Governance reaches computer use through two on/off keys only.** Driving native
desktop applications is an opt-in you grant on a protected file, enforced on its
own dispatch path rather than the command gate; it is off by default. That
opt-in is ANDed with the `capabilities.computer_use` policy key: a policy that
turns the key off keeps desktop control off whatever the opt-in says, and an
enterprise build keeps it off until a policy turns the key on. A second key,
`capabilities.keep_screen_awake`, lets a policy forbid keeping the screen awake
during a run, which would otherwise hold off the screen saver and its lock.
Nothing finer — which apps, which actions, approval — is governed. See
[Computer use](computer-use.md) for what it can and cannot reach.

## Where the layers stop

Every item here is a real residual. None is a bug to be reported — each is a
trade Kiro Crew made on purpose, named so you can weigh it. These are the facts
that should drive the host-versus-container decision at the end.

- **The default sandbox tier leaves cloud, SSH, Kubernetes, GitHub CLI and
  package-registry credentials readable by a shell.** As above: under `auto`,
  a shell read of `~/.aws`, `~/.ssh`, `~/.kube`, `~/.config/gh`, `~/.npmrc`,
  `~/.pypirc`, `~/.netrc` or `~/.git-credentials` succeeds. If that is
  unacceptable for your host, use `strict`.

- **There is no network egress control by default.** The sandbox hides
  credential files; it does not restrict where the agent can send data. A
  compromised agent can post non-credential data to an arbitrary host. The
  request-blocking credential checks and the credential-exfiltration rules
  blunt the credential case. Where a governance policy is configured, the
  `network.egress` scope bounds the destinations of Kiro Crew's own network
  tools — web fetch, web search, and the host an MCP tool call carries in its
  arguments; a shell or subprocess (`curl`, a script) is governed only by
  `commands` patterns, which do not bound where the traffic goes. There is no
  default-on network boundary: a network namespace or host firewall allowlist
  would close it.

- **On Windows, a share path built from a variable, or a read given only a
  server name, raises no card.** Opening a network share (`\\server\share`)
  makes Windows sign in to the machine that serves it. Where someone can answer
  the card, a read that writes the share path out asks first in Normal and Reads
  mode, outside the places the
  [Windows install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md#per-feature-status-on-windows)
  lists. A turn with nobody to answer a card, such as a channel turn with no
  approval buttons, runs the read with no card. Two kinds of read raise no card
  even where someone can answer: a command that builds the share path from a
  variable (such as `%NAME%`, `$env:NAME` or `$name`), and a read given only a
  server name (`\\server`). Windows may then send your sign-in to that
  machine. An approved card still opens the share. Windows settings outside
  Kiro Crew narrow this. As an administrator, you can do one or both of these:
  - Restrict outgoing NTLM. This limits which servers Windows sends your NTLM
    sign-in to; it does not stop a share from opening. In Local Security
    Policy (`secpol.msc`, on Windows Pro, Enterprise and Education), open
    **Local Policies** → **Security Options**, set *Network security:
    Restrict NTLM: Outgoing NTLM traffic to remote servers* to **Deny all**, and
    list the servers you trust in *Network security: Restrict NTLM: Add remote
    server exceptions for NTLM authentication*. On a managed machine, your
    administrator sets this through Group Policy.
  - Block SMB over TCP and WebDAV. In an administrator PowerShell, block
    outbound TCP ports 445 and 139 and stop the WebClient service, which opens
    a share over WebDAV:
    `New-NetFirewallRule -DisplayName "Block outbound SMB" -Direction Outbound -Protocol TCP -RemotePort 445,139 -Action Block`,
    then `Stop-Service WebClient` and `Set-Service WebClient -StartupType Disabled`.
    This does not cover SMB over QUIC (UDP 443). It also blocks the shares you
    reach over those ports, a home folder or Group Policy kept on a server
    included, so use it only if you do not need them.

- **The agent shares the host.** The OS sandbox hides specific directories and
  scrubs specific environment variables; it is not a container or a virtual
  machine. The agent subprocess runs under your user account and shares the
  host's process namespace, so it is isolated *from certain paths*, not sealed
  off from the machine. Anything that runs as your user — including the agent —
  can reach what your user can reach that the sandbox did not specifically hide.
  That includes programs that run later outside the sandbox: an external program a
  hook you configured invokes, and third-party tools installed under your home
  directory (a credentials helper, a Node.js that a version manager installed). A
  sandboxed write can replace one of these, and the replacement then runs with your
  full rights the next time it starts, for example in the next session.

- **On Linux, the permission rule files are sealed one file at a time.**
  While "Stop the agent from editing its own permission rules" is on,
  the OS sandbox makes kiro-cli's permission rule files read-only for sessions
  that start after it was turned on. The Linux
  sandbox can seal only a file that exists, so when your rules are in
  `~/.kiro/settings/permissions.json` and there is no `permissions.yaml` next to
  it, a sandboxed command can create `permissions.yaml`, and the agent engine then
  reads that file in place of your `permissions.json`. The macOS sandbox refuses
  the missing name too. Closing it would mean sealing the whole `~/.kiro/settings`
  folder, which holds other settings an agent writes. When neither file exists,
  the Linux sandbox first creates an empty `permissions.yaml` (no rules) so it
  has a file to seal. That file stays after you turn the switch off, and while
  it exists the engine reads it, not a `permissions.json` you add later, so put
  new rules in `permissions.yaml`. A rule file that is replaced by a save that
  renames a new copy over it, as many editors do, is no longer sealed for a
  session that was already running: that session's commands can change it until
  its agent starts again. The macOS sandbox is not affected. Also on Linux, if a
  command in the sandbox leaves `~/.kiro/settings` unreadable, the next launch
  cannot seal the rule files in it and logs a warning. And if a filesystem is
  mounted inside `~/.kiro/workspace-roots`, the Linux sandbox leaves that folder
  writable for its commands and logs a warning; the rule files in
  `~/.kiro/settings` stay sealed.

- **The audit log's own signing key is reachable from a shell.** The HMAC key
  that signs the Security Event Log is left readable and writable by a sandboxed
  process in every mode — a knowingly-carried residual, because the in-sandbox
  components that append to the log need the key to do it. So the chain detects
  tampering by an outside party, but an agent capable enough to rewrite the log
  and re-sign it could cover its own tracks. Closing this means moving those
  in-sandbox log writers behind the gateway, not tightening a mask.

- **Your shell startup files are writable at the default tier.** Credential
  directories and Kiro Crew's own trust root are blocked. At `standard`, ordinary
  files like `~/.bashrc` or `~/.zshrc` are not, because people ask an agent to add
  a line to them. A write there is a genuine persistence vector, held back only by
  the approval gate and the destructive-command rules. At `cc` and `strict`, the
  shell start files and global git files that already exist are read-only where Kiro Crew's own
  sandbox runs; a new one can still be created. On a Linux host with user namespaces, the folders whose files a
  program outside the sandbox runs later (systemd user units, session-bus
  services, autostart) are read-only at every tier. The one exception is a Linux
  spawn that keeps the session services (the pod tools): it writes its own user
  units, so none of the files or folders above are read-only for it.

- **Kiro Crew's sandbox leaves most of its own Python environment unsealed.**
  On a packaged install, Kiro Crew's sandbox keeps the `kiro_crew` package
  directory read-only at every tier. Kiro Crew does not seal these other parts
  of the environment it runs from: the files in its `site-packages` (the `.pth`
  files, `sitecustomize.py` and the other packages), its `bin/` scripts with
  the `kirocrew` launcher among them, and its `pyvenv.cfg`. They are left
  unsealed because sandboxed setup steps install packages into that same
  `site-packages`. The managed install's `crew-venv-current` link is not
  sealed either, unless the gateway imports Kiro Crew through that link: then
  Kiro Crew's sandbox keeps the link in place too, so a sandboxed process
  cannot repoint it. A process in Kiro Crew's sandbox can change these files
  where your account can write them, and repoint an unsealed link where your
  account can write the folder that holds it, as long as no
  `agent.sandbox_readonly_paths` entry keeps them read-only (see
  [Read-only paths](configuration.md#read-only-paths) for where that setting is
  enforced). A process that can change them can change what the gateway loads
  when it next starts, and the gateway runs that code as you, outside the
  sandbox. Closing this for those files needs the setup steps to install
  somewhere else first. On a delegated path, where kiro-cli's own sandbox
  confines the agent, a project folder that contains the package directory (a
  project holding its own virtual environment) leaves that directory, and any
  `crew-venv-current` link inside the folder, unsealed too. An editable or
  from-source checkout has no sealed package directory: Kiro Crew seals none of
  its source files.

- **The command gate is not a shell parser.** It normalizes aggressively and
  closes the well-known evasions, but a payload assembled at runtime leaves
  nothing for a pattern to match. See the denied-commands note above; the
  un-disableable guarantees rest on the hidden and read-only trust root, not on
  these patterns.

- **On Windows, the default chat harness runs with no OS confinement.** Under
  the Windows default, KAS, the Claude Code harness and every other subprocess
  that is neither a Kiro CLI spawn nor a harness behind the credential mask
  below — MCP servers, hooks, script cron jobs — run unconfined and can read
  `%USERPROFILE%\.aws` and `.ssh` from a shell. A saved Kiro CLI choice runs
  on KAS and is unconfined too. `strict` adds
  nothing there. Declaring
  `agent.sandbox_allow_unsandboxed_exec=false` refuses the unconfined spawns
  instead.

- **An approved Codex command can read Codex's own credentials.** The mask
  that hides other stores leaves Codex's sign-in file `~/.codex/auth.json`
  readable, because Codex needs it, and every command Codex runs inherits that
  access. So a command you approve, or one Trust mode approves for you, can
  read every file Codex reads, including that file. Avoid Trust mode in Codex
  chats. While `agent.codex_external_sandbox` is on, on macOS and Linux with
  codex-acp 2.17.0 or later, an approved command runs in Kiro Crew's sandbox
  alone, with network access. Codex adds no sandbox of its own there, because it
  cannot start inside Kiro Crew's.

- **On Windows, Codex, OpenCode, Copilot CLI, Pi and Strands run behind a credential mask,
  not a sandbox.** They run at Low integrity: they cannot read the credential
  files Kiro Crew masks (`.aws`, `.ssh`, `.netrc`, Kiro Crew's own secrets) and
  can write only their project, state, scratch and temp folders. The rest of
  your user folder stays readable, the network stays open, and Windows
  Credential Manager is not covered. The
  [Windows install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md#codex-opencode-copilot-cli-pi-and-strands-the-harness-mask)
  lists the limits.

- **A denied-command rule can be waived by its owner.** Where the override card
  is offered, it lets you allow one refused call, or that rule for the rest of a
  chat, with your own dashboard click. The refusals listed above as never
  offered keep their refusal. YOLO answers the card for every rule but the few
  [held for you](#what-trust-and-yolo-ask), and under Trust one yes covers every
  rule of that kind for the session, so with either mode on, those rules can let a
  command through that you did not see.

- **On Windows and on macOS's delegated path, Kiro Crew's own credential masks
  do not apply.** When isolation is delegated to kiro-cli's built-in sandbox,
  Kiro Crew's extra directory masks are not the ones in force; the delegated
  sandbox's own confinement is. On those paths a credential *directory* is
  covered only by the file-tool gate (for the agent's file tools; it does not
  cover `~/.config/gh`) and by the delegated sandbox itself — not by the command
  gate, which does not path-match shell text — and redaction, while the switch
  is on, still scrubs any credential that reaches a view it covers.

- **Resource ceilings depend on the platform.** Linux uses cgroup limits for
  per-subtree process and memory caps where available; Windows uses Job Object
  limits; macOS and Linux hosts without that support have no hard per-subtree
  ceiling, only a file-descriptor cap and post-failure cleanup.

- **Confinement is not verified from inside the agent.** Kiro Crew decides
  fail-closed whether a backend exists before spawning, but nothing checks from
  within the agent process that the confinement actually took effect. A sandbox
  that loads but does not enforce would not be noticed.

## Choosing a posture for your host

Putting the layers and their limits together:

- **A throwaway container or an isolated personal machine.** The defaults are a
  reasonable fit. The host holds little worth stealing, so the default sandbox
  leaving `~/.aws` and the other credential stores shell-readable costs little,
  and the absence of an egress
  boundary matters less. The channels' `auto` approval default (which approves tool calls
  without asking) is more comfortable here than anywhere else.

- **A corporate or shared machine with live credentials.** Treat the defaults as
  a starting point to tighten, not a finish line. On Linux and macOS, set
  `agent.sandbox="strict"` so a shell cannot read the credential directories
  (on macOS a spawn delegated to kiro-cli's own sandbox is confined by that
  sandbox instead).
  On Windows, `strict` does nothing, and a saved Kiro CLI choice runs on KAS,
  so it does not confine chat either; your options there are
  declaring `agent.sandbox_allow_unsandboxed_exec=false` so unconfined spawns,
  KAS chat included, are refused, or running Kiro Crew in a VM (see the
  [Windows install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in)).
  Everywhere, set
  `agent.approval_mode="interactive"` so messaging channels ask before a tool call, or
  deny it where they cannot ask, instead of auto-approving (it applies with no
  restart), keep dashboard chats on Normal and Slack Code channels on `ask`,
  and set each Bot's
  **Permissions** to Normal, since a Bot with none set opens in Trust; and if
  outbound data is a concern, put the agent behind a network namespace or host
  firewall, because Kiro Crew ships no egress boundary for shell or subprocess
  traffic.
  On a Linux host other people log in to, browser auto-open puts the sign-in
  link in process arguments they can read, and whoever reads it in its first
  5 minutes can sign in with it. Turn auto-open off with
  `dashboard.auto_open_browser=false` (`kirocrew gateway --no-open` holds only
  for that gateway: a `kirocrew restart` that starts a new one drops it), set
  `KIROCREW_NO_BROWSER=1` for `kirocrew cloud launch` and
  `kirocrew cloud connect` (which also takes `--no-browser`), and sign in with
  the link `kirocrew token` prints; or ask your administrator to mount `/proc`
  with `hidepid=2` (see the note below). A gateway that `kirocrew service install`
  set up already starts with `--no-open`. The desktop app's sign-in screen still opens the
  browser when the app window cannot sign in by itself.
  On Windows, auto-open by default asks Windows to open the sign-in link. In
  the one test of this, Windows started Chrome, the registered browser, with
  the link on the browser's command line, and the test that started the browser
  read it there. A read from another account was not tested. Whoever reads the
  link can use it to sign in within 5 minutes of its creation. On a Windows
  host other people log in to, turn off auto-open with the same settings as
  above. The `/proc` mount option is for Linux.
  On a managed host, the governance ceiling is what makes these
  non-optional for the agent — see your administrator.
  With `hidepid`, Kiro Crew can answer a command you run with 403
  `session_required` while an app's backend is running: it cannot tell your
  command from the app's. This happens when the login that started your terminal
  is itself hidden, as the user service manager is on systemd 254 and later. Ask
  your administrator to add `gid=` to the mount options
  (`hidepid=2,gid=<group id>`), with a group that only your account is in:
  members of that group see every process again. After you join the group, sign
  out and in again and restart the gateway: a running program keeps its old
  groups. If your user services keep running while you are signed out, restart
  the computer instead.

- **Either way, the agent is not sandboxed from the whole machine.** If a task
  genuinely must not be able to touch the host, run Kiro Crew in a container or a
  VM. The in-product layers raise the cost of the common injection paths; they
  are not a substitute for OS- or hypervisor-level isolation when the blast
  radius has to be zero.

## Related

- [Blocked commands and credential access](blocked-commands.md) — the
  denied-command tier in depth, and how to check your own credential setup.
- [Configuration](configuration.md) — the `agent.sandbox` modes and the full
  config reference.
- [Secrets vault](secrets-vault.md) — storing credentials where the agent cannot
  read them at all.
- [Computer use](computer-use.md) — the capability governance reaches only
  through the single `capabilities.computer_use` key, and what it refuses.
