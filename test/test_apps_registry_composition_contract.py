"""The App Registry's composition: one facade over private pipeline owners.

``kiro_crew.apps.registry`` is the registry's only import path and patch surface, and
its responsibilities live in ``kiro_crew.apps.registry_pipeline``. For that split to
be invisible to every caller, each property below is pinned in the direction that
would catch a regression rather than in the direction that restates the code.

* Every name of the one-module registry resolves on the facade, to the object its
  owner holds (:data:`FROZEN_NAMES`, frozen rather than derived, because a list
  derived from the facade agrees with any facade).
* A name and the symbol it denotes cannot come apart: every module holding a name
  holds the same object, and a write through the facade reaches all of them -- the
  one-namespace behaviour several hundred ``monkeypatch.setattr(registry, ...)`` and
  ``mock.patch("kiro_crew.apps.registry....")`` sites rely on.
* The owners form one acyclic stack under the facade and none imports it. The three
  constructs repository guards pin to ``registry.py`` stay there, and exactly three
  call sites reach them through ``registry_pipeline._facade()`` at call time.
* No test patches a forwarded name with ``create=True``, the one spelling the
  facade cannot undo.

The ``create=True`` guard and the AST reader behind it are in
``test_apps_registry_composition_contract_patch_spellings.py``.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
import itertools
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

import composition_contract_checks
import pytest

from kiro_crew.apps import registry
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.registry_pipeline import caches, sources, subprocess_env

# One group per file, the shape every tree-scan file takes: the cases below parse
# the facade's and every owner's source.
pytestmark = pytest.mark.xdist_group(name="tree_scan_apps_registry_composition")

_REPO_ROOT = Path(__file__).resolve().parents[1]
_PIPELINE_DIR = _REPO_ROOT / "src/kiro_crew/apps/registry_pipeline"
_PIPELINE_PACKAGE = "kiro_crew.apps.registry_pipeline"

#: The owners in the facade's declared layer order, lowest first. Read from the
#: facade, so adding an owner needs no edit here; the package-membership check below
#: still fails when an owner on disk is missing from that order.
PARTS: tuple[ModuleType, ...] = tuple(
    importlib.import_module(name) for name in registry._PART_MODULES
)

#: The registry's module-level surface: every name the one-module ``registry.py``
#: bound, dunders excluded. A name leaves this list only when the symbol it names is
#: deliberately deleted; a name added since needs no line here.
FROZEN_NAMES: tuple[str, ...] = (
    "Any",
    "AppManifest",
    "Awaitable",
    "Callable",
    "DESKTOP_BUILD_STEP_UNSUPPORTED",
    "FIRST_PARTY_AUTHORS",
    "IPv6Address",
    "InstalledTreeRefused",
    "Iterable",
    "Iterator",
    "Literal",
    "NATIVE_WINDOWS_HOOK_REFUSAL",
    "NATIVE_WINDOWS_SHELL_REFUSAL",
    "Path",
    "PinnedPathRefusal",
    "PlatformCompositionError",
    "RESERVED_APP_NAME_CODE",
    "SOURCE_REGISTRY_PREFIX",
    "StreamingLogLines",
    "_BUILD_TIMEOUT",
    "_CACHE_EXPIRY_BACKDATE_SLACK",
    "_CLONE_TIMEOUT",
    "_COMMIT_SHA_RE",
    "_DESKTOP_BUILD_REFUSAL",
    "_DESKTOP_LAYOUT_FILES",
    "_DETECT_PROBE_ENV_KEYS",
    "_EXTERNAL_REGISTRY_CACHE_TTL",
    "_GIT_AUTH_FAILURE_MARKERS",
    "_GIT_CLONE_LOCALE",
    "_GIT_CREDENTIAL_ENV_KEYS",
    "_GIT_FAILURE_CLASS_LABELS",
    "_HEAD_READ_LIMIT",
    "_InstallVerb",
    "_KILL_GRACE_PERIOD",
    "_MANIFEST_CACHE_GC_GRACE",
    "_MANIFEST_CACHE_TTL",
    "_MANIFEST_SOURCE_SUBDIR",
    "_MoveAsideUndoFailed",
    "_PACKED_REFS_READ_LIMIT",
    "_PUBLIC_GIT_HOSTS",
    "_REFUSAL_LINES",
    "_REGISTRY_FILE",
    "_REGISTRY_REVIEW_TIERS",
    "_REGISTRY_ROW_KEYS",
    "_REGISTRY_TRUST_TIERS",
    "_REVIEW_COMMUNITY",
    "_REVIEW_CURATED",
    "_REVIEW_UNSET",
    "_SAFE_ENV_KEYS",
    "_SCRIPT_TIMEOUT",
    "_STALE_CHECKOUT_PATTERN",
    "_STALE_CHECKOUT_RETENTION_DAYS",
    "_TRUST_INDEX",
    "_TRUST_OWNER",
    "_absent",
    "_app_sources_dir",
    "_append_external_registry_apps",
    "_apply_configured_branch",
    "_apply_trust_fields",
    "_catalog_installable_rows",
    "_catalog_row_supersedes_seed",
    "_clone_branch_matches",
    "_clone_build_app",
    "_clone_build_app_locked",
    "_clone_origin_matches",
    "_clone_origin_url",
    "_clone_sandbox_mode",
    "_communicate_with_timeout",
    "_configured_registry_hosts",
    "_contained_join",
    "_context_clone_sandbox_mode",
    "_credential_free_external_registry_entries",
    "_credential_free_external_registry_value",
    "_desktop_build_refusal",
    "_desktop_gate_probe",
    "_desktop_layout_present",
    "_detect_installed_probe",
    "_detect_probe_env",
    "_edition_registry_rows",
    "_effective_registries",
    "_enrich_with_install_status",
    "_entry_git_url",
    "_expire_cache_file",
    "_external_registry_app_by_repo",
    "_external_registry_cache_identity",
    "_external_registry_cache_path",
    "_external_registry_cache_path_for_identity",
    "_external_registry_repos",
    "_external_registry_row",
    "_fetch_and_cache_external_registry",
    "_fetch_app_manifest",
    "_fetch_external_registry_index",
    "_fold_author",
    "_gc_manifest_cache_dir",
    "_git_clone_or_pull",
    "_git_fetch_branch",
    "_git_fetch_commit",
    "_git_fetch_ref",
    "_git_output_is_auth_shaped",
    "_git_target_has_ambiguous_scp_prefix",
    "_git_target_has_ambiguous_ssh_userinfo",
    "_git_target_has_query_or_fragment",
    "_git_target_is_unsupported",
    "_git_transport_env",
    "_git_url_host",
    "_identity",
    "_install_coordinates",
    "_installed_tree_preview",
    "_is_catalog_row",
    "_is_external_row",
    "_is_owner_designated_repo",
    "_is_probe_env_key",
    "_is_safe_env_key",
    "_is_safe_registry_subdir",
    "_is_ssh_git_url",
    "_is_stale_candidate",
    "_is_supported_registry_transport",
    "_kill_group_members",
    "_kill_process_group",
    "_layout_cleanup_escaped",
    "_legacy_external_registry_cache_path",
    "_load_external_registries",
    "_load_registry_file",
    "_loggable_git_transport_output",
    "_looks_like_git_url",
    "_manifest_cache_dir",
    "_manifest_cache_path",
    "_manifest_shell_platform_refusal",
    "_manifest_source_coordinates",
    "_merge_manifest",
    "_move_checkout_aside",
    "_normalize_git_target",
    "_normalized_ipv6_literal",
    "_official_entry",
    "_owner_designated_repo_target",
    "_owner_tier_confirmed",
    "_pinned_registries",
    "_pinned_registry_entry",
    "_platform",
    "_provisioning_declared",
    "_public_registry_name",
    "_read_clone_branch",
    "_read_external_registry_cache",
    "_read_git_metadata_bounded",
    "_read_manifest_cache",
    "_redact_url_userinfo",
    "_redacted_git_failure_class",
    "_refusal_line",
    "_refuse_identity_mismatch",
    "_registry_app_candidates",
    "_registry_identity_key",
    "_registry_trust_tier",
    "_registry_trust_tier_of",
    "_remote_controlled_url",
    "_remove_legacy_credential_registry_cache",
    "_remove_legacy_name_keyed_registry_cache",
    "_remove_new_layout_files",
    "_rename_and_refresh_mtime",
    "_report_retained_stale_checkouts",
    "_requirements_owned_by_the_runtime",
    "_resolve_install_entry",
    "_resolve_manifest",
    "_resolve_registry_row",
    "_resolved_clone_commit",
    "_restorable_or_none",
    "_restore_moved_aside",
    "_retained_startup_refusal",
    "_rmtree_force_settled",
    "_roll_back_post_script_refusal",
    "_run_app_build",
    "_safe_cache_stem",
    "_same_git_target",
    "_seed_row",
    "_sel_credential_decision",
    "_sel_credential_grant",
    "_sel_fn",
    "_set_aside_new_layout_files",
    "_stale_sibling",
    "_store_asset_path",
    "_strip_git_target_userinfo",
    "_sweep_stale_checkouts",
    "_sweep_stale_checkouts_sync",
    "_trust_repository_bindings",
    "_unpoison_rejected_checkout",
    "_valid_git_port",
    "_version_newer",
    "_write_external_registry_cache",
    "_write_manifest_cache",
    "annotations",
    "anonymous_git_env",
    "app_admission_denied",
    "app_backend_secret_mask_targets",
    "app_execution_denied",
    "app_name_error",
    "app_source_dir",
    "asyncio",
    "atomic_write",
    "cgroup_scope_argv",
    "config_dir",
    "contextmanager",
    "copy_app_tree_as_installed",
    "create_subprocess_limited",
    "current_context",
    "datetime",
    "get_app",
    "get_registry_app",
    "get_registry_app_by_repo",
    "get_server_platform",
    "git_unavailable_refusal",
    "importlib",
    "install_app",
    "install_from_registry",
    "install_receipt",
    "is_clone_host_trusted",
    "is_module_style_entry_point",
    "is_registry_source",
    "is_reparse_point",
    "is_reserved_app_name",
    "json",
    "known_registry_repos",
    "list_catalog_apps",
    "list_installed_apps",
    "list_registry",
    "loads_user_json",
    "logger",
    "logging",
    "minimal_env",
    "official_catalog",
    "open_pinned_descendant_dir",
    "os",
    "platform_compat",
    "posixpath",
    "preserved_data_awaits",
    "re",
    "refresh_registries",
    "registry_name_from_source",
    "registry_source_repository",
    "repository_bound_grant_denied",
    "requirements_in_tree",
    "resolve_installed_trust_repository",
    "runtime_provisions_requirements",
    "sandboxed_spawn_argv",
    "sandboxed_spawn_argv_async",
    "sanitize_links",
    "scrub_env",
    "sel",
    "set_app_provenance",
    "spawn_launches_entry_point_as_python",
    "sha256",
    "shipped_builtin_names",
    "shutil",
    "stat",
    "sys",
    "tempfile",
    "threading",
    "time",
    "timezone",
    "trusted_app_repository",
    "unicodedata",
    "update_app",
    "uuid",
    "verified_signer",
    "wrap_argv",
    "wrap_argv_async",
)

#: Where each owner reaches a construct the facade keeps, and the one name it reads
#: there. Nothing else in the pipeline refers to the facade.
FACADE_CALL_SITES: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("caches", "_read_external_registry_cache", "_admit_cached_index_entries"),
        ("indexes", "_fetch_and_cache_external_registry", "_admit_fetched_index_entries"),
        ("install_clone", "_clone_build_app_locked", "_run_app_build"),
    }
)

#: The constructs repository guards read in ``registry.py`` by path: the internal
#: Python spawn site list (``test_internal_python_isolation.py``) and the two index
#: name gates (``test_kebab_gates_reject_trailing_newline.py``).
PINNED_RESIDENTS: tuple[str, ...] = (
    "_run_app_build",
    "_admit_cached_index_entries",
    "_admit_fetched_index_entries",
)

_ABSENT = object()


def _shared_names() -> list[str]:
    """Every non-dunder name held by the facade and an owner, or by two owners."""
    seen: dict[str, int] = {}
    for module in (registry, *PARTS):
        for name in vars(module):
            if not name.startswith("__"):
                seen[name] = seen.get(name, 0) + 1
    return sorted(name for name, count in seen.items() if count > 1)


def _holders(name: str) -> list[ModuleType]:
    """The modules whose own namespace binds ``name``."""
    return [module for module in (registry, *PARTS) if name in vars(module)]


def _bindings(name: str, holders: list[ModuleType]) -> list[object]:
    """What each of *holders* binds ``name`` to, ``None`` where it binds nothing."""
    return [vars(module).get(name) for module in holders]


def _put_back(name: str, original: object, holders: list[ModuleType]) -> None:
    """Write *original* straight into every holder.

    The cleanup of a case that drives the facade's undo: it goes around that undo, so
    a regression in it fails the one case instead of every later test in the process.
    """
    for module in holders:
        setattr(module, name, original)


@contextmanager
def _patched(kind: str, name: str, value: object) -> Iterator[None]:
    """Patch ``registry.<name>`` to *value* the way *kind* spells it, for one block."""
    if kind == "monkeypatch.setattr":
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, name, value)
            yield
    else:
        with mock.patch.object(registry, name, new=value):
            yield


def _unwinds_like_a_flat_module(
    name: str, holders: list[ModuleType], steps: list[tuple[str, object]], label: str
) -> None:
    """Enter *steps* outermost first; every exit must restore what its enter replaced.

    That is what each spelling does on a module that binds the name itself, whatever
    the values: the same object written twice, or the original written back inside a
    patch.
    """
    if not steps:
        return
    (kind, value), rest = steps[0], steps[1:]
    before = _bindings(name, holders)
    with _patched(kind, name, value):
        assert _bindings(name, holders) == [value] * len(holders), label
        _unwinds_like_a_flat_module(name, holders, rest, label)
        assert _bindings(name, holders) == [value] * len(holders), label
    assert _bindings(name, holders) == before, label


def _source(module: ModuleType) -> str:
    return Path(module.__file__ or "").read_text(encoding="utf-8")


# The surface


class TestTheSurfaceSurvivesTheSplit(composition_contract_checks.TheFrozenInventoryIsNotEmpty):

    @pytest.mark.parametrize("name", FROZEN_NAMES)
    def test_every_name_the_module_bound_still_resolves_to_its_owners_object(
        self, name: str
    ) -> None:
        value = getattr(registry, name, _ABSENT)
        assert value is not _ABSENT, f"registry.{name} no longer resolves"
        for module in _holders(name):
            assert (
                vars(module)[name] is value
            ), f"registry.{name} answers a different object than {module.__name__} holds"

    def test_the_part_order_is_the_facades_and_covers_the_package(self) -> None:
        # The facade resolves a read from the first owner in this order that holds the
        # name, so an owner missing from it is one whose names the facade cannot reach.
        assert PARTS, "the facade declares no owners"
        assert len(set(registry._PART_MODULES)) == len(registry._PART_MODULES)
        on_disk = {path.stem for path in _PIPELINE_DIR.glob("*.py") if path.stem != "__init__"}
        assert on_disk == {part.__name__.rpartition(".")[2] for part in PARTS}

    def test_an_exported_name_is_read_from_its_owner_on_every_access(self) -> None:
        # Not bound in the facade, so a value written straight into the owner is what
        # the facade answers. (It is not what the owner's IMPORTERS see -- only a write
        # through the facade reaches them -- which is why tests patch the facade.)
        assert "_manifest_cache_dir" in registry._EXPORTS
        assert "_manifest_cache_dir" not in vars(registry)
        replacement = object()
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(caches, "_manifest_cache_dir", replacement)
            assert registry._manifest_cache_dir is replacement

    def test_no_module_rebinds_a_global(self) -> None:
        # A ``global`` rebind writes its module's namespace directly and never reaches
        # ``_Facade``, so a rebound name would freeze in every other holder. The
        # registry keeps no mutable module state, and this keeps it that way.
        rebound = []
        for module in (registry, *PARTS):
            for node in ast.walk(ast.parse(_source(module))):
                if isinstance(node, (ast.Global, ast.Nonlocal)):
                    rebound.append((module.__name__, node.names))
        assert rebound == []

    def test_a_missing_name_is_an_attribute_error(self) -> None:
        # ``hasattr``, ``getattr(..., default)`` and ``mock.patch`` all rely on it.
        assert not hasattr(registry, "_no_such_registry_name")
        with pytest.raises(AttributeError):
            registry.no_such_registry_name  # noqa: B018

    def test_dir_lists_the_exported_names(self) -> None:
        assert set(FROZEN_NAMES) <= set(dir(registry))

    def test_a_star_import_carries_exactly_the_public_names_of_the_family(
        self, tmp_path: Path
    ) -> None:
        # ``__all__`` is derived, and a star import consults it and never the module
        # ``__getattr__``. The machinery binds only private names, so nothing it needs
        # leaks into a star importer's namespace and nothing public goes missing. The
        # public names are read from the facade's and the owners' own namespaces, so a
        # new public name needs no edit here, and every public name of the inventory is
        # among them. The star import runs in a real module loaded from ``tmp_path``,
        # the one place a star import is legal.
        public = {
            name
            for module in (registry, *PARTS)
            for name in vars(module)
            if not name.startswith("_")
        }
        assert {name for name in FROZEN_NAMES if not name.startswith("_")} <= public
        assert set(registry.__all__) == public
        probe_path = tmp_path / "registry_star_probe.py"
        probe_path.write_text("from kiro_crew.apps.registry import *\n", encoding="utf-8")
        spec = importlib.util.spec_from_file_location("registry_star_probe", probe_path)
        assert spec and spec.loader
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        carried = {name for name in vars(probe) if not name.startswith("__")}
        assert carried == public
        for name in public:
            assert vars(probe)[name] is getattr(registry, name)

    def test_the_pinned_residents_stay_in_the_facade(self) -> None:
        # ``test_internal_python_isolation.py`` reads ``_run_app_build`` in
        # ``apps/registry.py`` by path, and ``test_kebab_gates_reject_trailing_newline.py``
        # counts the two ``KEBAB_RE.fullmatch(`` gates in the facade's source.
        for name in PINNED_RESIDENTS:
            assert name in vars(registry), f"{name} left registry.py"
            assert getattr(registry, name).__module__ == registry.__name__
            assert name not in registry._EXPORTS
            assert not any(name in vars(part) for part in PARTS)
        top_level = {
            node.name
            for node in ast.parse(_source(registry)).body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert set(PINNED_RESIDENTS) <= top_level

    def test_no_owner_carries_an_index_name_gate(self) -> None:
        # ``test_kebab_gates_reject_trailing_newline.py`` reads only the facade's
        # source, so a name gate written in an owner would escape its bare-``match``
        # check. Both gates stay in the facade, and every owner reaches them there.
        for part in PARTS:
            source = _source(part)
            assert "KEBAB_RE" not in source, f"{part.__name__} gates index names itself"


# One symbol per name, and writes that reach every binding of it

#: An exported name several owners import: defined in ``git_targets``.
_MULTI_HOLDER = "_strip_git_target_userinfo"


class TestOneNamespaceForWrites:
    @pytest.mark.parametrize("name", _shared_names())
    def test_every_module_holding_a_name_holds_the_same_object(self, name: str) -> None:
        values = {id(vars(module)[name]) for module in _holders(name)}
        assert (
            len(values) == 1
        ), f"{name} names different objects in {[m.__name__ for m in _holders(name)]}"

    @pytest.mark.parametrize("name", _shared_names())
    def test_a_write_through_the_facade_reaches_every_holder_and_is_undone(self, name: str) -> None:
        holders = [module for module in _holders(name) if module is not registry]
        original = getattr(registry, name)
        sentinel = object()
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, name, sentinel)
            assert getattr(registry, name) is sentinel
            for module in holders:
                assert vars(module)[name] is sentinel, f"{module.__name__}.{name} was missed"
        assert getattr(registry, name) is original
        for module in holders:
            assert vars(module)[name] is original, f"{module.__name__}.{name} not restored"

    def test_the_multi_holder_case_is_what_it_claims(self) -> None:
        holders = [module for module in _holders(_MULTI_HOLDER) if module is not registry]
        assert _MULTI_HOLDER in registry._EXPORTS and len(holders) > 3

    def test_mock_patch_of_an_exported_name_restores_every_holder(self) -> None:
        # ``mock.patch`` sees a name the facade does not bind as non-local, so its exit
        # deletes the name and writes the original back; both halves go through here.
        holders = [module for module in _holders(_MULTI_HOLDER) if module is not registry]
        original = getattr(registry, _MULTI_HOLDER)
        with mock.patch.object(registry, _MULTI_HOLDER) as fake:
            for module in holders:
                assert vars(module)[_MULTI_HOLDER] is fake
        for module in holders:
            assert vars(module)[_MULTI_HOLDER] is original

    def test_a_dotted_string_patch_restores_every_holder(self) -> None:
        # The spelling most of the suite uses: ``mock.patch("kiro_crew.apps.registry.X")``.
        holders = [module for module in _holders(_MULTI_HOLDER) if module is not registry]
        original = getattr(registry, _MULTI_HOLDER)
        with mock.patch(f"{registry.__name__}.{_MULTI_HOLDER}") as fake:
            for module in holders:
                assert vars(module)[_MULTI_HOLDER] is fake
        for module in holders:
            assert vars(module)[_MULTI_HOLDER] is original

    def test_every_nesting_of_the_patch_harnesses_unwinds_like_a_flat_module(self) -> None:
        # Four deep over ``mock.patch`` and ``monkeypatch.setattr``, with the original
        # and one fake as the values, so a patch writing back what an enclosing patch
        # replaced, or the same object twice, is covered. Each harness restores what it
        # read at its own enter, so no nesting depends on the facade pairing anything.
        holders = [module for module in _holders(_MULTI_HOLDER) if module is not registry]
        original = getattr(registry, _MULTI_HOLDER)
        fake = object()
        kinds = ("mock.patch", "monkeypatch.setattr")
        steps = [(kind, value) for kind in kinds for value in (original, fake)]
        try:
            for depth in range(1, 5):
                for sequence in itertools.product(steps, repeat=depth):
                    label = " > ".join(
                        f"{kind}({'original' if value is original else 'fake'})"
                        for kind, value in sequence
                    )
                    _unwinds_like_a_flat_module(_MULTI_HOLDER, holders, list(sequence), label)
        finally:
            _put_back(_MULTI_HOLDER, original, holders)

    def test_a_name_the_facade_also_binds_unwinds_through_every_holder(self) -> None:
        # ``create_subprocess_limited`` is bound here for ``_run_app_build`` AND imported
        # by the owners that spawn; ``mock.patch`` reads it as local and writes it back.
        name = "create_subprocess_limited"
        assert name in registry._ALSO_HELD and name in vars(registry)
        holders = _holders(name)
        assert len(holders) > 3
        original = getattr(registry, name)
        with mock.patch.object(registry, name, create=True) as fake:
            assert _bindings(name, holders) == [fake] * len(holders)
        assert _bindings(name, holders) == [original] * len(holders)

    def test_create_true_on_a_forwarded_name_deletes_it_from_every_holder(self) -> None:
        # The one patch spelling the facade cannot undo: ``mock.patch`` sees a forwarded
        # name as non-local, and under ``create=True`` its exit is the delete alone. The
        # guard in ``TestPatchSpellings`` keeps that spelling out of the suite, with this
        # case its one allowlisted site: it keeps the guard's premise true, and fails
        # the day the facade can undo it.
        holders = [module for module in _holders(_MULTI_HOLDER) if module is not registry]
        original = getattr(registry, _MULTI_HOLDER)
        try:
            with mock.patch.object(registry, _MULTI_HOLDER, create=True):
                pass
            assert _bindings(_MULTI_HOLDER, holders) == [None] * len(holders)
        finally:
            _put_back(_MULTI_HOLDER, original, holders)

    def test_shadowing_a_builtin_through_the_facade_reaches_every_part(self) -> None:
        # One namespace for writes includes the builtins a module can shadow.
        def fake_sorted(*args: Any, **kwargs: Any) -> list[Any]:
            return []

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, "sorted", fake_sorted, raising=False)
            for module in (registry, *PARTS):
                assert vars(module)["sorted"] is fake_sorted
        for module in (registry, *PARTS):
            assert "sorted" not in vars(module)

    def test_patching_the_facades_sys_does_not_redirect_its_own_resolution(self) -> None:
        # ``registry.sys`` is part of the surface (``_GIT_CLONE_LOCALE`` and the install
        # platform check read ``sys.platform``), and patching it must not change where
        # the facade finds its owners: the machinery reads ``sys`` through an alias.
        def fake_host(*args: Any, **kwargs: Any) -> str:
            return "patched.example"

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, "sys", mock.MagicMock(platform="win32"))
            assert registry._manifest_cache_dir is caches._manifest_cache_dir
            patched.setattr(registry, "_git_url_host", fake_host)
            assert sources._git_url_host is fake_host

    def test_a_delete_and_restore_through_the_facade_round_trips(self) -> None:
        # ``mock.patch`` undoes a name the facade does not bind by DELETING it and then
        # writing the original back, so both halves have to reach every holder.
        holders = [module for module in _holders(_MULTI_HOLDER) if module is not registry]
        original = getattr(registry, _MULTI_HOLDER)
        with pytest.MonkeyPatch.context() as patched:
            patched.delattr(registry, _MULTI_HOLDER)
            assert not hasattr(registry, _MULTI_HOLDER)
            for module in holders:
                assert _MULTI_HOLDER not in vars(module)
        for module in holders:
            assert vars(module)[_MULTI_HOLDER] is original

    def test_every_part_logs_through_the_facades_logger(self) -> None:
        # Log routing, filters and ``caplog.at_level(..., logger="kiro_crew.apps.registry")``
        # captures key on the facade's name.
        for part in PARTS:
            if "logger" in vars(part):
                assert part.logger is registry.logger
        assert registry.logger.name == registry.__name__ == "kiro_crew.apps.registry"


# A patch on the facade reaches the call site in whichever owner makes the call


class _SpawnRefused(OSError):
    """What the recording spawn stub raises, so no real process ever starts."""


def _record_spawns(patched: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Patch the sandbox and spawn seams on the facade; return the argv log."""
    spawned: list[tuple[str, ...]] = []

    async def fake_wrap(argv: list[str], **kwargs: Any) -> tuple[list[str], None]:
        return list(argv), None

    async def fake_sandboxed(argv: list[str], **kwargs: Any) -> tuple[list[str], dict, None]:
        return list(argv), dict(kwargs.get("env") or {}), None

    async def fake_spawn(*argv: str, **kwargs: Any) -> Any:
        spawned.append(tuple(argv))
        raise _SpawnRefused("spawn refused by the test")

    patched.setattr(registry, "wrap_argv_async", fake_wrap)
    patched.setattr(registry, "sandboxed_spawn_argv_async", fake_sandboxed)
    patched.setattr(registry, "cgroup_scope_argv", lambda argv: argv)
    patched.setattr(registry, "create_subprocess_limited", fake_spawn)
    patched.setattr(registry, "_sel_fn", None)
    return spawned


