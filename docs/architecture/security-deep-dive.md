# Security Deep Dive

The security **architecture**: what Kiro Crew defends against, where its trust
boundaries sit, and how the layers compose. Mechanism detail (exact rule tables,
regex shapes, per-function algorithms) lives in the module specs and is linked
from here rather than restated:

- [`../system-specs/modules/security.md`](../system-specs/modules/security.md)
  is the mechanism spec for every control below.
- [`../system-specs/modules/governance.md`](../system-specs/modules/governance.md)
  is the two-level Policy ∩ Profile model.
- [`../system-specs/modules/platform-context.md`](../system-specs/modules/platform-context.md)
  is the edition seam that lets a companion ADD (never remove) deny rules.
- [`resource-protection.md`](resource-protection.md) covers the DoS/resource
  ceilings (cgroup scope, RLIMIT, file descriptors).

Counts are deliberately absent from this document. Every posture count is
derived at runtime by `security_posture_controls.py` and rendered in Settings → Security
from `GET /api/security/posture`; a number written into prose goes stale silently
while the code it describes keeps changing.

## Threat model

Kiro Crew runs an LLM agent with filesystem and shell access on the operator's own
machine. The dominant threat is **prompt injection from content the agent reads**
(web pages, repository files, Slack thread history, imported documents): text
that is data as far as the operator is concerned, but that the model may follow as
instructions. The two payloads that matter are credential exfiltration and
destructive local action.

Three properties shape every control:

1. **The model is untrusted input, not a trusted caller.** Anything the model
   chooses (a tool title, a file path, a command string) is attacker-controllable
   in the injection case. Controls therefore key on ground truth (the real
   `tool_input` command, the resolved filesystem path) and never on model-authored
   display text alone.
2. **The operator is trusted, the agent is not.** The operator may widen their
   own posture; the agent must not be able to widen it for them. That asymmetry is
   what the keystone (below) enforces.
3. **No single layer is assumed to hold.** A credential read has to defeat the OS
   sandbox, the path gate, the command gate, and output redaction; they fail in
   different ways and are not correlated.

The per-threat mitigation table (XPIA credential theft, WebSocket hijack, CSRF,
DNS rebinding, unauthenticated remote access, and the rest) is in
[`security.md` § Threat Model](../system-specs/modules/security.md).

## Trust boundaries

| Boundary | Trusted side | Untrusted side | Enforced by |
|---|---|---|---|
| Gateway process ↔ agent subprocess | Kiro Crew gateway | `kiro-cli` + every tool/MCP descendant | OS sandbox (`sandbox.py`), env scrub, cgroup scope |
| Agent tool request ↔ execution | the PreToolUse gate's decision | the tool call as the model phrased it | `hook_runtime/hook_manager.py:HookManager.on_tool_call` |
| Operator ceiling ↔ agent | keystone files under the data home | every agent read/write path | `security.is_sensitive_path` / `is_sensitive_write_path` |
| Agent output ↔ any human or external service | nothing | all agent-derived text | `redact_credentials` / `redact_exfiltration_urls` / `StreamRedactor` |
| Browser ↔ dashboard | authenticated session | any other origin or host | token auth, CSRF Origin check, Host allowlist |
| Slack workspace ↔ gateway | owner, plus `slack.shared_access` users when the owner turns it on (off by default; they act as the owner) | every other Slack sender | owner lock, `is_allowed_user` / `is_shared_user`, Enterprise Grid check |
| Telegram, Teams, Webex and Discord ↔ gateway | every identity on the channel's allow-list, for their own turns, which run the operator's tools under `agent.approval_mode`; `/yolo`, tool approvals, Trust and the owner's own sessions stay with the channel's owner | every other sender | the channel's allow-list (`allowed_user_ids` / `allowed_emails`), owner check `messaging/commands.py:is_channel_owner` |
| Remote gateway ↔ a connected computer (preview `connected_computers`) | the local user's native consent and the one folder it picked | every request the remote gateway sends | local grant store + OS fence per command (`bwrap` + seccomp on Linux; none, so unavailable, on macOS and Windows), scoped credential proof-of-possession (bearer never sent) plus nonce-bound, directional sequenced MACs on every frame after `hello` on its own connect route (exempt from the dashboard gate only while the preview is on; off, that path meets the gate and then 404s like any unserved path), and authenticated heartbeats so a relay dropping the tail cannot hold a connection open (a missed deadline interrupts, never refuses); only an authenticated `admitted` resets back-off and only an authenticated `refusal` naming an explicit end (revoked, removed, replaced, another computer) ends a grant (close codes and upgrade statuses are relay-forgeable and never read); sharing renews automatically over SSH, before or after expiry, presenting the old credential, accepted iff the device record is still active at that credential's `cgen`; Disconnect, Remove and a local Off's queued forget write the revocation on the record at once, and a dashboard logout neither accepts, revokes nor ends a connector credential (every dashboard sink refuses its audience); terminal states persist on the grant, a failed write retried while it stays stopped ([providers](../system-specs/modules/providers.md#connected-computers-handshake-and-confinement)) |

The single most important structural property: **the PreToolUse gate is
Kiro Crew's own gate, not the agent's.** Denied commands and the governance
ceiling are evaluated in `hooks.py` and are never written into a `kiro-cli` agent
JSON, so an agent config that omits or edits its own deny list cannot weaken the
ceiling.

## How the layers compose

```
Layer 5  Audit ........ SEL event log (HMAC-chained, verifiable)
Layer 4  Output ....... credential redaction + URL exfil scan + streaming redactor
Layer 3  Validation ... typed MCP tool schemas, unicode normalization, length caps
Layer 2  Command ...... denied-command rules + sensitive-bash + exfil shapes
Layer 1  Filesystem ... resolved-path gate (read block + wider write block)
Layer 0  OS sandbox ... namespace (Linux) / Seatbelt (macOS), default auto where supported

Across all layers: request auth (dashboard tokens, CSRF, Host allowlist),
                   Slack owner lock + workspace origin check,
                   governance ceiling (Policy ∩ Profile), SEL audit
```

Layers 1 through 4 are always on and are the reason Layer 0 can be optional.
Layers 1, 2 and the governance ceiling all evaluate at the same chokepoint
(`on_tool_call`), in a fixed order that matters: sensitive-path and deny checks
run **before** any auto-approve or trust fast-path, so a user trust decision or an
active YOLO grant can never route around a hard deny.

## Layer 0: OS-level sandbox (`sandbox.py`)

Confines the `kiro-cli` subprocess tree with platform-native isolation, hiding
credential directories by bind-mount (Linux user + mount namespaces) or file-read
denial (macOS Seatbelt), and scrubbing credential-bearing environment variables
on the way in. Windows has no Kiro Crew OS wrapper, so positively identified
official Kiro CLI spawns delegate to the CLI's built-in sandbox; their environment
is scrubbed by the parent before spawn. The parent gateway process is unaffected.

