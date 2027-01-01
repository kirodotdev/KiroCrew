"""``kiro_crew.events.mcp_source`` keeps the one module's surface and seams.

The module is a mirror facade (:mod:`kiro_crew._facade_mirror`) over one owner,
``mcp_source_listing`` (one server's entry and a sources page), which
reads the facade's own names at call time, so a patch through the facade reaches it.
``test/test_facade_mirror_guards.py`` holds every mirror facade to the shared contract;
these tests pin what is particular to this one.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import ModuleType

import facade_mirror_scan
import owner_import_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror
from kiro_crew.events import mcp_source as ms

pytestmark = pytest.mark.xdist_group(name="tree_scan_mcp_source_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers.
SHARED_FACADE_CHECKS = ("known_seams",)

FACADE = "kiro_crew.events.mcp_source"
OWNERS = (f"{FACADE}_listing",)

#: Names the test trees are known to patch through the facade: limits the facade's own
#: code reads.
_KNOWN_SEAMS = frozenset({"CHECK_SECS", "POLLED_KINDS"})

#: Every module-level name the one module bound before the split.
_BASE_MODULE_NAMES = frozenset("""
    ASKED AUDIT_RENEW_SECS Any AsyncSend Awaitable Binding BuildEvent CHECK_SECS Callable
    DESCRIPTION_MAX_CHARS Gone HEALTH_DENIED HEALTH_GONE HEALTH_OK HEALTH_PAUSED
    HEALTH_RETRYING Holder Holders ID_PREFIX Iterable LIST_AT_ONCE LIST_DEADLINE_SECS
    LIST_WAIT_SECS LIVE_WAIT_SECS LOOK_DEADLINE_SECS LocalEvents McpSource NAMES_PER_SERVER
    NAME_MAX_CHARS Optional POLLED_KINDS Permitted Protocol REASON_MAX_CHARS
    RESUME_RETRY_SECS Refused SCHEMA_MAX_BYTES SEEN_MAX SERVERS_PER_PAGE SOURCE_MCP
    SOURCE_WATCH TEXT_MAX_BYTES WAKES_PER_DAY WatchNotice WatchRows WatchStopped _NAME_CHARS
    _NOT_IN_WAKE_TEXT _RowLock _TERMINAL _always _binding_of _bounded_schema _cut _digest
    _end_reason _finished_watch _fit_bytes _names_after _never_gone _next_day_starts
    _readable _stored_size _terminal _tool_of _unreachable _wake_key annotations asyncio
    datetime enough_names event_names functools hashlib holder_answers json listed_name
    logger logging match_event notice_text occurrence_of redacted row_id_of server_entry
    source_kind sources_page time timezone unsigned_event utc_day wake_text
    """.split())


def _index() -> _facade_mirror.MirrorIndex:
    return vars(ms)[_facade_mirror.INDEX_ATTRIBUTE]


def _family() -> list[ModuleType]:
    return [ms, *(sys.modules[name] for name in _index().owners)]


def _corpus_patched_names() -> set[str]:
    spellings = {FACADE: FACADE}
    names: set[str] = set()
    for path in source_corpus.repo_files_named(".py"):
        rel = path.relative_to(source_corpus.repo_root()).as_posix()
        if not (rel == "conftest.py" or rel.startswith("test/")):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if not facade_mirror_scan._mentions(text, spellings):
            continue
        names |= facade_mirror_scan.text_patched_names(text, spellings).get(FACADE, set())
        if facade_mirror_scan.needs_syntax_tree(text, spellings):
            try:
                events = facade_mirror_scan.patch_events(text, spellings)
            except SyntaxError:
                continue
            names |= facade_mirror_scan.names_by_target(events, {FACADE}).get(FACADE, set())
    return names


def test_a_facade_patch_of_every_scanned_name_reaches_every_module_holding_it() -> None:
    family = _family()
    missed: dict[str, list[str]] = {}
    checked = 0
    for name in sorted(_corpus_patched_names()):
        if not hasattr(ms, name):
            continue  # a test that creates the name with raising=False
        holders = [module for module in family if name in vars(module)]
        sentinel = object()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(ms, name, sentinel)
            stale = [m.__name__ for m in holders if vars(m).get(name) is not sentinel]
            if getattr(ms, name) is not sentinel:
                stale.append(FACADE)
        checked += 1
        if stale:
            missed[name] = stale
    assert missed == {}
    assert checked >= len(_KNOWN_SEAMS)
    assert _index().divergent() == ()


def test_the_owner_is_the_one_sibling_and_never_imports_the_facade_at_run_time() -> None:
    assert isinstance(ms, _facade_mirror.MirroredModule)
    assert _index().owners == OWNERS and _index().excluded == ()
    on_disk = sorted(
        f"kiro_crew.events.{p.stem}" for p in Path(ms.__file__).parent.glob("mcp_source_*.py")
    )
    assert on_disk == sorted(OWNERS)
    for owner in OWNERS:
        tree = ast.parse(Path(sys.modules[owner].__file__ or "").read_text(encoding="utf-8"))
        runtime = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        assert FACADE not in runtime, owner


def test_only_the_family_imports_an_owner() -> None:
    """A module outside the family that imported an owner would hold bindings the
    facade's mirror never indexes, so a patch through the facade would miss it."""
    owners = frozenset(_index().owners)
    family = {
        f"{name.removeprefix('kiro_crew.').replace('.', '/')}.py" for name in (FACADE, *owners)
    }
    sources = source_corpus.iter_candidate_sources(
        require_any=tuple(name.rpartition(".")[2] for name in owners)
    )
    importers = owner_import_scan.owner_importers(
        sources, source_corpus.src_root(), lambda name: name in owners
    )
    # The facade importing its owner proves the scan reads real imports.
    assert "events/mcp_source.py" in importers
    assert importers - family == set()


def test_every_base_name_resolves_and_a_moved_name_is_its_owners_object() -> None:
    assert sorted(name for name in _BASE_MODULE_NAMES if not hasattr(ms, name)) == []
    listing = sys.modules[OWNERS[0]]
    assert ms.sources_page is listing.sources_page and ms.ASKED is listing.ASKED


def test_the_owner_logs_nothing_of_its_own() -> None:
    assert ms.logger.name == FACADE
    assert [m.__name__ for m in _family()[1:] if "logger" in vars(m)] == []
