# Security Event Log (SEL) Module

## Overview

Append-only, tamper-evident audit trail for tool invocations, MCP calls, and dashboard API mutations: every security-relevant decision is written as one signed event. Retention is bounded by age (365 days) and by size (the newest 7 closed 32 MiB segments, a count an operator can raise); whichever is tighter wins (see Retention).

See also the SEL section in [`security.md`](security.md) for the threat-model view of these events.

Storage: the live append-only log is `~/.kiro/crew/security_events.jsonl`.
Each append makes it owner-only (`platform_compat.restrict_to_owner`, a DACL on
Windows) before writing, under the calling-thread rule `config.json` uses: an
append on the event loop to a non-local Windows volume skips the DACL with a warning.
At the size ceiling it rotates into `~/.kiro/crew/security_events.d/`; each
closed segment is an independent HMAC-SHA256 chain and the new live log starts
with a `sel_rotation` boundary event.

Member executions use the ordinary audit destination. Memory ownership does not
create separate diagnostic chains or OS-isolated log directories. The shared MCP
wrapper records attribution and outcomes for query and session-body tools without
their payloads, including rejected calls. Chat-history search keeps query lengths
and result counts in its handler audit, never the query text in the wrapper audit.
Other audit events, signing, verification,
credential redaction and explicit logging failures retain their existing behavior.

## Module layout

`src/kiro_crew/sel.py` is the import path every caller uses. It owns the record and the
write pipeline: `SecurityEvent` and every place that builds one (the `log_*` helpers and
`_rotation_event`), the `SecurityEventLog` singleton with its writer thread and queue,
`flush`, `_flush_batch` (redaction, then the chain lock, the rotation window, the append
and the forward) with the write-time redaction it applies, which thread may rotate
(`_may_rotate`), `_infer_source` / `audit_sources`, the startup warm and the hard-exit
drains, and the trust-root accessors `sel_hmac_key_path` and `_sel_hmac_key_bytes`. The
class's mechanisms live in owner modules, one responsibility each, and new work for a
responsibility goes to its owner:

| Module | Owns |
|---|---|
| `src/kiro_crew/sel_trust_root.py` | the HMAC key that signs the chain (where it lives, creation, validation, legacy migration) and the per-record MAC (`_compute_hash`, `_record_signature_matches`) |
| `src/kiro_crew/sel_reader.py` | reading the log back: `verify_integrity`, `recent` and the window walk behind it (`_iter_window_rows`), segment admission, the backward line reader, and the read-side segment pins (`_open_segment`, `_open_segment_dir`) |
| `src/kiro_crew/sel_chain_lock.py` | the cross-process chain lock: the per-process hold registry, the loop-side single-shot acquire, the sidecar and its pinned directory (`_pin_lock_dir`) |
| `src/kiro_crew/audit_end.py` | the gateway's record of the last entry it saw, the search for it, and a person's answer when it is gone |
| `src/kiro_crew/sel_append.py` | chaining a batch onto the live log: the descriptor-checked append, re-anchoring after another process rotates or appends, `SelChainContention`, and chain-tip recovery (`_read_last_hash`) |
| `src/kiro_crew/sel_rotation.py` | keeping the log bounded: size rotation into `security_events.d`, segment naming and enumeration, count retention, and the age `prune` |

`src/kiro_crew/sel_request_provenance.py` is not one of these owners: it holds the
request-bound `forwarded` binding that the deny-audit boundary writes and
`log_api_access` reads (see `metadata.forwarded` below), and the class binds nothing
from it.

`src/kiro_crew/sel_clean_text.py` is not an owner either: it holds the bounded set of
short strings the write-time redaction pass (`_redact_text`) already returned unchanged,
so a repeated audit string (a governed decision writes several `governance_decision`
rows whose tool name, scope, outcome, metadata keys, rule, reason and items repeat) is
scanned once rather than on every row and again in the writer. It changes no persisted
byte: it stores only strings the full pass left unchanged, returns only the input on a
hit, and is consulted only while the pass depends on nothing but the characters (at most
128 printable ASCII characters with no `=`, `?`, `&`, `#`, `%` or backslash, no stream
look-behind or raw-offset map set in the calling context, and a detector table that
loaded). Any other string, a credential included, takes the full pass every time, and a
detector table that failed keeps failing closed. At most 1,024 strings; the set is
emptied when full. `test/test_sel_clean_text.py` pins that a decision's rows are the
same with the set warm, cold or bypassed, on a denial and on the allowed path.

`src/kiro_crew/trust_root_path.py` is not an owner either, and it imports nothing: it
holds the key's file name and its `trust/` subdirectory, which `sel_trust_root` and
`sel` read. `session_pid_sig` joins `sel_hmac_key_path`'s default from the same names in
a process that never imported `kiro_crew.sel` (see the trust-root key below).

Each owner function whose first parameter is `self` is a `SecurityEventLog` method: the
class binds it by name (`_chain_lock = _sel_chain_lock._chain_lock`) under one comment
header per owner, so every member stays an attribute of the one class, and a patch of a
method on the class or on an instance reaches every caller. A bound member's
`__qualname__` and `__module__` name its owner (nothing reads them; a traceback and
`%(funcName)s` show the same function name), and its `self: SecurityEventLog` annotation
is there for type checkers only. Every class an owner defines keeps `kiro_crew.sel` as its
`__module__`, so a traceback still names `kiro_crew.sel.SelChainContention`. Owners log
under the `kiro_crew.sel` logger, import each other lowest layer first (the order of
`_OWNERS`), and never import `sel.py` at run time. `sel.py` keeps binding every name it
bound, serves the module-level names that moved (`_SERVED_BY_OWNER`), and a write through
it reaches every owner that binds the same object (`kiro_crew._facade_mirror`).
`test/test_sel_bindings.py` pins the member inventory, the binding and the reach.

## Event Schema

Each entry records:

