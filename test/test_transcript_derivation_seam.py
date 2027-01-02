"""The transcript DERIVATION seam, and the fence that keeps every consumer on it.

A restricted (incognito / temporary) transcript is kept on disk for the user to
reopen, and nothing may be DERIVED from it: no summary, no export or transfer
bundle, no suggestions prompt, no MCP history read, no consolidation, no skill.
Every one of those readers takes its rows from disk, and the file's own
``memory_mode`` line is the privacy contract -- a ratchet any writer may tighten
between a reader's check and its read (a same-key hand-over landing a closed
restricted tab's rows; a second gateway on the same data home). Guarding each
consumer separately produced a new finding per consumer. The fix is one seam:
``ConversationLog.derive_messages`` / ``derive_messages_chained`` /
``derive_recent`` (and ``snapshot_for_consolidation(withhold_restricted=True)``)
validate the line and read the rows under ONE ``_locked`` hold and raise
``TranscriptWithheld`` instead of yielding rows a restricted or unreadable line
governs.

The plain reads stay for transcript PLUMBING (resume, save, rewind, fork,
mirror, the History browser, migrations, injections), which must see a
restricted transcript. The fence below enumerates every plain-read reference in
the source tree: a new consumer written against a plain read fails this test and
must either move to the seam or name itself here as plumbing, with the reviewer
seeing that choice in the diff.
"""

from __future__ import annotations

import ast
import functools
import pathlib
from collections import Counter

import file_facts
import pytest
from source_corpus import iter_candidate_sources

from kiro_crew import history as history_mod
from kiro_crew.history import (
    ConversationLog,
    HistoryLockTimeout,
    TranscriptBusy,
    TranscriptWithheld,
)

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"

# Every attribute name that reads transcript ROWS from disk without the seam.
PLAIN_READS = frozenset(
    {
        "read_messages",
        "read_messages_chained",
        "read_messages_chained_full",
        "_read_messages_with_rotated_head",
        "recent",
        "recent_chained",
        "_read_messages",
        "_read_messages_locked",
        "_recent_via_tail",
        "sliding_window",
        "read_file_change_messages",
        "get_unconsolidated",
        "read_newest_first",
        "read_oldest_first",
    }
)