**`agent.sandbox` defaults to `"auto"`** (OS-level isolation at the `standard`
tier); `"strict"` is the opt-in that also masks the workflow credential stores,
and `"off"` defers isolation. The enum, its lifecycle and the per-tier masks are
specified once in
[security](../system-specs/modules/security.md#sandbox-modes). The rationale for
the split: standard keeps git-over-SSH and `credential_process` working, strict
trades that for hiding the stores from every subprocess.

`wrap_argv`'s internal tier vocabulary is wider than the config enum: `standard`
(what `auto` resolves to), `cc`, `strict` and `off`. `cc` and the `standard`
spelling are reached by internal callers and by the governance `sandbox.min_level`
ordinal floor
(`_ORDINAL_SCALES["sandbox"] = ("off", "standard", "cc", "strict")`), which clamps
a requested mode **up** before resolution, so an LTS floor confines even a
`mode="off"` call. Those two are not values an operator writes into `agent.sandbox`.
Per-tier hidden paths, the empirical backend probes, the nested-passthrough rule
and the fail-closed/fail-open flags are specified in
[`security.md` § OS-Level Sandbox](../system-specs/modules/security.md).

Two properties are load-bearing at the architecture level:

- **Failure is refusal, not degradation.** With no sandbox backend available and
  a mode other than `off`, `wrap_argv` raises rather than spawning unconfined.
  Running unconfined is permitted by an explicit opt-in
  (`agent.sandbox_allow_unsandboxed_exec=true`) or, on a platform with no
  installable backend, by that platform's default;
  a separate flag (`agent.sandbox_allow_no_isolation`) only demotes the warning's
  log level and does not permit execution. The opt-in's default is
  **platform-dependent** — allow on Windows, where no user namespace, no
  `sandbox-exec` and nothing installable can ever satisfy the check, and
  fail-closed everywhere else, where a missing backend is broken or one AppArmor
  profile away from working and the guidance names that profile. The cost is
  stated rather than glossed: on Windows this removes a deny-by-default
  authorization. A declared `false` outranks the platform default in both
  directions, a governance `sandbox.min_level` floor outranks the declaration,
  and every unconfined spawn is SEL-audited `unconfined` naming the permitting
  party — the platform grant has no config file standing as its record.
  `kirocrew setup` still asks, in the direction that matches the default: the
  opt-IN where it is fail-closed, and the exposure stated plus the opt-OUT where
  it is allow, writing nothing on a decline so the host stays undeclared.
- **Windows Kiro delegation is not a global fail-open.** `is_kiro_cli=True` from a
  reviewed official-Kiro spawn site delegates directly to Kiro's built-in sandbox
  before backend probing. A Kiro-looking filename is insufficient on Windows.
  Third-party ACP backends, scripts, hooks and other subprocesses still take the
  normal no-backend refusal and require the explicit opt-in above.
- **Delegation is audited, never silent.** When `kiro-cli`'s internal sandbox owns
  isolation for a spawn, the decision is config-driven (never a reaction to a wrap
  failure), logged once per process, and SEL-audited on an audit-or-deny basis: if
  the audit cannot be written, the delegation is refused. Kiro Crew's own Seatbelt
  takes the spawn on macOS; Windows returns to its no-backend fail-closed policy.

**The crew-home masks do NOT apply on the delegated path, and that is a stated
residual rather than an oversight.** Kiro Crew's built-in HIDDEN leaves — the
credential homes, `.env`, `live_target.json`, `inbound-spool`, `whatsapp`,
`tasks`, `scratch` — are applied by Kiro Crew's OWN launcher (bind mounts on
Linux, Seatbelt on macOS). A delegated spawn returns before that launcher runs
(`wrap_argv` → `_delegate_to_kiro_internal_sandbox`), so inside a delegated child
a shell can open any of them. The residual is the same for every leaf and is not
specific to any one of them; only the caller-supplied `extra_hidden_dirs` /
`extra_visible_dirs` / `extra_writable_dirs` / `extra_expose_files` disable
delegation, because those are the restrictions a caller asked for explicitly and
the delegated sandbox cannot prove it enforces. Member memory does not add
another sandbox delegation restriction.

Extending the same test to the built-in leaves is the obvious remedy and it is the
WRONG one: on Windows every first-party kiro-cli spawn would fall to the
no-backend path, which is unconfined — strictly worse than a delegated sandbox
that happens not to mask the crew home. So the coherent fix is at the delegation
layer (teach the delegated sandbox the leaf set, or refuse the leaves' contents at
a boundary the delegated child still crosses), not at the mask list. Until then,
Layers 1, 2 and 4 are what cover these paths on those two platforms, and a NEW
leaf inherits exactly this residual: adding one strictly improves Linux and
non-delegated macOS, and changes nothing on the delegated paths.

**Launcher shims are deliberately not bypassed on the delegated path.** On that
path the shim is part of `kiro-cli`'s own sandbox mechanism, so resolving past it
would defeat the delegated layer. Where an edition needs a managed launcher
replaced with the executable it ultimately invokes, that goes through the
`PlatformContext.agent_executable` resolver, whose result is always placed
*inside* the same namespace/Seatbelt wrapper. The capability probe never runs an
edition-resolved or user-writable target; it runs a fixed trusted system binary.

### Why the default is defensible

The sandbox is the only optional layer, so the credential-read threat has to be
described honestly for the tier it runs at:

- A tool read of `~/.aws` or `~/.ssh` is refused by the resolved-path gate
  (Layer 1), which follows symlinks before deciding.
- A shell command is **not** path-matched (Layer 2). The command gate denies
  the environment-variable, SDK and exfiltration shapes (`env | grep AWS_`,
  `boto3 ... get_credentials()`, `curl -d @~/.aws/credentials`), but
  `is_sensitive_bash_command` deliberately matches no paths: a text matcher
  cannot hold against `python -c open(...)`, `awk`, a variable or a `cd`, and
  every spelling it did close denied ordinary commands whenever the fenced
  spelling appeared as data. The path regexes were removed for that reason,
  and the recovered command of a sandboxed shell is exempt from the
  path tier. The enforcement point for a shell's `open()` is the OS
  sandbox.
- The OS sandbox's **default `standard` tier leaves `~/.aws`, `~/.ssh` and
  `~/.kube` visible** (`sandbox._STANDARD_DIRS` omits them on purpose) so the
  `aws` CLI, boto3 `credential_process`, git-over-SSH and `kubectl` work inside
  the agent. So under the shipped default a shell read such as
  `cat ~/.aws/credentials` succeeds — a read-only command auto-approves, and no
  layer above the sandbox fences the path. `agent.sandbox="strict"` is the
  opt-in tier that masks those directories (Linux bind mount, macOS Seatbelt
  deny), at the cost of those same tools inside the agent; it does not tighten a
  spawn Kiro Crew does not wrap (Windows, or a macOS spawn delegated to
  kiro-cli's internal sandbox).
- Anything that still reaches tool output is caught by redaction (Layer 4) before
  it reaches a human or an external service — but that boundary is the human
  and the wire, not the model's context.

Changing the default tier is the wrong fix for that gap: it trades every
operator's credential tooling for the subset who want the fence, silently, on
upgrade. The tier is the operator's to tighten (`agent.sandbox="strict"`), and
this document names what the default leaves open so that choice is informed.

`SSH_AUTH_SOCK` is kept for an agent spawn whose tier leaves `~/.ssh` readable
(`off`, `standard`, `cc`) and whose harness mask does not hide it, so the
agent can use the operator's ssh-agent there, including a forwarded one. Under
`strict`, or a harness mask over `~/.ssh`, it is scrubbed unless the operator
records consent in the keystone leaf `ssh_auth_sock_consent.json`. A shared MCP
gateway backend never gets it unless the operator names that backend in the
same leaf (`mcp_gateway_backends`), and then only the socket the gateway was
started with.

To grant that consent, the dashboard owner presses **Allow** in Settings →
Security → SSH agent; the owner-gated `POST /api/ssh-agent/consent` writes the
leaf, the same one-step shape as the paid-AWS consent, and **Stop allowing SSH agent**
is its `DELETE`. Writing `{"enabled": true}` to `<config_dir>/ssh_auth_sock_consent.json`
from a terminal outside Kiro Crew works the same way. Either way the next agent
that starts picks it up; sessions already running keep the environment they
started with. It applies to every agent whose
sandbox hides `~/.ssh`. When a spawn starts without the socket for lack of this
consent, the gateway log carries one warning per harness that names the file and
this remedy, and `kirocrew doctor` lists those harnesses under Sandbox.

The forward hands over a path, so the socket must also be reachable inside the
child's sandbox. A harness whose mask hides `~/.ssh` (Pi, for example) also sees
the data home's `run/` as empty (`_CREW_CHILD_WITHHELD_LEAVES` keeps it masked
for the gateway secret), and `strict` masks `~/.ssh` for every agent it wraps.
`run/` is hidden only from the harnesses with that credential mask, while
`strict` on its own hides `~/.ssh`. On Linux a socket or symlink placed under a
directory the agent's sandbox hides is absent there, so ssh finds no agent and
fails with `Permission denied (publickey)`. The answer is a socket outside the
hidden directories, never exposing `run/`. The socket `ssh-agent` creates by
default depends on the OpenSSH version: before 10.1 it is `/tmp/ssh-*/agent.*`,
which works; from 10.1 it is under `~/.ssh/agent/`, which these masks hide, so
start the agent on an explicit path outside them (`ssh-agent -a <path>`, for
example under `/run/user/<uid>/`) or with `ssh-agent -T`.

