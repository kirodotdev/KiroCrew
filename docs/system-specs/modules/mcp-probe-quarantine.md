# MCP Probe-Failure Counter

Status: implemented. The unmount half is deferred; see §6.
Owners: `src/kiro_crew/mcp_quarantine.py` (durable counter and decision), `src/kiro_crew/dashboard/handlers/mcp_probe.py` (verdict extraction, annotation, reset), `src/kiro_crew/mcp_discovery.py` (probe-spawn exclusion), and `website/src/pages/overview/McpTab.tsx` (surface).

## 1. Purpose

A single probe response can be transient, so `mcp_quarantine.record_verdicts` preserves a per-server consecutive-failure record. The record lets `dashboard.handlers.mcp_probe._annotate_quarantine` distinguish a current failure from a persistent streak; `test/test_mcp_quarantine.py::TestCounter` enforces the counter arithmetic.

## 2. Behavior

A real `error` or `timeout` verdict increments the record, and a real `ok` verdict deletes it. `record_verdicts` never decrements a record: one successful handshake disproves the claim that the server is consistently unreachable; `TestCounter.test_one_success_clears_the_counter_outright` enforces that boundary.

A streak belongs to one launch. Each record keeps `launch`, the `mcp_discovery_probe_state._probe_identity` hash the failing probes ran under: command, args and non-secret env for a local server, url and header names for a remote one. `_record_probe_verdicts` passes it for every probed server. A failure under a different launch clears the record before counting, crossing marker included, so it starts a new streak at one. Only the hash is stored, never a command line or url. `TestLaunch` in `test/test_mcp_quarantine.py` enforces the restart, the bound and that the launch stays off the wire.

A record becomes `probeFailing` only when `record_verdicts` has stamped `crossed_at` while its failure count meets the live `agent.mcp_quarantine_after_failures` threshold. `_state_from` requires both facts, so a hand-written record with a large count but no crossing marker remains a count, not a persistent-failure decision; `TestCounter.test_failures_accumulate_and_cross_the_threshold_once` enforces the normal crossing path.

`_annotate_quarantine` adds `probeFailures` and `probeFailing` only to rows with a stored record. `TestAnnotation.test_healthy_rows_are_left_byte_identical` and `test_every_row_returning_endpoint_annotates` enforce the unchanged healthy-row shape and annotation coverage.

`POST /api/mcp/quarantine/clear` calls `mcp_quarantine.clear` for one name. It answers `released`, whether a record existed, and removes both the count and crossing marker when it does; `TestStore.test_clear_resets_the_counter_as_well_as_the_flag` enforces this reset behavior.

## 3. Decision boundary and overrides

This mechanism is not a mount gate. `mcp_quarantine.record_verdicts`, `clear`, and their callers in `dashboard.handlers.mcp_probe` do not change `disabled` or rebuild the agent configuration, so a persistent-failure badge does not establish that a server is blocked or trusted.

It is a probe-spawn gate. `mcp_discovery.probe_all` reads `snapshot` once per discovery pass (through `_spawn_excluded`) and leaves a `probeFailing` server out of the set it spawns while its configured launch equals the stored one, because a server that wedges on each spawn would otherwise be started again by every later pass. Such a row is still returned, reporting `outdated` with no error: no handshake was attempted, so it must not present the previous failure as a current one, and `_quarantine_verdicts` must not re-count a probe that never ran. `mcp_discovery` warns once per crossing, naming the launch fields, the reset endpoint and the threshold. `TestQuarantinedServersAreNotSpawned` in `test/test_mcp_discovery_probe_cache.py` enforces the exclusion, the unprobed row's shape, the single warning, the reset, and the release on a changed launch.

No two probes that start the same process (`_spawn_fingerprint`: command plus args) run at once in one gateway, so several names of one heavy server cannot time each other out and build a streak against a server that answers when it runs alone. The lock (`same_process_lock`) is shared by every check, not held per pass: `probe_all`, the shareability pre-flight and the per-row Test wait on the same one, so a Probe press during Measure All cannot start a second copy either. This changes only when a probe runs, not what it runs or how its verdict counts. `test/test_mcp_discovery_probe_aliases.py` enforces the rule, across overlapping checks too, that a server failing only when crowded is never quarantined, and that one failing on its own still is.