class TestAPatchOnTheFacadeReachesEveryCallSite:
    @pytest.mark.asyncio
    async def test_one_spawn_patch_reaches_the_facade_and_four_owners(self, tmp_path: Path) -> None:
        with pytest.MonkeyPatch.context() as patched:
            spawned = _record_spawns(patched)
            # The resolver fails closed when no git validates (on this sandbox the
            # host git is owned by another uid), so pin an absolute git the faked
            # spawns can record; the test only checks the argv shape, never runs it.
            patched.setattr(registry, "_trusted_git", lambda: "/usr/bin/git")
            # checkout: the origin read of an existing checkout.
            (tmp_path / "clone" / ".git").mkdir(parents=True)
            assert await registry._clone_origin_url(tmp_path / "clone") is None
            # catalog: a detectInstalled probe (its spawn failure reads as absent).
            probe = [{"name": "demo-app", "detectInstalled": "true"}]
            patched.setattr(registry, "app_execution_denied", lambda *a, **k: None)
            patched.setattr(registry, "_manifest_shell_platform_refusal", lambda: None)
            assert await registry._detect_installed_probe(probe, {}) == set()
            # indexes: an external index fetch (its spawn failure reads as None).
            assert (
                await registry._fetch_external_registry_index(
                    "https://github.com/acme/registry.git", "main"
                )
                is None
            )
            # manifests: the throwaway manifest clone of a trusted-host URL.
            patched.setattr(registry, "is_clone_host_trusted", lambda url: True)
            assert (
                await registry._fetch_app_manifest("https://github.com/acme/demo-app.git", "main")
                is None
            )
            # the facade's own build step.
            (tmp_path / "build").mkdir()
            (tmp_path / "build" / "package.json").write_text("{}", encoding="utf-8")
            patched.setattr(registry.shutil, "which", lambda name: "/opt/test/npm")
            with pytest.raises(_SpawnRefused):
                await registry._run_app_build(
                    tmp_path / "build",
                    "demo-app",
                    [],
                    manifest=AppManifest.from_dict({}),
                    self_managed=False,
                )

        # The hooks/fsmonitor neutralizer splices a variable number of leading
        # ``-c KEY=VALUE`` pairs after ``git``, so ``argv[:3]`` of a git spawn is now
        # all neutralizer tokens and never shows the subcommand. Read the subcommand
        # positionally (skip ``git`` and every ``-c KEY`` pair) instead, and pin the
        # two git call sites (indexes' index clone, manifests' throwaway clone) at
        # their subcommand slot AND its ``--depth 1``.
        def _git_subcommand_index(argv: tuple[str, ...]) -> int:
            i = 1
            while i < len(argv) and argv[i] == "-c":
                i += 2
            return i

        # Every registry git spawn runs the validated ABSOLUTE git, not a bare
        # ``git`` resolved on PATH, so a git spawn is recognised by its basename.
        def _is_git(argv: tuple[str, ...]) -> bool:
            return bool(argv) and os.path.basename(argv[0]).lower() in ("git", "git.exe")

        # The non-git spawns keep their fixed leading shape.
        non_git = [argv for argv in spawned if not _is_git(argv)]
        assert non_git == [
            ("/bin/sh", "-c", "true"),
            ("/opt/test/npm", "install"),
        ], non_git
        git_spawns = [argv for argv in spawned if _is_git(argv)]
        # ``git remote get-url`` (the checkout origin read), then the anonymous
        # ``git clone --no-checkout --depth 1`` at each of the two clone sites. There
        # is no pre-clone ``git config`` guard any more: the isolated git env (user
        # config out of scope, validated absolute git) carries the property instead.
        # The fake clone fails, so neither site reaches its local checkout spawn.
        assert len(git_spawns) == 3, git_spawns
        origin, *rest = git_spawns
        assert origin[_git_subcommand_index(origin) : _git_subcommand_index(origin) + 3] == (
            "remote",
            "get-url",
            "origin",
        ), origin
        clones = [a for a in rest if a[_git_subcommand_index(a)] == "clone"]
        assert len(clones) == 2, clones
        for clone in clones:
            sub = _git_subcommand_index(clone)
            assert clone[sub] == "clone", clone
            # The transfer is now ``clone --no-checkout --depth 1``: the network
            # step fetches objects only, and a LOCAL checkout (not reached here, the
            # fake clone fails) materialises the tree under the normal env.
            assert clone[sub + 1] == "--no-checkout", clone
            assert clone[sub + 2 : sub + 4] == ("--depth", "1"), clone
        # Every git spawn runs the one absolute binary ``_trusted_git`` resolved,
        # the value pinned on the facade above (the patch is lifted by now, so read
        # the pinned literal, not a fresh resolve that fails closed on this host).
        assert all(argv[0] == "/usr/bin/git" for argv in git_spawns), git_spawns
        # The order the call sites ran in is preserved: origin read, detect probe,
        # then each clone site's clone, then the build.
        assert [os.path.basename(argv[0]) if _is_git(argv) else argv[0] for argv in spawned] == [
            "git",
            "/bin/sh",
            "git",
            "git",
            "/opt/test/npm",
        ], [argv[0] for argv in spawned]

    def test_a_cache_reader_patch_reaches_the_catalog_lookups(self) -> None:
        # ``_effective_registries`` is defined in ``sources`` and
        # ``_read_external_registry_cache`` in ``caches``; both are called from
        # ``catalog`` through the bindings ``catalog`` imported.
        reg = SimpleNamespace(
            name="acme", repo="https://github.com/acme/registry.git", branch="main"
        )
        row = {"name": "demo-app", "repo": "https://github.com/acme/demo-app.git"}
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, "_load_registry_file", lambda: [])
            patched.setattr(registry, "_effective_registries", lambda: [reg])
            patched.setattr(registry, "_read_external_registry_cache", lambda *a, **k: [dict(row)])
            assert registry.known_registry_repos() == {row["repo"]}
            found = registry.get_registry_app_by_repo(row["repo"])
        assert found is not None and found["name"] == "demo-app"
        assert found["branch"] == "main"

    @pytest.mark.asyncio
    async def test_the_build_step_is_resolved_on_the_facade_when_it_runs(
        self, tmp_path: Path
    ) -> None:
        # ``install_clone._clone_build_app_locked`` calls the facade's ``_run_app_build``
        # through ``registry_pipeline._facade()``, so a patch of the facade's own
        # binding is what the install transaction runs.
        async def fake_clone(*args: Any, **kwargs: Any) -> None:
            return None

        async def fake_build(
            build_dir: Path, app_name: str, log_lines: list[str], **kwargs: Any
        ) -> dict:
            return {"ok": False, "name": app_name, "error": f"fake build in {build_dir.name}"}

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, "_app_sources_dir", lambda: tmp_path / "app-sources")
            slot = tmp_path / "app-sources" / "demo-app"
            slot.mkdir(parents=True)
            (slot / "app.json").write_text(json.dumps({"name": "demo-app"}), encoding="utf-8")
            patched.setattr(registry, "_git_clone_or_pull", fake_clone)
            patched.setattr(registry, "app_admission_denied", lambda *a, **k: None)
            patched.setattr(registry, "_run_app_build", fake_build)
            result = await registry._clone_build_app(
                "https://github.com/acme/demo-app.git", "demo-app", []
            )
        assert result == {"ok": False, "name": "demo-app", "error": "fake build in demo-app"}

    @pytest.mark.asyncio
    async def test_the_index_gates_are_resolved_on_the_facade_when_they_run(
        self, tmp_path: Path
    ) -> None:
        good = {"name": "good-app", "subdirectory": "apps/good-app"}
        bad = {"name": "../escape", "subdirectory": ""}
        seen: list[str] = []
        real_cached = registry._admit_cached_index_entries
        real_fetched = registry._admit_fetched_index_entries

        def spy_cached(data: list[Any]) -> list[dict[str, Any]]:
            seen.append("cached")
            return real_cached(data)

        def spy_fetched(entries: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
            seen.append(f"fetched:{name}")
            return real_fetched(entries, name)

        async def fake_index(repo: str, branch: str) -> list[dict[str, Any]]:
            return [dict(good), dict(bad)]

        reg = SimpleNamespace(
            name="acme", repo="https://github.com/acme/registry.git", branch="main"
        )
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, "_manifest_cache_dir", lambda: tmp_path)
            patched.setattr(registry, "_admit_cached_index_entries", spy_cached)
            patched.setattr(registry, "_admit_fetched_index_entries", spy_fetched)
            patched.setattr(registry, "_fetch_external_registry_index", fake_index)
            fetched = await registry._fetch_and_cache_external_registry(reg)
            cached = registry._read_external_registry_cache(
                registry._external_registry_cache_identity(reg)
            )
        assert [e["name"] for e in fetched or []] == ["good-app"]
        assert [e["name"] for e in cached or []] == ["good-app"]
        assert seen == ["fetched:acme", "cached"]


