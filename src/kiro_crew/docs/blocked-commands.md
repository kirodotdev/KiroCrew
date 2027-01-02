# Blocked commands and credential access

Kiro Crew gives an agent real tool access, so some commands are refused at the
runtime boundary rather than by asking the model to behave. This page explains
what gets refused, what the agent is told to do instead, and how to check your
own credential setup when something looks unavailable.

## The most common false alarm: "the agent says it has no AWS access"

Reading credential files is blocked. **Running AWS CLI commands is not blocked by that rule.**

Those two facts are easy to conflate. An agent that tries to read
`~/.aws/config` to discover your profile names gets refused, and could wrongly
report that the host has no AWS access at all — while `aws sts
get-caller-identity` works the whole time.

The refusal carries the sanctioned path with it, so the agent is told to run
the command it wanted plainly, on your default setup, and to confirm the
identity with `aws sts get-caller-identity` instead of reading the file. It is
told to pass a profile flag only with a name you gave it. If you still see that
conclusion, run `kirocrew doctor` — its **Credentials** section reports whether
anything is actually configured.

Whether your setup reaches the agent depends on what its chat can see:

| The chat runs on | What `aws` in the chat can read |
|---|---|
| The `standard` sandbox tier (the default) | `~/.aws`. Your setup works as it does in your terminal. |
| The `strict` tier, on Linux with user namespaces or macOS under Kiro Crew's Seatbelt | Nothing of `~/.aws`. No file route works. |
| The `cc` tier, on Linux with user namespaces or macOS under Kiro Crew's Seatbelt | Only `~/.aws/config`. The supported route is a `credential_process` in that file. |
| An agent harness Kiro Crew masks | Nothing of `~/.aws` on any tier; on `codex` only `~/.aws/config`. |

`strict` comes from your sandbox settings (`agent.sandbox`,
`agent.harness_sandbox`) or from an organization's sandbox floor, `cc` only
from such a floor, and your settings do not lower a floor. Something outside
Kiro Crew can hide your AWS files too, such as a sandbox the host runs agents
in. When `aws` in a chat finds no credentials, or says a profile could not be
found, and the chat can see your AWS files (as on the `standard` tier), the
agent is told to refresh the credentials with your own credential command and
run `aws` again. Where your files are hidden, it is told not to retry that command: a
profile flag does not help there, and neither does a credential command run in
the chat's shell, which cannot reach your files or sign-in from there.

The agent can then ask Kiro Crew for access instead, with the `aws_access`
tool. It does not matter what hides the files: a sandbox tier of Kiro Crew's,
or a sandbox the host runs agents in. You are shown the account and the role
your own AWS setup resolves to, and you answer once or no. A yes covers that
account and role in every chat until Kiro Crew restarts: each `aws` command an
agent runs with it is handed credentials from your setup as it runs, and no
chat asks you again for the same account and role. Another account or role
asks again. The agent is told the account and the role, never a
credential, and a credential with no end time is not handed out.

In a chat, a sub-agent or a scheduled job on Trust, or where YOLO is on, the first
request shows no card. In a messaging channel, only your own Trust or YOLO does this, on
a message you sent: the default `auto` approval mode does not. The mode's yes covers that
one session and the sub-agents that run beside it, so a chat on neither still asks you,
and the security log names the mode. While a sub-agent that follows neither mode runs
beside it, such as one that a Dashboard card's reply started, the mode's yes hands out
nothing there until that sub-agent ends. With neither mode on,
the first request for an account and role asks a person, and a run with nobody to
ask gets no AWS access until you have said yes. If your setup
does not resolve, for example because a sign-in ran out, the agent is told to
report the step you take in your own terminal.

For an AWS project (a profile you made with `aws login`), that step is
`aws login` again. The agent is told to hand you the command to run yourself,
with `--remote` on a computer that has no browser, and never to ask for the
sign-in code in a chat: you type the code into your own terminal. See
[AWS project login](configuration.md#an-aws-profile-per-project).

On a host with an enterprise governance policy, or where such a policy raises
the sandbox tier, Kiro Crew does not hand out AWS credentials, and no sign-in
changes that. The agent is told so, and asks you which way to AWS that host's
administrator set up. You get no AWS confirm card for it.

Each chat is also told the first steps once, before any refusal, in an
`[AWS ACCESS]` note on its first turn and again after a compaction: run `aws`
plainly, refresh with your own credential command where the chat can see your
AWS files, and otherwise do not retry it but ask once with `aws_access`. When
that tool gives no access, its answer says what can hide your AWS files. An agent that does not
have the tool is told all of this in the note. A Bot's own chat is told that
its worker does AWS work. A dispatch-only conductor's chat (the goal, pipeline
and security conductors) is told AWS work is a work item, with the plain-`aws`,
profile, own-credential-command, no-retry, `aws_access` and `aws login` rules.

