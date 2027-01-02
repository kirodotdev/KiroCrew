# Profiling, security, eval and governance commands

Moved verbatim from the kirocrew-commands `SKILL.md` core.

## Profiling (debug-only)

Off unless `KIROCREW_DEBUG=1` is set; the CLI is the only entry point. Emits folded
stacks (open in speedscope / flamegraph.pl). See `docs/architecture/design-notes/profiling.md`.

| Command | Description |
|---------|-------------|
| `KIROCREW_DEBUG=1 kirocrew perf sample --call mod:fn` | Profile that callable in-process (no extra dependency) |
| `KIROCREW_DEBUG=1 kirocrew perf sample` | Attach to the running gateway (needs py-spy: `pip install "py-spy>=0.3,<1"`) |
| `KIROCREW_DEBUG=1 kirocrew perf sample --pid 1234 --seconds 30` | Attach to a specific PID for N seconds (1-300) |
| `... --interval 0.002` | Seconds between samples (0.001-1.0, default 0.005) |
| `... --output /tmp/p.folded` | Where to write the profile (default `./kirocrew-profile.folded`) |
| `KIROCREW_DEBUG=1 kirocrew desktop metrics` | Per-process CPU/memory of the **Electron** app (`--json`, `--top N`, `--path`) |

On macOS the attach path additionally needs elevated privileges (the OS denies
`task_for_pid`), so it may require sudo; `--call` needs neither py-spy nor sudo.

`desktop metrics` reads a recording rather than querying the app: `getAppMetrics()`
is Electron-main-only, so the app samples itself into an artifact when **started**
with `KIROCREW_DEBUG` set. Setting the variable only for the CLI does not make an
already-running app record -- restart it.

## Security & Eval