Recovery from an exclusion takes a change, not a timer. The record clears on a successful handshake, and a pass does not handshake an excluded server. So the server stays excluded until one of these happens: its launch changes, `POST /api/mcp/quarantine/clear` removes the record, a direct `probe_server` caller succeeds, or the threshold is raised or set to `0`. A changed launch covers the usual fix: an edited command, args, env or url, or an update that moves the command to a new versioned path. The next pass probes that launch, because it has never failed, and a good handshake deletes the record. A record that stores no launch matches nothing, so its server is probed again and builds a new streak under its current launch. A fix made outside the configuration, such as reinstalling the binary at the same path, leaves the launch unchanged and needs the reset. There is deliberately no timer or half-open re-probe: a bounded retry cadence would bring back the repetition this gate exists to stop. The crossing warning names the launch fields, the reset endpoint and the threshold for that reason. The dashboard row offers the reset: the Quarantined badge's help in `McpTab.tsx` states that probing stopped, that a restart does not undo it, that chat sessions can still use the server, and to fix the cause first; the Retry server button beside it releases it. Neither line repeats the badge or the button, and the button has no explaining title. Retry server posts the clear and then `POST /api/mcp/probe/{name}` for that one row, so one click releases and re-probes it; a failed clear skips the probe and the badge stays. When Retry server fails, the row says its status is the last check's (`retry_server_failed`); a later fresh check clears that notice: the page's **Probe MCP servers** button (every row), or Test on that same row (a Test on another row leaves it). A Probe MCP servers round that answers after a Test or Retry server started during it keeps that row: the round read the server earlier, so the row the one-server probe returned is the newer reading (`website/src/test/McpTab.probeAllAfterTest.test.tsx`). `mcpStatusHint` gives an aged `outdated` row the plain refresh hint and gives a `probeFailing` `outdated` row none, so the refresh hint never points a quarantined row at a refresh that cannot work. The `outdated status hint` block in `website/src/test/McpTab.test.tsx` covers the three readings.

Setting the threshold to `0` therefore turns off the exclusion as well as the badge: one switch with one meaning. The count remains writable by any principal that can write the store, so the exclusion inherits that integrity property rather than adding one.

A successful handshake removes the record, the reset endpoint removes it on request, a changed launch ends its exclusion, and a live threshold change can make an existing record no longer `probeFailing`. `threshold` treats a configuration-read exception as disabled, so configuration-read failure makes the displayed decision fail open rather than preserving the prior failure decision.

The store is not registered in `security._CREW_SECRET_LEAVES`, as `mcp_quarantine._sanitize` documents. Any principal that can write the store can alter or remove a record; the counter is not an integrity-protected quarantine. The dashboard reset endpoint is the product control, but `api_mcp_quarantine_clear` adds no separate per-server authorization check; any access control is supplied outside that handler.

## 4. Mechanism

**Verdict extraction.** `_quarantine_verdicts` sends every named probe row whose `probeMode` is neither `declared` nor `refused` to `record_verdicts`. `error` and `timeout` are failures, `ok` clears, and all other statuses leave the record unchanged. `TestNonVerdictStatuses.test_status_is_neither_a_failure_nor_a_success` enforces that `disabled`, `unknown`, `outdated`, and `needs_auth` do not move the counter.

`probeMode: "declared"` is not a handshake result. `_quarantine_verdicts` drops it before the store sees its reported `ok`, because managed-tool declaration reports do not verify that the server starts. `TestAnnotation.test_a_declared_ok_does_not_erase_a_failure_streak` enforces that a declared listing cannot clear a real streak.

`probeMode: "refused"` is a handshake the server answered with a JSON-RPC error, on `initialize` or `tools/list`; the stdio probe (`mcp_discovery_probe.probe_server`) and the remote probe (`mcp_discovery_remote._probe_remote`) set it on both branches. An HTTP status, a timeout, a crash or no response is not an answer and still counts. The server started and spoke, so it is not the wedging spawn this gate exists to stop, and a typical cause is one the user fixes outside Kiro Crew (an upstream sign-in that expired). Counting it left such a server excluded after the cause was fixed, because an excluded server is never handshaked back to `ok`. `_quarantine_verdicts` therefore drops it: the row still reports `error` with the server's message, and every later pass probes it again, so it turns `ok` by itself once the server answers. A record written before this rule stays until it is cleared. `TestAnnotation.test_an_answered_refusal_never_quarantines` and the `refused` cases in `test/test_mcp_discovery_probe_stdio.py` and `test/test_mcp_discovery_probe_remote.py` enforce this.

**Recording.** `_run_mcp_probe` and `_probed_rows` call `_record_probe_verdicts` off the event loop with the rows and the probed `McpServerInfo` objects they were built from, which supply each verdict's launch. `_probed_rows` builds the rows of both `api_mcp_probe` and `api_mcp_probe_one` (`POST /api/mcp/probe/{name}`, the per-row Test), so a Test click records a verdict like a full probe: three failing Test clicks set the quarantine record, and `probe_all` then stops spawning that server until its launch changes, it is reset, or a Test passes. `_record_probe_verdicts` performs extraction and persistence in the same worker call. `TestAnnotation.test_recording_is_offloaded_whole` enforces that ordering. Both paths skip the whole verdict batch for a round that overlapped a process shutdown. `session.process_shutdown_requested`, the same predicate chat turns read through `_gateway_shutdown_requested`, checks `kiro_crew.shutdown_event` and the `SessionManager`'s `final_drain_started` as soon as `probe_all()` returns, so a round that a signal shutdown, in-app restart or update re-exec interrupted neither advances nor clears a count. Both flags are monotonic within a process, so the check catches any round still running when the shutdown began. The round's rows still reach the cache and the response. `TestShutdownRounds` enforces this on the background and endpoint paths. `_WRITE_LOCK` serializes every load-modify-save mutation so a reset cannot lose a concurrent probe update; `TestStore.test_every_mutation_holds_the_write_lock_across_load_and_save` enforces the critical section.

