"""``kiro_crew.memory_stores`` keeps the one module's surface and seams.

The module is a mirror facade (:mod:`kiro_crew._facade_mirror`) over one owner,
``memory_stores_legacy`` (the upgrade of member stores made before durable ids), which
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
from kiro_crew import memory_stores as ms

pytestmark = pytest.mark.xdist_group(name="tree_scan_memory_stores_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers.
SHARED_FACADE_CHECKS = ("known_seams",)

FACADE = "kiro_crew.memory_stores"
OWNERS = (f"{FACADE}_legacy",)

#: Names the test trees are known to patch through the facade, one per kind of seam: an
#: owner's function another owner function calls, and a facade helper the owner reads at
#: call time.
_KNOWN_SEAMS = frozenset({"complete_legacy_member_directory", "_named_store_dir"})

#: Every module-level name the one module bound before the split.
_BASE_MODULE_NAMES = frozenset("""
    Any Callable DEFAULT_MEMORY_STORE EXECUTION_LOGS_DIR_NAME Iterable Iterator
    LEGACY_MEMBER_MANIFEST LEGACY_MEMBER_STORE_REMEDY LEGACY_OWNER_MEMBER_META_KEY
    MEMBER_API_KEY_FILE MEMBER_BACKUPS_DIR_NAME MEMORY_DB_FILE MEMORY_STORES_DIR_NAME
    MEMORY_STORE_NAME_MAX Mapping MemberAlreadyExists MissingExecutionIdentity Path
    STORE_BACKUP_DIR_NAME STORE_INDEX_DIR_NAME Sequence TYPE_CHECKING UnknownMemoryStore
    WINDOWS_DEVICE_STEMS _CREATE_TABLE_RE _DECLARED_MEMO _GUARD_NAMES _GUARD_OWNER
    _HOST_LOCAL_ROOT_ENTRIES _NAMESPACE_LOCK_DEFECT _NAMESPACE_LOCK_STATE _STORE_NAME_RE
    _WINDOWS_RESERVED_BASENAMES __getattr__ _allocate_member_id
    _complete_legacy_member_database _declared_stores _declared_versions
    _is_stripped_member_declaration _legacy_member_database_identity
    _legacy_member_manifest_owner _legacy_member_store_candidates _named_store_dir
    _open_namespace_lock _open_namespace_lock_read_only _provision_member_memory
    _publish_legacy_member_identity _require_legacy_store_files
    _require_private_member_database _set_declared_memo active_store_names annotations
    complete_legacy_member_directory contextmanager copy create_declared_store
    create_store_remedy crew_teams declared_store_names ensure_memory_store_dir errno
    importlib is_host_local_store_state is_lock_write_refusal legacy_member_store_states
    logger logging memory_index_path_for memory_store_binding_defect memory_store_dir_for
    memory_store_name_defect memory_store_namespace_lock memory_store_version
    memory_stores_root migrate_legacy_member_stores named_store_of_db named_store_operation
    named_store_or_empty named_store_product_file open_existing_lock_read_only os
    owned_store_path persist_member_config provision_member_memory re
    repair_legacy_member_stores require_member_memory_store require_memory_store
    resolve_declared_store resolve_store_path retire_unpublished_allocation threading
    unusable_legacy_binding usable_store_names uuid validate_memory_store_name wraps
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
        f"kiro_crew.{p.stem}" for p in Path(ms.__file__).parent.glob("memory_stores_*.py")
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
    assert "memory_stores.py" in importers
    assert importers - family == set()


def test_every_base_name_resolves_and_a_moved_name_is_its_owners_object() -> None:
    assert sorted(name for name in _BASE_MODULE_NAMES if not hasattr(ms, name)) == []
    legacy = sys.modules[OWNERS[0]]
    assert ms.repair_legacy_member_stores is legacy.repair_legacy_member_stores
    assert ms.LEGACY_MEMBER_STORE_REMEDY is legacy.LEGACY_MEMBER_STORE_REMEDY


def test_the_family_logs_through_one_logger_named_for_the_facade() -> None:
    assert ms.logger.name == FACADE
    assert [m.__name__ for m in _family() if vars(m).get("logger").name != FACADE] == []