# (module path under src/, plain read) pairs that are TRANSCRIPT PLUMBING --
# they resume, save, rewind, fork, mirror, render, migrate or inject the
# transcript itself and must see a restricted one. Anything that hands rows to a
# model, a peer, a downloadable file or a memory store does NOT belong here: it
# goes through the derivation seam. Keep this sorted; a stale entry fails too.
PLUMBING: frozenset[tuple[str, str]] = frozenset(
    {
        # A plain read through the App Kit seam: an app's own saved slot rows
        # (ChatSlotSDK.transcript), only when the transcript records that app as owner.
        ("kiro_crew/apps/chat_slot_sdk.py", "_read_messages_with_rotated_head"),
        # An inbox delivery's receipt: a yes/no search for one delivery id, no row leaves it.
        ("kiro_crew/channel_host/deliver.py", "read_newest_first"),
        # `kirocrew consolidate`: a yes/no sensitive-session check on a tail
        # consolidate_now left, to report the skip; no rows leave.
        ("kiro_crew/cli_knowledge.py", "_read_messages"),
        # The live session's OWN rows into its OWN prompt / compaction.
        ("kiro_crew/context.py", "read_newest_first"),
        ("kiro_crew/context.py", "read_oldest_first"),
        ("kiro_crew/context.py", "recent"),
        ("kiro_crew/context_assembly/turn_message_skills.py", "recent"),
        # Resume's cursor: counts slot detail's full-reader corpus, renders nothing;
        # and the chat's own history search pages that corpus, as slot detail does.
        ("kiro_crew/dashboard/archived_prefix.py", "read_messages_chained_full"),
        # The conductor mode lock: a yes/no "has a user message" over the chat's
        # own transcript, so a switch through any of its tabs is judged alike; no
        # rows leave.
        ("kiro_crew/dashboard/chat_api/agent_switch.py", "read_oldest_first"),
        # The chat handlers' slot-detail owner, composed into chat_handlers: the
        # same render reads it made.
        ("kiro_crew/dashboard/chat_api/slot_detail.py", "read_messages_chained"),
        ("kiro_crew/dashboard/chat_api/slot_detail.py", "read_messages_chained_full"),
        ("kiro_crew/dashboard/chat_backfill.py", "read_messages_chained"),
        ("kiro_crew/dashboard/chat_backfill.py", "recent"),
        ("kiro_crew/dashboard/chat_fork.py", "read_messages_chained"),
        ("kiro_crew/dashboard/chat_fork.py", "read_messages_chained_full"),
        # ``selection.recent`` -- a mirror selection field, not a transcript read.
        ("kiro_crew/dashboard/chat_mirror.py", "recent"),
        ("kiro_crew/dashboard/chat_rewind.py", "read_messages_chained"),
        ("kiro_crew/dashboard/chat_slack.py", "recent"),
        # The decisions hooks composed into chat_runner: the same read it made.
        ("kiro_crew/dashboard/chat_turn/decisions_hooks.py", "recent"),
        ("kiro_crew/dashboard/chat_threads.py", "read_messages_chained"),
        # A thread's context rows before a parent near the start of the live rows.
        ("kiro_crew/dashboard/chat_threads.py", "read_messages_chained_full"),
        # A retried send: a yes/no "does the owner's chat hold this message id"; no
        # rows leave.
        ("kiro_crew/dashboard/crew_api_chat_send.py", "read_newest_first"),
        # A job tab's fresh reopen copying the rows it hides to their History chat,
        # as a fork copies them, under the same memory mode.
        ("kiro_crew/dashboard/cron_inject.py", "read_messages_chained_full"),
        # Decision cards: whether a thread on disk holds the row answering a card, by id.
        ("kiro_crew/dashboard/decision_cards_delivery.py", "read_newest_first"),
        # ... and the whole chain in order, when a later transcript of it rotated.
        ("kiro_crew/dashboard/decision_cards_delivery.py", "read_messages_chained_full"),
        # Counting the rows a tab's display floor hides; no row leaves.
        ("kiro_crew/dashboard/display_floor.py", "read_messages"),
        # A closed worker's own lane, drawn for the owner of the crew view.
        ("kiro_crew/dashboard/handlers/crew_workers.py", "read_newest_first"),
        # Rendering the transcript's own artifacts / rows to its user.
        ("kiro_crew/dashboard/handlers/artifacts_parts/session_documents.py", "read_messages"),
        # Every load that rebuilds a slot (restore, resume, a channel or cron tab)
        # reads its rows here, with the count of the archived rows before them.
        ("kiro_crew/dashboard/restored_rows.py", "read_messages"),
        ("kiro_crew/dashboard/restored_rows.py", "read_messages_chained"),
        # The Files tab listing the paths this session edited, to its user.
        ("kiro_crew/dashboard/session_files.py", "read_file_change_messages"),
        # The same tab showing one of those edits, as the transcript's own card does.
        ("kiro_crew/dashboard/session_files.py", "read_messages"),
        # Merge-back: whether a note card's row is already on disk; no rows leave.
        ("kiro_crew/dashboard/slot_buffers.py", "_read_messages_with_rotated_head"),
        # SEL audit log `recent`, not a transcript.
        ("kiro_crew/dashboard/handlers/core_security.py", "recent"),
        ("kiro_crew/dashboard/handlers/session_control.py", "read_messages"),
        # The History browser showing the user their own transcript. Its
        # list_sessions(summarize=true) leg goes through the seam (derive_recent).
        # With the rows size rotation archived, so the session reads whole.
        (
            "kiro_crew/dashboard/handlers/sessions_parts/app_scope.py",
            "_read_messages_with_rotated_head",
        ),
        (
            "kiro_crew/dashboard/handlers/sessions_parts/history_reads.py",
            "_read_messages_with_rotated_head",
        ),
        # Search all chats: excerpts of the owner's own transcripts on the same
        # dashboard history surface, read in the paging corpus the jump addresses.
        (
            "kiro_crew/dashboard/handlers/sessions_parts/message_search.py",
            "read_messages_chained_full",
        ),
        ("kiro_crew/decisions/points/compaction_keep.py", "read_messages"),
        # Thread diagnostics probe `recent`, not a transcript.
        ("kiro_crew/diag/threads.py", "recent"),
        ("kiro_crew/discord/session_resume.py", "recent"),
        # SEL `recent`, not a transcript.
        ("kiro_crew/feature_videos.py", "recent"),
        # SEL audit log `recent` (the recurring-failure scan), not a transcript.
        ("kiro_crew/failure_recurrence.py", "recent"),
        # SEL audit log `recent` (the security events field filters), not a transcript.
        ("kiro_crew/sel_filter.py", "recent"),
        # The log and its read projection ARE the plain reads.
        ("kiro_crew/history.py", "_read_messages"),
        ("kiro_crew/history.py", "_read_messages_locked"),
        ("kiro_crew/history.py", "_read_messages_with_rotated_head"),
        ("kiro_crew/history.py", "_recent_via_tail"),
        ("kiro_crew/history.py", "read_file_change_messages"),
        ("kiro_crew/history.py", "read_messages"),
        ("kiro_crew/history.py", "read_messages_chained"),
        ("kiro_crew/history.py", "read_messages_chained_full"),
        ("kiro_crew/history.py", "read_newest_first"),
        ("kiro_crew/history.py", "read_oldest_first"),
        ("kiro_crew/history.py", "recent"),
        ("kiro_crew/history.py", "recent_chained"),
        ("kiro_crew/history.py", "sliding_window"),
        # The log's own members, bound from its owners: the append dedup check, the
        # seam itself, the consolidation snapshot and counts, the thread parent probe.
        ("kiro_crew/history_append.py", "_read_messages"),
        # The archived half of ``recent`` and ``read_newest_first``, and with it
        # recent_with_provenance: a session's OWN cited rows into its OWN prompt.
        ("kiro_crew/history_archive_tail.py", "_read_messages"),
        ("kiro_crew/history_archive_tail.py", "read_newest_first"),
        ("kiro_crew/history_archive_tail.py", "recent"),
        ("kiro_crew/history_derivation.py", "_read_messages"),
        ("kiro_crew/history_derivation.py", "_read_messages_with_rotated_head"),
        ("kiro_crew/history_derivation.py", "read_messages"),
        ("kiro_crew/history_derivation.py", "recent"),
        ("kiro_crew/history_marker.py", "_read_messages"),
        ("kiro_crew/history_threads.py", "read_messages_chained"),
        # Scheduling counts only (`len(...)`); the rows it consolidates come from
        # the gated snapshot and skill detection goes through derive_messages.
        ("kiro_crew/history_consolidation.py", "_read_messages"),
        # The session-end sensitive check: a yes/no, no rows leave.
        ("kiro_crew/history_consolidation.py", "read_newest_first"),
        ("kiro_crew/history_projection_reads.py", "_read_messages"),
        ("kiro_crew/history_projection_reads.py", "_read_messages_locked"),
        ("kiro_crew/history_projection_reads.py", "_recent_via_tail"),
        ("kiro_crew/history_projection_reads.py", "read_messages_chained"),
        # SEL audit log `recent` (the class binds sel_reader's), not a transcript.
        ("kiro_crew/sel.py", "recent"),
        ("kiro_crew/slack/gateway_runtime/nudge_wiring.py", "read_messages"),
        # A yes/no "does this session already have turns" check on its OWN
        # transcript, gating a write to that transcript; no rows leave.
        ("kiro_crew/slack/thread_parent.py", "recent"),
        ("kiro_crew/teams/session_resume.py", "recent"),
    }
)


