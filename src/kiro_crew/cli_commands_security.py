"""``kirocrew security`` and ``kirocrew policy``: the security and governance inspection commands.

``_security`` prints the deny lists, audits history and memory, lists security events
in a window (``parse_time_selector`` reads ``--since`` and ``--until``) or counts them
by type (``--by-type``), verifies the event log, and runs ``report``, which
``cli_security_report`` implements; ``_policy`` shows, validates and
explains the governance policy and profile and where they came from. ``_policy_fetch``
(``policy fetch``) is the one verb that writes: it fetches the central policy and caches
it as this host's own.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from kiro_crew.cli_commands_memory import _finding_store_suffix, _marked_cut
from kiro_crew.config import config_dir
from kiro_crew.config.loader import read_config_text
from kiro_crew.security import (  # noqa: F401 -- BUILTIN_DENIED_RULES stays a facade name
    BUILTIN_DENIED_RULES,
    BUILTIN_DENY_PATTERNS,
    scan_history,
    scan_memory,
)
from kiro_crew.sel import sel
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from kiro_crew.platform.governance import GovernanceCeiling

_TIME_SELECTOR_RE = re.compile(r"(?i)\A(?P<value>\d+)(?P<unit>[smhdw])\Z")


_TIME_SELECTOR_UNITS = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}


def parse_time_selector(raw: str, *, now: datetime | None = None) -> datetime | None:
    """Resolve a ``--since``/``--until`` selector to an aware UTC datetime.

    Accepts a relative AGE (``30m``, ``2h``, ``7d``, ``1w``) meaning "that long
    ago", or an absolute ISO 8601 instant (``YYYY-MM-DD``,
    ``2026-08-21T04:00:00Z``). Empty input means "no bound" and returns ``None``.

    A bare ISO date/time with no offset is read as UTC — the audit log is written
    in UTC, so interpreting it as local time would silently shift the window by
    the host's offset. ``Z`` is normalized because ``fromisoformat`` only accepts
    it from Python 3.11 and this package supports 3.10.

    Raises ``ValueError`` with the accepted forms spelled out, so a typo gets a
    usable message instead of an empty result the caller reads as "no events".
    An absurd but well-formed age (``999999999999999999w``) overflows
    ``timedelta``; that surfaces as the same ``ValueError`` rather than an
    uncaught ``OverflowError`` traceback, so the CLI still exits 2 with guidance.
    """
    text = (raw or "").strip()
    if not text:
        return None
    match = _TIME_SELECTOR_RE.match(text)
    if match:
        seconds = int(match.group("value")) * _TIME_SELECTOR_UNITS[match.group("unit").lower()]
        try:
            return (now or datetime.now(tz=timezone.utc)) - timedelta(seconds=seconds)
        except (OverflowError, OSError):
            raise ValueError(
                f"{raw!r} is too far in the past to represent. Use a smaller age "
                "(30m, 2h, 7d, 1w) or an ISO 8601 instant."
            ) from None
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(iso)
        # An offset at the edge of the date range (year 1 or 9999) cannot convert to UTC.
        return (
            parsed.replace(tzinfo=timezone.utc)
            if parsed.tzinfo is None
            else parsed.astimezone(timezone.utc)
        )
    except (ValueError, OverflowError):
        raise ValueError(
            f"cannot read {raw!r} as a time. Use a relative age (30m, 2h, 7d, 1w) "
            "or an ISO 8601 instant (2026-08-21, 2026-08-21T04:00:00Z)."
        ) from None


def _window_text(since: datetime | None, until: datetime | None) -> str:
    """`` in [<since>, <until|now>)`` when a window was asked for, else ``""``."""
    if not (since or until):
        return ""
    return f" in [{since.isoformat() if since else '-'}, {until.isoformat() if until else 'now'})"


def _print_type_counts(
    args: argparse.Namespace,
    filters: dict[str, str],
    since: datetime | None,
    until: datetime | None,
) -> None:
    """``security events --by-type``: count and stored bytes per event type in the window.

    Read-only, and over every row in the window: the listing's options that shape rows
    (``-n``, ``--format``, ``--out``) do not apply, so each one typed is named on stderr
    and dropped.
    """
    from kiro_crew.sel import sel_key_problem
    from kiro_crew.sel_filter import count_by_type, render_type_counts

    log = sel()
    key_problem = sel_key_problem(log)
    if key_problem:
        print(
            f"warning: {key_problem} Showing the live log only, unverified; "
            "new events are not being recorded.",
            file=sys.stderr,
        )
    if getattr(args, "limit_given", False):
        print("warning: -n applies to the event listing, not --by-type; ignored", file=sys.stderr)
    if (getattr(args, "format", "") or "text").lower() != "text":
        print(
            "warning: --format applies to the event listing, not --by-type; ignored",
            file=sys.stderr,
        )
    if getattr(args, "out", ""):
        print(
            "warning: --out applies to --format jsonl or csv, not --by-type; ignored",
            file=sys.stderr,
        )
    counts = count_by_type(log, filters=filters, since=since, until=until)
    window = _window_text(since, until)
    if not counts.rows:
        what = "matched the filters" if any(filters.values()) else "recorded"
        print(f"No security events {what}{window}.")
        return
    print("\n".join(render_type_counts(counts, window)))


def _security(args: argparse.Namespace) -> None:
    """Security audit, deny list and evidence report commands."""

    action = getattr(args, "sec_action", None)
    if action == "deny-list":
        # The built-in half shows what the gate enforces: the same state
        # (denied_commands.json enabled_ids, less disabled_ids and disable_all, with
        # floor rules and governance pins kept on) that Settings > Security reads.
        # Every built-in rule ships off. Imported here, not at module scope, so the
        # name does not join the ``cli_commands`` facade.
        from kiro_crew.dashboard.handlers.security import (
            _denied_state,
            _read_denied_data,
            build_denied_commands_snapshot,
            owner_turned_on,
            profile_only_rule_ids,
        )

        rows = {
            r["pattern"]: r
            for r in build_denied_commands_snapshot()["builtins"]
            if r["source"] == "builtin"
        }
        # The gate restores ceiling pins for every session, and a profile pin only
        # for sessions bound to that profile (the snapshot marks it ``profile``). A
        # rule not turned on and kept on by a profile pin alone is therefore not
        # enforced everywhere and gets its own section.
        state = _denied_state(_read_denied_data())
        turned_on = owner_turned_on(state)
        profile_only_ids = profile_only_rule_ids(rows.values(), state)

        lock_notes = {"floor": "  (always on: floor rule)", "policy": "  (kept on: governance pin)"}
        # The snapshot's rows, not the default catalog alone: a pin-only row the
        # owner turned on is enforced in every session and must be listed too.
        patterns = list(rows)
        profile_only = [p for p in patterns if rows[p].get("id") in profile_only_ids]
        enforced = [p for p in patterns if rows[p].get("enabled", False) and p not in profile_only]
        turned_off = [p for p in patterns if p not in enforced and p not in profile_only]
        print("🔒 Built-in deny patterns (enforced):")
        for p in enforced:
            # A lock note says why a rule the operator did not turn on is on, so
            # only such a rule gets one.
            row = rows.get(p, {})
            note = (
                lock_notes.get(row.get("lock_reason") or "", "")
                if row.get("id") not in turned_on
                else ""
            )
            print(f"  ✗ {p}{note}")
        if profile_only:
            print(
                "\n🔐 Built-in deny patterns not turned on but kept on only for sessions "
                "bound to a governance profile that pins them:"
            )
            for p in profile_only:
                print(f"  ~ {p}")
        if turned_off:
            print(
                "\n🔓 Built-in deny patterns not turned on in Settings > Security "
                "(not enforced; every built-in rule ships off):"
            )
            for p in turned_off:
                print(f"  - {p}")
        cfg_path = config_dir() / "config.json"
        local_path = config_dir() / "config.local.json"
        if cfg_path.exists() or local_path.exists():
            if cfg_path.exists():
                try:
                    json.loads(read_config_text(cfg_path))
                except (OSError, ValueError) as exc:
                    # The built-in list above is already printed; say plainly that the
                    # user-configured half could not be read instead of a traceback.
                    print(
                        f"\n⚠️  Could not read user-configured deny patterns from {cfg_path}: {exc}"
                    )
            # The gateway reads ``hooks`` from config.json with config.local.json
            # merged over it, so the list shown here comes from the same merge.
            # Imported here, not at module scope: this module is a star-import owner
            # of ``cli_commands``, so a module-level name would join that facade.
            from kiro_crew.config.loader_locations import read_merged_config_files

            data = read_merged_config_files(cfg_path, local_path)
            hooks = data.get("hooks")
            raw = hooks.get("auto_deny_tools", []) if isinstance(hooks, dict) else []
            # Show what the gate enforces: ``HooksConfig.from_dict`` keeps only the
            # text entries of a list and reads anything else as no patterns.
            if not isinstance(raw, list):
                print(
                    "\n⚠  hooks.auto_deny_tools is not a list, so no user-configured "
                    "deny pattern is enforced. Make it a list of patterns."
                )
                raw = []
            extra = [p for p in raw if isinstance(p, str)]
            skipped = len(raw) - len(extra)
            if extra:
                print("\n🔧 User-configured deny patterns:")
                for p in extra:
                    print(f"  ✗ {p}")
            if skipped:
                print(
                    f"\n⚠  {skipped} entries in hooks.auto_deny_tools are not text and "
                    "are not enforced."
                )
    elif action == "audit":
        sessions_dir = config_dir() / "sessions"
        findings, rows_scanned = scan_history(sessions_dir)
        if findings:
            print(f"⚠️  {len(findings)} suspicious entries found:\n")
            for f in findings:
                # A transcript row is agent-written text: one line, no live controls.
                print(f"  📄 {safe_terminal_line(f['file'])}")
                print(f"     {safe_terminal_line(f['warning'])}")
                if f["snippet"]:
                    print(f"     {safe_terminal_line(f['snippet'][:120])}…")
                print()
        elif not rows_scanned:
            # Nothing was read, so there is no result to call clean.
            if sessions_dir.is_dir() and any(sessions_dir.glob("*.jsonl")):
                print(
                    f"ℹ️  No session transcripts scanned: the transcripts in {sessions_dir} "
                    "held no rows to audit."
                )
            else:
                print(f"ℹ️  No session transcripts scanned: none found in {sessions_dir}.")
        else:
            print("✅ No suspicious tool usage found in recent history.")

        mem_findings = scan_memory()
        if mem_findings:
            print(f"\n⚠️  {len(mem_findings)} suspicious memory entries:\n")
            for f in mem_findings:
                print(
                    f"  [{f['type']}] {safe_terminal_line(f['key'])}"
                    f"{_finding_store_suffix(f)}: {f['warning']}"
                )
                print(f"    {safe_terminal_line(_marked_cut(f['value']))}\n")
        elif not findings:
            pass
        else:
            print("✅ No suspicious content in vector memory.")
        if findings or mem_findings:
            # Exit non-zero so a script can gate on the scan, like `policy validate`.
            raise SystemExit(1)
    elif action == "events":

        limit = getattr(args, "limit", 20)
        try:
            since = parse_time_selector(getattr(args, "since", "") or "")
            until = parse_time_selector(getattr(args, "until", "") or "")
        except ValueError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            sys.exit(2)
        if since and until and since >= until:
            print("❌ --since must be earlier than --until", file=sys.stderr)
            sys.exit(2)
        from contextlib import ExitStack, suppress
        from pathlib import Path

        from kiro_crew import platform_compat
        from kiro_crew.owner_only_files import owner_only_opener
        from kiro_crew.sel import sel_key_problem
        from kiro_crew.sel_filter import (
            CLI_SCAN_LIMIT,
            FIELD_KEYS,
            build_manifest,
            render_csv,
            render_jsonl,
            select_events,
        )

        filters = {name: getattr(args, name, "") or "" for name in FIELD_KEYS}
        if getattr(args, "by_type", False):
            _print_type_counts(args, filters, since, until)
            return
        fmt = (getattr(args, "format", "") or "text").lower()
        if fmt not in ("text", "jsonl", "csv"):
            print(
                f"warning: --format {safe_terminal_line(fmt)} is not text, jsonl or csv; "
                "showing text",
                file=sys.stderr,
            )
            fmt = "text"
        out_name = getattr(args, "out", "") or ""
        if out_name and fmt == "text":
            print("warning: --out applies to --format jsonl or csv; ignored", file=sys.stderr)
            out_name = ""
        export_all = fmt != "text" and not getattr(args, "limit_given", False)
        log = sel()
        key_problem = sel_key_problem(log)
        if key_problem:
            print(
                f"warning: {key_problem} Showing the live log only, unverified; "
                "new events are not being recorded.",
                file=sys.stderr,
            )
        picked = select_events(
            log,
            limit=None if export_all else limit,
            filters=filters,
            since=since,
            until=until,
            scan_limit=CLI_SCAN_LIMIT,
        )
        events = picked.rows
        if picked.scan_capped:
            print(
                f"note: looked at the newest {CLI_SCAN_LIMIT} rows only; set an earlier --until "
                "to reach older rows",
                file=sys.stderr,
            )
        if fmt != "text":
            ordered = list(reversed(events))
            payload = render_jsonl(ordered) if fmt == "jsonl" else render_csv(ordered)
            manifest = build_manifest(
                ordered,
                fmt=fmt,
                payload=payload,
                filters=filters,
                since=since,
                until=until,
                scan_capped=picked.scan_capped,
                now=datetime.now(tz=timezone.utc),
            )
            if not out_name:
                sys.stdout.write(payload)
                first, last = (str(manifest[f"chain_hash_{end}"]) for end in ("first", "last"))
                print(
                    f"rows={manifest['rows']} first={safe_terminal_line(first)} "
                    f"last={safe_terminal_line(last)}",
                    file=sys.stderr,
                )
                return
            shown = safe_terminal_line(Path(out_name).name)
            created: list[Path] = []
            try:  # claim both names exclusively before either gets text
                target = Path(out_name).expanduser()
                if not target.name:  # "." and "/" name a directory: refuse before any claim
                    print("Error: --out needs a file name, not a directory", file=sys.stderr)
                    sys.exit(1)
                side = target.with_name(target.name + ".manifest.json")
                with ExitStack() as stack:
                    handles = []
                    for path in (target, side):
                        handle = stack.enter_context(
                            open(path, "x", encoding="utf-8", newline="", opener=owner_only_opener)
                        )
                        created.append(path)
                        platform_compat.restrict_to_owner(path)  # lockdown-ok: new empty file
                        handles.append(handle)
                    handles[0].write(payload)
                    handles[1].write(json.dumps(manifest, indent=2) + "\n")
            except (OSError, RuntimeError, ValueError) as exc:  # never str(exc): it quotes a path
                for path in created:
                    with suppress(OSError):
                        path.unlink(missing_ok=True)
                why = type(exc).__name__
                if isinstance(exc, FileExistsError):
                    why = "it or its manifest already exists; nothing written"
                elif isinstance(exc, OSError) and exc.strerror:
                    why += f" ({exc.strerror})"
                print(f"Error: could not write {shown}: {why}", file=sys.stderr)
                sys.exit(1)
            print(f"Wrote {len(events)} event(s) to {shown} and {shown}.manifest.json")
            return
        window = _window_text(since, until)
        if not events:
            what = "matched the filters" if any(filters.values()) else "recorded"
            print(f"No security events {what}{window}.")
            return
        print(f"📋 Last {len(events)} security event(s){window}:\n")

        def _safe(key: str, default: str = "") -> str:
            """One row field, coerced to text and stripped of live controls.

            Two separate hazards meet here. The row can hold CALLER text: SEL's own
            ``_REDACTED_TEXT_FIELDS`` names ``operation``, ``resources`` and
            ``error``, and ``log_api_access`` documents ``outcome`` the same way
            because an installed app reaches it through ``ctx.audit``. Those passes
            police credentials and length, never control sequences, so an ESC/OSC
            payload would execute in the owner's terminal -- the one place this
            trail is read. And the row need not be a string at all: the log is
            sandbox read-write (``_CREW_SANDBOX_VISIBLE_LEAVES``) while ``recent()``
            validates only that each line is a dict, so a forged line with a
            non-string field would abort the whole command inside ``re.sub``.
            Coercing before sanitizing answers both, and keeps one field's bad
            value from hiding every other event.
            """
            value = e.get(key, default)
            return safe_terminal_line(value if isinstance(value, str) else str(value))

        for e in events:
            ts = _safe("timestamp", "?")[:19]
            etype = _safe("event_type", "?")
            op = _safe("operation", "?")
            outcome = _safe("outcome", "?")
            src = _safe("source", "?")
            caller = _safe("caller_identity", "?")
            print(f"  {ts}  [{src}] {etype}: {op} → {outcome}  (caller: {caller})")
            if e.get("error"):
                print(f"    error: {_safe('error')[:120]}")
            # ``resources`` names WHAT the decision was about -- the file a scanner
            # held back, the destination class a grant covered. Without it the line
            # says a refusal happened and never says what was refused, which is the
            # one thing the owner reading this is trying to learn.
            if e.get("resources"):
                print(f"    resources: {_safe('resources')[:120]}")
            if e.get("downstream_service"):
                print(f"    downstream: {_safe('downstream_service')}")
    elif action == "verify":

        # detailed=True: a segment dir that refused to pin (or was swapped
        # mid-verification) leaves the ROTATED segments unchecked, a
        # segment a later rotation record names may be missing, unreadable,
        # out of order or cut short, a listed segment may not open, and an
        # I/O error may stop the check; the command whose job is to surface
        # tampering must not call any such run "intact".
        from kiro_crew.sel import sel_key_problem

        log = sel()
        key_problem = sel_key_problem(log)
        if key_problem:
            print(f"❌ {key_problem} The chain cannot be verified without it.", file=sys.stderr)
            raise SystemExit(1)
        if getattr(args, "accept_end", False):
            from kiro_crew import audit_end
            from kiro_crew.sel import _UnavailableSecurityEventLog

            if isinstance(log, _UnavailableSecurityEventLog):
                print(f"The security log cannot be opened ({log._reason()}).", file=sys.stderr)
                raise SystemExit(1)
            try:
                confirmed = audit_end.confirm(log)
            except (OSError, ValueError) as exc:
                print(f"The loss could not be confirmed: {exc}", file=sys.stderr)
                raise SystemExit(1) from None
            if not confirmed:
                print("Nothing to confirm: no missing end of the log is known here.")
                raise SystemExit(1)
            print("Confirmed. A running gateway clears the notice in a few seconds.")
            return
        result = log.verify_integrity(detailed=True)
        status = result.status
        if result.end_missing or result.end_unsure:
            # Said apart from the counts: what is left can be intact and still be short.
            print(f"⚠  {safe_terminal_line(result.reason)}")
            print(f"   What is left: {result.valid}/{result.total} entries valid.")
            raise SystemExit(1)
        if status == "unverifiable":
            # The clause is derived from the SAME pass's counts, so it can
            # never claim "intact" over entries that did not verify. Those
            # counts cover the files the pass read: the live log alone when
            # the segment dir refused to pin, the rotated segments it opened
            # as well otherwise, and when an I/O error stopped the walk only
            # the files read in full before it (not the file it stopped in),
            # so the clause does not name one file.
            if result.total and result.total != result.valid:
                read = (
                    f"the entries counted show tampered entries: "
                    f"{result.valid}/{result.total} entries valid"
                )
            elif result.total:
                read = f"the entries counted verified intact: {result.valid}/{result.total} entries"
            else:
                read = "no entries were counted"
            # The reason can carry a segment name read from a rotation record.
            print(
                f"⚠️  Audit history UNVERIFIABLE: {safe_terminal_line(result.reason)}. "
                f"The rotated history could not be verified — {read}."
            )
            raise SystemExit(1)
        elif status == "empty":
            print("No security events to verify.")
        elif status == "intact":
            print(f"✅ HMAC chain intact: {result.total} entries verified.")
        else:
            print(
                f"⚠️  HMAC chain COMPROMISED: {result.valid}/{result.total} entries "
                f"valid, {result.total - result.valid} tampered."
            )
            raise SystemExit(1)
    elif action == "report":
        from kiro_crew.cli_security_report import security_report_cmd

        if rc := security_report_cmd(args):
            raise SystemExit(rc)
    elif action == "ssh-ports":
        from kiro_crew.cli_security_ssh_ports import ssh_ports_cmd

        ssh_ports_cmd(args)
    else:
        print("Usage: kirocrew security {audit|deny-list|events|verify|report|ssh-ports}")


def _print_denied_command_summary(*, ids: bool) -> None:
    """Print the denied-command rules that are on as grouped counts (or, with
    ``--ids``, each category's rule ids).

    The built-in rules are visible and configurable to the USER (Settings
    → Security renders them in category accordions, backed by
    ``GET /api/security/denied-commands``) but are invisible to the AGENT --
    ``policy show`` reports everything except them, so without this an agent
    planning a multi-step task has no way to learn a class of work is denied
    before committing to a plan that turns out to be impossible.

    Every built-in rule ships off, so the count is the set the owner gets: the
    rows the owner turned on, the ceiling pins and the rows a floor holds on,
    read from the same snapshot Settings → Security renders. Rules a governance
    profile alone pins hold only for sessions bound to it and are counted apart.

    Deliberately just counts + ids, not the regex patterns: enough for planning
    ("this class of work is blocked") and for citing a rule id when relaying a
    refusal, without bloating the output the way dumping every pattern would.
    """
    # Imported here, not at module scope, so the names do not join the
    # ``cli_commands`` facade.
    from kiro_crew.dashboard.handlers.security import (
        _denied_state,
        _read_denied_data,
        build_denied_commands_snapshot,
        profile_only_rule_ids,
    )

    rows = build_denied_commands_snapshot()["builtins"]
    profile_only = profile_only_rule_ids(rows, _denied_state(_read_denied_data()))
    by_category: dict[str, list[str]] = {}
    for row in rows:
        if row["enabled"]:
            by_category.setdefault(row["category"], []).append(row["id"])
    on = sum(len(rule_ids) for rule_ids in by_category.values())
    print(
        f"   • commands.denied: {on} of {len(rows)} rules on "
        f"in {len(by_category)} categories (every built-in rule ships off; "
        "the owner turns rules on in Settings → Security)"
    )
    if ids:
        for cat, rule_ids in sorted(by_category.items(), key=lambda kv: -len(kv[1])):
            print(f"       {cat}({len(rule_ids)}): {', '.join(rule_ids)}")
    elif by_category:
        counts = Counter({cat: len(rule_ids) for cat, rule_ids in by_category.items()})
        print(f"       {' '.join(f'{cat}({n})' for cat, n in counts.most_common())}")
    if profile_only:
        listed = f": {', '.join(sorted(profile_only))}" if ids else ""
        print(
            f"       plus {len(profile_only)} on only for sessions bound to a governance "
            f"profile that pins them{listed}"
        )
    print("       always-on floors with no rule row also refuse some commands")
    if not ids:
        print("     (add --ids for rule ids, or see Settings → Security)")


def _control_text(control: object) -> str:
    """One governed control in words, such as ``allow only: a, b``, never a dataclass repr."""
    from kiro_crew.platform.governance import (
        MODE_ALLOW,
        CapabilityGate,
        OrdinalControl,
        ScopedMap,
        ScopedRuleset,
        _AndRuleset,
    )

    if isinstance(control, ScopedRuleset):
        if control.mode == MODE_ALLOW:
            listed = ", ".join(map(safe_terminal_line, control.allow))
            return f"allow only: {listed}" if control.allow else "allow nothing"
        listed = ", ".join(map(safe_terminal_line, control.deny))
        return f"allow all except: {listed}" if control.deny else "allow all"
    if isinstance(control, _AndRuleset):
        return f"{_control_text(control.outer)}, and {_control_text(control.inner)}"
    if isinstance(control, OrdinalControl):
        return safe_terminal_line(control.value)
    if isinstance(control, CapabilityGate):
        return ("enabled" if control.enabled else "disabled") + "".join(
            f"; {safe_terminal_line(name)}: {_control_text(rule)}"
            for name, rule in sorted(control.scopes.items())
        )
    if isinstance(control, ScopedMap):
        return _control_text(control.members) + "".join(
            f"; {safe_terminal_line(f'{member}.{leaf}')}: {_control_text(rule)}"
            for member, leaves in sorted(control.posture.items())
            for leaf, rule in sorted(leaves.items())
        )
    return safe_terminal_line(str(control))


#: ``policy show``, ``validate`` and ``explain`` read the policy themselves, so a gateway
#: that runs may have an older one. True with and without a central source. A refresh does
#: not rebuild what a gateway decides at its start, such as the selectable agent backends.
_POLICY_RESTART_NOTE = (
    "   This command read the policy itself. "
    "A gateway already running keeps the policy it started with until it is restarted "
    "or refreshes from a central source.\n"
    "   Some controls, such as agent_backend, change only at a restart, even after a refresh."
)


def _policy(args: argparse.Namespace) -> None:
    """Governance policy + profile inspection (read-only; safe to expose to LLM).

    Mirrors the ``security`` command shape.  Boot already ran (cli.main calls
    ``boot_platform`` first), so ``current_context().governance`` carries the
    effective ceiling.  No mutation — purely diagnostic, so it is MCP-safe.
    """
    from kiro_crew.platform.context import current_context
    from kiro_crew.platform.governance import CAPABILITY, SCOPE_CATALOG
    from kiro_crew.platform.governance_profiles import get_store_profile

    action = getattr(args, "policy_action", None)
    ceiling = getattr(current_context(), "governance", None)

    if action == "show":
        if ceiling is None:
            print("No enterprise security policy is active (editable secure-defaults).")
            print(_POLICY_RESTART_NOTE)
            _print_denied_command_summary(ids=getattr(args, "ids", False))
            return
        # Report the PROVEN provenance, not the claimed one: printing a bare
        # issuer implied a trust decision nothing had made.  signature_summary()
        # distinguishes verified / signed-but-unverified / unsigned so an operator
        # can tell an established issuer from a decorative one.
        print(f"🛡️  Security policy v{ceiling.version}")
        print(_POLICY_RESTART_NOTE)
        print(f"   provenance: {ceiling.signature_summary()}")
        print(
            f"   boot: require_sandbox={ceiling.boot.require_sandbox} "
            f"allow_terminal={ceiling.boot.allow_terminal} fail_closed={ceiling.boot.fail_closed}"
        )
        if not ceiling.controls:
            print("   (no governed scopes)")
        for scope in sorted(ceiling.controls):
            print(f"   • {scope}: {_control_text(ceiling.controls[scope])}")
        _print_denied_command_summary(ids=getattr(args, "ids", False))

    elif action == "validate":
        ok = True
        if ceiling is None:
            print("Policy: none (editable secure-defaults) — nothing to validate.")
        else:
            print(f"Policy: v{ceiling.version} OK ({len(ceiling.controls)} governed scopes).")
            # A capability the policy does not name is UNGOVERNED, and an
            # ungoverned control is permitted — omission never denies (see the
            # CAPABILITY-DEFAULT CONTRACT in platform/governance_parts/catalog.py). That is
            # the same rule every other archetype follows, but it is the one authors
            # most often get wrong, because a partial `capabilities` block LOOKS
            # like a complete statement. Report the gap so an unpinned row reads
            # as a choice instead of an oversight.
            unnamed = sorted(
                scope
                for scope, spec in SCOPE_CATALOG.items()
                if spec.kind == CAPABILITY and scope not in ceiling.controls
            )
            if unnamed and len(unnamed) < sum(
                1 for spec in SCOPE_CATALOG.values() if spec.kind == CAPABILITY
            ):
                print(
                    f"   ⚠️  governs capabilities but leaves {len(unnamed)} "
                    "row(s) UNGOVERNED (therefore permitted):"
                )
                for scope in unnamed:
                    print(f"        {scope}")
                print(
                    "      Omission does not deny. Name each row explicitly "
                    "(enabled true or false) if you meant to decide it."
                )
        print(_POLICY_RESTART_NOTE)
        # Force-load every profile; the store records invalid ones as deny-all.
        from kiro_crew.platform.governance_profiles import (
            _STORE,
            _profiles_dir,
            fallback_profile_cause,
            fallback_profile_names,
        )

        pdir = _profiles_dir()
        # The store records a directory it could not list (a file at the profiles
        # path, or EACCES) as one unrecoverable entry; without this check the run
        # reads as "no profiles" while every profile is dropped. Under a policy
        # ceiling the boot gate refuses that entry, so validate fails with it; a
        # standalone host runs policy-only on it, so validate only warns.
        unrecoverable = frozenset(_STORE.unrecoverable_files())
        if any(name.startswith("<dir:") for name in unrecoverable):
            if ceiling is not None:
                print(
                    f"   profiles directory {pdir}: INVALID (cannot be listed; "
                    "no profile applies)"
                )
                ok = False
            else:
                print(
                    f"   ⚠  profiles directory {pdir} cannot be listed; no profile "
                    "applies (a host under a policy ceiling would refuse to boot)"
                )
        elif pdir.is_dir():
            for f in sorted(pdir.glob("*.json")):
                prof = get_store_profile(f.stem)
                # The store keeps the file stem as a fallback's name, so the name alone
                # cannot tell a broken file apart; the store's own fallback set can.
                failed = (
                    prof is None
                    or prof.name.startswith("_deny")
                    or f.stem in fallback_profile_names()
                )
                if not failed:
                    status = "OK"
                elif f.name in unrecoverable:
                    # No bind was recovered: the deny-all governs nothing.
                    status = "INVALID, unbound (no bind recovered on this load)"
                else:
                    status = "INVALID→deny-all"
                if status != "OK":
                    ok = False
                print(f"   profile {f.name}: {status}")
                cause = safe_terminal_line(fallback_profile_cause(f.stem)) if failed else ""
                if cause:
                    print(f"      cause: {cause}")
        else:
            print("   (no profiles directory)")
        if not ok:
            # Exit non-zero so a config-management run can gate on it, like `policy fetch`.
            print("⚠️  some profiles failed validation", file=sys.stderr)
            raise SystemExit(1)
        print("✅ valid")

    elif action == "explain":
        batch = getattr(args, "batch", None)
        if (batch is None and args.item is None) or (batch is not None and args.scope is not None):
            print(
                "Usage: kirocrew policy explain <scope> <item> [--json] | --batch FILE|-",
                file=sys.stderr,
            )
            raise SystemExit(2)
        if batch is not None:
            _explain_batch(ceiling, batch, args.session_key, args.agent, args.app)
            return
        scope = args.scope
        if scope not in SCOPE_CATALOG:
            print(
                f"Unknown scope {scope!r}. Known: {', '.join(sorted(SCOPE_CATALOG))}",
                file=sys.stderr,
            )
            sys.exit(1)
        record = _explain_record(ceiling, scope, args.item, args.session_key, args.agent, args.app)
        if getattr(args, "json", False):
            print(json.dumps(record))
            return
        print(f"{record['verdict']}: {scope} → {args.item!r}")
        print(f"   surface session: {args.session_key!r}")
        print(f"   active profile : {record['profile'] or '(none — policy only)'}")
        print(f"   rule/layer     : {record['rule']} / {record['layer'] or '—'}")
        print(f"   reason         : {record['reason']}")
        print(f"   gate verdict   : {record['gate_verdict']} ({record['gate_reason']})")
        print(_POLICY_RESTART_NOTE)

    elif action == "profile":
        from kiro_crew.config.paths import data_home_display

        profiles = data_home_display("profiles") + "/"
        prof = get_store_profile(args.name)
        if prof is None:
            print(f"No profile named {args.name!r} in {profiles}.", file=sys.stderr)
            raise SystemExit(1)
        # A profile file that is unreadable, unparseable, or whose ``extends``
        # parent is missing is substituted by the fallback profile (deny-all, or
        # the looser one a policy declares under ``fallback``) and stored under
        # the same stem, so ``get_store_profile`` returns a valid-looking profile.
        # Without this warning the broken file reads as a deliberate, normal one. Enforcement is correct
        # either way; the warning only lets the operator tell a lockdown they
        # wrote from a file that failed to load.
        from kiro_crew.platform.governance_profiles import (
            fallback_profile_cause,
            fallback_profile_names,
        )

        if args.name in fallback_profile_names():
            cause = safe_terminal_line(fallback_profile_cause(args.name)) or (
                "unreadable, invalid, or a missing, chained or broken 'extends' parent"
            )
            print(
                f"⚠️  profile {args.name!r} failed to load ({cause}) and is running as the "
                "fallback profile shown below. Fix the file, or the parent it extends, "
                f"in {profiles}.",
                file=sys.stderr,
            )
        bind = f"{prof.bind.type}:{prof.bind.id}" if prof.bind else "(unbound)"
        print(f"📄 Profile {prof.name!r}  bind={bind}  extends={prof.extends or '—'}")
        if not prof.controls:
            print("   (no governed scopes — inherits policy ceiling unchanged)")
        for scope in sorted(prof.controls):
            print(f"   • {scope}: {_control_text(prof.controls[scope])}")

    elif action == "source":
        _print_policy_source()

    elif action == "fetch":
        _policy_fetch(force=getattr(args, "force", False))

    else:
        print(
            "Usage: kirocrew policy {show|validate|explain <scope> <item>|"
            "profile <name>|source|fetch}"
        )


def _explain_record(
    ceiling: GovernanceCeiling | None, scope: str, item: str, session_key: str, agent: str, app: str
) -> dict[str, object]:
    """One ``policy explain`` answer: the inputs, then every value its text form prints."""
    from kiro_crew.platform.governance import gate_decision, resolve
    from kiro_crew.platform.governance_profiles import resolve_active_scope

    profile = resolve_active_scope(session_key, agent=agent, app=app)
    decision = resolve(ceiling, profile, scope, item)
    # The item read as a tool's display title with no arguments, as the gate reads a title.
    gate = gate_decision(ceiling, profile, item)
    return {
        "scope": scope,
        "item": item,
        "session_key": session_key,
        "agent": agent,
        "app": app,
        "verdict": "ALLOWED" if decision.permitted else "DENIED",
        "profile": profile.name if profile else None,
        "rule": decision.rule,
        "layer": decision.layer,
        "reason": decision.reason,
        "explicit_deny": decision.explicit_deny,
        "gate_verdict": "ALLOWED" if gate.permitted else "DENIED",
        "gate_reason": gate.reason,
    }


def _explain_batch(
    ceiling: GovernanceCeiling | None, source: str, session_key: str, agent: str, app: str
) -> None:
    """``policy explain --batch``: one JSON answer per JSON Lines request, in one boot.

    The surface flags are the defaults for a request that leaves those keys out, and
    other keys are ignored, so a caller may keep its expected verdict on the line. Every
    record carries its request's line number. A line that is not a request, or names an
    unknown scope, prints an error record and the run goes on; the command exits 1 after
    the last line if any did.
    """
    from kiro_crew.hooks import safe_read_file
    from kiro_crew.platform.governance import SCOPE_CATALOG

    # A caller-supplied path goes through the sensitive-path gate, like the CLI's other reads.
    # Stdin is read as bytes and decoded as UTF-8 with the file path's newline handling,
    # because text-mode stdin uses the locale code page (cp1252 on Windows), which
    # mis-reads a BOM or a non-ASCII item. A stream with no byte buffer is read as text.
    stdin_bytes = getattr(sys.stdin, "buffer", None) if source == "-" else None
    try:
        if stdin_bytes is not None:
            raw = stdin_bytes.read().decode("utf-8")
            text = raw.replace("\r\n", "\n").replace("\r", "\n")
        else:
            text = sys.stdin.read() if source == "-" else safe_read_file(source)
    except PermissionError:
        print(
            "Refusing to read the batch file: it is protected or resolves to a sensitive location.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    except (OSError, UnicodeDecodeError) as exc:
        reason = "it is not UTF-8 text" if isinstance(exc, UnicodeDecodeError) else exc.strerror
        print(f"Cannot read the batch file: {reason}", file=sys.stderr)
        raise SystemExit(1) from None
    failed = False
    # A UTF-8 BOM decodes to a leading U+FEFF; left on line 1 it makes that
    # line's ``json.loads`` fail, so an editor that writes a BOM would turn the
    # first request into an error record. Drop one leading BOM (never an
    # interior one, which is real content inside a JSON string).
    if text.startswith("\ufeff"):
        text = text[1:]
    # Split on newlines only: splitlines() would also break a JSON string holding U+2028.
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            fields = [
                request["scope"],
                request["item"],
                request.get("session_key", session_key),
                request.get("agent", agent),
                request.get("app", app),
            ]
        except (ValueError, KeyError, TypeError):
            fields = []
        record: dict[str, object]
        if not fields or not all(isinstance(value, str) for value in fields):
            record = {
                "line": number,
                "error": "expected a JSON object with string scope and item "
                "(and string session_key, agent, app when given)",
            }
        elif fields[0] not in SCOPE_CATALOG:
            record = {"line": number, "error": f"unknown scope {fields[0]!r}"}
        else:
            record = {"line": number, **_explain_record(ceiling, *fields)}
        failed = failed or "error" in record
        print(json.dumps(record))
    if failed:
        raise SystemExit(1)


def _print_policy_source() -> None:
    """Report whether this host follows a centrally distributed ceiling.

    Prints the source's SCHEME rather than its URL, matching what the dashboard
    viewer exposes: this command is reachable from a shell the agent may drive, and
    the endpoint is the fleet's control plane. An operator who needs the URL reads
    it from the policy file or the environment, out of band.
    """
    from kiro_crew.platform.policy_distribution import (
        POLICY_URL_ENV,
        distribution_posture,
        registered_policy_schemes,
    )

    posture = distribution_posture()
    if posture.get("error_code"):
        print(
            "⚠️  Central policy distribution is misconfigured; see the gateway log "
            "for the reason and check the 'distribution' block in your policy.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    if not posture.get("configured"):
        print("Central policy distribution: not configured (this host uses a local policy).")
        print(
            f"   Set {POLICY_URL_ENV}, or add a 'distribution' block to the policy, to enable it."
        )
        from kiro_crew import platform_compat

        # file:// is registered everywhere but refused on Windows (no ACL read yet).
        schemes = [
            "file (not on Windows)" if s == "file" and not platform_compat.IS_POSIX else s
            for s in registered_policy_schemes()
        ]
        print(f"   Transports available: {', '.join(schemes)}")
        return

    interval = posture.get("refresh_interval_seconds") or 0
    print("🌐 Central policy distribution: ACTIVE")
    print(f"   transport        : {posture.get('source_scheme') or '—'}")
    print(f"   refresh          : {f'every {interval}s' if interval else 'at boot only'}")
    print(f"   polling now      : {'yes' if posture.get('refresher_running') else 'no'}")
    max_age = posture.get("max_cache_age_seconds") or 0
    print(f"   staleness bound  : {f'{max_age}s' if max_age else 'none'}")
    print(f"   if unavailable   : {posture.get('on_unavailable')}")
    if posture.get("cache_present"):
        print(f"   cached copy      : {posture.get('cache_age_seconds')}s old")
    else:
        print("   cached copy      : none (an outage would leave this host with no ceiling)")
    if posture.get("last_refresh_status"):
        print(
            f"   last refresh     : {posture['last_refresh_status']} "
            f"({posture.get('last_refresh_age_seconds')}s ago)"
        )


def _policy_fetch(*, force: bool) -> None:
    """Fetch the central policy now, applying it when it is usable.

    Exits non-zero on a refusal or an unreachable source so this is usable as a
    fleet-verification step in a config-management run: an admin rolling a change
    needs a check that FAILS on the host that did not take it, not one that prints
    a warning into a log nobody reads.

    **What it can and cannot claim.** ``refresh_now`` installs the ceiling in the calling
    process, and this process exits immediately — so a bare "applied" would overclaim: a
    running gateway is a different process and keeps its own ceiling until its refresher
    polls. What this command really establishes is that the endpoint serves a document
    this host accepts, and that the document is now the host's last-known-good. The
    message says which of those happened and when a running gateway takes it, because a
    boot-only source (no ``refresh_interval_secs``) has no next cycle to take it on.
    """
    from kiro_crew.platform.policy_distribution import (
        REFRESH_APPLIED,
        REFRESH_NOT_CONFIGURED,
        REFRESH_REJECTED,
        REFRESH_UNCHANGED,
        effective_refresh_interval,
        refresh_now,
    )

    outcome = refresh_now(force=force)
    if outcome.status == REFRESH_NOT_CONFIGURED:
        print("Central policy distribution is not configured; nothing to fetch.")
        return
    if outcome.status == REFRESH_UNCHANGED:
        print("✅ The central policy is unchanged; this host is current.")
        if outcome.detail:
            print(f"   {outcome.detail}")
        return
    if outcome.status == REFRESH_APPLIED:
        print("✅ Fetched a valid governance ceiling and cached it as this host's own.")
        if outcome.signature_state:
            print(f"   provenance: {outcome.signature_state}")
        interval = effective_refresh_interval()
        if interval:
            print(
                f"   A running gateway adopts it within {interval}s, on its next refresh; "
                "a newly started one adopts it immediately."
            )
        else:
            print(
                "   This source is boot-only (no refresh_interval_secs), so a gateway "
                "already running keeps its current ceiling until it is restarted. Set a "
                "refresh interval if a push should bind without one."
            )
        return
    # Rejected or unreachable. The running ceiling is untouched either way, which
    # is worth saying: an operator reading a failure needs to know whether the host
    # is now ungoverned (it is not).
    # "was refused", not "refused": the policy is the object of the refusal, not the
    # thing doing it.
    label = "was refused" if outcome.status == REFRESH_REJECTED else "could not be reached"
    # On stderr, as `policy source` and `policy validate` report their failures, so a
    # config-management run that surfaces only stderr sees why the command exited 1.
    print(f"❌ The central policy {label}: {outcome.detail}", file=sys.stderr)
    print("   The ceiling already in effect is unchanged.", file=sys.stderr)
    raise SystemExit(1)
