# Configuration Reference

<!-- docs-lint: wrong-on-purpose secrets_vault -->

Everything Kiro Crew remembers about how it should behave lives in one JSON file,
`~/.kiro/crew/config.json`, created automatically on the first `kirocrew gateway`
run. Most keys are also editable from the dashboard's Settings pages. This page
lists the keys people set: what they mean, what they default to, and which
environment variables outrank them. It does not list every key.
The full set is declared in the config schema (`src/kiro_crew/config/sections.py`
and its sibling section modules), which the gateway serves at
`GET /api/config/schema`. **Developer → Config** shows a summary of a few keys,
not the full set.

## Managing Config

```bash
kirocrew config get                    # print full config
kirocrew config get agent.model        # print a specific value
kirocrew config set agent.model auto   # set a value (auto type detection)
kirocrew config set --local agent.model auto   # write config.local.json instead
kirocrew config edit                   # open in $EDITOR
kirocrew config defaults               # stored values holding a superseded default
```

Every config change is audit-logged to the security event log.

Both files persist across gateway restarts and upgrades; nothing regenerates
`config.json`. `config.local.json` is the overlay `--local` writes to: its values
win over `config.json`, so put a value there when you want it pinned above
whatever the dashboard or `config set` later writes.

To change one key inside an overlay section, set the dotted key
(`kirocrew config set --local slack.dm_activation mention`): the section's other
pinned keys, such as `slack.allowed_users`, stay. Setting the whole section to an
object (`kirocrew config set --local slack '{"dm_activation": "mention"}'`)
**replaces** it and drops every key the object leaves out; the command then names
each dropped key on stderr. That replace is also how you remove a key the overlay
pins.

`config set` holds a number to the range the Settings page allows for that key,
and `timezone` to a zone Settings accepts. A value Settings would refuse is
not written: the command prints the same message Settings gives and exits 1,
with `--local` too.

Save `config.json` and `config.local.json` as UTF-8. A file whose bytes do not
decode as UTF-8 is ignored, not decoded, and the load log, the start report and
a refused save name the line and column of the first bad byte; a file saved as
UTF-16 or UTF-32 with a byte-order mark (Windows PowerShell 5.1's `>`, Notepad's
"Unicode") is named as such, with the fix: choose UTF-8 as the encoding in a
text editor. On a Linux host where the agent sandbox seals the file and keeps a copy
you approved, an unreadable file serves that approved copy instead: those
settings stay in effect, the log says only that the file is missing or
unreadable, and `kirocrew config pending` says the file is not valid JSON and
prints only its Discard command, which puts the approved copy back. To keep
your edit instead, re-save it as UTF-8 and run `kirocrew config pending` again
for its Apply command. A file that names a key twice (a section pasted in twice) still
loads, but only the last copy of each repeated key is read: for a file up to
256 KiB the load log warns, naming each repeated key by its dotted path (up to
ten), never its value. A larger file is not checked for repeats: the log says
only, at INFO, that it was not checked. On Windows, `kirocrew config set`, `config edit`
and `config defaults --keep` on a file another program holds open report a
read or write failure rather than calling the file corrupt: most often that
another program may have it open, or you may not have permission, and on some
first reads only the system's own error. `kirocrew config
get` does not stop there: an unreadable file is left out with a log warning, and
it prints the settings resolved without it.

The dashboard port is **not** a config key: set `KIROCREW_PORT` instead.

## When a Shipped Default Changes

`config.json` is written as a full materialization of the schema, so every key is
on disk even if you never set it — and a stored value always beats the shipped
default. Changing a default therefore reaches new installs only: yours keeps
whatever was written the last time it saved.

Kiro Crew fixes that for itself on three keys: the two agent timeout budgets (the
subagent timeout and the chat-turn ceiling) and the subagent memory floor
(`agent.spawn_min_memory_gb`, whose old `4.0` kept subagents from starting on a
16 GB laptop). On the first start after an upgrade, a stored value that is exactly
an old shipped default is removed so the current default applies, in that same run. It happens once per key: set one back afterwards and it stays yours.
Affirming a value with `--keep` before that first start also keeps it.

One more key is fixed once, for installs upgrading straight from 0.6.x or earlier:
those releases stored `skills.lazy_load: false`, which then meant the full skills
listing. In current builds `false` selects the short entry that names only eight skills, so on
the first start after such an upgrade the stored `false` is removed and the default
skill index applies. An install that has already run any 0.7 build or later,
insider builds included, keeps its value.
To choose the short entry afterwards: `kirocrew config set skills.lazy_load false`.

Everything else is reported, not changed, because a stored value can be a real
choice: `stt.streaming: false` is how you turn live dictation text off, and on disk
that is identical to the old default. On startup Kiro Crew prints one line naming any
key still holding an old default.

`kirocrew config defaults` shows each one with its stored value, the current
default, and the release that changed it. Two ways to answer it:

```bash
kirocrew config defaults --adopt       # take the current defaults
kirocrew config defaults --keep        # affirm your values, stop the notice
```

Both accept specific keys — `kirocrew config defaults --keep session.autocompact_pct`
if you chose 90 on purpose and want the rest adopted. `--adopt` removes the keys,
and a running gateway picks up the current defaults live; the command asks for a
restart only for a key that needs one, and names it. `--keep` records the exact
values you affirmed, so changing one later brings the notice back. `kirocrew doctor` lists
everything, affirmed values included.

The same command also clears a stored value Kiro Crew has to replace — a retired
`stt.provider` such as `whisper`, which already runs on `local`. That one cannot be
kept, because the stored name has no engine behind it; `--adopt` drops the dead
value and the notice with it.

## Sandbox

`agent.sandbox` sets the tier of Kiro Crew's own OS-level sandbox: how much of
your home directory that sandbox hides from the agent's subprocesses, or `off`
to skip it.

Kiro Crew applies the lists below only where its own sandbox runs: on a Linux
host with user namespaces, and on macOS under Kiro Crew's Seatbelt profile. A
Linux host without user namespaces, a macOS spawn handed to kiro-cli's internal
sandbox, and native Windows get none of them. On native Windows, at `auto` and
`strict`, the harnesses Kiro Crew masks there get the security spec's
[Windows harness mask](https://github.com/kirodotdev/KiroCrew/blob/main/docs/system-specs/modules/security.md#windows-harness-mask)
instead. At `off` those harnesses are refused and cannot start, unless `agent.harness_sandbox` or a governance `sandbox.min_level` floor raises their tier
([below](#one-harness-sandboxed-while-the-sandbox-is-off)). On macOS, Kiro chats run on KAS, including chats with a saved `kiro`
selection. At an effective tier of `off`, they run without a sandbox even if
kiro-cli's internal sandbox is enabled. Separately, Kiro Crew removes the AWS key variables and the gateway's
channel tokens from the environment of an agent session it starts, on each of
these hosts and at every value of `agent.sandbox`.

| Value | Behavior |
|-------|----------|
| `auto` (default) | The **standard** tier, where Kiro Crew's own sandbox confines the spawn |
| `strict` | The **strict** tier, where Kiro Crew's own sandbox confines the spawn (not a macOS kiro-cli spawn handed to kiro-cli's internal sandbox): everything `standard` hides, plus `~/.aws` (including `~/.aws/sso/cache`, kiro-cli's grant store for OAuth-connected remote MCP servers), `~/.ssh` (only `known_hosts` stays readable), `~/.kube`, `~/.config/gh`, and the credential files `~/.npmrc`, `~/.pypirc`, `~/.netrc`, `~/.git-credentials` |
| `off` | Skip the Kiro Crew OS-level sandbox. An agent can then rewrite your Bots and settings, and a notification says so once. The harnesses that need Kiro Crew's sandbox to hide your credential files, and on native Windows the harnesses the Windows harness mask covers, are refused and cannot start. [One harness sandboxed while the sandbox is off](#one-harness-sandboxed-while-the-sandbox-is-off) says what lets one start |

If you moved a tool's sign-in with its own setting, for example Docker's with `DOCKER_CONFIG` or gcloud's with `CLOUDSDK_CONFIG`, the sandbox hides it there too, so that tool can look signed out inside the agent. If your project lies inside such a folder, the agent cannot see the project: move the project, or change the setting and restart Kiro Crew. The gateway log names the setting in both cases. A tier that hides one of these stores also hides it where the tool's own variable in the gateway's environment moves it (`GH_CONFIG_DIR` or `$XDG_CONFIG_HOME/gh`, `DOCKER_CONFIG`, `CLOUDSDK_CONFIG`, `AWS_CONFIG_FILE`, `AWS_SHARED_CREDENTIALS_FILE`, each `KUBECONFIG` entry), except that a session which keeps `~/.aws/config` readable (the `cc` sandbox mode, Codex) keeps both AWS files readable too. Some settings are left alone, for example a relative path, a device such as `/dev/null`, and a folder that holds your home folder or that is or holds Kiro Crew's data folder. A moved store inside the folder a session's process works in is not hidden, unless that folder is or holds your home folder or a link you could replace leads to that folder or to the store, so the agent can read and change it: the agent works there, and git in that folder would otherwise see the store's files as deleted. A hidden moved store anywhere else reads on Linux as an empty folder or file, so git in a checkout that tracks it sees those files as deleted or emptied. When a moved folder holds the policy file `KIROCREW_SECURITY_POLICY` or `KIROCREW_ADMISSION_POLICY` names, or holds that name or a link on its path while the file is elsewhere, and either that file has no other name and no link on its path is one you could replace, or that name led to it the same way when the gateway first started a sandbox, the policy stays readable: on Linux the folder is not hidden, and on macOS it stays hidden except that file and those links. A policy file inside a store at its default place, such as `~/.docker`, stays hidden.

**What the default leaves visible, and why.** Where Kiro Crew's own sandbox
runs, the standard tier hides
`~/.gnupg`, `~/.docker`, `~/.azure`, `~/.config/gcloud`, the crew secret vault,
the governance cache and the desktop app's cookie jar. It deliberately does
**not** hide `~/.aws`, `~/.ssh` or `~/.kube`: the `aws` CLI, boto3 and
`credential_process`, git-over-SSH and
`kubectl` all read those directories, and an agent that cannot reach them
cannot debug or deploy the way you would. Kiro Crew's file tools still refuse to
open paths under them, and the AWS/SSH environment-variable, SDK and
exfiltration command shapes are denied at the tool gate, but a plain shell read
(`cat ~/.aws/credentials`) is not fenced at this tier — the OS sandbox is the
enforcement point, and standard does not seal that directory.

**When to use `strict`.** Set it when the host holds credentials the agent must
never read, and you accept that inside the agent the `aws` CLI, boto3,
git-over-SSH, `gh`, `kubectl`, npm/pip registry auth (`~/.npmrc`, `~/.pypirc`),
`.netrc` HTTPS auth, the git credential store (`~/.git-credentials`) and
OAuth-connected remote MCP servers (their grants live in `~/.aws/sso/cache`)
stop working — they cannot see their config, keys or tokens, even though the
gateway-side Connections page, which reads your real home, still shows the grant.
It is opt-in and per host; nothing changes for you until you set it.
A stricter value of this key also reaches sessions that are already running:
each one restarts under the new tier at its next turn (a turn in progress
finishes first) and picks its conversation up as it does after any restart. A
looser value applies to sessions started after the change.
`strict` hides more only where Kiro Crew's own sandbox is what confines the
spawn: on Windows there is no OS backend, and a macOS spawn delegated to
kiro-cli's internal sandbox is confined by that profile instead.

The two layers are mutually exclusive on macOS because a nested seatbelt sandbox fails with `EPERM`. The default is `auto`. On macOS, a launch of the kiro-cli executable itself (the model-list and usage probes) defers to the kiro-cli internal sandbox when that sandbox is enabled, whatever the tier. Chats run on KAS, which that sandbox does not confine; at `auto` and `strict` every other spawn uses the Kiro Crew sandbox where available.

With kiro-cli's internal sandbox on (`"sandbox": true` in
`~/.kiro/settings/amazon-internal.json`), kiro-cli also confines the MCP servers it
starts, and Kiro Crew's own server `kirocrew-core` fails to start there. Every
kiro-cli session then fails with `mcp-client(kirocrew-core): initial connection or
tool synchronization failed`. Set `"sandbox"` to `false` in that file and start a
new session, so Kiro Crew's own sandbox confines the agent instead. If
`agent.sandbox` is `off`, set it to `auto` first, or the agent runs with no OS
sandbox at all. `kirocrew doctor` reports this in its MCP Tools section, and the
session's start error names the same fix.

Set via `kirocrew config set agent.sandbox auto` (or `strict`, or `off`).

### One harness sandboxed while the sandbox is off

With `agent.sandbox` set to `off`, the harnesses that depend on Kiro Crew's
OS sandbox to hide your credential files (Settings → Agent Harness shows them as
refused) cannot start. To run one of them sandboxed while everything else keeps
`off`, give it a floor in `agent.harness_sandbox`:

```json
{
  "agent": {
    "sandbox": "off",
    "harness_sandbox": { "antigravity": "auto" }
  }
}
```

A session on a listed harness starts at the stricter of `agent.sandbox` and its
floor, with its credential mask applied; every other harness, cron and MCP
server keeps `agent.sandbox`. The values are `auto` (the standard tier) and
`strict`; `off`, an absent entry or any other value sets no floor, and the
floor never lowers a tier (`agent.sandbox: "strict"` stays `strict`). It is read
only for those harnesses: an entry for Kiro CLI, KAS or Claude Code is ignored.
It needs something that can apply the mask: a working sandbox backend, or on
native Windows the harness mask that covers OpenAI Codex, OpenCode, GitHub
Copilot CLI and Strands (a Strands chat is still refused there unless its
provider needs no key, such as a local model). Every other enforced harness is still refused on native Windows. A
change applies to sessions started after it; a chat already running
keeps the tier it started with.

### Read-only paths

`agent.sandbox_readonly_paths` lists directories the sandboxed agent may read but
never write, and `agent.sandbox_readonly_exceptions` lists directories inside
those that stay writable. The OS sandbox enforces both: a write into a read-only
directory fails with `EROFS` on Linux (WSL2 included) and is denied by the
Seatbelt profile on macOS. For example, to protect a Windows drive under WSL
while keeping one folder on it writable:

```json
{
  "agent": {
    "sandbox_readonly_paths": ["/mnt/c"],
    "sandbox_readonly_exceptions": ["/mnt/c/Users/<you>/Documents"]
  }
}
```

This binds Linux programs only. The sandbox leaves WSL interop on, so a Windows
program started from an agent shell (any `.exe` under `/mnt/c`) runs as your
Windows user, outside the sandbox, and the read-only paths do not bind it. To
close that, turn interop off for the distro as the
[Windows install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md#windows-interop-in-the-wsl-install)
describes.

- Entries are absolute paths; a leading `~` is expanded. Filesystems mounted
  below a read-only directory are made read-only too, and stay read-only below
  an exception.
- An unreadable config file logs a `SECURITY` warning and keeps this process's last
  readable layer; without one, it applies the entries of the files that do parse.
- Both lists are empty by default, which changes nothing. They can only take
  write access away: Kiro Crew's own masks and seals are applied on top and
  always win, so no entry can expose a hidden or sealed Kiro Crew path.
- An entry that cannot be used is skipped with a `SECURITY: ignoring
  agent.sandbox_readonly_...` warning in the gateway log: one that is relative
  or does not exist, `/` itself, a directory holding `/run/user/<uid>` or
  `/dev/shm` (where the Linux sandbox builds its masks), or an exception that is
  not strictly inside a read-only entry or would re-open a Kiro Crew path.
- Making the project directory, the Kiro Crew data home or the agent's own state
  directories read-only breaks the agent there, so list the directories you want
  protected rather than their parents.
- Not enforced where Kiro Crew applies no sandbox of its own: `agent.sandbox`
  `off`, a macOS spawn delegated to kiro-cli's internal sandbox, and Windows,
  which logs a `SECURITY` warning instead.
- `config.json` is itself read-only inside the sandbox, so an agent can read
  these lists but never edit them. A change applies to sessions started after it.

## ACP Backend

`agent.acp_backend` selects the ACP harness Kiro Crew drives. `agent.provider`
stays `acp` either way — the backend is a choice *within* ACP, not a different
provider.

| Value | Harness | Notes |
|-------|---------|-------|
| absent or `""` | Kiro Agent (KAS) | No choice: the default. On a host the engine cannot run on, a KAS spawn is refused; pick another harness in Settings → Agent Harness (an LTS build refuses to start there instead; see below). |
| `kas` | Kiro Agent (KAS) | Runs Kiro Crew's own bundled engine with Kiro Crew's own sign-in; a saved `kiro` runs on it too. |
| `kiro` | kiro-cli | The removed Kiro CLI choice. A saved `kiro` runs on KAS, Kiro Crew's own engine, and needs no kiro-cli. The value is kept as written, and the Agent Harness panel says which harness new sessions use. |
| `strands` | Strands | Runs the Strands CLI (`strands --agent <project> --acp-server`) on Kiro Crew's bundled Python project, or on yours from `agent.strands_project`; Kiro Crew adds a gate that asks before every tool call. The project runs with the Python environment `<crew home>/pi-gate/strands/.venv`: in Settings > Agent Harness, the Strands row's details hold a **Python environment** card whose **Set up Python environment** button creates it with the gateway's own Python and installs the pinned Strands packages, from PyPI or from one optional `https` package index (a mirror), and whose **Upgrade Python environment** button moves it to newer pins. The button shows only while the environment is missing, too old or behind the pins, or the last run failed; the card is hidden from a Shared Crew teammate. The Strands CLI itself is installed with the `npm i -g` command the Strands card prints. Provider keys come from `agent.strands_env`. |
| `claude` | Claude Code | Uses the public `claude-agent-acp` adapter. |
| `codex` | Codex | Uses the Codex ACP adapter. |
| `opencode` | OpenCode | Uses OpenCode's native ACP server. On opencode 1.x the model is not offered OpenCode's own sub-agents (its `task` tool), because 1.x cannot route their tool approvals to Kiro Crew; Kiro Crew's own sub-agents still work. |
| `mimocode` | MiMo Code | Uses MiMo Code's native ACP server (`mimo acp`, tested on the 0.1 line). Requires a working sandbox backend; a session is refused when `MIMOCODE_HOME` is set. |
| `pi` | Pi | Uses `pi-acp` and its Pi gate extension. |
| `goose` | goose | Uses goose's native ACP server. Each session runs on a separate goose home Kiro Crew builds, so your own `permission.yaml` approves nothing there. That home is built on macOS and Linux only: on Windows a goose session is refused; run goose under WSL. |
| `deepseek` | DeepSeek Harness | Runs `dsh --profile acp` with Kiro Crew's gate plugin; provider keys come from `agent.deepseek_env`. |
| `copilot` | GitHub Copilot CLI | Runs `copilot --acp --stdio`; signs in with its own login. A project carrying Copilot CLI's own hooks, settings or MCP config is refused. |
| `antigravity` | Google Antigravity | Runs the standalone ACP Registry runtime (`agy_acp_server` plus `localharness_external`). Signs in with its own Google/API-key configuration and runs in `default` permission mode; `auto_edit` and `yolo` are refused. Kiro Crew verifies Antigravity ACP 1.4.4 and 1.5.2 only and refuses other versions, including any newer release the ACP Registry serves; install the 1.5.2 archive the backend card names. |

Codex runs with the credential stores Kiro Crew's agent may never read hidden
on purpose, apart from Codex's own sign-in file. They include `~/.aws`,
`~/.ssh`, `~/.gnupg`, `~/.netrc` and the sign-in cookie directory `~/.midway`.
Of `~/.aws` only `~/.aws/config` stays readable. Codex on Amazon Bedrock
therefore needs a `credential_process` in that file that reads nothing under
the hidden stores. SSO, static keys, and a `credential_process` that needs a
sign-in cookie or key kept in one of them, such as `~/.midway`, cannot work
there. If a Codex session or turn fails with an AWS credential error, the
error names the stores that were hidden. On native Windows, a helper that reads
the OS certificate store also fails there with `UnknownIssuer`; the
[Windows install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md#codex-opencode-copilot-cli-pi-and-strands-the-harness-mask)
gives a CA bundle and an `agent.env` setting that fix it.

A command you approve in a Codex chat runs with Codex's own access: it can read
every file Codex reads, including Codex's sign-in file `~/.codex/auth.json`.
Avoid Trust mode in Codex chats, since it approves every such command without
asking you. `agent.codex_external_sandbox` does not change what an approved
command can read. That setting works only when the codex-acp copy that Kiro Crew
uses is 2.17.0 or later; the `codex-acp:` row of `kirocrew doctor` shows that copy.

- Keep static keys in `~/.aws/credentials`. Do not write them into `~/.aws/config`.
- Do not make `~/.aws/config` a symlink. On Linux the sandbox copies whatever
  the link points at, so a link to a credential file would expose it.

The non-default harnesses are offered only when this build registers them. A
host governance policy can narrow that list further, and the dashboard reports
missing harness components with their install command. `kirocrew doctor` reports
backend-specific setup failures. An unselectable or unrecognized value logs a
warning and falls back to the governance floor, KAS. Outside an LTS build a
policy may deny KAS by name (`kas`, or `kiro`, which reads as `kas`); a choice
then lands on the first harness the policy leaves selectable. When a policy
denies every harness, KAS stays listed and every KAS spawn is refused.

KAS always runs Kiro Crew's own engine: the `@kiro/agent` version this Kiro Crew
release pins, plus its own Node runtime. Kiro Crew looks for it in this order:
the copy a platform wheel carries inside the installed package, then
`<data home>/engines/kas/<version>/` (where `kirocrew kas install` and the
gateway's own download write), then the desktop app's staged copy; the first
one found runs, so `kirocrew kas install --force` does not replace a wheel's
copy. `kirocrew kas status` names the engine path in use. It never runs kiro-cli, and kiro-cli's
login is never used. By default the engine signs in with Kiro Crew's own Kiro
sign-in (the dashboard's Sign in, or `kirocrew kas login`); a Kiro API key
(`agent.kas_api_key_sign_in`) or machine mode (`agent.kas_auth`) can stand in
for it, as the rows below describe. A sign-in or sign-out takes effect on the
next KAS process. If the engine is not installed, the gateway starts
downloading it in the background when it starts, and a KAS chat that finds it
still missing installs it then; the dashboard shows the download (and, when it
fails, why and the `kirocrew kas install` command to retry). `kirocrew kas
install` fetches it by hand from a sha256-pinned manifest
(`agent.kas_bundle_url`). Only the release's pinned version installs on its
own: with `KIROCREW_KAS_VERSION` naming another version, nothing downloads it
and a KAS chat is refused until you run
`kirocrew kas install --version <version> --unpinned` or remove the override. Each Kiro Crew release runs exactly one engine
version, and `kirocrew update` (like the dashboard's Update and the automatic
update) installs the new release's engine as part of the update, and on a host
the engine supports a managed wheel update whose engine install fails does not
switch to the new release. A source (git) checkout or a pipx install can
already be on the new release when its engine download fails (a pipx re-run
even reports success), so when an update prints an engine failure, run
`kirocrew kas install` before you restart. On a host the engine cannot run on, the update skips the engine step.
The previous version stays on disk. On such a host, outside an LTS build, the
gateway still starts, KAS says it has no Kiro harness there, and a KAS spawn is
refused: pick another harness in Settings → Agent Harness. An LTS build whose
main harness is KAS refuses to start there instead, so it needs a host that can
run KAS. The chat model
picker lists the models the engine serves, with their credit multipliers, once a
chat has started (the engine reports them when a session opens; before that the
picker offers `auto`). `kirocrew kas status` shows what is installed;
`kirocrew doctor` reports it under "KAS backend". The engine directory is
read-only inside the agent sandbox and fenced from the agent's file tools, so a
session cannot rewrite the code its next session runs; only the install command
(your own terminal) and the gateway's own install write there.

`agent.kas_bundle` no longer decides anything: a saved value is loaded and
saved back as written, and the gateway logs once that it is ignored. A stored
Kiro CLI pick (`"kiro"` in `agent.acp_backend`, `agent.member_acp_backend`, a
Bot pin, or a session or spawn pick) reads as KAS, with one warning per
process; no file is rewritten.

Harness capabilities differ: agent-spec projection, MCP transport, model
selection, permission routing, resume, compaction, and subagent continuation are
not inferred from the harness name. See [Agent Spec Field
Reference](agent-spec-fields.md) for the per-field behavior and the [agent host
contract](../../../docs/system-specs/modules/agent-host-contract.md) for the
per-harness capability matrix.

Set a registered value with, for example,
`kirocrew config set agent.acp_backend claude`. `agent.member_acp_backend`, the
harness for crew-member DM sessions, reads the same values; `kiro` selects KAS
there as everywhere.

One Bot can run on its own harness: `agents.<name>.acp_backend` takes the
same values as `agent.acp_backend` (`kiro` here reads as KAS, as it does there) and applies to
that Bot's chat and the worker sessions it opens. Empty inherits
`agent.member_acp_backend`. A dashboard chat you switch to the Bot with the
agent picker keeps its own harness, and says so once when it is not the one the
Bot's own chat runs on. Scheduled runs of a Bot on a shared template use
`agent.acp_backend`. A harness this gateway cannot start refuses the
Bot's session with `crewmate_harness_unavailable` rather than running it on
another harness, and the Bot's `model` and `worker_model` are judged against
the pinned harness when they change or the harness does, so an edit to another
field still saves while the pinned harness cannot start. The dashboard shows the
setting as **Agent harness** on a Bot's profile Settings page. It offers
Inherited, which clears the pin, and only the harnesses a Bot can run on here:
selectable on this gateway (so a governance lock removes one) and able to carry a
Bot's saved spec and its worker-dispatch tools. A save accepts only those.
Each choice says when the Bot's workers cannot start on it. A pin
saved by hand to a harness not on that list still shows, marked unavailable.
**Settings → Agent Harness** sets the same pin: below the default harness menu
it lists your Bots, each with a harness menu that saves at once (**Default**
clears the pin). The list is not shown while you have no Bot or the gateway
has not said which harness Bots get. When the gateway refuses the Bot's own
`model` or `worker_model` on the new harness, the save clears that model pin
too, and picking the old harness again does not bring it back. Picking a
harness that can run some tools without asking, such as Claude Code, by name
asks you to confirm first, there and on every other screen that picks a
harness; **Default** never asks, even when the default is such a harness.

### Gemini with a Google AI Pro or Ultra subscription

To use Gemini models with your Google AI Pro or Ultra subscription, without a
separate API key, select the `antigravity` backend. The Antigravity runtime signs
in with your Google account itself:

1. Install the Google Antigravity ACP 1.5.2 archive the backend card names. Kiro
   Crew also accepts 1.4.4 and refuses other versions.
2. Set `agent.acp_backend` to `antigravity`.
3. In a terminal on the gateway host, set `auth.type` to `oauth-personal` in
   `~/.gemini/antigravity-acp/settings.json` (under `$GEMINI_HOME` when that is
   set).
4. Start a new chat. The runtime opens Google sign-in in the browser. Sign in
   with the account that has the subscription.

New chats, cron jobs and subagents started from the gateway default run on the
selected backend; a Bot with its own harness pin and an existing chat keep
theirs. The runtime keeps its token in its own profile
(`antigravity-acp/acp_token.json`), and Kiro Crew never stores it. The sandbox
leaves that file readable to the Antigravity runtime, so a shell the model
spawns inside it can read the token too.

If you have a Gemini API key instead, Antigravity reads `GEMINI_API_KEY` from its
launch environment. The `strands` backend's `google` provider is the other
key-based route: see the `agent.strands_provider`, `agent.strands_model` and
`agent.strands_env` rows under [Key Settings](#key-settings).

## Key Settings

```json
{
  "agent": {
    "provider": "acp",
    "approval_mode": "auto",
    "model": "auto",
    "reasoning_effort": "",
    "sandbox": "auto",
    "bot_name": "",
    "max_channels": 1,
    "max_channel_agents": 3,
    "max_subagents": 0,
    "spawn_min_memory_gb": 2.0,
    "soft_stop_budget_secs": 10.0,
    "completion_keep": "head",
    "completion_keep_chars": 3000
  },
  "session": {
    "timeout_secs": 3600,
    "autocompact_pct": 70.0,
    "pool_size": 0,
    "pool_agent": "",
    "pool_ttl_secs": 1800
  },
  "dashboard": {
    "url": "",
    "restore_sessions": false,
    "restore_window_minutes": 30,
    "qr_session_until_restart": true,
    "merge_queued_messages": false,
    "mcp_probe_timeout_secs": 15
  },
  "slack": {
    "allowed_users": [],
    "tracking_channels": [],
    "open_channels": [],
    "command": "kirocrew",
    "reactions": {},
    "reactions_enabled": true
  },
  "stt": {
    "enabled": true,
    "provider": "local",
    "streaming": true,
    "transcribe_region": "us-east-1",
    "language_code": "auto"
  },
  "memory": {
    "embedding_provider": "llama_cpp",
    "embedding_dim": 1024,
    "history_idle_hours": 3.0,
    "history_max_days": 365,
    "persistence_enabled": true,
    "inject_memory": true,
    "inject_lessons": true,
    "inject_activity": true
  },
  "skills": {
    "max_triggered": 0
  },
  "knowledge": {
    "auto_ingest_artifacts": false,
    "auto_add_documents": false,
    "auto_ingest_artifact_kinds": ["markdown", "text", "html", "json"],
    "folder_ingest_chunk_budget": 300,
    "dedup_every_n_sweeps": 12
  },
  "overnight_update": false,
  "timezone": ""
}
```

### Agent

| Key | Description | Default |
|-----|-------------|---------|
| `agent.provider` | Deprecated: `"acp"` is the only accepted value, so it changes nothing; the harness is `agent.acp_backend`. Not shown in Settings, still loaded and saved | `"acp"` |
| `agent.default_agent` | Default agent name for new sessions. Empty resolves from the agent config | `""` |
| `agent.crew_mode_agent` | The agent template a chat runs when conductor mode is turned on: the conductor unless set. Empty falls back to the default. Takes effect live for new chats; no gateway restart | `"kirocrew-conductor"` |
| `agent.member_branch_prefix` | The start of the git branch the gateway cuts for a bot's new worktree of a repository, before `<bot>/<repo>`: `"alice/"` gives `alice/reviewer/myservice`, so each person's bots can follow a shared remote's naming rules. Each part between slashes may use only letters, digits, `.`, `_` and `-`, may not start or end with `.` or `-`, has no `..` and no `.lock` ending, and is at most 40 characters; an empty value uses `crew/`, and so does a rejected one, with a warning. The first part must not be the name of a branch the repository has, such as `main`: git cannot cut a branch under it, and the bot gets no worktree there. Takes effect live for the next new worktree; one that already exists keeps its branch, and one made again after its folder was deleted takes the current prefix (its old branch stays) | `"crew/"` |
| `agent.kas_bundle` | Deprecated: ignored. KAS always runs Kiro Crew's own pinned `@kiro/agent` engine (a platform wheel's packaged copy, else the data home's `engines/kas/`, else the desktop app's staged copy; the gateway installs it under the data home when none is found; `kirocrew kas status` names the one in use) on Kiro Crew's own sign-in, and never kiro-cli. A saved value is still loaded and saved back as written, so no config file is rewritten; the gateway logs once that it is ignored | `false` |
| `agent.kas_api_key_sign_in` | Let Kiro Crew's own engine sign in with `KIRO_API_KEY` when Kiro Crew's own sign-in holds no identity, for hosts that cannot finish a browser sign-in such as CI and test machines. The key is read from the gateway's environment or the data home's `.env`. A stored Kiro Crew sign-in, even an expired one, still wins over the key (remove it with `kirocrew kas logout`) unless `agent.kas_api_key_first` is on, and with `false` a key that only sits in the environment has no effect on this route. On by default on every install. A `false` that a release from v0.14.0 to v0.17.0-rc.3 wrote into `config.json` on its own is removed once when the configuration loads, as a superseded default (`kirocrew config defaults` lists it); a value you set after that wins, and so does one in `config.local.json`. The commands, tools and MCP servers the engine starts do not inherit the key, but they run as the same user, so a command that reads the engine's own process environment can still read it. `kirocrew doctor` and the dashboard's sign-in card name the key as the sign-in in use, the model picker lists the models the key is served once a chat has started, and credit usage shows the balance of the key's account when Kiro answers for the key (otherwise it says Kiro Crew is running on a key and shows none); `kirocrew kas whoami` reports a usable stored Kiro Crew sign-in when there is one, even while the key comes first; with none it reports no Kiro Crew sign-in, and its text output names the key only when the engine signs in with it. In machine mode (`agent.kas_auth` `machine`) `whoami` checks only that the `agent.kas_token_path` file is readable and not empty, and reports a `machine` sign-in when it is. Sign out does not turn the key off: set this to `false` to stop using it, or on the **Kiro account** tab of Settings press **Remove key** for a key saved there (which also takes it out of the data home's `.env`) or **Stop using key** for a key set in the gateway's own environment while the engine uses it. A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | `true` |
| `agent.kas_api_key_first` | With `agent.kas_api_key_sign_in` on and `KIRO_API_KEY` set, Kiro Crew's own engine signs in with the key even when a Kiro Crew sign-in is stored. The stored sign-in is kept, and turning this off uses it again. Machine mode (`agent.kas_auth: machine`) and a workload identity still win over the key. The **Use this key instead of my sign-in** box of **Use a Kiro API key** on the **Kiro account** tab of Settings sets it; the box shows only while you are signed in and neither of those is in use. A saved key that is not in use shows **Use this key** on the same tab, unless machine mode or a workload identity is in use, which turns it on without replacing the key or signing out. A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | `false` |
| `agent.kas_persist_mcp_sign_in` | Keep a remote MCP server's OAuth sign-in across `kas` sessions, subagents, crons and gateway restarts. Kiro Crew stores the server's client registration and tokens in a dedicated encrypted vault under the data home (`kas/mcp-grants/`); it is not the Secrets vault, is not listed there, cannot be granted to a cron, and the agent cannot read it. `false` keeps each sign-in in the engine's memory, so every new session asks again. Only a JSON `true` turns it on; any other stored value, or a config file that cannot be read, keeps sign-ins in memory. The vault belongs to the gateway, so every session on it, a Shared Crew collaborator's included, reuses the sign-in, as with the `kiro` backend's own sign-in cache. An install that stored the old default `false` is moved to the new default once, at its next config load; a `false` set after that is kept. On an install that used Kiro CLI, the first gateway start with this on copies the remote MCP sign-ins kiro-cli kept (`~/.aws/sso/cache`) into this vault once, for each configured server with no `oauth` block or headers that the vault holds no sign-in for (one in the main agent, the global `mcp.json` or an agent's own `mcpServers`; not one only a workspace's `mcp.json` lists); kiro-cli's files are only read, and kiro-cli 3.x's `~/.kiro/secrets.json` is not. To forget stored sign-ins: set the key to `false`, stop the gateway, delete `kas/mcp-grants/` under the data home, and start it again. A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was. Also set in Settings → Connections & MCP → **Remember MCP sign-ins across sessions** | `true` |
| `agent.kas_repair_kiro_cli_extract` | When a `kas` start through kiro-cli's relay exits with `failed to canonicalize KAS server path` (kiro-cli's unpacked engine under its data directory's `kas/<version>` is incomplete, for example after a home directory was copied to another machine; kiro-cli 3.10's `runtime/<version>` layout is not moved), move that directory out of `kas/` to `<version>.kas-broken-<UTC time>` in kiro-cli's data directory (kiro-cli deletes untracked entries inside `kas/`) and start once more, so kiro-cli unpacks a fresh copy. Nothing is deleted; a moved `<version>.kas-broken-*` copy is never used again and can be deleted by hand. A directory changed in the last minute, or reached through a link, is left alone. With `false`, or when the second start fails the same way, the start fails with one message naming the directory and the `mv` command, and the warm pool stops respawning until the directory is moved. KAS now always runs Kiro Crew's own engine and never kiro-cli's relay, so this setting no longer has a start to repair | `true` |
| `agent.kas_refuse_plain_http_mcp_headers` | On the `kas` backend, stop relaying an MCP server's `headers` to a plain `http://` url on another host, so they are never sent unencrypted. The server then does not run, and the session-start notice names it. Off by default: Kiro Crew's local bridge sends the headers to that url, as before. A script cron's `ctx.call_tool` honours it too, refusing such a server by name. Only a JSON `true` turns it on. Read when a session starts; on while `config.json` or `config.local.json` cannot be read or the `agent` section is discarded, so a broken config does not drop it; a fixed `agent` section takes effect once Kiro Crew restarts | `false` |
| `agent.kas_fail_closed_web_fetch_blocked` | On the `kas` backend, a `toolsSettings.web_fetch.blocked` entry KAS cannot apply (one naming a scheme or path, other regex syntax, or one too long) makes that agent refuse every web fetch until the entry is fixed, and the session-start notice says so. Off by default: a plain-URL entry (a URL, or a URL followed by `.*`) is applied by Kiro Crew's own gate, which refuses a fetch it matches; any other such entry is named in the notice and refuses nothing. Only a JSON `true` turns it on. Read when a session starts; on while `config.json` or `config.local.json` cannot be read or the `agent` section is discarded, so a broken config does not drop it | `false` |
| `agent.kas_auth` | How Kiro Crew's own engine bundle gets its credential. `acp-callback` asks Kiro Crew, which answers from its Kiro sign-in. `machine` starts the engine with `--auth=machine`: it reads the token file in `agent.kas_token_path` itself, and Kiro Crew never opens that file. Honoured only while the `crew_client` feature preview is on; off, `machine` reads as `acp-callback`. Machine mode needs the cell keys below, and has no default service: a missing or non-https endpoint refuses the spawn (`machine_cell_missing`). A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | `"acp-callback"` |
| `agent.kas_token_path` | Machine mode: absolute path of the token file the engine reads. Kiro Crew only checks it exists, is readable and is not empty (`machine_token_missing` otherwise). A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | unset |
| `agent.kas_endpoint`, `agent.kas_control_plane_endpoint` | Machine mode: the engine's runtime and control plane endpoints, `https://` urls. Required. A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | none |
| `agent.kas_region` | Machine mode: the region the endpoints serve. Required. A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | none |
| `agent.kas_machine_env_drop` | Machine mode: a JSON array of environment variable names removed from the engine's environment, such as the one that carries the token on this host, so the engine reads the token file only. Kiro Crew's own API key is always removed. A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | `[]` |
| `agent.kas_bundle_url` | `https://` base `kirocrew kas install` fetches the engine manifest from (`<base>/kas/<version>/manifest.json`). Every artifact is sha256-pinned by the manifest and the manifest by the release, so this chooses where the pinned build is fetched from, never what is trusted. Non-https values fall back to the default | the project's release bucket |
| `agent.kas_sso_start_url` | The IAM Identity Center access portal URL the Company SSO sign-in form starts filled in with. The form stays editable, and the URL of this browser's last successful company sign-in still comes first. Empty uses the edition's default (the public build has none). A URL sign-in would refuse is ignored. Set it with `kirocrew config set agent.kas_sso_start_url <url>` | `""` |
| `agent.kas_sso_region` | The AWS region the Company SSO sign-in form starts filled in with, used only together with `agent.kas_sso_start_url` | `""` |
| `agent.native_skill_projection` | Launch each `kiro` backend agent under a Kiro Crew managed view (`kirocrew-skill-view-*.json` in the kiro agents directory) that serves skills through Kiro Crew's skill search, with `.kiro/settings/cli.json` in the workspace overlaid while it runs. `false` launches agents under their authored names, writes no view, rolls the workspace overlay back, and lets kiro-cli load skill metadata natively. Turn it off when you also run kiro-cli on its own against the same agents directory. `KIROCREW_NATIVE_SKILL_PROJECTION=0` disables it regardless of this value. A change restarts each chat's agent and nothing else: replies already running finish first, and each chat's next reply starts on a restarted agent and continues the conversation where it was | `true` |
| `agent.deepseek_env` | Provider keys handed to the DeepSeek Harness (`agent.acp_backend: deepseek`) as environment variables at spawn: a map of environment-variable NAME to a `secret://<vault name>` reference. Settings → Agent Harness → DeepSeek Harness → Provider key writes `DEEPSEEK_API_KEY` this way: it saves the key to Settings → Secrets as `DEEPSEEK_HARNESS_API_KEY` and maps `{"DEEPSEEK_API_KEY": "secret://DEEPSEEK_HARNESS_API_KEY"}`, leaving any other entry as it is. For another provider route's key, store it under Settings → Secrets, then map it here by hand. Any provider name the harness knows works. A plaintext value is refused at write time — the `config set` itself fails, so no key is ever stored in `config.json` — and, at spawn, so is a name the harness would forward to its own shell children, a name Kiro Crew sets itself, or one Kiro Crew's agent environment scrub strips: the session is refused before it starts, naming the offending key. Empty means no key — a locally served model needs none. Other backends ignore it | `{}` |
| `agent.strands_env` | Model-provider settings handed to the Strands harness (`agent.acp_backend: strands`) as environment variables at spawn, in the `agent.deepseek_env` shape: a map of environment-variable NAME to a `secret://<vault name>` reference. Only the names the Strands harness reads are accepted: `AWS_REGION`, `AWS_DEFAULT_REGION`, `AWS_BEARER_TOKEN_BEDROCK` (Bedrock, Bedrock Mantle), `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` (sent as `Authorization: Bearer`), `ANTHROPIC_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `GEMINI_API_KEY`, `OLLAMA_HOST`, `OLLAMA_MODEL`, `LITELLM_BASE_URL`, `LITELLM_API_KEY`, `LITELLM_MODEL`. Kiro Crew withholds every mapped name from the shells and code the agent runs. A plaintext value is refused at write time, except the four addresses `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`, `LITELLM_BASE_URL` and `OLLAMA_HOST`, which may be plain text. Every address must be `https://`, or `http://` to this machine; `LITELLM_BASE_URL` and `OLLAMA_HOST` may also use `http://` to a private-range IP address (not a host name), and `LITELLM_API_KEY` then crosses the LAN unencrypted. No redirect is followed on the `openai` and `anthropic` providers. A base URL the gateway itself inherited never reaches the harness: map it here. Any other name refuses the session before it starts. The harness runs sandboxed and cannot read `~/.aws`, so Bedrock needs `AWS_BEARER_TOKEN_BEDROCK` (a Bedrock API key) and `AWS_REGION` mapped here. Other backends ignore it | `{}` |
| `agent.strands_project` | The Strands Python project the `strands` backend runs: a path to its `agent.py`, or a folder holding one. Empty runs Kiro Crew's bundled minimal project. Either way Kiro Crew loads it through its own gate module, which attaches an ask-before-every-tool hook to every Strands `Agent` the project builds, so a project of yours needs no change. Its imports must be installed in the Python environment Kiro Crew runs Strands with (see the Strands row of the harness table). A project of yours runs only as the version `agent.strands_project_sha256` records. Other backends ignore it | `""` |
| `agent.strands_project_sha256` | The fingerprint of the `agent.strands_project` version you confirmed: a sha256 over every file in the project's folder (`__pycache__` left out). The project's code runs with your provider keys and outside the tool gate, so a session on your project starts only while the folder still matches; otherwise it is refused with the current value and the command that records it. Review the files, then run `kirocrew config set agent.strands_project_sha256 <value>`. Kiro Crew never records it on its own, and the agent cannot write it. A link inside the folder, an unreadable file, or more than 5000 files or 64 MB refuses. Packages the project imports from outside its folder are not covered. The bundled project needs none | `""` |
| `agent.strands_provider` | The model provider a new Strands session runs on: `bedrock`, `bedrock-mantle`, `anthropic`, `openai`, `google`, `ollama` or `litellm`. With `agent.strands_model` it becomes the Strands CLI's `--model <provider>/<model>` argument. A model picked for the chat wins over it. Any other value refuses the session before it starts. Other backends ignore it | `"bedrock"` |
| `agent.strands_model` | The model a new Strands session runs when the chat picks none, as an id for `agent.strands_provider`: Kiro Crew launches the Strands CLI with `--model <provider>/<model>`. `auto` passes no `--model`, so the provider's CLI default runs. Other backends ignore it | `"auto"` |
| `agent.strands_providers` | Your own model providers for the Strands harness, set up under Settings > Agent Harness > Strands > Your providers ([guide](../../../docs/guides/strands-providers.md)). A list of entries, each with `id` (a lowercase slug, not a built-in provider name), `preset`, `wire` (`openai-responses`, `openai-chat`, `anthropic`, `bedrock`, `bedrock-mantle` or `google`), `base_url` (the first three wires only; `https://`, or `http://` to this machine), `key` (a `secret://<vault name>` reference, empty only for a server on this machine; a plain-text key is refused at write time), `models`, `region` (the two Bedrock wires only) and `headers` (the first three wires only; up to 8 extra request headers, each a header name mapped to a `secret://<vault name>` reference; a plain-text value is refused at write time). A chat picks `<id>/<model>` in its model picker; that launch hands the harness only the entry's own key, base URL or region and its preset's flags, never `agent.strands_env`. A chat on a removed entry is refused at its next start, naming the entry. The dashboard writes the list one entry at a time, and no change card may carry it. Other backends ignore it | `[]` |
| `agent.approval_mode` | `"auto"` or `"interactive"` | `"auto"` |
| `agent.model` | Default LLM model for new sessions. `"auto"` defers to the agent config, then to Kiro's own default. Editable from Settings → Chat → Model; a per-session model picker overrides it for that session only | `"auto"` |
| `agent.reasoning_effort` | Default reasoning effort on models that support it. One of `""`, `low`, `medium`, `high`, `xhigh`, `max`; `""` defers to the provider/model default. A per-session override wins | `""` |
| `agent.role_models` | Per-role model pins, keyed `background` (background workers), `subagent` (spawned sub-agents), `subagent_light` (light spawns, while `agent.subagent_light_tier` is on), `optimizer` (Optimize prompt, which uses the `background` model while unset) and `ask_panel` (new [Ask Kiro Crew](computer-use.md#the-desktop-agent-mac) chats: unset, they start on Claude Sonnet 5.6 at low effort where your account offers it, else on your default model; `auto` starts them on your default model). A role is independent of `agent.model`: an empty or `auto` `background` role runs on `auto` (the provider picks), and an unpinned `subagent` role leaves the model to the provider default. A `subagent` pin shares the parent chat's runtime on kiro-cli and codex when no reasoning effort applies to the start, and otherwise runs each spawned sub-agent in its own runtime | `{}` |
| `agent.role_efforts` | Per-role reasoning effort with the same keys as `agent.role_models`. A role is independent of `agent.reasoning_effort`: empty uses the model's default effort, an empty `optimizer` uses the `background` effort, and an empty `ask_panel` is low only while its model is unset too. One more key, `bot_background`, has no model row: it is the effort of the turns nobody sent in a Bot's own chat (worker reports, work-ledger wakes, heartbeats), while the messages you type keep the Bot's effort; a card you click there counts as a turn nobody sent and runs at it too. Unset, a Bot's chat runs every turn at the Bot's effort, and `background` never reaches it | `{}` |
| `agent.optimizer_instructions` | The rewrite rules and examples Optimize prompt follows, set in Settings > Chat > Composer. Empty or blank uses the built-in instructions. The framing before them stays fixed: only the draft is rewritten, context and pasted content are data, and paste placeholders and `@` mentions are kept verbatim. At most 4,000 characters; a longer value is ignored | `""` |
| `agent.sandbox` | `"auto"` (the standard tier of Kiro Crew's own OS-level sandbox where that sandbox confines the spawn, which leaves `~/.aws`/`~/.ssh`/`~/.kube` visible for credential tooling), `"strict"` (where that sandbox confines the spawn, also hides `~/.aws` incl. `sso/cache`, `~/.ssh` bar `known_hosts`, `~/.kube`, `~/.config/gh`, `~/.npmrc`, `~/.pypirc`, `~/.netrc`, `~/.git-credentials`), or `"off"` (skip the Kiro Crew sandbox; the harnesses that need it, or on native Windows the Windows harness mask, are refused; [One harness sandboxed while the sandbox is off](#one-harness-sandboxed-while-the-sandbox-is-off) says what lets one start). On macOS, Kiro chats use KAS, even for a saved `kiro` selection. At an effective tier of `off` they run without a sandbox. A stricter value restarts each running session under it at its next turn; a looser one applies to sessions started after the change. See [Sandbox](#sandbox) | `"auto"` |
| `agent.codex_external_sandbox` | On macOS and Linux, run the commands of a Codex chat in Kiro Crew's sandbox alone, because Codex's own sandbox cannot start inside it. Needs codex-acp 2.17.0 or later (`npm i -g @agentclientprotocol/codex-acp@2`). Codex then asks before commands and patches, unless a rule saved in Codex allows them, and cannot open an interactive terminal. With an older codex-acp, or with a `CODEX_CONFIG` or `CODEX_PATH` you set yourself, Codex keeps its own sandbox. `false` also keeps it; a command then fails until Codex asks to run it without that sandbox. Either way an approved command can read every file Codex reads, including `~/.codex/auth.json`. Applies to sessions started after the change | `false` |
| `agent.sandbox_readonly_paths` | Absolute directories the sandboxed agent may read but never write, enforced by the OS sandbox. Kiro Crew's own masks and seals always win. See [Read-only paths](#read-only-paths) | `[]` |
| `agent.sandbox_readonly_exceptions` | Absolute directories strictly inside a `sandbox_readonly_paths` entry that stay writable. See [Read-only paths](#read-only-paths) | `[]` |
| `agent.streaming` | Stream response text as it is generated | `true` |
| `agent.bot_name` | Custom name the bot identifies as | `""` |
| `agent.session_sharing` | Subagents run as sessions on their parent chat's own process instead of a process each, on kiro-cli, codex and KAS (on KAS only when that process can close a session and keep its record, runs `@kiro/agent` 0.66.104 or newer, is not in KAS machine mode and serves no other chat). On KAS the agent steps of a workflow run started from a chat share that chat's process the same way (see [Where each step runs](workflows.md#where-each-step-runs)). A subagent given no `cwd` then works in Kiro Crew's workspace folder, so subagents running at the same time share one working folder. Other ACP backends ignore it. `false` gives every subagent a process of its own | `true` |
| `agent.subagent_light_tier` | Let a spawn mark a helper sub-agent as `light`. A light spawn runs on `agent.role_models.subagent_light` and `agent.role_efforts.subagent_light` for the model or effort its call left unset; a model or effort the call names wins, and a spawn that names an agent, crew or backend is unchanged. See [Light helpers](subagents.md#light-helpers). Off by default: every spawn then picks the model and effort it always has | `false` |
| `agent.subagent_light_lean_context` | While `agent.subagent_light_tier` is on, start a spawn marked `light` without the lessons and memory blocks, since a search, lookup or summarize helper rarely needs them. A spawn that sets `include_lessons` or `include_memory` to `true` keeps that block, and a spawn that names an agent, crew or backend is unchanged. See [Light helpers](subagents.md#light-helpers). Off by default: every spawn then starts with the context it always has | `false` |
| `agent.subagent_memory` | Whether a child the model starts gets the user's memory (preferences, stored facts, history, episodes, memory index) when its call leaves memory unset: a `spawn_run` / `spawn_sub_agents` child, a workflow `ctx.agent()` node or a `task_run` step. `full` loads it as always. `shadow` loads it and logs, per child, each memory block's size and estimated tokens that `withhold` would leave out (`Child memory shadow:` in the gateway log). `withhold` leaves it out and tells the child to ask `memory_recall`. A call that asks (`include_memory=true`, `ctx.agent(memory=True)`) always gets memory; one that sets `include_memory=false` never does. A spawn or task a person starts, a crew delegation and lessons are not changed. See [Context scope](subagents.md) | `"full"` |
| `agent.windows_background_qos` | Windows only, opt-in. Mark the separate processes that run a chat's task runs, and its subagents when the chat cannot host them itself (the shared subagent runtime), as background work when they start: below-normal priority (inherited by the git, build and test processes they run), a Job object CPU weight of 3 (Windows' default is 5), and EcoQoS. Priority and weight only matter when the CPU is busy, so the chat you are in gets it first; EcoQoS asks Windows to lower clocks and prefer efficiency cores, so it can slow that work even on an idle machine. Subagents that share the chat's own process (the default while `agent.session_sharing` is on) are not marked, because the chat runs in that process too. A task run a person opened is not marked when it starts the process; one that reuses a process background work already started runs marked until that process is replaced. Not covered yet: dedicated subagent processes (`agent.session_sharing` off, `keep`, a remote workspace), MCP gateway backends and cron scripts. Applies to processes started after the change; no effect on macOS or Linux. Not yet measured on a Windows host, so it stays off by default | `false` |
| `agent.chat_runtime_sharing_max_sessions` | How many dashboard chats one shared agent process serves before the next chat starts another, while the `chat_runtime_sharing` feature preview is on; the blast radius of one process dying. No effect with the preview off. Clamped to 1..64 | `10` |
| `agent.chat_runtime_sharing_harnesses` | Which harnesses may share one agent process between dashboard chats while the `chat_runtime_sharing` feature preview is on, as `{harness: true/false}` (shown under "ACP runtime sharing" in Settings > Developer > Feature previews). A harness switched off keeps one process per chat. An absent harness, or a value that is not `true`/`false`, takes its default; a name that is not a shareable harness is ignored. No effect with the preview off. Applies to chats started after the change | `{"kas": true, "codex": false, "claude": false, "goose": false, "deepseek": false}` |
| `agent.tool_search` | Defer MCP tool definitions so the model loads them on demand with `tool_search`. kiro-cli defers once either threshold below is exceeded; On KAS, an agent whose `tools` grants `tool_search` has its MCP tools deferred and loaded through KAS's own `tool_load`, except the few tools that are a built-in agent's own job (the default agent's `spawn_run`, `spawn_sub_agents` and `spawn_status` and its six most used small tools, `autonudge_stop`, `memory_recall`, `nothing_to_do`, `search_chat_history`, `skill_search` and `wait`, a worker's `work_brief` and `work_report` (and a dispatched worker's `spawn_run`, a Bot's worker's too, in a process the worker's chat starts itself), a conductor's dispatch and work-ledger tools, and `mcp_server_wait` for each of them, and in a Bot's own chat, and in a Bot's conducting worker, its dispatch and work-ledger tools and `nothing_to_do`), which stay direct unless `ASBX_KIRO_MANDATORY_MCPS` is set; an agent that grants no `tool_search` keeps them direct, because Kiro Crew lists each of its MCP tools in KAS's never-defer list (a whole-server `@server` grant is expanded from the tool list Kiro Crew already holds for that server, and a server it holds none for stays deferred), except a dashboard chat's own process: there such an agent's MCP tools are deferred behind KAS's own loader too, keeping only each tool named one by one (`@server/tool`), `mcp_server_wait` and the job tools, unless a gate in `acp/kas_engine_loader.py` keeps every tool loaded (see agent-spec-fields.md). On KAS, turning this toggle off keeps every agent's MCP tools direct, loader or not: Kiro Crew lists them in the never-defer list as for an agent that grants no `tool_search`. KAS ignores both thresholds. Other ACP backends ignore it. Kiro Crew's own MCP servers defer only when the spawn runs the pinned kiro-cli install (or its `kiro-cli-chat`) at 2.27.0 or later, or runs a `KIROCREW_KIRO_BIN` override or a kiro-cli found only on `PATH` that is itself at 2.27.0 or later (3.0.0 or later when it is named `kiro-cli` on macOS or Linux; a `PATH` install is checked inside the sandbox, so not on Windows and not until that check has answered); any other executable, or an older or unknown version, keeps them resident, and so does every spawn after a request is refused for a changed tool list, until the gateway restarts. On Kiro Crew's own KAS engine bundle (`agent.kas_bundle`) they always defer, because that engine keeps the request's tools list fixed when a deferred tool loads; the KAS relay follows the kiro-cli rule above. Setting `ASBX_KIRO_MANDATORY_MCPS` (comma-separated server names) in the gateway's environment overrides that never-defer list | `true` |
| `agent.tool_search_min_pct` | Tool-definition context threshold as a percentage; `0` with the token threshold also `0` always defers | `5` |
| `agent.tool_search_min_tokens` | Tool-definition token threshold; `0` with the percentage threshold also `0` always defers | `50000` |
| `agent.fallback_model` | Model used after the active model exhausts its transient-retry budget. `"auto"` defers to availability-aware routing; `""` disables fallback | `"auto"` |
| `agent.refusal_fallback_model` | Model one declined message is retried on when the active model's content filter refuses it (single-message; the primary returns on the next turn). `"auto"` uses the model the provider's refusal recommends; `""` disables the retry | `""` |
| `agent.max_channels` | Max concurrent agent channels (1-5) | `1` |
| `agent.max_channel_agents` | Max agents per channel (1-10) | `3` |
| `agent.log_level` | Persistent log level for the `kiro_crew` logger, applied at startup. The `--verbose` CLI flag overrides it | `"WARNING"` |
| `agent.soft_stop_budget_secs` | Seconds to wait for a cooperative cancel before hard-killing the session | `10.0` |
| `agent.request_limit_gate` | Pace every Kiro prompt in the gateway together once Kiro answers with its per-user request limit (`USER_REQUEST_RATE_EXCEEDED`). Every model and session count toward that limit. One throttle opens one cool-down for every session, 5 s at first and doubling to 30 s, or as long as Kiro states when that is longer (up to one hour), and caps the prompts in flight at half of what was in flight. The cap grows by half for each 10 s without a throttle and is dropped after 2 minutes without one. A turn a person typed in the dashboard waits only for the cool-down. A message from Slack or another chat app, a fleet wake and a cron can wait for the cap too, and they start before sub-agents. `resource_status` shows the gate. Until Kiro answers with that limit, nothing waits. `false` turns the gate off and sends every prompt at once. A change applies without a restart | `true` |
| `agent.request_limit_wait_secs` | How long a chat turn that Kiro throttled for the per-user request limit keeps re-sending through that gate before it ends on the throttle row with Resume (clamped 0-86400). Resume can send again only a message typed in the dashboard, so any other message that already waits at the gate when this time ends, such as one from Slack or a fleet wake, stays there until it is sent | `900` |
| `agent.max_subagents` | Max concurrent subagents. `0` = auto: the `agent.subagent_auto_max` ceiling (32), with free memory bounding each start through `agent.spawn_min_memory_gb` long before that on most hosts (sized from host memory when `agent.spawn_min_memory_gb` is `0`, 3 if host memory cannot be read). A pin of 1 or 2 is raised to 3, the floor an explicit cap keeps | `0` |
| `agent.subagent_timeout_secs` | Wall-clock deadline per subagent run, in seconds. `0` is no deadline. A positive value below 60 is raised to 60 at load. A running subagent keeps the deadline it started with. A stored `1800` or `10800` from an older default is kept on upgrade; `kirocrew config defaults --adopt agent.subagent_timeout_secs` removes it. A blocking `spawn_sub_agents` call collects for at most 2 hours whatever this is | `0` |
| `agent.subagent_max_credits` | Credits one subagent run may spend before it is stopped with its partial result kept, so the parent can continue it. There is no turn limit setting: a spawn's own `max_turns` is the only turn limit, and a `agent.subagent_max_turns` an older build stored is ignored and dropped on the next save. With no `max_turns` and no deadline this is the one bound on a run that never finishes. `0` turns it off. Only a harness that bills in credits (Kiro) counts toward it. How soon it stops depends on when the harness reports spend: one that reports credits as a prompt runs is stopped at the next tool call that asks for approval, or once the tool calls already running have returned; one that reports them only when a prompt ends (KAS) is checked then, so that prompt runs to its end, a prompt that finished normally is kept as the result, and no further prompt starts. | `5000.0` |
| `agent.subagent_max_depth` | How deep subagents may nest: a chat's own subagent is depth 1, its subagent depth 2. A spawn whose child would sit deeper is refused, and the refusal names this setting. Accepted range 1 to 10; a value outside it is refused at load with a warning and the default applies, it is never clamped. The concurrency cap and the memory floor still apply at every depth. Applies live, without a restart. | `4` |
| `agent.chat_turn_timeout_secs` | Wall-clock limit for one chat turn, in seconds. A turn that reaches it ends with a notice naming the limit. Clamped to 300–86400 (24h) and cannot be turned off; for work spanning many hours, use a monitor loop or a task instead of one long turn. Also set in Settings → Chat → Advanced → **Turn Time Limit**. One dashboard session can run under its own limit in the same range, set from its session menu under **Turn time limit** | `14400` |
| `agent.spawn_min_memory_gb` | Free memory (GB) that must remain available after a subagent start is admitted. A dedicated-process start is priced at what such a runtime settles at: about 1 GB until runs of that agent have been measured, then their learned size capped at 2 GB, never below `agent.subagent_cost_gb`. A start that shares its parent's runtime is priced about 0.35 GB lower. A nested start that shares its parent's runtime is admitted at the floor itself, since its parent already holds its memory. A spawn that does not fit waits in the queue, never refused: in the durable queue, or in memory for a temporary or incognito memory mode. It is re-checked when memory can have moved (a subagent ending, or a reading every few seconds while something waits, which also sees a warming subagent settle), and while another chat's subagents wait, a chat already running its share of dedicated subagents (weighted by `agent.lane_weights`) waits for its next top-level start. On macOS free memory here is the kernel's available figure (free + active + inactive pages, as `memory_pressure` reports) while swap can grow, and only the pages reclaimable without swap once its volume is nearly full, and a start also waits while the kernel reports memory pressure and one of this gateway's dedicated subagents is running. An install still carrying the old `4.0` default moves to `2.0` once; a value set back afterwards is kept. 0 disables the check, that wait included | `2.0` |
| `agent.subagent_queue_max_wait_secs` | Longest a subagent spawn may wait for memory, counted as the time `agent.spawn_min_memory_gb` has held it back, in the durable queue or in memory. Past it the spawn ends without starting: its parent gets the result `never started: waiting for memory (not enough memory freed up in time); retry once memory frees up` like any other subagent result, and the spawn leaves the parent's queued count. Time a spawn spends waiting only for a free slot is not counted. It also bounds the macOS memory-pressure hold: a start it has held that long with no other top-level start from the same chat beginning in the meantime ends without starting (a chat whose queue keeps starting does not expire the spawns waiting behind them, whichever `spawn_run` batch they belong to), and while one pressure episode lasts longer than this, new starts it would hold end at once. Applies live, without a restart. `0` waits without a bound | `1800` (30 min) |
| `agent.completion_keep` | Which end of the subagent transcript to keep in the completion event injected into the parent session: `"head"`, `"tail"`, or `"both"` (head + middle marker + tail) | `"head"` |
| `agent.completion_keep_chars` | Max characters retained in the completion event after applying `completion_keep`. `0` disables truncation. The full transcript stays on disk (see `subagent_result_ttl_secs`) | `3000` |
| `agent.subagent_result_ttl_secs` | How long a delivered subagent's `result.txt` is retained before the reaper prunes it, so the parent can read the full transcript on demand instead of re-running the subagent. Measured from the moment the completion reaches the parent, not from when the run finished | `3600` (1h) |
| `agent.model_context_tokens` | Context window, in tokens, that an exact model id is served with, for example {"server-a/org/model-7b": 32768}. The key is the id exactly as agent.model carries it, so two servers of the same weights stay distinct. A declared window budgets the first prompt of a new session, before the backend has reported one, and outranks the catalog and registry windows. A value is an integer from 1024 to 10000000, at most 64 entries are read, and an invalid entry is ignored with a warning. Empty by default: a model with no window of its own keeps the 1,000,000-token reference. Takes effect on the next config reload. | `{}` |
| `agent.env` | Environment variables set on every agent process Kiro Crew starts for a chat session, background session or subagent, on every backend, and therefore inherited by everything that agent runs: shell tool calls, the MCP servers the agent itself starts, and their children. Not the gateway, MCP servers the gateway hosts, or Kiro Crew's own one-shot helper commands. For non-sensitive configuration such as a proxy, a CA bundle, an AWS profile or a package registry, e.g. {"HTTPS_PROXY": "http://proxy.example:3128", "NO_PROXY": "localhost,127.0.0.1", "AWS_PROFILE": "dev"}. A value set here wins over the same variable in the gateway's own environment; variables Kiro Crew sets for the session itself still win over this map, except defaults it fills in only when a name is unset (agent.child_env_defaults, the pytest-xdist worker cap), which this map overrides. A name this map refuses is rejected when the setting is saved (kirocrew config set or a dashboard write fails and names the key and the reason), and dropped with a warning naming the key if a hand edit puts it in config.json. Values are stored in plaintext, so a name that looks like a credential, with a name segment that is or ends in KEY, TOKEN, SECRET, PASSWORD, PASSWD or CREDENTIAL (API_KEY, GITHUB_TOKEN, APIKEY), is refused: keep credentials under Settings > Secrets. GOPRIVATE and TOKENIZERS_PARALLELISM are not credential names. Also refused: names Kiro Crew or the sandbox owns (PATH, HOME, TMPDIR, DBUS_*_BUS_ADDRESS, KIROCREW_*, KIRO_*, OPENCODE_*, ...); names known to make a shell, the loader, a runtime or a tool run code the command did not name (LD_*, DYLD_*, PYTHON*, NODE_OPTIONS, BASH*, SHELLOPTS, PS4, ZDOTDIR, IFS, SSH_*, GIT_* except GIT_TERMINAL_PROMPT and GIT_SSL_CAINFO, and any name ending in PATH, LIB, OPT, OPTS, OPTIONS, FLAGS, COMMAND, SHELL, EXECUTABLE, EDITOR, PAGER, ASKPASS, BROWSER, ...), including the location of a config file a tool may read a program from (KUBECONFIG, AWS_CONFIG_FILE, any name ending in CONFIG, CONFIG_DIR, CONFIG_FILE or CONFIG_HOME); the variables that move a harness's sign-in directory (CLAUDE_CONFIG_DIR, CODEX_HOME, XDG_CONFIG_HOME, XDG_DATA_HOME, ...); and names the agent environment scrub removes. Takes effect for agent processes started after the change: warm pooled processes and the shared background process are replaced, while a session that is already running, and subagents sharing its process, keep the environment that process started with. | `{}` |
| `agent.child_env_defaults` | Environment variables given to every spawned kiro-cli process (chat sessions, background sessions and subagents) ONLY when the variable is not already set in the environment it inherits. kiro-cli sizes its thread pools by core count, and every thread counts against the agent slice's task ceiling, so where that ceiling is in force (Linux with the agents slice) a name left out of this map defaults to min(cpus, 4) for TOKIO_WORKER_THREADS and RAYON_NUM_THREADS; on other hosts no default is set. kirocrew doctor shows the value in force. A value set here wins, e.g. {"TOKIO_WORKER_THREADS": "8"}. Only TOKIO_WORKER_THREADS and RAYON_NUM_THREADS are accepted, each a decimal integer string from 1 to 1024. kirocrew config set with a key and a value refuses any other name; an entry that reaches the file anyway (a hand edit, config set --file, a value that is not such a string) is ignored with a warning. Kiro Crew's own agent environment scrub still applies. Every process the agent runs (tools, MCP servers, your own programs) inherits these variables too. Takes effect on the next spawn. | `{}` |
| `agent.subagent_cwd_allowed_roots` | Directory roots under which spawn_run's cwd parameter is permitted. Values support ~ expansion. Empty list disables cwd overrides; a sub-agent run spawned without a cwd still continues in its own run directory. While `config.json` or `config.local.json` does not parse, the list reads as empty and every cwd override is refused until the file parses again. | `["~/workspace", "~/workspaces", "~/workplace", "~/workplaces"]` |
| `agent.adaptive_slow_start` | Until the gateway first meets corroborated host pressure, let a cap below its ceiling DOUBLE per clear 5-second window (on one completion and real demand) instead of climbing +1 per clear 30-second window, bounded by max_subagents (subagent_auto_max when it is 0). The execution cap starts at that ceiling, so this is how a cut cap climbs back. The first pressure ends slow start for the life of the process. Set false to climb +1 per clear 30-second window from the start. Slow start earns an increase on one completion plus real demand; congestion avoidance earns each +1 after one full wave of the CURRENT cap completes (at most 20 runs). Alternatively, fresh stream progress with queued work and no provider throttle can earn one probe slot per clear window without a completion; this never earns doubling or relaxes the initialization gate. | `true` |
| `agent.apps_trusted` | Per-app grants for third-party execution — the narrow form of apps_allow_third_party. An app whose manifest name appears here is admitted to run Python hooks, its backend, lifecycle scripts, and openCommand; every other third-party app stays blocked. Only a JSON array of app-name strings is honoured, and no wildcard entry is accepted (use apps_allow_third_party to trust all). | `[]` |
| `agent.apps_ui_stream_timeout_secs` | Total transfer deadline, in seconds, for ONE response body on the unauthenticated /apps/{name}/ui/ route. Clamped to 5..600; a value that is not a whole number loads as 30. Read per request, so an edit applies without a restart. There is no off switch: the route holds eight descriptor permits, and this deadline is what stops a client that quits draining its socket from holding one for as long as it stays connected — eight such clients would otherwise stop every app UI on the host. Raise it only when a real transfer on this host needs longer than the default allows. | `30` |
| `agent.notify_override_expiry` | DM the Slack owner when a time-limited safety override (YOLO) expires. Disable to silence the recurring expiry DM; the dashboard banner still shows. | `true` |
| `agent.kas_workflows` | Developer opt-in to Kiro Agent's (KAS) own workflow engine, off by default. When on, the model of a dashboard chat whose agent allows every tool, lists `run_workflow`, or has the shell and file writes can start Kiro Agent workflow runs. A chat whose agent has fewer tools gets no workflow tools, and neither does a chat whose session runs in a remote workspace, because the workspace's tools replace its agent's shell and file writes. The dashboard can start, follow and answer runs, and the gateway reconnects a chat's interrupted runs when it starts. Turning it off or on applies from each chat's next message, channel message or background job reply, on the same session with no restart; a turn already running keeps its tools to its end. Workflow runs already going continue, every permission request from their steps is refused while it is off, and so are Pause, Resume and Retry. Kiro Crew keeps track of up to 1,024 chats since the gateway started, and an older one gets the change when its session next starts or loads. Needs Kiro Agent 0.66.187 or later: with an older engine every chat starts with workflows off. No effect unless the backend is Kiro Agent. | `false` |
| `agent.kas_auto_background` | A long command in a Kiro Agent chat that gets background jobs (which needs `agent.agent_started_turns` on and an engine that offers them; see `dashboard.feature_previews` below, which says which chats get them) moves to a background job on its own after a while, or within a few seconds when you send a message into the running turn, and the chat goes on. A background job, a server included, runs for at most 2 hours; then Kiro Crew stops it and says so in the chat. `false` turns off only those automatic moves: a command that starts in the turn stays there until you move it (**Move to background** under a running call's tool row, or ⌃⇧B on macOS and Alt+Shift+B elsewhere, a shortcut the open chat takes only while its engine can move a call), and a command the model itself starts in the background still runs there. A cron run or a `spawn_run` sub-agent keeps moving them. A stored `false` is the only value that turns it off. Applies to chats started or resumed after the change. Settings → Chat → Advanced → **Move long commands to the background automatically** | `true` |

**Tool Search restart compatibility:** automatic fresh-session replay after a restart currently applies to direct dashboard conversations. Messaging-channel and dashboard-linked channel sessions continue using native session resume; if a deferred tool remains unavailable after one of those sessions resumes, set `agent.tool_search` to `false` until channel dispatchers support the same replay-settlement contract.

### Session

| Key | Description | Default |
|-----|-------------|---------|
| `session.timeout_secs` | Idle session timeout in seconds (0 disables the idle sweep). Work the session's backend still does after its last turn, such as a sub-agent or a background command, can keep it up to one more of these windows | `3600` (60 min) |
| `session.automated_idle_timeout_secs` | Idle timeout in seconds for a session whose last turn no person sent: a scheduled job, a loop wake, a sub-agent completion or an app waking a chat. A message you send, from the dashboard or a chat channel, puts the session back on `session.timeout_secs`. Used only when it is shorter than `session.timeout_secs`, and not while that is `0`. Backend work can still keep a session up to one more of these windows, as with `session.timeout_secs`. `0` turns it off. Re-read every cleanup tick, so a change needs no restart | `0` |
| `session.idle_exempt_keys` | Session keys the idle timeout never ends, for a chat that automation wakes hours apart and that would otherwise start cold on every wake. A dashboard chat's key is `dashboard:` followed by the `sid` in its URL, unless the tab is linked to a cron job or a channel thread, which uses that link's key instead (for example `cron:<job id>`). Closing a dashboard or cron tab still ends its process; a channel thread's session belongs to the channel, so closing its viewer does not. `session.watchdog_rss_max_mb`, when set, still applies. A listed session with no tab, such as a cron job that runs without one, keeps running even after its job is deleted, so take a deleted job's key off the list. The RSS limit or a gateway restart still ends it. On the kiro-cli or KAS backend, a Kiro sign-out from the dashboard ends it at once, whatever account it signed in with. After any other switch or sign-out of the Kiro account it signed in with, the next dashboard chat turn ends it, and so does the next session start or reuse elsewhere, such as an agent cron run, a channel reply or a task step, unless Kiro Crew then cannot tell which account is signed in, as with a social login. A session that is mid-turn then ends later instead, when its next turn starts or at a later dashboard chat turn or session start. Re-read every cleanup tick, so a change needs no restart. At most 10 keys of up to 512 characters each are kept, because each listed key can keep a whole kiro-cli process tree running; a longer key is dropped, not cut short, and the gateway log warns once per load when any key is dropped | `[]` |
| `session.empty_response_auto_continue` | After two consecutive empty model responses, send transcript-visible `continue` nudges on the same session | `true` |
| `session.empty_response_max_continues` | How many `continue` nudges may run back to back before the give-up card (clamped 1-10; above 1 the notice shows "recovery N of M") | `1` |
| `session.autocompact_pct` | Context usage percentage at which auto-compaction triggers (5-90). Lower compacts sooner and keeps per-turn cost down; higher retains more conversation before rewriting it. Applies to new installs: an existing `config.json` keeps its stored value. On the KAS backend it does not trigger compaction: KAS decides when to compact on its own. A threshold set for one chat or by its agent does: Crew compacts that chat there with `session.compaction_method` when the KAS engine offers the compact command. Background compaction (`session.background_compaction`, on by default) can take over for a KAS dashboard chat that is not a cron, Incognito or Temporary chat, has a known model window of 400,000 tokens or more and an effective setting (the chat's, its agent's or this one) of 50 or more: with that setting capped at 80 as the switch line, Crew writes a summary in the background from ten points below it and, at the start of a later turn at or over the line once that summary is ready, switches the chat to a session seeded with it. Any other chat, or a session whose summary was dropped, compacts as an ordinary KAS chat does (see [Troubleshooting](troubleshooting.md#context-window-filling-up)) | `70.0` |
| `session.background_compaction` | On a Kiro Agent dashboard chat (not a scheduled job's chat) whose `session.autocompact_pct` is 50 or more and whose model window is 400K tokens or more, write the summary in the background from 10 points below the lower of the threshold and 80 while the chat keeps working, and move the chat to a new session seeded with it between two turns, instead of stopping a turn to compact. Other chats keep the usual compaction. Settings > Chat > Advanced, beside Auto-compact. A `dashboard.feature_previews.background_compaction` switch saved by an older build is not carried over: it is ignored and dropped on the next save | `true` |
| `session.context_cap` | Trim a goal conductor's chat (`kirocrew-conductor`) or a Bot's own chat (`kirocrew-mate-conductor`, its Heartbeat, check-ins and worker reports included) on the KAS backend at the start of a dashboard turn, only once its prompt cache has expired. A chat over 200K tokens whose previous turn ended 5 minutes or more before starts that turn on a new KAS session. A chat whose cache is still warm is never trimmed, at any size: it keeps its session until the cache expires or KAS's own compaction runs. A turn that ends over the line also arms one idle check: once the chat has sat idle for the cache's life plus 60 seconds, with no turn running, nothing queued and no job, wake, Kiro Workflows run or background compaction, the same check runs then and can trim the chat before its next turn. A chat linked to a channel, or whose session another open tab also reaches, is never trimmed idle and keeps only the turn-start check. After an idle trim the new session starts early only while `session.eager_spawn` is on; otherwise the next message starts it. The turn start still checks as before. No check trims a chat while its background job runs or the job's result is still to be told. The new session's first prompt carries a note about the trim, the chat's session-ledger snapshot, one line per stored tool result (`tool_call_id`, tool, short arguments, output size; the newest 100) and the newest messages as text, up to about 90,000 tokens: the characters per token are measured off the chat's previous trim (1.6 before the first), and the text never runs past 270,000 characters. Tool output and older messages leave the model's context and stay in the chat's transcript: `get_chat_session` with `tool_call_id` returns one stored tool result (up to 8,000 characters), and `search_chat_history` finds older messages. The chat shows nothing about a trim, and the transcript gains no row. No model call is spent, and KAS's own compaction is unchanged. A trim waits while a question card or approval is pending, sub-agents are attached, a `reset_conversation` is queued or another turn holds the session. Read at each turn start, so a change needs no restart. A Bot keeps its Focus, rules, goals, memory, schedules and linked thread: they are read again into the new session. A Bot's wake still cannot call `reset_conversation`. Other agents and backends are not affected, and neither is a session a channel runs without a dashboard chat; a linked channel's message on a conductor's dashboard chat is a dashboard turn and is checked like one | `true` |
| `session.worker_context_cap` | Trim a dispatched worker's chat (`kirocrew-worker`) or a Bot's worker's chat (`kirocrew-mate-worker`) on the KAS backend the same way as `session.context_cap`, with a 300K-token line: a worker chat over 300K tokens whose previous turn ended 5 minutes or more before starts that turn on a new KAS session with the same note, tool-result list and text tail. A warm cache is never trimmed. Off by default; `session.context_cap` does not turn it on | `false` |
| `session.idle_compaction` | When a dashboard chat has been idle for slightly less than its backend's prompt-cache lifetime, compact it once so your next turn re-sends a summary instead of the full history. It saves credits only on large chats you come back to: each idle compaction is an extra model call that can cost about as much as one or two replies in that chat, even if you never return, if you return just after it starts you wait for it to finish, up to the compaction wait limit plus about 20 seconds (5 minutes by default), and the summary loses detail from earlier in the conversation. The dashboard shows the cost of a reply below it when that cost is known. Lifetimes used: kiro-cli 300 s (compacts at 255 s idle), codex 30 minutes (compacts at 27 minutes), Claude from the tier its launch names (`session.claude_prompt_cache_ttl`, or `CLAUDE_CODE_PROMPT_CACHE_TTL` in its environment: `5m` compacts at 255 s, `1h` at 54 minutes) and skipped when none is named; every other backend is skipped. Channel threads, cron jobs and sub-agents are never idle-compacted. Also set in Settings → Chat → Advanced → **Compact Idle Chats Before Cache Expiry** | `false` |
| `session.idle_compaction_min_context_pct` | Context usage percentage below which an idle chat is left alone. Below about 40% a compaction costs more than re-sending the history it replaces, so values below 40 are raised to 40 (40-90). A value above 90 is capped at 90. Also set in Settings → Chat → Advanced → **Idle Compaction Minimum Context**, which is disabled while idle compaction is off and says when it saved a value other than the one typed | `50.0` |
| `session.claude_prompt_cache_ttl` | No UI control yet. How long the Claude Code backend keeps a dashboard chat's prompt cached between turns (Bot threads and conductor chats included): `1h`, `5m` or `auto`. Crew sets `CLAUDE_CODE_PROMPT_CACHE_TTL` to it when the chat's Claude Code starts. With `1h` a reply after an idle break of up to an hour re-reads the history at the cached rate (0.1x the input price) instead of writing it again; each cache write costs 2x the input price instead of 1.25x, so `5m` is cheaper for chats you answer within five minutes. `auto` sets nothing and leaves Claude Code's own choice (one hour on a subscription within plan usage, else five minutes). Scheduled jobs, sub-agents and other non-chat sessions are left to Claude Code. A `CLAUDE_CODE_PROMPT_CACHE_TTL`, `FORCE_PROMPT_CACHING_5M` or `ENABLE_PROMPT_CACHING_1H` already in the environment (`agent.env`, the gateway's), or a `promptCacheTtl` or one of those names in a Claude Code settings file, wins. Applies to chats started after the change. | `"1h"` |
| `session.compact_wait_secs` | Seconds to wait for a compaction to finish: automatic, the task runner's context-overflow compaction, and a manual `/compact` on any surface (dashboard, chat channels). Past it, the session manager's automatic compaction and the task runner's compaction restart the session, a chat channel's near-limit compaction gives up and keeps the session, and a manual `/compact` reports that it timed out. `0` (the default) uses the built-in budget. A positive value below 60 is raised to 60 and a value above 3600 is capped. Raise it on a host where compaction on a large context window regularly needs longer than the built-in budget; a stuck compaction also waits the full budget | `0.0` |
| `session.compaction_method` | What the threshold runs: `native` (the agent summarizes the whole context in place) or `soft` (a fresh session carrying only the recent turns, with no summary call; older turns leave the agent's memory). On DeepSeek, `native` instead restarts the session with no summary. `soft` runs in dashboard tabs only; when it would not free enough context, or cannot run, `native` runs. Also set from Settings > Chat > Advanced | `"native"` |
| `session.pool_size` | Number of pre-spawned kiro-cli processes kept ready for instant session start. 0 disables. `session.eager_spawn` hides a new chat's startup only while someone types; a first message that arrives with its chat (a dispatched worker, `session_send`, cron, Slack) pays that startup, several seconds, before the agent sees it. Set `1` on a host that takes that traffic, so such a session of `session.pool_agent` claims a process that is already started. Each pooled process costs about 110 MB | `0` |
| `session.pool_agent` | Agent for warm-pool processes. Empty uses `agent.default_agent` | `""` |
| `session.pool_ttl_secs` | Max age in seconds for pooled processes, discarded at claim time. 0 disables | `1800` |
| `session.eager_spawn` | Create a chat session when its slot is created, switched, or retargeted instead of waiting for the first message | `true` |
| `session.archive_retention_days` | Days to keep compacted/rotated session archives before auto-cleanup. `-1` disables cleanup. While `config.json` or `config.local.json` does not read or parse, no expired archive is deleted. A long dashboard chat keeps its older messages in this archive too, and from 0.18 on the cleanup leaves those until you delete the chat. An older version does not know the mark: if you go back to 0.17, its cleanup deletes the ones past this age, and coming back to 0.18 does not restore them. Before you go back, copy `sessions/archive/` in the data home, or run `kirocrew config set --local session.archive_retention_days -1` and check that `kirocrew config get session.archive_retention_days` prints `-1` | `30` |
| `session.crew_log_carry_prime_max_units` | A slot that has no saved state to carry from (after an upgrade that adds a carried fold) is read once in the background, so its older crew logs can be closed and collected. This is the most units that read may span; a slot with more units is skipped and its older crew logs stay open. `0` never reads | `4096` |
| `session.crew_log_writer_lanes` | How many crew log units the gateway writes at once. Each lane is a thread that holds one unit at a time, and a slot's units share one lane, so a slow unit holds one lane, not all. `0`, the default, scales with the machine: a quarter of its cpus, at least `4` and at most `32`. Applies at the next gateway start | `0` |
| `session.file_changes_keep_turns` | How many of a dashboard chat's most recent file-changing turns keep the before and after copies their file-change card diffs. An older turn's card lists its files marked "File only", and the rows that held its copies are written to the session archive first, where `session.archive_retention_days` applies. Rows still in the chat's in-memory window are never changed. Applied when a save re-reads the older part of the transcript: the first save after a restart, after another process appended to the chat, or after the window trims. `0`, the default, keeps every turn's copies, so nothing changes until you set a count | `0` |
| `session.kas_delete_delay_secs` | On the `kas` backend, seconds a task-runner session's record, and a reused workflow worker's previous conversation, stay on disk after the session ends before Kiro Crew deletes them. The session leaves the engine's memory when it ends either way. `0` deletes the record when the session ends. At most `86400` (one day). Incognito and temporary sessions, and a `kirocrew run` started inside an agent's sandbox, are deleted when they end whatever this says. Needs a KAS engine that advertises `sessionCapabilities.close`; an older one deletes at once. The delay is the earliest time the record is deleted: the delete runs on a later session cleanup tick. A record that comes due while another backend is selected waits until `kas` is selected again. Other backends ignore it | `0` |
| `session.search_scan_window` | How many of the most recently changed session transcripts a session search reads: the dashboard search, `search_chat_history` and a chat channel's session picker. An older session is not searched; when that leaves sessions out, the results say how many were searched out of how many there are ("Searched the 2,000 most recent of 2,150 sessions"), and offer the next older window: a **Search the next 2,000 older sessions** button in the dashboard's Older Sessions pane, a `window` argument to `search_chat_history`. Each window reads at most this many transcripts, and together the windows search every session once; an older window reads them without the search index, so it is slower than the newest one. A search that hides incognito and temporary sessions (`search_chat_history`, a chat channel's session picker) leaves them out of every window and every count, so they take no window slot. A `title:` search with nothing after its term reads titles only and is not held to the window. A larger window makes each search read more transcripts; memory stays bounded by the search caches' byte ceilings. Clamped to 100-100000. Read at each search, so a change needs no restart | `2000` |
| `session.semantic_search` | Let session search find a conversation by describing it, as well as by its words. While on, the session index worker cuts each session into chunks with the embedding model's tokenizer, once the session has been quiet for two minutes, and keeps them in `sessions/.index/session_vectors.db`; the gateway then embeds them with the local embedding model at background priority, so an interactive search or memory recall is served first. Nothing is embedded while `memory.embedding_provider` is `"ollama_http"`, so no transcript text leaves the machine. Incognito and temporary sessions are never read. Deleting a session removes its chunks. Turning it off stops chunking and embedding; a session made private or deleted afterwards still loses its chunks. A session search then also ranks the window's sessions by the meaning of the query and returns up to 10 of them, each labelled as a meaning match with the passage that matched; a query of at least 12 characters that occurs whole in the best text match keeps that session first, and while fewer than 90% of the sessions in the search window are embedded the text matches come first. With `"ollama_http"`, search stays text only. Read at each worker pass and each search, so a change needs no restart | `false` |
| `session.watchdog_rss_max_mb` | Recycle an idle session when its process tree resident memory grows past this many MiB. The default 4096 sits above a fresh session with up to about 25 local MCP servers and still stops a runaway one. Local MCP servers set the size of a fresh process: measured on Windows, about 0.6 GB plus 0.11 GB for each one, so 3.3 GB with 26 servers, 7 GB with 57 and 10.6 GB with 93 (Linux and macOS count memory differently). The watchdog therefore takes a process's size at its second reading of it, about five minutes after the first, which can catch the servers still starting. A process above the ceiling then is taken to be that large by design: it is left running, with no notice, and is recycled only once it passes twice that size. The readings are taken while the chat is idle, so this also holds for a chat whose first turn made it large. It does not hold for a process the watchdog read under the ceiling more than about twelve minutes before (two and a half of its five-minute checks, so a chat that was busy at one check is not mistaken for one that grew), which has grown and is recycled, nor for a chat the watchdog recycled in the last 24 hours: that chat is judged as described at the end of this entry. 0 disables; the internal background runtime recycles once it grows past 1536 MiB, or past this value when it is lower. A session with a turn in flight is never recycled. When a recycled session comes back over the ceiling, it is recycled again; after three recycles in a row the watchdog stops and leaves it running for up to a day unless its memory doubles, and the chat then names this setting. `kirocrew status` and `kirocrew doctor` show the ceiling next to the gateway's own resident memory | `4096` |
| `session.pressure_recycle` | When memory stays critical or stalling and the memory guard finds no tool process to stop, recycle idle chats one at a time, oldest first, until memory recovers. Helps when many idle chats, each under `session.watchdog_rss_max_mb`, fill memory together. Never recycles a chat with a turn running, sub-agent work attached or background work started recently, and never a persistent or channel chat, one exempt from the idle sweep, or one waiting on a background job or workflow. The chat says why its next turn starts fresh. Read live | `false` |
| `session.pressure_recycle_hold_secs` | How long memory pressure must hold before the pressure recycle starts (10-3600) | `60` |
| `session.pressure_recycle_min_idle_secs` | How long a chat must have been idle before the pressure recycle may recycle it (300-86400) | `1800` |
| `session.pressure_recycle_stop_psi` | The pressure recycle stops once memory is no longer tight or critical and the memory stall figure (PSI full avg10) is at or below this (0-10) | `5` |
| `session.watchdog_end_leftovers_mid_turn` | A command the agent runs can leave a process running after the command itself ends, for example a job inside a shell command that timed out. That process counts toward `session.watchdog_rss_max_mb`, and an idle session over the limit is recycled with it. During a turn the session is never recycled, so Kiro Crew logs those processes (pid, size, name) and posts one notice in the chat. Turn this on to end them during the turn as well. Off by default, because such a process can be work the agent started on purpose. Linux only. Re-read every cleanup tick | `false` |
| `session.harness_background_hold_secs` | On the Claude backend, how long after the agent starts background work (a Workflow, or a command run in the background) the idle timeout and `session.watchdog_rss_max_mb` still leave its session running. Claude Code does not report when that work ends, so after this time Kiro Crew treats it as finished and the session can be ended; when the idle timeout or a closed tab then ends it, the gateway log warns and a notice in the chat says the background work may have been stopped. Raise it for work that runs longer than an hour. Kept between 300 and 86400; a value outside that range is set to the nearest bound and the gateway log warns. Twice `session.watchdog_rss_max_mb` still ends a session inside the hold. Other ways to keep long background work alive: list the chat in `session.idle_exempt_keys` and keep its tab open, raise `session.timeout_secs`, or start the work with `spawn_run` / `workflow_run`, which the sweep tracks. Re-read every cleanup tick | `3600` |
| `session.reconcile_max_kills` | Unowned root candidates the runtime reconciler may signal the process tree of in one pass — one candidate can signal several processes. The ceiling equals the default, so this setting can only lower the budget, never raise it. Lower it where more than one install shares this data home: the agent slice is keyed on the data home, so a runtime owned by another install has no record here and reads as unowned. `0` leaves the kill arm observing — it still publishes the `unowned_alive` / `owned_dead` leak reading and audits each candidate it would have signalled as `would_kill`, and signals nothing. The same budget caps one **Reclaim** of the dashboard's Leaked agent runtimes report, so `0` there refuses every candidate. Re-read every cleanup tick, so a change needs no restart | `5` |
| `session.max_per_creator` | How many live sessions one creator may hold. A creator is a Bot's own chat, a conductor, or any session that opens other sessions. A creator that holds this many cannot open, fork, revive or take over another until it closes one; the refusal says how many it holds and names this setting. The chats you open yourself do not count. Range 10-450: a value outside it is clamped, and a value that is not a whole number loads as the default. All sessions together still stop at 500, so the highest setting leaves 50 for everyone else. Read at each create, so a change needs no restart. Change it in Settings > Chat > Sessions > Sessions per creator | `50` |

### Dashboard

| Key | Description | Default |
|-----|-------------|---------|
| `dashboard.url` | Dashboard URL for remote access | `""` (localhost only) |
| `dashboard.restore_sessions` | Restore sessions on restart | `false` |
| `dashboard.audit_secret_reads` | Write a security log row each time the gateway reads a vault secret: the secret's name, the module that read it (`caller`) and the function that asked (`purpose=`), never the value. A read run on a worker thread with no calling code of its own names `unknown`, and a name past 128 characters is clipped. Repeat reads of one secret by one caller and function share one row per 10 minutes, and the next row counts them as `repeats=N`. Rows land in the security event log as `api_access` with operation `secret_read`. The MCP gateway process, which resolves MCP servers' `secret://` references, writes rows too. An audit write that fails never fails the read. Takes effect on the next read; no restart (within 30 seconds in the MCP gateway process) | `false` |
| `dashboard.sessionless_internal_calls` | What the gateway does with an internal call that names no session and comes from a process it cannot place outside the agent sandbox. `log` admits it and writes an `internal_auth.sessionless_caller` row to the security event log (outcome `would_deny`, one per caller and path every 10 minutes); `enforce` refuses it with 403 `session_required`; the default stays `log` until that log shows no Kiro Crew tool of this shape. A call that names no session from an app backend this gateway started answers 403 `app_token_required` in both modes on every path outside that app's own `/api/apps/<app>/`; a backend uses its app token. Over a unix socket `enforce` also refuses a backend process that the check for a process on the host does not verify, such as one of a backend that is being stopped. A caller whose process cannot be identified is refused in both modes, on Windows too. That can also be a command on the host, now and then: a process above it ended, or an app backend exited, while it was looked up. Run the command again. A host caller the check cannot place (a gateway service with a private mount namespace) is counted as sandboxed. Shown read-only on the Advanced page. Takes effect on the next call; no restart | `"log"` |
| `dashboard.unattested_session_keys` | What the gateway does with an internal call over loopback TCP that declares a session key no transport can prove is the caller's own (no kernel peer attestation and no valid `X-Session-Token`). `log` (default, today's behavior) records a `would refuse:` WARNING and answers the request as before; `enforce` refuses it with 403 `session_required`. A blank key and `dashboard:ui` are exempt. Over the dashboard's unix socket the key is kernel-attested already, so this only reaches TCP callers. The session and work ledger routes refuse such a key (403 `session_unattested`) in either mode. Shown read-only on the Advanced page. Takes effect on the next call; no restart | `"log"` |
| `dashboard.turn_cache_estimate` | Mark a reply's footer "Cache likely rebuilt" when the backend reports no cache counts and the turn started after a pause longer than the model keeps the conversation cached. An estimate from the clock, not a reading; backends that report cache counts are unaffected. Read at the end of each turn | `false` |
| `dashboard.restore_window_minutes` | Minutes after restart within which sessions can be restored. The same window decides which channel conversations show in the chat list, which takes a change within a minute. `0` = no limit. Settings saves a value within 0-1440 | `30` |
| `dashboard.idle_slot_sweep_days` | Days a session may sit idle before the hourly sweep archives it to History. The sweep runs only while 450 or more sessions are open (the live cap is 500). It keeps pinned sessions, app sessions, the session in the foreground, sessions with a running turn, a pending approval or sub-agents, crew worker sessions and sessions an auto-nudge loop drives. A restart also restores at most 400 open tabs, newest first, and leaves the rest in History. Both paths post one notification that links to History. A folder's **Chat expiry time** (hours, in the folder's settings; a subfolder without one uses its parent's) replaces this for the sessions in that folder: the same sweep archives them once idle that long, whatever the session count, keeps the same sessions, and posts no notification. Applies at the next hourly pass, with no restart. `0` = this setting never archives (a folder's Chat expiry time still applies) | `7` |
| `dashboard.qr_session_until_restart` | Keep a phone signed in for as long as the gateway process runs. Ordinary idling no longer signs it out; a gateway restart does, and so does going 30 days untouched (the refresh credential's lifetime, renewed on each visit). Turn off for a timed session that expires on a clock whether or not the gateway is still running. | `true` |
| `dashboard.merge_queued_messages` | Concatenate follow-up messages while the agent is busy | `false` |
| `dashboard.command_bar_enabled` | What `Cmd+K` / `Ctrl+K` opens: the Command Bar launcher, or with `false` the search palette, which also searches knowledge, skills and prompts (Settings → General → Controls) | `true` |
| `dashboard.focus_mode_default` | Open the dashboard in focus mode, with the top bar and nav rail hidden until the pointer reaches the window edge. The shortcut and the top bar button still turn it off until the next reload. Not in the phone layout (under 768 px wide) or when the main pointer is coarse or cannot hover; a touchscreen laptop used with a trackpad still gets it (Settings → General → Controls → Start in Focus Mode) | `false` |
| `dashboard.channels_enabled` | Show Channels (`/channels`), where several agents work a problem together in one shared room, in the sidebar and in Search Everywhere. Off only hides the sidebar row and the search result: the channels you made and the page itself are kept. `kirocrew app enable channels` / `app disable channels` set it too | `false` |
| `dashboard.schedule_enabled` | Show Schedule (`/schedule`) in the sidebar and in Search Everywhere. Off only hides the sidebar row and the search result: scheduled jobs still run, and the page still opens from a link or a bookmark. To stop scheduled jobs, start the gateway with `--no-crons` | `true` |
| `dashboard.bots_enabled` | Show Bots (`/members`) in the sidebar and in Search Everywhere. Off only hides the sidebar row and the search result: your Bots keep working, and the page still opens from a link or a bookmark | `true` |
| `dashboard.instance_label` | A short name for this gateway, for telling several gateways' tabs apart (pods, a hub and its remote crews, tunnelled `localhost` tabs). Set, the browser tab reads `<page> — <label> — Kiro Crew`, the tab icon becomes the label's first letter on the theme's accent colour (a theme's own icon still wins), and a session sent to another instance is marked as coming from this label instead of the host name. Letters, digits, spaces and `_-.` are kept, at most 50 characters. Shown on the next page load. A pod seeded from another data home starts without it | `""` |
| `dashboard.session_folder_root` | Give each new dashboard chat its own folder. When set, a chat started from the dashboard with no project of its own gets a newly created subfolder of this directory, named `<YYYY-MM-DD>-<6 hex>` with owner-only permissions, as its project directory. A chat filed into a folder that has a linked project keeps that project. A chat opened on a chosen directory (a worktree, a reopened session) never gets one, and neither does a purpose-built chat: one an app opens, an artifact's companion chat, a Slack thread intake, an error hand-off or **Request a Feature**. The root must be an existing absolute directory the project chooser would accept: not a sensitive path, not a network share (a mapped network drive that resolves to a share is refused too), and on macOS not overlapping the data home. It is checked again each time a folder is made, so if it has become unusable the chat opens on the default project and the dashboard shows a notice. Folders are not deleted with their chat. Also set in Settings → Chat → Sessions → **New Session Folders**. `""` = off | `""` |
| `dashboard.default_session_folder` | The sidebar folder new dashboard chats are filed into when they are started from New without choosing a folder: the sidebar New button and its incognito and temporary items, the flyout New, the new-chat shortcut, the command palette's New actions, the Sessions page's New, and a first message from the empty chat page. It groups chats in the sidebar and is not a folder on disk (that is `dashboard.session_folder_root`). The value is a folder ID, so renaming the folder or moving it under another folder keeps it. A chat started in a specific folder still goes there, and a chat that lands in the default folder takes that folder's linked project and agent the same way **New chat in folder** does. Every other create path keeps its own placement, because the default is opt-in at those entry points: apps (including an app's chat launch), the auto-send launch from Prompts, crons, channels, agents (`session_create`), forks, worktree chats, the phone's **New session here**, crew and agent-template chats and an artifact sent to a new session. Existing sessions are never moved. **Clean up empty folders** keeps the default folder and its parents even when they are empty. If the folder is deleted, or its linked project directory has gone missing, new chats are left unfiled instead of being refused. Set in Settings → Chat → Sessions → **Default Sidebar Folder for New Chats**; if the folder list cannot be loaded, that row says so and offers Retry. `""` = unfiled | `""` |
| `dashboard.new_chat_previous_project` | Open a New dashboard chat in the working directory of the chat you last had open, so a project you picked for one chat is where the next one starts. Only the person's own New entry points ask for it: the sidebar New and its incognito and temporary items, a folder's **+**, the new-chat shortcut, the command palette and command bar, the Sessions page's New, an embed tab, the phone's New chat and the empty chat page. Milestone and agent-template chats, the first-message create, a new chat with a Bot, app launches, hand-offs, forks, memory-mode switches, worktree chats, crons, channels and agents (`session_create`) keep their own directory. Only the directory is carried, never the agent, model or memory mode. A chat with a Bot, and a chat an agent, an app, a schedule, a Task Runner or workflow run, or a messaging channel started, lends nothing, so the new chat starts where it would with this off. A folder you pick that is linked to a project keeps its project; a folder you pick with no project still files the chat, in the carried directory. When the carried directory differs from the project of your default sidebar folder (`dashboard.default_session_folder`), the new chat is left unfiled and on the default agent instead of in that folder; a default folder on the same directory, or with no project, still files it. With `dashboard.session_folder_root` set, the new chat reuses the previous chat's directory instead of getting a fresh folder. If that directory can no longer be used (moved, deleted, or a sensitive path), the chat opens where new chats start (the default folder's project, a fresh session folder, then `dashboard.default_project`) and a notice says so. Read at each create, so no restart. Set in Settings → Chat → Sessions → **Use the Previous Chat's Working Directory for New Chats** | `false` |
| `dashboard.session_favorites` | Saved ways to start a dashboard chat, listed under **New chat with favorite** in the Sessions create menu (the caret beside New), after **New temporary chat**. Each entry is `{label, agent, agent_kind, model, reasoning_effort, memory_mode, project}`: `agent` names an agent template (`agent_kind` `template`) or a Bot (`member`), `""` for the default agent; `model` is an id as the model list advertises it (at most 255 characters, no control characters), `""` for the usual default; `reasoning_effort` is one of `low`, `medium`, `high`, `xhigh`, `max`, or `""` for the model's own default; `memory_mode` is `incognito` or `temporary`, or `""` to follow `dashboard.default_memory_mode` as a plain New does (a favorite never forces persistent memory, so `persistent` is refused); `project` is the absolute directory the chat starts in, kept as written (a trailing space included), set only with `agent_kind` `template` so an agent template that project's own spec defines is the one that runs, `""` to start where a plain New does; `label` (at most 80 characters) is what the menu shows, `""` to show `agent · project folder · model · effort · mode` instead. A favorite records no harness: its model goes to the create as a hand-picked one does, so a model the running harness lacks fails at start. A pick is the person's own New: it keeps the default sidebar folder, the start mode and the previous chat's directory (a favorite with a `project` starts there instead), and the favorite's fields ride the create itself, so the first turn already runs on them. The create route checks each field as it checks a hand-picked chat. At most 20 entries, in menu order (entries past the 20th are ignored, with one log warning); an entry that sets no agent, model, effort or memory mode is refused, since it would start the same chat as New. The settings save refuses a malformed entry and names it; a hand-edited one is dropped at load. The menu row appears only once a favorite is saved. A pane relayed to another crew omits **New chat with favorite**, **Manage favorites…** and **Save as favorite**. Managed in Settings → Chat → **Favorite sessions**, which the flyout's **Manage favorites…** opens, and through **Save as favorite** in a session's `⋮` menu, which opens that editor prefilled from the session's agent, model, effort and memory mode, plus its project for an agent template the session runs from that project's own spec (a plain New chat saves as the default agent, never with its own session folder; with 20 saved it opens no form, and the editor shows the limit) | `[]` |
| `dashboard.default_approval_mode` | Set in **Settings › Chat › Sessions › Default Approval Mode** (the chat picker's **Change default mode** link opens it). The approval mode a plain, unnamed New chat you start from the dashboard opens on. Choosing it changes no open chat; picking Normal stores `off`. Turning on **Apply to open chats**, under it, then puts every open plain chat you drive on that mode, a mode you picked in a chat itself included. A chat's own picker sets only that chat. When `config.local.json` sets this key, the field and **Apply to open chats** show greyed out, since the gateway refuses both writes. The modes: `normal` runs look-ups (file reads, searches and read-only shell commands) and the tools the agent already pre-approves without asking, and asks before the rest ([Security model](security-model.md#interactive-approval)); `trust_reads` runs read-only tools and read-only shell commands without asking; `approve_for_me` lets the engine approve the calls it judges safe, where the chat can hold it (Normal elsewhere); `trust` runs tools without asking, the same as picking Trust in the chat. It shows one card, whose yes lasts for the session, for a cloud command that cannot be undone, for a command a denied-command rule you turned on refuses (unless that rule's scope stop is below Trust), and for a limit your Bot asks you about first; a rule held for you (a recursive delete under the root or home folder, `mkfs`, `dd` onto a device, a push that can reach a protected branch, a reverse shell) asks on every call ([What Trust and YOLO ask](security-model.md#what-trust-and-yolo-ask)); locked safety rules still refuse, and deleting the root or home folder itself is always refused. Bots' chats, Shared Crew teammates, channels, schedules, apps and sessions an agent opens keep how they start. A new Ask Kiro Crew chat starts on its own `computer_use.desktop_agent.start_mode`, or on Reads when that is stored here and is the stricter one ([Computer use](computer-use.md#the-desktop-agent-mac)). When the approval-modes policy does not allow the stored mode, the chat still opens, on Normal. A Reads, Approve for me or Trust saved before `off` existed reads as that mode's All chats being on; a plain `normal` from then reads as `off`, since it was the default every save wrote. Turning on **Apply to open chats** with Normal stores `normal_all_chats`. Any other value is read as `off` | `"off"` |
| `dashboard.attachment_sheet_digest` | Follow a CSV, TSV or Excel file attached in chat with a short digest in the prompt: column names, an inferred type for each column, a row count and the first three rows, once for each sheet of a workbook (at most 5). Only the first 256 KiB of a CSV or TSV is read and a workbook over 8 MiB is skipped. A prompt carries at most 3 files, 20 columns each, with cells cut to 40 characters. Off by default: the agent then gets the path alone | `false` |
| `dashboard.import_agent_files` | Let the Bot import card take one agent definition file (Markdown with a front matter block, then the prompt) as well as a `.kirobot` file: its name, description and model hint fill the card and its body, at most 4,000 characters, becomes the Bot's rules; a tool list, hooks and MCP servers are never carried, and the Bot is created only when the owner presses the card. Off by default: the file picker does not offer such a file and one that is sent anyway is refused as before | `false` |
| `dashboard.mcp_probe_timeout_secs` | Seconds to wait for an MCP server to answer during a probe (5-120). A server that runs on this computer gets four times as long, up to 120 seconds, because the probe has to start it first | `15` |
| `dashboard.title_refresh_every_turns` | Re-examine an auto-generated session title every N user turns (N, 2N, 3N, ...) and rename the session when the topic moved. `0` keeps the built-in schedule (turns 8 and 24 only); either way, a title that began as a bare link or ticket key also gets one refresh after the first turn. 1-3 is raised to 4; ceiling 1000. Each refresh is one background LLM call. Turns are counted over the messages held for the session. A session reloaded by a gateway restart or reopened from History holds its latest 500 plus the new ones, and the cadence continues from the restored count; if the reload keeps fewer user turns than the latest built-in turn the session had already reached (the first turn, 8 or 24), the cadence resumes after that turn instead. Once 10,000 are held, the oldest drop off as new ones arrive, so refreshes slow down or stop until the next reload. A title renamed by hand is never refreshed. Also set in Settings → Chat → Sessions → **Auto-title refresh interval (turns)**, a stepper that also takes a typed number, whose box shows "Default" for `0` and returns to `0` when emptied; the row is hidden while `dashboard.title_refresh_enabled` is off | `0` |
| `dashboard.title_refresh_enabled` | Whether auto-generated session titles are refreshed at all. Off keeps the title made from the first message: the built-in turns 8 and 24 and the `title_refresh_every_turns` cadence both stop, and the only refresh left is one for a title that began as a bare link, a ticket key or the truncated first message. It comes after the first turn, or after a later one when the model found no topic in the first. Read per turn; no restart. Also set in Settings → Chat → Sessions → **Refresh auto titles** | `true` |
| `dashboard.title_ticket_prefix` | Lead an auto-generated session title with the ticket key the opening message names: a tracker key such as `PROJ-1234` (upper-case project key, at least two digits) or a GitHub `#123`, as `PROJ-1234: Increase regression shards`. The model still writes only the summary; the key is copied from the message. The first key in the opening message is used, a title that already names the key is left alone, and a refresh keeps the key the title already leads with. Off by default because standard names like `SHA-256` have the same shape. A title renamed by hand is never changed | `false` |
| `dashboard.title_instructions` | How the auto-generated title of a dashboard chat or a Slack or Telegram conversation should read, in your own words, such as `Start with the repo name, then a verb`. It replaces only the built-in style (a short title of 3-6 words, no quotes, no punctuation) in a dashboard chat's first title and every refresh and in a Slack or Telegram conversation's name; the rules around it stay fixed: the conversation is never a task, no tools, and `SKIP`, plus `KEEP` and the title language for a dashboard chat. A title longer than 12 words (24 characters in Chinese, Japanese or Thai; 40 for a Slack or Telegram conversation) or written as a sentence is not used, and one longer than 80 characters is cut. Empty keeps the built-in style. Up to 1000 characters; a longer hand-edited value is cut at 1000. Also set in Settings → Chat → Sessions → **Title Instructions**, which shows the full prompt. A title renamed by hand is never changed | `""` |
| `dashboard.warm_task_brief` | Post a "Since you left" catch-up brief when you return to a conductor mode chat or a bot thread after at least `dashboard.warm_task_brief_away_minutes` away (30 minutes by default). Off: a return that would qualify schedules no brief, so nothing is read or posted for it; a brief already being prepared still finishes. Takes effect on the next return; no gateway restart. Also set in Settings → Chat → Sessions → **Since you left briefs** | `false` |
| `dashboard.link_previews` | Fetch and render HTTP(S) link metadata in assistant messages. Off by default because each linked site receives a request from this machine | `false` |
| `dashboard.feature_videos_enabled` | Download and play short intro clips for features this install has not used yet, in the video card at the top of the Explore panel. Off, nothing is downloaded and the card shows no clip. See [Feature Videos](feature-videos.md) | `false` |
| `dashboard.link_patterns` | Rewrite matching plain text in transcripts into links at display time, through the same autolink rule engine editions register vocabulary on. Each rule pairs a JavaScript regex with an absolute http(s) URL template in which `{match}` inserts the matched text percent-encoded (no userinfo, placeholder outside the host), e.g. `{"pattern": "\\bPROJ-\\d+\\b", "url": "https://tracker.example.com/browse/{match}"}`. Code blocks and existing links are never rewritten; an inline code span whose whole text matches becomes a link chip. At most 50 rules with distinct patterns, each carrying at most one wide quantifier (`*`, `+`, `{n,}` or a wide `{n,m}`; narrow ranges may accompany it), scanning at most 2000 characters per text block | `[]` |
| `dashboard.feature_videos_cache_max_mb` | Disk budget for downloaded clips. Whole release folders are removed oldest-first to fit; the release you are running is never removed. `0` = no cap | `500` |
| `dashboard.crewmates_in_agent_picker` | List Bots in the chat composer's agent picker beside the agent templates. Off: the picker lists templates plus any Bot no listed template already covers. A Bot is covered when it runs a listed template on the shared memory with nothing of its own: the default workspace, no model or effort pin, no label, triggers or description beyond the template's, and no permanent rules, goal, briefing, harness, worker, approval or dynamic-capabilities choice. Takes effect when the dashboard is reloaded; no gateway restart | `false` |
| `dashboard.expand_linked_items` | Start each session card with its linked pull requests and issues shown under it (Settings → Chat → Sessions → Session Cards). Pressing the count on a card still folds or opens that card. | `false` |
| `dashboard.session_sort` | How the sidebar orders sessions: `date-desc` / `date-asc` (last activity), `created-desc` / `created-asc`, `name-asc` / `name-desc`, `manual` (drag order), `active-then-date` (running sessions first, then the rest, each by last activity), or `unread-then-date` (unread sessions first, then the rest, the same way). Pinned sessions stay on top and follow the selected sort, keeping their own drag order only under `manual` | `"date-desc"` |
| `dashboard.feature_previews` | Which unreleased dashboard features are on under Settings > Developer > Feature previews, as `{name: true/false}` (names: `app_browser_sdk`, `artifact_deploy`, `ask_kiro_crew`, `automations`, `bot_channels_tab`, `bot_chat_app_tools`, `bot_messaging`, `bridge_approvals`, `chat_runtime_sharing`, `connected_computers`, `crew_api_data`, `crew_client`, `crew_oauth`, `crew_reply_status`, `decision_cards`, `explore`, `first_run_cards`, `folder_conductor`, `installed_app_crew_api`, `kas_subagents`, `link_peeks`, `mcp_events`, `pod_host_sign_in`, `remote_crew_chat`, `session_environments`, `session_harness`, `slack_v2`, `visual_refresh`, `wecom_v2`, `widgets`). Every switch is off until set `true`, except `installed_app_crew_api` (shown as "Let installed Apps chat with your Bots"), which is on until set `false`. With `installed_app_crew_api` on, an App that declares `permissions.crewApi` gets a Crew API grant with the scopes and unattended tools the owner approved, and an App that declares none is not changed by it. `connected_computers` runs a chat's workspace tools on your own computer: its connector dials out to this gateway over the Remote Crew SSH forward, and the switch must be on on both machines; `bot_chat_app_tools` (shown as "App tools in bot chats") lets an app you allow add the servers it offers in `contributes.botChatServers` to the chat of each Bot you tick on the app's page, and each call follows that Bot's own approval setting (off: a Bot's chat mounts only Kiro Crew's own servers); `crew_api_data` (shown as "Artifacts via Crew API") makes a dashboard page it covers read through the Crew API's Owner route instead of its `/api/*` route, falling back to `/api/*` when the Owner route refuses the caller (`owner_only`, a Shared Crew teammate); today it covers the artifact library list (`GET /v1/crew/owner/artifacts`, read by the Artifacts page, the command palette and a chat's Artifacts tab), an artifact's version list (`GET /v1/crew/owner/artifacts/{artifact_id}/versions`) and its comments (`GET /v1/crew/owner/artifacts/{artifact_id}/comments`), each of which serves the same body as its `/api/*` route; it also covers the open chat: the chat switch and the slot refresh on the owner's own dashboard read the newest page of the chat's items (`GET /v1/crew/chats/{chat_id}/items`) beside the `/api/*` page, waiting at most 300 ms past it, and draw a finished assistant reply's text and a finished tool call's arguments, output, name, server and refusal reason from the item that matches the row by its time (and call id); the person's own messages, the running turn's rows and any row without exactly one match keep their `/api/*` text, no row is added, removed or moved, and a teammate, an incognito or temporary chat, split panes, the hover card and apps read `/api/*` only. On the owner's own dashboard the Crew API's texts follow the same credential-redaction setting as `/api/*`; a row keeps its `/api/*` text where that text carries a redaction mark the item's lacks, or carries blocked-link records and the item's text differs; `crew_reply_status` (shown as "Worker status under the reply") draws one line under a conductor's latest finished reply counting its workers that need you, have stalled, run or wait, and opens Workers in the side panel on a click (dashboard-only; it reads the worker list the sidebar row already reads); `first_run_cards` (shown as "Three starter cards on a new chat") makes a new chat's start screen show three cards and a "Show more ideas" button in place of the grid of four to six: the first three of Crew's suggestions with the rest behind the button, or, when Crew has none, three first-run cards with three more ideas behind it, and a click on a card sends its text as the message at once; a new install goes from sign-in to a chat, without the import, look, about-you and tour steps; until the first message is sent in the dashboard, Crew writes no suggestions, so the start screen has the first-run cards; the last page of an import from another agent says in plain words what came over; `slack_v2` (shown as "Give each bot its own Slack app and full Slack tools", saved before as `channel_servers`, which still reads as it) starts the channel MCP servers listed under `channel_servers.servers` when the gateway starts, and runs only while `mcp_events` (shown as "MCP events") is on too, so turning either switch on or off needs a restart; while they run over Socket Mode, a connection saved or removed on a Bot's card on the Bots page applies at once (see [Channel servers](#channel-servers)) (off: none starts, and the built-in Slack and other channels work as before); `wecom_v2` (shown as "Give each Bot its own WeCom Bot ID and full WeCom tools") starts the WeCom channel servers listed under `channel_servers.servers` when the gateway starts, so each Bot can have its own WeCom AI bot for one-to-one chats and the groups it lists, and runs only while `mcp_events` is on too, so turning either switch on or off needs a restart (see [WeCom](wecom-integration.md)) (off: none starts, and the built-in WeCom channel works as before); `bot_messaging` (shown as "Kiro bot messaging") adds channels to the Bot list where you and your Bots talk, served by Kiro Crew's own chat server on the channel host; it is a built-in feature, so while it is on neither a `channels` policy nor `capabilities.messaging` limits it, and an admin who denies agent messages does not stop Bots from posting in these channels (a gateway whose policy would have held it logs a warning at start); it is the one switch it needs, the server's events included, so `mcp_events`, a `channel_servers` entry and the `slack_v2` switch may all stay off, and a change needs a restart (off: no chat server starts, its `/v1/crew/bot-messaging` routes answer 404 and the Bot list shows no Channels, while the channels and messages stay on disk for when it is on again; `slack_v2` alone still runs only the configured servers); `ask_kiro_crew` (shown as "Ask Kiro Crew", macOS only) turns on the desktop agent: the small panel over the app in front, its shortcut, its menu bar item and its setup in Settings > Computer Use (off: none of them shows and no new request starts, a request already running keeps its Stop, and the shortcut you set is kept; [Computer Use](computer-use.md#the-desktop-agent-mac)); `bridge_approvals` hands a pending tool approval or agent question to a connected chat app as a note; `app_browser_sdk` (shown as "App browser access") lets an app that declares `permissions.browser` get `ctx.browser` and use the verbs the owner approved on its page (off: no `ctx.browser`, and an approved verb does nothing); `widgets` (shown as "Phone widgets") lets `dashboard_save` take `widgets`, home-screen widgets for the Kiro Mobile app, which cannot show them yet (off: the tool does not offer it, one sent is refused `widgets_preview_off` with nothing stored, and a save without it keeps the widgets already stored); `session_harness` lets `session_create` and `work_dispatch` take `backend` (off: neither tool offers it, and one passed is refused `session_harness_preview_off` with nothing created; a Bot's own harness setting and `spawn_run(backend=...)` work either way); `crew_oauth` lets the gateway sign in to GitHub, Asana, the six Google Connections, Slack and the seven visible DCR cards (Atlassian, Notion, Linear, Stripe, Vercel, GitLab, TickTick) itself and serve them to chats on the harnesses that reach it through the gateway bridge, Claude Code included, not KAS only (Claude Code's own MCP sign-in cannot open a browser in a session Kiro Crew starts; a DCR card's sign-in replaces KAS's own for that card, so turning the preview off means signing in to it again in chat); `crew_client` (shown as "Kiro Managed Environments") turns on Kiro Managed Environments, remote machines that Kiro opens and keeps for Kiro Crew to run on, signed in with your company's IAM Identity Center start URL; while you are signed in that way no agent runs on this computer, and the sign-in form says so first. Settings shows its switch only while `instances.managed_env_start_url` and `instances.managed_env_profile_arn` are both set (the public build sets neither) or this switch is already on, so a switch stored here can always be turned off; `visual_refresh` (shown as "Visual refresh") is held for the dashboard restyle as it lands in pieces, and nothing reads it yet, so turning it on changes nothing today; `link_peeks` (shown as "Link peeks") lets a chat link to a local file with a line reference show the lines around that line when the pointer rests on it, read through the dashboard's own file-read route and its line window, browser-side only; `bot_channels_tab` (shown as "Channels tab on a Bot's card") moves a Bot's chat app connections from its Profile tab onto their own Channels tab, one page per connection, and lets a connection be saved with nobody listed, which then hears nobody, direct messages included (off: a Slack connection needs at least one listed sender, as before); the older hand-edited `connections.crew_oauth` is ignored. `kas_subagents` (shown as "KAS sub-agents") lets every KAS chat on an agent Kiro Crew ships or builds (a dashboard chat, a crew member's, a cron run, a messaging channel's; not a conductor's) run the sub-agents that report back in the same reply inside the KAS engine, as the built-in `kirocrew-helper` agent, a copy of the chat's own agent with no Kiro Crew tool; those chats, the ones a conductor or a Bot creates included, use it instead of Kiro Crew's own (off, the default: Kiro Crew's own, as before; applies to the next chat). KAS background jobs are no longer a preview and have no switch: a person's own plain dashboard chat, a dispatched worker (`kirocrew-worker`), a conductor, a native Slack thread, a Bot's own thread while it runs on the Bot conductor (`kirocrew-mate-conductor`) and the worker of a Bot in Trust (`kirocrew-mate-worker`, while its own chat is in Trust too and the Shared Crew preview is off) start on Kiro Agent with KAS's background jobs on: a long tool call moves to a background job and the chat goes on, and when the job ends Kiro Agent starts a turn in that chat to read the result and reply, so each job that ends uses credits (read at each KAS session start). Those turns are capped at 60 per chat and 240 per gateway in a rolling hour: past a cap the turn is stopped, so no reply comes, and the chat shows a notice saying when waking resumes (`dashboard/background_tasks.wake_allowed`). A scheduled agent job's run and a `spawn_run` sub-agent start with jobs on too, and a long call there moves to a job the same way; the run ends only once no job of it runs and it has read the turn each job's end started, and its own time limit (`timeout_secs`, `agent.subagent_timeout_secs`) stops any job still running then, which its result names (`agent_sdk/background_settle.py`). A chat gets jobs only while `agent.agent_started_turns` is on (the default) and its engine offers them, and a chat bound to another Crew's work item gets none. In a Bot's thread or its worker's chat a turn a job's end starts was typed by nobody, so it asks nobody, and so does a typed turn, the owner's included, that takes a job's follow-up KAS queued before its prompt: the chat's Trust and YOLO answer its calls as in any other turn of it, each permission card that neither answers is declined at once (an MCP elicitation too, with no card), and each declined call adds a notice to that chat, and to the Slack thread that chat is linked to, asking for a new message to go on; a new message sent while another job's follow-up is still queued takes that follow-up and asks nobody too. A worker's `work_report` of `done` is refused `background_jobs_running` while one of its jobs runs. Every other chat, an app's turn for a Bot, a Bot's worker when the Bot or the worker's own chat is in another mode, a Bot thread on another agent, a channel's session, a step of an agent sequence, keeps its tool calls in the turn as before. `agent.kas_auto_background` (Settings > Chat > Advanced, "Move long commands to the background automatically", on by default) set `false` keeps a long command in its turn until the person moves it; a cron run or a sub-agent keeps moving them. `chat_runtime_sharing` (shown as "ACP runtime sharing") runs KAS chats on Kiro Crew's own pinned engine (installed on first use, no `agent.kas_bundle` needed; a Kiro CLI harness pick and `KIROCREW_KIRO_BIN` keep their route) and lets them share one engine process, up to `agent.chat_runtime_sharing_max_sessions` each, instead of one process per chat, when the engine that runs is `@kiro/agent` 0.66.104 or newer; chats on one process run in parallel and never wait for each other, a kiro-cli chat, an older engine, or a chat whose engine is not installed yet keeps its own process, an engine that cannot be installed or started falls back to the default route, and it applies to chats started after the change. `pod_host_sign_in` (shown as "Let Dev Fleet test machines use this computer's sign-in") lets a test pod whose KAS runs on Kiro Crew's own engine sign in with this computer's Kiro Crew sign-in: the pod's gateway asks this gateway over its unix socket for a short-lived access token, never the sign-in itself, and only that pod's running gateway process is answered, while Dev Fleet is on (a pod that runs KAS through kiro-cli signs in as before; with no Kiro Crew sign-in here the pod is told to run `kirocrew kas login` on this computer). `decision_cards` lets a Bot ask you a question with one to four answers that the gateway keeps until you answer it; the answer goes to that Bot's chat as one message, never as an approval (off: the decision-card routes and an answer sent with `origin: "decision_card"` are refused with `decision_cards_preview_off`, and cards kept from before stay on disk for when it is on again, until they expire). The dashboard keeps a browser copy as a cache and writes each switch here, so it stays set on every browser and dashboard address. An absent name reads as off, except `installed_app_crew_api`, which reads as on; an unknown name reads as absent; a value that is not `true`/`false` reads as off, `installed_app_crew_api` included, and so does every switch when `feature_previews` is not an object; a `crew_mode` switch from before conductor mode left Feature previews is ignored, since conductor mode is on with no switch, and so is a `secrets_vault` switch, since the Secrets vault is on for everyone, and so is a `kas_background_jobs` switch, since KAS background jobs are on with no switch, and so is a `webhooks` switch, since Settings > Webhooks is always there, and so is a `background_compaction` switch, since background compaction is `session.background_compaction` (on by default), and so are `usage_limit_windows` and `usage_limit_pause` switches, since Kiro plan limits (usage windows, and waiting for a spent limit's reset) are read with no switch ([Kiro plan limits](#kiro-plan-limits)), and so are `worker_grill` and `conductor_worker_guidance` switches, since the worker grill and worker guidance are on in every build but LTS ([Conductor rules and worker guidance](conductor-rules-and-worker-guidance.md)), and so are `dashboard_stale_fields` and `dashboard_stale_wake` switches, since every build but LTS labels a Bot-written Dashboard field with how old it is once it passes its `stale_after_s` (24 hours by default, `0` for never), names it in the Bot's turn, and starts one short turn in the Bot's own chat to rewrite it, at most one per Bot every 30 minutes (each turn uses model credits; `kirocrew cron pause` on the `Dashboard: wake Bots with out-of-date fields` job stops them all, and a field with `stale_after_s: 0` never starts one). An LTS build reads every switch as off and refuses to save one | `{"installed_app_crew_api": true}` |
| `dashboard.jira_auth` | Per-host Jira connection entries for the Issues panel, each `{"host": ..., "email": ...}`. `user` is accepted as an alias of `email` (`email` wins when both are set). The API token is not stored here: it is read from the secrets vault first, then from `.env` as `JIRA_API_TOKEN` (or a per-host token name when several hosts are configured). A Jira Cloud host (`*.atlassian.net`) with no `email`/`user` fails with `jira_config_error` before any request is sent. An entry's optional `custom_fields` lists the Jira custom field ids (e.g. `["customfield_10010"]`; an entry that is not `customfield_` and digits is ignored, with a warning in the gateway log) the panel loads for that host, shown in that order on the issue's **Fields** tab by their Jira display names, each with its id. Leave it out to load every custom field of a standard Jira field type (text, select, number, date, user and the like, plus story points and Epic Link) that has a value, in the order Jira returns them; fields of other types, such as Rank, Sprint or an app's own, show only when listed (Jira's `GET /rest/api/2/field` lists every field with its id). Set `[]` to load none, so Jira is asked only for the fields the panel showed before, for example on a site whose issues load slowly with every field | `[]` |
| `dashboard.bot_name` | The name the dashboard shows for this install: the left-rail label, the browser tab title, the main chat composer placeholder (`Message Kiro Crew…`) and Settings → About. Empty shows Kiro Crew. It is not `agent.bot_name`, the name the agent identifies as. While an active Level 1 or 2 theme pack sets `branding.botName`, the left rail and the tab title show the pack's name instead. Shown on the next page load | `""` |
| `dashboard.avatar` | Path to custom avatar image for the dashboard UI. | `""` |
| `dashboard.prevent_sleep` | Keep this computer awake while the agent is running a task, so a long task is not interrupted by the machine going to sleep. Off by default. Uses caffeinate on macOS, systemd-inhibit on Linux, and SetThreadExecutionState on Windows; on a host with no keep-awake backend it is a no-op. On some Windows laptops (Modern Standby), locking the screen can still let it sleep, so keep the screen on for long tasks. | `false` |
| `dashboard.model_picker_hidden_models` | Model IDs hidden from the interactive chat model picker. Empty shows every advertised model; 'auto' is always shown. This preference does not change entitlement, provider model discovery, defaults, role models, fallback models, bulk switching, or app-specific model lists. | `[]` |
| `dashboard.session_grid` | Opt-in: enable terminal-style split view to run multiple chat sessions side by side. | `false` |
| `dashboard.mcp_app_panel` | Render interactive MCP Apps (such as Excalidraw diagrams) in the right side panel instead of inline in the chat bubble. The panel opens automatically and can be expanded; the chat keeps a compact placeholder linking to it. | `false` |
| `dashboard.auto_open_git_panel` | Expand the chat's right side panel to its Git tab each time a session starts in a project directory that is a git repository. The Git tab itself is always created either way, so it is one click away. | `false` |
| `dashboard.side_panel_always_open` | Open the chat's right side panel in every chat you open, new or existing, and after a reload. Closing it hides it until you switch chats. Each chat still remembers its own open or closed panel, and turning this off brings that back. This setting does not apply on a phone. | `false` |
| `dashboard.session_card_source_links` | Show a chip on a session's sidebar card for each pull request, merge request and issue mentioned anywhere in that session's transcript. Turning this off reclaims a row per card on the densest surface in the app, keeps numbers from unrelated work off screen while sharing it, and stops the periodic credentialed provider calls that keep those chips' CI and merge status fresh. The in-session Resources and Changes panels are unaffected. One session's chips also turn off from that session's menu, which stores the switch on the session and stops its status calls the same way. | `true` |
| `dashboard.show_bot_sessions_in_list` | List the sessions every Bot opens on the Sessions page, each in its Bot's folder. Set only in Settings > Chat > Sessions. While off, each Bot's own `agents.<crew>.show_sessions_in_list` (default `false`, the switch on that Bot's Sessions tab) decides for that Bot; while on, it does not apply. | `false` |
| `dashboard.theme_schedule_light` | 24-hour HH:MM at which the 'schedule' theme mode turns light, read in the time zone of the device showing the dashboard. Empty = never set (07:00). | `""` |
| `dashboard.theme_schedule_dark` | 24-hour HH:MM at which the 'schedule' theme mode turns dark, read in the time zone of the device showing the dashboard. Empty = never set (19:00). | `""` |
| `dashboard.recent_tint_count` | Number of most-recently-active sessions to highlight in the sidebar with a graded accent stripe (0-10; 0 = off). | `0` |
| `dashboard.warm_task_brief_away_minutes` | Minutes a crewmate thread or Crew Mode chat must be off screen before coming back to it posts a "Since you left" brief (30-1440: the floor is the 30-minute minimum `docs/request-for-change/rfc-delayed-task-brief.md` accepts; a value outside is raised or lowered to the nearest bound, and a non-number reads as 30). A shorter absence posts nothing. Takes effect on the next return; no gateway restart. Set in `config.json`, with `kirocrew config set`, or on the Advanced page | `30` |
| `dashboard.smart_notification` | Smart notification (Settings > Notifications): a notification announces itself only when it waits on you (a critical note, an approval, a chat that asks you to choose or that failed, a question a conductor or a Bot recorded for you, work that stays paused until you act, a reminder, the last result of a scheduled job that does not run again, an alert you turned on, a channel you raised to critical) and is marked waiting; every other note, such as a finished task or a failed scheduled job, needs nothing from you, so it is stored but not shown anywhere in the dashboard (bell, Notifications page, counts, search) and makes no sound, banner, OS toast or Web Push and is not forwarded to a chat app (what a scheduled job itself posts to Slack or a chat still arrives), and when the store's 200 notes are full such a note leaves before one that waits. Off: every note, those stored while it was on included, is shown and delivered as before; turning it on lists what was already waiting. Read at each delivery; no restart. | `false` |
| `dashboard.smart_notification_remote_crews` | Include remote crews (Settings > Notifications, under Smart notification, shown while that is on): the bell also lists what waits on you on every connected remote crew, and you answer it there. Each crew needs its own Smart notification on. Without effect while Smart notification is off. No restart. | `true` |
| `dashboard.show_unread_dot` | Show the unread dot on a sidebar session card when the agent finished and you have not read the result. Folder and aggregate unread counts are not affected. | `true` |
| `dashboard.update_reminders` | Show the update button in the top bar (Settings → About → Remind me about updates). `false` hides it; the About page still shows the update, and a required update shows the button either way. See [Hiding the update button](#hiding-the-update-button). | `true` |
| `dashboard.note_feedback` | Offer Alert me, Show quietly and Hide on a Bot's notes in the bell (Settings → Notifications → Sources → Let me choose how bots notify me). Two answers in a row of one kind, on two notes from one Bot and one source, make a rule for that Bot's later notes from that source: Alert me makes a quiet note ring, Show quietly lands it quietly and keeps it from chat apps, Hide silences it. The owner or an admitted teammate may answer, and a rule never touches an approval or a critical note. Rules are listed, and undone, in Settings → Notifications. | `false` |
| `dashboard.translucent_panels` | Show the top bar, the tab bar, the message box, the suggestion chips and the search fields as frosted glass over the content that scrolls under them (the Liquid Glass primitive): 'on', or 'off' for solid cards. Empty = never chosen on this workspace (the browser's own stored choice holds, as before the setting was server-backed). Stored here like the theme mode, not only in the browser, so the choice follows the user across ports, browsers and the desktop app; the browser keeps a copy only so the first paint already matches. | `""` |
| `dashboard.folder_suggestions_enabled` | Offer to file a newly-titled, unfiled chat session into a matching folder. | `true` |
| `dashboard.folder_suggestions_auto_apply` | While folder suggestions are on, file the session into the suggested folder instead of asking first; the card then says where it went, with an undo. Ignored while folder suggestions are off. | `false` |
| `dashboard.topic_tags_enabled` | Ask the background model for up to two topic tags from a new chat session's first message. A session never gets more than three tags this way. Off by default because each new session costs one model call. | `false` |
| `dashboard.tips_cadence_hours` | Minimum hours between showing a new tip. | `6.0` |
| `dashboard.tips_snooze_hours` | Hours before a snoozed tip becomes eligible again. | `48.0` |
| `dashboard.tips_recency_decay` | Decay factor for weighted-random selection (0-1). Lower = stronger bias to newer tips. The rotation (`dashboard.tips_rotation`) does not use it, except to choose among tips a context matched. | `0.6` |
| `dashboard.tips_explore_ratio` | Probability of picking a random catalog tip instead of personalized (0-1). Higher = more general discovery. The rotation (`dashboard.tips_rotation`) does not use it; it applies to installs that keep the random pick. | `0.2` |
| `dashboard.tips_rotation` | Show each tip at most twice while another tip is eligible, then move to tips you have not seen. One install in five, chosen by a fixed hash of its install id, keeps the random pick even with this on, so the change can be measured, and so does an install with no install id. Off picks tips at random for everyone. No effect while tips are off. | `true` |
| `dashboard.tips_contextual` | Pick the feature tip from what you just did instead of at random. Never reads your messages. No effect while tips are off. | `false` |
| `dashboard.tips_generated` | Adds tips the model writes from your recent activity. Each batch of new tips costs one background model call. No effect while tips are off. | `false` |
| `dashboard.github_hosts` | Exact hostnames of GitHub Enterprise Server instances that gh-backed features may reach: the Changes and Issues panels and session source links. Empty = github.com only (deny-by-default): a pull-request or issue URL on any other host is only sent to the gh CLI if its host is an exact member of this list. Suffixes, wildcards and ports are not accepted (gh cannot address a host on a non-default port). Each listed host authenticates only from its own `gh auth login --hostname <host>` entry; the github.com token is never sent to it. A host that is also listed in gitlab_hosts or jira_hosts is refused. An app's own gh commands (permissions.githubCli) reach a GitHub Enterprise host only when it is listed here as well. | `[]` |
| `dashboard.gitlab_hosts` | Exact hostnames (optionally host:port) of self-managed GitLab instances that glab-backed features may reach: the Changes panel, session source links, the monitor's merge-request path and Issue Radar. Empty = gitlab.com only (deny-by-default): a merge-request URL is only sent to the glab CLI if its host is an exact member of this list, so a pasted link cannot aim the credential-bearing CLI at an arbitrary or internal host. Suffixes and wildcards are not matched. An instance served under a relative URL root lists it after the host (`gitlab.example.com/gitlab`, at most 8 segments); Issue Radar does not use such an entry. Adding an entry authorizes the local glab CLI, with its token, to reach that host, including hosts only resolvable on your network. | `[]` |
| `dashboard.jira_hosts` | Exact hostnames (optionally host:port) of self-managed Jira or Jira Data Center instances whose issue URLs the Issues panel may recognize. Atlassian Cloud instances (*.atlassian.net) are always accepted without listing. Empty = Cloud-only (deny-by-default): a Jira issue URL is only recognized if its host matches an entry here. Suffixes and wildcards are not matched. | `[]` |
| `dashboard.bitbucket_server_hosts` | Exact hostnames (optionally host:port) of Bitbucket Server or Bitbucket Data Center instances whose pull-request URLs the Changes panel and session source links may read, read-only, over the instance's REST API. Empty = none (deny-by-default): a /projects/KEY/repos/SLUG/pull-requests/N URL is only fetched when its host is an exact member of this list. Suffixes and wildcards are not matched, and bitbucket.org is never a Bitbucket Server host. A host that is also listed in gitlab_hosts, jira_hosts or github_hosts is refused. The gateway sends an HTTP access token only to the listed host it belongs to: the vault secret BITBUCKET_SERVER_TOKEN serves a single listed host, and BITBUCKET_SERVER_TOKEN_<HEX> (the host's hex encoding, as the panel's setup message names it) serves one host of several. Without a token the read is anonymous. | `[]` |
| `dashboard.gerrit_hosts` | Exact hostnames (optionally host:port) of Gerrit Code Review instances whose change URLs the Changes panel and session source links may read, read-only, over the instance's REST API. Empty = none (deny-by-default): a /c/<project>/+/<number> URL is only fetched when its host is an exact member of this list. Suffixes and wildcards are not matched. A host that is also listed in gitlab_hosts, jira_hosts, github_hosts or bitbucket_server_hosts is refused. Gerrit refuses anonymous REST reads on most instances, so the gateway authenticates with the HTTP credential of the listed host only: the vault secret GERRIT_HTTP_CREDENTIAL, holding <username>:<HTTP password> as generated under the Gerrit account's HTTP Credentials settings, serves a single listed host, and GERRIT_HTTP_CREDENTIAL_<HEX> (the host's hex encoding) serves one host of several. Settings > Secrets offers one labelled row per listed host, so the name is never typed by hand. | `[]` |
| `dashboard.tailscale.allowed_logins` | Tailscale logins permitted when trust_identity is on. Mandatory: a shared tailnet can have hundreds of members, so identity trust without an allowlist would hand each of them the dashboard. A verified peer whose login is not listed is denied. Under the Shared Crew preview (requires KIROCREW_SHARED_CREW_PREVIEW=1) this list only seeds, at the first start, who may get in alongside you and accepted Crew invites; after that adding a login admits nobody, and removing one removes that person at the next start. | `[]` |
| `dashboard.tailscale.https_port` | The HTTPS port `tailscale serve` fronts the dashboard on. The trusted tailnet origin carries it when it is not 443 (https://<name>:<port>). Run `kirocrew tailnet down` before changing it: Kiro Crew manages only the port it is set to. A value outside 1-65535 reads as 443. Applies with no restart: the running dashboard trusts the new origin, and a page opened from the old one is disconnected and must be opened again from the new one. | `443` |
| `dashboard.tailscale.keep_awake` | Keep this machine's SYSTEM awake while the dashboard is published on the tailnet, so a phone does not lose the dashboard when the laptop idles. The display is still allowed to sleep. Publishing is the opt-in — this exists to opt back OUT of the awake half without unpublishing. Independent of dashboard.prevent_sleep, which keeps the host awake only while a turn is in flight. | `true` |
| `dashboard.shared_crew.crew_concurrency` | Tasks the whole Crew runs at once. 0 means no Crew-wide limit. Needs Shared Crew turned on in Feature Previews; without it this reads as its default. | `0` |
| `dashboard.shared_crew.containment_enabled` | While fair admission is on, start each person's agent runtimes in that person's own systemd slice so their CPU, memory and process counts are bounded together. Linux with cgroup v2 delegation only. Needs Shared Crew turned on in Feature Previews; without it this reads as its default. | `true` |
| `dashboard.shared_crew.tailnet_direct` | The Direct Tailnet Link. On: while Tailscale runs, the dashboard also listens on this machine's own Tailscale addresses (100.x and fd7a:) on the dashboard port and lets in every person Tailscale names, with no dashboard token; the tailnet ACL and device sharing decide who can reach it. It never binds any other address. Off adds no listener and leaves the dashboard's own bind as it is (loopback by default). A value that is not `true` or `false` reads as off. Needs Shared Crew turned on in Feature Previews; without it this reads as its default. | `false` |
| `dashboard.shared_crew.tailnet_direct_https_port` | With the Direct Tailnet Link on, also listen at this port over HTTPS on this machine's own Tailscale addresses, with the certificate Tailscale issues for its MagicDNS name (`tailscale cert`; HTTPS must be enabled for the tailnet). People are admitted exactly as on the plain listener, on macOS, Linux and Windows alike. Open `https://<machine>.<tailnet>.ts.net:<port>/`. `0` is off; a port from 1024 to 65535 turns it on, and any other value reads as off. A port equal to the dashboard's own port, one that cannot be bound, or one `tailscale serve` already uses leaves it off. On Linux `tailscale cert` needs root or `tailscale set --operator=$USER`. Needs Shared Crew turned on in Feature Previews; without it this reads as its default. | `0` |

<!-- docs-lint: wrong-on-purpose usage_limit_windows -->

### Slack

| Key | Description | Default |
|-----|-------------|---------|
| `slack.allowed_users` | Ignored for access; a name is only a display-name fallback. Never read by shared access | `[]` |
| `slack.shared_access.enabled` | Let the Slack users in `slack.shared_access.user_ids` drive this Crew **as you**, with your files, Git and cloud credentials and connected tools. Only a literal `true` turns it on. See [Sharing Slack access](slack-integration.md#sharing-slack-access) | `false` |
| `slack.shared_access.user_ids` | Slack member IDs (`U…` or `W…`) allowed while shared access is on. The owner's own ID never counts and malformed entries are ignored. By default an ID counts as written: Slack is not asked whether it is a bot, deactivated or in another workspace | `[]` |
| `slack.shared_access.verify_with_slack` | Check each listed ID with Slack before it counts: same workspace as the bot, a person, not deactivated. Needs the `users:read` bot scope. Only a literal `true` turns it on. A config that already has `enabled: true` and no `verify_with_slack` gets `true` written on its first load by this version, so an upgrade keeps the check; set it to `false` for list-only. Turning sharing on in the dashboard stores `false` | `false` |
| `slack.tracking_channels` | Channels to monitor for new members | `[]` |
| `slack.open_channels` | Ignored for access (Slack is owner-only); an entry is only a record kept in config | `[]` |
| `slack.command` | Slash-command name | `"kirocrew"` |
| `slack.transport` | How Slack reaches this Crew. `socket`: the Crew's own Slack app over Socket Mode, with its own app and bot tokens. `relay`: a Shared Crew on the Kiro relay takes channel messages, mentions and button clicks from the relay's shared Slack app and answers through it, with no Slack token; the owner and `slack.shared_access` users still decide who may drive it. Files, modals, the Home tab, direct messages and slash commands are off in relay mode. In relay mode a Bot's own Slack channel server (a `channel_servers.servers` Slack entry) also runs over the relay: it opens no Socket Mode, its own Slack tokens are dropped, and it serves only the channels its Bot lists in `allow_conversations` (an entry that lists none is not started, and none starts while the built-in Slack is not running); files, search, DMs and slash commands are off for it. Any other value reads as `socket`. Applies on restart | `"socket"` |
| `slack.setup_guide_url` | Your organization's own Slack setup guide (for example, how to get a workspace you may install apps in). The Settings Slack setup wizard links it on its first step. `https://` only; any other value is ignored. Empty means no link | `""` |
| `slack.reactions` | Override the status reaction emojis: `queued` (the ack shown while answering where Slack shows no native thread status) and `error`; set a value to `null` to suppress it | `{}` |
| `slack.reactions_enabled` | Show the status reaction (ack / error) on Slack messages | `true` |
| `slack.show_timing_footer` | Post the "Finished in … · ctx …%" line after each reply; choice buttons and the Link to Dashboard button still post when it is off. Takes effect on the next reply | `true` |
| `slack.dm_single_session` | Treat each 1:1 DM as one continuous session, threaded replies included, instead of one per message. Applies only on the default messaging transport (`messaging.use_transport`, on by default) and never in a DM set to `review` mode | `false` |
| `slack.home_tab_builtin` | Publish the Kiro Crew status page to the bot's Slack Home tab each time an allowed user opens it. Set `false` to keep a Home view you publish yourself with the same bot; the change applies at the next open, without a restart. A missing or non-boolean value reads as `true` | `true` |
| `slack.forward_to_agent_callback` | Callback ID for the 'Forward to Agent' message shortcut. Must match the callback_id configured in your Slack app manifest. Leave empty to disable the feature. | `""` |
| `slack.allowed_enterprise_ids` | Slack Enterprise Grid org IDs to allow. Empty list allows all orgs (default-open). | `[]` |
| `slack.home_tab_sessions_per_kind` | Max sessions shown per category (main chat / task runner) in the Slack Home Tab. | `5` |
| `slack.code_channel_defaults.folder` | Sidebar folder (id, or a 'Parent/Child' path) new code-channel sessions are filed in. The session inherits that folder's project directory, default agent and steering. A folder deleted after it was chosen is ignored: sessions are then unfiled and the other defaults still apply. | unset |
| `slack.code_channel_defaults.agent` | Agent new code-channel sessions run. Wins over the folder's default agent. Empty uses the folder's agent, else the agent Slack already uses. | unset |
| `slack.code_channel_defaults.model` | Model id new code-channel sessions start on (as listed by the model picker). Empty keeps the agent's own model. | unset |
| `slack.code_channel_defaults.reasoning_effort` | Reasoning effort new code-channel sessions start with: low, medium, high, xhigh or max. Empty keeps the agent's own effort. Ignored on models that do not support effort. | unset |

By default only the owner (`KIROCREW_OWNER_ID`) is authorized to interact over
Slack. `slack.allowed_users` and open channels are refused regardless of what these
lists contain, so treat them as bookkeeping rather than an access grant. The one
way to let someone else in is `slack.shared_access`.

Every other messaging channel is configured from the dashboard — the roster is in
[the documentation index](index.md#chat-channels), and each channel's own doc
lists its keys and credentials. The keys not covered there are under
[Messaging channels](#messaging-channels).

### Speech-to-text

Speech-to-text is on by default and runs on your machine. Dictate into the
dashboard composer, and voice notes that arrive over a messaging channel are
transcribed the same way.

| Key | Description | Default |
|-----|-------------|---------|
| `stt.enabled` | Turn spoken input into text you can send | `true` |
| `stt.provider` | `"local"` (this machine, no account), `"apple"` (the on-device recognizer built into macOS 26 and later), `"transcribe"` (AWS Transcribe, which bills your AWS account), `"codex"` (experimental OpenAI voice through your Codex ChatGPT login; needs Codex voice access and the `voice-codex` extra), or `"off"` (no recognizer runs, the same as turning speech input off). `kirocrew config set` refuses any other value. A stored unknown value runs as `off` with a log warning, and `kirocrew config defaults --adopt stt.provider` rewrites it to `off` rather than switching to `local`; a retired name reads as `local` (see below) | `"local"` |
| `stt.model` | Which speech model the local provider downloads and runs: `tiny`, `base`, `small`, `large-v3-turbo`, or `custom` to run your own (see below). Bigger is more accurate and a longer first-time download — and on a CPU-only build the largest can recognise slower than you speak (an 11-second clip took 13.6 s on a 16-thread aarch64 CPU, 1.24x the audio), which Settings → Voice says beside the choice | `"base"` |
| `stt.custom_model_path` | File name of a whisper.cpp ggml model in the speech models folder (`models/whisper` under the Kiro Crew home), run instead of a catalog one when `model` is `custom`. Must resolve to a regular file inside that folder; nothing is downloaded | `""` |
| `stt.custom_model_sha256` | The 64-character hex sha256 of the file at `custom_model_path`, checked on every load. Required for `model: "custom"`; with either half missing or malformed, `custom` degrades to the default model with a warning | `""` |
| `stt.language_code` | Language for speech recognition, e.g. `en-US`, `fr-FR`. `"auto"` auto-detects on the local provider, which on macOS and Windows writes Chinese in Simplified characters unless this, the app's or one of the system's languages, or the region of Windows, is Traditional Chinese (`zh-TW`, `zh-HK`) | `"auto"` |
| `stt.streaming` | Show words in the message box while you are still speaking rather than only once you stop. Every provider supports it; turning it off spends less CPU on `local` and fewer API calls on `transcribe` | `true` |
| `stt.silence_ms` | How long a pause must last before what you said is treated as a finished phrase. Raise it if you are being cut off mid-sentence, lower it if the text lags behind you. A value outside 200-5000 ms is clamped into that range. Set here only: Settings -> Voice offers no picker, because nobody can tell 700 ms from 750 ms by feel, and the setting most people actually want when dictation cuts them off is `stt.endpointing` | `700` |
| `stt.partial_interval_ms` | How often the live transcript is refreshed while you speak. A value outside 100-5000 ms is clamped into that range. Set here only: Settings → Voice offers no picker for it, because a decode costs a large fixed amount plus a small amount per second of audio (about 0.78 s + 0.08 s per audio-second for `base` on a 32-core CPU build), so on any CPU build the recogniser, not this number, decides the real cadence | `400` |
| `stt.idle_evict_secs` | How long the local model stays in memory after your last recording. It holds roughly 150 MB at the default model and reloads in a fraction of a second, so lower this on a machine short of memory. `0` releases it as soon as you stop speaking. A value outside 0-86400 s is clamped into that range | `600` |
| `stt.threads` | CPU threads the local model uses to recognise speech. `0` or `"auto"` uses half the cores this process may run on (capped by a cgroup `cpu.max` quota such as `docker --cpus`), at most 16, which stays steady on a host busy with other work. Any other number from 1 to 1024 is used as given, lowered to the cores this process may run on when the model loads. On a 128-core host `large-v3-turbo` took 3.7-4.2 s on an 11-second clip at 16 threads, 2.0 s at 32, 1.25 s at 64 and 1.1 s at 96. `kirocrew config set` and Settings -> Voice refuse other values; a hand-edited unusable value loads as auto with a log warning. `KIROCREW_STT_THREADS` overrides it. A change applies at the next dictation, which reloads the model once; no restart is needed | `0` |
| `stt.endpointing` | While dictating, judge each finished phrase with a fast background model and send the message once it reads as a complete request, without you pressing anything. Needs `streaming` | `false` |
| `stt.submit_on_release` | Send the message once the transcript is ready when you deliberately stop dictating: letting go of hold-to-talk or of a held message box, releasing the push-to-talk key, or pressing the mic or the key again. Shift-click the mic, or slide sideways on the phone's hold bar, to keep a draft; with a push-to-talk binding that does not use Shift, Shift as you release works too. Cancelling, losing focus and the recording time limit never send, and nothing is sent if you typed, sent or switched chats while it was transcribing. Works with streaming and batch; applies to the next recording without a restart | `false` |
| `stt.slide_to_send` | On the phone's hold-to-talk bar, slide up and to the right before letting go to send the transcript once it is ready, or to steer the running turn where the composer's Send would steer. Sliding straight up or to the left still cancels. Only while `submit_on_release` is off, because then letting go keeps a draft; with it on, letting go already sends. Off by default, so the hold bar's single slide-up-to-cancel stays as it was | `false` |
| `stt.polish` | After a dictation finishes, hand the TEXT (never the audio) to a fast model that fixes punctuation and spacing, and replace what is in the message box a moment later. Off by default because this is the one part of `local` recognition that sends anything off your machine. It never blocks you — the recogniser's own text is already there and already sendable — and never CHANGES a word: a reply that altered one is discarded, so the worst case is that nothing happens. It also never touches anything you typed after you stopped talking | `false` |
| `stt.dictation_panel` | Show the animated dictation panel while recording instead of the thin status bar. Ignored when the OS asks for reduced motion, which falls back to the status bar | `true` |
| `stt.dictation_note` | End a message that holds dictated text with one line telling the agent it was dictated and may contain transcription errors, odd typos, misplaced words or punctuation. A message you only typed never gets it. The line is part of the message, so the transcript shows it too, and it rides every path the message takes: a queued send, a steer, a regenerate | `false` |
| `stt.timeout_secs` | Ceiling on transcribing one whole file: the audio decode, and each model load or recognition inside it. A value outside 10-3600 s is clamped into that range | `300` |
| `stt.transcribe_region` | AWS region for the Transcribe API (`transcribe` provider only) | `"us-east-1"` |
| `stt.transcribe_profile` | AWS profile for the Transcribe API. Empty uses the default credential chain (`transcribe` provider only) | `""` |
| `stt.transcribe_vocabulary` | Name of an Amazon Transcribe custom vocabulary to recognise your names and terms, from the same region. Its language must match `stt.language_code`, or Amazon Transcribe refuses it and dictation fails. Empty uses none (`transcribe` provider only) | `""` |
| `stt.transcribe_languages` | Languages speakers switch between in one recording, for example `["vi-VN", "en-US"]`. With two or more, a live Transcribe stream identifies the language of each part and transcribes it in that language instead of using `stt.language_code`; with fewer, `stt.language_code` is used. At most five, one dialect per language (`en-US` and `en-GB` cannot be listed together), and a list that breaks either rule is ignored with a log warning. Applies to streaming dictation and meetings; a voice message, or dictation with `stt.streaming` off, still uses `stt.language_code`, because Amazon Transcribe identifies several languages only in a raw PCM stream. A custom vocabulary is then sent in the form identification accepts, and its language should be one of the candidates. Needs `amazon-transcribe` 0.6.3 or newer (`transcribe` provider only) | `[]` |

#### Where your audio goes

- **On the computer Kiro Crew runs on** (`local`, `apple`): the audio is processed there and
  not saved. From a phone or another computer it goes there first.
- **Amazon Transcribe**: the audio is streamed to AWS. No transcription job or file is
  created in your account, which is why the Transcribe console shows nothing. AWS may keep
  a copy to improve its services; an
  [AI services opt-out policy](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_manage_policies_ai-opt-out.html)
  in AWS Organizations stops that and deletes what was kept for it.
- **Codex** (experimental): the audio goes to OpenAI through your Codex ChatGPT login, with
  no separate API key. Your OpenAI account's retention rules, usage and limits apply, and
  voice access is checked when recording starts. Kiro Crew does not save the audio.

The text you dictate is saved with your message, like anything you type. A recording that
fails to transcribe is not kept on the computer Kiro Crew runs on. When the message box offers
to retry or save it, do that before you dictate again or close the tab.

#### Start dictation without the microphone button

Both are in **Settings > Voice > Fine-tuning** and are kept per browser. A new browser
starts with the ones you last saved in another.

- **With a key.** The default is Right Option on a Mac and Alt + Shift + Space elsewhere;
  **Shortcut key** under **Dictation key** shows yours.
  **How the key works**: Press on/off starts and stops with a press, Hold to talk records
  while you hold the key, and Both does either: a press shorter than **Tap vs. hold cutoff**
  starts recording and leaves it on. A key such as Option, Control or Shift types nothing on
  its own. Right Alt is not recommended on Windows and Linux, where most layouts use it to
  compose characters.
- **By holding the message box** (off by default). Hold the mouse or trackpad button on the
  message box to talk, and let go to finish. Moving the pointer cancels, and a quick click
  still places the cursor. A longer **Hold time** keeps a slow click from starting it.

#### The local provider downloads one model, once

Recognition needs weights, and they are too large to ship inside the package, so
the first time you dictate Kiro Crew fetches the model named by `stt.model` and
every session after that loads it from disk. `base` is 148 MB. The others are
78 MB (`tiny`), 488 MB (`small`) and 1.6 GB (`large-v3-turbo`). The dashboard says
a download has started before it begins and reports its progress, because a silent
transfer of that size is indistinguishable from a hang.

Every download is verified against a pinned sha256 digest and is only moved into
place once the digest matches, so a tampered mirror, a truncated transfer or a
captive-portal login page cannot become your speech model. Weights live under
`models/whisper/` in the data home. Deleting one just costs you the download
again.

Desktop users install nothing else by hand: the app already carries the
recognizer, decoder, and AWS client (the Intel Mac app carries no recognizer
or decoder: Settings names Transcribe or turning voice off instead, and
compressed audio uses a system FFmpeg, as in a source environment). In a source
environment the recognizer and AWS client are the optional `voice` extra,
installed as its own dependencies
(`pip install "boto3>=1.34,<2" "amazon-transcribe>=0.6.3,<1" "pywhispercpp>=1.5.3,<2"`):

- **Intel Macs have no prebuilt recognizer.** Every other platform Kiro Crew
  supports (Apple silicon macOS, glibc and musl Linux on x86_64 and arm64, and
  Windows) installs a ready-built wheel. On an Intel Mac `pip` falls back to
  building from source, which needs a C++ toolchain and CMake. Settings reports
  that as its own state rather than as a missing extra, because the two need
  different fixes.

  If you would rather not build it, installing only the cloud half
  (`pip install "boto3>=1.34,<2" "amazon-transcribe>=0.6.3,<1"`) gets you the AWS
  Transcribe client on its own. `pip` resolves an extra all-or-nothing, so on a
  platform without the recognizer wheel the full `voice` extra installs *nothing* —
  including the Transcribe client, which has no such limitation. This is the way to
  get the paid provider on a host that cannot build the free one.
- Compressed audio still passes through ffmpeg internally: a voice note arrives
  as ogg/Opus and a browser recording as webm. Desktop releases bundle and verify
  a pinned decoder, so there is no separate FFmpeg installation step. Source
  environments use a system FFmpeg from the fixed platform paths — never an
  executable inside an agent-writable project venv — and where the host packages
  none, **Settings > Voice offers a one-click decoder download** that fetches the
  same pinned bytes into `<data home>/models/ffmpeg/` and verifies them
  against a built-in SHA-256 digest before anything is executed. The digest is the
  trust anchor, so `~/.local/bin` is still not a place a decoder can be installed
  for Kiro Crew's use. If that download fails, the page offers to hand the failure
  to a chat session, which is given the host details and the trusted locations.

#### Retired providers

The `whisper`, `mlx`, `parakeet` and `faster` providers are gone. Each of them
needed a runtime you had to install yourself (a `whisper` command on `PATH`, or an
`mlx-whisper` / `parakeet-mlx` / `faster-whisper` package), which is exactly the
work `local` removes while recognizing the same speech. On Apple silicon the GPU
acceleration that `mlx` existed for is already in the bundled recognizer.

A config that still names one keeps working: it is read as `local`, and the
gateway log says which value it replaced. The settings those providers used
(`whisper_path`, `mlx_model`, `parakeet_model`, `device`) are ignored if they are
still present, so there is nothing you have to remove by hand.

### Voice replies

Spoken replies live in the `voice_reply` block of `config.json`: `enabled`,
`auto_speak`, `auto_speak_after_dictation`, `provider` (`system`, the default host
speech engine, or `polly`), `voice_id`, `engine`, `rate`, `pitch`, `aws_profile`,
`region`, `system_voice` and `language_code`. `auto_speak_after_dictation` (off by
default) makes the dashboard's auto-speak read aloud only a reply to a message you
dictated; replies to typed messages stay silent, and Read aloud still works.
`language_code` is a language tag such as `en-US` for spoken
replies; empty, the default, lets each provider use its own default language, and
the built-in providers speak the language of the selected voice. A Chinese,
Japanese or Korean text is read by a `system` voice of that language when the selected
one does not speak it and the computer has one.
The `piper` provider was removed; a saved `piper` value speaks with `system` and
logs one warning, and its `piper_*` keys are ignored. A running gateway picks up a
change to this block in `config.json` without a restart. When `config.json` has
its own `voice_reply` block, an edit only to `config.local.json` waits for the
next restart; when it has none, the overlay's block is what the gateway sees, so
that edit applies live too. **Settings > Voice** is the writer for this block. It is not in
the config schema, so `kirocrew config set voice_reply.<key>` changes only a key
that `config.json`'s own `voice_reply` block already holds; any other key answers
`Unknown key`.

### Paid AWS services need an explicit confirmation

Two providers reach a **paid** AWS service: `voice_reply.provider: "polly"`
(text-to-speech) and `stt.provider: "transcribe"` (speech-to-text). Selecting
one is not enough to start spending — neither sends a request until you confirm
it in **Settings > Voice**, and the confirmation names the AWS account it
resolves to first.

Three things worth knowing:

- **An empty profile is not "no account".** With `aws_profile` /
  `transcribe_profile` unset, nothing is passed to the provider and its own
  default credential chain resolves — environment variables, the shared config's
  `default` profile, or container/instance metadata. The confirmation shows you
  which account that turns out to be.
- **A confirmation is tied to the profile, region and account it was given for.**
  Changing the profile or region asks again, and the live account is re-checked
  before each call: if the profile is later repointed at a different AWS account,
  the call is refused and the confirmation withdrawn.
- **The check needs to be able to run.** If the account cannot be resolved, the
  call is refused rather than allowed, so an outage withholds a paid request
  instead of risking an unconfirmed charge.

The record lives in `aws_service_consent.json` in the data home rather than in
`config.json`, because it is an authorization rather than a preference. The
agent's file tools refuse to read or write it, and Kiro Crew's own
[sandbox](#sandbox) mounts it read-only for the agent's shell: on the default
harness a shell there can read the record, and cannot write one through that
mount. The authenticated dashboard is the only writer — there is
deliberately no CLI verb, because a terminal command that records a grant on
request is a grant an automated caller can take.

That mount is only as present as the sandbox. A shell command is not checked by
the path it names, so where no Kiro Crew sandbox wraps the agent's shell (on
native Windows, where a chat on the default harness runs unconfined by default,
and at an effective `agent.sandbox` tier of `off`) the shell can write the file.
Kiro Crew reads a row written that way as a confirmation when it names the
profile and region in use and the account that profile resolves to. On such a
host a command that writes the file is an ordinary shell command to Kiro Crew's
[tool approval](security-model.md#interactive-approval): whether it asks first
follows the chat's approval settings, and its card shows the command, not that
it confirms a paid AWS service. For native Windows with `agent.sandbox` at
`auto` or `strict`, the
[Windows install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/windows-install.md#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in)
has the setting that refuses those chats instead.

Both local defaults (`system` for TTS, `local` for STT) need no AWS account and no
confirmation. `system` additionally needs nothing installed on macOS and Windows,
which is why it is the TTS default.

### An AWS profile per project

`aws.project_profiles` binds an AWS named profile to a project directory. A
session working in that directory starts its agent with `AWS_PROFILE` (and
`AWS_DEFAULT_PROFILE`, which some tools read first) set to the profile, so `aws`,
the SDKs and tools built on them use that profile by default. It works with any
profile in your own AWS config: IAM keys, SSO, `credential_process` or `aws login`.

The setting gives the session a profile name, not a credential. The name
resolves only where the session can read the AWS files that define the profile.
Where they are hidden from it (the `strict` sandbox tier, a masked agent
harness, or a sandbox outside Kiro Crew that the host runs agents in), `aws`
answers that the profile could not be found, and the agent is told to say so
once and not to retry it. See
[Blocked commands and credential access](blocked-commands.md).

Set it from the chat composer: click the project folder in the project pill, and
the project picker carries an **AWS profile for this project** row once you have
AWS profiles registered in AWS Control or the project is bound. Pick a profile,
type another name in **Other profile name** and click **Use profile**, or pick
**No profile** to go back to the gateway's own AWS sign-in. The pill itself then
shows the bound profile. You can also edit the map directly:

```bash
kirocrew config set aws.project_profiles '{"/home/me/src/billing": "billing-prod", "/home/me/src/sandbox": "dev"}'
```

How a session's directory is matched:

- **The deepest mapped directory wins.** A key covers the directory itself and
  everything under it, so `/home/me/src` and `/home/me/src/billing` can both be
  bound and `billing` gets its own profile.
- **Matching is on whole path components after resolving symlinks.**
  `/a/proj` does not cover `/a/project2`, and a symlink counts as the
  directory it points to.
- **An unmapped directory keeps today's behaviour:** the agent gets whatever
  credential chain the gateway itself has.
- **A profile the caller sets itself wins**, for example a scheduled job's
  `env` with its own `AWS_PROFILE` or `AWS_DEFAULT_PROFILE`.
- **A change reaches sessions started after it.** A session that is already
  running keeps the environment it started with.
- **A subagent follows its own directory.** It shares its parent's agent process
  only when its directory binds the same profile as the parent's. Otherwise it
  starts a process of its own, with the profile its directory binds or with none.

When a bound profile's sign-in no longer works, the profile in the pill turns amber.
For an SSO profile or an `aws login` profile its tooltip gives the command to run:
`aws sso login --profile <name>`, or `aws login --profile <name>` for an AWS project.

**AWS project login.** A project of the new AWS experience signs a local tool in
with `aws login` (AWS CLI 2.32.0 or later), not with SSO or keys:

- **The command.** Run `aws login --profile <name>` in a terminal on the computer
  that runs Kiro Crew, then choose the project in the browser page it opens. On a
  computer with no browser, add `--remote`: the CLI prints a link and waits for the
  code that page gives you. Type that code into the terminal only. Kiro Crew does
  not run the sign-in for you, and an agent is told to hand you the command and
  never to ask for the code in a chat.
- **The Region.** A project lives in one Region. Set it once with
  `aws configure set region <region> --profile <name>`; otherwise `aws login` asks.
- **One profile per project.** Give each project its own profile name, and bind
  each to its folder here.
- **12 hours and 90 days.** The sign-in lasts at most 12 hours; then the pill turns
  amber and AWS Control's **Reconnect** shows the command again. After 90 days AWS
  asks you to approve access in the browser once more.

The profile is set on the agent's harness process itself, not only on the commands
the agent runs: kiro-cli, KAS, Claude Code, Codex, OpenCode, Pi, Goose, DeepSeek,
Copilot and Antigravity all start with it. A harness that signs its own model calls through the AWS credential chain
signs them with the bound profile too. Claude Code set up for Amazon Bedrock
(`CLAUDE_CODE_USE_BEDROCK=1`) is one, and the bound account then needs access to the
Bedrock model. Under the `strict` and `cc` sandbox modes `~/.aws` is hidden from
the agent (`cc` keeps a read-only `~/.aws/config`), so there a profile that needs
`~/.aws/credentials` or the SSO cache does not resolve for the harness either.
OpenCode's own credential mask exposes no file in `~/.aws`, in any sandbox mode, so do
not rely on a profile kept there, bound here or named in `opencode.json`. On Windows,
OpenCode can still read `~/.aws/config` while a Codex session is running, because masked
sessions share one set of file labels.
For Amazon Bedrock, give OpenCode a Bedrock API key instead: run `opencode auth login`
in a terminal on the gateway host and choose Amazon Bedrock. OpenCode saves the key in
its own `auth.json`, which stays readable to it. The key's IAM identity must allow
`bedrock:CallWithBearerToken`, and a short-term key lasts at most 12 hours. Codex
keeps only `~/.aws/config`; see [ACP Backend](#acp-backend).
kiro-cli and KAS sign in with Kiro's own login, and Codex,
OpenCode, Pi, Goose, DeepSeek, Copilot and Antigravity call whichever provider their own configuration names. Kiro
Crew does not check whether any of them also reads `AWS_PROFILE` for its model calls.

A profile name must be 1 to 128 letters, digits, `_`, `.`, `+` or `-`, and must not
start with `-`. A bad name or a relative directory is refused when you save it, and
ignored with a warning if a hand edit puts it in `config.json`.

The binding is a default, not a boundary. Only the profile **name** is stored and
passed on, and no credential is read or copied. The agent can still name another
profile. The binding is read only from your own `config.json`, never from a file
inside the project, so a cloned repository cannot choose which account its agent
uses. For separation beyond picking the account:

- A [crew](crew-members.md) gives a project its own workspace, memory store and
  approval mode.
- A separate Kiro Crew instance, with its own `KIROCREW_HOME` and port, keeps
  everything apart.

### Memory and embeddings

Embeddings are always on and run in-process through the bundled
llama-cpp-python runtime. There is no server to install and no way to disable
them, so there is no enable switch here: only knobs for *which* model runs.

| Key | Description | Default |
|-----|-------------|---------|
| `memory.embedding_provider` | Vector embedding backend. `"llama_cpp"` runs the model in-process; `"ollama_http"` embeds through the Ollama server at `memory.ollama_url` (see [memory-and-learning.md](memory-and-learning.md#using-an-ollama-server)). Any other value in an existing config, including a legacy `"ollama"` or `"none"`, is coerced to `"llama_cpp"` on load. Needs a restart | `"llama_cpp"` |
| `memory.embedding_dim` | Output width of the embedding model in use. Must match a custom model's real width, or the load is refused; with `"ollama_http"`, a server model of another width embeds nothing and the log names the width to set | `1024` |
| `memory.ollama_url` | Base URL of the Ollama server for `"ollama_http"`. A loopback address needs nothing more; any other host needs `memory.ollama_allow_remote` and `https://`. Credentials, query strings and redirects are refused. Needs a restart | `"http://127.0.0.1:11434"` |
| `memory.ollama_model` | Embedding model the server serves, as `/api/tags` lists it (for example `"nomic-embed-text"`). Required for `"ollama_http"`; changing it regenerates stored embeddings. Needs a restart | `""` |
| `memory.ollama_allow_remote` | Permit a non-loopback `memory.ollama_url`. Memory and knowledge text then leaves this machine. Needs a restart | `false` |
| `memory.ollama_auth` | How requests to `memory.ollama_url` are authenticated: `"none"`, or `"aws_sigv4"` to sign each one with AWS Signature Version 4 for a server behind IAM (API Gateway, a Lambda function URL). Any other value sends nothing. Signing needs botocore. Needs a restart | `"none"` |
| `memory.ollama_aws_region` | Region the `"aws_sigv4"` signature is scoped to. Empty uses `AWS_REGION`, then `AWS_DEFAULT_REGION`; with neither set nothing is sent. Needs a restart | `""` |
| `memory.ollama_aws_service` | Service the `"aws_sigv4"` signature is scoped to: `"execute-api"` for API Gateway, `"lambda"` for a function URL. Needs a restart | `"execute-api"` |
| `memory.ollama_aws_profile` | AWS profile whose credentials sign `"aws_sigv4"` requests. Empty uses the default credential chain. Only the name is stored. Needs a restart | `""` |
| `memory.embedding_threads` | CPU threads llama.cpp may use per embedding call; explicit settings are clamped to the CPUs the process may run on, which a CPU-set restriction (`--cpuset-cpus`, `taskset`) narrows below the host's cores | `4` (`6` where the process may use 12 or more CPUs; a saved `4` is read as this default there, so set 3 or 5 to stay low) |
| `memory.embedding_bulk_threads` | Threads used for background embedding; `0` inherits `embedding_threads` | `1` |
| `memory.embedding_bulk_duty` | Target fraction of worker time spent on background embedding; interactive queries take priority | `0.2` |
| `memory.embedding_weight_repack` | Keep llama.cpp's CPU-repacked copy of the embedding weights, which speeds up background embedding. Where that copy is made, as on Apple Silicon Macs, `false` saves about 450 MB while the model is loaded; background embedding gets slower and new vectors differ very slightly from stored ones. On x86_64 Linux the shipped model is not repacked, so it changes nothing there. Applies at the next model load | `true` |
| `memory.embedding_idle_evict_secs` | Unload the embedding model after this many seconds with no embedding; the next search loads it again. `0` keeps it loaded. `"auto"` is 600 on a machine with 16 GiB of memory or less, where opening, typing in or sending to a chat and any channel message load it again before it is needed, and 3600 elsewhere. A number you set is always kept | `"auto"` |
| `memory.embedding_child_process` | Load the embedding model and run inference in a separate low-priority child process, so embedding work never competes with the gateway process. Off by default: the model runs inside the gateway, because the child cannot yet stop a long background embedding when a search or prompt needs one, so those can wait behind it and fall back to keyword results. If the child cannot start, the model loads inside the gateway instead. Takes effect at the next model load | `false` |
| `memory.consolidation_write_child_process` | Run the memory writes that history consolidation makes (extracted facts, episodes and lessons) in a separate low-priority child process, so they never compete with turn context building for the gateway process's interpreter lock. Off by default: the writes run inside the gateway. If the child crashes, times out or cannot start, the pass writes in the gateway instead, so no write is lost. Takes effect at the next consolidation pass | `false` |
| `memory.recall_pool_processes` | Number of child processes (0 to 8) that answer the memory reads of a turn's context (facts, episodes, lessons), so sessions that build their context at the same time use several cores instead of taking turns on the gateway process's interpreter lock. `0` keeps those reads inside the gateway. Each process holds its own copy of the store's search data (about 0.75 GB for a store with 54k facts, 27k episodes and 12k lessons), so memory use grows with the store and the count. If a process cannot start, is short of memory, crashes or times out, the read runs in the gateway instead. Takes effect within a second | `0` |
| `memory.index.mode` | Whether recall in a bot's memory reads its candidates from an index instead of every memory. `on` answers from an index beside each store (`<store file>.index/`) once it is built, and reads every memory while it builds. `off` reads every memory and keeps no index. `shadow` builds the index and checks its answers against the full read without changing them. With the `local` backend, `on` and `shadow` need the `memory-index` extra (usearch, Apache-2.0); the gateway installs it in the background, and recall reads every memory until it lands. If it cannot install (no network, no package for this computer, the desktop app's bundle), recall keeps reading every memory and the gateway log says why; `kirocrew doctor` shows it too. To keep the index off: `kirocrew config set memory.index.mode off`. A stored `off` is removed once, on the first load after upgrading from a build before 0.16.0 (pre-releases included) | `on` |
| `memory.index.backend` | Which index backend serves the stores. `local` keeps the index in files beside each store; `exact` is the reference scan | `local` |
| `memory.index.exact_rows` | Below this many stored vectors, a store's vector search compares every vector instead of searching an approximate graph | `20000` |
| `memory.recall_pool_worker_max_mb` | Memory limit for one recall worker. A worker is not started while less than this is free on the host, and a worker whose resident memory passes it after a read exits and is replaced by the next read. Used only when `memory.recall_pool_processes` is above 0 | `3072` |
| `memory.embed_model_url` | Override HTTPS URL for the embedding-model GGUF download (mirrored or airgapped hosts). Empty uses the public Kiro Crew CDN. `KIROCREW_EMBED_MODEL_URL` wins over both. Downloads are sha256-verified regardless of source | `""` |
| `memory.embed_model_path` | Absolute path to a local GGUF to run **instead of** the bundled Qwen3-Embedding-0.6B. When set, the default model is never downloaded, so a custom model survives a default-model version change. Set `embedding_dim` to the model's output width. Changing the model changes the vector space, so stored embeddings are regenerated in the background. A configured-but-unreadable path fails closed (keyword search still works) rather than silently reverting to the default and re-embedding your corpus. Editable from the dashboard (Memory → Embedding Model). `KIROCREW_EMBED_MODEL_PATH` wins over this | `""` |
| `memory.embed_model_id` | Optional label for a custom model. The vector-space identity is `<label>:sha256:<digest>` of the model file's bytes, so two different models of identical name and size are always told apart and this key cannot pin or override that identity. A model recorded without a label takes the pooling its GGUF declares into its id, after the digest (`custom:sha256:<digest>@mean`, `custom:sha256:<digest>@cls`); a label you set, whatever it contains, keeps last-token pooling. A custom model applied before Kiro Crew read the declared pooling keeps last-token pooling and its vectors until you apply it again. A file replaced in place under a `custom` id takes the new file's declared pooling (its digest changed, so it is re-embedded anyway); a label you set carries over. Applying a model from the dashboard writes the resulting id together with `memory.embed_model_stamp` (the file's device, inode, size and timestamps); an unchanged file reuses the stored digest at startup instead of re-hashing the weights | `""` |
| `memory.semantic_confidence_threshold` | Minimum similarity score for a semantic search result | `0.8` |
| `memory.episodic_dedup_threshold` | Similarity threshold for deduplicating episodic memories | `0.88` |
| `memory.episodic_max_results` | Max episodic memories injected per session | `8` |
| `memory.episodic_max_count` | Max total episodic memories stored | `10000` |
| `memory.decay_rates` | Per-tag episodic recency decay rates, per day (score factor `exp(-rate * days_old)`). Keys are memory tags (case-insensitive); the reserved `default` key replaces the built-in `0.03` for memories matching no configured tag. A memory carrying several configured tags uses the slowest (smallest) rate, so a broad tag can never age out a long-retention one. `0` never ages out of retrieval ranking; `1` falls out of retrieval within about a day. Ranking only: `episodic_max_count` cap eviction (lowest importance, then oldest) still applies regardless of decay rate. Values are clamped to `0..10`; non-numeric values are ignored with a logged warning. Example below the table. | `{}` |
| `memory.session_affinity` | V2 only. Additive boost for memories from the current conversation in recall ranking. `0` (default) = disabled; `0.10` = recommended. When a query is ambiguous, same-session episodes score higher than identically relevant episodes from other sessions. A flat lift added after recency, only to entries already admitted on relevance, so it can rank a same-session entry above one from another session that scores up to `0.10` higher. Clamped to `0..0.10`. | `0` |
| `memory.recency_boost` | V2 only. Maximum multiplicative boost for recent memories in recall ranking, falling off hyperbolically: half at 7 days, a third at 14 days. `0` (default) = disabled, preserving the age-neutral ranking; `0.15` = a 15% boost for today's entries. A recent entry can outrank an older one that scores up to (1 + boost) times higher. Clamped to `0..1`. | `0` |
| `memory.history_idle_hours` | Hours of inactivity before history consolidation. A chat that never goes idle that long is consolidated once its oldest unread message is that old. At least `0.5`: `kirocrew config set` refuses a smaller value; in `config.json` one is raised to it, and a value that is not a positive number uses the default | `3.0` |
| `memory.history_max_days` | Days of history to retain before pruning. `0` or more: `kirocrew config set` refuses a negative number, and in `config.json` one uses the default | `365` |
| `memory.backup_enabled` | Periodic rotating backups of every active memory store (the default store, named V1 stores and member V2 stores); retention does not delete active memories | `true` |
| `memory.backup_keep` | Backup copies retained per store, with a minimum of one. While `config.json` or `config.local.json` does not read or parse, the daily backup and `kirocrew memory backup` without `--keep` remove no old copy | `7` |
| `memory.persistence_enabled` | Global switch for persistent memory. Off: no automatic memory writes anywhere — `learn_add` and `kirocrew learn add` refuse, history consolidation pauses entirely (no LLM turn spent), task-runner lesson extraction skips — and stored memory/lessons are not injected into new sessions. Within-conversation context is unaffected, and explicit dashboard edits/deletions (the right to forget) stay available. | `true` |
| `memory.writes_enabled` | Read-only memory. Off: the same automatic writers `memory.persistence_enabled` stops are stopped (`learn_add`, `kirocrew learn add`, history consolidation, task-runner lesson extraction, app-owned projections), while stored memory and lessons are still injected into new sessions and `memory_recall` still answers. Incognito and temporary sessions behave as before. Explicit dashboard edits/deletions stay available | `true` |
| `memory.lesson_extraction_enabled` | Off: history consolidation and the task runner save no extracted lessons. The rest of each consolidation pass (history, semantic and episodic memory, and the preferences and projects files on an install whose memory is not yet migrated) still runs, and `learn_add` still saves lessons | `true` |
| `memory.show_lesson_sweep_notice` | On: when a new lesson makes the agent remove an older one that contradicts it, the chat that saved the new lesson shows a line naming both (Settings > Memory > Settings). Off: no line; the removal still happens, and the agent's next `learn_add` or `learn_list` answer still names it, so the agent can restore a wrong removal | `false` |
| `memory.kind_routing` | What history consolidation does with the `kind` it tags each `project.*` fact with: `fact`, `event` (something that happened) or `state` (the status of tracked work that the system tracking it already holds: a code change under review by any name, a ticket, a CI run or a branch, plus a next step, a count or a worktree path, and an item mixing a lesson with such a status). The consolidation prompt is the same under every mode. `enforce` (default) makes one small extra model call per pass, before the writes, that tags the routed `project.*` facts (key and value only, no chat text), then skips a state item and writes facts and events as before; a failed call writes nothing and the pass is retried, and its last attempt writes the pass without those `project.*` facts. `off` makes no extra call and writes every fact. A stored `shadow`, a mode this setting no longer has, reads as `enforce`. Stored facts are never changed. `pref.*`, `user.*`, lessons and facts you state yourself are never routed | `"enforce"` |
| `memory.pref_kind_routing` | Whether history consolidation's `pref.*` and `user.*` facts get the same `state` check as `project.*` ones under `memory.kind_routing`, so the status of tracked work is not stored as a fact about you. `off` (default) keeps today's prompt and writes. `shadow` (opt-in) writes every fact as before and, in one small extra model call after the writes, only counts which ones would be skipped, inside the same caps as kind routing (one counter row a day; keys only, at most 150 a day, for the first 14 days). `enforce` adds one line to the consolidation prompt saying `pref.*` and `user.*` are only for your own preferences and who you are, and skips a `state` item. Facts you save yourself, the preferences file and stored facts are never changed. `kirocrew memory shadow report --stage pref_kind_routing` shows the shadow results. |
| `memory.extraction_instructions` | Free text, in your own words, that steers what history consolidation extracts: what to keep (`keep build commands`) and what never to store (`never store customer names`). Empty keeps today's prompt unchanged. The text is added to the consolidation prompt as one fenced block after the fixed rules, so it cannot change the answer format or the limits. It guides the model; it is not a filter, so check the Memory page if a topic must never appear. Stored memory and facts you save yourself are not touched. Text past 2,000 characters is ignored, and a value that is not text reads as empty | `""` |
| `memory.lesson_origin_gate` | Whether a lesson learned from turns no person sent (another session's message, an auto-nudge, a cron or heartbeat run) may become a standing rule. `enforce` (default) stores such a lesson as an `on_topic` finding, never dropping it, and saves a `learn_add` that such a turn triggered as `on_topic` under its own source rather than as yours. Either one is stored without its NOT clause: re-saving a rule that is already stored attaches the new clause to the stored row and keeps that row's tier, so the clause would reach a standing rule. `off` lets such a lesson keep the tier it was given. A stored `shadow`, a mode this setting no longer has, reads as `enforce`. A span with any message from you keeps its tiers; judging each lesson by your own words is `memory.lesson_tier_policy`. Stored lessons are never changed. Whether a `kirocrew learn add` run counts as an agent's is decided by a best-effort check, not a boundary; on Windows that check reads only the environment Kiro Crew gives an agent's processes | `"enforce"` |
| `memory.fact_origin_gate` | Whether facts about you (`pref.*` and `user.*` keys, and the preferences file, which consolidation writes only while memory is not yet migrated) may be learned from history consolidation of turns no person sent (another session's message, an auto-nudge, a cron or heartbeat run). `enforce` (default) does not write or delete such facts, and leaves the preferences file as it is, when no message from you is in the span; it keeps one counter row a day, counts only. `off` writes them as before. A stored `shadow` reads as `enforce`. A span with any message from you is unchanged. `project.*` facts, episodes and stored facts are never changed | `"enforce"` |
| `memory.defer_unattended_consolidation` | On: an automatic history consolidation pass (the 30-message per-turn pass, the idle pass and the session-end pass) over turns with no message from you (only automation, cron or heartbeat runs, or another session's messages) makes no model call and waits until a pass that includes one of your messages, which then reads the waiting turns with yours. It runs anyway once 120 rows are waiting or the oldest waiting row is 24 hours old. Off consolidates as before. `kirocrew consolidate`, a consolidate started from the dashboard and messaging-channel sessions are never deferred. A chat only other sessions write to is consolidated only at those caps, its project facts included. Nothing waits while `memory.fact_origin_gate` or `memory.lesson_origin_gate` is `enforce` (the default of both, so set both to `off` to use this): those gates judge turns by whether a message from you is among them, so turns that waited for yours would escape them | `false` |
| `memory.lesson_tier_policy` | Which tier a new lesson from history consolidation gets. `off` keeps today's prompt and writes. `shadow` (opt-in) writes every lesson as before, asks the model for your own words behind each `always` lesson in one extra small call after the writes, and only counts, inside fixed caps, which new lessons the policy would save as `on_topic` findings, and how often a later `learn_add` teaches one of them again. `enforce` asks for those words in the consolidation prompt and saves a lesson as an `on_topic` finding unless they are in one of your messages and say what the rule says (their meaning is compared with the rule through the embedding model; with no embedding model, no lesson stays standing); a lesson with no tier is saved as a finding too. Your own `learn_add` and dashboard writes, and stored lessons, are never changed | `"off"` |
| `memory.lesson_fold` | Whether the session-start rule block leaves out rules that repeat another one: same scope and tier, and either the same text (ignoring case, spacing and Unicode width) or stored vectors at cosine 0.95 or more. `off` keeps every copy. `enforce` (default) keeps the first copy of each rule (yours first, then the newest) and the block says how many were folded; `learn_list` still shows all. A stored `shadow`, a mode this setting no longer has, reads as `enforce`. A folded rule is not counted as a budget omission. Rules you taught are never folded, a copy that adds a NOT-clause is kept, and no stored lesson is changed | `"enforce"` |
| `memory.pinned_memory` | Whether each chat keeps pinned memory: memories of the chat's own memory that it must not forget. `enforce` (default): the agent pins a memory when you say it matters for the whole chat, or when it judges so, and unpins it once it stops applying; each change adds a line to the chat. After every compaction each pinned memory is sent to the model again as it reads now. Past 30,000 characters together, only the most recently pinned that fit are sent, and the agent is told which were left out. `off` sends and changes none; the pins already kept in each chat stay. Settings -> Memory has the switch | `"enforce"` |
| `memory.lesson_topic_index` | Whether the session-start rule block is followed by a short index of the rules its budget left out, so the model knows what to ask `memory_recall` for. `off` (default) adds nothing. `shadow` adds nothing either and records, in the local injection receipts, the index `enforce` would add: each topic's id, rule count and a short hash per rule, never any text. `enforce` adds it after the rule block's omission line: one line per topic (its three most distinctive words and its rule count), a line for the rules in smaller topics, and a hint to call `memory_recall` with a topic's words, at most 1,500 characters. Topics group rules by their stored vectors (cosine 0.6 or more to the topic's first rule) or, with no vector, by their stored category; no model is called and the message is not embedded. Only rules the budget left out are indexed: the rule block keeps the same rules in the same order under every mode | `"off"` |
| `memory.rule_authority_order` | How the session-start rule block orders its rules. `off` keeps the relevance order. A stored `shadow`, a mode this setting no longer has, reads as `enforce`. `enforce` (default) lists rules saved as yours (`learn_add`, dashboard, CLI) first, then rules inferred from sessions; inside each group the relevance order holds. `newest_first` is `enforce` with your 5 most recently saved or changed standing rules at the head of the block, newest first, and the other rules in their order: relevance counts every word a rule shares with the first message, so under `enforce` a rule you just taught can rank behind every older rule and miss the budget. With `memory.lesson_origin_gate` at `off`, a `learn_add` an agent made on its own still counts as yours. The rule budget and its omission line are unchanged, and no stored lesson is changed | `"enforce"` |
| `memory.member_lesson_dedup` | Whether a crew member's private memory folds a lesson its consolidation learned into a stored copy of the same rule: same scope and tier, and either the same text (ignoring case, spacing and Unicode width) or stored vectors at cosine 0.95 or more. `enforce` (default) skips a textual copy, and retires a new near-copy with a saved revision once it has its vector and before a dashboard turn was given it, when the stored rule it copies is one you taught or is newer; a near-copy of an older inferred rule is kept, since it may correct it, and the rule block shows the newer one; it keeps one counter row a day, counts only. `off` writes every lesson as before, and setting the flag to `off` restores the rows it retired on the next embedding sweep. A stored `shadow` reads as `enforce`. A copy that adds a NOT-clause is kept. Lessons you taught are never folded. Under `enforce` the main store also counts how many of its own merges (newest wins above cosine 0.85) fall below 0.95; its merges do not change | `"enforce"` |
| `memory.relevance_rule` | Which word matches let past findings, task facts and the activity block's project and history sections into a new session. `enforce` (default) counts only words of 3 or more letters or digits and two-character pairs of Chinese, Japanese or Korean text, so a greeting such as "hi" admits nothing; a task fact also needs the private store's evidence check (enough shared words, or an embedding match above its floor). A message that names no topic gets the findings notice and no project or history sections. `off` restores the old match, where any shared word counts, even one of 1 or 2 letters. A stored `shadow`, a mode this setting no longer has, reads as `enforce`. The rule block, preferences and episodes are unchanged, and no stored row is changed | `"enforce"` |
| `memory.dream` | Dreaming: while no chat turn is running, at most once a day per memory store and only once a day has passed with 20 new lessons or 5 new sessions, look over up to 2,500 stored lessons and project facts (10 minutes at most) for exact copies, near-copies, work status that GitHub or git already holds, keys that differ only by a number, old untagged rules, and experiences no chat used for 30 days: an on-topic or old plain-text lesson that no injection receipt (`usage/injections/`) names in a lesson block, a `memory_recall` result or a re-teach over the last 30 days. No retirement is proposed until the receipts reach back 30 days and Dreaming has been on without a break for 30 days (recall lines are written only while a memory stage is on; turning Dreaming `off` restarts that count), or while a turn served lessons without a receipt -- a channel, cron, heartbeat, hook or incognito chat -- in that span, or an agent's `memory_recall` was answered in any mode other than auto. Retirement is also held while the receipts' sample caps dropped a recall or re-teach line in that span, or a recall or re-teach line of this store reaches the 20-id cap and may omit a use. A rule that forbids or guards an action ("never", "do not", push, guard, credentials and the like) is never proposed for retirement, since such rules are quiet by design. At most 100 retirements are proposed a run; the rest wait for later runs. Only pairs that are close but not clearly the same go to the consolidation model, which writes one merged sentence (at most 20,000 input tokens a run); code checks every proposal. Dreaming also lists topic clusters: three or more lessons of one scope and tier that say one topic in different words (mean cosine 0.80 or above), with one suggested rule; a cluster of five or more rows that are mostly procedures is listed as a script or skill that would replace them, which Dreaming never writes. A cluster may cite an L1 or L2 rule, or one with a NOT-clause, but only names it and never changes it. `off` schedules and reads nothing, and removes the `memory-dream.observing` stamp under the data home. `propose` keeps an approval list you read with `kirocrew memory dream list`; nothing in it is applied. Each run first drops proposals whose rows were deleted or changed since they were listed, or that the current rules do not propose. When the list is still full (500 entries), the oldest proposals from earlier runs roll off to make room, counted in the run receipt, and the scan keeps going; a rolled-off proposal changes no memory. `kirocrew memory dream run` asks for a run now. `kirocrew memory dream label` draws a sample of proposals of each kind for you to mark agree or disagree, kept in `usage/dream-labels/` and never in the store; `kirocrew memory shadow report` shows one row per kind with its replayed misses against every kept row and your labels' precision. Lessons you taught are never proposed for change | `"off"` |
| `memory.consolidation_selection` | Which stored facts history consolidation shows the model when there are too many for its 64 KiB table. `newest` shows the most recently updated ones. `relevance` (opt-in) shows a slice that rotates through every fact from pass to pass, recent lessons, the newest facts and the facts that match the conversation being consolidated, so the model can update an old fact instead of writing a near-copy, and stale ones can still be deleted. A store whose facts fit the table is shown whole either way | `"newest"` |
| `memory.inject_memory` | Inject the stored memory block (preferences, the memory activity index, recent-session snippets) into new-session context, including the re-injection after a compaction. On-demand `memory_recall` and writes are unaffected | `true` |
| `memory.inject_lessons` | Inject the learned-corrections and user-profile blocks into new-session context. Writes are unaffected | `true` |
| `memory.inject_lessons_per_turn` | `off`, `shadow` or `enforce`. `enforce`: on each message, add up to three stored lessons (2,000 characters) that match it and that the session has not been shown yet: the session-start block holds only what fits its budget. On a new session's first message this adds what that block left out; the first message of a resumed session gets none. A lesson matches when it shares at least two distinct words with the message that are each rare among stored lessons: carried by at most 1% of them, and never fewer than one. Request words on the lesson stop list and words of two letters or fewer are ignored. Each lesson is sent at most once until a compaction drops it from context, even when the turn that carried it was cancelled or failed; a gateway restart, or turning this on mid-session, can send one once more; it can also be sent once more after 256 newer lessons in that session or after its record is dropped past 256 sessions. Vector stores only. `shadow` adds nothing and records, in the local injection receipt (`usage/injections/`), the keys, block size and each lesson's tier, source and creation time that `enforce` would add, never lesson text, in a shown-lesson record of its own, so turning `enforce` on later skips nothing the session was not sent; `kirocrew memory shadow report --stage inject_lessons_per_turn` reads it. A stored `true` reads as `enforce` and `false` as `off`. Requires `inject_lessons` | `"off"` |
| `memory.lesson_triggers` | Whether a lesson that carries a trigger (a tool name plus an argument pattern, set with `learn_add`'s `trigger`) is checked at the tool call it is about. `enforce` shows the lesson to the agent at a matching call, once per session. `shadow` shows nothing and records each match for `kirocrew memory shadow report --stage lesson_triggers`. `off` (default) skips the check. A trigger never refuses or allows a call; use a PreToolUse hook (`propose_hook`) to refuse one. A lesson without a trigger is unaffected | `"off"` |
| `memory.inject_activity` | Inject the recent activity block (active projects, daily history (14 full days, then decayed summaries and counts to day 180), task facts and relevant past episodes) into new-session context as a budgeted background block the context budget may drop whole. Off: only preferences and the activity index ship at session start, and older material is read through `memory_recall`. Requires `inject_memory` | `true` |
| `memory.startup_recall_timeout_secs` | How long a new dashboard chat's first message waits for its own embedding, which the dashboard starts ahead of the session-start build, beside session startup when the chat has to start its session. That embedding ranks the task facts, past episodes and lessons the session starts with; past the wait they are ranked by keyword. `0` turns the early embedding and the early memory reads off, and the build embeds the message and reads memory itself, as on other surfaces. Clamped to 0–10 | `1.0` |

Decay, episodic capacity eviction and history age pruning apply to V1 only.
V2 keeps memory until explicit correction, replacement, forgetting or restoration.
Global V1 retains its session-start retrieval; V2 injects essential member and
project guidance and recalls memory fragments on demand. The shared embedding
worker and its thread defaults affect both versions.

A `memory.decay_rates` example: memories tagged with the first tag never age out of
ranking, and memories tagged with the second fall out within about a day. The
tag names are your own.

```json
{"legal_precedents": 0.0, "trading_data": 1.0}
```

#### Named memory stores

Explicit member creation assigns a stable `member_id`, one managed `store_id`,
and one SQLite database at `memory_stores/<store>/memory.db`, where `<store>` is
the store's name, which is also its `store_id`. Display names,
templates, projects and workspaces do not change the memory owner. The database
contains learned facts, corrections, experiences, history, full-text indexes and
vectors. Manual member rules and project guidance remain separate documents.

| Key | Description | Default |
|-----|-------------|---------|
| `memory_stores` | Declares each managed store, its version and stable owner identity | `{"default": {}}` |
| `agents.<crew>.member_id` | Stable member identity, independent of its display label | Allocated on member creation |
| `agents.<crew>.memory_store` | The member's single managed store identity | Allocated on member creation |
| `default_memory_store` | Existing V1 default configuration; never repairs a member identity | `"default"` |

A declared V1 store's directory is never created on first use. Run `kirocrew memory create-store <name>` to create it; an existing directory is left untouched, and the default store, an undeclared name and a V2 member store (created with its member) are refused. `kirocrew doctor` names this command for a declared V1 binding whose only defect is the missing directory.

Global V1 keeps its existing files and behavior. Creating a member does not copy
Global learning into that member. Opening a corrupt or wrong-member V2 database
reports an error and never creates an empty replacement. When only a member's
`memory.db` is missing (deleted, renamed or lost), opening that member's chat
creates a new, empty database for it and puts a note in the dashboard's
notifications saying the memory was not found and naming the newest backup taken
before the repair. Restore a missing or damaged member database from its own daily
backup with `kirocrew memory restore --store <store> --from <backup>`, then restart
Kiro Crew: once the daily backup has saved the empty replacement, a restore without
`--from` picks that empty copy. Backups use SQLite's consistent
backup API and coordinate restore with active connections. Snapshots include
named memory stores as well as Global memory.

Member memory provides separate learning and working context, not adversarial
confidentiality between agents operated by the same user. Bound memory tools use
the execution's selected database. Prompt and built-in path guidance discourage
raw database edits and accidental cross-member file access; arbitrary code can
read other members' files. Ordinary transport authentication, host sandbox,
credential protection and enterprise policy remain in force. No additional
member-memory sandbox is required.

### Browser

Which browser the agent drives, and the live view of it in the chat. Every key is
edited on Settings → Browser and applies without a restart.

| Key | Description | Default |
|-----|-------------|---------|
| `browser.choice` | `auto` picks your Chrome (with your logins, once remote debugging is allowed in it), then Edge on Windows, then Kiro's own Chromium without a window where there is no display or Chrome's policy forbids remote debugging. `user_chrome` and `kiro_chromium` pin one of those; `headless` runs Kiro's Chromium without a window even on a desktop. Any other stored value reads as `auto` with one warning | `"auto"` |
| `browser.isolation` | `shared` lets every chat use the browser's own sign-ins. `per_session` gives each chat its own in-memory cookies and site storage, empty at the start (on Kiro's own Chromium, filled from `browser.credentials`) and thrown away when the chat ends, so two chats can be signed in to different accounts of one site at once. Read at each browser step; any other value reads as `shared` with one warning | `"shared"` |
| `browser.report_changes` | After a click, a typed entry or a choice in a list, the browser's answer also says what the page did (`changes`): a new address or title, a dialog that opened or closed, new alert or status text, the names of fields that failed validation, and the controls that appeared or went away, so the agent needs fewer page reads between steps. Each step waits a fraction of a second longer; frames are not compared. Off by default | `false` |
| `browser.task_judge` | When the browser's fast loop (`reflex`) ends, the decision model also judges it: the result carries `judge` (`verdict` success, failure, bot_block or unsure, a `failure_reason` word, and the notes kept). Up to five short notes per site about steps that failed or did nothing are kept on this computer, and the next fast loop or page open on that site gets them (`site_notes`). Notes never hold the goal, typed values, links, e-mail addresses or long numbers. Works only while the decision model may help the browser (Feature previews > Decisions, Browser steps). Off by default | `false` |
| `browser.local_network_access` | Kiro's Chromium lets every page send requests to private-network addresses this machine reaches (10.x, 172.16/12, 192.168.x), which some internal sites need to load. Loopback (127.0.0.1, localhost) and the cloud metadata services (such as 169.254.169.254) stay blocked either way. Your own Chrome or Edge is not changed. Applies at the next browser start. Switch: Settings > Security > Browser | `true` |
| `browser.live.enabled` | Show a live card of the page in the chat turn while the agent browses; click it to take over. Off hides the card, the agent still browses | `true` |
| `browser.live.quality` | `auto` adapts frame rate and picture quality to your link (frame rate first, picture only when the lowest frame rate does not fit; a still page gets one sharp frame); `high`, `medium` or `low` pins the picture and leaves only the frame rate adaptive | `"auto"` |
| `browser.live.max_fps` | Frame-rate ceiling of the live view: `15`, `30` or `60`. No frames are sent while the card is off screen | `60` |
| `browser.live.mask_passwords` | Cover password boxes in the live picture. Passwords are only ever typed by you during a takeover and never pass through the agent | `true` |
| `browser.recording.enabled` | Keep a replay of each turn the agent browses: masked pictures of the page (at most 5 a second, only when it changes) and the clicks, typing and scrolls. Password fields are covered before a picture is kept and typed secrets are kept as a length only. Kept on this machine only, removed with the chat | `true` |
| `browser.recording.max_session_mb` | The most replay one chat keeps, in MB; past it the chat's oldest turns are removed first | `200` |
| `browser.recording.max_total_mb` | The most replay all chats keep together, in MB; past it the oldest turns are removed first, whichever chat they belong to | `1024` |
| `browser.run.max_ops` | The most browser steps one chat runs; past it the next step is not run and the agent is told why. Taking over the browser or starting a new chat counts from zero. `0` sets no limit | `0` |
| `browser.run.max_repeats` | The most times in a row one browser step runs with the same details (the same click on the same element, the same scroll); past it the next one is not run and the agent is told to try something else. Any different step starts the count again. `0` sets no limit | `0` |
| `browser.run.max_minutes` | The most minutes one chat's browser run lasts, counted from its first step; past it the next step is not run and the agent is told why. Time between turns counts, as the step count does. Taking over the browser or starting a new chat starts the clock again. `0` sets no limit | `0` |
| `browser.windows.max_open` | Each chat browses in a browser window of its own, and chats in different windows browse at the same time; the steps of one chat still run one at a time, in order. This is how many chat windows (a sub-agent's and a cron job's included) may be open at once, `1` to `16`. A chat that needs one more takes the place of a window that nobody needs: the longest unused one that nothing was typed or chosen in, or else one whose page shows nothing unsent. One that is in use, plays something or was taken over by you is never closed for it, nor is one on your own screen that had a step in the last 15 minutes or shows something unsent. With none to close, the chat waits up to about two minutes, then is told the browser is busy. On a measured Linux run 12 windows with an ordinary page each took 2.2 GB, the browser included, and 4 took 1.1 GB. While your computer is short of memory and this is left at its default, a window past the fourth opens only in the place of one that nobody needs | `12` |
| `browser.windows.idle_minutes` | Unset, a chat's browser window stays open until the chat ends, and closes earlier only when another chat needs its place or the computer is short of memory. With a number, it also closes after that many minutes without a browser step (media still playing in it counts as a step), whatever it holds; the chat's next step opens a new one. A subagent's or a scheduled job's window also closes once that run has ended, at the next browser step of any chat. With `browser.isolation` `shared` the sign-ins stay; with `per_session` that chat's own cookies go with the window. `1` to `1440` | unset |
| `browser.credentials.enabled` | Start Kiro's own Chromium signed in to the sites your edition's sign-in provider serves. Unset follows the edition's default; with no provider it does nothing. Your own Chrome is never changed | unset |
| `browser.credentials.domains` | The sites the sign-in cookies the provider sets when the browser starts may be set for (`example.com` covers its subdomains); only a site both listed here and served by the provider gets them. With a provider that can start a sign-in at a site's own address, it does not limit the sign-in for one site: a site a page in the agent's browser moves to or calls can still be signed in for itself, and the list only decides whether that site's own sign-in redirect is used. With any other provider a site off the list is not signed in. Empty follows the provider's default | `[]` |
| `dashboard.browser_local_origins` | The local origins the side panel's Preview tab may open, each `host:port` with host `localhost`, `127.0.0.1` or `[::1]` (`localhost:5173` for a Vite dev server). The tab is for previewing your own dev server; the agent never drives it, and an outside URL is answered with "Open this in your Chrome, or ask Kiro". Listing an origin also opens it to the agent's browser (which may be your own Chrome) in every chat; without it, the agent opens a local address only in a chat where you named it yourself, such as "open localhost:5173". For the agent's browser only, an entry may also be a dev host name that answers loopback, such as `myapp.test:80`, `app.lvh.me:3000` or `kubernetes.docker.internal:6443` (exact name and port, no wildcards). It may also be a private-network IPv4 address in one of the RFC 1918 blocks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) with its port, such as `10.0.0.1:80` for a home router's admin page; link-local (`169.254.x.x`, the cloud metadata service), CGNAT, public addresses and alternate IPv4 spellings are still refused, and the Preview tab never frames such an entry. Empty keeps every address you did not name refused. Entries in any other shape are dropped | `[]` |

### Files

| Key | Description | Default |
|-----|-------------|---------|
| `files.diff_cache_max_bytes` | The most disk space, in bytes, the file viewer's diff cache (`~/.kiro/crew/file-diff-cache`) may use. When a new diff takes it past this size, the diffs you looked at longest ago are deleted first. Loads clamped to 64 MiB to 1 TiB. Read when each diff is stored, so a change needs no restart | `4294967296` |
| `files.snapshot_store_max_bytes` | Disk space, in bytes, for the whole before and after copies of large files a chat turn changed, kept under `~/.kiro/crew/file-snapshots/` so the Files tab can show the complete diff of a change too large for the chat record. Past it the least recently viewed copies are removed, and that change's diff says its snapshot expired. `0` keeps no copies | `2147483648` |

### Pods

| Key | Description | Default |
|-----|-------------|---------|
| `pods.sign_in` | How a pod that `kirocrew pod up` starts signs in to Kiro. `host` changes nothing: the pod signs in as it did before. `api_key` starts each new pod signed in with the Kiro API key saved for pods (`POD_KIRO_API_KEY` in the data home's `.env`), with no setup in the pod. `host_login` lets each new pod borrow this computer's Kiro Crew sign-in (`kirocrew kas login`; access tokens only), once the machine owner chose it from their own dashboard. Only the machine owner saves that key, through `POST /api/pods/sign-in`; it is never stored in `config.json` and no route returns it. With no key saved a pod signs in as with `host`. `kirocrew pod up --sign-in host\|api-key\|host-login\|none` overrides it for one pod. Read when a pod boots, so `pod restart` applies a change on Linux and macOS; on Windows, where `pod restart` is not available, a change reaches the next pod `pod up` starts | `"host"` |
| `pods.host_login_allowed` | `true` once the machine owner chose `host_login` for pods through `POST /api/pods/sign-in` from their own dashboard: a pod in `host_login` mode then borrows this computer's sign-in without the `pod_host_sign_in` Feature Preview, and an app may switch pods to `host_login`. Only the owner turns it off (`host_login_allowed: false`). Ignored in an LTS build. Read when a pod boots and on each lend | `false` |

### App hosts

Limits on the remote hosts an app launches through its hosts grant (`permissions.hosts`;
an app's agent tools use it). An agent cannot change these: `config.json` is read-only
inside its sandbox.

| Key | Description | Default |
|-----|-------------|---------|
| `app_hosts.max_live_per_app` | The most hosts one app may have launched and not removed at once. `0` stops apps from launching hosts. Loads clamped to 0 to 20. Read at each launch | `2` |
| `app_hosts.max_attached_per_app` | The most machines you already have, reached over SSH, that you may attach for one app. They cost nothing here and have no lifetime, so they do not count against `max_live_per_app`. `0` stops attaching. Loads clamped to 0 to 20. Read at each attach | `3` |
| `app_hosts.lifetime_hours` | How long a host an app launched stands before Kiro Crew removes it (the gateway checks every 5 minutes). An app may ask for less, never more. Loads clamped to 1 to 72. A host keeps the lifetime it was launched with | `4` |
| `app_hosts.sizes` | The size keys an app may launch a host with, one list for every lane. The EC2 tiers are `light`, `balanced`, `power` and their `-x86` forms; another lane an edition offers has its own size keys, which that lane documents. To let apps use another lane, add its keys to the list, for example `kirocrew config set app_hosts.sizes '["light", "light-x86", "<that lane's key>"]'`. A lane that lists its own sizes is offered only the keys of this list it knows, and a launch with a key it does not know is refused `size_not_on_lane` before anything is created. Empty stops apps from launching hosts | `["light", "light-x86"]` |

### Skills

| Key | Description | Default |
|-----|-------------|---------|
| `skills.max_triggered` | Maximum skills loaded per message (>=0) | `0` |
| `skills.lazy_load` | Inject a usage-ranked top-K of on-demand skills at session start, plus one line naming the families it leaves out, and leave the tail discoverable via search, so a large skills set cannot crowd out memory and lessons. Set false for the shorter entry that names eight skills. In both, the user's own skills take up to six of the first eight places and the highest-ranked remaining skills of either kind take the rest, so a new install names the skills its user wrote while a shipped skill with real usage keeps its name | `true` |
| `skills.index_budget_chars` | Characters the startup skill index may use to name on-demand skills. `0` keeps the built-in 24,750. Clamped to 5% of the model window in characters (200,000 on a 1M window, 40,000 on 200K), never below 24,750. The security policy's `skill_budgets.index_budget_chars` wins over it | `0` |
| `skills.project_always_budget_chars` | Characters a trusted project's `always: true` skill bodies share at session start. `0` keeps the built-in 24,750. Each body is still read up to 24,750 bytes, so a larger one is left out at any value. Clamped like `skills.index_budget_chars`; the security policy's `skill_budgets.project_always_budget_chars` wins over it | `0` |
| `skills.max_auto_skills` | Hard cap (backstop) on the number of live auto-generated skills. When exceeded, the least-valuable (by recency + frequency) are archived — never hard-deleted — down to the cap (≥1). | `100` |
| `skills.stale_after_days` | An auto-skill with no recorded use for this many days is marked stale (≥1). Never-used skills younger than this window are exempt (grace floor). | `30` |
| `skills.archive_after_days` | An auto-skill inactive for this many days is archived (recoverable, never deleted). Must be ≥ stale_after_days. | `90` |
| `skills.pending_ttl_days` | Unapproved skill candidates older than this are auto-cleaned from the pending queue (≥1). While a config load is marked unread (a `config.json` or `config.local.json` that does not read or parse), no candidate is removed by age | `30` |
| `skills.generate_scripts` | When true, deterministic procedures may generate a validated Python helper script alongside the SKILL.md. Script-bearing skills always require approval. | `true` |

### Hooks

The `hooks` section holds script-hook definitions; the keys below are declared on
the config schema (like `hooks.confirm_tools`), so they are recognized config
settings with defaults and help, editable in `config.json`:

- **`hooks.batch_write_guard`** (boolean, default `true`; set the JSON boolean
  `false` to turn it off; a quoted `"false"` is dropped with a warning and
  leaves it on). When on, refuse a
  write-class tool call issued in the same parallel tool batch as a read-class
  call (or a call that creates an item, PR or commit) when the write
  quotes a value the session had not seen yet: a sha, an item, session or
  artifact id, or a PR or run number. The model cannot have that value from a
  call that has not returned, so the write is rejected with a note to resend it
  once the calls return. A write that quotes only values seen before runs. In a
  file write, `#` and digits (a colour such as `#333`) is not read as a PR
  number. On Claude Code, calls of a Workflow or background helper agent are not
  part of the lead's batch, and a refused call's reason reaches the model through
  the refusal recovery, since that backend cannot steer it into the turn. A
  discipline guard, not a security control: the security floor runs
  first and is unchanged. On the KAS backend it also covers Kiro Crew's own write
  tools (ledger, report and send) that an agent's `allowedTools` auto-approves:
  they come back as approval requests Kiro Crew answers itself, so a write sent
  alone still runs with no prompt. It applies from the next session. Turning it
  off mid-session leaves those approval requests in place, and Kiro Crew still
  answers them, so nothing new prompts. Such a write now passes the gate's
  governance checks, so under a configured governance profile or a matching
  `confirm_tools` pattern it prompts where it used to run silently. A native KAS
  sub-agent, or a child session with its own session id, has no Kiro Crew
  answer for these requests, so with the guard on its spec-approved writes ask a
  person (or are refused when nobody is there).
- **`hooks.batch_write_guard_commands`** (list, default empty). Extra
  write-command prefixes (for example `myctl apply`) the batch write guard treats
  as write-class, for tools only a local install knows. Matched on the command's
  program and subcommand words, never on argument text. No effect unless `hooks.batch_write_guard` is on.
- **`hooks.return_answer`** (boolean, default `false`). When `true`, a
  `POST /api/hooks/agent` call that sends `wait` (seconds, capped at 300) is held
  until its run ends or the wait runs out; a run that finished its turn answers
  with its outcome and the redacted text delivery sends, and a `timeout` or
  `error` run with its outcome alone. While it is off, `wait` is ignored with a
  `warning` and the call returns the usual accept receipt. The Settings page
  shows it read-only, because it sends agent output to an outside caller. See
  [Inbound Webhooks](inbound-webhooks.md#waiting-for-the-answer).
- **`hooks.fail_closed_unattended`** (boolean, default `false`). When `true`, a
  workflow step, and a sub-agent's report delivered to a parent that no open
  dashboard tab shows (a channel, session or cron parent), are judged as unattended
  turns, the way cron and heartbeat turns always are: if the governance check itself
  fails (a profile that cannot be evaluated), the tool call is refused instead of
  allowed, and its security event says it failed closed. A call governance can judge
  gets the same answer either way. A message you send in a chat, and a report an
  open tab shows as a turn of that chat, are judged as before. Set it with
  `kirocrew config set hooks.fail_closed_unattended true`; it is read on each turn,
  so the change applies to the next turn with no restart. The Settings page shows it
  read-only.

### MCP Gateway

| Key | Description | Default |
|-----|-------------|---------|
| `mcp_gateway.enabled` | Share one MCP backend process between sessions with identical server configuration. On by default; each shared backend runs in the global sandbox on Linux and macOS. When false each session owns its backend. A stored `false` is kept | `true` |
| `mcp_gateway.keep_alive_servers` | Server names whose shared backend is kept for the whole gateway run instead of being drained after `mcp_gateway.idle_timeout_secs`. Applies only to a server that is stubbed and shared. An enabled app's server is kept without being named here, since every chat mounts it. After an upgrade only the build a chat reached last is kept, and the server's older builds drain after the idle timeout. A change restarts the shared MCP servers alone: each chat's agent restarts, a busy one when its reply ends, and keeps its conversation | `[]` |
| `mcp_gateway.stub_overrides` | Per-server deviations from stub_servers: a name mapped to true is stubbed even when the roster omits it, false leaves it direct even when the roster carries it. Holds what you CHANGED, not the result, so a name you never touched keeps following the roster — which is what lets an edition that ships its own stub_servers grow that list without overwriting your choices, and lets you turn one server off without pinning yourself to today's roster. Written by MCP Management when a toggle disagrees with the roster, and dropped again when you toggle it back to agree. Empty by default. | `{}` |
| `mcp_gateway.cwd_use` | Per server, whether it reads the folder it starts in: uses_cwd (it does, so each chat launches its own) or not_used (it can start in one folder for all chats). A routed server runs in one fixed folder outside the project, shared by every chat, so MCP Management routes a server only after it is answered not_used, and a server answered uses_cwd is never routed. Kiro Crew's own servers, and those the edition lists, are not asked: they never read the folder. A server seen asking a chat for its roots keeps one copy per chat and is not asked, unless it is answered not_used, uses a secret:// reference, or the edition lists it; then the usual rules apply. A server missing here is unanswered. Written by MCP Management. | `{}` |
| `mcp_gateway.prewarm_count` | Number of MCP backends, by hottest observed pool key (agent x server), to spawn at gateway startup, before the first session connects. Removes the cold-start latency on the first new-chat after a gateway restart or after all backends have idled out — the steady state already reuses warm backends within the idle timeout. The hot set is learned from prior registers and persisted beside the socket. A pool key has no channel dimension, so a prewarmed backend is reused by every later matching new-chat on any channel. 0 (default) disables prewarming — no hot-key file is read or written. | `0` |
| `mcp_gateway.spawn_concurrency_min` | Lowest value the adaptive controller may cut spawn concurrency to under host pressure. At least 1: something always makes progress. | `1` |
| `mcp_gateway.spawn_queue_wait_secs` | Longest a session's stub is held in the broker's spawn queue before it is refused for capacity. The default matches the stub's own reconnect budget (a constant, mcp_gateway/stub.py _RECONNECT_TOTAL_BUDGET_SECS): for that long kiro-cli's transport stays open and the server's tools stay listed. This is a ceiling on the wait, never the wait itself -- the daemon waits the smaller of this and the budget the stub asked for, less a margin, so the refusal always reaches a stub that is still listening. Raising this above 600 therefore buys a queued stub no extra wait, because what the stub asked for caps it first; raise that constant to wait longer. A spent wait is reported to the session as a typed error naming the class and a retry hint, never as a crashed server. | `600` |
| `mcp_gateway.host_budget_max_procs` | Ceiling on MCP backend processes the broker is answerable for on this host -- pooled, private and the per-session exec a stub runs when the broker cannot serve it, charged identically. 0 (default) derives it from this machine's memory (total RAM, or a container's memory limit when lower) at about 150 MB per backend, never below max_backends. | `0` |
| `mcp_gateway.host_budget_max_rss_mb` | Ceiling on the summed per-backend memory estimate the broker admits. 0 (default) leaves memory to the process ceiling above. | `0` |
| `mcp_gateway.host_budget_max_fds` | Ceiling on the file descriptors the broker itself holds for backends (three pipes each). 0 (default) derives it from the broker's own open-file limit, leaving room for stub connections. | `0` |
| `mcp_gateway.poolable_servers` | DEPRECATED alias for stub_servers. Read only when stub_servers is absent AND mcp_gateway.enabled is true, so a config written before the stub became the per-server decision keeps working: a server that was pooled already had a stub, so migrating it to the stub set preserves its behaviour. There is no per-server sharing switch any more — sharing is global over the stub set. | `[]` |
| `mcp_gateway.resource_subscriptions.enabled` | Let a session keep an MCP resource subscription (the `resource_subscribe` tool) after its kiro-cli exits; Kiro Crew then holds one gateway connection per session and server for it. Off, every subscribe is refused and the holders stop; stored subscriptions are kept and resumed when it is turned on again. A wake for a session that is running a turn waits behind that turn, unless the subscription passed `steer: true`: then Kiro Crew tries to hand the wake to the running turn, and when that turn cannot take it (for one, its prompt is still being built) or ends without taking it, the wake is queued as before. A resubscribe that omits `steer` keeps the saved choice. While `resource_subscriptions.event_service` holds the wakes, `steer: true` is refused `steer_unsupported`. Turning it on or off takes effect while Kiro Crew runs: on the MCP gateway's broker once it is up, and with no broker for remote subscriptions when `remote_enabled` is on. Switched from Settings > Developer > Feature previews > Chats that act on their own > Tell a chat when a file or page it follows changes | `false` |
| `mcp_gateway.resource_subscriptions.event_service` | Send resource wakes through the Event service into the chat's own durable inbox instead of straight into the chat, so a wake that is owed or waiting survives a gateway restart. Needs `resource_subscriptions.enabled` on and an inbox named in `channel_servers.wakes` (the local default does not count). A wake keeps today's rights. A change restarts resource subscriptions alone: each subscription reconnects and picks up where it was saved, and no chat is interrupted. Switched from Settings > Developer > Feature previews > Chats that act on their own > File and page updates wait safely for a busy chat, which keeps its saved value but has no effect while the switch above it is off | `false` |
| `mcp_gateway.resource_subscriptions.max_pinned_backends` | How many shared MCP backends resource subscriptions may keep resident at once. A held backend is never evicted, so the cap stops holders from filling `max_backends`. It counts backends, not sessions: sessions that share one pooled backend use one pin together, while a backend that is not shared counts once per session and server. A subscribe that would pin one more is refused with a reason. | `16` |
| `mcp_gateway.resource_subscriptions.wake_window_secs` | Seconds a subscription's updates are folded into one wake. `0` removes the delay; text past the per-wake size limit is still folded, with a dropped-text notice. At most `86400` (one day); a larger value is ignored. A negative value is ignored and the default is used. A running service takes a new value at once; a window already open keeps its length. | `60` |
| `mcp_gateway.resource_subscriptions.wakes_per_day` | How many wakes one subscription may deliver per UTC day before it pauses until the next day. `0` means no daily limit. A running service takes a new value at once. | `48` |
| `mcp_gateway.resource_subscriptions.remote_enabled` | Also let a session subscribe on a remote (`url`) MCP server, not only on servers the gateway runs. Kiro Crew holds one connection per server and sign-in, and presents a bearer from this build's sign-in provider for that url, or one the server entry's own `headersHelper` prints (POSIX hosts only, never Windows), renewed when it expires; it never uses the chats' own sign-in. Only a Streamable HTTP server (https, or http to loopback) whose entry sets no static `headers` can be subscribed; any other is refused `transport_unsupported`, and such a server with neither bearer is refused `not_signed_in`. On a remote server that declares the `io.modelcontextprotocol/events` extension, a session can also subscribe an event key: `mcp-event:`, the event name, `?` and the JSON arguments object, the name and the JSON each percent-encoded on its own (so a `%2F` inside an argument is written `%252F`), for an event type its `events/list` offers with push delivery. Its events wake the session as resource updates do, folded by `wake_window_secs` and counted by `wakes_per_day`; after a restart the key replays from its saved cursor when the server can, and otherwise the wake says the resource may have changed. Needs `resource_subscriptions.enabled` on; no stdio MCP server has to be routed through the gateway. A change restarts resource subscriptions alone: each subscription reconnects and picks up where it was saved, and no chat is interrupted. A subscribe made after turning it off is refused at once. | `false` |
| `mcp_gateway.event_subscriptions.enabled` | Let an agent subscribe its chat to the events (SEP-3415) of a local MCP server the gateway fronts: the `subscribe` tool, `list(kind=sources)`, `list(kind=event)` and `cancel`. Each event wakes the chat once, at most 48 times a day per subscription, as an untrusted turn, also after a restart; while Trust or YOLO is on in that chat and a workflow can run there, the wake waits until one of the two is off. Kiro Crew holds one gateway connection per session and server. With `mcp_gateway.resource_subscriptions.enabled` and `remote_enabled` also on, the same calls take a remote (`url`) server of the chat: Kiro Crew holds its stream on the remote server's own connection, or, for an event the server offers by poll only (or names no delivery for), polls it there every 10 s to 5 min as the server asks; the arguments are checked against the event's `inputSchema` before any stream or poll, and each event wakes the chat once with its data. Its text is kept in Kiro Crew's own hidden store until the chat takes it, never in the inbox file; a streamed row whose chat has not taken 50 of its events drops the next one, says so, and its next wake says events were skipped, while a polled row stops asking until the chat takes some, and when one answer brings more new events than it has room for, it keeps what fits, drops the rest, says how many, and its next wake says events were skipped, as it also does if the server dropped events meanwhile. A streamed row whose server now offers its event by poll only goes on by poll from where it was, at its next start. A Bot subscribes to a remote server's events the same way from its own thread (`to="bot"`): the row reads with the sign-in the Bot's own thread is given for that url, and each event's data reaches the Bot's thread once, in an untrusted turn (events that waited together share one), its text held the same way until that turn takes it. Turning `remote_enabled` on reaches these calls the next time MCP event subscriptions start. Needs an inbox named in `channel_servers.wakes` (the local default does not count). Turning it on or off takes effect while Kiro Crew runs, once the MCP gateway's broker is up. Switched from Settings > Developer > Feature previews > Chats that act on their own > Let tools on this computer message a chat on their own (not the "MCP events" preview, `dashboard.feature_previews.mcp_events`) | `false` |
| `mcp_gateway.event_subscriptions.bot_bindings` | When on, a subscription a Bot owns (`to: "bot"` from the Bot's own thread) is made only in its owner's own turn, and that subscribe call is the owner's approval of the server as the Bot's event source. The subscription keeps a pin of the server's command and env, as fingerprints (never an env value), and of its event type's `events/list` schema. Before every poll the pin is checked; a changed command, env or schema pauses the subscription with the part that differs, and nothing from it wakes the Bot. A later subscribe of it is refused while the source differs. To go on, from any of the Bot's chats, the owner cancels it and subscribes again; once the source is put back, the owner's next subscribe of it from the chat that made it also resumes it. The approval gives the Bot no tool of the server: what the Bot's own chat may call there is still its agent's configuration (`disabledTools`). It protects only subscriptions made or renewed while it is on. A server whose env holds a secret, or that runs in a backend of its own, or that the gateway does not run for the Bot's chat, is refused for now, because nothing shows which env the running server loaded; a subscription already made waits, with that reason. A pin covers only servers this Kiro Crew runs on its own machine: while it is on, a Bot's subscribe to a remote (url) server is refused (`source_unproven`), and a Bot's remote subscription made while it was off wakes nobody and says why; trying again or restarting does not help, and it works again with the switch off. Pinning a remote server is not done yet. Off (the default), a Bot's subscriptions behave as before, including ones made while it was on. Owner only on a Shared Crew. Read at each use, so no restart. It has no Settings row yet: set it in `config.json`. | `false` |
| `mcp.extra_path_dirs` | Additional directories to search for MCP server binaries, ahead of the built-in locations. Add one when a package manager installs its MCP launchers somewhere Kiro Crew does not know about: a server declared by bare name that resolves nowhere never starts, and the session just comes up short of tools. Each entry must be a single absolute directory (``~`` is expanded); anything else is ignored with a warning. These directories are prepended to the search path used by the MCP probe, the agent-config command resolver, and the broker's rewriter alike, so a binary found here is found everywhere. They also join the PATH of the broker daemon and every pooled MCP backend it spawns, so a wrapper script found here can exec a bare tool name; the daemon reads this when it starts, so a change restarts the shared MCP servers. They do NOT join the search for the agent runtime itself, which must not be shadowable by a configured directory. | `[]` |
#### A server that signs in again and again

Some MCP servers keep their OAuth sign-in only in the memory of their own
process. Each Kiro Crew chat, worker or helper process normally starts its own
copy of every server, so each new copy opens a browser sign-in. To make such a
server sign in once per gateway run:

1. In **MCP Management**, turn on the server's stub (`mcp_gateway.stub_servers`).
2. Turn on backend sharing: `kirocrew config set mcp_gateway.enabled true`.
3. Keep its backend for the run:
   `kirocrew config set mcp_gateway.keep_alive_servers '["<server-name>"]'`.
4. If the server's `env` holds a value that looks like a credential (for example
   an `OAUTH_*` or `*_TOKEN` name), list those names in
   `mcp_gateway.pool_identity_env`; otherwise the server runs unshared.

Steps 3 and 4 each restart the shared MCP servers alone: each chat's agent
restarts, a busy one when its reply ends, and keeps its conversation.

Every chat, worker and helper whose entry for that server has the same command,
env and working directory then reaches one backend, which signs in once. It still
restarts when the gateway restarts, when a credential file the gateway watches
changes, or when `mcp_gateway.max_backends` is full and it is the least
recently used idle backend. After the server's binary changes, new chats start
the new build, which signs in again. Once a chat has reached the new build, the
backend of the older build stops after `mcp_gateway.idle_timeout_secs` with no
chat attached. The gateway keeps the
build a chat reached last: if a chat returns to the older build while no chat holds
the new one, the new build stops instead and signs in again at the next chat.

A script cron is not covered: each of its runs still starts its own copy of the
server (see [Script and command crons](cron-and-scheduling.md#script-and-command-crons)).

On the `kas` backend, a background helper whose agent mounts no tool
(`kirocrew-lite`) no longer starts the servers in `~/.kiro/settings/mcp.json`.

### Session summaries

| Key | Description | Default |
|-----|-------------|---------|
| `session_summary.enabled` | Generate intent-level summaries for the chat side panel after turns. A chat you return to after 30 minutes away, or with a summary written since you left it, also shows its newest goal as one "Where you left off" row at the end of the transcript, read from the stored summary with no extra model call; Dismiss hides it in that chat until a newer summary. This consumes model tokens; unchanged sessions are served from cache | `false` |
| `session_summary.min_user_turns` | Skip summarization until the session has at least this many user messages (>=1). A one-exchange session has no intent structure worth extracting, and the session title already covers it. | `2` |
| `session_summary.regenerate_after_turns` | How many completed turns must pass before the summary is rebuilt (>=1). 1 keeps the panel current at the cost of one pass per turn; raise it to trade freshness for tokens. A cached summary whose session has not changed is never rebuilt regardless of this value. | `1` |
| `session_summary.max_intents` | Safety ceiling on intents stored per session (>=1). Trimming runs before the summary is saved, so whatever exceeds this is dropped from the record rather than hidden -- the panel itself withholds nothing, rendering every intent it receives and collapsing all but the most recently touched one. The ceiling therefore sits high enough that reaching it is unusual rather than routine. | `50` |
| `session_summary.max_constraints` | Safety ceiling on session-level operational notes -- the recurring facts about how this project is run (>=0). Whatever exceeds this is dropped from the record rather than hidden: how many are worth writing at all is governed by the generation prompt, and the panel bounds the expanded list's height rather than its length. Durable cross-session preferences belong in lessons rather than here. | `50` |
| `session_summary.assistant_excerpt_chars` | Characters kept from each end of an assistant message when building the summarization input (>=80). Each user message is capped at its first 4,000 characters, and kept whole up to that cap unless the whole input exceeds the fixed 40,000-character summary input limit -- user messages carry intent and are small -- while assistant output is excerpted because it holds the progress detail but dominates the transcript. Past that limit, middle turns are dropped and any turn is cut to about 5,000 characters per end, so larger values stop helping. | `400` |

### Knowledge Library

| Key | Description | Default |
|-----|-------------|---------|
| `knowledge.auto_ingest_artifacts` | Auto-ingest content-bearing local artifacts into the Knowledge Library as a searchable "Artifacts" source, kept in sync and removed when the artifact is deleted (see [Knowledge Library](knowledge-library-how-it-works.md)). Opt-in: enabling it backfills the artifacts you already have | `false` |
| `knowledge.auto_ingest_artifact_kinds` | Artifact kinds eligible for auto-ingest. `widget` is excluded as UI rather than a document; `svg` is excluded because the file reader has no support for it | `["markdown", "text", "html", "json"]` |
| `knowledge.max_ingest_file_mb` | Per-file Knowledge Library ingestion size cap; oversized files are skipped. `0` disables the cap | `100.0` |
| `knowledge.auto_add_documents` | Let the agent add documents it reads while working to the Global library (one aggregate "Auto-added" source). The agent fetches the content with its own tools under your approval; Kiro Crew fetches nothing, so `doc_ingest_hosts` does not apply. This does not cover a bot's own library, which other bots' searches leave out: a bot can add documents there even when this is off. Renamed from `auto_ingest_doc_links`, which is still accepted on read | `false` |
| `knowledge.doc_ingest_hosts` | Exact hostnames whose pages Kiro Crew itself may fetch for a Web Page source (Knowledge → Add Source). `https://` only, default port only, no subdomain matching; the host must also resolve to public addresses, and a redirect to another host is refused. Empty fetches nothing, and a source naming an unlisted host is refused when added and when synced | `[]` |
| `knowledge.folder_ingest_chunk_budget` | Chunks a folder you add by hand may ingest per watcher sweep, including the first scan started by confirming the source. Nothing is skipped — newest files land first and the rest continue on later sweeps — so this paces spend rather than limiting what is ingested. 0 removes the bound; a per-source `chunk_budget` property overrides it for one folder | `300` |
| `knowledge.dedup_every_n_sweeps` | Run a full duplicate-collapsing pass every Nth watcher sweep (the per-write gate only catches byte-identical documents). 0 disables | `12` |
| `knowledge.extraction_backend` | The agent harness Knowledge Library extraction runs on, in `agent.acp_backend`'s spelling (Kiro CLI is `kiro`). Empty (Default) follows `agent.acp_backend`; a stored `kiro` reads as KAS here too. A pick moves extraction only: chats, background turns and Research Lab keep `agent.acp_backend`. A harness that cannot run a tool-less worker refuses the ingest (`knowledge_harness_unavailable`): there is no Kiro CLI harness to fall back to, and nothing runs on another harness in its place. With a pick, an empty `knowledge.extraction_model` runs the picked harness's own default model. The Knowledge page's Settings tab lists the harnesses it can use now and names the one Default runs. A change applies at the next idle boundary | `""` |
| `knowledge.extraction_pool_size` | Concurrent LLM workers for document extraction, clamped 1–10. A change applies at the next idle boundary: the pool keeps its width until it scales to zero after five idle minutes, so a running ingest is never resized | `3` |
| `knowledge.extraction_effort` | Reasoning effort for the document-extraction LLM pool: `""`, `low`, `medium`, `high`, `xhigh` or `max`. Empty runs the default, `high`. Only applies on reasoning-capable models. A change applies at the pool's next idle boundary | `""` |
| `knowledge.embed_rate_limit` | Maximum embedding generations per minute across all sources. `0` removes the bound | `120` |
| `knowledge.sweep_chunk_budget` | Maximum chunks ingested across all sources in one watcher sweep. `0` removes the bound | `500` |
| `knowledge.import_chunk_budget` | Maximum chunks ingested through the explicit one-shot import paths (single-file add, agent add, direct text ingest, remote sync) within a rolling ~60s window -- the cross-file cost ceiling those paths otherwise lack. When exhausted the next import is refused with a reason rather than silently truncated; a single file stays bounded by the 50-chunk per-file cap independently. `0` (the default) removes the bound; opt in by setting it (e.g. `500`). Limitation if enabled: reservation is worst-case (each in-flight import books the 50-chunk per-file maximum up front and reconciles to the real count only on completion), so concurrent imports throttle below the nominal number until that accounting is refined. | `0` |

### Work ledger

| Key | Description | Default |
|-----|-------------|---------|
| `work_ledger.max_depth` | How many levels of the work ledger may conduct. Depth 0 is the root conductor, so `2` lets it dispatch one level of conductors whose own items are workers, and `3` lets those conductors dispatch conductors of their own. Accepted range 2-10; a value outside it is refused at load with a warning and the default applies, it is never clamped. Each extra level multiplies sessions (three levels of three items is 27), so raise it only where concurrency is already capped per level. Lowering it leaves open ledgers alone, but new ledgers and new items at the levels it removes are refused. | `2` |
| `work_ledger.remote_dispatch` | Preview. Lets a conductor on another machine place work items on this crew. When `true`, `GET /api/chat/headroom` answers this machine's free memory, CPU load and free scratch disk to the owner, every owner session-create reply carries that `headroom` snapshot, and an owner create that carries a `work_item` is refused `crew_busy` (naming `memory`, `cpu` or `disk`) when one is short. On Windows the CPU-load reading is always missing (`load_per_cpu` is `null`: it is the Unix load average, which Windows does not have) and a missing reading never refuses, so there `cpu` is named only when the running agents already fill the execution cap, and a hub never skips a Windows crew for CPU load. On the hub side, `true` also makes `session_create`, `session_send`, `session_read_message`, `session_stop` and `session_close` offer `crew=`, admitted only from a turn the owner sent in their own conductor mode chat (`conductor_mode_only` or `crew_owner_unverifiable` otherwise). When `false`, the route answers 404, no create is checked, the five tools do not offer `crew`, and a call carrying it is refused `remote_dispatch_disabled`. Read on every request, so no restart is needed. Switched from Settings > Developer > Feature previews > Remote dispatch | `false` |
| `work_ledger.remote_dispatch_memory_gb` | Free memory one dispatched worker needs; a work-item create is refused `crew_busy` on memory when less is free. The default covers the largest measured worker session process tree (see the session-control spec). `kirocrew config set` and Settings refuse 0 or less and write nothing; a value in `config.json` that is not a positive number uses the default | `5.0` |
| `work_ledger.remote_dispatch_disk_gb` | Free disk under the scratch root one dispatched worker needs; a work-item create is refused `crew_busy` on disk when less is free. The default is about twice one measured self-contained clone with its dependencies. `kirocrew config set` and Settings refuse 0 or less and write nothing; a value in `config.json` that is not a positive number uses the default | `5.0` |
| `work_ledger.remote_dispatch_retire_minutes` | Minutes a crew a work item is bound to may stay unreachable before the conductor's next ledger read retires that binding and leaves the item unbound for redispatch on another crew. `kirocrew config set` and Settings refuse 0 or less and write nothing; a value in `config.json` that is not a positive number uses the default | `30.0` |
| `work_ledger.remote_dispatch_tags` | Words this crew advertises in its headroom, such as `["gpu", "docker"]`. A hub places a work item whose `requires.tags` names a word this list lacks on another crew, or refuses it `crew_requirements_unmet`. Each tag is 1-32 characters of `a-z`, `0-9`, `_` or `-`, starting with a letter or digit, with at least one letter; at most 16; anything else is dropped. Do not put a host or account name here | `[]` |

### Kiro relay viewer

The dev settings of the list of remote Crews you can open through the Kiro relay. The list itself needs no setting. See [Opening a remote Crew through the Kiro relay](remote-crew.md#opening-a-remote-crew-through-the-kiro-relay). On a network that only lets listed names out, see [Behind a firewall or proxy](remote-crew.md#behind-a-firewall-or-proxy) for the names to allow. The gateway reads all four on every request, so a change saved with `kirocrew config set` needs no restart. A hand edit of `config.json` on a Linux host where the agent sandbox seals that file is held as a pending change, even across a restart, and has no effect until it is applied in Settings → Security. The settings page can't change these keys.

| Key | Description | Default |
|-----|-------------|---------|
| `tunnel.relay_viewer_enabled` | For testing only: use the three dev settings below (`tunnel.relay_viewer_cps_url`, `tunnel.relay_viewer_credential` and `tunnel.relay_viewer_relay_domain`). While it is off they are ignored. The list of remote Crews shows either way. Only the JSON boolean `true` turns it on | `false` |
| `tunnel.relay_viewer_cps_url` | For testing only, read only while `tunnel.relay_viewer_enabled` is on. The base URL of the control plane the viewer lists Crews from and gets access tokens from. Must be `https://` (`http://` only for a loopback port-forward); any other value is ignored with a warning, and the viewer says it is not set up. Empty uses the built-in Kiro control plane for your sign-in's region. A test setup that uses `tunnel.relay_viewer_credential` must also set this | `""` |
| `tunnel.relay_viewer_credential` | For testing only, read only while `tunnel.relay_viewer_enabled` is on. Where the viewer reads a test credential to use instead of your Kiro sign-in, as `secret://NAME` or the absolute path of a file. Never the credential itself; a value that is not a reference is ignored with a warning that does not repeat it | `""` (your Kiro sign-in) |
| `tunnel.relay_viewer_oidc_scope_prefix` | For testing against a non-prod control plane only, like kiro-cli's `api.oidc.scopePrefix`. Builder ID and IAM Identity Center sign-ins request their scopes under this prefix instead of the public one. Lower-case letters and underscores only; any other value is ignored with a warning. Applies to the next sign-in | `""` (public scopes) |
| `tunnel.relay_viewer_relay_domain` | For testing only, read only while `tunnel.relay_viewer_enabled` is on and `tunnel.relay_viewer_cps_url` is set. Set, a Crew's address must be exactly `https://<endpoint ID>.<this domain>` with no port, so a value that isn't the relay's domain lists no Crews, and the top bar's Crew switcher and Settings → Remote Crew say that this setting hid them. Otherwise a Crew is listed at the address the control plane gives, when it is `https://<endpoint ID>.<host>` with no port, and opened at exactly that address | `""` |

### Plan credit alerts

A notification when the credits used on your plan cross percentages you choose, for example 50, 80 and 100. There is no settings page for it yet; use `kirocrew config set telemetry.plan_alert_pcts "[50, 80, 100]"`. Each percentage is told once per plan period and account: a plan period ends when the plan's reset date changes, and each account keeps its own list, so a switch to another account and back does not repeat a notice. A reading that cannot be tied to an account sends no alert. A jump over two percentages at once sends one notice, for the higher one. The reading is taken when the dashboard refreshes the credit pill, so the dashboard has to be open for an alert to arrive. While Kiro reports time windows for your plan ([Kiro plan limits](#kiro-plan-limits)), there are no monthly credits to measure, so no percentage alert is sent. The notice goes to the notification bell on the Agent channel. What was already told is kept in `plan-credit-alerts.json` beside `config.json`, under a digest of the account rather than its e-mail, so a restart does not repeat it. When that file cannot be read or written (say another program holds it open), that refresh's check is skipped and the file is left as it is, so nothing already told is forgotten; the next refresh tries again, and a warning is logged each time.

A second notification, off by default, tells you once per day when today's credits run far above your recent average: set `telemetry.day_spike_factor` to `3` and it fires when today's credits reach three times the average of the last 7 days you used any. The credits are the whole machine's, so the day it was told is kept at the top of `plan-credit-alerts.json`, and the check runs only when the dashboard refreshes the credit pill, as the percentage alert does. Like that alert, it skips a refresh whose reading belongs to another sign-in.

| Key | Description | Default |
|-----|-------------|---------|
| `telemetry.plan_alert_pcts` | The percentages of your plan's credits at which to notify. A list of numbers above 0 and at most 1000; anything else in the list is ignored. Empty means no alerts. Read on every credit refresh, so a change needs no restart | `[]` |
| `telemetry.day_spike_factor` | Notify once a day when the credits you have used today reach this many times your average over the last 7 days, counting the days you used any (at least 3 of them, and at least 5 credits today). A number above 0, for example `3`; anything else reads as 0. 0 means off. Read on every credit refresh, so a change needs no restart | `0` |

### Kiro plan limits

There is no setting. When Kiro reports time windows for your plan (a 5-hour limit, a weekly limit), the account popup shows one bar per window, with the name Kiro gives it, its share used and when it resets, and the credit pill shows the name and share of the most used one; a window that has not started shows 0% and "Starts with your next request". The monthly credit numbers are not shown beside them. When a window reaches its limit and you have bonus or additional credits left, its bar says which of them you are using. With none left it turns amber, and a notice says when you can continue and links to Kiro's plans and additional credits when your plan allows them and you signed in with your own account, not an organization's or an API key. A teammate who uses your Crew sees the notice without the links, because they would open the teammate's own Kiro account. Bonuses and add-on packs show money amounts when Kiro sends them, and credits otherwise. When Kiro reports no windows, the pill shows your monthly credits as before.

When a limit runs out, the request stops with Kiro's message, and Kiro Crew reads your usage again to learn which window ran out and when it resets. Once that reset is known, Kiro Crew's own sub-agents and TaskRunner steps wait for it and then go on, a scheduled agent job's run is not counted toward auto-pause and its next run waits for the reset (one notice per limit, not one per job; a wait whose reset came from the usage reading ends early once you sign in with another account or a newer reading shows no spent window, while a limit that named its own reset keeps its wait), and background passes (memory consolidation, chat titles, tips, suggestions) send nothing until then. An `agent.acp_failover` chain that moves a sub-agent to another backend still wins. A limit whose reset is not known stops as before. KAS's own sub-agents and the chat's opt-in "continue after the reset" are unchanged.

### Power

| Key | Description | Default |
|-----|-------------|---------|
| `power.on_battery` | What Knowledge Library background sweeps do while this machine runs on battery; nothing else reads it yet. `normal` ignores the power source; `reduced` cuts each sweep to a quarter of `knowledge.sweep_chunk_budget`, at least 10 chunks and never more than the configured budget; `paused` skips the sweeps until the machine is back on mains. A document you add yourself always ingests; a folder you add ingests its first paced batch at once, and the rest of a large folder arrives with the sweeps, so under `paused` it waits for mains. A host that cannot report its power source counts as plugged in. Read on Linux and Windows; macOS always counts as plugged in for now | `"normal"` |
| `power.low_battery_pct` | Send one notification, on the Host battery source, when this machine runs on battery and its charge drops to this percent or lower, for example `20`. It sends again after the machine has been back on wall power, or after Kiro Crew restarts. `0` turns it off; any value other than a whole number from 1 to 99 reads as `0`. The gateway checks once a minute. A machine with no system battery, or one that cannot report its power source (macOS today), never sends it | `0` |

### Monitoring

| Key | Description | Default |
|-----|-------------|---------|
| `monitoring.budget_notice_pct` | The share of a structured watch's budget at which its wake names what is used. Once its agent turns, tokens or runtime reach this many percent, the wake carries one line with each bound's used and total, so the agent can raise the budget with `monitor_update` before the watch stops. Accepts 1 to 99; `0` and any other value leave the wake unchanged. Read on every wake, so no restart is needed | `0` |
| `monitoring.require_system_cli` | When on, PR and workflow monitors run only a `gh`, `glab` or `az` installed for the whole system, which only an administrator can change, at a path with no symbolic links. When off, they also run one you installed yourself, such as one in your home directory. Turn it on with `kirocrew config set monitoring.require_system_cli true`; `KIROCREW_PROVIDER_BIN_STRICT=1` also turns it on. | `false` |

### Security event log

The security event log keeps its newest 7 closed 32 MiB segments, and drops
events older than 365 days. To keep more history, raise the segment count with
`sel.keep` in `config.json`:

```json
{ "sel": { "keep": 30 } }
```

`sel.keep` is any whole number from 7 to 64; without it the count stays 7. A
smaller one keeps 7 and a larger one keeps 64, with one warning. A higher count
also makes the daily prune read more: once events age past 365 days it reads
each expired segment in full while the log is locked, so 64 segments (2 GiB) is
the most it allows. It can only raise the count: the shipped bounds are the
audit trail's floor, so the segment size, a smaller count and the 365 days are
not settings. Every Kiro Crew process reads it again before it trims old
segments by count, so a change applies at the next rotation without a restart.
A process that cannot read it cleanly keeps up to 64 segments: a `config.json`
that is not valid JSON, or a `sel.keep` that is not a whole number, does that
until it is fixed. It logs a warning, once per process, that names the file or
the key and never the value. A hand edit on a Linux host where the agent sandbox
seals `config.json` is held as a pending change until it is applied in Settings
→ Security.

### Task runner

See [Task Runner](task-runner.md) for how a step is verified.

| Key | Description | Default |
|-----|-------------|---------|
| `taskrunner.enabled` | Show Task Runner in the sidebar and let new runs start. Off hides the sidebar row and refuses every new start (the page, the `task_run` tool, the `task run` command and a saved task-plan workflow); runs already going keep going. Off by default on a new install; an upgraded install keeps the state it had. Settings → Display → Sidebar → **Show Task Runner** | `false` |
| `taskrunner.test_command` | Argument list run after each step, no shell (e.g. ["python", "-m", "pytest", "-q"]). Exit 0 verifies the step. Empty = not configured. A change applies to the next run. | empty |

### Cron

| Key | Description | Default |
|-----|-------------|---------|
| `cron.sign_in_notice` | Tell the job's owner when a scheduled run is not started because this host's own sign-in has expired: the dashboard bell, the job's conversation or channel, or a direct message, once per wait. Off tells nobody, for every job on this gateway, silent jobs, Bot check-ins and jobs other people scheduled included; the Schedules page still shows the held run as an error with the sign-in remedy. A change applies without a restart, the next time a job starts waiting; it does not change a wait that has already started. Only an edition whose tools sign in with the host's credential holds a run. | `true` |
| `cron.max_workers` | How many script and command crons run at the same time; more wait in line. From 1 to 32: a value out of range is held to the nearest end, and anything that is not a whole number reads as the default. Agent crons are not counted here. A change restarts the cron worker pool alone: running and waiting crons finish on the old pool. | `4` |

### Cron history

Caps on what each cron run keeps in its history record (`kirocrew cron history`).

| Key | Description | Default |
|-----|-------------|---------|
| `cron_history.cron_summary_cap` | Max characters for run summary field. | `200` |
| `cron_history.cron_trace_cap_kb` | Max kilobytes for run trace field. 0 = no limit. | `50` |
| `cron_history.cron_max_index_records` | Max records in the global index. 0 = no limit. | `2000` |

### Heartbeat

| Key | Description | Default |
|-----|-------------|---------|
| `heartbeat.keep_backoff` | Space out a `HEARTBEAT.md` task that keeps being retained (it answers `HEARTBEAT_KEEP`, fails, times out or is refused by fair admission). Each run starts a new session, so a retained task now waits 1, 2, 4, 8 and then 15 minutes between runs instead of running on every 60-second tick, and stays in the file meanwhile. A new or edited task runs on the next tick, and a restart starts the ladder again. Off keeps every retained task running on every tick. | `false` |

### Computer Use

Limits for driving native desktop apps; see [Computer Use](computer-use.md).

| Key | Description | Default |
|-----|-------------|---------|
| `computer_use.max_tree_depth` | How deep one accessibility walk descends. | `64` |
| `computer_use.text_limit` | Characters kept per element title/value. | `500` |
| `computer_use.attach_screenshot` | Capture the target window and relay the image path alongside the tree. The accessibility tree is always the primary channel. | `true` |
| `computer_use.screenshot_jpeg_quality` | JPEG quality 1-100 for the screenshot. | `55` |
| `computer_use.refresh_diff` | Let an action's refreshed tree list only the rows that changed since the window's last state, when every index stayed put; otherwise the whole tree is sent. macOS and Windows only. Off sends the whole tree every time. | `false` |
| `computer_use.live.enabled` | Stream the window a session drives to its Computer Use panel while you watch it, instead of showing only the agent's screenshots. Each frame passes the same checks as the agent's own screenshot, and only the machine owner's dashboard gets frames. | `false` |
| `computer_use.live.max_fps` | Frame-rate ceiling of that stream: `1`, `2` or `5`. A large window streams slower, because each frame reads the window first. | `5` |
| `computer_use.desktop_agent.speak_replies` | Read the desktop agent's replies aloud. | `false` |
| `computer_use.desktop_agent.start_mode` | The approval mode a new Ask Kiro Crew chat starts on, also in Settings > Computer Use > **Ask Kiro Crew**: `normal`, `trust_reads` or `approve_for_me`. A stricter mode set for all chats wins, and where Approve for me cannot run the chat starts on Normal. Any other value is read as `normal` | `"approve_for_me"` |

### Decision model

The decision model and the provider it calls; see [Decisions](decisions.md).

| Key | Description | Default |
|-----|-------------|---------|
| `decisions.model_route` | Which model answers a chat turn the decision model put in each difficulty tier, for a session whose model is set to 'Auto (decision model)' in the chat model picker. Keys are the three tiers the question offers -- 'simple', 'medium', 'complex' -- and each value is a model id the provider advertises to your account, exactly as the chat model picker spells it. Every tier is EMPTY by default, which means inherit: the turn keeps the model its session is already on, and the decision is still recorded so you can see which tier the decision model chose before you pin anything. No model id is named for you, because an id your account is not offered would fail on the first prompt. 'auto' means the same as empty. An id your account cannot run keeps the session's model too and records why in the decision log. Routing a turn to a dearer model costs more, which is why it happens only for a session whose owner picked 'Auto (decision model)' -- a manual model choice is never overridden. | `{"simple": "", "medium": "", "complex": ""}` |
| `decisions.provider.api_key` | The provider credential reference. Only 'secret://TYPESAFE_API_KEY' is honoured: it reads that one entry from the dashboard secrets vault (Settings › Secrets), so no key is ever stored in config.json. A literal key here is NOT used, and no other vault entry is readable through this field, because config.json is agent-writable. With no usable key the seam logs a row saying so and returns None — it never sends an empty bearer credential. | `"secret://TYPESAFE_API_KEY"` |
| `decisions.provider.model` | Provider model id. 'jev-latest' is TypeSafe's flagship System One model. Letters, digits, dots, dashes and underscores, up to 64 characters; anything else is refused before a request is sent, because this field travels in the request and config.json is agent-writable. | `"jev-latest"` |
| `decisions.provider.timeout_ms` | Total budget for one decision, in milliseconds. Exceeding it logs error='timeout' and returns None, so this is the ceiling the seam adds to the path it sits in — not a target. Values at or below zero are floored to 1ms rather than disabling the timeout. | `1000` |

### Resource limits

OS resource limits applied to processes the gateway spawns. Each is unset by default. The four `RLIMIT_*` keys set POSIX rlimits on the tool and build processes the gateway spawns: unset, `max_open_files` applies a built-in 1024 to a tool process and at least 65536 to a build process (both held to the inherited hard limit), and the other three leave the inherited limit. An ACP session host gets none of them: it raises its open-file soft limit to the inherited hard limit (at least 65536 when that is unlimited) and keeps the other three inherited. The cgroup keys (every other key but `xdist_auto_cap`) size the systemd scope each agent runtime runs in and the agents slice they share (Linux; `max_processes` and `max_memory_mb` also fill the Windows Job object): unset, they use the module defaults each row names. On Linux they apply only where cgroup-v2 scopes work: a pure cgroup-v2 mount, the `memory` and `pids` controllers delegated to your user slice, `systemd-run` and a reachable systemd user manager. When any of those is missing, no scope or slice limit is set and the gateway log warns. The slice keys (`max_total_*`) take effect only when the gateway's update of the agents slice succeeds: a failed update is logged and leaves the slice's limits as they were. A pod's gateway updates its own child slice, and fills the shared parent slice's limits only where they are unset. `slice_reclaim_trigger_pct` and `xdist_auto_cap` read `config.local.json` over `config.json`, like other settings. Every other key here is read from `config.json` alone: a value set only in `config.local.json` does not reach it. `cpu_weight` and `max_cpu_percent` also need the `cpu` controller delegated; without it neither is emitted.

| Key | Description | Default |
|-----|-------------|---------|
| `resource_limits.max_open_files` | RLIMIT_NOFILE: open file descriptors per spawned process. Caps fd leaks. 0 leaves the inherited limit unchanged; unset uses the built-in default (1024). Not used by the cgroup path. | unset |
| `resource_limits.max_user_processes` | RLIMIT_NPROC on the tool and build processes the gateway spawns, opt-in; the ACP session host and what it starts keep the inherited limit. The kernel counts every process and thread of the gateway's user, not one spawn's tree, so a cap below what that user already runs stops those spawns from forking. 0 or unset leaves the inherited limit unchanged (the default). Set it only when the gateway runs as its own dedicated user. Not used by the cgroup path. | unset |
| `resource_limits.max_address_space_mb` | RLIMIT_AS: VIRTUAL address space per spawned process, opt-in. 0 or unset leaves the inherited limit unchanged (the default). Node/V8 (kiro-cli, npx MCP servers) and GraalVM native binaries reserve far more address space than they touch and can fail to start below about 64 GiB, so use max_memory_mb to cap resident memory. Not used by the cgroup path. | unset |
| `resource_limits.max_cpu_seconds` | RLIMIT_CPU: CPU-seconds per spawned process. 0 leaves the inherited limit unchanged (the default). Not used by the cgroup path, which throttles with CPUWeight/CPUQuota instead of killing. | unset |
| `resource_limits.max_processes` | Per-scope TASK budget: the cgroup TasksMax on Linux, which counts TASKS (threads), and the Job object ActiveProcessLimit on Windows. 0 is rejected by systemd, so 0 or unset means the module default. It sets no POSIX rlimit; the per-user process cap is the separate `max_user_processes`. Accepted up to 4294967295 (the Windows field's width); a larger value uses the module default. | unset |
| `resource_limits.max_memory_mb` | Per-scope memory ceiling. On Linux it is the cgroup MemoryMax, which counts resident memory. On Windows it is the Job object JobMemoryLimit, which counts COMMITTED memory, so an allocation is refused once commitments pass the limit even when little of it is in RAM. 0 is rejected by systemd, so 0 or unset means the host-proportional module default. It sets no POSIX rlimit; the virtual address-space cap is the separate `max_address_space_mb`. Accepted up to 17592186044415 (2^44 - 1, the Windows field's width in MB); a larger value uses the module default. | unset |
| `resource_limits.max_total_memory_mb` | cgroup MemoryMax for the whole agents SLICE: how much every agent tree may claim together, independent of the per-scope ceiling. 0 or unset uses the host-proportional module default; it is set only when cgroup-v2 scopes work and the slice update succeeds (see above); not enforced on Windows/macOS. | unset |
| `resource_limits.max_total_processes` | cgroup TasksMax for the whole agents SLICE, counting tasks (threads) across every agent tree. 0 or unset sizes it from the host: 512 tasks for each agent runtime the slice's memory ceiling can hold, plus 8,192 tasks (the default per-scope ceiling, whatever `max_processes` says), so legitimate load reaches `max_total_memory_mb` first. Capped at half the tightest of `kernel.pid_max`, `kernel.threads-max` and the user slice's TasksMax, but never below 32768 unless that tightest limit is itself lower; `kirocrew doctor` shows the value and its inputs: its `slice:` line is worked out from the merged settings, `config.local.json` included, and its `live:` line reads the shared agents slice (inside a pod, not the pod's own child slice). Not enforced on Windows/macOS. | unset |
| `resource_limits.cpu_weight` | cgroup CPUWeight for the agent scope: relative CPU share under contention, not a cap. Accepted range 1-10000; unset or out of range uses the module default. Emitted only when the cpu controller is delegated to the user manager. | unset |
| `resource_limits.max_cpu_percent` | cgroup CPUQuota: a HARD CPU cap, opt-in. Unset or 0 emits no CPUQuota property at all, because a hard cap slows legitimate builds. May exceed 100 on a multi-core host (150 = 1.5 cores). | unset |
| `resource_limits.scope_memory_high_pct` | cgroup MemoryHigh for EACH agent runtime scope, as a percent of that scope's own MemoryMax. A runtime that grows past it reclaims its own page cache and is throttled alone, before the shared slice ceiling slows every runtime. Unset or out of range (1-100) uses the default (99); 0 emits no MemoryHigh at all. Linux only. | unset (99) |
| `resource_limits.slice_reclaim_trigger_pct` | The agents SLICE becomes eligible for a page-cache reclaim once `memory.current` reaches this percent of the slice `memory.high` and clean page cache is at least half of it, so cached files alone do not hold the slice at its ceiling and throttle every agent. The gateway then writes the slice's `memory.reclaim` only when the kernel exposes that file (a kernel without it turns proactive reclaim off) and the slice cannot swap (`memory.swap.max` is 0 or the host has no swap; otherwise the reclaim is skipped and the log says so once). Unset uses 95, 0 turns it off for this gateway only (the slice is shared by every gateway of the user), 50-99 is accepted and anything else uses 95. Never runs inside a pod. Linux with cgroup v2 only. | unset (95) |
| `resource_limits.xdist_auto_cap` | Ceiling for the `PYTEST_XDIST_AUTO_NUM_WORKERS` value seeded into an agent's environment, which sets what pytest-xdist's `-n auto` resolves to. -1 (what unset reads as) computes it from available memory, 0 disables the injection entirely and defers to xdist, and N > 0 pins a fixed cap. A value already in the environment is never overridden. | unset (-1) |

### Trace export headers

Headers sent with each trace export to `telemetry.traces_otlp_endpoint`.

| Key | Description | Default |
|-----|-------------|---------|
| `telemetry.traces_otlp_headers_secret` | Header name -> the name of a Settings -> Secrets entry holding that header's whole value, e.g. {"Authorization": "LANGFUSE_OTLP_AUTH"} where the entry holds 'Basic <base64 public:secret>', or an X-Ray API key as 'Bearer <key>'. Read when the exporter is built; no value is stored here or logged. An entry that is missing, or a value that is not an entry name, turns export off. Sent to Traces OTLP Endpoint only, never to an endpoint from the environment. | `{}` |
| `telemetry.traces_otlp_headers_env` | Header name -> the environment variable holding its value, as headers_env does for a metrics destination. Read when the exporter is built, never logged; an unset variable turns export off. Sent to Traces OTLP Endpoint only. | `{}` |

### Artifact publishing

| Key | Description | Default |
|-----|-------------|---------|
| `publish.relocate_roots` | Extra absolute filesystem roots an artifact may be relocated into, beyond your home directory. Empty = home-only (the secure default). The sensitive-path denylist (~/.aws, ~/.ssh, ~/.kiro/crew, …) still applies inside every allowed root. | `[]` |

### Tunnel

| Key | Description | Default |
|-----|-------------|---------|
| `tunnel.name_mode` | Tunnel naming: 'username' uses 'kirocrew', 'hash' uses 'kirocrew-<hostHash>' for multi-host disambiguation. | `"username"` |
| `tunnel.name_override` | Explicit tunnel name (overrides name_mode). Note: some tunnel providers prefix your username (e.g. 'foo' becomes '<user>-foo'). | `""` |
| `tunnel.relay_handle_email_domains` | Email domains, for example example.com, whose addresses label a relayed person by the part before the @ when the relay sent no name. The whole domain must match, ignoring case, so a subdomain or a longer domain keeps the full address. Empty (the default) labels everyone by their full address. Display only: it never changes who a person is or what they may do. A change labels the next request. | `[]` |

### Kiro Managed Environments

Kiro Managed Environments are remote machines that Kiro starts and keeps for you, so Crew can run there. These settings are for using them from Remote Crew, which offers a "Kiro Managed Environments" launch row while the preview is on. Its form takes a crew name. Before the first launch, **Allow this computer to connect** adds the ssh lines Crew needs to `~/.ssh/config`, and **See the lines it adds** shows them first; the environment's own Remote Crew row then offers **Stop environment**, **Resume environment** and **Delete environment**. Delete asks first and leaves the crew on your list until you remove it. The new environment's Crew runs its engine in machine mode (the `agent.kas_*` keys). These settings are read only while the `crew_client` feature preview is on (Settings > Developer > Feature previews), and never on an LTS build. Every key is empty by default and nothing is guessed: a call with the key missing is refused, and the refusal names it.

| Key | Description | Default |
|-----|-------------|---------|
| `instances.managed_env_endpoint` | HTTPS base URL of the Kiro web service that lists, creates and connects your managed environments. Empty: every call is refused and names this key. | `""` |
| `instances.managed_env_start_url` | IAM Identity Center start URL whose Crew sign-in (the Kiro account tab in Settings) the lane uses. Only that sign-in's token is sent to the service endpoint. Signing in on this start URL turns off chat with the agent on this computer while that sign-in is active. Empty: the lane is signed out. | `""` |
| `instances.managed_env_profile_arn` | Kiro profile ARN pinned on the sign-in above, so it asks no control plane for a profile; the lane sends it with every call. Empty: the lane is signed out. | `""` |
| `instances.managed_env_scopes` | OAuth scopes, each `prefix:name`, the sign-in above asks for, when its Identity Center instance needs other scopes than Crew's own. Empty: Crew's own sign-in scopes. A malformed entry leaves the start URL on the public sign-in. Sign out and in again after a change: the scopes are bound to the sign-in. | `[]` |
| `instances.managed_env_ssh_region` | AWS Region the Session Manager plugin is started in when ssh reaches a managed environment. Empty: a connect is refused and names this key. | `""` |
| `instances.managed_env_kas_endpoint` | HTTPS runtime endpoint the Crew on a new managed environment runs its engine against. Empty: a launch is refused and names this key. | `""` |
| `instances.managed_env_kas_control_plane_endpoint` | HTTPS control-plane endpoint for that engine. Empty: a launch is refused and names this key. | `""` |
| `instances.managed_env_kas_region` | Region the two engine endpoints serve. Empty: a launch is refused and names this key. | `""` |
| `instances.managed_env_box_token_path` | Absolute path, on the managed environment, of the machine token file its image keeps fresh. Empty: a launch is refused and names this key. | `""` |
| `instances.managed_env_box_env_drop` | Environment variable names the image sets (its own credentials, or the machine token's variable) that are cleared before Crew starts there. | `[]` |

### Messaging channels

Each channel is set up from its Settings page; its own doc covers credentials and setup. The keys below are the ones not covered elsewhere on this page.

#### Telegram

See [Telegram](telegram-integration.md).

| Key | Description | Default |
|-----|-------------|---------|
| `telegram.enabled` | Enable the Telegram Bot API channel (long-polling). Requires TELEGRAM_BOT_TOKEN (env/.env) or telegram.bot_token. | false |
| `telegram.allowed_user_ids` | Numeric Telegram user IDs allowed to use this Crew (they run your tools). Empty = deny all (fail closed): a Telegram bot is globally reachable by @username. | empty |
| `telegram.owner_user_id` | Your own numeric Telegram user ID, the way `KIROCREW_OWNER_ID` names you on Slack. A `/kirocrew dashboard` link you request in a DM then opens your own dashboard session, chat included; every other allow-listed user's link stays theirs. The ID must also be in `allowed_user_ids`. `0` = no owner here. | 0 |
| `telegram.allowed_forum_chat_ids` | Numeric supergroup chat_ids permitted to run forum-topic sessions. Empty = deny all groups (fail closed). | empty |
| `telegram.soft_threshold_pct` | Prompt the user to /compact or /new when context passes this percentage. | 80 |
| `telegram.show_thinking` | Post the model's reasoning after each answer as a collapsed, expandable quote. Off by default: Telegram's rate limit is per chat and shared with the streaming edits the answer already spends, so reasoning costs an extra message per turn. | false |
| `telegram.max_text_inject_kb` | How much of an attached text file or document reaches the model, in KiB of characters (at least 1); the rest is cut with a truncation marker. | 50 |
| `telegram.session_folder` | Optional sidebar folder for sessions that start on this channel. Empty (the default) leaves them unfiled; any other value is the folder name, created when these settings are saved and marked with the channel's brand mark. A configured folder that no longer exists leaves conversations unfiled until the next save recreates it. | empty |
| `telegram.accounts.<name>.bot_token` | Telegram Bot API token for this account. | empty |
| `telegram.accounts.<name>.allowed_user_ids` | Numeric Telegram user IDs allowed to use this Crew through this bot account (they run your tools). | empty |
| `telegram.accounts.<name>.allow_forum` | Serve forum Topics for this account. | false |
| `telegram.accounts.<name>.allowed_forum_chat_ids` | Supergroup chat_ids permitted for this account. | empty |
| `telegram.accounts.<name>.soft_threshold_pct` | Prompt threshold for this account. | 80 |

#### Discord

See [Discord](discord-integration.md).

| Key | Description | Default |
|-----|-------------|---------|
| `discord.enabled` | Enable the Discord channel (Gateway WebSocket, DMs plus optional allow-listed server threads). Requires DISCORD_BOT_TOKEN (env/.env) or discord.bot_token. | false |
| `discord.owner_id` | Discord user ID of the Crew's owner, the one allowed user who may run owner-only commands such as `!sessions` and `!bot`, answer tool approvals and use the YOLO grant. It must also be in `discord.allowed_user_ids`. Empty = the only allowed user when exactly one is listed, otherwise nobody. | empty |
| `discord.allowed_thread_ids` | Discord server thread IDs where approved users may run the agent. Empty = DMs only. A server channel is denied unless it is listed in allowed_channel_ids, and a turn there still runs in a thread. | empty |
| `discord.allowed_channel_ids` | Discord server channels where approved users may start a new agent thread. A forum or media channel listed here answers each post an approved user opens in it, in that post. Requires auto_thread=true: with auto_thread off, messages in these channels are ignored. | empty |
| `discord.soft_threshold_pct` | Prompt the user to !compact or !new when context passes this percentage. | 80 |
| `discord.reactions_enabled` | Show phase-aware emoji reactions on Discord messages during processing. | true |
| `discord.show_thinking` | Post the model's thinking/reasoning as a subtext note in Discord. Off by default to keep responses concise. | false |
| `discord.show_timing_footer` | Post the "Finished in … · ctx …%" line under each reply. Turn it off for a cleaner chat; choice buttons still post. | true |
| `discord.session_folder` | Optional sidebar folder for sessions that start on this channel. Empty (the default) leaves them unfiled; any other value is the folder name, created when these settings are saved and marked with the channel's brand mark. A configured folder that no longer exists leaves conversations unfiled until the next save recreates it. | empty |

#### Webex

See [Webex](webex-integration.md).

| Key | Description | Default |
|-----|-------------|---------|
| `webex.enabled` | Enable the Webex Messaging channel (device WebSocket, no public URL needed). Requires WEBEX_BOT_TOKEN (env/.env) or webex.bot_token. | false |
| `webex.allowed_emails` | Webex account emails permitted to DM the bot. Empty = deny all (fail closed): anyone in the org can message a Webex bot. | empty |
| `webex.owner_email` | Your own Webex account email, the way `KIROCREW_OWNER_ID` names you on Slack. A `/kirocrew dashboard` link you request in a direct message then opens your own dashboard session, chat included; every other allow-listed user's link stays theirs. The email must also be in `allowed_emails`. Empty = no owner here. | empty |
| `webex.allowed_room_ids` | Webex space IDs the bot may answer in when group spaces are enabled. Empty = deny all (fail closed), so turning the switch on alone grants nothing; the sender must ALSO be on the email allow-list. | empty |
| `webex.reply_in_thread` | Reply under the message's own thread when it has one, keeping a space readable. Webex threads are flat, so a reply always attaches to the thread root. | true |
| `webex.soft_threshold_pct` | When a DM's context passes this, prompt the user to /compact or /new instead of auto-compacting. | 80 |
| `webex.hard_threshold_pct` | Force a compaction when context reaches this, even without a user decision, so the window never overflows. | 95 |
| `webex.session_folder` | Optional sidebar folder for sessions that start on this channel. Empty (the default) leaves them unfiled; any other value is the folder name, created when these settings are saved and marked with the channel's brand mark. A configured folder that no longer exists leaves conversations unfiled until the next save recreates it. | empty |

#### Microsoft Teams

See [Microsoft Teams](teams-integration.md).

| Key | Description | Default |
|-----|-------------|---------|
| `teams.app_id` | Microsoft App (Client) ID of the Azure Bot registration. Prefer the MICROSOFT_APP_ID credential (env/.env) over storing it here. | empty |
| `teams.app_password` | Azure Bot client secret. Set ONLY via the MICROSOFT_APP_PASSWORD credential (env/.env); it is deliberately NOT read from config.json so the agent-readable config never holds the secret. | empty |
| `teams.tenant_id` | Azure AD tenant id for a single-tenant bot. Leave empty for a multi-tenant bot (uses the botframework.com token authority). | empty |
| `teams.owner_id` | Your own Teams identity, your UPN/email or your AAD object id, the way `KIROCREW_OWNER_ID` names you on Slack. A `/dashboard` link you request then opens your own dashboard session, chat included; every other allow-listed user's link stays theirs. Empty = no owner here. | empty |
| `teams.soft_threshold_pct` | When a DM's context passes this, prompt the user to /compact or /new instead of auto-compacting. | 80 |
| `teams.hard_threshold_pct` | Force a compaction when context reaches this, even without a user decision, so the window never overflows. | 95 |
| `teams.session_folder` | Optional sidebar folder for sessions that start on this channel. Empty (the default) leaves them unfiled; any other value is the folder name, created when these settings are saved and marked with the channel's brand mark. A configured folder that no longer exists leaves conversations unfiled until the next save recreates it. | empty |

#### WeCom

See [WeCom](wecom-integration.md).

| Key | Description | Default |
|-----|-------------|---------|
| `wecom.enabled` | Enable the WeCom channel via WeCom AI-bot. Requires the WECOM_BOT_ID and WECOM_SECRET credentials to be set. | false |
| `wecom.ws_url` | WeCom AI-bot long-connection endpoint. | "wss://openws.work.weixin.qq.com" |
| `wecom.soft_threshold_pct` | When a DM's context passes this, prompt the user to /compact or /new instead of auto-compacting. | 80 |
| `wecom.hard_threshold_pct` | Force a compaction when context reaches this, even without a user decision, so the window never overflows. | 95 |
| `wecom.session_folder` | Optional sidebar folder for sessions that start on this channel. Empty (the default) leaves them unfiled; any other value is the folder name, created when these settings are saved and marked with the channel's brand mark. A configured folder that no longer exists leaves conversations unfiled until the next save recreates it. | empty |

#### Weixin

See [Weixin](weixin-integration.md).

| Key | Description | Default |
|-----|-------------|---------|
| `weixin.enabled` | Enable the Weixin (iLink personal WeChat) channel (long-polling). Requires a bot token + account id from the Settings QR flow. | false |
| `weixin.account_id` | iLink bot account id captured during QR login. | empty |
| `weixin.base_url` | iLink API base URL (per-account, returned by QR login). | "https://ilinkai.weixin.qq.com" |
| `weixin.owner_user_id` | Your own Weixin user id. A `/dashboard` link you request from it then opens your own dashboard session, chat included; every other allow-listed user's link stays theirs. The id must also be in `allowed_user_ids`. Empty = no owner here. | empty |
| `weixin.session_folder` | Optional sidebar folder for sessions that start on this channel. Empty (the default) leaves them unfiled; any other value is the folder name, created when these settings are saved and marked with the channel's brand mark. A configured folder that no longer exists leaves conversations unfiled until the next save recreates it. | empty |

#### iMessage

See [iMessage](imessage-integration.md).

| Key | Description | Default |
|-----|-------------|---------|
| `imessage.db_path` | Override the Messages database location. Empty (the default) lets the bridge use ~/Library/Messages/chat.db. Reading it needs Full Disk Access for the process the gateway runs as. | empty |
| `imessage.allowed_handles` | Phone numbers or Apple ID emails permitted to message the agent. Empty = deny all (fail closed): anyone who knows this Mac's handle can send to it. Formatting is ignored, so '+61 400 000 000' and '+61400000000' are the same handle. | empty |
| `imessage.soft_threshold_pct` | When a conversation's context passes this, prompt the user to /compact or /new instead of auto-compacting. | 80 |
| `imessage.hard_threshold_pct` | Force a compaction when context reaches this, even without a user decision, so the window never overflows. | 95 |
| `imessage.session_folder` | Optional sidebar folder for sessions that start on this channel. Empty (the default) leaves them unfiled; any other value is the folder name, created when these settings are saved and marked with the channel's brand mark. A configured folder that no longer exists leaves conversations unfiled until the next save recreates it. | empty |

### Channel servers

A chat app served as a channel MCP server for your bots, beside the built-in channels, which do not change. Experimental: nothing here runs unless the `slack_v2` Feature Preview (labelled "Give each bot its own Slack app and full Slack tools") and the `mcp_events` Feature Preview it needs are both on (Settings > Developer > Feature previews, off by default; Slack v2's switch is disabled until MCP events is on), and turning them on or off takes effect after a restart. While the servers run over Socket Mode, a connection saved or removed on a Bot's Profile card > Channels applies at once (under `slack.transport: "relay"` a save still waits for a gateway restart): only a server whose entry changed is started, restarted or stopped, and the card says "Changes apply when you save." Each connection there that has its tokens, except a shared one that could not be started, also gets a restart button named for its chat app, such as **Restart Slack connection** (two connections of one chat app add their server name to it), which restarts that connection's server, with every Bot it serves, from its saved entry; when a hand edit changed a shared server's members, credential references or which entries are held back, it applies every waiting edit, other connections' included. A save whose change the running servers did not take answers `not_applied` and the card asks for a Kiro Crew restart; with the previews off at gateway start, a save waits for a restart. A hand edit of `config.json` is applied by the next save there or a restart. Kiro Crew ships a Slack server: name it with `"command": ["<the gateway's python>", "-P", "-m", "kirocrew_channel_slack"]`, and put the Slack tokens in an owner-only file named by `SLACK_ENV_FILE` in `env` (with `CHANNEL_REAL` set to `1` for real Slack). On real Slack its `channel_type` must be `slack` (the default only when the entry is named `slack`): the server refuses to start under any other `channels` member, so an entry name cannot take it outside the policy's Slack rules.

| Key | Description | Default |
|-----|-------------|---------|
| `channel_servers.servers` | Run only while the `slack_v2` and `mcp_events` Feature Previews are on (after a restart); a change, saved on the Bots page or anywhere else, applies while they run over Socket Mode (over the Kiro relay it applies after a restart). Server name -> `{command, env, account, bots, channel_type}`. `channel_type` names the chat app for the `channels` policy and defaults to the server name; two bots on one app are two entries with the same `channel_type`. Entries whose chat app, `command` and `env` (each `secret://` reference resolved) are all the same, whose `env` holds a credential itself under a credential-shaped key, and whose `bots` names differ, run as one shared server, since a chat app gives each event to only one connection (an entry that reads its tokens only from the file `SLACK_ENV_FILE` names, or runs the Rust Slack server, is never grouped and opens its own connection, and over the Kiro relay nothing is grouped, since the relay's one app has its own rule): each conversation goes to the one bot whose `allow_conversations` lists it, and anything no bot lists, a direct message included, goes to the bot with no list, and is dropped when every bot has one. Such a group is not started when two of its bots list the same conversation or both list none, and the Bots page says why; entries that share a credential but not the rest stay apart, with a warning. `command` is the absolute argv that starts the server. `env` goes to that process only; a key named like a credential (`TOKEN`, `SECRET`, `PASSWORD`, `KEY`, `COOKIE`) must be a `secret://NAME` reference to a Settings -> Secrets entry. `bots` maps a bot name to `{session, allow_senders}` or `{bot, allow_senders}`: new messages from the listed chat user ids go to that session key, or, with `bot`, to that Bot's own chat, which also gets the server's tools (a Bot's Profile card > Channels writes these); no list means the bot hears no one. On a Bot's chat set to Trust or YOLO, a live Slack message from an id written in `allow_senders`, a person's or another Bot's, runs tools with no approval; `*` there means every person and every other bot in the conversations `allow_conversations` lists, who then follow that Trust too, and gives no grant in a one-to-one direct message or while that list is empty (the Bots page saves `*` only beside a channel). A bot heard only through `*` starts at most `slack.trusted_bot_turn_limit` turns in a row (200 by default) in one thread, the top level of a conversation counting as one, until a person writes there; the first post dropped at that limit sends one dashboard notification and, on Slack, one line in that thread saying so, and the drops after it are silent; a bot whose id is written in the list is not counted. An optional `allow_conversations` on a bot lists the conversation ids it listens in: none means every conversation, and on Slack a one-to-one direct message always passes on a connection of its own (a shared one routes it as described above) while a group direct message must be listed. An optional `owner_id` on a bot is the Crew owner's own member id on that chat app (a Bot's Profile card > Channels writes it as **Owner's Slack ID**): on Slack the bot's messages from that id, in the workspace the server's own token signed in to, read as the owner's, and the people record is read in that workspace while the built-in Slack is not connected; it tells the model and an edition's message gate who wrote, grants nothing, and is not added to `allow_senders`. The dashboard answers the bot's tool approvals. A bot gets the server's tools when its agent spec lists `python -P -m kiro_crew.channel_host connect --server <name> --bot <bot>` as an MCP server. | empty |
| `channel_servers.inboxes` | Durable inboxes that another machine, a script or another Crew can send messages into; each message waits in the inbox while the gateway is down or the session is busy, then starts an untrusted turn in a session. Unlike `servers`, it needs no Feature Preview. While Trust or YOLO is on in that chat and a workflow can run there, its messages wait too, until one of the two is off. Inbox name -> `{session, address, path, account}` for a local SQLite file, or `{session, address, url, token}` for an inbox service; every value is text. `session` is the session key each message runs in. Give `path` a plain file name: it is read under `<data home>/channel-host/`, a folder agents cannot write; an absolute `path` replaces that folder, so do not use one. Create the inbox against the same store the entry reads: `python -m kiro_crew.portable_events --db "<data home>/channel-host/<file name>" --account NAME create KEY` with the same file name as `path` and the same account (`--db` is read from the current folder, so give it the full path), or `--url URL --token-file FILE create KEY` against the service in `url`, with a token for the same service account as the entry's `token` (the token itself may differ). The command prints JSON: copy only its `address` string into `address`. `token` is a `secret://NAME` reference to a Settings -> Secrets entry, never a value. One gateway reads an inbox: two that read the same address split its messages. An entry that is not an object is ignored without a word; an object with missing or wrong fields, or with an address another entry already reads, is skipped with a warning in the gateway log. Empty runs nothing. An LTS build ignores it. A change takes effect while Kiro Crew runs: every inbox is served again from the saved entries. | empty |
| `channel_servers.wakes` | Where the wake-ups a chat schedules for itself (the `schedule` tool, see [Chat wake-ups](cron-and-scheduling.md#chat-wake-ups)) wait until the chat takes them: `{path, account}` for a local file, or `{url, token}` for an inbox service. `token` is a `secret://NAME` reference to a Settings -> Secrets entry, never a value. Empty (the default) keeps them in `<data home>/channel-host/schedule-wakes.db`, made at the first schedule, so nothing is made or started until a chat schedules something; a gateway started with `--no-crons` holds back only this default. An LTS build ignores this setting, a named inbox included, and lists no schedule tools. A value that is not an object, `null` included, is refused by name with a gateway log line, and the schedule tools are not listed. `KIROCREW_SCHEDULES=0` turns the `schedule`, `list` and `cancel` tools off whatever this says. MCP event subscriptions and `mcp_gateway.resource_subscriptions.event_service` need an entry set here; the local default carries schedules only. Takes effect after a restart. | empty |
| `channel_servers.webhook_inbox` | When on, a webhook connection's message that has to wait for a busy chat or Bot is written to a durable inbox before it is answered, and still starts its turn after a gateway restart; a message whose turn starts at once is not written ([Inbound webhooks](inbound-webhooks.md)). Off, a waiting message is kept in memory only, and a restart before its turn loses it. An LTS build ignores this setting, so a waiting message there is kept in memory only. Takes effect after a restart. Switched from Settings > Developer > Feature previews > Chats that act on their own > Messages from other programs wait safely for a busy chat (on an LTS build it can only be turned off) | off |
| `channel_servers.loops_on_schedule` | When on, a chat's plain loops (Start loop in the Loop popover, `monitor_start`, a workflow's `ctx.nudge`; not PR, gated, judged, work-ledger, patrol or channel loops) run on the chat's quiet-time schedule, so a restart or an older build no longer stops them; running ones move there at the next restart. Each wake runs with the rights of the turn that set it, so one set by a card or an app asks before its tools run. Off (the default), new loops run as before; ones that already moved keep running there, shown and editable, until they end or are cleared. Owner only on a Shared Crew. Not in an LTS build (it runs no schedule). Settings > Developer > Feature previews. Takes effect after a restart. | `false` |
| `channel_servers.slack_listen_rules` | When on, a Bot's Slack entry on its own app that holds listening rules (the `listen` key: who may send direct messages, which channels, and mentions only or all messages in each) hears as those rules say, and threads it was mentioned in or posted in stay followed for 7 days. On an app two Bots share, each Bot's rules decide which conversations go to it. A rules entry's messages get only the Trust it kept from its old lists, and the owner's own message keeps the owner label only where that Trust holds; a text reply where a message was delivered needs no approval. Off (the default), such an entry hears nobody and its rules stay saved. On, an entry without `listen` is read by the rules its lists say, so everyone in a channel it lists is heard, and keeps the Trust its lists give, with nothing to do and nothing written (see [Slack listening rules](#slack-listening-rules)); named people with no channel list keep their lists; off, it is unchanged. Over the Slack relay listening rules are not read: an entry with `listen` hears nobody, and one without keeps its lists. Owner only on a Shared Crew. Settings > Developer > Feature previews. Takes effect after a restart. | `false` |
| `channel_servers.wake_policy_at_claim` | When on, a message a chat scheduled for itself (a wake-up from the `schedule` tool, see [Chat wake-ups](cron-and-scheduling.md#chat-wake-ups)) is checked against policy and the chat's profile each time it is handed to the chat, not when the schedule fires: a wake that waits for a busy or closed chat is checked by the policy of that moment, and a refusal ends it even while the chat is closed. The check, its audit row and its error are the fire's: a refused wake starts no turn and puts nothing in the chat, a refused one-shot parks and a repeating one waits for its next time. Off (the default), it is checked once, when the schedule sends it at its set time; a wake sent while it was on is still checked each time it is handed to the chat. An older build that takes a wake sent while this was on runs it without this check. Owner only on a Shared Crew. Not in an LTS build (it runs no schedule). Settings > Developer > Feature previews. Takes effect after a restart. | `false` |
| `channel_servers.webhook_wake_inbox` | A choice under `channel_servers.webhook_inbox`, in force only while that one is on too: the messages it keeps for a busy chat or Bot wait in the same inbox the chat's schedules wake it through, not in `webhooks/inbox.db`, so a restart still does not lose them; a Bot's goes through the Bot handler ([Inbound webhooks](inbound-webhooks.md)). Its text stays in the hidden webhooks folder. A new chat, a chat with nothing saved yet, an idle chat's message too large to keep, and every message when schedules are off or `channel_servers.wakes` names an inbox on another computer, take the path `channel_servers.webhook_inbox` sets. Off, or with `channel_servers.webhook_inbox` off, nothing new is kept this way; one kept earlier still runs. Only the owner can change it; an LTS build ignores it. Takes effect after a restart. Switched from Settings > Developer > Feature previews > Chats that act on their own > Keep waiting messages with the chat's scheduled wake-ups, nested under Messages from other programs wait safely for a busy chat (on an LTS build it can only be turned off) | off |
| `channel_servers.missed_minute_at_start` | When on, a recurring message a chat scheduled for itself with a cron time (a wake-up from the `schedule` tool, see [Chat wake-ups](cron-and-scheduling.md#chat-wake-ups)) whose time came in the 10 minutes before the gateway started comes once, late: the latest such time, after the schedule was made and after its last run, and after it was last turned from off to on (by any route), worked out once when the schedules start, and sent with that time as its due time and its id, so a crash or a second restart in those minutes sends it at most once. Several missed times give one message; one due earlier still never comes. A paused, cancelled or parked schedule, or one of a deleted chat, sends nothing; one whose time was changed or that was turned on after the start owes nothing. One-time and quiet-time wake-ups, loops and cron jobs keep their own rules. Off (the default), a cron time missed while the gateway was stopped never comes, as before. Owner only on a Shared Crew. Not in an LTS build (it runs no schedule). Settings > Developer > Feature previews. Takes effect after a restart. | `false` |
| `channel_servers.patrol_wake_outbox` | When on, a wake the work-ledger patrol owes a conductor chat in the dashboard (its own, a Bot's or a crew member's) is written to disk, with the items that moved, before its turn starts, in the hidden `events` folder. A restart that cut it off sends it again, with those items, at most once; a wake whose turn already reached the chat is not sent again. The patrol's timing, holds and checks do not change. Off (the default), such a wake is kept in memory only, and a restart gives one plain patrol turn instead; an older build does the same and never reads the file. Slack and Discord conductors and all other loops are not changed. Only the owner can change it; an LTS build ignores it. Settings > Developer > Feature previews > Chats that act on their own > Resend work reports cut off by a Kiro Crew restart (on an LTS build it can only be turned off). Takes effect after a restart. | off |
| `channel_servers.join_waiting_messages` | When on, the Slack messages that waited while a Bot's chat ran a turn start the next turn together, oldest first, each under its own header, instead of one turn each. A turn joins one sender's messages in one thread whose turns would take the same Trust. A message of more than 2,000 characters runs alone, and one turn holds at most 8,000 characters of message text. With it on, every Slack turn, one message's too, starts at once or waits in the server's queue, never in the chat's own. Read per message; no restart. | off |
| `channel_servers.join_waiting_max_messages` | With `channel_servers.join_waiting_messages` on, how many waiting messages one turn may take, 1 to 50. A value outside that range is clamped on load. Read live; no restart. | `5` |

On a Bot's chat set to Trust or YOLO, a live WeCom message from a person whose id is written in `allow_senders`, one-to-one or in a group the Bot lists, runs tools with no approval, as a listed Slack sender's does. This works the same on Linux, macOS and Windows; on the last two the check that a message is genuine is weaker (see [WeCom](wecom-integration.md#each-bot-its-own-ai-bot-wecom-v2-preview)).

#### Slack listening rules

With **Slack listening rules** on (`channel_servers.slack_listen_rules`, in Settings > Developer > Feature previews, then a restart), a Bot's Slack entry in `channel_servers.servers` can say who it hears with a `listen` key, in place of a sender list. Write it in `config.json`, in the Bot's entry under `bots`:

```json
"allow_senders": [],
"allow_conversations": ["listen:<bot>"],
"listen": {
  "v": 1,
  "direct_messages": "everyone",
  "channels": [{"channel": "C0123RELEASE", "hear": "mentions"}]
}
```

- `direct_messages`: `"everyone"`, `"nobody"`, or a list of member ids.
- `channels`: `"none"`, or a list of `{"channel": <channel id or "all">, "hear": "mentions" | "all_messages"}`. An `"all"` entry stands alone.
- Keep `allow_senders` empty and `allow_conversations` as `["listen:<bot>"]`, with `<bot>` the key under `bots`: an older build, or this one with the switch off, then hears nobody through the entry.
- A missing or unreadable value hears nobody, never everyone. A thread the Bot was mentioned in or posted in is heard for 7 days. Group DMs follow `direct_messages` and need a mention. Over the Kiro relay the rules are not read.
- The Bots page shows the state and saves tokens; it does not edit these lists.
- Save the rules with `kirocrew config edit`. On Linux, an edit of `config.json` in any other editor is held for review and is not in effect, and a restart does not apply it: run `kirocrew config pending`, then the `kirocrew config pending apply config.json <signature>` command it prints.
- Two Bots in one entry (two keys under `bots`) where either holds rules share its app the same way: each conversation goes to one Bot, and two Bots that would take the same thing are not started, with the reason on the Slack page and in the log. Entries whose Bots all use sender lists keep today's behaviour.

A Bot's entry without `listen` (the older `allow_senders` and `allow_conversations`) needs no change: with the switch on it is read by the rules its lists say, each time it is read. `config.json` is not changed, so an older build reads the entry as before.

| The entry's lists | DMs | Channels |
|---|---|---|
| `*`, channels listed | everyone | each listed one, all messages |
| `*`, no channel list | everyone | all, all messages |
| people, channels listed | those people | each listed one, everyone in it, all messages |
| no one | nobody | none |

Named people with no channel list stay on their lists and are heard as today. A group DM the list names keeps being heard as a listed channel, and a group DM it does not name stays unheard, as today. `*` beside people is the same as `*`. Trust stays as the lists gave it and never grows: a person named in `allow_senders` keeps it, and `*` gives it only in the channels the list names, never in a DM. Someone newly heard in a channel gets none. On an app two Bots share, DMs stay with the Bot that takes them now, "all" means the channels no other Bot names, and a Bot that lists channels takes no DMs. With no channel list, and in rules written new, group DMs follow the DM rule and need a mention.

#### Chat inbox for events

Two switches in Settings > Developer > Feature previews > Chats that act on their own, "Let tools on this computer message a chat on their own" (`mcp_gateway.event_subscriptions.enabled`) and "File and page updates wait safely for a busy chat" (`mcp_gateway.resource_subscriptions.event_service`), need a chat inbox named in `channel_servers.wakes`. Left empty, that setting gives a chat's own schedules a local inbox, which these two do not use. Until an inbox is named, both rows say "Setup needed: it cannot work until a one-time setup is done." To name that same local inbox, run this once in a terminal, then restart Kiro Crew:

```bash
kirocrew config set channel_servers.wakes '{"path": "schedule-wakes.db", "account": "crew"}'
```

In PowerShell, run this instead. It sets the same value, written in Base64 so that PowerShell cannot change its quotes:

```powershell
kirocrew config set channel_servers.wakes --value-base64=eyJwYXRoIjogInNjaGVkdWxlLXdha2VzLmRiIiwgImFjY291bnQiOiAiY3JldyJ9
```

Schedules that chats set before this keep waiting and still come: they are in this file, under this account. Run the command only while `channel_servers.wakes` is empty (`kirocrew config get channel_servers.wakes`). If it already names an inbox and the rows still need setup, keep that inbox: replacing it leaves what waits in it unread. Check `KIROCREW_SCHEDULES` below and the gateway log instead. "Let tools on this computer message a chat on their own" also needs at least one local MCP server with a stub: turn one on in **MCP Management** (`mcp_gateway.stub_servers`), then restart. The `KIROCREW_SCHEDULES` environment variable set to `0`, `false`, `no` or `off` turns schedules off, and this inbox with them. An LTS build ignores this setting.

### WakaTime

| Key | Description | Default |
|-----|-------------|---------|
| `wakatime.enabled` | Enable the WakaTime integration (send coding-activity heartbeats and read back stats). Requires the WAKATIME_API_KEY credential stored in the dashboard secrets vault. | false |
| `wakatime.api_base_url` | Override the WakaTime API base URL for a self-hosted, API-compatible backend (Wakapi, Hackatime). Empty uses the public WakaTime API at https://wakatime.com/api/v1. | empty |
| `wakatime.send_heartbeats` | Send a heartbeat to WakaTime after each agent turn that edited files or ran a command, so your Kiro Crew coding time shows up in WakaTime alongside your editor. Off by default: sending activity outward is a separate opt-in from reading your own stats. Requires the WakaTime integration to be enabled. Covers dashboard chat and dashboard-linked Slack threads; the other messaging channels (Telegram, Discord, Teams, WhatsApp and the rest), the task runner, subagents, installed apps, and the standalone kirocrew chat CLI each run their own turn loop and do not emit heartbeats yet. Incognito and temporary sessions never send one: they keep no record of the chat, and a heartbeat is an external record of it. | false |
| `wakatime.oauth_client_id` | WakaTime OAuth app client ID, from https://wakatime.com/apps. Required to read stats, summaries, and durations after WakaTime makes API keys write-only on 1 November 2026. The matching client secret and the user's access and refresh tokens are stored in the secrets vault, not here. Empty keeps the integration on API-key auth, which still works before the cutoff and for self-hosted backends. | empty |

### Top level

| Key | Description | Default |
|-----|-------------|---------|
| `overnight_update` | Update overnight: on the `cli.sh` managed venv, prepare a new release of the channel beside the running install and restart onto it shortly after midnight in your time zone (`timezone`, else the computer's), at most once a night, even while work runs; the chats it cut resume after the restart. `false` prepares nothing and restarts nothing. A checkout, pip and pipx only show the update. A recognized boolean spelling (such as `"false"`) is honoured; any other non-boolean value reads as off, and so does an absent key. See [Update overnight](#update-overnight) | `false` |
| `auto_update` | Retired: replaced by `overnight_update` and read by nothing. An old `false` does not turn the overnight update off. | `true` |
| `timezone` | IANA timezone name, e.g. `"America/Los_Angeles"`, or `"local"` to follow this computer's time zone wherever it travels. The default zone for cron jobs that name none, and for the agent's "now" | `""` (same as `"local"`) |
| `snapshot_dir` | Where `kirocrew snapshot` writes tarballs | `""` (`~/.kiro/crew/snapshots`) |
| `connections_ui` | Show the Connections services gallery (set false to hide it). | `true` |
| `templates.<name>.model` | Model every session on this agent template starts on, in place of the model the template's own file pins. Empty inherits that pin, so the template runs exactly as it would without this setting. A model picked for the session and a model pinned on a crew that uses the template win over it; it wins over the app and global defaults. Only the model is read: a crew sharing the template's name lends a template session nothing. A model this account cannot run is withheld like any other pin. | `""` |
| `app_updates.mode` | Whether installed apps update themselves. `off` tells you once when a newer version of an installed app is published. `on` checks every 6 hours and installs it once the app is idle, through the same steps as the Update button. An update that asks for a new permission always waits for you. Only apps installed from the App Store or a registry are updated. See [Apps](apps.md#updates-and-migration) | `"off"` |
| `apps.<name>.auto_update` | Overrides `app_updates.mode` for one app. Empty follows it, `always` updates this app automatically whatever it says, and `never` keeps the app at its installed version. | `""` |
| `market_registries` | Ids of the Kiro Space stores added as App Store sources. Only an id a store provider offers is used; the address lives in the provider's code. | `[]` |
| `registries[].name` | Human-readable registry name (e.g. 'identityservices'). | `""` |
| `registries[].repo` | Git URL of the repo containing apps (https or ssh). | `""` |
| `registries[].branch` | Git branch to read from. | `"main"` |
| `registries[].label` | Display name shown instead of the registry id (e.g. 'Community apps' for the id 'community'). DISPLAY ONLY: the id in `name` stays the identity every cache path and every installed app's `_registry` tag is keyed by, so a label change never moves an app or re-fetches an index. Empty means the id is shown as-is. Setting it HERE has no effect, for the same reason `trust` does not: this file is agent-writable, so only a build-pinned row may claim one. | `""` |
| `registries[].review` | How thoroughly the listings in this registry were reviewed before being published, which is what the UI tells the user. 'curated' means the owning team reviewed each listing; 'community' means contributors listed apps after a lighter review, so nothing here is vetted; empty (the default) makes no claim either way and renders exactly as it did before this field existed. It changes NO security posture: `trust` alone selects the credential posture for cloning, so a 'curated' registry at the untrusted index tier still clones credential-free. Setting it HERE has no effect (see `label`): only a build-pinned row may claim a tier. | `""` |
| `registries[].trust` | How much a registry's INDEX is trusted, which selects the credential posture for cloning the apps it lists. 'index' (the default) treats the index as untrusted content: every app it lists is cloned credential-free so a hostile entry cannot read a private sibling repo with this machine's git identity. 'owner' means the index is under change control the build owns, so its apps may clone with this machine's credentials. Setting it HERE has no effect: the row's own value is ignored, because this file is agent-writable and a tier read from it would not be your assertion. 'owner' is honoured only for registries the build supplies, or for a row whose repository you granted in Settings > Security (stored in the keystone registry_trust.json). A value other than 'index' on a configured registry is read as 'index'. | `"index"` |

## Running a custom speech-to-text model

Put a whisper.cpp ggml model file in the speech models folder, `models/whisper` under the Kiro Crew home (`~/.kiro/crew/models/whisper` by default). Then set `stt.model` to `custom`, `stt.custom_model_path` to the file's name, and `stt.custom_model_sha256` to its 64-character hex sha256:

```json
{
  "stt": {
    "model": "custom",
    "custom_model_path": "ggml-my-model.bin",
    "custom_model_sha256": "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"
  }
}
```

Settings → Voice does the same: pick **Custom**, then enter the file name and the SHA-256. Get the digest with `shasum -a 256 <file>` (`Get-FileHash <file> -Algorithm SHA256` on Windows).

The path must resolve to a regular file inside the models folder. A name with `..`, an absolute path elsewhere, a symlink that points out of the folder, and a built-in model's file name (`ggml-base.bin` and the like, which the built-in download replaces) are all refused, and Settings → Voice says why. Nothing is downloaded for a custom model.

The file is hashed on every load and is not used unless it matches the digest, so a file replaced in the models folder is refused rather than run. If either setting is missing or malformed, `custom` falls back to the default model with a warning.

Only whisper.cpp ggml weights work; any other file is refused. This picks a different model for the bundled recognizer, not a different recognizer.

## Environment Variables

| Variable | Purpose | Default |
|----------|---------|---------|
| `KIROCREW_HOME` | Override the config/data directory. Some folders stay under `~/.kiro` whatever it is set to (see [Folders beside the data home](../../../docs/guides/install.md#folders-beside-the-data-home)) | `~/.kiro/crew` |
| `KIROCREW_PORT` | Override the dashboard port | `5476` |
| `KIROCREW_PROJECT_DIR` | Override the agent-config/skills project directory | Auto-detected |
| `KIROCREW_WORKSPACE` | Override the workspace root. No subdirectory is appended; one surrounding quote pair is dropped and `~` is expanded. A value that is not absolute is logged and replaced by the platform default | Saved `workspace_dir`, else a platform default |
| `KIROCREW_BOOT_IMAGE` | Set to `0` for a gateway that loads each of its files on its own and opens the dashboard once everything is loaded. Starts are slower; use it when a start misbehaves and you want to rule out the fast path. Set it where the gateway is started: it is read before `~/.kiro/crew/.env` | unset |
| `KIROCREW_SCHEDULES` | Set to `0` (or `false`, `no`, `off`) to turn off the schedules a chat sets for itself: the `schedule`, `list` and `cancel` tools are not listed and nothing of it starts | on |
| `KIROCREW_SKIP_MODEL_DOWNLOAD` | Set to `1` to skip the background embedding-model download at gateway startup (tests, CI, airgapped hosts) | unset |
| `KIROCREW_EMBED_MODEL_URL` | Override HTTPS URL for the embedding-model GGUF; wins over `memory.embed_model_url` and the CDN default | unset |
| `KIROCREW_EMBED_MODEL_PATH` | Absolute path to a local GGUF to use instead of the bundled model; wins over `memory.embed_model_path` and suppresses the default download entirely. A model set only here is never recorded, so it keeps last-token pooling; setting `memory.embed_model_path` to the same file (or applying it in the dashboard) records it with the pooling its GGUF declares | unset |
| `KIROCREW_CC_PERMISSION_MODE` | Set to `auto` to start every Claude Code session with Claude's own classifier as its permission mode. Kiro Crew writes it to the session's settings file and, because Claude drops it there, switches a session that starts in `default` to `auto` with `session/set_mode` before its first prompt. A session already in `auto` needs no write. Kiro Crew keeps an inherited asking or narrower mode such as `plan` with a warning. It also keeps an inherited `acceptEdits`, and a `bypassPermissions` while `KIROCREW_CC_PIN_INHERITED_MODE` is off, logs a warning saying so, and writes a `mode_change:claude_auto` security event with outcome `kept_inherited_mode`; with that setting on, a session that carries Kiro Crew's tools and starts in `bypassPermissions` is moved to `default` first, so it can then be switched to `auto`. If the adapter does not report the current mode, Kiro Crew keeps it with a warning rather than replacing an unconfirmed mode. If the adapter refuses or does not offer `auto`, a warning is logged and the session keeps asking, and if it does not answer in time, Kiro Crew moves the session back to asking and stops it if that fails. A session whose folder has a `.claude/settings.local.json` that Kiro Crew does not own (the one another open Kiro Crew chat wrote there, unedited, does not count, unless Kiro Crew could not build its file protection rules or they are too long for the command line this chat's settings go on) is not switched to `auto`, and its chat says why: Kiro Crew either leaves that file out and keeps its tools in asking mode (one that starts or resumes in `acceptEdits` keeps that mode), or, when the folder's project settings stop it doing that safely, runs the session without Kiro Crew's tools, in asking mode as well if it starts or resumes in `default`; one that starts or resumes in another mode, or whose mode is not reported, keeps it as described above, without that chat notice, and `KIROCREW_CC_PIN_INHERITED_MODE` does not move it, because it has none of Kiro Crew's tools. An enterprise policy whose `approval_modes` rule does not allow `trust` keeps every session asking: Kiro Crew does not switch it to `auto`, logs a warning and records the refusal in the security event log, and a session already in `auto`, `acceptEdits` or `bypassPermissions` when such a policy is installed is stopped with its process tree, and Kiro Crew then records each of its unasked calls that has no record yet as `interrupted_by_policy`; if that session's event loop is closed or not running, Kiro Crew records the denial, writes no `interrupted_by_policy` records on that path and kills the session's processes from the installing thread: on Linux and macOS its process group, which holds Claude Code and the tool processes still in that group, when the session's recorded start identity vouches for it, and then its root process; on Windows only its root process; anything else is left to the runtime reapers; a stop queued for an older process does not touch its replacement. A denial that lands during a verdict wait owns that stop, so the pre-prompt restore sends no mode request and writes no duplicate audit. The next prompt starts a fresh session that keeps asking. While such a policy is still being installed, Kiro Crew waits for it before deciding. Only the exact value `auto` takes effect; anything else logs a warning and seeds nothing. Audit caveat: a call the classifier approves asks nothing, so it runs without Kiro Crew's tool-call hook and without a permission-decision record; Kiro Crew writes a `tool_invocation` security event log record for it after the call has finished (outcome `auto_approved`), or, when a stop ends the call first, after that stop with outcome `interrupted_by_policy`; these records describe the call but do not gate it, and their event-loop call sites submit off-loop so first-use log initialization cannot block ACP. A frame still unread in the pipe when the stop lands is outside the snapshot: an already observed call may be labelled `interrupted_by_policy`, while a call not yet observed gets no row. The record names what approved the call: Claude's classifier for a session Claude confirmed in `auto`, the mode itself for one that runs in `bypassPermissions` or for a file edit in `acceptEdits`, and no approver for any other call in `acceptEdits` or for an unasked call of a session that kept asking. If Claude puts the session in `acceptEdits` during startup instead (a model without Auto mode support), Kiro Crew moves it back to asking before the first prompt and stops the session if that fails. If a settled requested-`auto` session later reports `acceptEdits` or `bypassPermissions`, which it never asked for, or reports `auto` after Kiro Crew withdrew it, while the policy does not permit Trust, or in a session that left a foreign `.claude/settings.local.json` out and is held to asking mode as above, Kiro Crew stops its captured process tree from the existing reader before an agent-started turn can dispatch a tool; it sends no live restore request from that reader. Any other settled `auto`, such as the end of a plan-mode cycle whose plan is approved with Claude Code's "use auto mode" option, keeps the session running. `auto` is applied when a session starts only: when Kiro Crew switches a running session's model, it moves the session to asking first, and the session keeps asking (Default mode) unless a plan is approved with Claude Code's "use auto mode" option. Other backends ignore it | unset |
| `KIROCREW_CC_PIN_INHERITED_MODE` | Set to `1` (or `true`, `yes`, `on`) to move a Claude Code session that carries Kiro Crew's tools out of `auto` or `bypassPermissions` when Kiro Crew did not ask for that mode, for example when your own `~/.claude` settings name `defaultMode: auto` or a resumed conversation was left in it. The session is moved to `default` before its first prompt, on new and resumed sessions (claude-agent-acp 0.84.0 or newer), so each call Claude's own rules and defaults do not settle comes to Kiro Crew for approval. A session whose mode the adapter does not report is moved too, and a session the move fails on is stopped. A session that asked for `auto` through `KIROCREW_CC_PERMISSION_MODE` still ends in `auto` where the adapter offers it: one that starts there keeps it, and one this setting moves to `default` is then switched to `auto` if its session lists `auto` as available; otherwise it keeps `default` and a warning is logged. Off by default; any other value leaves it off, and a value that is not `0`, `false`, `no` or `off` logs a warning. Other backends ignore it | unset |
| `KIROCREW_STT_THREADS` | Decode threads for the local speech model in this process: `auto` or a whole number. Wins over `stt.threads`. An unusable value is logged once and ignored, leaving `stt.threads` in force. Read when the model loads, so changing it needs a gateway restart | unset |
| `KIROCREW_HEARTBEAT_TASKS` | Set to `0` (or `false`, `no`) to start no agent turn for the tasks in the workspace's `HEARTBEAT.md`, for a gateway where every turn must be started by a person. The heartbeat's upkeep still runs: memory backup, search index rebuild, history and security event log retention, and idle-session consolidation. The tasks stay in the file and run once the gateway is started without it (any other value leaves tasks on); the gateway logs at start that they are off. Read from the gateway's own environment, so set it where Kiro Crew is started | unset (tasks run) |
| `KIROCREW_SKIP_APP_STORE_FETCH` | Set to `1` to keep the app store off the network: the listing shows the bundled app list and does not fetch the published catalog (tests, CI, airgapped hosts). Installing an app still needs the network | unset |
| `KIROCREW_RELAY_LEASE_HOSTS` | Extra relay lease service hosts `tunnel.relay_lease_url` may name, beside the built-in Kiro ones: exact host names, comma-separated, such as `lease.example.com`. No wildcard, scheme, port or path; the URL itself must use https on the default port. Read once from the process environment, when the relay client first loads, so set it where Kiro Crew is started and restart to change it; no Settings field or `kirocrew config set` key can add a host | unset |

Use a dedicated directory for `KIROCREW_HOME`. Startup applies owner-only
permissions or an owner-only Windows ACL to the data home, including homes that
use only named stores. A deliberately group-shared directory will have those
permissions tightened. This is shared data-home hardening and affects V1 as well
as V2 installations. On Windows the gateway does not start on a `KIROCREW_HOME`
folder another account owns, and says so: move your data to a new folder your own
account created, copying only files you trust. The folder's owner-only ACL reaches
only files created in it later, so startup on Windows also repairs the ACL of the
policy, consent and settings files already in it that your account owns. A file
there that another account owns is left as it is; the gateway log and
`kirocrew doctor` name it, with the same advice. Create a relocated home empty,
or let Kiro Crew create it.

`kirocrew service install` writes the `KIROCREW_HOME` it is run with into the
service, so the service runs the same data home rather than a new, empty one in
`~/.kiro/crew`. Run it from a shell that has the value you want.

### Trusted front

For a deployment that runs its own sign-in service in front of the gateway: an
identity-aware reverse proxy, or a web backend that already holds the person's
session. These variables give that front a port of its own. The feature is off by
default: with no mode set, no port is opened and the gateway behaves exactly as it
does without these variables. They are read from the
gateway's own environment when it starts, so set them where Kiro Crew is started
and restart to change them; no Settings field or `kirocrew config set` key sets
them.

| Variable | Purpose | Default |
|----------|---------|---------|
| `KIROCREW_TRUSTED_FRONT_MODE` | `off` or `signed`, written exactly so, in lower case with no spaces. Any other value is logged and read as `off`. An LTS build ignores it | unset (`off`) |
| `KIROCREW_TRUSTED_FRONT_PORT` | The port the front connects to, 1024 to 65535. Required when the mode is `signed`, except on an LTS build, which ignores the mode and reads no port. It must differ from the gateway's own port, `dashboard.entry_port` and the SSM listener's port. A value that cannot be served stops the gateway's start and says why | unset |
| `KIROCREW_TRUSTED_FRONT_BIND` | The one address the port binds, a loopback address. Unset binds `127.0.0.1` and `::1`. Any other address stops the start. `KIROCREW_BIND` does not change this port | unset (loopback) |
| `KIROCREW_TRUSTED_FRONT_OWNER_SUBJECT` | What your front calls you, the owner. It must match the name in the front's credential exactly, letter case included. Unset, the port lets nobody in | unset |
| `KIROCREW_TRUSTED_FRONT_ORIGINS` | The web addresses your front shows the dashboard on, comma-separated, such as `https://crew.example.com`. Pages from these addresses may send changes and open live connections through the port. Not trusted on the gateway's own port. Write each as a scheme, a host in plain ASCII letters and a port, with nothing after them. An address ending in `.apps.localhost` cannot be listed: those are your apps' own addresses. Neither can one that starts with `kcr-` under `localhost` | unset |

The front sends a credential with each request, and a verifier that an edition of
Kiro Crew supplies checks it. The port lets in the person the credential names, when
that is exactly the owner subject, as the owner. They can use the dashboard as you do,
Settings included, except channel settings, which are read-only there as for every
remote session, but never as someone at this computer: the secrets vault, the
reveal of a hidden value, Kiro memory and the local sign-in routes stay closed,
Remote Control cannot be turned off, and no entry grant can be made. No dashboard token, cookie or local secret is read there, and
signing out is your front's job: the port has no Kiro Crew session to end.

A live connection ends when the credential expires, or
after 15 minutes when it has no expiry, and the page connects again. The public
build's verifier checks nothing, so there the port lets nobody in.

Any program on this computer can connect to the port, including commands your
agents run and app backends. A request without a credential the verifier accepts
is refused, whatever else it says.

A backend with no browser can call the Crew API (`/v1`) through the port too. It
has four things to take care of:

- **Send the credential where the verifier looks.** The verifier names the request
  headers it reads. The Crew API clients send their token only as
  `Authorization: Bearer`, so for a verifier that reads another header, set that
  header yourself.
- **Send an `Origin`.** Every request that changes something needs an `Origin` header
  that names one of the addresses in `KIROCREW_TRUSTED_FRONT_ORIGINS`. When there is no
  `Origin`, the port checks the address in `Referer` instead. With neither, the answer
  is 403, whatever the credential.
- **Renew the credential early.** Get a new one before the old one expires. An expired
  credential is answered with 403 `trusted_front_refused`, not 401, and so is every
  other credential the port does not accept. On that answer, get a new credential and
  try once more. If it is still 403, stop: a new credential does not help.
- **Run long turns in the background.** Send `background: true` in the
  `POST /v1/responses` body and leave `stream` out: the two together are refused with
  422. The answer comes once the turn has started. Read the result with
  `GET /v1/responses/{id}`, again until `status` is no longer `queued` or
  `in_progress`. Without `background`, the turn is cancelled when its connection
  closes. The port closes it when the credential expires, or after 15 minutes when it
  has no expiry.

What the port refuses, and why a request on it never counts as coming from this
computer, is in
[Dashboard token authentication](../../../docs/system-specs/modules/dashboard-token-auth.md#trusted-front-port-a-front-that-authenticates-the-person-itself).

### Timezone

The `timezone` key affects these:

- the `[CURRENT DATE]` line injected into every LLM prompt, so "today" is not
  ambiguous on a host whose system clock is UTC. The line names the zone in full
  (`18:26 PST (America/Los_Angeles)`), so an abbreviation two zones share, such
  as `CST`, still says which one it is
- cron schedule display (`kirocrew cron list`, the Slack Home Tab)
- `skip_dates` evaluation for cron jobs
- the days usage is counted in: the Usage tab's daily figures, `kirocrew usage`
  and the once-a-day credit spike notice

A per-job `timezone` on a cron job wins over this global value.

## Updates

### When the gateway checks

The gateway checks for a newer release when it starts (its own restarts
included), every 12 hours, and once each night just after midnight; again every
five minutes after a preparation that was interrupted. Depending on the install,
the check is a `git fetch` or a release-feed fetch. Docker and the desktop app's
bundled gateway skip it (see below).

Nothing about an update opens by itself: no dialog, no overlay, no notification.
An available update shows as the update button on the top bar, the dot on the
Settings > About tab, and the update section on the About page.

### Update overnight

**Update overnight** (`overnight_update`, off by default) brings a waiting update
in for you at night once you turn it on in Settings > About:

- With it on, the `cli.sh` managed venv builds a new release of its channel
  beside the live install while turns keep running; nothing the running gateway
  loads from is changed.
- Shortly after 00:00 in your time zone, the gateway restarts onto that build.
  Your time zone is the `timezone` setting, or the computer's when that is not
  set or does not name a zone. Each computer waits a few minutes past midnight of
  its own (up to 20), so they do not all check at once.
- It restarts at its time even while work is running, and waits for nothing: the
  restart cuts what is running and records it. After the restart, every chat that
  had a running turn picks up where it stopped, in the order those turns started;
  one that was waiting on an approval asks again. A chat whose turn failed earlier
  because an update removed the version the gateway ran from (the "was removed,
  so it cannot start an agent" card) picks up too. YOLO and chat trust come back
  on every chat, and every other open chat reopens with its history. A turn in a
  Slack or other channel thread that you have not opened in the dashboard, a
  workflow run and a script cron run are cut and not picked up again.
- It restarts onto an update at most once a night. A gateway started by a
  service or the `kirocrew` launcher may restart once before that, on the same
  version, so the update can be prepared. If a restart came back on the old version,
  one note in the bell says so, and the next night tries it again; you can also
  restart yourself or update from Settings > About.
- A night that finds nothing waiting looks again every 15 minutes until 06:00,
  so an update installed later that night (by Builder Toolbox, say) still comes
  in that night. These looks read what is installed and run no update check.
- A computer asleep through the whole night skips that night.

Turn it on or off with the **Update overnight** switch on the About page,
`kirocrew config set overnight_update true` (or `false`), or **Developer →
Config**. Off, a build is not prepared and nothing restarts; updates wait for
your own restart. Your choice is kept across restarts and updates.

The setting replaced `auto_update`. An old `auto_update` value does not carry
over in either direction: every install starts with the overnight update off,
and only `overnight_update` set to `true` turns it on. `auto_update` is still
read without error, and does nothing.

Only an update of the same channel from the official update source is brought in
overnight. A checkout, a policy update command, pip and pipx replace the tree the
running gateway serves from, so they are never applied while it runs, overnight
included. **Update** ("Update when I restart") sets the update to apply at the
next start, before the gateway serves anything; if that apply fails, the old
version starts and the dashboard shows why. You can also run `kirocrew update`
and restart yourself. Clicking **Restart** while work is running (a turn, a
background job, a queued message, an approval card, or a chat you typed into
within 15 minutes) shows what is running and asks before it restarts anyway;
declining just cancels.

On a Linux host where the `kirocrew-userns` AppArmor profile is attached to one
version's launcher only, the gateway does not prepare an update by itself: it
posts a notice to run `kirocrew update` and then `kirocrew service install`,
which re-attaches the profile. Where the directory holding the install is owned
by the service's account and writable by no other, `kirocrew service install`
attaches the profile to every version's launcher, and updates prepare on their
own.

If an update removes the dashboard bundle from under the running gateway (a
terminal-run installer, for example), the gateway keeps serving on its loaded
code. The dashboard then serves its fallback page, the log carries a CRITICAL
line, and the update button says to restart. See the
[stale-asset watchdog](../../../docs/system-specs/modules/slack-gateway.md) in the
gateway spec.

### What each install does

A security policy that names update commands replaces everything in this
section: its commands then check and apply on every install shape except
Windows, where they never run and the gateway does not update itself. See the
[governance spec](../../../docs/system-specs/modules/governance.md#update-pins-updates--policy-only).

A security policy can also turn unattended installs off with
`"unattended_apply": false` in its `updates` block. The gateway then never
prepares an update by itself, whatever `overnight_update` says: it still checks
and shows the update button, and Update sets the update to apply at the next
start. A policy minimum version still prepares a mandatory update.

| Install | With `overnight_update` on |
|---|---|
| Git or source checkout (any OS) | Shows the update. **Update** applies it at the next start |
| The `cli.sh` managed venv (macOS, Linux) | Prepares it beside the running install and restarts onto it overnight |
| pipx (what `cli.sh` uses when pipx is on `PATH`) or plain `pip` | Shows the update only |
| Docker | Neither checks nor prepares. The About page says to pull a newer image |
| The gateway bundled in the desktop app | Neither. The app's own updater owns it, reads the same switch, and installs overnight on macOS, Windows (an install for all users, or an update that could not be unpacked beforehand, shows the installer's progress window) and a Linux AppImage; a .deb or .rpm installs on your next quit |

**Update** on a checkout applies, at the next start, when the tip of its branch
carries a newer `__version__` than the running code, and then hard-resets to that
tip. It does not apply over local changes, local commits or untracked files
the update would overwrite. Below a policy minimum version, a primary-branch
checkout shows the update button; it is not reset by itself. When the floor is
pinned above the newest available build, or the checkout has diverged (local
commits a reset would discard), the gateway refreshes the update button instead.

### Updating by hand

Updating by hand never restarts a running gateway, so finish with
`kirocrew restart`:

- **Git checkout, `cli.sh` managed venv or pipx:** run `kirocrew update`, then
  `kirocrew restart`. On pipx it re-runs the installer, which replaces the pipx
  install.
- **`uv tool`:** run `uv tool upgrade kirocrew`, then `kirocrew restart`. The
  tool keeps the channel index it was installed with.
- **Plain `pip`:** in the same environment, install the channel's current wheel
  by URL with its `#sha256=` (Kiro Crew is not on PyPI, and a pip index lookup
  can pick an unrelated PyPI project of that name; see
  [Installing a published wheel with pip](../../../docs/guides/install.md#installing-a-published-wheel-with-pip)),
  then `kirocrew restart`. Here `kirocrew update` installs a separate copy
  instead of upgrading that environment.

`kirocrew --version` prints the version installed on disk. The About page shows
the version the running gateway serves.

### Hiding the update button

**Remind me about updates** on the About page (`dashboard.update_reminders`, on
by default) decides whether the top bar (and, on a phone, the chat page's menu)
shows the update button. It does not change whether an update is installed;
that is `overnight_update`. The About page still shows that an update exists,
with every update action, and its tab keeps its dot. An update the install
requires (it is below the minimum version) shows the button whatever the switch
says. Set it with `kirocrew config set dashboard.update_reminders false` too.

### What can still update a host with `overnight_update` off

- **A policy minimum version.** An administrator can set `min_version` in the
  `updates` block of `security_policy.json`. On an install whose gateway prepares
  updates itself (the managed venv), a gateway below that version prepares the
  update even with `overnight_update` off; it does not restart for it. The scope
  per install is in the
  [governance spec](../../../docs/system-specs/modules/governance.md#update-pins-updates--policy-only).
  On Linux, Kiro Crew creates this file in the data home when there is none. The
  created file sets nothing and says so; edit or replace it to set a policy, then
  restart Kiro Crew.
- **Your own Update or restart.** Update and Restart on the About page, and
  `kirocrew update`, work whatever the switch says.

An edition can hand updates to a package manager, through policy
`check_command` / `apply_command` or a packaged app marker's `checkCommand` /
`updateCommand`. While its updates are on, a pause set in that package manager
holds only if the edition's check command honours it; see
[externally managed installs](../../../docs/build/desktop-app.md#externally-managed-installs-repackagers).

## Credentials

`~/.kiro/crew/.env` holds messaging-channel credentials and the owner ID. For
Slack:

```
SLACK_APP_TOKEN=xapp-...
SLACK_BOT_TOKEN=xoxb-...
KIROCREW_OWNER_ID=UXXXXXXXX
```

Save `.env` as UTF-8. A UTF-8 byte-order mark is fine and is kept when Kiro
Crew rewrites the file. A file saved as UTF-16 or UTF-32 (PowerShell's default
`>` / `Out-File`) is not read: every credential in it reads as unset, the log
warns once, and a dashboard channel save answers 409 until the file is re-saved
as UTF-8. A file holding bytes that neither UTF-8 nor the system code page can
decode is read as empty too: every credential in it reads as unset and the log
warns once, naming the file. The gateway, a session start and `kirocrew doctor`
still run, and Kiro Crew never rewrites a file it could not decode.

To add directories to the `PATH` the agent's shell starts with, put a `PATH` line
in the same file. List only the directories to add, as absolute paths separated the
way `PATH` is on your platform (`:` on macOS and Linux, `;` on Windows):

```
PATH=/opt/tools/bin:/opt/other-tools/bin
```

They are appended behind the `PATH` the gateway already has, so a directory here
can supply a tool the gateway cannot find but never replaces one it can. `~`
expands; `$HOME` and other shell syntax do not, and an entry that is not an
absolute directory is dropped with a warning in the log. Restart the gateway after
editing the file.

A variable the gateway already inherits (from your login shell, the desktop app,
a service unit or a container) wins over the same key in `.env`. The `.env` line
does not reach the processes the gateway starts, and the log warns once, naming
the key but not either value. A `secret://` line is not compared. Unset the
variable where it comes from, then stop and start the gateway.

Kiro Crew sets a few variables itself at startup, such as a CA bundle in
`SSL_CERT_FILE` when Python has no default CA file. A `.env` line for one of
those never takes effect and is named the same way; set the variable in the
environment that starts the gateway instead, where Kiro Crew keeps it.

An in-app restart keeps the environment of the process it replaces, including the
`.env` values that process loaded, so a `.env` edit only takes effect after the
gateway is stopped and started; until then the same warning names the edited key.

## Denied Commands

The built-in destructive-command deny rules are enforced at Kiro Crew's own
PreToolUse gate, and every one ships **off**: it refuses nothing until you turn
it on. They are configurable from Settings → Security: you can turn individual
rules on and off, turn them all off, or add your own patterns, which apply as
soon as you add them. See
[Blocked commands](blocked-commands.md#adjusting-the-rules).

That on/off state is **not** stored in `config.json`. It lives in a trust-root
file the agent itself cannot read or write, which is what makes the ceiling
un-disableable by the agent. An enterprise security policy can force-pin the
rules so they cannot be opted out of at all.

## File Locations

| Path | Purpose |
|------|---------|
| `~/.kiro/crew/config.json` | Main config |
| `~/.kiro/crew/config.local.json` | Local overrides that win over `config.json` |
| `~/.kiro/crew/.env` | Slack credentials |
| `~/.kiro/crew/skills/` | User skills |
| `~/.kiro/crew/cron-store/crons.json` | Scheduled jobs (moved from `~/.kiro/crew/crons.json` the first time Kiro Crew 0.15 or later starts or changes a job) |
| `~/.kiro/crew/hooks.json` | Script hooks |
| `~/.kiro/crew/lessons.jsonl` | Learned corrections |
| `~/.kiro/crew/notifications.jsonl` | Notification history |
| `~/.kiro/crew/config-history/` | Earlier versions of `config.json`, and the 20 newest files that were replaced without ever being in effect or could not be copied, readable only by you. They can hold secrets: a key you remove from `config.json` stays in the earlier versions until those are deleted, with no fixed end. To clear it now, save `config.json` without it first, and apply the edit if Settings → Security holds it for review; then delete the files inside this folder, and `config.json.bak` beside `config.json`, yourself; you can then no longer go back to those versions. Also revoke the key where you got it. `kirocrew config restore` lists them and puts one back. When a script or an editor takes half of your Bots or more out of the settings, a notification leads to **Settings → Security**, where **Put back** does the same for the version from just before, and **Undo** right after it takes that back. Every version of the last 24 hours stays, and so do the 20 newest; only when you save more than 200 in a day do some of today's go, short-lived ones first. Of all others at most 37 stay: the 10 newest of them, the 10 newest that were in effect for 10 minutes or longer, the longest-lived between two of those, and the last of each of the 7 newest days. New and older ones do not take each other's places. A restore prunes too: it can delete older versions that its list still showed, but never the one it puts back or the one it replaces |
| `~/.kiro/crew/notification_dnd.json` | Do not disturb for the whole install (Settings → Notifications): when a timed one ends, or that it stays on until turned off |
| `~/.kiro/crew/notification_bot_rules.json` | The rules your answers on Bots' notes made, and the last two answers for each Bot and source (Settings → Notifications). Kiro Crew writes it when you answer a note or press Undo |
| `~/.kiro/crew/models/` | Embedding model, downloaded in the background at startup |
| `~/.kiro/crew/history/` | Chat history (JSONL) |
| `~/.kiro/crew/workspace/memory/` | Memory files (default store) |
| `~/.kiro/crew/memory_index.db` | Full-text search index (default store) |
| `~/.kiro/crew/memory.db` | Semantic, episodic and lesson memory (default store) |
| `~/.kiro/crew/memory_stores/<store>/` | A managed store (`<store>` is its name, also its `store_id`): one member’s SQLite learning database and manual context files |
| `~/.kiro/crew/session_map.json` | Session resume mapping |
| `~/.kiro/crew/snapshots/` | Default output of `kirocrew snapshot` |
| `~/.kiro/crew/mcp.json` | The dashboard's own MCP server list; add or change servers under MCP Servers, not by hand. A server here wins over one with the same name in `~/.kiro/settings/mcp.json` |
| `~/.kiro/agents/kirocrew.json` | Installed agent config, rebuilt on every gateway start; add MCP servers under MCP Servers, not here |
| `~/.kiro/settings/mcp.json` | Kiro's shared MCP server list, also used by Kiro CLI and the Kiro IDE; Kiro Crew loads these servers too |