| Command | Description |
|---------|-------------|
| `kirocrew secrets import` | Dry-run the migration of plaintext `.env` credentials into the encrypted vault |
| `kirocrew secrets import --apply` | Store the secrets and rewrite `.env` to `secret://` refs |
| `kirocrew secrets authorize NAME https://api.example.com` | Authorize a Custom secret for one exact https origin, so agent write requests may carry it (`--header` sets the header, default `Authorization: Bearer`) |
| `kirocrew secrets authorize NAME --remove` | Remove that authorization. `--reset` discards a policy that does not parse or verify; without it, `authorize` refuses rather than erase entries |
| `kirocrew telemetry status` | Show whether local metric recording is on, and exactly what the anonymous beacon sends and whether it will |
| `kirocrew telemetry disable` | Turn local metric recording and the anonymous beacon off permanently |
| `kirocrew telemetry enable` | Turn local metric recording and the anonymous beacon back on |
| `kirocrew trace list` | List recent traces from the local span files, newest first: start, duration, span count, trace id (what `trace show` takes) and root span name, with `!` when a span failed; `--limit N` (default 20), `--json` |
| `kirocrew security audit` | Scan conversation history for suspicious tool usage |
| `kirocrew security deny-list` | Show active deny patterns |
| `kirocrew security ssh-ports list` | Show the owner's listed loopback ports that are tunnels to other machines |
| `kirocrew security ssh-ports add PORT` | List a loopback tunnel port (1-65535, not 22); runs only from the owner's own terminal and refuses inside the agent sandbox |
| `kirocrew security ssh-ports remove PORT` | Stop listing a loopback tunnel port; runs only from the owner's own terminal and refuses inside the agent sandbox |
| `kirocrew security events` | Show recent security event log entries (last 20) |
| `kirocrew security events -n 50` | Show N entries |
| `kirocrew security events --by-type` | Count and stored bytes per event type, most bytes first |
| `kirocrew security verify` | Verify security event log HMAC integrity; `--accept-end` (the user's own terminal) clears the notice that the end of the log is missing |
| `kirocrew security report --out FILE` | Write one owner-only evidence file of the security facts; changes no security setting |
| `kirocrew grants` | Answer an app's grant request and manage its grants, from a terminal (the machine owner only) |
| `kirocrew grants requests` | List the grant requests that wait for an answer (`--json` for JSON) |
| `kirocrew grants show REQUEST_ID` | Show one grant request: who asks, and for what |
| `kirocrew grants approve REQUEST_ID` | Approve one request; asks you to type the code the app shows, in an interactive terminal. Flags: `--scope SCOPE` (repeatable; with none, every scope the app asked for except `bots:chat`), `--bot BOT` (repeatable; default none), `--entitlement NAME` (repeatable; default none), `--memory read\|read_write\|none` (default `read`), `--no-chat-titles`, `--memory-global` (let the app search Global memory; needs `--entitlement memory.global` and the scope `memory:read`). An agent's shell is refused this command and its `--help`, so tell the user the exact command to run in their own terminal |
| `kirocrew grants deny REQUEST_ID` | Deny one request (`--yes` skips the confirmation prompt) |
| `kirocrew grants list` | List the grants apps hold, active and paused (`--status active\|paused`, `--json` for JSON) |
| `kirocrew grants pause GRANT_ID` | Pause one grant: its credential is refused until it is resumed. It needs an interactive terminal and does not run from an agent session, so tell the user the exact command to run in their own terminal |
| `kirocrew grants resume GRANT_ID` | Resume one paused grant; shows it and asks first (`--yes` skips the question). An agent's shell is refused this command and its `--help`, so tell the user the exact command to run in their own terminal |
| `kirocrew grants resume-bot BOT` | Resume one paused Bot and its workers, such as one whose remote credential ended; asks first (`--yes` skips the question). An agent's shell is refused this command and its `--help`, so tell the user the exact command to run in their own terminal |
| `kirocrew grants create-remote NAME --scope SCOPE` | Make a credential for the owner's own program on another machine, used through the entry port; shows what it may do, asks for the name again and prints the secret once. `--scope` (repeatable): `responses:write`, `approvals:answer`, `bots:manage`, `owner:read`, `bots:restart` (only together with `bots:manage`). `--days N`: 1 to 90, default 30. An agent's shell is refused this command and its `--help`, so tell the user the exact command to run in their own terminal |
| `kirocrew grants renew-remote GRANT_ID` | Give a credential made with `create-remote` a new secret and a new end, expired ones included; the old secret stops working, and the id, name and scopes stay. `--days N`: 1 to 90, default 30. It asks and is refused to an agent's shell as `create-remote` is |
| `kirocrew grants revoke GRANT_ID` | Revoke one grant for good; shows it and asks first (`--yes` skips the question). It needs an interactive terminal and does not run from an agent session, so tell the user the exact command to run in their own terminal |
| `kirocrew eval` | Run smoke test evaluation (~30s) |
| `kirocrew eval memory_recall_basic` | Run specific scenario by name |
| `kirocrew eval --all` | Run all scenarios (slow) |
| `kirocrew eval --judge` | Enable LLM judge scoring |
| `kirocrew bench list` | Show the available corpora and what is cached |
| `kirocrew bench fetch CORPUS` | Download a corpus into the local cache and verify its checksum |
| `kirocrew bench retrieval` | Measure retrieval recall/nDCG against a corpus (deterministic) |
| `kirocrew bench kb-retrieval` | Measure Knowledge Library recall/MRR/nDCG against a golden set (deterministic) |
| `kirocrew bench lesson-recall` | Measure lesson ranking recall/MRR/nDCG against a golden set (deterministic) |
| `kirocrew bench lesson-budget` | Measure what the session-start lesson budget leaves out (deterministic) |
| `kirocrew bench lesson-effect` | Report whether each labelled task's lesson reaches the prompt (deterministic) |
| `kirocrew bench session-recall` | Measure session search recall/MRR against a golden set (deterministic) |
| `kirocrew bench compare A B` | Diff two saved JSON reports; refuses to attribute a delta when the runs disagree on corpus |
| `kirocrew acceptance-check --json CHECK REF` | Answer a goal acceptance check that an installed edition provides; prints the report as one JSON object (`CHECK` names the edition's check, `REF` the item it is about) |
| `kirocrew usage models` | Sub-agent runs per model: how they ended, credits per clean run, median time; `--by-effort` splits each model's row by reasoning effort, `--by-kind` by the kind of work the spawn named, `--by-tier` by the difficulty tier a routed start was put in, with a `Limit` column for the error runs the backend stopped at the model's output limit or its per-turn request cap (a run Kiro Crew cut at its own turn limit is not counted for that: its cancelled prompt leaves a usage row only when billed, and the run ends as its newest stored row says) |

## Governance Policy

Inspects the two-level security model (`effective = POLICY ∩ PROFILE`,
tightest-wins). Six verbs: five are read-only, and `fetch` writes — it applies the
central policy when the download is usable. The enterprise ceiling is never
hand-edited through the CLI (its files are keystone-fenced so the agent cannot read
or write them).

| Command | Description |
|---------|-------------|
| `kirocrew policy show` | Show the effective enterprise security policy |
| `kirocrew policy show --ids` | List each denied-command category's rule ids (default: counts only) |
| `kirocrew policy validate` | Load-check the policy + all profiles |
| `kirocrew policy explain SCOPE ITEM` | Explain one tool/scope decision for a surface |
| `kirocrew policy explain SCOPE ITEM --session-key K --agent A --app APP` | Scope the explanation to a surface |
| `kirocrew policy explain SCOPE ITEM --json` | Print the explanation as one JSON object |
| `kirocrew policy explain --batch FILE` | Explain each JSON Lines request in FILE (`-` = stdin) in one run, one JSON answer per line |
| `kirocrew policy profile NAME` | Show a profile by name |
| `kirocrew policy source` | Show whether this host fetches its policy from a central source |
| `kirocrew policy fetch` | Fetch the central policy now and apply it if usable (`--force` re-downloads, ignoring cached validators) |
| `kirocrew project-settings status <folder>` | Show which of a folder's own Claude Code settings files wait for the owner's yes |
| `kirocrew project-settings allow <folder>` | Let a folder's own Claude Code settings files load as they are now; KAS folder agent hooks and opencode / MiMo config stay as they were; owner's terminal only |
| `kirocrew project-settings hold <folder>` | Hold a folder's own Claude Code settings, folder agent hooks and opencode / MiMo config again |