# Layering and placement


def _engine_imports(source: str) -> set[str]:
    """Every registry module an owner's source imports: a lower owner, or the facade.

    Walks the whole tree, so an import inside a function counts, and resolves a
    relative import against the pipeline package, so ``from .. import registry`` and
    ``from . import caches`` are seen for what they name.
    """
    engine = {registry.__name__, *(part.__name__ for part in PARTS)}
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = importlib.util.resolve_name("." * node.level + base, _PIPELINE_PACKAGE)
            for alias in node.names:
                for candidate in (f"{base}.{alias.name}", base):
                    if candidate in engine:
                        found.add(candidate)
                        break
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name in engine)
    return found


def _facade_reads(source: str) -> set[tuple[str, str]]:
    """``(enclosing function, attribute)`` for each ``_facade().<attr>`` in *source*."""
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    found: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_facade"):
            continue
        parent = parents.get(node)
        attribute = parent.attr if isinstance(parent, ast.Attribute) else "<bare>"
        scope = parents.get(node)
        while scope is not None and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = parents.get(scope)
        found.add((scope.name if scope is not None else "<module>", attribute))
    return found


class TestLayering(composition_contract_checks.TheFacadeHelperIsOnlyEverCalledInPlace):
    def test_the_import_reader_sees_every_spelling_of_an_engine_import(self) -> None:
        # A reader that saw only absolute module strings would pass an owner importing
        # the facade lazily or relatively, which is the violation it exists to catch.
        source = (
            "from . import caches\n"
            "from .git_targets import _git_url_host\n"
            "def f():\n"
            "    from ..registry import _run_app_build\n"
            "    from .. import registry\n"
            f"import {_PIPELINE_PACKAGE}.install\n"
        )
        assert _engine_imports(source) == {
            f"{_PIPELINE_PACKAGE}.caches",
            f"{_PIPELINE_PACKAGE}.git_targets",
            f"{_PIPELINE_PACKAGE}.install",
            registry.__name__,
        }

    def test_an_owner_imports_only_owners_below_it_and_never_the_facade(self) -> None:
        order = [part.__name__ for part in PARTS]
        for index, part in enumerate(PARTS):
            imported = _engine_imports(_source(part))
            assert registry.__name__ not in imported, f"{part.__name__} imports the facade"
            later = imported - set(order[:index])
            assert later == set(), f"{part.__name__} imports an owner at or above it: {later}"

    def test_exactly_the_pinned_call_sites_reach_the_facade(self) -> None:
        # Each reaches one pinned resident, from one function, at call time. Nothing
        # else names the facade, so no other owner depends on it at all.
        found = {
            (part.__name__.rpartition(".")[2], function, attribute)
            for part in PARTS
            for function, attribute in _facade_reads(_source(part))
        }
        assert found == FACADE_CALL_SITES
        assert {attribute for _module, _function, attribute in found} == set(PINNED_RESIDENTS)
        for part in PARTS:
            constants = {
                node.value
                for node in ast.walk(ast.parse(_source(part)))
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            }
            assert registry.__name__ not in constants, f"{part.__name__} spells the facade"

    def test_the_call_site_reader_can_fail(self) -> None:
        assert _facade_reads("def f():\n    return _facade()._run_app_build(1)\n") == {
            ("f", "_run_app_build")
        }
        assert _facade_reads("x = _facade()\n") == {("<module>", "<bare>")}
        assert _facade_reads("def f():\n    return facade()._run_app_build(1)\n") == set()

    def test_the_pipeline_helper_answers_the_facade(self) -> None:
        from kiro_crew.apps import registry_pipeline

        assert registry_pipeline._FACADE == registry.__name__
        assert registry_pipeline._facade() is registry

    def test_the_facade_resolves_owners_by_name_not_by_module_object(self) -> None:
        # A table of module objects is a second place a module is stored; an owner
        # purged and imported again would then be reached through the stale copy.
        for table in (registry._EXPORTS, registry._ALSO_HELD):
            for holders in table.values():
                assert all(isinstance(holder, str) for holder in holders)
        assert inspect.getsource(registry._part).count("importlib.import_module(") == 1
        assert importlib.import_module(registry._PART_MODULES[0]) is subprocess_env