A Kerberos `KEYRING:persistent:` or `KEYRING:user:` ticket cache does not
cross into the sandbox: the Linux launcher enters a new user namespace, and the
kernel keeps those keyrings per user namespace, so the child resolves an empty
keyring of the same name. `env.resolve_krb5_ccname` points children at a
uid-owned `/tmp/krb5cc_<uid>` (or `/tmp/krb5cc_<user>`) FILE cache when one
exists; when none does and the cache a child would use is one of those keyring
kinds, it logs one warning per process and `kirocrew doctor` prints an advisory
Credentials row naming the remedy. The check opens only regular files (and
lists the directories `includedir` names), and no ticket is copied or moved
across the boundary.

## Layer 1: Filesystem gate (`security/` package + `hooks.py`)

`is_sensitive_path()` is the shared read+write block, and
`is_sensitive_write_path()` is its strict superset: it adds paths that stay
readable but must not be modified by an agent tool (the data home's `config.json`
/ `config.local.json`, which carry resource ceilings, and the data-home migration
marker, whose mere presence is a trust signal). Path matching checks the fully
symlink-resolved target as well as the lexically normalized and raw forms, so a
workspace symlink into a blocked directory is refused through the link.

`hooks.safe_read_file()` is the guarded read used by Kiro Crew's own non-tool file
access. It lives in `hook_runtime/safe_reads.py` and `hooks.py` re-exports it. It
re-checks the resolved target and then opens the canonical path through
`jsonl_util.open_regular_nofollow` (`O_NOFOLLOW`), which closes the TOCTOU window
where the final component is swapped for a symlink after the check. The open
carries `max_bytes=MAX_FILE_BYTES`, charged against every read, so a file over the
cap, or one that grows past it after the open, is refused with `EFBIG`.

The text, byte and prefix readers also check the opened descriptor before consuming
content. They require a regular file, a kernel-reported path matching the canonical
name validated before opening, and a non-sensitive target. An unavailable path
witness or an ancestor-directory swap refuses the read and closes the descriptor.
The name comparison does not resolve the original path again. Benign links already
resolved during validation and arbitrary authorized non-sensitive files remain
readable; this does not replace the separate hardlink and root restrictions of
the stricter `safe_read_file_bytes_nolink()` reader, which performs the same witness
check even without a root argument. The identity-allowlist reader retains its
opened-inode authorization. These readers, the media-copy reader, fixed-path
internal sensitive reads and export descriptor admission request nonblocking
POSIX opens so a FIFO cannot stall before the regular-file check. They do not
promise a content snapshot against an external writer modifying the same inode
in place.

### The keystone: the agent cannot read or rewrite its own ceiling

The governance trust root (`security_policy.json`, `profiles/`,
`admission_policy.json`), the denied-command opt-out state
(`denied_commands.json`), the SEL HMAC key and event log, the dashboard token
signing key, the App Kit registry trust grants (`registry_trust.json`, see
[app-kit-platform](../system-specs/modules/app-kit-platform.md)), and the channel
credential `.env` all sit on the read+write block.
This is a single mechanism with an outsized consequence: it is what makes the
enterprise ceiling **un-disableable from inside the agent**. An agent that could
read these could forge tokens or impersonate internal callers; one that could
write them could set `disable_all: true` and neuter the deny gate after a
restart. Every legitimate reader and writer opens these paths directly rather
than through the shared gate, so real functionality is unaffected.