| Field | Description |
|-------|-------------|
| `event_id` | Unique 16-char hex identifier |
| `timestamp` | ISO 8601 UTC |
| `event_type` | Stable event-family string chosen by the emitter. Common values include `tool_invocation`, `api_access`, `config_bounds_clamped`, `governance_decision`, `governance_degraded`, `output_anomaly`, `deny_event`, `push_allowed`, and `sel_rotation`; consumers must not treat this list as exhaustive. |
| `caller_identity` | Session key (e.g. `dashboard:abc`, `cron:xyz`, `subagent:123`). API-access events from mixed-internal endpoints that validate `X-Internal-Caller` (the chat folder writes) carry the internal caller's declared **component name** here — e.g. `kirocrew-dashboard`, or `unknown-internal` for an authenticated internal caller that declared no recognized name (a defined, warned state, not log corruption); `source` stays in the interface vocabulary (`mcp`) for those events. Middleware `api_access` rows use the label from `security_middleware.audit_actor`: `dashboard_user` for the full dashboard, `mcp_tool` for the headless API server (or an identity a deny site derived, such as an app label), with a `_via_proxy` suffix when the request carries a forwarding header. The suffix is kept for existing readers; read provenance from `metadata.forwarded` instead |
| `agent` | Agent name (`kirocrew`, custom agent name) |
| `source` | Emitting surface label. Session-key-derived values come from `_infer_source()` and the authoritative `audit_sources()` tuple (dashboard, cron, background, heartbeat, CLI, supported messaging channels, and so on). Specialized emitters also use fixed subsystem labels such as `mcp`, `acp`, `token_auth`, `refresh_tokens`, and `app`; the dataclass does not enforce one closed enum. |
| `operation` | Tool name or `METHOD /api/path`; for `output_anomaly`, the repair that ran (`options_footer_glued_text`: text the model wrote on the line of its own `[OPTIONS:]` footer was moved to its own line and labelled as the assistant's) |
| `tool_kind` | Tool category (`execute_bash`, `fs_write`, `mcp_core`, `mcp_cron`, etc.) |
| `outcome` | Emitter-defined result vocabulary (for example `invoked`, `approved`, `rejected`, `denied`, `completed`, `failed`, `clamped`, `degraded`, `one_shot_completed`, or `labelled`). Callers that expose this field externally must document the values they emit; the core dataclass does not enforce a closed enum. |
| `resources` | Affected resources summary (redacted, then truncated to 500 chars — see `metadata`) |
| `downstream_service` | MCP server name if applicable (`kirocrew-core`, `kirocrew-cron`, `internal-mcp`) |
| `request_id` | ACP permission request ID |
| `error` | Error message if failed/denied |
| `prev_hash` | HMAC of previous entry (chain link) |
| `entry_hash` | HMAC-SHA256 of this entry |
| `metadata` | Additional context (approval reason, step index, etc.). Free-form string values are **redacted at write time**: the writer applies `security.redact` (credential + exfiltration-URL passes) to string values at any nesting depth before the entry is hashed and persisted, so caller-supplied text (a search query, a document title) never lands a secret on disk. String keys are redacted like values (a key can carry caller text too); non-string keys and non-string values pass through; the caller's dict is never mutated (the writer redacts a copy). The same write-time pass (`_REDACTED_TEXT_FIELDS`) covers the top-level strings `operation` / `resources` / `error` (an exception message can quote a command body or URL) and `outcome` / `tool_kind` / `downstream_service` / `request_id`, because several `log_*` helpers pass caller strings straight into them; only the identity-shaped fields (`caller_identity`, `agent`, `source`) stay verbatim. `log_api_access` also scrubs `outcome` at the helper, since an installed app reaches it through `ctx.audit`; the writer's pass is a second backstop. The pass is the identity function on every in-tree spelling, so no existing row changes. Where a `log_*` helper CLIPS a field to 500 chars it redacts first and clips second: clipping first can cut a credential in half, and the surviving prefix matches no full-token grammar, so the writer's pass could not recover it. The HMAC chain signs the redacted bytes. **`metadata.forwarded`** (bool, `api_access` only): whether the audited HTTP request carried a forwarding header (`origin.is_proxied_request`). Recorded on every `api_access` row written while a request is being served. The gateway's auth and audit layers pass `log_api_access(forwarded=...)` explicitly (both servers' `sel_audit_middleware`, `_audit_denied`, and `token_auth`'s request-bound rows, including its returned 401/403 refusals). A handler's own row passes nothing and takes the verdict the deny-audit boundary, the outermost audit layer of both chains, binds for the request in `sel_request_provenance`; only that boundary writes the binding, so no handler, app or request body can choose the value, and an explicit `forwarded=` still wins. The binding lives as long as the request: work awaited inside it (`asyncio.to_thread`, an awaited task) records it, while a background task that outlives its request finds the binding closed. An absent key means provenance was not recorded (a row written outside any request, from a plain `threading.Thread`, or by a task after its request ended), never "made directly". **`metadata.app`** (string, `api_access` only): the app claim token auth published on the audited request (`request["app"]`: an installed app's name, or a Crew API grant's `local-grant:<grant id>`), passed as `log_api_access(app=...)`, redacted then clipped to 500 chars like `resources`, and absent when empty. The shared owner gate (`require_owner_dashboard_request`, which `AppContext.require_owner` reaches) and the secrets vault's own owner check (`handlers/secrets.py` `_owner_only`) pass it on every refusal, so the row of an app token it refuses names that app while `caller_identity` keeps `request["user"]`, the person the token acts for; a dashboard session (an empty claim) and an internal caller (no claim) write no key. The AWS consent endpoints' owner check (`handlers/aws_consent.py` `_deny_non_owner`) passes it the same way through `aws_consent.audit_decision(app=...)`, which forwards it to `log_api_access`; that row's `caller_identity` is `gateway`, so there the key is the only field that names the refused app. It is a record only: no decision reads it. The other identity refusals an app token reaches pass no claim; `test/test_sel_denial_rows_name_the_app.py` lists them in `test/sel_denial_rows_without_app_baseline.txt`, which only shrinks, and fails on a new one in the gate modules it reads. `log_api_access(metadata=...)` adds the caller's keys beside `forwarded` and `app` and cannot set either (the repeated app token refusal summary in [dashboard-token-auth](dashboard-token-auth.md) is the one caller). |

The `config_bounds_clamped` event (`outcome=clamped`, `source=background`, `operation=config.load`, `caller_identity=config_loader`) is emitted by `config/loader_builders.py`'s `_log_config_clamp_event` whenever `_clamp_security_bounds()` changes an out-of-range field from the authoritative `_SECURITY_BOUNDED_FIELDS` table or one of its sentinel-aware follow-up checks. It records `metadata` `{file_value, clamped_to, min, max}`. Best-effort: a SEL failure never makes config loading raise.

The history extraction session (`_consolidate`) is classified as `background`,
like `_bg`; other unrecognized session keys retain the legacy `slack` fallback.

## Integrity

- HMAC-SHA256 chain: each entry signs over the previous entry's hash
- HMAC key: `~/.kiro/crew/trust/sel_hmac.key` (32 random bytes, `chmod 600`, inside an owner-only `trust/` dir, `chmod 700`). A fresh key is written whole, owner-only before its first byte, to a private staging name in the key's own directory and then published with `os.link`, which never replaces an existing name: when several processes start together on a data dir with no key, exactly one key lands and every other process loads that key instead of signing with its own. A loser that finds the name held by a too-short regular file fails init exactly as any short key does, and never publishes another key; a name held by something that is not a regular file (a dangling or looping link) is replaced by atomic replace. The key is read with `atomic_write.read_bytes_with_retry`, which on Windows retries a `PermissionError` (a sharing violation, for example while a winner unlinks its staging name) with backoff and on POSIX raises it at once; a key that stays unreadable fails init. The link does not follow a symlink at the staging name where the platform supports it. A filesystem that cannot hard-link falls back to an atomic replace at once, where concurrent first starts can still mint two keys. Any other link refusal is retried within a bounded budget of attempts (`_PUBLISH_MAX_ATTEMPTS`), and an exhausted budget also publishes by atomic replace, so init never fails where a replace would succeed. At the legacy location the key is published by atomic replace only, with no staging name in the data-home root. Each staging copy is removed after the publish where the unlink succeeds; a process killed between the write and that cleanup leaves a full owner-only copy of the key inside `trust/`, and every `SecurityEventLog` init at the trust location, whether it loads or creates the key, removes each such copy that is a regular file and whose process is reported dead (`platform_compat.pid_liveness`). Copies whose pid is reported alive or unsignalable, and this process's own, stay until a later init. On Windows a loser's open read handle on the key (the same inode) can make the winner's unlink of its staging name fail; that copy stays until the dead-pid sweep removes it after the winner exits. The replace publishes (no hard links, the legacy location, a dangling name, an exhausted budget) are last-writer-wins, so concurrent first starts on them can mint two keys. The key deliberately lives OUTSIDE the log's directory: an actor who can rewrite the log dir must not also be able to read the key and re-sign a clean-looking chain that `verify_integrity()` accepts. A legacy key at `~/.kiro/crew/sel_hmac.key` is migrated in atomically (`os.replace`) on the next `SecurityEventLog` init — same key bytes, so every existing chain still verifies without re-signing; if BOTH paths exist, the LEGACY key wins and overwrites the destination: `trust/` was not deny-listed before the migration release, so a file already at the destination on a legacy install is untrustworthy (agent-plantable), while the legacy leaf was deny-list-protected all along — with ONE shape excluded from that rule, which fails init closed instead of resolving either way: a legacy file too short to load as a key, sitting beside a destination that holds a usable one, is AMBIGUOUS and neither half may be acted on. Promoting the short legacy file would destroy the only copy of the key every existing record was signed with and then fail the length check on every later boot, so the loss is unrecoverable rather than merely wrong (a mixed-binary window can leave such a 0-byte file behind); ADOPTING the destination is no safer, because length is not trust — `trust/`, the legacy leaf, `security_events.jsonl` and `security_events.d` are ALL sandbox read-write leaves, so the audited agent can truncate the legacy key below the minimum, plant a long-enough destination whose bytes it knows, and forge whatever evidence a proof gate would consult, which would make every later SEL and session-identity MAC forgeable with no recovery path. With no operator-protected source to authenticate against, SEL does nothing and refuses: nothing is adopted, nothing is overwritten, both files survive for the operator, and the error names both paths and the remedy (restore from backup, or remove both to start a fresh chain). The refusal does not depend on what the log contains, so no branch of the decision can be unlocked by controlling the log. A short legacy file with no usable destination still reaches the length check exactly as it would without this carve-out; a linked `trust` dir or key file is likewise removed (link only, never its target) before use. `sel_hmac_key_path()` reports the RESOLVED path in use, so `session_pid_sig` follows automatically. A process that never imported `kiro_crew.sel` holds no log, so there `session_pid_sig` builds the accessor's default (`config_dir()` joined with the `trust_root_path` names) instead of importing the log, and has no in-memory key to fall back on. A bridging MCP stub verifies identity this way; Kiro Crew's own MCP servers import the log and take the live accessor. `test_trust_root_path.py` pins, in a fresh interpreter, that both answers name the same file. A read-only config dir that blocks creating `trust/` keeps signing with the legacy file (chain continuity beats relocation). Rollback caveat: downgrading the binary after migration mints a fresh key at the legacy path; on re-upgrade that legacy key wins and replaces the trust-dir key, so chain entries signed BEFORE the downgrade will no longer verify — restore a consistent key from backup around a downgrade if chain continuity matters.
- **Key + log are on the sensitive-path floor:** the `trust` directory (whole-dir entry), the legacy `sel_hmac.key` leaf, `security_events.jsonl` and `security_events.d` are in `security._SENSITIVE_HOME_DIRS` ([security](security.md) owns the full enumeration), so the audited agent's `fs_read`/file-edit tools (gated by `is_sensitive_path()`) cannot read the key to forge the chain or rewrite the log. The gateway's own writer/reader (`sel.py` and its owner modules, `dashboard/handlers/debug.py`) opens the files directly and bypasses that gate. Residual: the key still lives in the agent's home namespace — a deeper out-of-process signer is future hardening.
- **Read paths pin the segment directory:** the read-side readers (`recent`, `verify_integrity`) open `security_events.d` itself through `_open_segment_dir` before enumerating; a directory that refuses to pin — planted link, non-directory, or vanished — contributes NO segments to any read (fail closed; a missing dir was already "no segments"), instead of being walked by name. Enumeration stays the bounded `_SEGMENT_SCAN_CAP` walk on every platform, but where the pin carries a descriptor it goes through `os.scandir(pin.fd)` — a path swap can neither redirect nor empty the scan (immune to the swap-mid-read-then-restore shape) — and only the identity-pin platform revalidates the directory's identity after the walk, failing closed on a mismatch. Where directory descriptors exist, every per-file open (`_open_segment` with `dir_fd`) also resolves RELATIVE to the pinned descriptor, so a swap after enumeration still cannot redirect a read; Windows has no directory descriptors, so its pin revalidates the directory's `lstat` `(st_dev, st_ino)` identity before each child open instead, with the residual between revalidations bounded by the rotation-time repair (`_ensure_segment_dir` unlinks a linked segment dir at rotation/prune). The per-file funnel (`O_NOFOLLOW`/`O_NONBLOCK`, descriptor `fstat` regular-file check, name↔descriptor identity) is unchanged, and the LIVE log is never pinned: its writer follows an operator's symlink, so its readers must too. Because the swap is itself tampering, `verify_integrity(detailed=True)` reports a THIRD outcome — `history_verifiable=False` with a `reason` — when the directory refused to pin (planted link, not a directory, an actual directory the OS refused to open, or one that vanished between the pin's `lstat` and its open — every pin failure except ABSENCE confirmed at first sight) or was replaced mid-verification, and the CLI (`kirocrew security verify`) and `GET /api/sel/verify` surface it (`Audit history UNVERIFIABLE` / `integrity: "unverifiable"`) instead of reporting intact over the live log alone; the CLI derives its count clause from the same pass's counts over every file it read in full (`the entries counted`), so tampered entries are reported as such rather than "intact". A directory that simply does not exist yet (fresh install) stays verifiable.
- Verification: `verify_integrity()` walks the chain and reports tampered entries. The chain alone cannot show that the newest records were removed from the end of the live log: what is left is a shorter chain that still verifies. The record below covers that.
- **The gateway records where the log ends** (`audit_end.py`): the process that holds the gateway lock remembers the last entry it saw, and that entry must still be somewhere in the log. Entries after it are fine, since other processes append too. It checks before each of its own appends and every 10 seconds, when it also takes in what other processes wrote. The disk copy, `<data home>/crew-log/audit-end/end.json`, is for the next start and for the CLI. It is under `crew-log/` because every sandbox hides that directory, those an earlier release started included; `trust/` stays sandbox read-write. The log is synced before the record that names its entry is written, so a crash or a power loss leaves an old record, never one ahead of the log. Rotation moves an entry and does not lose it: the record also keeps the entries that are still looked for, so a restart goes on with them. The clean-up by age is no loss either: the record keeps when the gateway took the entry in (`seen`), and the age counts from there, not from the date in the log line. Clean-up by count is not told apart from a loss: after the other processes filled every segment the log keeps (about 224 MB) while no gateway ran, the next start gives one notice, and confirming clears it for good. With no record yet, the gateway starts from the log as it is. An entry that carries a date more than a day old is not taken as the end, so the clean-up by age never takes one the gateway saw lately. The watch starts as an after-ready step (`cli_server._watch_log_end`), so no part of the start waits for it, and ends before the gateway lock is let go.
  - *What a person sees.* `verify_integrity(detailed=True)` answers `history_verifiable=False` with `end_missing=True`, the posture control `audit_surfaces` carries `history_notice`, and one bell note is raised (`notifications/audit_end_note.py`). The words name the time of the entry and claim no cause, because a log put back from an old copy looks the same. It stays until a person runs `kirocrew security verify --accept-end`, which leaves one answer file per loss beside the record for the gateway; an agent in a sandbox reaches neither, and a later loss needs its own answer.
  - *Nothing waits on it.* A failure to read or write the record is one warning in the gateway log; appends, actions and chats go on. A log or a record that cannot be read at the moment is looked at again, not reported as a loss, and such a record is not replaced. One search reads at most `_SEGMENT_SCAN_CAP` names and `_SEARCH_BYTES` bytes; past that it answers nothing, and the check reads unverifiable. Inside an agent's sandbox, which hides the record, `verify_integrity` answers unverifiable and says that the end was not checked, so `kirocrew security verify` exits 1 and `kirocrew security report` says so on screen and in the file. While the gateway cannot check the end, a first read of the record that fails included, `history_notice` says that.
  - *Limits.* A process that runs without the sandbox, the default on Windows, can rewrite the record as well, and so can code inside the gateway process. An entry that another process wrote and that is gone before the gateway's next look is not noticed, nor is one written in the last seconds before the gateway was killed or while none ran. The signing key is readable in the sandbox, so this shows that the newest entries are gone, not that others were added or rewritten.