# The facade's own code, as a type checker and a patched importlib see it


def _bare_loads(source: str) -> list[tuple[int, str]]:
    """``(line, name)`` for every bare-global read of a forwarded name in *source*.

    Any ``ast.Name`` in Load context whose id is a key of ``_EXPORTS``, at any depth,
    outside an ``import`` / ``from ... import`` node -- so the ``TYPE_CHECKING``
    imports are allowed and every other bare use is not.
    """

    class _Loads(ast.NodeVisitor):
        def __init__(self) -> None:
            self.found: list[tuple[int, str]] = []

        def visit_Import(self, node: ast.Import) -> None:
            return

        visit_ImportFrom = visit_Import  # type: ignore[assignment]

        def visit_Name(self, node: ast.Name) -> None:
            if isinstance(node.ctx, ast.Load) and node.id in registry._EXPORTS:
                self.found.append((node.lineno, node.id))

    loads = _Loads()
    loads.visit(ast.parse(source))
    return loads.found


def _type_checking_imports(source: str) -> dict[str, str]:
    """``name -> module`` for each ``from ... import`` under a module-level type guard."""
    found: dict[str, str] = {}
    for statement in ast.parse(source).body:
        if not isinstance(statement, ast.If):
            continue
        test = ast.unparse(statement.test)
        if test not in ("TYPE_CHECKING", "typing.TYPE_CHECKING", "_typing.TYPE_CHECKING"):
            continue
        for node in statement.body:
            if isinstance(node, ast.ImportFrom) and node.module:
                found.update(dict.fromkeys((a.asname or a.name for a in node.names), node.module))
    return found