@file_facts.per_text
def _plain_reads(source: str) -> set[str]:
    return {
        node.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and node.attr in PLAIN_READS
    }


@functools.lru_cache(maxsize=1)
def _plain_read_sites() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    # A site is an attribute spelled as one of the read names, so only the files whose
    # text holds one are parsed.
    for path, source in iter_candidate_sources(require_any=sorted(PLAIN_READS)):
        rel = path.relative_to(SRC).as_posix()
        found.update((rel, name) for name in _plain_reads(source))
    return found


class TestTheFence:
    def test_every_plain_read_in_the_tree_is_named_as_plumbing(self):
        """A consumer written against a plain read must declare itself.

        If this fails on a site you just added: hands the rows to a model, a
        peer, a downloadable file or a memory store? Then use
        ``derive_messages`` / ``derive_messages_chained`` / ``derive_recent``
        (or ``snapshot_for_consolidation(withhold_restricted=True)``) and catch
        ``TranscriptWithheld``. Resuming, saving, rendering or migrating the
        transcript itself? Add the ``(module, read)`` pair to ``PLUMBING`` with a
        one-line reason.
        """
        found = _plain_read_sites()
        # The chat_api owners are in the sweep, not beside it.
        assert {rel for rel, _ in found if rel.startswith("kiro_crew/dashboard/chat_api/")}
        unnamed = sorted(found - PLUMBING)
        assert not unnamed, f"plain transcript reads not named as plumbing: {unnamed}"

    def test_the_plumbing_list_carries_no_stale_entry(self):
        stale = sorted(PLUMBING - _plain_read_sites())
        assert not stale, f"PLUMBING names reads that no longer exist: {stale}"

    def test_the_known_derivers_do_not_use_plain_reads(self):
        """The consumers this seam exists for are not merely fenced -- they are off it."""
        derivers = {
            "kiro_crew/dashboard/chat_summary.py",
            "kiro_crew/dashboard/session_transfer.py",
            "kiro_crew/dashboard/session_transfer_install.py",
            "kiro_crew/dashboard/session_transfer_intake.py",
            "kiro_crew/dashboard/session_transfer_layers.py",
            "kiro_crew/dashboard/session_transfer_staging.py",
            "kiro_crew/dashboard/session_export.py",
            "kiro_crew/suggestions.py",
            "kiro_crew/mcp_tools/sessions.py",
        }
        offenders = sorted(site for site in _plain_read_sites() if site[0] in derivers)
        assert not offenders, offenders