- **Rotation records account for the segments:** a rotated log opens with a signed `sel_rotation` record naming the segment closed just before it and that segment's size at the rename (`previous_segment`, `previous_bytes`). `verify_integrity(detailed=True)` holds each such record to the file walked just before its own, which must hold at least that size, counting each valid record's body as the writer wrote it and its line end as read, up to one platform line ending (`sel_reader._history_gap`); otherwise it reports `history_verifiable=False` with a reason naming the segment, which the CLI and `GET /api/sel/verify` surface as above. It passes the absences retention leaves (the predecessor of the oldest file walked, when it does not exist, and listed segments deleted oldest-first during the walk). After each walk the pinned directory is listed again: a change in the listing (a newest segment not listed before the walk, a listing that comes back empty after a non-empty one, or a segment directory that was absent when the walk began and exists now) in a directory the pin still matches makes verification walk again from a fresh listing, up to `_VERIFY_WALKS` walks in all; a log whose listing changes during every walk reads unverifiable ("the log kept rotating while it was verified"). Nothing rewrites or shortens a closed segment; a crash that lost a closed segment's last writes before they reached disk or tore one inside its line end, a segment that exists but cannot be opened at that moment, an I/O error in the middle of the segment listing or of a file read ("the log could not be read in full"; `verify_integrity()` without `detailed` raises it instead), and a segment closed with Windows line ends and read on another OS (shorter line ends) also read that way.
- **A chain tip that cannot be read is unknown, never genesis.** Only an absent or empty log, or one with no parseable record, starts the chain at `""`. When the log is present but cannot be opened (held open without sharing, `EACCES`), `_read_last_hash` raises. Construction still succeeds: it logs a warning and marks the tip unknown, and the first append reads the tip again under its locks. A re-anchor whose read raises keeps the live-log identity it compared against, so the next append reads the tip again too. While the read keeps failing, the append fails like any unwritable audit: a `critical=True` audit is denied, and a best-effort batch is dropped and counted in `dropped_events` (the writer retries only a transient error, and `EACCES`, which a Windows sharing violation also raises, is not one).
- **The torn-tail separator reads one byte only when needed.** An append reads the log's last byte, to start a fresh line after a fragment a crash left, only when the opened log is not as this instance's own last complete append left it (`_own_end`: device, file id, size and write time, so a last byte changed in place is noticed too). On Windows each open of the growing log is another antivirus scan of it. A foreign append, a rotation, a log this instance never wrote and a write it could not finish all read the byte as before.
- **Construction records the live log's identity before it reads the tip.** The two reads take no cross-process lock, so another process can append between them. Identity first, that append leaves the recorded `(st_dev, st_ino, st_size)` older than the file, and the first append's size check re-reads the tip under the chain lock. Tip first, the identity would already count a record the tip does not know, and the first append would chain off a stale `prev_hash` that `kirocrew security verify` reports as tampering. A construction with nothing overlapping reads the tip once.
- Append-only: no in-place edits. Pruning never removes a parseable record from inside a chain: it closes the live log into a segment and deletes whole segments, so a routine prune leaves `kirocrew security verify` intact (see Retention)
- **Second protocol anchored on this key — domain-separated:** `session_pid_sig.py`
  authenticates the `session_pid_<pid>.txt` -> session-key mapping consumed by
  strict MCP identity resolvers. It does **not** sign with the raw
  `sel_hmac.key`; it derives a purpose-specific subkey
  (`HMAC(sel_hmac.key, "kirocrew.session_pid.sig.v1")`) so the sidecar MAC and
  the SEL audit chain never share a signing key — a MAC minted under one
  protocol is valueless to the other (no cross-protocol confusion/replay). The
  key file remains a single on-disk trust root; only `SecurityEventLog` ever
  *creates* it. **Recorded acceptance — widened compromise impact:** anchoring
  session identity here means compromise of `sel_hmac.key` no longer only
  permits forging the audit chain — it also permits minting valid
  session-identity sidecars and driving state-mutating MCP tools against
  another session (cross-session state mutation). The likelihood of compromise
  is unchanged (same sensitive-path floor); the *impact* grew, and any future
  hardening of this key (the out-of-process signer above) must
  treat `session_pid_sig` as a dependent of equal weight. See
  `docs/system-specs/modules/session.md` for the sidecar contract.