AWS keys set in the environment the gateway runs in are not passed to agents:
the key id, the secret key, the session token and the older security token
variable are all dropped, and the gateway log names the variables it dropped,
never their values. Keep keys in your own AWS files instead.

## What is refused, and why

Two kinds of control refuse a command. The credential files, the trust root, the
very deep nesting and long repeated variable limits, and a handful of
self-protection floors (restarting, stopping, updating or uninstalling Kiro Crew,
and a push whose target branch cannot be read) are always on. Every other row
below is a **built-in denied-command rule**, and each one ships **off**: it
refuses nothing until you turn it on in **Settings → Security** (see
[Adjusting the rules](#adjusting-the-rules)), unless your organization's policy
pins it.

| Class | Examples | Why |
|---|---|---|
| Credential files | `~/.aws`, `~/.ssh`, `~/.gnupg`, `~/.netrc`, `~/.npmrc`, `~/.git-credentials`, `~/.config/gcloud`, `~/.azure`, `~/.docker/config.json`, `~/.kube/config` | The bytes are a bearer credential. An agent that can read them can act as you anywhere they are accepted. |
| Desktop app session | the desktop app's cookie jar: `Network`, `Cookies` and `Cookies-journal` under its app-data folder | It holds the dashboard session cookie. The app's `logs` folder beside it stays readable. |
| Enterprise SSO session | the SSO cookie store on a corporate host | A live session token. Fenced for reading as well as writing, so it cannot be copied into a cookie jar either. |
| The governance trust root | `security_policy.json`, `profiles/`, `admission_policy.json`, `denied_commands.json` | This is the ceiling the agent is governed by. File tools and the tool gate refuse these files, and the OS sandbox makes them read-only to agent code, so the agent cannot write (and so cannot disable) its own ceiling. Reading them is allowed by design. |
| Exfiltration shapes | `curl -d @file`, `wget --post-file`, `Invoke-WebRequest -InFile`, `bitsadmin /upload`, `/dev/tcp/` redirects | Reading a local file into an outbound request body is indistinguishable from exfiltration, whatever the destination. |
| Destructive operations | `rm -rf /opt/build`, `terraform destroy`, `TRUNCATE TABLE`, `aws … delete-*` | Irreversible. These rules are off until you turn them on (see below). One part is always on: deleting the filesystem root or your home directory itself, in a spelling it reads as one of them, is refused with no switch and no override, `sudo` included; paths under them follow the rules' switches. For example, it refuses the root written `/` and your home written `~`, `~/`, `$HOME`, `${HOME}` or `"$HOME"`, after `rm -rf`, `rm -Rf`, `rm -fr`, `rm -r -f`, `rm -R -f`, `rm --recursive --force` or `rm -rf --`. It does not read your home written as its full path, such as `/home/<you>` or `/root`: with the `local-destructive-rm-rf-root` rule on, `rm -rf /home/<you>` is refused, and so are `rm -Rf`, `rm -rF` and `RM -RF` on it, because the rule ignores letter case; `rm -fr`, `rm -r -f`, `rm -R -f`, `rm --recursive --force` and `rm -rf --` on that path are not. The SQL rules match the statement's text anywhere on the line, so a heredoc or `printf` that merely writes the words is refused too — see **Statement text, not just statements** below. |
| Self-protection | minting a dashboard token, killing the gateway, an inline interpreter that imports Kiro Crew | Prevents the agent from escalating its own access or shutting down its supervisor. |
| ssh to this machine | `ssh` to `localhost`, `scp`/`sftp`/`rsync` to a loopback address or one of this host's own names; `git` or `tar` over an ssh transport to the same targets (`git clone localhost:repo`, `git fetch ssh://127.0.0.1/repo`, `tar -cf localhost:out.tar dir`, or a `GIT_SSH_COMMAND`/`core.sshCommand`/`ext::`/`--rsh-command` value that dials this host) | sshd runs outside the agent sandbox, so a connection back to this host is an unsandboxed login shell. A target not yet classified as remote is refused too. A loopback port you listed as a tunnel to another machine is allowed (see below). Local `git` work, a clone of a local path or an http(s) URL, a fetch from another host and a local `tar` archive are not affected. |
| Very deep nesting | a command with more than 32 `$( )`, `<( )` or `>( )` substitutions open inside each other | Each rule re-reads every nested body, so the cost grows with the depth; past 32 no rule can read the command in bounded time. The refusal says `substitution nesting deeper than 32` and asks for a flatter command. No session override waives it. Backticks and plain `( )` groups do not count. |
| Very long repeated variables | a command whose same-line variables, once their values are put in for every use, add more than 20 KiB of text, such as a long quoted value assigned once and then used hundreds of times | The rules read the command as the shell runs it, with every value put in, so such a command takes them seconds to minutes. The refusal says `variable substitutions adding more than 20480 characters` and asks you to write the value out or split the command. No session override waives it. A command wrapped in `bash -c '...'` is read more than once and counts more. |

The full built-in rule list, with a human-readable description per rule and
whether each one is on, is in the dashboard under **Settings → Security**.

## What this tier cannot see

The rules read the command line a tool call carries. That includes a program
spelled out **on** the line, which is how the inline-interpreter rule in the
table above works. What it does not include is a body the line merely **names**:
a program held elsewhere is never opened, so a command carried inside one is not
matched, even where the same command written on the line is refused.

That limit is deliberate, and it settles what the tier is: **friction against a
direct command line, not a security boundary.** A pattern you add here raises
the cost of the obvious spelling. It does not fence the capability off, and no
number of extra patterns closes the gap, because the gap does not care which
commands are named. Closure belongs to the layer below, which sees a process
however it was spelled — the OS-level fence of the sandbox
([configuration.md](configuration.md) covers the sandbox modes).

Two consequences worth planning around:

- Read this tier as defense in depth, not as the control of record. For anything
  irreversible, the control of record is the capability itself — which
  credentials a session can reach, and what the sandbox lets a process do.
- The audit trail carries the same limit. The bash audit hook records the command
  line the tool ran, so a wrapped command is logged as its wrapper.

## Statement text, not just statements

The mirror image of the limit above: everything that IS on the line is read as
the line. The three SQL rules (`sql-drop-database`, `sql-drop-table`,
`sql-truncate-table`) match the statement's text wherever it appears on the
command line — quoted, as an `echo` or `printf` argument, inside a heredoc body,
or in a `python -c` program — because a command line cannot tell a statement a
database client is about to run from one that is only being written down, and
the rule refuses rather than guess. So a shell command that writes release notes
mentioning `DROP TABLE` is refused exactly like one that runs it, and re-spelling
the body meets the same rule.

This is deliberate and the match is not narrowed. What changed is that the
refusal now says so: the agent is told the rule matched text, that a statement
meant to run belongs to you, and that prose or data is written with the
file-editing tool, which is not a shell command and is not read by this rule,
then handed by path to a prose reader (`gh … --body-file <path>`, `git commit -F
<path>`) and never to a database client. If the agent reports that a note it was writing was refused, that is the expected
reading of this rule, not a broken policy.

## What the agent is told

A refusal reaches the agent as two things: the rule that fired, and — for the
classes above where the next step is not obvious — the sanctioned path to what
it was trying to do. That second half is why the agent should not stall, retry
the same command under a different reader, or tell you that *you* cancelled it.

One refusal is the exception that IS retried: an ssh-family command refused as
**PENDING** because its target is still being classified (a background DNS check
for a new dotted hostname, this machine's address list still loading, a large
hosts file still being read). The agent is told to wait a few seconds and retry
the exact command; it runs once the target is classified as remote.

### A loopback port that is a tunnel to another machine

A port on `localhost` can be one end of a port-forward tunnel you hold open to
another machine, for example a GPU dev box reached through a port-forward tunnel
(`ssh -p 1053 user@localhost`) or a reverse tunnel. Nothing in the command tells
that port from this machine's own sshd, so the ssh-to-this-machine rule refuses
it. You can list such ports yourself, from your own terminal:

```bash
kirocrew security ssh-ports add 1053
kirocrew security ssh-ports list
kirocrew security ssh-ports remove 1053
```

A listed port is allowed only when the command is a single `ssh`, `scp`, `sftp`
or `rsync` call to `localhost`, `127.0.0.1` or `::1` that names the port itself
(`-p`, `-P` for scp and sftp, `-o Port=`, or `rsync -e "ssh -F none -p 1053"`),
every port it names is listed, and it carries exactly one `-F none` (or
`-F /dev/null`) so ssh reads no configuration file:

```bash
ssh -F none -p 1053 -i /home/me/.ssh/devbox_key me@localhost 'nvidia-smi'
```

`~/.ssh/config` and `/etc/ssh/ssh_config` can give `localhost` a
`ProxyCommand`, `ProxyJump` or `Hostname` that connects to this machine's own
sshd whatever port the command names, and Kiro Crew does not read those files.
With `-F none`, put the user, key and other settings on the command line
(`user@`, `-i`, `-o`). The port applies to every remote operand.
These stay refused:

- a command with no port, or an unlisted port;
- a command without `-F none` or `-F /dev/null`, with another `-F` file, or
  with more than one `-F`;
- any other loopback address, such as `127.0.0.2`, `127.1` or
  `::ffff:127.0.0.1`: your tunnel listens on `127.0.0.1` or `::1`, and the same
  port on another loopback address could belong to any program on this machine;
- an `ssh://`, `scp://`, `sftp://` or `rsync://` URL, whatever its port: OpenSSH
  reads the user part of a URL up to its first `@`, path included, so a URL can
  connect to a different host from the one it seems to name. Use `-p` or `-P`
  instead (`ssh -F none -p 1053 user@localhost`);
- a second command, or a word the shell rewrites: `$VAR`, `${...}`, `$'...'`,
  `$"..."`, a backquote or backslash, or an unquoted `*`, `?`, `[`, `~`, `#` or
  `!` (quote a bracketed address: `'[::1]'`, and write key paths out in full
  instead of `~/.ssh/...`); a `^` or `%` outside single quotes, or a word that
  starts with `@` (put a remote command such as `date +%s` in single quotes);
- a custom rule of your own with the same pattern as this built-in rule: it
  keeps refusing, because the list narrows only the built-in rule;
- an option that changes where ssh connects (`-J`, `-S`, `-W`,
  `-o ProxyCommand`, `-o Hostname`);
- any port forward: `-L`, `-R`, `-D`, `-o LocalForward`, `-o RemoteForward`,
  `-o DynamicForward`;
- an option after the host or first operand. For ssh this includes the remote
  command's own flags, so quote the remote command as one word
  (`ssh -F none -p 1053 user@localhost 'ls -la'`);
- for rsync, a second `-e`/`--rsh` or `--rsync-path`, or an option Kiro Crew
  does not know (such as `--log-file-format` or `--usermap`), because it may take
  the next word as its value;
- for rsync, a remote shell (`-e`/`--rsh`) that is not plain words separated by
  spaces: a tab, a line break or any other whitespace, a quote or a backslash in
  it refuses, because rsync splits that string on spaces only and ssh could get
  different words (write `-e 'ssh -F none -p 1053'`);
- an operand whose path, not its host, names a loopback address: in
  `user@otherhost:p@localhost:f` the host is `otherhost`.

On Windows the list has no effect: commands there run under cmd.exe or
PowerShell, which read `^`, `%VAR%`, `&` and quotes differently, so Kiro Crew
cannot tell which words ssh gets and keeps refusing as if the list were empty.
You can still add ports on a Windows machine, but they change nothing there.

Port 22 cannot be listed. Each allowed call is written to the security event log
before it runs; if that write fails, the call stays refused.
List only ports whose tunnel you started, and remove a port once you no longer use
its tunnel: while a tunnel is down, any program on this machine could listen on
that port.

The agent cannot change this list: the command refuses to run inside the agent
sandbox, the list lives in `denied_commands.json`, which the sandbox holds
read-only, and no agent tool writes it.

If the agent ever claims you denied something, that is a bug worth reporting:
the block came from the host, not from you.

## Checking your own setup

```bash
kirocrew doctor
```

The **Credentials** section reports:

- whether an AWS config or credentials file exists, and which profiles it names.
  When the host refuses to check `~/.aws` (an agent sandbox that hides it, or a
  `~/.aws` you lack permission on), it says it could not check and why, tells you
  to run `kirocrew doctor` from your own terminal or check the folder's
  permissions, and the rest of the report still runs
- whether the profile in use has a `credential_process` entry
- whether this host mounts an MCP server that vends credentials directly, which
  some managed and enterprise editions install
- on Linux, whether sandboxed agents can see your Kerberos ticket. The sandbox
  starts each agent in its own user namespace, and the kernel keeps
  `KEYRING:persistent:` and `KEYRING:user:` ticket caches per user namespace
  (`KEYRING:persistent:%{uid}` is the default on some distributions), so there
  the cache is a different, empty keyring: MCP servers that need a ticket
  report none while `klist` in your terminal shows one. A file cache works on
  both sides. Run `kinit -c FILE:/tmp/krb5cc_$(id -u)`: Kiro Crew points agents
  at that file automatically, and it is not renewed for you, so re-run it when
  the ticket expires. Or, host-wide for every user, set
  `default_ccache_name = FILE:/tmp/krb5cc_%{uid}` in the `[libdefaults]`
  section of `krb5.conf`; after that change every user runs `kinit` again. Each
  Kiro Crew process also logs this once as a warning. The row reads the
  environment of the shell `doctor` runs in, which can differ from the
  gateway's.

Nothing in that section reads a secret value, and it never fails the overall
`doctor` run — a missing AWS setup is not a Kiro Crew fault.

## Finding who was refused what

Every tool call, governance decision and dashboard or API access is recorded in
the security event log, `security_events.jsonl` in the config directory. A row
holds the time, event type, caller identity, agent, source (`dashboard`, `slack`,
`cron`, ...), operation, outcome, the resources and error text, and the hash
that chains it to the row before it. The signing key is kept outside the log
directory. `kirocrew security events` prints the newest 20 rows; the flags below
narrow them and export them.

| Flag | Keeps a row when |
|---|---|
| `--operation X`, `--outcome X`, `--source X`, `--caller X` | that field equals `X` exactly (`--caller` reads the caller identity) |
| `--since T`, `--until T` | its time is at or after `--since` and before `--until` |
| `-n N` | at most `N` rows are shown (default 20, counted after the filters) |
| `--format F` | `text` (default), `jsonl` or `csv` |
| `--out FILE` | writes a `jsonl` or `csv` export to `FILE` and `FILE.manifest.json` |

`--by-type` prints totals instead of rows: for the window and field filters given,
the count and stored bytes of each event type, most bytes first, then the total and
the oldest and newest time counted. It reads the live log and the closed segments,
is not held to the 50,000-row budget below, and writes nothing; `-n`, `--format` and
`--out` do not apply to it and each prints a warning.

Flags combine, and a row must match every field filter. A value is compared as
whole text, never as a pattern, and case matters: `--outcome Denied` finds
nothing. A time is an age (a number and `s`, `m`, `h`, `d` or `w`, such as `7d`)
or an ISO 8601 instant; one without an offset is read as UTC. An unreadable time,
or a `--since` that is not earlier than `--until`, prints an error and exits 2.
A field filter looks at the newest 50,000 rows of the window. If that budget ran
out first, standard error says it looked at the newest 50000 rows only; an
earlier `--until` reaches older rows.

### Export

`--format jsonl` writes each row as stored, one JSON object per line. `--format
csv` writes a header and one row per event in a fixed column order (`timestamp`,
`event_id`, `event_type`, `caller_identity`, `agent`, `source`, `operation`,
`tool_kind`, `outcome`, `resources`, `downstream_service`, `request_id`, `error`,
`metadata`, `prev_hash`, `entry_hash`). Control characters other than tab,
newline and carriage return are removed from CSV cells, and a cell that starts
with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading `'` so a
spreadsheet does not run it as a formula. An export holds every match, oldest
first, unless you give `-n`, which keeps the newest `N`. An unknown format prints
a warning and shows text. `--out` with `text` is ignored with a warning.

Without `--out`, the export goes to standard output and a `rows=N first=...
last=...` line goes to standard error. With `--out FILE`, two new files are
created, readable by the owner only: `FILE` and `FILE.manifest.json`. Neither is
ever overwritten. If either already exists, the command exits 1 with `could not
write FILE: it or its manifest already exists; nothing written`. Any other write
failure also exits 1 and deletes whatever it had created, so no half export is
left. The messages name the file, not its full path.

The manifest records `format`, `exported_at`, the `filters` given, `since` and
`until`, `rows`, `first_timestamp`, `last_timestamp`, `chain_hash_first`,
`chain_hash_last`, `scan_capped` and `sha256`. What each lets you check:

- `sha256` is the SHA-256 of the export file's text. `sha256sum FILE` matching it
  shows the file has not changed since the export. It is an unkeyed hash, so it
  does not stop someone who rewrites both files.
- `chain_hash_first` and `chain_hash_last` are the `entry_hash` of the first and
  last exported rows (`null` for an empty export). Compare them with the `entry_hash`
  of the same rows in the log to show the ends of the export are real log entries.
  `kirocrew security verify` checks the whole chain in the log itself. A rotated
  segment starts a new chain, so an export that spans one has ends in two chains.
- `scan_capped: true` means older matching rows were not looked at, so the
  export may be incomplete.

### Examples

```bash
kirocrew security events --outcome denied --caller dashboard:alice --since 7d -n 50
kirocrew security events --outcome denied --since 7d --format csv --out denied-week.csv
sha256sum denied-week.csv && grep '"sha256"' denied-week.csv.manifest.json
```

The first prints one caller's refusals from the last week. The second writes
every refusal from the week to a spreadsheet file plus its manifest, and the
third compares the file's hash with the manifest's.

## Adjusting the rules

Every built-in rule ships off. **Settings → Security** lets you turn individual
built-in rules on and off, move them all with **Set all rules**, and add, edit and sort your
own patterns; your own patterns apply as soon as you add them. You can also turn
a built-in rule on by hand: add its id to the `enabled_ids` list in
`denied_commands.json` in your data home. An id in that file's `disabled_ids`
list, or `"disable_all": true`, keeps a rule off even when `enabled_ids` names it.
Settings has no switch that sets `disable_all`; when an older setup left it on,
the section says so and offers a button that turns it off. Turning off a rule that overlaps
an always-on control (sensitive files, the cloud metadata address, git publishing) does not
turn that control off: it still refuses what it covers. Your own patterns are
Python-compatible regular expressions, checked with the built-in rules before a command runs.

A rule with an override card has a **scope stop** instead of a switch: Off,
Normal, Approve for me or Trust. It applies, and its card shows, in every
chat mode from Normal up to the stop (Reads counts as Normal), and a mode above
the stop answers it. A rule you turn on stops at Trust, so YOLO runs the command with
no card. **Set all rules** moves every rule that is on and has a slider at once; a rule
left off stays off, and Off turns every rule with a stop off. In the file, the stops are
the `scope` map (`{"<rule id>": "normal"}`); a rule that is on with no entry, or with
`"yolo"`, stops at Trust. The always-on floors refuse in every mode.

A few rules are held for you: wiping a disk or a home folder (`rm -rf` on a path under
`/` or `~`, `mkfs`, `dd` onto a device), a push that can reach a protected branch,
and a reverse shell. Each has a switch in place of the slider. While it is on, its row
says **Asks even in YOLO**: no mode answers its card, whatever the `scope` map says.
Under Trust or YOLO every call asks, and the card offers **Allow once** only.

Your organization's security policy can set a lowest stop for a rule, or for
every rule (`deny_rule_min_stop`), up to YOLO. The slider then shows a lock line, a
lower stop snaps up to it, and **Set all rules** raises each rule to it. Off still
turns the rule off.

See [Security model](security-model.md#denied-command-rules). When you add your own rule, fill
in the **note** field: that note is what the agent is shown when your rule fires,
instead of a raw regex it has to guess the intent of.

Two limits are deliberate:

- The agent cannot edit any of this. The files live on the sensitive-path floor,
  which is what stops a prompt-injected agent from rewriting its own ceiling.
- On a host with an enterprise governance policy, every built-in rule that
  policy pins (a `commands`-scope deny whose pattern is the rule's own regex, for
  example credential, self-protection or git-publish rules) is **pinned**: it is
  on whether or not you turned it on, and cannot be turned off, including by
  "disable all". Which rules are pinned is the
  policy's choice, and `kirocrew policy show` lists them. Your organization's
  policy composes with your settings on a tightest-wins basis.
- A rule pinned only by a governance profile applies only to the sessions bound
  to that profile. Settings → Security shows it as you set it: you can turn it on
  to deny it in every session, and once on it cannot be turned off while the
  profile still pins it. If the profile stops pinning it, the row stays listed
  as you left it, and you can turn it off.

Both are about what you may change. What the rules can *see* is a separate
limit, and the tighter one: see **What this tier cannot see** above before you
treat a pattern here as a fence.

To see the ceiling on such a host:

```bash
kirocrew policy show
kirocrew policy explain <scope> <item>
kirocrew policy explain <scope> <item> --json
kirocrew policy explain --batch checks.jsonl
```

`--json` prints the answer as one JSON object. `--batch FILE` (`-` reads stdin)
answers many checks in one run, which is how a script tests profiles kept in git:
each line is a JSON object with `scope`, `item` and optional `session_key`,
`agent` and `app` (the flags fill in what a line leaves out; other keys, such as
your expected verdict, are ignored), and each answer is one JSON line with the
request's `line` number, those inputs, and `verdict`, `profile`, `rule`, `layer`,
`reason`, `explicit_deny`, `gate_verdict` and `gate_reason`. A line it cannot
read, or an unknown scope, prints `{"line": N, "error": ...}` and the command
exits 1 at the end.

To test a profile, assert `verdict`: it answers that one scope-and-item question
the way the live gate answers each scope and item a tool call names. The gate is
looser in two places, and only for a DENIED that means "not in the allow list"
(`explicit_deny: false`): a built-in tool it knows by more than one name is let
through when each layer lists one of its names, and a call it knows is not a shell
command is refused outside its own scopes, `commands` included, only by a deny rule.
`explicit_deny: true` means a deny rule matched, which the gate refuses in every
case. `gate_verdict` ignores the scope and reads the item as a tool's display title
with no arguments (`Running: <command>`, `Reading <path>`, `mcp__<server>__<tool>`,
or a bare name checked as both a command and a tool). Neither covers the refusals in
**What is refused, and why** above, which are checked before governance.

These are CLI-only on purpose: the governed agent does not get a tool for
enumerating its own ceiling.

## Cloud commands that ask once

Separate from the rules above, Kiro Crew asks before an agent runs a cloud CLI
command that cannot be undone: deleting a stack, a bucket, a database or a
project, terminating an instance, releasing an address, and similar commands for
`aws`, `az`, `gcloud`, `gsutil`, `bq`, `oci` and `aliyun`. Nothing is refused.

- In every mode but YOLO the call waits on a card that says it is high risk
  and cannot be undone. **Allow once** runs this one call. **Reject** refuses it.
- On Trust the allow button names what your yes covers, for example **Allow for this
  session: all aws ec2 commands**. Other such commands of that service then run with no
  card in that chat and the sub-agents it starts, until the chat ends or Kiro Crew
  restarts. A command of another service, such as `aws s3`, asks once of its own.
- **Always allow** (on your own dashboard chat only) stops asking in every chat,
  at the reach you pick: **this exact command**, **this command with any arguments**
  (shown as its root, for example `gcloud compute instances delete`), or **all of these commands** (the
  whole rule). Global options such as `--region` do not change what an allow
  matches.
- YOLO never asks. Turning YOLO on while such a card waits answers it with
  **Allow once**.
- A run with nobody to ask (a cron job, the task runner, a workflow step, or a
  sub-agent one of them starts) runs the command with no card and records it in the
  security log.
- A step of a Kiro Agent workflow run, which `agent.kas_workflows` turns on, follows
  the chat that started the run, whether you or a monitor's wake-up in that chat started
  it. On Trust it asks once per service, and what you allowed there counts for the chat
  and all its steps. On YOLO it never asks. In Normal the step's own approval card asks each
  time, with the same warning.
  A run that a channel message started, or one that goes on after Kiro Crew restarted,
  asks once per service too, but what you allow there counts for that run only. A step of
  Kiro Crew's own workflows runs the command as the line above says.
- Reads (`describe`, `get`, `list`, `show`) never ask.

Manage the list in **Settings > Security > Irreversible cloud commands**: the
single commands you allowed are listed first, each with **Remove**, then the
rows you turned off, and turning one back on makes it ask again.
**Turn all off** stops every row from asking at once, after a confirm step;
you can still turn single rows back on, and **Turn all on** makes every row ask
again.
Only commands typed through a CLI are seen, also through a function or a variable the
same command line sets. SDK calls (boto3, Terraform, CDK) are not.

## Related

- [configuration.md](configuration.md) — sandbox modes and config reference
- [troubleshooting.md](troubleshooting.md) — general problems and fixes