class TestTheFacadesOwnCode:
    def test_the_facade_reads_no_forwarded_name_as_a_bare_global(self) -> None:
        # A function defined here resolves a bare global through this module's own
        # namespace, which ``__getattr__`` never sees: a forwarded name read that way
        # is a ``NameError`` on whatever path reaches it.
        assert _bare_loads(_source(registry)) == []

    def test_the_bare_read_check_can_fail(self) -> None:
        assert _bare_loads("def f():\n    return _manifest_cache_dir()\n") == [
            (2, "_manifest_cache_dir")
        ]
        assert (
            _bare_loads(
                "if TYPE_CHECKING:\n"
                "    from kiro_crew.apps.registry_pipeline.caches import _manifest_cache_dir\n"
                "def f():\n"
                "    return _part('x')._manifest_cache_dir()\n"
            )
            == []
        )

    def test_the_type_checker_sees_every_exported_name(self) -> None:
        # ``__getattr__`` is hidden from the checker, so the names it serves at run
        # time are declared to it under ``TYPE_CHECKING``; a name missing there would
        # type as an error at a correct call site, and an extra one would hide a stale
        # name.
        declared = _type_checking_imports(_source(registry))
        assert declared == {name: holders[0] for name, holders in registry._EXPORTS.items()}

    def test_the_type_checking_reader_can_fail(self) -> None:
        source = _source(registry)
        assert source.count("        _manifest_cache_dir,\n") == 1
        dropped = _type_checking_imports(source.replace("        _manifest_cache_dir,\n", ""))
        assert "_manifest_cache_dir" not in dropped
        assert _type_checking_imports(
            "from a import x\nif DEBUG:\n    from b import y\n"
            "if typing.TYPE_CHECKING:\n    from c import z as w\n"
        ) == {"w": "c"}

    def test_a_loaded_owner_is_read_written_and_restored_without_import_module(
        self,
    ) -> None:
        owner = sys.modules[registry._EXPORTS[_MULTI_HOLDER][0]]
        original = vars(owner)[_MULTI_HOLDER]
        sentinel = object()
        with mock.patch.object(
            importlib, "import_module", side_effect=AssertionError("resolution imported")
        ) as refused:
            assert getattr(registry, _MULTI_HOLDER) is original
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(registry, _MULTI_HOLDER, sentinel)
                assert vars(owner)[_MULTI_HOLDER] is sentinel
                assert getattr(registry, _MULTI_HOLDER) is sentinel
            assert vars(owner)[_MULTI_HOLDER] is original
            assert refused.call_count == 0
            # The refusal sits on the binding the miss path calls.
            with pytest.raises(AssertionError, match="resolution imported"):
                registry._part("kiro_crew._registry_absent_probe")
            assert refused.call_count == 1

    @pytest.mark.asyncio
    async def test_the_facade_call_sites_resolve_without_import_module(
        self, tmp_path: Path
    ) -> None:
        # The name gates and the build step are reached through
        # ``registry_pipeline._facade()``. A test that stubs ``importlib.import_module``
        # for its own reasons must not be able to answer them.
        from kiro_crew.apps import registry_pipeline

        async def fake_clone(*args: Any, **kwargs: Any) -> None:
            return None

        async def fake_build(
            build_dir: Path, app_name: str, log_lines: list[str], **kwargs: Any
        ) -> dict:
            return {"ok": False, "name": app_name, "error": "fake build"}

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(registry, "_manifest_cache_dir", lambda: tmp_path)
            registry._write_external_registry_cache(
                "acme", [{"name": "good-app"}, {"name": "../escape"}]
            )
            patched.setattr(registry, "_app_sources_dir", lambda: tmp_path / "app-sources")
            slot = tmp_path / "app-sources" / "demo-app"
            slot.mkdir(parents=True)
            (slot / "app.json").write_text(json.dumps({"name": "demo-app"}), encoding="utf-8")
            patched.setattr(registry, "_git_clone_or_pull", fake_clone)
            patched.setattr(registry, "app_admission_denied", lambda *a, **k: None)
            patched.setattr(registry, "_run_app_build", fake_build)
            with mock.patch.object(
                importlib, "import_module", side_effect=AssertionError("facade imported")
            ) as refused:
                assert registry_pipeline._facade() is registry
                cached = registry._read_external_registry_cache("acme")
                built = await registry._clone_build_app(
                    "https://github.com/acme/demo-app.git", "demo-app", []
                )
            assert refused.call_count == 0
        assert [row["name"] for row in cached or []] == ["good-app"]
        assert built["error"] == "fake build"