## Async Writer

`log()` is off the hot path: callers enqueue the event on an unbounded
`queue.Queue` (never blocking) and a single daemon writer thread drains it,
computing the HMAC chain in enqueue order and batching up to `_QUEUE_DRAIN_BATCH`
events into one `open()`+write. The writer starts lazily on first `log()` and
registers an `atexit` flush.

The singleton itself is warmed at gateway startup: both async server start
paths await `warm_sel_singleton()` (an `asyncio.to_thread(sel)`, best-effort)
before building the middleware chain, so when the warm succeeds
`_init_locked` — blocking file I/O — never runs on the event loop as a
handler's first touch, and non-critical call sites need no per-site thread
hop. A failed warm logs a warning and leaves that init retry to the
first later touch, on its caller's thread. `critical=True` writes are
synchronous by design and their call sites still offload themselves when
reached from the loop.

A process that cannot build the singleton at all, such as an MCP server in a
harness sandbox that hides `<config>/trust`, gets `_UnavailableSecurityEventLog`
from `sel()` when construction raises `OSError`. It drops non-critical events
with one warning and adds them to `dropped_events` once the log builds.
`critical=True` writes, reads and maintenance calls (`recent`,
`verify_integrity`, `prune`, `flush`) raise the construction error, and the
startup warm logs it. The next `sel()` tries to build the log again. A
trust-root key shorter than 32 bytes raises `SelHmacKeyTooShort` (a
`RuntimeError`) from construction, and `sel()` answers it with
`_UnsignableSecurityEventLog`: the same drop-and-raise contract, signing nothing
with the weak key, with its one warning naming the key file and the repair
(restore it from backup, or remove it to start a new chain). Its `recent` still
reads the live log, unverified, and leaves rotated segments out, since admitting
one needs the key. `sel_key_problem()` returns that repair line, so
`kirocrew security events` prints it as a warning above the events it lists,
`kirocrew security verify` prints it and exits 1, and `GET /api/security/posture`
sends it as the audit control's `recording_problem`, as it does the error that
stopped an `_UnavailableSecurityEventLog` (`api_security_posture` adds the field).
A log that opened but lost its latest events (`_drop_streak`: the writer gave up on a
batch, or the writer could not be started and the event was dropped or its synchronous
write failed) sends it too, naming the log file, until an event lands by any route:
the writer, the synchronous fallback or a critical write.
While it is set, Settings → Security hides that control's summary with its claim
that the chain is verifiable, and both the SEL audit logging row (closed or open)
and the SEL row under Defense-in-Depth Architecture show a "Not recording" warning
with the line under it, never the ok colour. The Defense-in-Depth row carries no
mark while the posture is being read, and reads "unavailable" with an error notice
when the read fails. Both sections read the posture again when opened and every 30
seconds while open, so the mark follows a log that stops or resumes recording.
Any other construction error that is not an `OSError` still raises from `sel()`.

Private-member authorization denials keep their typed 403 responses even when
SEL initialization or event submission fails. Their shared denial audit resolves
the singleton and submits the event in a worker thread, including after an
unsuccessful startup warm. Audit failure is diagnostic only: it cannot grant
access or allow the protected handler to read or mutate a resource. Critical
grant audits retain their audit-or-deny contract.

- **Durability**: eventually-durable, not synchronously-durable — a crash/kill
  can lose at most the events still queued. Acceptable for an audit log; the
  hot path (e.g. per-message skill triggering) no longer pays fsync/lock latency.
- **Read-after-write**: `flush()` runs before every read path (`recent`,
  `verify_integrity`, `prune`) and on exit. It waits on a pending-event counter
  (a `threading.Condition`, race-free vs a bare queue-empty check), bounded by
  `_FLUSH_TIMEOUT_SECS` so a wedged writer can't hang a read.
