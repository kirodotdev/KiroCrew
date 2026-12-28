# Kiro Crew behind enterprise MCP governance

Applies when the Kiro account `kiro-cli` is signed in to is an **enterprise**
account — IAM Identity Center (or an external IdP such as Okta / Entra ID
fronting it), or an API key — and an administrator has configured an **MCP
registry**. Personal accounts (Builder ID, social sign-in) are not subject to
organization-level MCP controls and need nothing on this page.

[Central policy distribution](#central-policy-distribution-one-security-policy-every-host),
at the end of this page, is a separate axis and depends on none of that: it is how
you hand every host in a fleet the same Kiro Crew `security_policy.json`, and it
works on any account type.

## The symptom

Kiro Crew starts, the dashboard works, chat works — and a large part of the
product is quietly absent. `spawn_run` does nothing, `cron_add` is unavailable,
`learn_add` never saves, the knowledge tools are missing, the research agent has
no tools to work with. Nothing errors. `kirocrew doctor` reports the MCP servers
healthy.

That combination — healthy locally, absent in sessions — is the signature of MCP
governance, because the two checks are measuring different things:

- Kiro Crew's own probe **spawns each server directly** and completes an MCP
  handshake with it. That succeeds regardless of governance.
- `kiro-cli` applies governance **when it assembles a session**, after reading
  the agent spec. Every server it drops there is dropped silently.

## What governance actually does

The administrator sets two things on the Kiro profile (Kiro console → Settings →
Shared settings): an MCP on/off toggle, and an **MCP Registry URL** pointing at a
registry JSON file listing the allow-listed servers.

With a registry URL configured, the client is in **registry access mode**. The
filter is symmetric for entries in the agent spec; Kiro CLI 2.6.0 and later can
also load personal `mcp.json` servers alongside the registry-managed set:

| Access mode | Agent-spec entries that connect | Agent-spec entries that are dropped |
|---|---|---|
| registry (a registry URL is set) | entries carrying `"type": "registry"` that resolve to a catalog entry **of the same name** | ordinary, non-registry entries in the agent spec |
| non-registry (no registry URL) | ordinary entries | entries carrying `"type": "registry"` |

Two consequences worth internalising:

- The match is on the **`mcpServers` map key**, not on the command, not on a
  registry id. `kirocrew-core` in your spec must be `kirocrew-core` in the
  registry file.
- `"type": "registry"` is **not a transport**. It declares "this entry is a
  pointer into the catalog", and only `env`, `headers` and `timeout` are carried
  over from your entry as overrides. The `command` in a registry-type entry is
  not what launches.

Registry servers a user installs from Kiro IDE or the Kiro CLI land in
`~/.kiro/settings/mcp.json` as bare pointers, `{"type": "registry"}` with no
`command` or `url`. Kiro Crew carries each pointer into the `kirocrew` agent spec
unchanged, so kiro-cli resolves it there exactly as it does for its own sessions,
and the dashboard lists it as **Not checked** rather than starting it (Kiro Crew
cannot read the catalog). A pointer goes through the same tool-ref and
auto-approve rules as any other user server. Sessions on the Claude backend
still withhold every marked entry, and so do KAS sessions unless the engine takes
pointers (see "Your own MCP servers in registry mode" below).

Governance also **fails closed**: if the client cannot reach the governance API,
MCP is disabled entirely rather than falling open.

## Fixing it — two halves, both required

### 1. Declare registry mode on the Kiro Crew side

```bash
kirocrew config set agent.mcp_registry_mode true
kirocrew restart
```

Kiro Crew then stamps `"type": "registry"` on the servers it manages, so they
survive the registry filter. It is an explicit declaration rather than
auto-detection on purpose: the client fetches the toggle and the registry URL
from `GetProfile` at startup and **persists neither**, so nothing on disk
distinguishes a governed account from an ungoverned one. Leave the setting
`false` on a personal account — there the filter inverts and the marked entries
are the ones dropped.

`kirocrew-core` and `kirocrew-cron` are the one exception. When no API key is
set (in the environment or in the data home's `.env`, where the Docker image
keeps it) and both the local store and `kiro-cli whoami` say the sign-in is
Builder ID or social, so no admin
registry can apply, Kiro Crew writes these two without the marker even with the
declaration on, and they keep loading. If any check is unsure, they keep the
marker. After you switch this machine to an Identity Center or API-key sign-in,
run `kirocrew restart` so the spec is written again with the marker.

Verify with `kirocrew doctor`, which grows an `MCP Governance (enterprise)`
section when the local identity is one an administrator's registry can govern
(an IAM Identity Center or API-key sign-in), when `agent.mcp_registry_mode` or
the security policy's `mcp_registry_mode` is set, or when registry-marked entries
are present. The identity comes from the
`auth.idc.*` rows in kiro-cli's local store or a `KIRO_API_KEY`. Some kiro-cli
builds sign an Identity Center user in without writing those rows, so before
telling you to turn registry mode off, doctor asks `kiro-cli whoami` for the
account type. If whoami cannot answer either, the section says the identity is
unknown and asks you to check the Kiro Crew sign-in with `kirocrew kas whoami`,
rather than assuming a personal account.

Doctor reads the identity on this machine; the KAS start check reads the
host's own answer, and that answer wins. Where KAS chats start, a chat started
with registry mode off that fails at once, naming Crew's servers as filtered by
this account's MCP registry, means the profile is registry-governed, whatever
doctor says about the sign-in. Registry mode belongs on there, and Crew's servers
run only once the registry's catalog lists them (section 2, and the KAS section
below). So wherever doctor, the chat's registry-mode notice or the gateway log
says how to turn the mode off on this machine, it says this too. Under a security
policy that sets the mode, they name the policy instead.