# Transcript-derived writes owned by this seam. The consolidation entries are
# intentionally scoped to that module: the same store methods also serve direct
# owner writes and imports whose source is not a transcript result.
_PUBLISH_NAMES = frozenset(
    {
        "set_cached_intent_summary",
        "set_cached_summary",
        "stage_skill_candidate",
        "create_auto_skill",
        "update_auto_skill",
        "apply_consolidation",
        "append_history",
        "set_semantic",
        "propose_semantic_delete",
        "delete_semantic",
        "write_lesson",
        "write_episodic",
        "write_preferences",
        "write_projects",
        "build_transfer_bundle_async",
    }
)
_PUBLISH_MODULES = frozenset(
    {
        "kiro_crew/dashboard/chat_summary.py",
        "kiro_crew/dashboard/handlers/sessions.py",
        "kiro_crew/dashboard/handlers/sessions_parts/app_scope.py",
        "kiro_crew/dashboard/handlers/sessions_parts/delete_claim.py",
        "kiro_crew/dashboard/handlers/sessions_parts/delete_routes.py",
        "kiro_crew/dashboard/handlers/sessions_parts/health.py",
        "kiro_crew/dashboard/handlers/sessions_parts/history_reads.py",
        "kiro_crew/dashboard/handlers/sessions_parts/live_turn.py",
        "kiro_crew/dashboard/handlers/sessions_parts/restart.py",
        "kiro_crew/dashboard/handlers/sessions_parts/slot_teardown.py",
        "kiro_crew/dashboard/handlers/sessions_parts/summaries.py",
        "kiro_crew/dashboard/handlers/sessions_parts/tool_policy.py",
        "kiro_crew/dashboard/handlers/sessions_parts/usage_refresh.py",
        "kiro_crew/dashboard/handlers/sessions_parts/usage_scrape.py",
        "kiro_crew/dashboard/session_export.py",
        "kiro_crew/dashboard/handlers_instances.py",
        "kiro_crew/dashboard/handlers_instances_gate.py",
        "kiro_crew/dashboard/handlers_instances_peer.py",
        "kiro_crew/history_consolidation.py",
        "kiro_crew/history_consolidation_memory.py",
        "kiro_crew/history_consolidation_pass.py",
        "kiro_crew/history_consolidation_skills.py",
        "kiro_crew/history_consolidation_span.py",
    }
)
_EXPECTED_PUBLISHERS = Counter(
    {
        (
            "kiro_crew/dashboard/chat_summary.py",
            "_publish_if_derivation_is_allowed",
            "set_cached_intent_summary",
        ): 1,
        (
            "kiro_crew/dashboard/handlers/sessions_parts/summaries.py",
            "_publish_if_derivation_is_allowed",
            "set_cached_summary",
        ): 1,
        ("kiro_crew/history_consolidation_pass.py", "_write_preferences", "write_preferences"): 1,
        ("kiro_crew/history_consolidation_pass.py", "_write_projects", "write_projects"): 1,
        (
            "kiro_crew/history_consolidation_pass.py",
            "_apply_member_consolidation",
            "apply_consolidation",
        ): 1,
        (
            "kiro_crew/history_consolidation_pass.py",
            "_append_history_under_hold",
            "append_history",
        ): 1,
        (
            "kiro_crew/history_consolidation_memory.py",
            "_write_structured_memory",
            "propose_semantic_delete",
        ): 1,
        (
            "kiro_crew/history_consolidation_memory.py",
            "_write_structured_memory",
            "delete_semantic",
        ): 1,
        (
            "kiro_crew/history_consolidation_memory.py",
            "_write_structured_memory",
            "set_semantic",
        ): 1,
        ("kiro_crew/history_consolidation_memory.py", "_save_lessons", "write_lesson"): 1,
        (
            "kiro_crew/history_consolidation_memory.py",
            "_write_structured_memory",
            "write_episodic",
        ): 1,
        (
            "kiro_crew/history_consolidation_skills.py",
            "_stage_skill_update",
            "stage_skill_candidate",
        ): 1,
        (
            "kiro_crew/history_consolidation_skills.py",
            "_process_auto_skills",
            "stage_skill_candidate",
        ): 1,
        (
            "kiro_crew/history_consolidation_skills.py",
            "_process_auto_skills",
            "create_auto_skill",
        ): 1,
        (
            "kiro_crew/history_consolidation_skills.py",
            "_process_auto_skills",
            "update_auto_skill",
        ): 1,
        (
            "kiro_crew/dashboard/session_export.py",
            "api_chat_slot_export",
            "build_transfer_bundle_async",
        ): 1,
        (
            "kiro_crew/dashboard/handlers_instances.py",
            "api_instances_send_session",
            "build_transfer_bundle_async",
        ): 1,
    }
)
# These builders must run outside the hold because each awaits file/model-state
# assembly. Their consumer revalidates immediately before its synchronous
# response commit or awaited tunnel send; the ordering is pinned below.
_PUBLICATION_ALLOWLIST = {
    (
        "kiro_crew/dashboard/session_export.py",
        "api_chat_slot_export",
        "build_transfer_bundle_async",
    ): "bundle assembly awaits; the response commit revalidates afterwards",
    (
        "kiro_crew/dashboard/handlers_instances.py",
        "api_instances_send_session",
        "build_transfer_bundle_async",
    ): "bundle assembly awaits; the tunnel send revalidates afterwards",
}


def _guard_name(expr: ast.expr) -> str:
    call = expr if isinstance(expr, ast.Call) else None
    target = call.func if call is not None else expr
    return target.attr if isinstance(target, ast.Attribute) else ""


def _publication_sites() -> list[tuple[str, str, str, int, bool]]:
    found: list[tuple[str, str, str, int, bool]] = []

    class _Visitor(ast.NodeVisitor):
        def __init__(self, rel: str) -> None:
            self.rel = rel
            self.functions: list[str] = []
            self.guarded = 0

        def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            self.functions.append(node.name)
            self.generic_visit(node)
            self.functions.pop()

        visit_FunctionDef = _visit_function  # noqa: N815 - ast.NodeVisitor protocol
        visit_AsyncFunctionDef = _visit_function  # noqa: N815 - ast.NodeVisitor protocol

        def visit_With(self, node: ast.With) -> None:  # noqa: N802 - ast protocol
            guarded = any(
                _guard_name(item.context_expr)
                in {
                    "publication_hold",
                    "_publication_hold_checked",
                    "_skill_publication_guard",
                }
                for item in node.items
            )
            self.guarded += int(guarded)
            self.generic_visit(node)
            self.guarded -= int(guarded)

        visit_AsyncWith = visit_With  # noqa: N815 - ast.NodeVisitor protocol

        def visit_Call(self, node: ast.Call) -> None:  # noqa: N802 - ast protocol
            if isinstance(node.func, ast.Attribute):
                name = node.func.attr
            elif isinstance(node.func, ast.Name):
                name = node.func.id
            else:
                name = ""
            if name in _PUBLISH_NAMES and self.functions:
                found.append((self.rel, self.functions[-1], name, node.lineno, self.guarded > 0))
            self.generic_visit(node)

    for rel in sorted(_PUBLISH_MODULES):
        path = SRC / rel
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        _Visitor(rel).visit(tree)
    return found