- **Hard exits**: the gateway's normal-shutdown exit, the in-place restart
  before its exec (`updates_apply._restart_gateway`) and the restart-exec
  failure exit (`platform_compat.exit_after_failed_restart_exec`) drain an
  existing SEL singleton with `flush_audit_queue_before_hard_exit`, which uses
  the teardown executor and an outer deadline, before the gateway.log tail.
  The in-place restart drains it the same way after its pre-exec stops and
  its half-second pause, during which the routes still serve, and before its
  exec, which runs no atexit handler either, so a row a stop writes
  reaches the log. The second-signal force exit
  drains on its own non-daemon `kc-force-exit` thread with the synchronous
  `flush_audit_queue`, once before its orphan sweep and once more before the
  gateway.log tail, and the graceful exit parks rather than drain or exit
  under it (see the gateway's Shutdown Sequence). These best-effort drains
  avoid initializing a trust root during exit.
- **Fallback**: if the writer can't be started, `log()` writes synchronously off
  the event loop; on it, a non-critical event is dropped with a warning.
- **Write failures**: when an append or the chain lock raises `OSError`, the
  writer retries the batch up to `_WRITE_RETRIES` times with a capped backoff.
  It does not retry an errno that cannot heal, or an append that may have left
  bytes on disk (the live log changed, or a stat could not tell). A batch it
  gives up on adds to `dropped_events`, a per-process counter that
  `GET /api/sel/verify` reports, and logs one ERROR per streak of failures.
  Each row adds 1. A repeated app token refusal summary has an integer
  `metadata.repeated` that is more than 1, and that row adds its count, because
  the refusals that it records have no row of their own. `_events_recorded`
  gives the count.
- **`sync=True`**: `SecurityEventLog(base_dir=..., sync=True)` writes each event
  inline (no thread) — used by tests that read the raw JSONL immediately after
  logging.

## Retention

Two bounds, and the tighter wins:

- **Age:** 365 days (`_RETENTION_DAYS`), pruned daily by the heartbeat service (`_PRUNE_TICKS`). The prune works on whole files, because the live log is one HMAC chain and cutting its head would make verification report tampering. Once the live log holds a record past the window, the prune closes it into a segment (with the usual `sel_rotation` record, and before 32 MiB if need be), and a segment is deleted once every event in it is past the window (one that cannot be dated keeps it; the segment's own `sel_rotation` record does not). A record can therefore outlive 365 days until its whole segment ages out: about twice the window on a quiet install whose events are dated normally. There is no fixed maximum, because segments go oldest first and one that is kept (an undatable event, a line over 4 MiB, a failed read or delete) also holds back every later one until the segment count trims it.
- **Size:** the live log rotates at 32 MiB (`_SEGMENT_MAX_BYTES`) and only the newest 7 closed segments are kept (`_SEGMENT_KEEP`), so on a busy host evidence can age out before 365 days. A segment the age prune closes counts too, and each prune that takes the rotation lock ends by trimming to the count, because a quiet log may never reach a size rotation.

The age prune closes a clean live log by the rename alone, so it needs no space for a second copy. It copies the log's parseable lines to a `.sel_prune_*.tmp` temp beside it and replaces the log with that copy in three cases only: to drop a blank or unparseable line (a torn append), which no `prev_hash` names; to shorten line ends longer than this platform's (a log written on Windows and moved to another OS), which verification would count short of the recorded size; and to close a log an operator relocated through a symlink, because segment readers refuse a link. The last leaves a regular live log in the data home and the old file where the link pointed. A process killed inside that rewrite leaves the temp behind, so each live rewrite first deletes every `.sel_prune_*.tmp` there. It does this under the cross-process rotation lock that every live rewrite holds, so the temp of a prune still running is never one of them. The deleted temps hold no record the live log lacked, because their replace never ran. A prune that cannot take the rotation lock skips the live log and leaves the temps alone.

An operator raises the keep count with `sel.keep` in `config.json` (with the `config.local.json` overlay), up to `_SEGMENT_KEEP_CEILING` (64). The ceiling bounds the daily prune: `_prune_segments_locked` reads each aged-out segment in full under the install-wide chain lock, during which loop-side critical audits fail closed, so a raised count lengthens that hold to at most 64 x 32 MiB (about nine times the 7-segment worst case). It is a core-owned section the config schema does not model (`validation._CORE_OWNED_TOP_KEYS`), so Crew never writes a default copy of it. Size, a lower count and the age bound are not tunable: raise-only keeps the shipped bounds as the floor.

Every process that writes the log can rotate and trim it, each at its own moment, so the count must reach every one of them and none may trim below a count it did not just read:

- `sel_rotation._read_operator_keep` reads the config files beside the log through the loader's endorsed read. A clean read answers the count (absent or null = the default, out of range = clamped with one warning); anything else answers "unknown": an unreadable or malformed file, a wrong type, or a file this process read before and now finds missing (an editor's save window).
- The writer thread reads it at the top of each batch that may rotate, before the chain lock (`_refresh_operator_keep`), so the read holds no lock a critical audit fails closed on. The daily prune reads its own count the same way, before its locks, and leaves the writer's copy alone.
- `_enforce_segment_retention_locked` trims to the operator's count only in a batch whose own read was clean (`_keep_fresh`); any other batch keeps up to `_SEGMENT_KEEP_CEILING`. A batch that reaches the cap while it waits for the chain lock still rotates and trims only to the ceiling; the next rotation's read trims the rest. An unknown read never falls back to 7, the setting that deletes the most, and never leaves the count unbounded.
- A `config.json` missing when read counts as unknown once this process has read it, or once the gateway has recorded a saved copy of it (`loosening_provenance.endorsed_bytes`): either way it is an editor mid-save, not an absent file. Where the sandbox seals the file the reader is served that copy instead and never sees it missing.
- Residuals: a process from an earlier release still trims at 7. A malformed `config.json` makes every process keep up to the ceiling until it is fixed. A deleted `config.json` does the same until the gateway recreates it at its next start. A deleted `config.local.json` does the same in each process that had read it, until that process restarts. A process whose first read lands while an editor rewrites `config.local.json`, or rewrites a `config.json` whose saved copy is unreadable, reads only what is on disk and trims to that.

## Integration Points

| Surface | What's Logged | Module |
|---------|---------------|--------|
| Slack handler | `tool_invocation` rows (`operation` = tool name; `outcome` invoked / denied / approved / rejected / …) for tool calls and every permission decision | `slack/handler_runtime/permission_ladder.py` |
| Dashboard chat | `tool_invocation` rows (`operation` = tool name; `outcome` invoked, `refined` and every permission decision). A `tool_call_update` writes `refined` only when it changes the call's title or kind from the values last recorded for that `tool_call_id` in the turn; a field the update omits keeps the recorded value. An id the turn cannot tie to exactly one call (too long, past the turn's id cap, or shared by two calls after redaction) logs every update. A call whose card outlives its turn's wait writes a `rejected` row with `metadata.reason=approval_deferred` when it is declined for now, then one row under the same `request_id` for how the card ended: the late answer (`reason=late_answer`, with `answered_by` when a mode or a yes for the session gave it), or the host closing it (`by=host`, `reason` `stopped`, `cancelled` or `card_retired`). The call made again writes its own row. An `auto_approved` row for a deny-rule override (`metadata.reason=deny_override`) names in `metadata.answered_by` what answered: `yolo`, `trust`, `approve_for_me`, or `session` for an earlier yes to that kind of rule in the session; one a mode gave a sub-agent's request that brought neither its arguments nor a verified identity carries `metadata.unverified_child` | `dashboard/chat_turn/tool_rows.py` (invoked, refined), `tool_approval.py`, `grant_override.py` and `permission_prompt.py` (the permission decisions), `approval_defer.py` and `dashboard/deferred_approvals.py` (a card that outlives its turn's wait) |
| Transport permission floor | `tool_invocation` refusals from `permission_floor.audit_refusal` (`source=transport_floor`, `outcome=rejected_transport_floor`, `caller_identity` the calling session's key); a path the gate could not verify within the resolver budget also records `metadata.resolver_branch` (`<stage>.<cause>`, e.g. `candidate.pool-saturated` or `roots.filesystem-stall`: the `StallStage` and `StallCause` ids of the raise that refused, built from enum ids alone so it is never path-derived) and `metadata.stalled_prefix`, the prefix that stall is charged to: the real prefix for an anchor stall (`$HOME`/`KIROCREW_HOME`-derived) and for a candidate stall whose prefix is a leading portion of the raw path the reason quotes, otherwise a fixed `<expanded-withheld>` marker, so a prefix the gate built by expanding a `$VAR`, `~` or a relative base the agent only named indirectly never reaches `stalled_prefix` (`_loggable_stall_prefix`) | `permission_floor.py` |
| Batch write guard | `tool_invocation` refusals from `batch_guard.audit_refusal` (`source=batch_guard`, `outcome=rejected_batch_guard`, `metadata.mechanism=batch_write_guard`, `metadata.cause=batch_read_write`, or `batch_write_run` for a KAS shell command batched after an unfinished file write); on by default, a timing refusal, never a security one | `acp/batch_guard.py` |
| ACP session cancel | `approval_cancel` rows with `outcome=rejected_on_cancel` for approvals pending when the session is cancelled | `acp/client_turn_control.py` |
| Chat persist seams | `output_anomaly` / `options_footer_glued_text` (`outcome=labelled`, `source` from the turn's session key, `metadata` `{count, chars, preview (redacted, 200 chars), directive_shaped}`) when a persisted turn carried text glued to its own `[OPTIONS:]` footer; skipped while SEL is cold so the first open never runs on the event loop | `dashboard/chat_turn/segment_flush.py` (`_log_glued_footer_text`) |
| TaskRunner | `tool_invocation` rows for permission decisions during decomposition and step execution | `task_planner.py`, `tool_permission.py` (`TaskrunnerRows`, through `task_executor.py`'s `sel`) |
| Subagent | Permission requests during subagent execution. A deny-rule override no person clicked names in `metadata.answered_by` what passed the rules: `yolo`, `session` for an earlier yes to that kind of rule in the chat, or both. A request that brought no arguments carries `metadata.child_args_unverified`, with `child_mcp_identity` when its identity is verified and `unverified_child` when a mode answered one that is not | `tool_permission.py` (`SubagentRows`, through `subagent.py`'s `sel`) |
| Background tasks | Permission requests via `_resolve_permission()`, plus an `invoked` row (`source=llm_helpers`, no session key) for each `tool_call` frame `stream_and_collect` reads, which records the call, not a decision; a person's yes writes `approved` with `metadata.reason=interactive_approved`, and a yes given with nobody asked (a setting, YOLO, Trust, the heartbeat's list) writes `auto_approved`, with no reason when none was recorded; a pooled task's own floor (`turn_floor`, `apps/agent_turn_limits.py`) refuses as `denied` with `metadata.mechanism` `turn_allowlist`, `turn_budget`, `unattended_grant`, `unattended_work_dir` or `unattended_audit` | `llm_helpers_parts/tool_approval.py` |
| App unattended tasks | A critical `approval_pending` `tool_invocation` row (`source=app_agent_turn`, `metadata.app`, `metadata.unattended`, the task's session key) written before an unattended pooled task's call goes to the hook gate; an unwritable one refuses the call. The gate's verdict then writes the `auto_approved` or `denied` row above; a grant that ended before the approval was sent writes a `denied` row (`metadata.mechanism` `unattended_grant`) from `_resolve_permission`'s `turn_withdrawal` instead. A task grant, or a worker slot's, refused because a stop of its app began writes an `api_access` row (`source=worker_auto_approve`, `operation=worker_auto_approve:mint`, `outcome=refused_app_stopping`). A task refused before its session opens writes the `agent_turn` denial row of `spawn_sdk._audit_spawn_denied` | `apps/agent_turn_unattended.py`, `llm_helpers_parts/tool_approval.py` |
| MCP tool calls | the `tool_invocation` rows the shared audit wrapper writes for MCP tool calls (`source=mcp`, `operation` = tool name, `outcome` completed / failed, `error` `validation_failed` / `execution_failed`); an `execution_failed` answer that ends in ` [code]` or ` [code, field=...]`, where the code is a lowercase letter then up to 63 lowercase letters, digits or `_` (the work-ledger tools' documented codes, e.g. `crew_log_off`), records that token as `metadata.code`. Only the answer's tail is read, so any answer text that ends this way (a caller-chosen field value included) records its token; no other part of the answer is logged. An app whose MCP server runs its own stdio loop writes the same row shape through `ctx.audit.record_tool_invocation` or `audit_log().record_tool_invocation` (App Kit level 92): `caller=app:<name>`, `source=mcp`, `operation` = the tool, `downstream_service=<name>:<server>`, `outcome`, `tool_kind`, `request_id` and `error` as the app gives them, and `critical=true` when the app refuses the call unless the row lands. Every row is written only under the name the gateway gave the app, so a server whose data home is not the gateway's writes none (`app-kit-platform.md` §40) | `mcp_shared_calls.py` (`call_tool_with_logging`), `apps/audit_sdk.py` (`record_tool_invocation`) |
| Tool gate refusals | every `tool_invocation` row a surface writes for a `HookManager` deny verdict (`error=hook_deny` on dashboard chat, Slack, the task runner and its decomposition, subagents, the webhook and `kirocrew chat`; `metadata.mechanism` `always_deny_hook` / `policy_deny` on a `HOOK_BASED` or `READ_ONLY` background turn) records the gate row that refused as `metadata.rule_id`, the key `failure_recurrence`'s signature reads: the verdict's `ToolHookResult.tier`, a `GATE_TIERS` row or per-target rule name (`sensitive-bash`, `deny-rules`, `governance`, ...), never the rule's pattern, the path or the command. The messaging `TurnDriver`'s refusal row is an `api_access` `tool_permission` row, not a `tool_invocation` one: for a gate deny (`reason=hook_deny`: the Slack transport and every other messaging channel) it carries the same name as a `rule_id=<name>` token in its `resources` (the `last_deny_rule` each channel's gate keeps: `build_tool_gate`'s, Discord's reason-less copy of it, and the Slack transport's and Telegram's own gates), which `failure_recurrence` does not read; a busy gate's `reason=gate_unjudged` row carries none. A deny no row decided (a gate crash, a busy gate) records none, as do a dashboard deny-override card's refusal (it keeps its own `metadata.reason`) and a row built from a gate answer that is only a reason string (`permission_floor.refusal_for`: agent channels, the eval runner, an `AUTO_APPROVE` background turn, the transport floor's own refusal rows); a background turn's own deny scans, which run before the gate is asked (`mechanism` `always_deny` / `always_deny_input`, or `policy_deny` for a pinned rule), record none either | `tool_permission.py` (`HookGate`, `SubagentRows`, `TaskrunnerRows`), `dashboard/chat_turn/tool_approval.py`, `slack/handler_runtime/permission_ladder.py`, `task_planner.py`, `dashboard/handlers/hooks.py`, `cli_chat.py`, `llm_helpers_parts/tool_approval.py`, `messaging/driver.py`, `messaging/dispatch_tools.py`, `slack/transport_dispatch.py`, `telegram/dispatch/turn_engine.py` |
| Owner-listed loopback tunnel ports | A `deny_exception` row (`source=security`, `outcome=allowed`, `operation` = the command, `resources` `deny_pattern=<ssh-self pattern> port=<ports>`, `metadata` `{deny_pattern, mechanism: ssh_self_forwarded_port, rule: sandbox-escape-ssh-self, port}`) each time the ssh-to-self floor lets a loopback ssh-family command through because every port it names is on the owner's list. Written before the command is allowed; a failed write keeps the refusal. The list's own writes are `api_access` rows `security.ssh_forwarded_ports.add` / `.remove` (`source=cli`; `resources` the port, or the refusal reason) | `security/ssh_forwarded_ports.py` (`lift_floor_hit`, called by `deny_gate.is_denied`), `cli_security_ssh_ports.py` |
| MCP core tools | `spawn_run`, `learn_add`, `task_run` calls and outcomes | `mcp_core.py` |
| MCP cron tools | `cron_add`, `cron_remove`, etc. calls and outcomes | `mcp_cron.py`, `mcp_cron_vet.py` |
| Session directives | Structured monitor create/update/stop application outcomes; every refusal records `denied` rather than `success` | `dashboard/session_directive_apply.py` |
| Connected-computer local permissions | One event per committed share, local revoke, Off or reset, after the vault transaction outside its retry callback. Caller is the entry point's HTTP subject, `cli` or `desktop-host` when known, otherwise `connected_computers`. Resources are ids/counts only, never credentials or fingerprints. Local HTTP success wrappers do not duplicate it. Remote CLI enrollment/revoke/remove/scoped forget emit once at the CLI entry point with caller `cli`; the remote registry emits none | `connected_computers/permission_audit.py`, called by shared local grant operations and remote CLI entry points |
| Dashboard API | All POST/PUT/DELETE operations via middleware, except a repeated app token refusal its window's summary row counts (`origin.AUDIT_COUNTED_KEY`), plus allowed and denied project-skill trust, app-slot, saved-workflow, strict session-monitor read authorization, and in-app update authorization decisions (`update.arm` / `update.approve` / `update.one_click`, the last for a same-channel update the dashboard owner installs with one click; denial audits are best-effort, while a granted approval or one-click install fails closed when its audit is unwritable) | `dashboard/server_runtime/middleware_chain.py`, `dashboard/server_runtime/security_middleware.py`, `dashboard/handlers/prompts_caller_gates.py`, `dashboard/handlers/prompts_skill_catalog.py`, `dashboard/handlers/workflows.py`, `dashboard/handlers/autonudge.py`, `dashboard/handlers/updates_step_up.py` |
| ACP worker-pool audit | Per-`tool_call` `invoked` `tool_invocation` (`source=subagent`), bounded by `_SEL_AUDIT_TIMEOUT_SECONDS` (5.0s) and offloaded off the event loop so a wedged SEL backend never gates dispatch. One emitter: the knowledge LLMPool via `AcpClient._maybe_audit_tool_call` (gated on the `audit_source` ctor param, offloaded to `subprocess_executor()`) | `acp/client_tool_events.py`, `acp/client_timeouts.py` |
| Structured monitor mutation audit | Critical `monitor_update` / `monitor_stop` invocation records are audit-before-mutation. Both singleton resolution and the synchronous write run in a worker thread, so SEL initialization or disk latency cannot block the gateway event loop | `autonudge_authz.py` |
| Structured provider probes | Credential-free invocation and completion/failure events; protected-binary resolution failures (the `gh` resolver included), refused owner credentials, revoked GitLab hosts, and incomplete or malformed Bitbucket credentials also record `denied`. On `monitor.<cli>_probe` (`glab` or `az`), `monitor.gh_probe` and `monitor.bitbucket_probe` each `denied` or `failed` row's `error` is one fixed word (`executable_not_found`, `executable_untrusted`, `unsupported_provider`, `authorization_refused`, `host_not_allowlisted`, `credentials_incomplete`, `credentials_malformed`, `exit_nonzero`, `timeout`, `output_too_large`, `output_not_utf8`, `provider_error`), never a target, argv, credential or output. Denial audit failure never allows the rejected request | `monitoring/provider_cli.py`, `monitoring/azure_devops_pull_request.py`, `monitoring/gitlab_merge_request.py`, `monitoring/github_pull_request.py`, `monitoring/bitbucket_pull_request.py` |
| Token auth | `internal_auth`, `app_scope_check`, `dashboard_sessions_revoked`, `refresh_token_initial_mint`, `nonce_evicted` (`source=token_auth`) | `dashboard/token_auth.py`, `dashboard/token_auth_tokens.py`, `dashboard/token_auth_app_scope.py` |
| Refresh tokens | `refresh_token_use`, `refresh_token_logout`, `access_cookie_revoked` (`source=refresh_tokens`) | `dashboard/handlers/auth_refresh.py` |
| Connected computers (preview) | `connected_computer_connect` for every connector admission and refusal (`caller` = the device id, or `connector` before one is known); `connected_computer_revoke` / `connected_computer_remove` (`outcome=ok`, `resources` = the device id) after Disconnect or Remove has withdrawn the credential. All `source=connected_computers`; a failed write never decides the connection or undoes the withdrawal | `connected_computers/ws_route.py`, `connected_computers/remote_routes.py` |
| ACP transport | `tool_invocation` row (`operation=kiro_cli_security_filter`, `tool_kind=client_built_in`, `outcome=denied`, `metadata.reason=tool_interrupted_marker`, `source=acp`) when kiro-cli cancels tool uses in a turn, plus one `tool_invocation` row for each Claude call that never asked in a requested-`auto` session, or in one that did not request `auto` but that Crew confirmed in `auto` at its start, while the Auto mode switch has not moved it and its latest mode report (`_claude_reported_mode`) still names `auto`: its terminal status (`auto_approved` when completed), or, in a requested-`auto` session, `interrupted_by_policy` when an installed-ceiling or unexpected-approving-report stop ends the call before any row has settled. The interruption path settles every id the turn in flight observed and builds their rows before the stop, then writes them after it, bounded and off-loop on the client loop, so a racing terminal update cannot duplicate one. Every interrupted row is `claude_unattributed` with reason `claude_unasked_call` because its following permission request may still be unread; `permission_mode` retains the confirmed mode. A frame still unread in the pipe is outside that snapshot: an already observed call may be recorded as `interrupted_by_policy`, while a call not yet observed gets no row. Requested-mode `mode_change:claude_auto` rows reached from the ACP loop use `asyncio.to_thread`, so first-use singleton initialization stays off the loop; the installed-ceiling deny hook already runs on its policy-install thread and writes directly. | `acp/client_turn.py`, `acp/client_tool_events.py`, `acp/client_claude_mode.py` |
| Browser sign-in from the vault | One `api_access` row per vault fill (`browser_ask_vault_fill`, `outcome` = the fill's outcome word, or `unusable` when the picked login no longer fits) and per save (`browser_ask_vault_save`, `ok` / `failed`), `source=browser`, `resources` = the ask's origin and the item NAME. Never a username, password or page text | `dashboard/handlers/browser_ask.py` (`_vault_audit`; operation names from `browser_harness/vault_fill.py`) |
| Browser file upload | One `api_access` row per file of each `upload` attempt that reaches the path check (per entry as given when it is refused before a folder or glob is expanded), `operation=browser.upload`, `caller=browser`, `source=browser`, `resources` = `path=<the path asked for> size=<bytes>` (no size when the path was refused), `outcome` = `ok` or the refusal code. Never the file's content | `browser_harness/upload.py` |
| AWS hand-out | One `api_access` row per call of the AWS access tool (`operation=aws_access`) and per hand-out request (`operation=aws_handout`), `outcome` `ok` or `denied`, `resources` = the identity and profile. A hand-out names the session the identity was confirmed in (`confirmed_in=`), and a tool call names it when it rode on a person's earlier yes. Each names the mode too when Trust or YOLO confirmed with no card (`confirmed_by=trust` / `confirmed_by=yolo`), so every hand-out that rests on a mode's yes shows it. Never a credential | `aws_vend/access.py`, `aws_vend/handout.py` |
| MCP server lock refusals | One `api_access` row per refused MCP Servers removal, `outcome=denied`, `caller=dashboard`, `resources` = the server name: `operation=mcp_builtin_disable_refused` when a route is asked to switch off or remove one of Kiro Crew's own servers, and `operation=mcp_app_owned_remove_refused` when a route is asked to uninstall a server an installed app declares (the row's `app`; the route answers `409 mcp_server_app_owned`). Written before any file is touched, so a denied row never pairs with a partial write | `dashboard/handlers/mcp_agent_sync.py` |
| kiro-cli MCP sign-in copy | One `tool_invocation` row per kiro-cli token or registration file the once-per-install copy of the Kiro CLI harness's MCP sign-ins opens (`operation=internal_read.mcp_grant_import.kiro_cli_sign_in`, `source=hooks`, `outcome` `success`, `missing`, `unreadable`, `not_regular` or `too_large`). `success` is written critical: a file whose `success` row cannot land is dropped and the copy runs again at the next start. Never a value, url or path | `mcp_grant_import.py`, through `hooks.emit_internal_read_audit` |
| App enable / disable | One `api_access` row per enable or disable, `operation=app_enable` / `app_disable`, `outcome=completed` or `failed`. The dashboard routes write it with `caller=dashboard`, `resources` = the app name. The CLI's file-only fallback (no gateway answered, which on native Windows is every call) writes it with `caller=cli`, `source=cli`, and a completed row's `resources` is `app=<name> host_exec=granted` or `host_exec=revoked`, the grant state the manager verified before returning success, and a failed row's is `app=<name>` with the error. As on the dashboard, the enable's completed row is written after the app's resources and crons register, and a registration that raises writes `failed`; the disable's row is written after its teardown, and a teardown that leaves resources behind writes `failed`. A CLI call a running gateway took writes only the dashboard route's row | `apps/routes_enable.py`, `cli_commands_app.py` |
| App web origins | One `api_access` row per request the app web origin router decides: `granted` when it relays to the app's backend (reads included), `denied` when it refuses (`source=app_web_origin`, `caller=app_web_origin`, `operation=<method> app web origin`) | `apps/app_web_origin.py` |
| Installed apps | `api_access` rows an app writes about its own decisions via `ctx.audit` (`source=app`, `caller=app:<name>`, `operation=<name>.<verb>`). Attribution is minted from the app name the context was built with, so there is no `caller=` parameter to pass the wrong value into; it is cooperative, not unforgeable, since in-process hook code can construct another app's SDK or reach `sel()` directly; `record` swallows a write failure, because auditing must not break the operation it only describes, and `record_or_raise` (App Kit level 17) writes the same row with `critical=True` and raises, for an action that must not run unrecorded, only under the name the gateway gave the app (`app-kit-platform.md` §40), and `record_tool_invocation` (level 92) writes the `tool_invocation` row of a call to the app's own MCP server (the "MCP tool calls" row above) under that same rule for every row; `outcome` is not narrowed to a vocabulary (rewriting it would record something other than what happened), and the SDK adds no scrubbing of its own: `log_api_access` puts `outcome` through `_redact_and_clip` for every caller, because this seam is what turns that slot from an in-tree constant into caller text and the fix belongs at the boundary all fillers cross | `apps/audit_sdk.py` |
| App pod calls | One `api_access` row per `ctx.pods` call (App Kit level 79), allowed, refused or failed, `caller=app:<name>`, `source=app_context`, never the pod credential: `operation=pod.api`, `resources` = `name=<pod> method=<METHOD> path=<path without its query, 200 characters> status=<n>`, or `operation=pod.token`, `resources` = `name=<pod> ttl=2h`; `outcome` `allowed`, `denied` (`error` = the refusal code, with the pin compare's reason for `checkout_mismatch`) or `failure` (`error` = `status=<n>` for a non-2xx answer, else the exception's type name). A mint the owner gate refuses also carries that gate's own `non_owner_block` row | `apps/pods_sdk.py` |
| App pull request reads | One `api_access` row per `ctx.source` call (App Kit level 97), `caller=app:<name>`, `source=app_context`, `operation=source.pull_request.read` or `source.pull_request.checks`, the route's own names; `outcome` `completed`, `denied` (`error` = the grant's refusal code, `not_declared`, `not_approved` or `not_enabled`) or `failed` (`error` = `invalid_request`, written as the route writes the same input though the app is refused, `provider_error`, `capacity_exhausted`, `request_cancelled` or `redaction_unavailable`); no `resources`, never the URL or a credential. A fill that starts a provider CLI also writes the existing `provider_cli` tool row | `apps/source_sdk.py` |
| Owner forgets an app host | One `tool_invocation` row `cloud_launch_forget`, `session_key=dashboard:cloud`, `request_id` = the job id, `error` = `may remain: <stack or tag>`, when the owner forgets an app's host record whose removal kept failing (`POST /api/cloud/launch/{id}/forget`); a refused attempt is a `cloud_launch_forget` `denied` row (`error` = `forget not allowed yet`, or the owner gate's reason) | `dashboard/handlers_cloud_launch_close.py` |
| App remote hosts | One `api_access` row per `ctx.hosts` call (App Kit level 105), `caller=app:<name>`, `source=app_context`, `operation` `hosts.overview` (`resources` `providers=<n> hosts=<n>`), `hosts.providers`, `hosts.limits`, `hosts.list`, `hosts.launch`, `hosts.status` or `hosts.remove`; `resources` names the host's job id, lane and size (`job=<id> provider=<lane> size=<key>`) or a count, never the profile, a key or a token; `outcome` `allowed`, `denied` (`error` = the refusal code) or `failure` (`error` = the exception's type name, or `teardown_unconfirmed` when the lane's teardown did not remove the host). A removal the lane has accepted but not yet confirmed adds ` state=removing` to `resources`. A later check of that removal writes `hosts.confirm` (from `ctx.hosts` reads with `source=app_context`, from the sweep with `source=app_hosts_sweep`) only when it confirms the host gone or fails, never for a check that finds it still there. The lifetime sweep writes `hosts.expire` with `source=app_hosts_sweep`, as the app that launched the host, on each attempt, a retry after a failure included; an attempt for a removal asked before the lifetime ended writes `hosts.remove` with that source. Level 109 adds `hosts.pod.up`, `hosts.pod.status`, `hosts.pod.restart`, `hosts.pod.down`, `hosts.pod.logs`, `hosts.pod.api`, `hosts.pod.open` and `hosts.pod.close` (`hosts.pod.<invalid>` for an unknown verb), whose `resources` name the job and the pod (`job=<id> pod=<name>`), for `up` the commit's first 12 digits, for `api` the method, the path without its query and the status, and for `open` the local port; never a token | `apps/hosts_sdk.py`, `apps/host_pods_sdk.py` |
| App webhook connections | One `api_access` row per `ctx.webhook_connections` call (App Kit level 112), `caller=app:<name>`, `source=app_context`, `operation` `webhook_connection_create`, `webhook_connections`, `webhook_connection_rotate` or `webhook_connection_remove`, `outcome` `success` (`resources` names the connection id, and on a create its target) or `denied` (`error` = the refusal code); never the token | `apps/webhook_connections_sdk.py` |

## APIs

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/sel/events?limit=N` | Recent security events (max 1000). **Owner only** — the rows name the resources a security decision was about, and a dashboard session is not by itself the owner, so every other caller gets `403 owner_only` from the shared owner gate and the refusal is itself audited. A session signed before an owner was configured keeps its bootstrap subject and is refused too, and so is a former owner's session (its token carries the signed `owner_mint` claim, and the owner id has since changed or been cleared); such a caller gets `401 stale_session_reauth` instead: re-signing in is the remedy, and a token refresh preserves the subject. A session minted without the claim keeps the generic denial until one fresh sign-in. A read that succeeds is audited as well, so the trail distinguishes an untouched log from one the owner has read. |
| GET | `/api/sel/recurring-failures` | Recurring agent tool failures of the last 7 days, trended against the week before (`failure_recurrence.scan`, at most 50, most hits first), for the Memory page's Repeated failures card. **Owner only**, through the same gate as `/api/sel/events`, and the read is audited (`sel.failures.read`). A row carries tool kind, MCP tool name, rule id, normalized error, the source most of its rows carry, counts and trend; never a session key or command text. It sits under `/api/sel/`, not `/api/lessons`, because `/api/lessons` is a mixed internal path an MCP caller reaches with the internal secret. |
| GET | `/api/sel/verify` | HMAC chain integrity check. Any authenticated dashboard session (no owner gate), because it returns counts and a reason only, never event rows or resource names: `total`, `valid`, `integrity` (`ok` / `compromised` / `unverifiable`), `tampered`, `detail` (the reason text, empty when verifiable), and this process's `dropped_events` |

## CLI

```text
kirocrew security events [-n LIMIT] [--since AGE_OR_TIME] [--until AGE_OR_TIME]
                         [--operation V] [--outcome V] [--source V] [--caller V]
                         [--format text|jsonl|csv] [--out FILE] [--by-type]
kirocrew security verify
```

`events` defaults to 20 rows. `--since` and `--until` accept relative ages such
as `30m`, `2h`, and `7d`, or ISO 8601 dates/timestamps.

`--operation`, `--outcome`, `--source` and `--caller` each keep a row only when its
`operation`, `outcome`, `source` or `caller_identity` equals the value exactly (no
pattern); several flags must all match. The time window applies first, then the field
filters over at most 50,000 of the newest rows in that window (`sel_filter.CLI_SCAN_LIMIT`),
then `-n` cuts the result. A scan that used the whole budget without filling `-n` prints a
note on stderr: set an earlier `--until` to reach older rows. With no field flag, the
log's own `recent` answers as before.

`--format jsonl` or `csv` writes every match oldest first (unless `-n` was typed) to
stdout, or with `--out FILE` to a new owner-only file; an existing `FILE` or
`FILE.manifest.json` is an error and nothing is written. The manifest holds the filters,
window, row count, first and last timestamp and `entry_hash`, `scan_capped`, `sha256`. CSV cells that start with `=`, `+`, `-`, `@`, a tab or a CR get a leading `'`.

`--by-type` prints, instead of the events, one line per `event_type` (as text, through
`safe_terminal_line`) with its count and stored bytes, most bytes first, then the total
for the counted rows (not the size of the log files) and the timestamps of the oldest
and newest row counted, with the window when one was given. It honours the window and
the field filters and reads every row in that window from the live log and the admitted
closed segments through the same window walk `recent` uses
(`sel_reader._iter_window_rows`, counted by `sel_filter.count_by_type`): no rows are
held, so `CLI_SCAN_LIMIT` does not apply and memory grows only with the number of types.
Bytes are each counted row's stored line length, its line ending included (CRLF, two
bytes, on Windows). `-n`, a `--format` other than `text` and `--out` do not apply to
it: each one typed prints a `warning:` line on stderr and is ignored. It writes
nothing. A rotation that lands during the walk can
count the segment it just closed twice (at most one segment); the oldest and newest
timestamps show the span that was counted.

## Thread Safety

Singleton pattern. Two locks guard the chain, and they are always taken in this
order: the cross-process **chain lock** first, then the in-process
`threading.Lock`.

`threading.Lock` guards the chain state (`_last_hash`) and the file append inside
one interpreter, held only by the writer thread (and the synchronous fallback /
`prune`), never by enqueuing callers. Enqueue is lock-free via the thread-safe
`queue.Queue`.

A `threading.Lock` cannot order the gateway against the MCP server stdio
processes, which are separate processes sharing one log file — each holds its own
singleton with its own cached chain tip, so two of them chaining off the same
`prev_hash` fork the HMAC chain permanently. Cross-process ordering therefore
comes from an advisory lock on a sidecar file, `trust/security_events.lock`. The
sidecar lives in the trust subdirectory (owner-only, inside the sensitive-path
floor) so the audited agent cannot unlink or hold it out from under the writers;
a linked or hard-linked sidecar is refused rather than followed.

Which file is locked is resolved **per acquire**, and the rule every branch of
that resolution obeys is that only a condition NO actor can flip between two
writers' acquires may select a target — a target that differs across two
concurrent writers is two flocks on two inodes, the fork the lock exists to
prevent. On the healthy path it is the sidecar under `trust`, decided from one
property of that DIRECTORY (whether it can be created, and whether it is a real
directory rather than a link) and never from the sidecar path's own spelling of
where the key lives: the key's location differs BETWEEN PROCESSES on one
directory (an install whose migration fails keeps signing from the legacy
location while a sibling that completed it reads the relocated one), so a lock
path read off the key hands those two writers locks on DIFFERENT inodes, whereas
a directory's permissions are a property of the filesystem that every writer
reads the same answer from. A linked `trust`
is refused as well as an uncreatable one: `mkdir(exist_ok=True)` cannot detect
it, because its `EEXIST` check follows the link and reports the target as a
usable directory, so the sidecar would be created inside storage the audited
agent controls and could be swapped between two writers' acquires. In both
cases the lock falls back to the legacy key file — opened WITHOUT `O_CREAT` so a
0-byte key is never minted — rather than failing every append; where the
fallback does not apply there is no protected file to serialize on and the
failure surfaces, which `_flush_batch` turns into a rollback or a denied
critical audit.

What ADMITS that fallback is that this process RESOLVED its HMAC key at the
legacy location (`_hmac_key_file`, settled once at init), never that a file
merely EXISTS there. The existence test is not safe to gate on: `sel_hmac.key`
is a sandbox read-write leaf just as `trust` is, so the audited agent can drop a
file at the legacy path on an install whose trust dir is perfectly healthy, and
the lock path never reads its bytes — so it could arm the fallback at will, then
trigger one writer's refusal and leave that writer on the legacy key while its
sibling held the sidecar. Keying on where this process actually signs means a
planted file buys nothing, and it is the install-wide fact the fallback was
always argued from: a process signing at the legacy location is one whose trust
dir `_load_or_create_hmac_key` could not create or migrate out of, so the legacy
key is what every writer there signs from. The legacy FILE is itself agent-
writable, so on an install signing there the agent can replace it between two
acquires and reach the same fork; that is deliberately undefended, because an
agent that can rewrite the key signing the chain can forge any MAC on it
directly, which is strictly more than forking it.

That directory screen and the sidecar's own open are separate syscalls, so the
screen alone leaves a window: `trust` is the one component below the log
directory the sandbox grants the audited agent read-write, so it can replace the
directory after the check, and BOTH writers' screens then pass truthfully while
their opens land in different directories — two flocks on two inodes, the forked
chain the lock exists to prevent, and invisible to a by-name screen. The
directory is therefore PINNED by descriptor the moment its screen is still the
truth (`_pin_lock_dir`: `O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK`, a descriptor
`fstat` directory check, and a name↔descriptor `(st_dev, st_ino)` identity check
that makes the flag degradation safe), and the sidecar is opened RELATIVE to
that descriptor — so the directory screened IS the directory the sidecar is
opened inside, and a later swap of the name cannot redirect it. A pin refusal
FAILS THE ACQUIRE and never selects another target, which is the one place the
fallback above does not reach: the two screens before it are filesystem
properties every writer reads alike, whereas the pin raises precisely when it
catches `trust` being REPLACED mid-acquire — per-acquire, agent-triggered, and so
able to be true for one writer and false for the next. Routing it into the
fallback would hand those two writers different inodes on an install whose trust
dir is healthy, so a detected swap has one safe answer: fail, and let
audit-or-deny decide. Windows has no directory descriptors, so there the junction probe remains
the only screen — the same platform split the read-side segment pin carries.

The chain lock is taken **before** `threading.Lock`. The reverse order would let
a cross-process wait stall the event loop indirectly: a writer thread holding the
thread lock while it waits leaves a loop-side critical audit blocking on that
lock, which has no bound of its own.

The threads and instances of one process share ONE hold per sidecar path
(`_CHAIN_HOLDS`), and a same-process caller joins it instead of contending,
because `flock` reads a second descriptor of the same process as a foreign
holder. Every acquire takes the flock and publishes its hold in one step under
`_CHAIN_HOLDS_MUTEX` (`_take_or_join_chain_hold`), the mutex every registry
reader takes. So a loop-side caller that finds the flock held and the registry
empty is facing another process, never a thread of its own. Off the loop that
step is retried with POSIX `file_lock`'s backoff, ceiling and refusal text, and
the sleep happens outside the mutex, never across it (`_wait_for_chain_hold`).
The last caller out unlocks, closes the hold's descriptor and deletes its record,
and the delete runs in a `finally` (`_chain_hold_release`): a record that outlived
its descriptor would be joined by the next writer, whose release would close the
same number again under whatever file now owns it.

On the event-loop thread neither potentially-slow step may wait:

- **Acquire** — a SINGLE nonblocking `try_acquire_lock` attempt, then a
  fail-closed refusal. No retry and no sleep: a poll spin would sleep the
  gateway's event loop, stalling every session it serves, so contention is
  refused here and absorbed off-loop (the background writer and `prune` in an
  executor wait for the lock).
- **Chain-tip read** — capped at a single tail chunk. A healthy log yields the
  tip from one read; only an already-corrupt multi-kilobyte tail would walk
  further, and exhausting the cap raises rather than returning a genesis tip.

Both refusals surface as `OSError`, which the append path turns into a rollback
plus warning, or into a propagated error for a `critical=True` audit — the
audit-or-deny contract. Off the loop, both steps are unbounded and recover fully.