# A reload of the facade re-executes the whole registry

_RELOAD_PROBE = """
import importlib, json, sys
from kiro_crew.apps import registry
from kiro_crew.apps.registry_pipeline import git_targets, subprocess_env
before = git_targets._strip_git_target_userinfo
sys.platform = "darwin"
importlib.reload(registry)
modules = [registry, *(sys.modules[m] for m in registry._PART_MODULES)]
report = {
    "source": registry.__file__,
    "locale": subprocess_env._GIT_CLONE_LOCALE,
    "facade_locale": registry._GIT_CLONE_LOCALE,
    "rebuilt": git_targets._strip_git_target_userinfo is not before,
    "facade_follows": registry._strip_git_target_userinfo is git_targets._strip_git_target_userinfo,
    "split": sorted(
        name
        for name in set().union(*(vars(m) for m in modules))
        if not name.startswith("__")
        and len({id(vars(m)[name]) for m in modules if name in vars(m)}) > 1
    ),
}
print(json.dumps(report))
"""


def test_a_reload_of_the_facade_reloads_every_owner(tmp_path: Path) -> None:
    # The one-module registry re-evaluated every module-level value on
    # ``importlib.reload``; ``test_external_registry_clone_diagnostics.py`` reloads it to re-derive the
    # platform clone locale. Run in a child interpreter, so the reload's new objects
    # never reach this worker's other tests.
    import os
    import subprocess

    from kiro_crew.subprocess_utf8 import UTF8_TEXT

    # The child imports this checkout's package, as the parent does through pytest's
    # ``pythonpath``, not whichever ``kiro_crew`` its interpreter would otherwise find.
    source = _REPO_ROOT / "src"
    env = {
        **os.environ,
        "KIROCREW_HOME": str(tmp_path / "data"),
        "PYTHONPATH": os.pathsep.join([str(source), os.environ.get("PYTHONPATH", "")]),
    }
    completed = subprocess.run(
        [sys.executable, "-c", _RELOAD_PROBE],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=90,
        check=False,
        **UTF8_TEXT,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    assert Path(report.pop("source")).resolve() == Path(registry.__file__).resolve()
    assert report == {
        "locale": "en_US.UTF-8",
        "facade_locale": "en_US.UTF-8",
        "rebuilt": True,
        "facade_follows": True,
        "split": [],
    }