def _calls_in_function(rel: str, function: str) -> dict[str, list[int]]:
    tree = ast.parse((SRC / rel).read_text(encoding="utf-8"), filename=rel)
    node = next(
        item
        for item in ast.walk(tree)
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == function
    )
    calls: dict[str, list[int]] = {}
    for item in ast.walk(node):
        if not isinstance(item, ast.Call):
            continue
        if isinstance(item.func, ast.Attribute):
            name = item.func.attr
        elif isinstance(item.func, ast.Name):
            name = item.func.id
        else:
            continue
        calls.setdefault(name, []).append(item.lineno)
    return calls


class TestThePublicationFence:
    def test_every_transcript_derived_publish_site_is_enumerated_and_guarded(self):
        sites = _publication_sites()
        counts = Counter((rel, function, name) for rel, function, name, _line, _guarded in sites)
        assert counts == _EXPECTED_PUBLISHERS
        unguarded = [
            (rel, function, name, line)
            for rel, function, name, line, guarded in sites
            if not guarded and (rel, function, name) not in _PUBLICATION_ALLOWLIST
        ]
        assert (
            not unguarded
        ), f"transcript-derived publications bypass publication_hold: {unguarded}"

    def test_the_publication_allowlist_is_reasoned_and_not_stale(self):
        site_keys = {
            (rel, function, name) for rel, function, name, _line, _guarded in _publication_sites()
        }
        assert set(_PUBLICATION_ALLOWLIST) <= site_keys
        assert all(reason.strip() for reason in _PUBLICATION_ALLOWLIST.values())

    def test_the_skill_guard_is_the_publication_seam(self):
        calls = _calls_in_function(
            "kiro_crew/history_consolidation_skills.py", "_skill_publication_guard"
        )
        assert len(calls.get("_publication_hold_checked", [])) == 1
        assert not calls.get("publication_hold")
        assert not calls.get("derivation_hold")
        checked = _calls_in_function(
            "kiro_crew/history_consolidation.py", "_publication_hold_checked"
        )
        assert len(checked.get("publication_hold", [])) == 1
        assert len(checked.get("_persistence_disabled", [])) == 1

    def test_no_publication_hold_spans_an_await_or_model_call(self):
        forbidden = {
            "_call_llm",
            "run_bg_oneliner",
            "embed_lesson",
            "embed_episodic",
            "embed_semantic",
            "embed_semantic_retirement",
            "_try_embed",
        }
        offenders: list[tuple[str, int, str]] = []
        # The log's facade and every owner it binds members from, plus the
        # merge-back draft commit under the fork's hold and the note delivery
        # holding a source transcript through its durable write.
        holders = (
            {"kiro_crew/history.py"}
            | {f"kiro_crew/{owner.rsplit('.', 1)[-1]}.py" for owner in history_mod._OWNERS}
            | {"kiro_crew/dashboard/chat_merge_back.py", "kiro_crew/dashboard/chat_handlers.py"}
        )
        for rel in sorted(_PUBLISH_MODULES | holders):
            tree = ast.parse((SRC / rel).read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.With, ast.AsyncWith)):
                    continue
                if not any(
                    _guard_name(item.context_expr)
                    in {"publication_hold", "_publication_hold_checked"}
                    for item in node.items
                ):
                    continue
                for child in ast.walk(node):
                    if isinstance(child, ast.Await):
                        offenders.append((rel, node.lineno, "await"))
                    elif isinstance(child, ast.Call):
                        name = (
                            child.func.attr
                            if isinstance(child.func, ast.Attribute)
                            else child.func.id if isinstance(child.func, ast.Name) else ""
                        )
                        if name in forbidden:
                            offenders.append((rel, node.lineno, name))
        assert not offenders, f"publication_hold spans slow work: {offenders}"

    @pytest.mark.parametrize(
        ("rel", "function", "commit"),
        [
            (
                "kiro_crew/dashboard/session_export.py",
                "api_chat_slot_export",
                "_StagedExport",
            ),
            (
                "kiro_crew/dashboard/handlers_instances.py",
                "api_instances_send_session",
                "send_session_bundle",
            ),
        ],
    )
    def test_egress_revalidates_after_assembly_immediately_before_commit(
        self, rel, function, commit
    ):
        calls = _calls_in_function(rel, function)
        build = calls["build_transfer_bundle_async"]
        hold = calls["publication_hold"]
        committed = calls[commit]
        assert len(build) == len(hold) == 1
        assert committed
        assert build[0] < hold[0] < max(committed)

    @pytest.mark.parametrize(
        ("function", "embed_call", "write_call"),
        [
            ("_save_lessons", "embed_lesson", "write_lesson"),
            ("_write_structured_memory", "embed_episodic", "write_episodic"),
            ("_write_structured_memory", "embed_semantic", "set_semantic"),
            (
                "_write_structured_memory",
                "embed_semantic_retirement",
                "set_semantic",
            ),
        ],
    )
    def test_consolidation_embedding_precedes_the_publication_hold(
        self, function, embed_call, write_call
    ):
        calls = _calls_in_function("kiro_crew/history_consolidation_memory.py", function)
        assert len(calls[embed_call]) == len(calls[write_call]) == 1
        assert calls["_publication_hold_checked"]
        holds_before_write = [
            line for line in calls["_publication_hold_checked"] if line < calls[write_call][0]
        ]
        assert holds_before_write
        assert calls[embed_call][0] < max(holds_before_write) < calls[write_call][0]

    @pytest.mark.parametrize(
        ("rel", "function", "write_call"),
        [
            (
                "kiro_crew/dashboard/chat_api/handover_drain.py",
                "_persist_handover_tail",
                "save_slot_off_loop",
            ),
            (
                "kiro_crew/dashboard/chat_turn/tool_rows.py",
                "_persist_tool_result_rows",
                "save_slot_off_loop",
            ),
            (
                "kiro_crew/dashboard/chat_title.py",
                "_persist_title",
                "to_thread",
            ),
        ],
    )
    def test_every_tightening_cas_refusal_continues_to_its_durable_write(
        self, rel, function, write_call
    ):
        tree = ast.parse((SRC / rel).read_text(encoding="utf-8"), filename=rel)
        node = next(
            item
            for item in ast.walk(tree)
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == function
        )
        handlers = {
            handler.type.id
            for handler in ast.walk(node)
            if isinstance(handler, ast.ExceptHandler) and isinstance(handler.type, ast.Name)
        }
        calls = _calls_in_function(rel, function)
        tightening = calls.get("tighten_replacement_to_restricted_original", []) + calls.get(
            "_tighten_replacement_to_restricted_original", []
        )
        assert "UnknownMemoryStore" in handlers
        assert len(tightening) == 1
        assert tightening[0] < min(calls[write_call])