That block is the file-tool path, and at the OS layer the SEL HMAC key
(`trust/sel_hmac.key`) and the event log it signs are `VISIBLE`, not hidden:
in-sandbox code reads the key to verify signed session mappings and the
in-sandbox MCP servers append to the log, so a sandboxed shell reaches both
through an `open()` the tool gate never sees. The key has no OS fence
(`AGENTS.md` carries this residual); only an enforced harness's credential
mask withholds it from that harness's child. Closing it means moving the
in-sandbox readers behind the gateway so the leaf can become `HIDDEN`
([#11988](https://github.com/kirodotdev/KiroCrew/issues/11988)), never another
command matcher.

**On Windows, an unconfined harness meets this block at the tool gate alone.**
Windows has no Kiro Crew OS sandbox, and a shell command is not path-matched
(Layer 2), so the shell of a harness that runs unconfined there (KAS, the
default, among them) can open these files as the owner can. The Windows harness
mask covers Codex, OpenCode and Copilot CLI. The opt-ins that narrow this are in
[windows-install](../guides/windows-install.md#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in).

Each leaf is registered under every known data-home prefix, so a not-yet-migrated
legacy home is fenced identically to the current `~/.kiro/crew`.

### Member memory routing and path guidance

Memory V2 assigns one stable member to one managed SQLite store. It separates
learning ownership rather than promising that same-host agents cannot read each
other's files. Member-specific OS views, hardlink scans, process ancestry proofs,
HMAC capabilities and duplicate protected grants are not part of this contract.
The host sandbox, credentials, HTTP/MCP authentication, owner/app permissions,
audit integrity and mandatory enterprise rules retain their independent duties.

Built-in file tools continue to guard `memory_stores/` against accidental raw
access and database/sidecar writes. Globbed project instructions skip managed
memory state. Ordinary Linux and macOS sandbox rules expose the named-store root
read-only: built-in writes run in the gateway, so sandboxed code needs no direct
write access. Linux prepares an absent root as an empty directory for its mount;
this creates no database or member configuration. Reads remain possible across
members. This is write integrity where the ordinary sandbox is active, not a
same-host confidentiality or universal integrity guarantee. Sandbox-off execution,
external host tools and pre-existing writable aliases remain outside that rule.
Existing named V1 root links remain supported; the Global V1 paths are unchanged.

Authenticated internal memory calls capture the session's canonical execution
record once and carry that binding into background work. An unknown member or
unavailable selected database never falls back to Global. Templates and projects
do not change ownership. Explicit cross-member delegation uses the target's
existing store and the normal delegation permissions. It does not copy learning.

The dashboard's explicit `?store=` parameter remains owner-only. The middleware's
user claim is distinct from internal transport authentication and from app-token
scope; a bound memory tool does not acquire owner privileges. Local owner-token
bootstrap still requires positive host provenance or a live backend launched by
this gateway. Its OS identity checks remain shared host authorization, independent
of which member stores exist. On Linux, a CLI peer in a different user or mount
namespace is refused unless it is a live application backend tracked by this
gateway. This intentional owner-token bootstrap restriction applies even with no
members;
cross-namespace CLI login from containers, Snap or Flatpak is not claimed as
verified.

Trusted storage APIs validate the selected database's member/store identity and
use SQLite transactions. The injection audit reads each member's SQLite lessons
and labels findings by store; V2 has no writable JSONL learning fallback. Global
V1 keeps its existing Markdown/JSONL behavior. See
[security](../system-specs/modules/security.md#member-memory-boundaries) and
[memory](../system-specs/modules/memory-skills-hooks.md) for the detailed contract.

### Audited internal carve-out

`safe_read_file_internal(read_id)` (in `hook_runtime/internal_reads.py`, re-exported
by `hooks.py`) permits a small hardcoded allowlist of
system-internal reads of otherwise-sensitive paths. It re-verifies
`is_sensitive_path()` (a path that has stopped being sensitive means the
configuration drifted, so it refuses rather than silently widening), opens with
`O_NOFOLLOW` on a single descriptor, SEL-audits every outcome, and fails closed:
a `success` whose audit cannot be persisted returns `None`, because a log warning
is not an audit event and the carve-out's validity depends on every successful
read producing one. `read_id` is never constructed from untrusted input.

## Layer 2: Command gate (`security/` package + `hooks.py`)

Three independent checks run on every shell-bearing tool call, each against the
model's title **and** the raw command:

- **Denied-command rules** (`BUILTIN_DENIED_RULES`): first-class
  `DeniedCommandRule` records (stable `id`, regex `pattern`, `category`,
  human `description`, optional agent-facing refusal `note`) covering
  credential exfiltration, destructive infrastructure and data operations,
  publishing to a protected branch, and self-protection (the agent disabling
  Kiro Crew or minting its own dashboard token). Default-ON, user-configurable from Settings → Security; the governance
  `commands` scope is the enterprise force-pin that cannot be opted out of
  (tightest-wins).
- **Sensitive-bash detection** (`is_sensitive_bash_command`): refuses commands
  that reach the cloud metadata endpoint under any IP encoding or dump credential
  environment variables (`env | grep`, `printenv`, `declare -p` and their kin),
  after a size ceiling. It deliberately matches **no paths** in command text:
  the credential stores are the OS sandbox's to hide (the default `standard`
  tier leaves `~/.aws`/`~/.ssh`/`~/.kube` visible; `strict` masks them), and
  `is_sensitive_path()` fences every resolved path a file tool opens.
- **Exfiltration shapes** (`audit_bash_exfiltration`): data-egress and
  reverse-shell forms, narrowly scoped so it can be a hard deny at the gate
  without blocking benign local commands.

**The exfiltration-shape check is defence in depth, not a boundary.** It
matches flags and command forms, so it cannot close every way a client that
talks to a remote service, such as `gh`, can send local bytes; each flag it
added would also refuse ordinary use of that client. What keeps a credential
store out of a shell's reach is the OS sandbox (Layer 0) at a tier that masks
it, on a spawn Kiro Crew wraps: Kiro Crew's own secret stores are hidden in
every tier, while `~/.aws`, `~/.kube` and the `gh` config are masked under
`strict` but not by the default `standard` tier (the per-tier lists
in `sandbox_tiers.py`; `security/paths.py::sandbox_credential_targets` is the
matching set for the adapter-harness and Claude deny lists). Output redaction
(Layer 4) covers credential text that reaches a human or an external service
through tool output; it does not see bytes a subprocess sends itself. A command
that sends local bytes past this check is a gap in an extra layer, and closing
it for credentials is the sandbox tier's job, not a longer flag list.

`SUSPICIOUS_BASH_PATTERNS` / `audit_bash_command()` are a **separate, advisory**
surface: they back the `kirocrew security audit` history scan and the posture
count, and are not enforced at the gate. The gate enforces the narrower checks
above. Conflating the two is the historical error here, so keep the distinction
explicit.

Rule-table contents, the two-pass whole-string/per-segment evaluation, the
verb-anchored git-publish detector, the protected-branch and force-push
semantics, the argv-structural self-protection floor, and the linear-time
ReDoS-safe matcher are all specified in
[`security.md` § Denied Commands](../system-specs/modules/security.md).

Every denial emits a `deny_event` SEL record; an exception grant emits
`deny_exception` fail-closed (if the audit cannot be written, the exception is not
granted).

## Layer 3: Input validation (`validation.py`)

Every Kiro Crew-owned MCP tool call is checked against a declarative
`FieldSpec` + `ToolSchema` before the handler sees it: NFC unicode normalization with hidden-character
stripping (control, format and surrogate code points, preserving `\n`/`\r`/`\t`
plus the four shaping marks in `_ALLOWED_FORMAT` when they sit next to non-ASCII
text; private-use code points are deliberately kept, because Nerd Font and
terminal-theme icon glyphs live there and are visible to a reader, so they cannot
hide a credential from one), enum allow-lists, regex patterns for identifiers,
range checks, unknown-field rejection, tiered length caps (`MAX_TOOL_NAME_LEN` 256,
`MAX_SHORT_STRING` 500, `MAX_MEDIUM_STRING` 5 000, `MAX_LONG_STRING` 50 000, and
the field-specific `MAX_CRON_MESSAGE` 50 000 for the cron `message` — a task
prompt, enforced on the MCP schemas, both REST cron endpoints, and the
`CronService` persistence chokepoint), and
response truncation at `MAX_RESPONSE_LEN` (100 000 chars) so unbounded tool output
cannot be a DoS vector.

The schema count is a runtime-derived posture value (`tool_schemas` in
`security_posture_controls.py`), surfaced in Settings; it is not stated here.

## Layer 4: Output redaction

Redaction runs at **every** boundary where agent-derived output reaches a human or
an external service. The authoritative list is the `redaction_paths` control in
`security_posture_controls.py`, whose registry is kept honest by an omission-detecting
test: every redactor call site in the package must be either a registered sink or
on an explicit non-egress allowlist, so a new egress path cannot be added without
someone deciding which bucket it belongs in.

The memory recovery, record editor, and member recall/copy APIs each register
their own output boundary. Their response fields pass through the shared
credential redaction, inside URLs too, before reaching the dashboard or MCP caller.

- `redact_credentials()` masks what the rule table decides is a credential; a value
  no table row reads stays as written. The table
  (`security/redaction_structured/`) reads vendor tokens by published format
  (checksums where published; Telegram and Discord bot tokens, npm and PyPI tokens
  and OpenAI `sk-proj-` keys among them), `Authorization: Bearer` values, the
  value of a `token` URL parameter, private-key blocks, signed JWTs, a cloud secret key
  beside its key ID or after its label, session tokens after their label,
  passwords in URL userinfo, Basic-auth and API-key header values, session cookies,
  labelled values such as `password=`, credential-type URL parameters, webhook URL
  secrets, and base64 or hex runs that decode to one of these. It never masks an
  identifier (a cloud access key ID, an account ID, an ARN, a request id, a UUID, a
  git object name), a documentation example key, a public certificate or SSH key,
  an image data URI, an OAuth `code` or `state`, an unsigned JWT or a token that
  fails its format check, and it does not guess a secret from a run's entropy.

  Only the value is replaced: the label, header name, URL scheme, host, path and
  other parameters stay, so `{"Authorization": "Bearer <tok>"}` becomes
  `{"Authorization": "Bearer [REDACTED: credential]"}`.
- `redact_exfiltration_urls()` masks the credential values inside a URL the same
  way and leaves the rest of the URL as written; a URL is never replaced whole.
  `scan_exfiltration_urls()` is a request-blocking decision: it judges the payload
  of a URL in a command. A credential in a URL is an unconditional floor; long
  query strings, base64 blobs and heavy URL-encoding are heuristics, and a flagged
  URL refuses the request. Some destinations get narrower treatment: a valid S3
  presigned URL is exempt; the ACP OAuth banner path spares standard OAuth
  parameters at approved authorization endpoints; Kiro Crew's own Slack app-create
  link keeps only its alias under the heuristics; and a companion's exact hosts
  skip only the length and base64 heuristics. The credential checks still run on
  those last two. The dashboard never loads a remote markdown image on its own: it
  draws a click-to-load placeholder.
- The owner's one setting (Settings → Security → Redaction) turns credential
  redaction on or off on the output paths that open a seam (chat, the saved
  transcript, channel egress, the conversation replayed into the agent's prompt,
  the log-record filter) and in the owner's Files view. It is off by default; a
  host whose policy governs any scope keeps it on unless the top policy tier names
  `capabilities.credential_redaction_off`. Every blocking gate, and every
  redaction call outside a seam, redacts whichever way it is set.
- `redact()` composes both in order for a single call site.
- `StreamRedactor` handles the case per-chunk redaction structurally cannot: a
  credential split across a streaming boundary, where neither fragment matches on
  its own. It withholds the trailing run of credential-class characters until a
  non-credential terminator arrives or the stream ends, emitting only the
  confirmed-safe prefix, with a bounded hold-back so latency and memory stay
  bounded on a pathologically long unbroken run. The dashboard lets one kind of
  held run go at once: a plain word ending a sentence, which no later text can
  make part of a credential (security.md, "When the dashboard lets a held tail
  go").

Two ordering rules generalize beyond this layer and are worth stating once:
**screen after decode, not before** (screening an encoded form and then writing
the decoded value makes every escape a bypass), and **redact before truncate**
(truncating first can slice a credential so neither fragment matches).

## Layer 5: Audit (SEL)

The Security Event Log is append-only and HMAC-chained, so tampering is
detectable rather than merely discouraged; `GET /api/sel/verify` reports the
chain's integrity and `GET /api/sel/events` returns recent records to the
dashboard OWNER alone -- the rows name the resources a decision was about, and a
dashboard session is not by itself the owner, so any other caller is refused and
the refusal is audited. Every event
carries a `source` inferred from the session key (`sel._infer_source`, published
via `sel.audit_sources()`), and a call site may stamp a more specific source, so
the inferred set is a floor rather than a total.

The audit log is itself a user-facing, *durable* surface: string fields are
redacted before they are written or forwarded. A leak into the SEL persists in a
way a response body does not. See
[`../system-specs/modules/sel.md`](../system-specs/modules/sel.md).

Several security decisions are audit-or-deny rather than best-effort: a sandbox
delegation, a deny exception, and an internal sensitive read all refuse to
proceed when their audit cannot be written. The one documented exception is the
nested-sandbox passthrough, which has no safe alternative (the kernel denies a
re-wrap by design) and would otherwise couple every in-sandbox spawn to SEL
health; it logs loudly and proceeds, still confined by the outer boundary.

That exception has one carve-out, and only one: a **cron script child** whose
audit write fails with `ENOSYS`. That errno means the child inherited a seccomp
filter from a sandbox torn down underneath it, so it can neither audit nor
persist anything it goes on to do, and nobody is watching it -- its parent
records the run as ok either way. Such a child refuses instead of proceeding
(`sandbox.refuse_unaudited_on_dead_fs`, gated on a marker the cron launcher puts
in the child's environment AND on that errno). The child's own tool-call audit
(`ScriptContext._audit_tool_call`) writes synchronously for the same reason, so
its `ENOSYS` reaches the same refusal. The launcher also probes the data home
again after the script body, before it prints any non-error status, and the
parent treats every non-zero child exit as a failure, so a teardown during the
run cannot be recorded as ok. Everything else, including the
gateway's own spawns and any other audit failure, keeps the log-and-proceed
posture above. `test_sandbox_cron_child_audit.py` pins both halves.

The converse rule covers refusals, and it runs the other way: **a denial's audit
is best-effort**. Once a guard has refused -- a sensitive canonical target, a
project directory inside a protected tree -- the refusal already stands on its
own, so a failed SEL write must never be allowed to turn it into permission.
Denial sites therefore pass no `critical=True` and degrade to a WARNING naming
the operation, because for some surfaces the refusal is the process's first SEL
use and an unwritable log would otherwise abort the caller on exactly the hostile
path the guard exists to handle. `agent_discovery._audit_denied` is the pattern;
`test_agent_spec_hardened_reads.py` pins that every denial path in that module
keeps its never-raise promise under a broken SEL.

Best-effort does not excuse the row's absence when SEL is healthy, which is the
other half of the rule. Every refusal path emits one, and the caller names itself
through `operation`/`source` so the trail attributes the probe to the request
that made it rather than to the helper that caught it; a call-site ratchet
enumerates those labels so a new caller cannot land silently behind the callee's
defaults. A refusal that emits no audit call at all is the defect this rule
names. A refusal whose audit call failed is the rule working.

## Governance: the enterprise ceiling

Governance is a second, orthogonal axis to the layers above:
`effective = POLICY ∩ PROFILE`, tightest-wins. Level 1 POLICY is loaded at boot
from the trust-root path and is never merged from `config.json`; Level 2 PROFILE
is a per-surface, narrow-only ceiling. Both are enforced at Kiro Crew's own
PreToolUse gate, which is what lets a policy deny a tool or MCP call **even when
the `kiro-cli` agent config granted it**.

Architecturally the important properties are that the evaluator is
scope-name-agnostic (adding a scope is a `SCOPE_CATALOG` data change, never an
evaluator edit), that governance runs before the auto-approve path so it cannot be
bypassed by a trust decision, and that its trust-root files are on the keystone
floor so the agent cannot read or rewrite its own ceiling. Archetypes,
composition algebra, scope boundaries and the signed-policy authenticity model
are in [`../system-specs/modules/governance.md`](../system-specs/modules/governance.md).

**Computer use is deliberately not governed.** It is one operator opt-in on a
keystone file, with refusals enforced in band on the tool dispatch path rather
than at the fail-open PreToolUse gate. See
[`../system-specs/modules/computer-use.md`](../system-specs/modules/computer-use.md).

## Authentication and authorization

### Dashboard requests

HMAC-signed tokens with dual expiry: a short link-click window
(`LINK_WINDOW_SECS`, 5 minutes) and a longer cookie session TTL capped at
`MAX_SESSION_TTL_SECS` (20 hours), IP-pinned on first use. Every request requires
a valid token, with a small set of deliberate, secret-free exceptions: static
assets and same-origin vendored JS (the SPA and sandboxed-iframe bootstrap), the
local-bootstrap endpoints that authenticate with a loopback peer plus a
filesystem secret, the three liveness probes, and self-authenticating external
webhooks that validate their own signatures.

Supporting controls: per-session logout via a cookie nonce recorded in a revoked
set (so one session is revoked without affecting others); app tokens confined to
their manifest-declared API allowlist, deny-by-default even on internal paths; a
path-restricted refresh cookie so the app self-recovers after access-cookie
expiry; and the `Secure` cookie attribute when the gateway is behind TLS.

### CSRF and DNS rebinding are two different barriers

Origin/Referer validation covers state-changing methods. The `Host`-header
allowlist runs on **every** method, because GET-based exfiltration is the
DNS-rebinding payload, and it deliberately does **not** trust a loopback
`request.remote`: a rebound request *is* loopback at the socket while its `Host`
carries the attacker's domain. Both derive their allowlists from one source
(`check_origin` / `check_host` over `allowed_origins`, plus a canonical-loopback
floor from `build_allowed_hosts`) so the two layers cannot drift. Host validation
is deny-by-default (an empty `allowed_origins` denies, never fails open) and
rejects with 403 plus a SEL event. The sole exemption is the three liveness
probes, whose handlers compensate by stripping build-identity fields unless the
caller is direct-local, so a rebound request learns only the liveness bit.

A Crew API (`/v1/`) request that sends `Authorization: Bearer` and no access or
refresh cookie skips the Origin check: a page on another site cannot set that
header, and token auth judges the request by the bearer alone, never a cookie.
So an app server on another machine behind an authenticated ingress, which sends
no `Origin`, is judged by its token. A request with a session cookie keeps the
Origin check whether or not it also sends a bearer, and `/api/` is unchanged.
So does a request on the direct tailnet listener or the SSM listener, or one a
relay delivered: those paths admit by their own identity, not by the bearer.

### Slack

Deny-by-default owner lock: socket mode refuses to connect without an owner id,
and event handling rejects messages when it is missing. Trust and YOLO buttons
are DM-gated and suppressed in group channels, with a non-owner receiving an
ephemeral rejection.

Slack messages are processed **inline** and reach the agent directly, gated by
`is_allowed_user` and the workspace origin check. There is no challenge-and-
redirect interception; `send_channel_challenge()` does not exist and must not be
reintroduced on an upstream sync. The generic signed-token helpers remain and
back the explicit `/kirocrew dashboard` link command.

Enterprise Grid validation is a two-layer, **default-open** control: with no
`slack.allowed_enterprise_ids` configured, every reachable workspace is allowed.
`auth.test` caches the workspace `team_id` (plus the org-level enterprise id on
Grid) at startup, and each inbound event's `team` is compared against the cached
allowlist. A governance `channels.posture` policy is the agent-unweakenable
ceiling on top of the operator-editable config allowlist. A corrupt `config.json`
does not reopen the control: because `KiroCrewConfig.load()` degrades a torn
config to defaults rather than raising, the module positively detects that case (a
config file that exists but does not parse) and fails CLOSED, keeping the allowlist
enforced and admitting NO origin -- not even the just-validated workspace,
since which authenticated workspace is allowed is exactly what the unreadable
allowlist would have decided -- rather than reverting to default-open.

### Interactive trust escalation

Dashboard tool approvals offer four decisions, in widening scope: `trust_command`
(this exact command, session-scoped), `trust_base` (the base command glob, e.g.
`ls *`, plus the bare binary, session-scoped), `trust_reads` (read-only bash for
the slot, plus Kiro Crew's own read-only MCP tools -- `@kirocrew-core/memory_recall`
and the rest of the closed `hooks._FIRST_PARTY_READ_ONLY_MCP_TOOLS` set, matched on
the trusted `(server, tool)` identity the transport stamped, never on the title; every
other MCP call still prompts), and `trust` (all tools for the slot). `yolo` is the
global escalation.

`trust_command` and `trust_base` can also be timed. The chat approval prompt
offers each one for an hour or for the rest of the user's day, beside the grant
that lasts for the chat. The request carries `ttl_seconds`, a whole number from 1
to 86400; any other value, or a lifetime on any other decision, is refused with
no grant recorded and the call still pending. A timed grant is kept on the chat's
slot in its own store, apart from the chat-long patterns, so no other writer of
those patterns can end or extend it. Its deadline is held on both the wall clock
and the monotonic clock and checked at decision time: a grant is dropped before
matching once either deadline passes, so neither a suspended host nor a clock
set backwards stretches it, and the next matching call prompts again. An
approval that rests on a timed grant carries that grant's deadline down to the
transport, which checks it once more under its write lock, after its own
security-floor check and right before it writes the answer: if the deadline has
passed, nothing is written, the request stays pending, and the user is asked. An
approval with no timed grant behind it carries no deadline and is answered as
before. A timed grant stays on the chat
that made it and, like every per-slot grant, is gone after a restart.

The security-relevant property is what the pattern is derived from: the **actual
command in `tool_input`**, not the model-authored display title. Trust patterns
are per-slot fnmatch globs; a multi-command title yields one pattern per binary.
Trust never outranks a deny: the gate's deny and governance checks run before the
trust and auto-approve paths.

### Auto-approve (YOLO) has one duration

Auto-approve is time-bounded by a **single** duration shared by every ad-hoc
surface (`agent.yolo_duration`, default `6h`, hard ceiling 24 h, or
`until_shutdown` for a grant with no timed expiry that lasts until the user
stops Kiro Crew). Any other exit keeps an ad-hoc grant with its original expiry,
from a signed record in a sandbox-masked directory, bounded by the ceiling in
force at the restore ([security](../system-specs/modules/security.md), "Grants
kept across an exit the user did not choose"). There are deliberately no per-surface TTLs: giving the same grant a
different lifetime depending on which surface enabled it is unpredictable for the
operator without buying any security.

The duration is the one limit on a live grant's reach. In every kind of session (the
owner's chat, a conductor, a worker, a Bot, a job's wake, a loop, a sub-agent, a
workflow's step, a cron run) neither YOLO nor Trust shows a card for an ordinary tool, a browser operation or
the AWS access tool. Trust shows one card a session for a dangerous cloud command (per
CLI and service), a kind of denied command and a held Bot limit; YOLO shows none for
these. A deny rule held for a person (a disk or home wipe, a refused protected-branch
push, a reverse shell) shows its card on every call under both; a new limit beyond that
(a held rule id in a category already held, or a scope check that closes a leak to a
caller the decision does not name, is within it) needs a decision entry that supersedes
[2026-12-21](../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)
([security](../system-specs/modules/security.md), "What Trust and YOLO ask, in every
kind of session"; AUTOSDE rule `yolo-and-trust-stay-unbound`).

The duration is resolved from live config at activation time, so a value saved in
Settings applies to the next activation without a restart. A 5-minute grace
window after expiry allows renewal instead of a fresh activation.

The one non-expiring grant is `agent.dangerously_skip_permissions` in
operator-owned config: a standing instruction, deliberately config-file-only with
no dashboard toggle to turn it on, re-established and re-audited on every startup.
Settings > Security's YOLO card can end it (Turn off, `POST /api/chat/yolo-off`)
until the next start, as a Normal pick in a chat does; its Turn on starts only the
ad-hoc grant, for the duration saved on the same card. An
enterprise policy can deny it via the `yolo_duration` scope's `permanent` member,
which downgrades it to the ordinary ad-hoc duration.

Every lifecycle transition (`activate`, `renew`, `expired`, `deactivate`) is
SEL-audited. The transitions that create or extend auto-approval authority
(`activate`, `activate_scoped`, `renew`) audit **fail-closed**: the SEL event is
written before the grant is committed, and if the write fails the grant (or the
extension) is refused — auto-approval authority never exists without an audit
record. Fleet-visibility endpoints expose the live state
(`/api/status` reports `yolo_active` / `yolo_expires_at`;
`/api/admin/compliance/yolo-status` carries the full override status).

## Context isolation

Observe-mode channel history is gated on sender authorization: only owner or
allowlisted messages are recorded, so a non-owner cannot influence LLM context by
posting into shared channel traffic. Slack thread-root content, which any thread
participant can author, is injection-screened and dropped on match, and surviving
text is framed as explicitly untrusted data with a SEL event on every drop.

## Frontend

| Control | Implementation |
|---|---|
| HTML/SVG sanitization | Model-authored Markdown, highlighted code, Mermaid, SVG and icon markup pass through DOMPurify before a controlled HTML sink |
| Executable document isolation | Widgets and other executable `srcdoc` content use sandboxed iframes plus restrictive CSP rather than DOMPurify, which would strip their scripts |
| Safe DOM APIs | Ordinary text and error fallbacks use React text children or `createElement` + `textContent` |
| Mermaid | `securityLevel: 'strict'`, followed by sanitization, so an injected diagram cannot execute JS; the sanitizer config (`mermaidSanitize.ts`) also strips images and other self-loading URLs from HTML labels, so a label cannot make a zero-click request either; mermaid's `img:` node shape loads its URL during render and is not covered by that config |
| No regex linkification | React elements via `.split()` |

## Credential file handling

`load_credentials()` tightens `~/.kiro/crew/.env` to owner-only mode at load time
and warns if it cannot (for example when the file is owned by another user). The
file is also on the keystone read+write block, so the agent cannot reach it
through any tool or shell form regardless of its filesystem mode: owner-only
permissions do not isolate another process running as the same uid, which is
exactly the agent's situation.

---

## Known gaps

Each gap below is a real residual, stated with why the obvious fix is not already
in place.

**No network egress control by default.** The sandbox hides credential files but
does not restrict outbound network access, so a compromised agent can post
non-credential data to an arbitrary host. Redaction blunts the credential case
and the `network.egress` governance scope can bound hosts where a policy is
configured, but there is no default-on egress boundary. A network namespace
(Linux) or host firewall rules with a trusted-destination allowlist would close
it. On Windows, opening a network share (`\\host\share`) signs in to that host,
so a read of a share outside the usual places (the session's project folder, the
home folder, a mapped drive's share, a WSL distro, the gateway's own folders)
asks first rather than running as a read where someone can answer the card; a
turn with nobody to answer runs it with no card. Redaction does not cover the
sign-in Windows sends, an approved read still opens the share, and a share named
through a variable is not followed. Outside Kiro Crew, restricting outgoing NTLM
to a list of servers limits where the NTLM sign-in goes, and blocking outbound
TCP 445 and 139 with the WebClient service off blocks SMB over TCP and WebDAV,
not SMB over QUIC (UDP 443).

**Regex and tokenizer command matching is not a shell parser.** The command gate
normalizes aggressively (quoting, empty-string concatenation, `$HOME`/tilde,
mid-word empty substitutions, local assignment inlining, literal interpreter
payloads) and adds argv-structural floors for the self-protection rules, which
closes the well-known evasion families. It is still not a bash AST: a payload
assembled at runtime (string concatenation, a base64 blob, an indirect `eval
"$CMD"`) contains nothing for a pattern to find. The guarantee for the signing
credential is the sensitive-path floor, which these rules do not replace. It
cannot be turned off, but it covers the file tools only, on every platform. A
shell is kept from the key only where Kiro Crew's sandbox or the Windows harness
mask hides the file, and an unconfined shell on Windows can read the key
([windows-install](../guides/windows-install.md#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in)).

**A connected computer runs whatever turn its chat runs.** A chat bound to the
owner's own computer (feature preview `connected_computers`) is bound by the
owner alone, but each later turn in it is not re-checked against who sent it, so
a shared-crew collaborator, an app agent or a channel message admitted into that
chat reaches the computer's shared folder through the same approval gate. The
obvious fix, refusing every turn whose initiator is not the owner, needs the
initiator on every turn path, which unattributed single-user turns do not carry
yet; it is an open decision, not an oversight.

**A sandboxed shell can name another local session of the same operator.** The
key that signs session mappings, `sel_hmac.key`, is `VISIBLE` inside the sandbox
(see the keystone above), and an internal call over loopback TCP whose
`X-Session-Key` no transport attests is logged, not refused, by default
(`dashboard.unattested_session_keys` is `log`; `enforce` is the opt-in that
refuses it). So, where a session identity is the only check, a same-uid shell
in one session's sandbox can name another of the operator's local sessions. The
default stays `log` until the would-refuse log shows which callers `enforce`
would break. The closure is structural: move the in-sandbox readers of
`sel_hmac.key` behind the gateway
([#11988](https://github.com/kirodotdev/KiroCrew/issues/11988)), make the leaf
`HIDDEN`, then have the MCP gateway daemon's peer walk use the signed mapping
read instead of the bare one.

**Session-bus masks hold the endpoints present at start (Linux).** Sandboxed
commands cannot reach the user service manager or the session and accessibility
buses, because their sockets are masked when the sandbox starts. A host process
that removes the session bus socket and binds a new one at the same name makes
the new one reachable to a sandbox started earlier (the manager's own socket sits
in a directory masked whole, which that does not undo). A session bus or an
accessibility bus on an abstract socket has no name to mask, and the sandbox
shares the host's network namespace, so either stays reachable. Scoping the
sandbox's abstract sockets and signals with Landlock (kernel 6.12+) would close
both abstract-socket cases; the macOS backend is not covered by this control.

**Windows interop stays on inside the sandbox under WSL 2.** WSL 2 lets a Linux
program start a Windows program (`explorer.exe`, `clip.exe`, `code`, any `.exe`
under `/mnt/c`), and a Linux install of Kiro Crew inside WSL 2 does not turn
that off in any `agent.sandbox` tier: the launcher's env scrub keeps
`WSL_INTEROP` and `WSL_DISTRO_NAME`, and it neither masks `/run/WSL` nor touches
the binfmt handler WSL registers for Windows binaries. A Windows program started
from an agent shell runs as the Windows user, outside the Linux sandbox, so the
sandbox's hidden and read-only paths do not bind it. This is untested on a WSL 2
host: what has been checked is that the launcher leaves those variables and
`/run/WSL` in place. Removing interop in the sandbox would also take Windows
programs, a Windows Git credential manager included, away from every agent in a
WSL install, so it is an open decision, not an oversight. Until then an operator
turns interop off for the whole distro, as
[Windows interop in the WSL install](../guides/windows-install.md#windows-interop-in-the-wsl-install)
describes.

**No audit dashboard.** SEL events are queryable over the API
(`/api/sel/events`, `/api/sel/verify`) but there is no UI to browse, filter or
alert on them, so tamper detection and anomaly spotting are manual.

**No in-agent sandbox-escape detection.** The gateway decides fail-closed whether
a backend exists before spawning, but nothing verifies from *inside* the agent
process that confinement actually took effect (for example by attempting to read
a canary that should be hidden). A confinement that loads but does not enforce
would not be noticed.

**Encoded credential detection has a floor.** Only an encoded run at or above the
`encoded_credential` row's minimum length is decoded and re-read, so a shorter
encoded fragment, or one split across messages, can pass. A base64 or hex encoding
wrapped over lines (the default output of `base64`, `openssl base64`, `xxd -p` and
MIME) is read joined when its lines are 16 to 128 characters wide, all of one width
(a multiple of four characters for base64, of two for hex), one line break apart,
with a shorter last line allowed, and a first line that decodes as text; a block
whose joined decode holds a credential is masked as one. A wrap of another width, or
lines indented or quoted, are still read one line at a time; a block past 256 KiB of
wrapped text in one read is masked unread, as a text run past that budget is. A stream
holds such a
block up to 4 KiB; a longer one is masked whatever it holds, with up to one
placeholder per chunk, but a part of it after a line that does not decode as text
streams as written.

**A credential no table row reads stays as written.** The rule table masks
values that are credentials by their published format or their label, never a run
judged by its entropy, so an unlabelled secret in a format the table does not
know reaches the output; see
[the redaction tier decision](../decisions/2026-10-20-redaction-classifies-by-what-a-value-can-do.md).

**An installed app's code is not sealed from a sandboxed shell.** Under
`apps/<name>/` the OS sandbox seals only the app's `app.json` and the
directories its manifest declares in `agentReadOnlyDirs`, and hides the files
it declares in `credentialMasks` and the few app data paths Kiro Crew's own
tables hide; the agent's file-edit tools refuse those and a few more app data
files the core tables list (with the app's record while it holds such a fence). The registry checkouts
under `app-sources/` are sealed whole, but the gateway starts an app's backend
and loads its hooks and seams from the copy installs and updates make under
`apps/<name>/`, not from its checkout, and the rest of that tree (the backend,
`ui/`, `dist/`, skills and agents) is writable from a sandboxed shell. The
gateway runs code from it later. In-process hooks and
route handlers run inside the gateway with its privileges, and the hook
reconciler reloads them when their files change on disk, with no restart. A
file backend runs the changed code on its next start, under the `standard`
sandbox where a sandbox backend applies and unconfined where none does
(Windows, or a host whose operator turned isolation off). A former built-in's
seams load from the tree once per gateway process. This part applies to a
default install: an adopted former built-in runs from `apps/<name>/`, and 17 of
the 20 apps pinned in `src/kiro_crew/apps/adoption-pins.json` no longer ship a
copy in the package, so once adopted that tree is their only code. What holds
it today is the tool approval prompt, which a new dashboard chat shows by
default (`dashboard.default_approval_mode` `off`, which opens it on Normal) and an auto-approving mode
does not; the built-in denied-command rules ship off, and none of them covers a
write into this tree. An operator can make the tree read-only to a
sandboxed shell with `agent.sandbox_readonly_paths` set to `~/.kiro/crew/apps`
and one `agent.sandbox_readonly_exceptions` entry per app's
`~/.kiro/crew/apps/<name>/data`
([Read-only paths](../../src/kiro_crew/docs/configuration.md#read-only-paths)).
The layer binds every sandboxed spawn the gateway makes for an app as well, so
it does not suit every app:

- An app's backend can then write only in its `data/`. A Node backend whose
  packages are not installed yet, as after every install or update, cannot
  install them into its own folder and starts without them.
- An app installed after the layer is set has no writable `data/`, for its
  backend either, until its entry is added, and nothing logs that.
- An exception that would re-open a path Kiro Crew seals or hides is skipped
  with a `SECURITY: ignoring agent.sandbox_readonly_exceptions` line, so an app
  whose manifest declares `agentReadOnlyDirs` or `credentialMasks` cannot have
  one. Its `data/` then stays read-only to the agent's shell and to the install
  of its Python requirements, so its backend starts without them; the backend
  of an app that declares `credentialMasks` cannot write its `data/` either.
- The layer is not enforced on Windows, with `agent.sandbox` `off`, or for a
  macOS spawn delegated to kiro-cli's own sandbox.

Sealing `apps/` in the sandbox is not in place because each app's
`data/` must stay writable, a seal on single files can be renamed around so
`apps/` would have to be sealed whole, an app installed during a session would
get no writable `data/` until the next spawn, a third-party backend may write
in its own tree, and running apps from a gateway-owned copy instead needs a
design. **Status: open, tracked in #51361; not sealed today.**

**Write protection covers Kiro Crew's own trust root, not the user's shell
startup files.** The agent's file tools refuse both reads and writes of the
credential directories and the keystone. For a command the agent spawns, the OS
sandbox hides the credential directories its tier masks from reads (the default
`standard` tier leaves `~/.aws`, `~/.ssh` and `~/.kube` readable; `strict` hides
those too), and the keystone's governance trust root (`security_policy.json`,
`profiles/`, `admission_policy.json`) is `READONLY`; each tier's masks and how
each backend enforces them are in
[`security.md` § OS-Level Sandbox](../system-specs/modules/security.md).
`config.json` plus the migration marker are write-blocked, but ordinary
persistence targets such as `~/.bashrc` or `~/.zshrc` are not: they are not
credential stores, and blocking the whole home directory would make the agent
useless for its normal work. An agent write there is therefore a real persistence
vector, mitigated only by the approval gate and the destructive-command rules.
On Linux the namespace sandbox narrows this: the folders whose files a program
outside the sandbox runs later (user units, session-bus services, autostart, user
tmpfiles rules) and the existing files their links reach are read-only at every tier, and existing shell start files and global git files are
read-only at `cc` and `strict`. A start file that does not exist yet can still be
created there, and at `standard` they stay writable
(`docs/system-specs/modules/security.md`, `sandbox_run_later`). The one
exception is a spawn that keeps the session services (`keep_session_services`,
the pod tools): it writes its own user units, so none of these files or folders
are read-only for it (`sandbox_argv._live_plan_host`).

**Resource ceilings depend on the platform.** Linux uses cgroup v2 for
subtree process and memory ceilings when delegation is available. Windows ACP
agent trees instead use Job Object process-count and memory limits (with process,
not thread, semantics). macOS and Linux hosts without delegation have no hard
per-subtree process/memory ceiling; they retain the file-descriptor cap and
post-failure reapers. See [`resource-protection.md`](resource-protection.md).

**Launcher self-poisoning by the same user is accepted, not defended (CWE-345,
also classed as CWE-778).** The resolved
`kiro-cli` launcher is executed in place with no signature, hash, ownership or
install-source check — the only gate is `platform_compat.is_executable_file`
(`kiro_cli.py`) — so an agent running as the invoking user can overwrite its own
launcher and have those bytes executed on the next spawn. **Status: ACCEPTED.**
The mechanism that would close it is *rejected by design*, not missing by
oversight: see
[`security.md` § Kiro prerequisite setup boundary](../system-specs/modules/security.md),
which records that trust is "the CLI runs, and it has a valid login" regardless
of install source, owner, or fixed path, because Kiro Crew is not the authority
on where Kiro CLI lives and its own self-updater legitimately rewrites those
bytes as the user — an owner / path / Developer-ID gate would strand real
installs (toolbox, Homebrew, winget, a self-updated `/Applications` bundle) with
no in-product recovery path. The same section records the sibling resolve-to-exec
byte-binding copy as deliberately removed ("Do NOT reintroduce it") once Kiro CLI
became a multi-call binary. The accepted tradeoff is therefore **install-model
compatibility over a same-UID integrity check**: the attack presupposes local
write access as the operator, which is outside this product's threat model (an
attacker holding the operator's UID already owns the account) and is not
defended against anywhere else — `~/.bashrc`, above, is the same class. Residual
blast radius is bounded on the confined spawn paths (Linux namespace, macOS
seatbelt) which run even a poisoned launcher inside Kiro Crew's own sandbox;
only macOS internal-sandbox delegation exec's it directly. A multi-tenant or
enterprise posture would need signing infrastructure, key management and an
install-layout decision, and any such gate must default **off** — the
`KIROCREW_PROVIDER_BIN_STRICT` precedent
(`github_runner.py:validate_provider_executable`) records that requiring a
root-owned copy made every stock package-manager install fail.

**A monitor's provider CLI is chosen by the same-user rule by default (CWE-345).**
The pull request and workflow-run monitors run `gh`, `glab` or `az` unattended
with the owner's provider sign-in, and for GitLab and Azure DevOps with a token
the agent's sandbox cannot read. By default they accept a binary the gateway user owns
(`monitoring.provider_cli.monitors_require_system_cli` off), so a same-user write to
that binary, the agent's included because the sandbox leaves the home writable
outside the credential homes, has the next probe run it with those credentials.
**Status: ACCEPTED** by the owner
([decision](../decisions/2026-12-03-pull-request-monitors-run-a-user-owned-gh-glab-or-az-by-default.md)), for the reason the launcher above is: a
root-owned-only rule refuses every user-owned install, including a no-sudo package
manager's link, with no recovery for the user. What stays refused in both modes:
a binary another unprivileged account owns, anything world-writable, anything
inside the agent's project or workspace tree, and a root gateway. The owner's
config key `monitoring.require_system_cli` and `KIROCREW_PROVIDER_BIN_STRICT=1`
restore the protected root-owned rule.

<!-- docs-lint: wrong-on-purpose installSsrfGuard -->
**Cross-origin subresource DNS rebinding in the Design Critique capture browser
is bounded, not fully closed (design track:
[#17748](https://github.com/kirodotdev/KiroCrew/issues/17748)).** The URL-render
capture path launches headless Chromium against untrusted external pages and
defends SSRF / DNS rebinding with two shipped layers: the backend vets the typed
base host and launches with a `--host-resolver-rules=MAP <host> <vetted-ip>` pin
(`capture-site.mjs`, from `_resolve_vetted` in the backend), and
`installSsrfGuard` (`ssrf-guard.mjs`) re-resolves every request host and aborts
internal / private / loopback / CGNAT / metadata addresses. Both scripts ship in the
[Design Critique app's repository](https://github.com/KiroCrewCaptain/kirocrew-app-design-critique).
These close the base
host and all same-host subresources. The residual is a **cross-origin
subresource** loaded from a host other than the pinned base: the guard resolves
the host as public and hands the request on with `route.continue()`, after which
Chromium performs its own resolution to connect. `route.continue()` in
`playwright-core` exposes no option that pins the connection to the IP the guard
validated, so a name that answers public then private across those two
resolutions is the window. It cannot be closed at the route layer without
aborting **all** cross-origin subresources, which would drop legitimate CDN
fonts and images from the rendered screenshot. A WebSocket to a host other than
the pinned base has the same window: the guard's `routeWebSocket` handler checks
the host once and then calls `ws.connectToServer()`, which also takes no
address, so the browser resolves the name again to connect
(accepted as the same class). **Status: ACCEPTED, bounded.**
Reaching it requires an attacker to control both a critiqued page and a rebinding
DNS name; the base-host and same-host vectors are already closed. The complete
fix is below-the-browser egress filtering independent of Chromium's resolver — a
network namespace or host firewall allowlist (the same mechanism named under *No
network egress control by default*, above, scoped to the capture browser), or a
userland forward proxy that validates the socket after connect. Choosing the
mechanism is a per-platform infrastructure decision (macOS vs Linux vs CI, the
privilege model, and fail-open vs fail-closed when the layer is unavailable), so
it is tracked as a design item on #17748 rather than shipped here. The design's
scope covers the socket that `ws.connectToServer()` opens as well as HTTP
subresources, so a filter that hooks only the HTTP route layer does not meet it.
Windows capture hosts run the same handler (`app.json` declares Windows;
`render.mjs` looks for Chrome or Edge there), and the network namespace has no
Windows equivalent. The proposed Windows default is the userland forward proxy,
which needs no administrator rights; a Windows Filtering Platform rule scoped to
the capture browser is the alternative. Where no filter is available a Windows
capture must refuse with an error naming the missing filter, never capture
unfiltered ([#38548](https://github.com/kirodotdev/KiroCrew/issues/38548)).

**A sandboxed command's detached descendants are not bound to its lifetime.** The Linux
launcher unshares only the user and mount namespaces. It deliberately adds no
PID namespace: an earlier PID-namespace version broke session identity, which is
keyed on host pids, and seccomp denies the host-wide `kill(-1)` broadcast
instead. A process that detaches from a sandboxed command, such as a build
daemon (the Gradle or Kotlin daemon, `mvnd`, the Bazel server) or a terminal
multiplexer server (`tmux`, GNU `screen`), keeps running
after the command and can outlive its agent runtime's teardown, under the
confinement it was spawned with (on Linux, inside the sandbox's mount
namespace). A later `agent.sandbox` change does not re-confine it. On Linux
with systemd, the agent-scope reaper keeps an intentional detached server left
after its agent runtime exits
([session.md § Reaping abandoned agent scopes](../system-specs/modules/session.md#reaping-abandoned-agent-scopes)).
A later build that connects to it, or a window or command that a later `tmux`
or `screen` call opens in it, runs under that confinement, not its own. A
tmux server started in the sandbox keeps its socket in
`/tmp/kirocrew-<uid>/tmux-<uid>/` (`/private/tmp/...` on macOS), so the
user's own `tmux` and `tmux -L <socket-name>` do not reach it; only a call
that names its socket path does
([security.md](../system-specs/modules/security.md), "Sandboxed commands get a
tmux socket directory of their own"). A sandboxed command that names the
user's socket path itself (`tmux -S`) still reaches the user's server, by
design: hiding the user's socket directory would stop agents from working in the
user's own tmux pane.
Only Gradle has a guard, on Linux: the launcher adds
`-Dorg.gradle.daemon=false` to `GRADLE_OPTS`. No other tool has one and the
macOS path has none, because each guard covers one tool and the class is
open-ended. Stopping the daemon from outside the sandbox (`gradle --stop`,
`mvnd --stop`, `bazel shutdown`,
`tmux -S /tmp/kirocrew-<uid>/tmux-<uid>/<socket-name> kill-server`,
`screen -S <session> -X quit`) ends it, with no reboot. To find a multiplexer
server,
`tmux -S /tmp/kirocrew-<uid>/tmux-<uid>/<socket-name> display -p '#{pid}'`
prints a tmux server's pid (the socket names are the files in that directory;
where `/tmp/kirocrew-<uid>` could not be made private again, the gateway's warning
names the `/tmp/kirocrew-<uid>-<random>/` directory it used instead; only where no
private directory could be made is it tmux's own choice,
`$TMUX_TMPDIR/tmux-<uid>/` when the command was handed one and
`/tmp/tmux-<uid>/` otherwise, and `-L <socket-name>` reaches it) and
`screen -ls` lists screen's sessions. On Linux with systemd,
the `kept scopes:` row of `kirocrew doctor` names each runtime scope the reaper
keeps, with the `systemctl --user stop <unit>` command that ends everything
left in it ([cli.md](../system-specs/modules/cli.md) doctor item 24).
**Status: ACCEPTED.**