**Reading.** `_annotate_quarantine` obtains one `snapshot` per response and stamps rows at response time, so a reset appears on the next poll without a new probe. `TestStore.test_snapshot_reads_the_store_once_regardless_of_size` and `TestAnnotation.test_every_row_returning_endpoint_annotates` enforce those properties.

**Read and write failure policy.** `_load` fails open for display: an unreadable or malformed store produces no row annotation because an unavailable diagnostic must not label the fleet. `TestStore.test_a_corrupt_store_fails_open` enforces this reader behavior.

Mutations distinguish `unreadable` from `corrupt` in `_read` and `_load_for_update`. An `OSError` while opening or reading, including a no-follow refusal, makes `record_verdicts` skip its update and makes `clear` fail; this preserves records that may still be valid. A parse failure or wrong JSON shape is `corrupt`, so a later probe update may replace the unusable file. `TestStore.test_a_transient_read_failure_does_not_erase_saved_counters` and `test_a_corrupt_store_may_be_overwritten` enforce the distinction.

A missing store is normal: `_read` returns an empty `ok` record set before the `OSError` branch, so the first eligible mutation creates the store instead of treating `FileNotFoundError` as an unreadable failure.

The parser receives bytes and is isolated from the I/O operations. `_read` catches `OSError` around opening and descriptor reads, then catches `Exception` only around `json.loads`; this makes parse failures corrupt without converting read failures into overwritable state. `TestStore.test_any_parse_failure_is_corrupt_not_an_exception` and `test_a_read_failure_is_never_classified_corrupt` enforce the split.

**Store shape.** `_sanitize` rebuilds each loaded record from its owned bounded scalar fields and drops unknown keys. This prevents attacker-controlled nested or non-finite values from reaching `_save`; `TestStore.test_a_record_is_rebuilt_from_known_fields_only`, `test_a_nested_extra_key_cannot_reach_the_encoder`, and `test_a_bogus_timestamp_reads_as_zero` enforce the normalization.

**Store-path limits.** `_read` opens the leaf with available no-follow and non-blocking flags, validates the opened descriptor as a regular file, and limits bytes read. `TestStore.test_a_symlinked_store_is_refused_not_followed`, `test_a_fifo_store_does_not_hang_the_request`, and `test_an_oversized_store_is_not_read_whole` pin those guards on platforms that support them.

The reader does not establish full path containment. `O_NOFOLLOW` is absent on Windows and protects only the final component where it exists; `_read` does not check parent components. `atomic_write._refuse_linked_parent` protects writes, not this read path. A parent-path redirect can therefore redirect a read, and the module cannot claim that the store read remains inside its expected directory in that case.

**Off switch.** When `threshold()` is non-positive, `record_verdicts` makes no mutation and `_state_from` reports every stored record as not failing. It does not delete existing records, so `_annotate_quarantine` can still expose their `probeFailures`; `TestDisabled.test_threshold_zero_never_counts` and `test_threshold_zero_clears_records_written_earlier` pin the disabled decision surface.

## 5. Audit

`api_mcp_quarantine_clear` records `mcp_probe_failures_reset` only after `clear` persists a removed record.

## 6. Deferred unmount

Exclusion from discovery's spawn set is implemented (§3); dropping the server from the generated agent configuration is what remains deferred. The two are not the same act: a probe is ours to skip, while an agent entry is the user's configuration.

A failing server remains mounted because this feature has no safe unmount decision point. `mcp_quarantine.py` stores only diagnostic state, and `dashboard.handlers.mcp_probe` does not invoke `rebuild_agent_config` from a probe verdict.

Dropping an entry from the generated agent configuration is unsafe because `agent.rebuild_agent_config` preserves existing user customizations as an input to its merge. An agent-only server or field can therefore have no other persisted source.

Writing `disabled: true` into an emitted agent entry is also not an equivalent diagnostic state: `mcp_discovery.list_servers` treats agent-disabled names specially during source selection, which can remove the visible row and its reset control.

Shelving an executable server specification in this store before dropping it is unsafe because the store is unfenced and its contents are attacker-influenced. Replaying such a specification into the agent configuration would turn writable diagnostic state into an MCP execution input.

A safe unmount requires a separate, integrity-protected mechanism that preserves agent-only configuration and keeps the server visible for recovery; this feature does not provide one.