KEY = "dashboard:seam"


def _log(tmp_path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        log.append(KEY, "user", "PRIVATE-1")
        log.append(KEY, "assistant", "PRIVATE-2")
    return log


class TestTheSeam:
    def test_a_persistent_line_yields_the_same_rows_as_the_plain_read(self, tmp_path):
        log = _log(tmp_path)
        assert log.derive_messages(KEY) == log.read_messages(KEY)
        plain_chained = log.read_messages_chained(KEY)
        assert log.derive_messages_chained(KEY) is plain_chained
        full_rows, full_keys = log.derive_messages_chained_full_with_keys(KEY)
        assert full_rows == log.read_messages_chained_full(KEY)
        assert full_keys == (KEY,)
        assert log.derive_recent(KEY, 1) == log.recent(KEY, 1)
        assert [m["content"] for m in log.derive_recent(KEY, 5, roles={"user"})] == ["PRIVATE-1"]

    def test_an_absent_file_is_not_a_refusal(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path / "sessions")
        log.init()
        assert log.derive_messages("dashboard:nothing-here") == []
        assert log.derive_recent("dashboard:nothing-here") == []

    @pytest.mark.parametrize("mode", ["incognito", "temporary", "Incognito"])
    def test_a_restricted_line_withholds_every_shape(self, tmp_path, mode):
        log = _log(tmp_path)
        with history_mod.allow_on_loop_persist():
            log.update_metadata(KEY, {"memory_mode": mode})
        for read in (
            lambda: log.derive_messages(KEY),
            lambda: log.derive_messages_chained(KEY),
            lambda: log.derive_messages_chained_full_with_keys(KEY),
            lambda: log.derive_recent(KEY, 5),
            lambda: log.snapshot_for_consolidation(KEY, withhold_restricted=True),
        ):
            with pytest.raises(TranscriptWithheld):
                read()
        # The plain reads still serve the transcript's own plumbing.
        assert [m["content"] for m in log.read_messages(KEY)] == ["PRIVATE-1", "PRIVATE-2"]

    @pytest.mark.parametrize("mode", ["persistent", "incognito"])
    def test_archived_rows_are_derived_only_beside_their_live_transcript(
        self, tmp_path, monkeypatch, mode
    ):
        """The live file's line governs the archived rows; with that file gone, none are read."""
        monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", 400)
        monkeypatch.setattr(history_mod, "_SESSION_KEEP_LINES", 3)
        log = ConversationLog(base_dir=tmp_path / "sessions")
        with history_mod.allow_on_loop_persist():
            for i in range(20):
                log.append(KEY, "user", f"PRIVATE-{i:02d} with enough text to exceed the limit")
            assert len(log.derive_messages_full(KEY)) == 20
            assert len(log.derive_messages_chained_full_with_keys(KEY)[0]) == 20
            log.update_metadata(KEY, {"memory_mode": mode})
            log.delete_session(KEY, keep_archive=True)
        assert log.read_rotated_messages(KEY), "the archive stays"
        assert log.derive_messages_full(KEY) == []
        assert log.derive_messages_chained_full_with_keys(KEY)[0] == []

    def test_publication_hold_allows_one_persistent_write(self, tmp_path):
        log = _log(tmp_path)
        published: list[str] = []
        with log.publication_hold(KEY):
            published.append("written")
        assert published == ["written"]

    @pytest.mark.parametrize("mode", ["incognito", "temporary"])
    def test_publication_hold_refuses_a_restricted_line(self, tmp_path, mode):
        log = _log(tmp_path)
        with history_mod.allow_on_loop_persist():
            log.update_metadata(KEY, {"memory_mode": mode})
        with pytest.raises(TranscriptWithheld):
            with log.publication_hold(KEY):
                raise AssertionError("the publication body ran")

    def test_an_unreadable_line_withholds(self, tmp_path, monkeypatch):
        log = _log(tmp_path)
        monkeypatch.setattr(type(log), "_read_metadata_status", lambda self, key: ({}, False))
        with pytest.raises(TranscriptWithheld):
            log.derive_messages(KEY)

    def test_the_line_is_validated_under_the_same_lock_as_the_rows(self, tmp_path, monkeypatch):
        """A tightening that lands while the seam holds the lock cannot slip a row out.

        The writer that tightens a line (the hand-over save) takes ``_locked`` too,
        so under the seam's hold it waits; a tightening that lands first is seen by
        the seam's own check. Modelled here by tightening from INSIDE the lock,
        after the check: the rows the seam returns are still the ones the check
        vouched for, because both happened in one hold -- and the next derivation
        is refused.
        """
        log = _log(tmp_path)
        real_read = type(log).read_messages
        state = {"tightened": False}

        def _read_then_tighten(self, key):
            rows = real_read(self, key)
            if not state["tightened"]:
                state["tightened"] = True
                with history_mod.allow_on_loop_persist():
                    self.update_metadata(key, {"memory_mode": "incognito"})
            return rows

        monkeypatch.setattr(type(log), "read_messages", _read_then_tighten)
        first = log.derive_messages(KEY)
        assert [m["content"] for m in first] == ["PRIVATE-1", "PRIVATE-2"]
        with pytest.raises(TranscriptWithheld):
            log.derive_messages(KEY)


class TestTheSeamCoversTheWholeChain:
    """A chained read concatenates every transcript sharing the tab id.

    The contract that governs the result is the strictest line among ALL of them:
    a legacy tab whose earlier file was tightened to ``temporary`` must not ride
    its rows out under a persistent sibling's line. Every chained transcript is
    locked and validated before a row is read.
    """

    @staticmethod
    def _chain(tmp_path) -> ConversationLog:
        log = ConversationLog(base_dir=tmp_path / "sessions")
        log.init()
        with history_mod.allow_on_loop_persist():
            log.append("dashboard:chat-0", "user", "OLDER-PRIVATE", tab_id="tab-legacy")
            log.append("dashboard:chat-1", "user", "NEWER-PUBLIC", tab_id="tab-legacy")
        assert log.chained_keys("dashboard:chat-1") == ["dashboard:chat-0", "dashboard:chat-1"]
        return log

    def test_a_persistent_chain_reads_every_file(self, tmp_path):
        log = self._chain(tmp_path)
        rows = log.derive_messages_chained("dashboard:chat-1")
        assert [m["content"] for m in rows] == ["OLDER-PRIVATE", "NEWER-PUBLIC"]
        assert rows == log.read_messages_chained("dashboard:chat-1")
        full_rows, full_keys = log.derive_messages_chained_full_with_keys("dashboard:chat-1")
        assert full_rows == log.read_messages_chained_full("dashboard:chat-1")
        assert full_keys == ("dashboard:chat-0", "dashboard:chat-1")

    @pytest.mark.parametrize("mode", ["incognito", "temporary", "Temporary"])
    def test_a_restricted_sibling_withholds_the_whole_chain(self, tmp_path, mode):
        log = self._chain(tmp_path)
        with history_mod.allow_on_loop_persist():
            log.update_metadata("dashboard:chat-0", {"memory_mode": mode})
        # The requested key's own line is still persistent...
        assert "memory_mode" not in log.get_metadata("dashboard:chat-1")
        # ...and the seam still refuses, because the sibling's line governs its rows.
        with pytest.raises(TranscriptWithheld):
            log.derive_messages_chained("dashboard:chat-1")
        with pytest.raises(TranscriptWithheld):
            log.derive_messages_chained_full_with_keys("dashboard:chat-1")
        with pytest.raises(TranscriptWithheld):
            with log.publication_hold("dashboard:chat-1"):
                raise AssertionError("the publication body ran")
        # Plumbing still sees the chain.
        assert len(log.read_messages_chained("dashboard:chat-1")) == 2

    def test_an_unreadable_sibling_line_withholds_the_whole_chain(self, tmp_path, monkeypatch):
        log = self._chain(tmp_path)
        real_status = type(log)._read_metadata_status

        def _status(self, key):
            if key == "dashboard:chat-0":
                return {}, False
            return real_status(self, key)

        monkeypatch.setattr(type(log), "_read_metadata_status", _status)
        with pytest.raises(TranscriptWithheld):
            log.derive_messages_chained("dashboard:chat-1")
        with pytest.raises(TranscriptWithheld):
            log.derive_messages_chained_full_with_keys("dashboard:chat-1")

    def test_a_chain_that_grows_while_being_locked_is_refused_as_busy(self, tmp_path, monkeypatch):
        """A file joining the chain between the resolve and the hold is unlocked and
        unvalidated, so the read is refused rather than served -- as TranscriptBusy,
        the same answer ``publication_hold`` gives a changed chain, so an export of a
        persistent chat maps it to its retryable 503 and not to a privacy 400."""
        log = self._chain(tmp_path)
        real_chained = type(log).chained_keys
        calls = {"n": 0}

        def _grow_on_second_resolve(self, key):
            keys = real_chained(self, key)
            calls["n"] += 1
            if calls["n"] == 2:
                return keys + ["dashboard:chat-late"]
            return keys

        monkeypatch.setattr(type(log), "chained_keys", _grow_on_second_resolve)
        with pytest.raises(TranscriptBusy):
            log.derive_messages_chained("dashboard:chat-1")
        calls["n"] = 0
        with pytest.raises(TranscriptBusy):
            log.derive_messages_chained_with_keys("dashboard:chat-1")
        calls["n"] = 0
        with pytest.raises(TranscriptBusy):
            log.derive_messages_chained_full_with_keys("dashboard:chat-1")

    def test_a_member_joining_after_validation_is_not_read(self, tmp_path, monkeypatch):
        """The settled, validated keys are the complete read set.

        A third chain resolution can observe a member whose lock was never held and
        whose line was never validated. The derivation read must not resolve again.
        """
        log = self._chain(tmp_path)
        late = "dashboard:chat-late"
        with history_mod.allow_on_loop_persist():
            log.append(late, "user", "LATE-PRIVATE", tab_id="tab-legacy")
            log.update_metadata(late, {"memory_mode": "temporary"})
        projection = log._read_projection
        settled = ["dashboard:chat-0", "dashboard:chat-1"]
        calls = {"n": 0}

        def _join_on_third_resolve(self, key):
            calls["n"] += 1
            assert key == "dashboard:chat-1"
            return settled + ([late] if calls["n"] >= 3 else [])

        monkeypatch.setattr(type(projection), "chained_keys", _join_on_third_resolve)
        rows = log.derive_messages_chained("dashboard:chat-1")

        assert calls["n"] == 2, "the derivation read resolved its validated chain again"
        assert [row["content"] for row in rows] == ["OLDER-PRIVATE", "NEWER-PUBLIC"]

    def test_a_member_joining_after_full_validation_is_not_read(self, tmp_path, monkeypatch):
        log = self._chain(tmp_path)
        late = "dashboard:chat-late"
        with history_mod.allow_on_loop_persist():
            log.append(late, "user", "LATE-PRIVATE", tab_id="tab-legacy")
            log.update_metadata(late, {"memory_mode": "temporary"})
        projection = log._read_projection
        settled = ["dashboard:chat-0", "dashboard:chat-1"]
        calls = {"n": 0}

        def _join_on_third_resolve(self, key):
            calls["n"] += 1
            assert key == "dashboard:chat-1"
            return settled + ([late] if calls["n"] >= 3 else [])

        monkeypatch.setattr(type(projection), "chained_keys", _join_on_third_resolve)
        rows, keys = log.derive_messages_chained_full_with_keys("dashboard:chat-1")

        assert calls["n"] == 2, "the full derivation read resolved its validated chain again"
        assert [row["content"] for row in rows] == ["OLDER-PRIVATE", "NEWER-PUBLIC"]
        assert keys == tuple(settled)


class TestABusyTranscriptIsARefusalNotAnError:
    """A lock the seam cannot take in time answers TranscriptBusy, a TranscriptWithheld.

    The seam's hold is a patient, cross-process acquire with a ceiling. A reader
    that cannot obtain it cannot vouch for the contract, so it gets no rows -- and
    because the refusal is a TranscriptWithheld every caller's best-effort skip
    already handles it, while a person-facing caller can still tell busy apart.
    """

    @staticmethod
    def _timeout_on_lock(log, monkeypatch):
        import contextlib

        @contextlib.contextmanager
        def _raise(self, stems):
            raise HistoryLockTimeout("held by another writer")
            yield  # pragma: no cover

        monkeypatch.setattr(type(log), "locked_stems", _raise)

    def test_every_seam_shape_answers_busy(self, tmp_path, monkeypatch):
        log = _log(tmp_path)
        self._timeout_on_lock(log, monkeypatch)

        def _publish() -> None:
            with log.publication_hold(KEY):
                raise AssertionError("the publication body ran")

        for read in (
            lambda: log.derive_messages(KEY),
            lambda: log.derive_messages_chained(KEY),
            lambda: log.derive_messages_chained_full_with_keys(KEY),
            lambda: log.derive_recent(KEY, 5),
            lambda: log.snapshot_for_consolidation(KEY, withhold_restricted=True),
            _publish,
        ):
            with pytest.raises(TranscriptBusy) as excinfo:
                read()
            assert isinstance(excinfo.value, TranscriptWithheld)
            assert isinstance(excinfo.value.__cause__, HistoryLockTimeout)

    def test_the_ungated_snapshot_still_raises_the_raw_timeout(self, tmp_path, monkeypatch):
        """Plumbing keeps the plain exception; only the seam translates it."""
        log = _log(tmp_path)
        self._timeout_on_lock(log, monkeypatch)
        with pytest.raises(HistoryLockTimeout):
            log.snapshot_for_consolidation(KEY)