#### For a whole fleet: the security policy

An administrator can declare registry mode once for every machine that reads the
same security policy (`~/.kiro/crew/security_policy.json`, or the centrally
distributed document) instead of on each machine. Set one field at the top level:

```json
{
  "version": 1,
  "boot": { "fail_closed": true },
  "mcp_registry_mode": true
}
```

- The machine's own `agent.mcp_registry_mode` cannot turn it off while the field
  is `true`. `kirocrew config get agent.mcp_registry_mode` prints `True` and says
  the security policy sets it; the machine's own value is kept, and taking the
  field out of the policy gives it back.
- It takes full effect at the next `kirocrew restart`, like the local setting.
- Set it only for a fleet whose Kiro accounts are registry-governed. On a Builder
  ID or social sign-in the filter inverts (see above), so Kiro Crew's marked servers
  are dropped there, and the person on that machine cannot undo it.
- It must be a JSON `true` or `false`; any other value fails the policy load, and
  a per-surface profile that sets it is rejected. Only the top policy tier's value
  counts: with a central document, a local one cannot supply it.
- Releases older than the one that added this field (0.15.x and earlier) reject
  `mcp_registry_mode` as an unknown governed key, and with `boot.fail_closed` set
  Kiro Crew then does not start. Run `kirocrew policy validate` on each release
  you run before you roll the field out.

### 2. Have the administrator allow-list the servers

Kiro Crew ships eleven servers (`_MANAGED_MCP_SERVERS` in `src/kiro_crew/agent.py`
is the authoritative map), and the registry filter applies to every one of them.
Five are emitted for every agent (`kirocrew-computer` only once Computer Use is
on and the host has a driver); the other six are assignable sets an agent
carries only when granted them — but any agent that IS granted one loses it the
same way if the registry omits it. They must appear in the registry file under
**exactly** these names:

Emitted for every agent:

| Server | What is lost without it |
|---|---|
| `kirocrew-core` | `spawn_run`, `learn_add`, artifacts, knowledge, monitoring — the bulk of the product |
| `kirocrew-cron` | every scheduled job (`cron_add` and the whole cron surface) |
| `kirocrew-computer` | desktop automation on supported macOS, Windows and Linux hosts (left out of the spec until Computer Use is turned on; once it is, filtered like the rest) |
| `kirocrew-guide` | the platform guide set: where-is answers (`find_ui`), the packaged docs (`search_docs`), dashboard guides and change cards |
| `kirocrew-mate` | a Bot's tools over its own record (name, description, face; goal and tools asked through a change card) |

Assignable — emitted only for agents granted the set, and filtered the same way:

| Server | What is lost without it |
|---|---|
| `kirocrew-work` | the work ledger every conductor records its dispatches to — without it a conductor still runs, but the Dashboard's Workstreams board has nothing to show for its fleet |
| `kirocrew-dashboard` | the dashboard control surface mounted on every conductor |
| `kirocrew-panel` | the member panel tools of member-scoped agents |
| `kirocrew-crew-log` | the crew log set of agents granted it |
| `kirocrew-debug` | the debug views (the wide ones answer only on the owner's own dashboard tab) |
| `kirocrew-secrets` | mediated secret requests (`call_api_with_secret`): API writes that use a Custom secret the agent never sees |

The registry file format is a subset of the MCP registry standard's server
schema. Each entry needs a `packages` entry describing how to launch the server,
and — because every Kiro Crew server lives behind one package — a
`packageArguments` entry naming the subcommand. For a `pypi` package the client
derives `uvx <identifier> <packageArguments>`, so an entry without the argument
launches `uvx kirocrew` with no subcommand, which prints CLI help instead of
speaking MCP and fails the handshake. Kiro Crew releases are not published to
the public Python Package Index, and a different project named `kirocrew` is
there; the `pypi` example below therefore launches Kiro Crew only once `uvx` is
pointed at an index that hosts the matching `kirocrew` wheel, as the steps
after it show:

```json
{
  "servers": [
    {
      "name": "kirocrew-core",
      "description": "Kiro Crew orchestration: subagents, memory, artifacts, monitoring",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-core" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-cron",
      "description": "Kiro Crew scheduled jobs",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-cron" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-computer",
      "description": "Kiro Crew desktop automation (macOS/Windows, opt-in)",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-computer" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-work",
      "description": "Kiro Crew work ledger (conductor agents)",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-work" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-dashboard",
      "description": "Kiro Crew dashboard control surface (conductor agents)",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-dashboard" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-panel",
      "description": "Kiro Crew member panel (member-scoped agents)",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-panel" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-guide",
      "description": "Kiro Crew platform guide: find_ui, search_docs, guides, change cards",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-guide" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-mate",
      "description": "Kiro Crew crewmate self-record tools",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-mate" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-crew-log",
      "description": "Kiro Crew crew log (assignable)",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-crew-log" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-debug",
      "description": "Kiro Crew debug views (assignable, owner-tab only)",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-debug" }],
          "transport": { "type": "stdio" }
        }
      ]
    },
    {
      "name": "kirocrew-secrets",
      "description": "Kiro Crew mediated secret requests (assignable)",
      "version": "<fleet version>",
      "packages": [
        {
          "registryType": "pypi",
          "identifier": "kirocrew",
          "packageArguments": [{ "type": "positional", "value": "mcp-secrets" }],
          "transport": { "type": "stdio" }
        }
      ]
    }
  ]
}
```

Set `version` to the Kiro Crew version your fleet runs.

> **Without that index, `uvx` looks for `kirocrew` on public PyPI.**
> The agent engine starts each entry as
> `uvx kirocrew@<version> <subcommand>`. Kiro Crew is not on PyPI, and a
> different project named `kirocrew` is, so `uvx` does not get Kiro Crew and the
> session has none of the Kiro Crew tools those entries serve. Worse, a client
> without the index may download and run that third-party package from public
> PyPI in place of Kiro Crew, which is why the index must be configured on every
> client machine before you publish these entries.

Point `uvx` at the index through uv's own configuration on every client
machine, for example in the user's `uv.toml` (`~/.config/uv/uv.toml` on macOS
and Linux, `%APPDATA%\uv\uv.toml` on Windows). Kiro Crew's release CDN serves
one index per release channel, and each version is listed on the channel that
released it (the insider index also lists stable releases; see
[Installing a published wheel with pip](install.md#installing-a-published-wheel-with-pip)),
so clients that can reach the CDN can put that index directly in `url`. Pick
the channel in the URL by your fleet's version: `stable` (as below) for a
version with no prerelease suffix, `insider` for an `rc` version, `nightly` for
a `.dev` version:

```toml
[[index]]
url = "https://updates.crew.kiro.dev/feed/stable/simple/"
```

Clients that cannot reach the CDN need your organisation's own index carrying
the `kirocrew` wheel for your fleet's version: put its URL in `url`. That index
must answer 404 for a package it does not host and keep 403 for a client it
refuses. Do not add `ignore-error-codes = [403]` to its entry: a client whose
access lapses would then fetch the other project's `kirocrew` from PyPI instead
of stopping.
uv checks an index listed this way before public PyPI and moves on to PyPI for
any package the index does not host, so `kirocrew`'s dependencies still
resolve. Do not add `default = true` unless the index also proxies PyPI or hosts
every dependency: that setting removes PyPI as the fallback for every `uv` and
`uvx` call that reads this file. Set the index in uv rather than in a package's
`registryBaseUrl` field, which this guide has not verified kiro-cli passes on to
`uvx`.

## Known limitation: the registry launches the server, not your install

Kiro Crew's MCP servers are not standalone tools — they are the gateway's own
process, reached through subcommands (`kirocrew mcp-core`, `mcp-cron`,
`mcp-computer`), and they share the gateway's data home and version.

A registry-type entry hands the launch decision to the catalog: the client
resolves the package and, when a locally installed server's version differs from
the registry's, relaunches it at the registry's version. For a `pypi` entry that
means `uvx` fetching Kiro Crew into its own ephemeral environment from its
configured Python index. Because the project is not on public PyPI, that route
works only with the index set up above. The process serving your MCP tools can
then still be a *different* Kiro Crew from the gateway serving your dashboard.
Your `env` overrides (including `KIROCREW_HOME`) do flow through, which keeps the
data home aligned, but the code does not.

Keep the registry `version` in step with your fleet's installed version. If your
organisation pins Kiro Crew centrally, that pin now governs the MCP side too.

The same holds for any other server in the catalog: for a package entry such
as `pypi`, the catalog's `version` is the exact package version the engine
installs and runs. Set it to a current release of that package, not a value
copied from an example; an old release may no longer start.

## Session identity for Kiro Crew's own tools: an admin opt-in, off by default

Many `kirocrew-core` tools act for *one session* — `artifact_save`, `spawn_run`,
memory, monitors — and need to prove which session is calling. Outside registry
mode Kiro Crew gives each session's `kirocrew-core` and `kirocrew-cron` a signed
session identity by mounting its own copy of them on the session. Under registry
mode that copy would be launched as given, from the local install, past your
catalog. So by default Kiro Crew mounts nothing there (except on a Builder ID or
social sign-in no admin registry can govern, described above): the servers run from your
catalog entry, which carries no session identity, and their tool calls refuse with

```
identity_unattestable ... This host is MCP registry-governed (agent.mcp_registry_mode),
and the admin's MCP registry is blocking Kiro Crew's own tools ...
```

This field requires Kiro Crew **0.13.0** or later. Kiro Crew 0.12.1 and
earlier reject `mcp_registry_local_control_plane` as an unknown governed key,
and with `boot.fail_closed` set Kiro Crew then does not start. On those
releases, leave the field out. Run `kirocrew policy validate` before you
restart.

To enable session identity, set one field at the top level of the security policy
(`~/.kiro/crew/security_policy.json`, or your centrally distributed document) and
restart Kiro Crew:

```json
{
  "version": 1,
  "boot": { "fail_closed": true },
  "mcp_registry_local_control_plane": true
}
```

What that changes, and what it does not:

- `kirocrew-core` and `kirocrew-cron` then run from the **local Kiro Crew install**
  for each session, not from your catalog entry. A catalog `version` pin no longer
  governs those two servers, and they are mounted even if your catalog omits them.
  The code that runs is the same Kiro Crew as the gateway, which also removes the
  version mismatch described in the previous section.
- Nothing else widens. `kirocrew-computer`, `kirocrew-dashboard`, builtin app
  servers and every third-party server stay under your catalog exactly as before.
- Only you can set it. `security_policy.json` is mounted read-only in the sandbox
  and the agent's file tools refuse to write it; a per-surface profile that sets the
  field is rejected; and a lower policy tier cannot supply it — with a central
  document, only the central document's value counts.
- It must be a JSON `true` or `false`; any other value fails the policy load.
- A new security policy file brings the rest of the ceiling with it. The `boot`
  object is required, and the boot flags you leave out take their documented
  defaults (see the governance spec), so start from the example above or add the
  field to the policy you already have.

## KAS backend: Crew's own servers through the loopback site

The KAS backend (`kiro-agent`) reads no spec: Kiro Crew projects the agent over
the wire on `session/new`, and in registry access mode the engine drops every
server the client declares (it lists them in its MCP status as
`accessModeFilteredServers`). The one declaration it resolves against the
catalog is a session-level element carrying `_meta.kiro.type: "registry"`, and
for such a client pointer it runs the **catalog** entry of that name with the
client's `env` and `headers` stripped. So no session token can travel with it.

From engine **0.66.117** Kiro Crew marks its
own session-level elements that way, and only where registry mode is declared:
`kirocrew config set agent.mcp_registry_mode true`, then `kirocrew restart` (the
flag is read when the gateway starts). A host that does not declare it sends them
unmarked, exactly as before. Under a registry, the administrator lists each Crew
server as a `streamable-http` remote on the user's loopback, with no header and
no secret:

```json
{
  "name": "kirocrew-core",
  "description": "Kiro Crew control plane, served by the local gateway",
  "version": "<fleet version>",
  "remotes": [{ "type": "streamable-http", "url": "http://127.0.0.1:5470/mcp/kirocrew-core" }]
}
```

One entry per server name in the tables above (`kirocrew-cron`, `kirocrew-guide`,
`kirocrew-mate`, ... with the same path pattern). The port is fixed: the catalog
validates `url` before it expands any `${VAR}`, so it cannot be a variable.

Where registry mode is declared the gateway listens on `127.0.0.1:5470` for
this alone (not a dashboard route), with or without the dashboard
(`--slack-only` too); any other host never opens the port. It decides who is
calling from the TCP peer:

| A request from | Answer |
|---|---|
| the KAS engine process of a chat this gateway started, hosting exactly one session. The engine is found below Kiro Crew's sandbox launcher and below kiro-cli too | served: the site runs that session's own stdio launch, session token included, one child per MCP session |
| the same engine once it hosts a second session | 403 on every request, open MCP sessions included |
| any other local process (another app, a shell or tool the engine spawned, which has its own pid) | 403 |
| anything relayed by a local proxy or tunnel (its peer is the relay) | 403 |
| another OS user's process | 403 (its sockets are not visible to the lookup) |

The peer lookup is `/proc` on Linux, `lsof` on macOS and the owner-pid table on
Windows, and the owner it finds must be one of the engine pids the gateway
recorded. On Windows the engine below kiro-cli is found in a process tree whose
every parent link is checked against the start times (a process that names a
parent it never had is left out) and by the image path the kernel records for
each process. When any part of that tree cannot be read or proven, only the
process Kiro Crew started is served, so that chat is refused. It runs off the event loop, once per TCP connection, at most four at
a time; a connection waits up to three seconds for a turn and three more for
the answer, and is refused past either. A
recorded process is matched by its start id as well as its pid, and a pid
whose start id cannot be read is refused, so a reused pid never inherits a
chat's record. When the gateway cannot read the start id of a chat's engine,
it records nothing for that chat, and the chat's start notice says Crew's own
servers are not served to it and that a new session tries again. The listener is exclusive (`SO_EXCLUSIVEADDRUSE` on Windows), so
no other program can bind 5470 beside it. To keep the one-session rule true, a gateway that holds the port
starts every KAS chat, sub-agent, workflow step and task-run step in a process
of its own (no runtime sharing), a new conversation in a chat restarts that
chat's process, and the engine gets the loopback names in `NO_PROXY`.

Crew's servers are marked only while this gateway holds the listener. When the
port is taken at start (another program, or one that grabbed it during a
restart), the gateway logs an error naming the holder's pid where it can read
it, and every KAS session's start notice says Crew's own servers were not sent
as registry entries and which process holds the port. Nothing is marked, so no
call reaches the holder. On Windows, a port no process holds but the system still
refuses (connections of the previous gateway that have not expired) is retried
every few seconds for up to four minutes.

What this does not cover:

- a second gateway on the same machine, or a port another program holds: only
  the gateway that holds the port marks its sessions, and the other one's start
  without Kiro Crew's servers, as before;
- the engine's own sandbox: a server reached this way is started by the
  gateway, outside the sandbox the engine would have started it in, with the
  gateway's environment. It is the launch Kiro Crew wrote for that session;
- a process running as the same OS user that can read the engine's memory or
  inject into it. That is the same boundary the session token in the engine's
  environment has today;
- a request the engine process sends to the port by itself, outside an MCP
  tool call. The peer rule names the process, not the call, so such a request
  is served. A PreToolUse hook runs when the engine asks Kiro Crew for
  permission before a tool call, and a request that never went through that
  step never met the hook. The engine's built-in fetch tool takes `https`
  URLs only and the port speaks plain HTTP, so that tool cannot send one
  (read in engine 0.66.117; 0.66.145 was not checked).

Without the catalog entries the engine still does not start the servers, and
Kiro Crew acts on what it says at once instead of waiting out the session-start
budget. With `agent.mcp_registry_mode` on, the engine lists a marked server its
catalog does not hold in `unresolvedRegistryServers`, and once its status also
lists the catalog the session starts without Kiro Crew's servers. With the mode
off the servers go out unmarked, the engine names them in
`accessModeFilteredServers`, and the start fails straight away with an error
naming each one and the setting to declare. A catalog that is empty or has not
loaded says nothing final, so that start waits a few seconds before it goes on
without them.

What the chat shows: where the gateway holds the port, a chat that has Kiro
Crew's servers shows no registry notice. A chat that started without them shows
one that names them: that the registry does not list them, or, when Kiro said
it could not read the organization's MCP settings, that this was the cause and
a new session may get them. A gateway that does not hold the port keeps the
notice it showed before, on every chat with the mode on.

Your own MCP servers in registry mode: with `agent.mcp_registry_mode` on, Kiro
Crew does not send the servers you added yourself to KAS, which in registry
access mode drops every server a client declares; the chat's notice names them.
An entry that carries the registry marker goes out as a pointer instead on an
engine that says it takes one (`mcpRegistryPointers`). KAS itself starts a
server that a Kiro `mcp.json` it reads (`~/.kiro/settings/mcp.json`, the one
under `KIRO_HOME`, or the workspace's) declares as a `"type": "registry"` entry,
once the registry's catalog lists it, and the notice says so. To keep one of
your own servers under a registry, the administrator adds it to the registry's
catalog and you install it from there: Kiro IDE and the Kiro CLI write that
entry into `~/.kiro/settings/mcp.json`.

The chat's agent must also load that server. On KAS, Kiro Crew excludes a
`mcp.json` server that the agent does not name in its own `mcpServers`, unless
the agent file sets `"includeMcpJson": true` (or its older spelling,
`"useLegacyMcpJson": true`). The `kirocrew` agent names them: Kiro Crew copies
the pointers in `~/.kiro/settings/mcp.json` into its `mcpServers`. For a custom
agent, add the same `"<name>": {"type": "registry"}` entry to its `mcpServers`,
or set the spelling its file already has (`includeMcpJson` when it has neither)
to `true`, which lets it load every `mcp.json` server. Never set both: kiro-cli
refuses an agent file with both keys. Either way, its `tools` must reach the
server (`"*"` or `"@<name>"`). An agent file in `~/.kiro/agents` that already
existed when Kiro Crew first ran a KAS session with this rule, and that sets
neither `includeMcpJson` nor `useLegacyMcpJson`, keeps loading them (see
`includeMcpJson` in
[agent-spec-fields.md](../../src/kiro_crew/docs/agent-spec-fields.md)).

### When the organization requires Kiro's sandbox for MCP servers

Kiro CLI 3.7 and later (engine 0.66.135 and later) refuses to start any stdio
MCP server while the organization requires Kiro's sandbox and that sandbox is
not running. Kiro Crew's own servers are stdio entries, so the chat start would
fail. When the engine's own status frames say the rule is in force and its
sandbox is not running, Kiro Crew starts that chat once more with its own
servers as web entries on `127.0.0.1`, on a port the system picks, and logs one
line saying so. This needs no registry and no setting. The engine starts
nothing for them and only connects. Each
request carries that chat's token, and the caller must also be that chat's
engine process, as in the table above.

Kiro Crew's own servers run in Kiro Crew's gateway, outside the engine's
sandbox. That is not new: the process the engine starts today is only a pipe to
the gateway. Every server the engine does start itself, yours included, stays
under the organization's rule. When the engine could not read the
organization's rules, nothing changes and the chat stays stopped. It also stays
stopped on Windows, where this second start has not been run.

A muted server is dropped on the same wire for a similar reason: the schema
accepts `"disabled": true` and then discards it, so Kiro Crew does not declare a
muted server to that backend at all. The mute is honoured; it is simply honoured
by omission.

## Version floor

MCP registry governance requires Kiro CLI **1.23** or later (Kiro IDE 0.11.28).
Enforcement in the V2 TUI arrived in **2.2.2**, and **2.6.0** made personal
`mcp.json` servers load alongside registry-managed ones. Kiro Crew's servers
live in an agent spec (`~/.kiro/agents/kirocrew.json`), not in personal
`mcp.json`, so that last change does not exempt them.

The `mcp_registry_local_control_plane` security policy field
([session identity](#session-identity-for-kiro-crews-own-tools-an-admin-opt-in-off-by-default))
requires Kiro Crew **0.13.0** or later. Earlier releases reject it as an
unknown governed key, and with `boot.fail_closed` set they do not start.

## Central policy distribution: one security policy, every host

`security_policy.json` is Kiro Crew's **enterprise ceiling**: the trust-root
document that denies tools, commands, filesystem paths and MCP calls at Kiro
Crew's own gate, and that the agent can neither read nor rewrite. Its
`filesystem.read` and `filesystem.write` rules bind the file read and edit
tools, and a tool call with no kind that carries a path and no command; a
shell command is a `commands` item: the `commands` rules judge it, and the
`filesystem.*` rules are not asked about the paths it names
([Scope boundaries](../system-specs/modules/governance.md#scope-boundaries-documented-not-gaps)).
It is a
different mechanism from the MCP registry above — it governs Kiro Crew rather
than what `kiro-cli` will connect to — and it needs no enterprise Kiro account.

By default it is a local file on each host, which makes every change to it a
config-management job. Point a host at a **central source** instead and it
fetches the document at boot, keeps the last copy that worked on disk, and
re-fetches on an interval, so a change you publish once binds on every host with
no restart, no redeploy and no visit to the host.

Two properties to internalise before you design a rollout:

- **It is a pull on an interval, not a push.** There is no channel that reaches a
  host on demand, so a change lands *within* one refresh interval rather than
  instantly, and a host that is off takes it when it next starts. The poller waits
  a full interval before its first run, since boot has just fetched from the same
  source — so a fleet restarting together does not stampede your endpoint.
- **The document is the whole ceiling, not a patch — but it is one rung of a
  ladder.** The fetched policy replaces the *previously fetched* one outright; there
  is no merge of two central documents and no per-host addendum that can loosen what
  you published. What it does not replace is the rung below it: a local
  `security_policy.json` still tightens it. That holds identically at boot and on
  every refresh, because both run the same composition — so a host you tightened
  locally does not quietly lose that tightening at its next successful poll.
- **The fetched document outranks every local file.** A local policy — including one
  named by `KIROCREW_SECURITY_POLICY` — can only *tighten* what you published; it
  cannot loosen a single clause, so anyone who can set an environment variable
  still cannot point it at a permissive file. It is the
  top rung: no local file can override rather than narrow — there is no such channel.
  Recovery from a bad push is by republishing a good document at the source; see
  [Rolling back a bad push](#rolling-back-a-bad-push).

### The two ways to point a host at a source

| | `KIROCREW_POLICY_URL` | a `distribution` block in a policy file |
|---|---|---|
| Where it lives | per-machine environment | inside a `security_policy.json` some host already has |
| Set by | Jamf / Intune / Ansible / Chef / Puppet, a systemd unit, a container env | placing one small bootstrap policy once |
| Carries a credential | yes, via `KIROCREW_POLICY_HEADERS` | never — see below |
| Reach for it when | your config-management tool already reaches every host and you want no file to place | you would rather place one file once and have the published document name where its own successors come from |

The two compose, and the environment wins **per setting** — so a host can be
redirected to a canary endpoint, or have its interval lengthened during an
incident, without editing (and re-signing) the document the rest of the fleet is
reading.

Both of these say *where the document comes from*, not *whether it binds*. Neither
is a channel a standard user cannot touch: an environment variable is per-process
and redefinable by whoever launches the process, and a bootstrap policy file lives
in a directory the user may own. What they cannot do is loosen the fetched document —
every local tier only tightens it.

The full order Kiro Crew loads in, highest first:

| Tier | Where | Role |
|---|---|---|
| 1 | the centrally distributed document | **authority** — one document, every host |
| 2 | `KIROCREW_SECURITY_POLICY` | subordinate — tightens only |
| 3 | a companion edition's packaged policy | subordinate — tightens only |
| 4 | `~/.kiro/crew/security_policy.json` | subordinate — tightens only |

A `distribution` block is read from the first of the local tiers that supplies one —
`KIROCREW_SECURITY_POLICY`, then a companion's packaged policy, then
`~/.kiro/crew/security_policy.json` — so naming a source in the file
`KIROCREW_SECURITY_POLICY` points at works exactly as naming it in any other tier's
file.

Tiers 2–4 are mutually exclusive (the first one present is used) and the result is
the authority narrowed by it: allow-lists intersect, deny-lists union, a strictness
level takes the stricter value. A subordinate cannot repeal by omission either — a
scope it simply leaves out keeps the authority's value.

One value a subordinate sets is kept only when the authority left it empty:
`updates.source` (where both name one, the authority's glob stands — two globs have no
expressible intersection). `channels.posture` folds leaf by leaf: where both tiers
set the same leaf, an id must be allowed by both; a leaf only the subordinate sets
is added as a further restriction. A `min_version`
floor does fold: the higher of the two wins. A
`~/.kiro/crew/security_policy.json` that cannot be used (unreadable, not JSON, or
a document the schema rejects) beneath a central document is skipped with one
warning rather than refusing boot; the authority governs unchanged.

```bash
KIROCREW_POLICY_URL=https://config.corp.example/kirocrew/security_policy.json
KIROCREW_POLICY_HEADERS='{"Authorization":"Bearer <per-machine token>"}'
KIROCREW_POLICY_REFRESH_SECS=900          # 0 = fetch at boot only; floor is 60
KIROCREW_POLICY_TIMEOUT_SECS=10           # per request; default 10
KIROCREW_POLICY_MAX_CACHE_AGE_SECS=86400  # 0 = no staleness bound
KIROCREW_POLICY_ON_UNAVAILABLE=fail_closed  # or: degrade
```

The `distribution` block spells the same settings as policy keys — `source`,
`refresh_interval_secs`, `timeout_secs`, `max_cache_age_secs`, `on_unavailable` — and
[`assets/security-policy.example.json`](assets/security-policy.example.json)
shows one filled in alongside the rest of a policy. Read the `network.egress` and
`commands` rows in that example as **egress defense-in-depth, not a bounded
egress guarantee**: a deny list is a finite set of known patterns and cannot
enumerate every network-capable tool. Neither row constrains the policy fetch
itself — that is Kiro Crew reaching for its own ceiling before any agent exists,
not a governed tool call, so your source does not need to appear in an egress
allow-list.

**If you use the block channel, put the block in the published document too.**
Once a host is up it reads its refresh settings from the ceiling *currently in
effect* — which, after the first fetch, is the document you published. A bootstrap
policy names the source for the boot fetch; a published document that omits
`distribution` leaves the host with no source to poll, so it fetches once at
startup and then never again. Carrying the block forward in every published
revision is what makes the channel self-sustaining. The environment channel has no
such trap: `KIROCREW_POLICY_URL` is read from the environment on every poll. Either
way, `refresh_interval_secs` (or `KIROCREW_POLICY_REFRESH_SECS`) must be non-zero
for a background poller to exist at all — `0` means fetch at boot only, which is
still centrally managed but not "on the fly".

**Do not put a request credential in the published document.** The block has no
`headers` field on purpose: that document goes to the whole fleet, is copied into
a local cache on every host, and is reported on by a read-only viewer. Per-machine
credentials belong in `KIROCREW_POLICY_HEADERS` (a JSON object of header name to
value).

**Transports.** `https` works anywhere. `file://` must name a **local path** — an
NFS/SMB share is fine, but mount it and name the mount point, because a
`file://server/share/...` URL is refused. It must also be **read-only to the account
Kiro Crew runs as — the file *and* every directory above it**: a source that account can write is one an agent subprocess can
write, and the refresher would install that ceiling without a restart. A `0444` file in a
writable directory does not count: it can be replaced by unlink-and-recreate. Use a
root-owned path or a read-only mount; if what you want is a local, editable policy file, that is
`KIROCREW_SECURITY_POLICY`, not this channel. On Windows `file://` sources are
refused until Kiro Crew can read the file's ACL. Use `https`. The validator is a content digest,
so a host on a shared mount re-reads only when the bytes actually change — including the
case where you replace the file with a same-size version and preserve its timestamp.
Plain
`http` is accepted only for a loopback host, because a clear-text ceiling can be
substituted in transit by anyone on the path. A scheme with no transport behind it
— a typo'd `htps://` — is a **fatal configuration error**, not an outage: the host
refuses to start rather than quietly falling back to a cached copy, because that
typo will never start working. Redirects are not followed, for the same reason the
scheme is checked at all: TLS to the address you named is the guarantee, and a 3xx
to another origin contradicts it.

### Rolling it out

Publish the document, point one host at it, verify, then widen.

```bash
# 1. Publish. Any HTTPS endpoint that serves the bytes verbatim: an S3 object
#    your hosts can read, a static web server, an internal config service. Put
#    any request credential in KIROCREW_POLICY_HEADERS rather than in the URL, so
#    it is not baked into a link that expires or leaks. ETag / Last-Modified
#    support is optional but saves a body on every unchanged poll.
aws s3 cp security_policy.json s3://corp-config/kirocrew/security_policy.json

# 2. Point the host at it, through whatever already sets environment variables
#    for the Kiro Crew service, then restart it once.
export KIROCREW_POLICY_URL=https://corp-config.s3.amazonaws.com/kirocrew/security_policy.json
export KIROCREW_POLICY_REFRESH_SECS=900
kirocrew restart

# 3. Verify. `source` reports the posture; `fetch` proves the round trip.
kirocrew policy source
kirocrew policy fetch --force
kirocrew policy show
```

`kirocrew policy source` reports whether central distribution is active, the
refresh interval, the staleness bound, the `on_unavailable` disposition, and how old
the cached copy on disk is. It prints the
source's **scheme, not its URL** — as do the dashboard's policy viewer and the
audit log — because the command is reachable from a shell the agent may drive and
the endpoint is your control plane. Read the URL from your own configuration, out
of band.

Its "polling now" and "last refresh" lines describe **the process you ran it in**.
A one-shot CLI run has no background poller, so it reports none even on a host
whose gateway is polling happily; the live refresher's own state is on
`GET /api/governance/policy` and in the dashboard's security panel.

`kirocrew policy fetch` fetches now, folds the document back into the tier ladder,
validates that composed result, and on success installs it and records the fetched
document as this host's last-known-good. Run from a shell, what outlives the command is
the validation and the cache write — the install lands in that short-lived CLI process,
and the running gateway takes the change on its own next poll, or immediately at its
next start from the cache the fetch just wrote.
The command says which of those applies, because with a **boot-only** source (no
`refresh_interval_secs`) there is no next poll: a gateway already running keeps its
ceiling until it is restarted. Set a refresh interval if a push has to bind
without one.
It **exits non-zero** when the document is refused or the source cannot be
reached, so it works unchanged as a verification step in a config-management run:
the host that did not take your change fails the run instead of printing a warning
into a log nobody reads. `--force` skips the cached ETag / Last-Modified
validators, because a `304` tells you nothing about whether the document you just
published reads correctly.

`kirocrew policy show` then prints the ceiling as it reads it when you run it (a
gateway already running keeps its own until it is restarted or refreshes, and
some controls change only at a restart), and
`kirocrew policy validate` load-checks the policy plus every profile. No `policy`
subcommand is exposed as an MCP tool, deliberately: the governed subject does not
get to enumerate its own ceiling.

### When the source is down

The cached last-known-good copy is served, and that is the ordinary answer — a
fleet does not lose its ceiling because a bucket had a bad minute. The cache lives
in `<data home>/policy_cache/` and is protected exactly as the policy file is: the
agent can neither read nor write it. A copy recorded against a *different* source
is ignored, so repointing a host at a new endpoint cannot be undone by the old
endpoint's cache. Falling back to it is itself recorded as a degradation, so the
dashboard shows which hosts are running on a cached ceiling rather than a fetched
one.

`max_cache_age_secs` is the staleness bound. `0` (the default) means a host that
fetched successfully once will keep running on that copy indefinitely; a positive
value says how long that is acceptable for. Past the bound, and when there is no
cached copy at all, `on_unavailable` decides:

| `on_unavailable` | Behaviour with no usable cache |
|---|---|
| `fail_closed` (**the default**) | **Kiro Crew refuses to start.** A fleet that pointed a host at a central ceiling meant that ceiling to bind, so "we could not reach it" must not read as "run unbounded". |
| `degrade` | Falls through to the next policy tier (a local `security_policy.json`, or none) and records a governance incident, so the dashboard shows the host as degraded. |

Be clear-eyed about the default: **a host with a cold cache and an unreachable
endpoint does not boot.** That is the intended behaviour, and it is also the
failure you are most likely to meet — a brand-new host provisioned while the
endpoint is misconfigured, or a container built with the variable set and no
cache baked in. The error message names the three levers, all of which take
effect on the next start:

- `KIROCREW_POLICY_ON_UNAVAILABLE=degrade` — boot, and report the degradation.
- unset `KIROCREW_POLICY_URL` — stop fetching centrally on this host.
- `KIROCREW_SECURITY_POLICY=/path/to/local.json` — supply a local ceiling so the
  host has one. Note what this is **not**: a local file no longer outranks the
  central tier, so on a host that *did* reach the endpoint it only tightens what you
  published. It is a way to give a host a ceiling, not a way to escape one.

A refusal to establish the ceiling aborts every `kirocrew` command on that host,
`policy source` included, because each of them boots the same platform context.
`kirocrew doctor` is the exception and the diagnostic to reach for: it is exempt
from the abort precisely so the one command that can explain the failure is not
bricked by it.

If you cannot tolerate a non-booting host, set `degrade` fleet-wide and watch the
governance indicator instead. That is a real trade, not a workaround: a degraded
host runs under whatever local policy it has, which may be none.

### Rolling back a bad push

One document governing every host is the widest blast radius in this model, so
plan the retraction before the first rollout.

Recovery from a bad central push is by re-publishing a good document at the source: no local document outranks the fleet ceiling. See [Loading + precedence](../system-specs/modules/governance.md#loading--precedence) in the governance spec.

A running fleet is better protected than a restarting one, and the difference
matters when you plan:

- **On a live refresh, a bad document is refused and the running ceiling is
  kept.** A candidate is validated through the same gates boot uses before it is
  installed, so a refresh can never install a ceiling this host would have
  refused to start under. A refused document is not cached either, so a rejection
  does not outlive the push once you correct it. `kirocrew policy source` reports
  the refusal as the last refresh status.
- **A host that RESTARTS while a bad document is published will try to adopt
  it**, and at boot there is no running ceiling to fall back to. Under
  `fail_closed` that host does not come up. Assume this happens — autoscaling, a
  crash loop, a scheduled reboot window — and stage a change to a canary host
  (with `KIROCREW_POLICY_URL` pointed at a canary object) before you publish it
  to the fleet's URL.

### Signing, and how far it goes

A fetched policy may carry a detached signature in its `identity` block. Making a
**verified** signature mandatory is one switch, and it is deliberately not in the
policy: `require_policy_signature` in the operator-controlled
`admission_policy.json`, which demands one on *every* policy tier, the fetched one
included.

The trust key lives in that same file, keyed by the policy's `identity.issuer`:
under `trust_public_keys` as a base64 Ed25519 **public** key (recommended), or under
`trust_keys` as a shared HMAC secret. Both live there rather than in the policy for the same reason: a
document must not be the authority on whether it has to be authentic, since an
attacker rewriting the policy would simply clear such a flag — and
`admission_policy.json` is on the protected floor the agent cannot write.

Coverage is the whole document minus the signature, `identity.issuer` included, so a
signed policy cannot be re-labelled as issued by someone else, and re-indenting the
file does not invalidate it while changing any value does.

Two limitations, stated plainly:

- **`trust_keys` is symmetric HMAC-SHA256.** Any host that can verify such a
  signature holds a secret that can also *produce* one, so it detects an endpoint
  or transport that tampered with the document — not a host that decided to forge
  its own. `trust_public_keys` is the public-key answer: the host holds only the
  public half and the private half stays with whoever signs. An issuer listed in
  `trust_public_keys` is verified with Ed25519 alone; its `trust_keys` entry is no
  longer consulted, even when the public-key value is a `null` or empty
  placeholder: every policy from that issuer then reads as unverified, and is
  refused when `require_policy_signature` is set.
- **No signing runbook ships.** There is no `kirocrew policy sign`, no key
  distribution tooling and no rotation procedure; you compute the signature and
  place the key yourself. `require_policy_signature` on a fleet with no matching
  trust key means every policy is refused, so place the key first. Leaving it
  `false` — as [the example policy](assets/security-policy.example.json) does — is
  a reasonable starting point when the endpoint is already an authenticated,
  TLS-fronted internal service.

**Moving an issuer from HMAC to Ed25519.** The order matters, because provisioning
the public key immediately un-verifies every still-HMAC-signed document cached for
that issuer:

1. Re-sign the policy with the Ed25519 private key (the signature is the base64 of
   the 64-byte signature over the canonical payload) and publish it.
2. Confirm every host has fetched the re-signed document.
3. Add `trust_public_keys[<issuer>]` (base64 of the raw 32-byte public key) to
   `admission_policy.json`.
4. Delete the issuer's `trust_keys` entry. Step 3 already stops it being used for
   policy documents; deleting it removes the secret from the host. Keep it if the
   same name also signs plugin manifests, which still verify through `trust_keys`.

### What is not included

So you do not plan around capabilities that are not here:

- **No MDM or directory integration.** Kiro Crew reads an environment variable
  and an HTTPS URL. Jamf, Intune, Group Policy, Ansible and friends are how a
  host gets pointed at a source; nothing on this side knows about them.
- **No fleet-compliance reporting.** There is no console that lists which hosts
  adopted which version. Each host reports only its own posture, over
  `kirocrew policy source`, the dashboard's policy viewer, and its own audit log
  (which records refresh outcomes that changed something or failed, by scheme, not
  by URL). Aggregation is yours to build — `kirocrew policy fetch`'s exit code is
  the intended hook.
- **No push channel.** As above: a change lands within one refresh interval, not
  instantly, and the interval has a 60-second floor.
- **No staged or percentage rollout.** One URL serves one document to everyone
  who reads it. Canarying means publishing to a second object and pointing a few
  hosts at it with `KIROCREW_POLICY_URL`.
- **Nothing is distributed except the policy.** Profiles, the admission policy
  (including the trust keys), `config.json` and agent configuration are all still
  per-host.

## Related

- [../architecture/mcp.md](../architecture/mcp.md) — how Kiro Crew composes the
  agent spec's `mcpServers` map and which files it owns.
- [../system-specs/modules/governance.md](../system-specs/modules/governance.md)
  — the full `security_policy.json` reference: every governed scope, the
  policy-versus-profile algebra, and the distribution engine's internals.
- [assets/security-policy.example.json](assets/security-policy.example.json) — a
  policy with a `distribution` block filled in, to copy from.
- [../../src/kiro_crew/docs/troubleshooting.md](../../src/kiro_crew/docs/troubleshooting.md)
  — the user-facing "MCP tools not working" checklist.
- Kiro's own documentation: [Enterprise MCP governance](https://kiro.dev/docs/enterprise/governance/mcp/)
  (administrator setup) and [MCP registry mode](https://kiro.dev/docs/mcp/registry/)
  (registry mode and registry-type overrides).
