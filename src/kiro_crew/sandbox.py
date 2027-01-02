"""OS-level sandbox for agent child processes.

Hides sensitive credential paths from the kiro-cli subprocess tree using
platform-native isolation, per tier:

- ``standard`` (what the default ``"auto"`` resolves to) masks ``~/.gnupg``,
  ``~/.docker``, ``~/.azure``, ``~/.config/gcloud``, the crew vault, the
  governance cache and the desktop app's cookie jar -- and DELIBERATELY leaves ``~/.aws``, ``~/.ssh`` and
  ``~/.kube`` visible so the aws CLI, ``credential_process``, git-over-SSH and
  kubectl keep working inside the agent (see ``_STANDARD_DIRS``). The file
  tools still refuse those paths through ``is_sensitive_path``; a spawned
  shell's ``open()`` is not fenced at this tier.
- ``strict`` masks all of the above plus ``~/.aws``, ``~/.kube``,
  ``~/.config/gh`` and ``~/.ssh`` (exposing only ``~/.ssh/known_hosts``).
- ``cc`` is the Claude Code backend's tier: ``strict`` minus ``~/.ssh`` and
  ``~/.config/gh``, with a read-only copy of ``~/.aws/config`` exposed for
  Bedrock auth.

- **Linux**: fork → ``unshare(CLONE_NEWUSER)`` → parent writes identity
  UID/GID map → ``unshare(CLONE_NEWNS)`` → bind-mount empty dirs → exec.
  The child retains the real UID so all toolchains work normally.
- **macOS**: ``sandbox-exec`` with a Seatbelt profile that denies reads

The parent KiroCrew process is completely unaffected — isolation applies
only to the spawned child.  Falls back gracefully to no sandbox when the
OS mechanism is unavailable (logged as warning).

Config: ``"sandbox": "auto" | "strict" | "off"`` in ``~/.kiro/crew/config.json``.
``"auto"`` (default) uses the standard-tier namespace sandbox on Linux and
seatbelt on macOS; ``"strict"`` is the opt-in tier that also hides ``~/.aws``.
"""

from __future__ import annotations

import asyncio  # noqa: F401
import contextlib  # noqa: F401
import contextvars  # noqa: F401
import ctypes
import ctypes.util  # noqa: F401
import errno  # noqa: F401
import functools  # noqa: F401
import hashlib  # noqa: F401
import importlib
import json  # noqa: F401
import logging
import os  # noqa: F401
import re  # noqa: F401
import select  # noqa: F401
import shlex  # noqa: F401
import shutil  # noqa: F401
import socket  # noqa: F401
import stat  # noqa: F401
import subprocess  # noqa: F401
import sys
import sys as _sys
import tempfile  # noqa: F401
import threading  # noqa: F401
import time  # noqa: F401
import urllib.parse  # noqa: F401
from pathlib import Path  # noqa: F401
from types import ModuleType  # noqa: F401
from typing import TYPE_CHECKING, Literal, NamedTuple  # noqa: F401

import kiro_crew as _kiro_crew_pkg  # noqa: F401
from kiro_crew import (  # noqa: F401
    _facade_mirror,
    platform_compat,
    sandbox_launcher,
    sandbox_mount_sweep,
    sandbox_plan,
    sandbox_seatbelt,
    supervised_tree,
)
from kiro_crew.apps import agent_readonly_dirs, credential_masks  # noqa: F401
from kiro_crew.atomic_write import fsync_dir, refuse_linked_parent  # noqa: F401
from kiro_crew.config.paths import config_dir, kiro_agents_dir, mate_agents_dir  # noqa: F401
from kiro_crew.config.write_provenance import (  # noqa: F401
    launcher_record as _published_file_record,
)
from kiro_crew.constants import (  # noqa: F401
    KIROCREW_SANDBOX_TOOL_ENV,
    KIROCREW_SANDBOX_TOOL_VALUE,
    KIROCREW_SPAWNED_ENV,
    KIROCREW_SPAWNED_VALUE,
)
from kiro_crew.identity_stores import AUTH_SQLITE_DB, AUTH_SQLITE_SIDECAR_SUFFIXES  # noqa: F401
from kiro_crew.pinned_fs import fd_real_path  # noqa: F401
from kiro_crew.platform import current_context  # noqa: F401
from kiro_crew.security.paths_lists import _DESKTOP_COOKIE_DIRS  # noqa: F401
from kiro_crew.terminal_safe import safe_terminal_line  # noqa: F401

try:
    import resource as _resource_mod
except ImportError:  # non-POSIX (Windows)
    _resource_mod = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence  # noqa: F401
    from concurrent.futures import ThreadPoolExecutor  # noqa: F401
    from typing import Any  # noqa: F401

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Compatibility facade. What a spawn masks is decided once by
# ``kiro_crew.sandbox_plan``; the Linux namespace launcher and the macOS Seatbelt
# profile are rendered from that plan by ``kiro_crew.sandbox_launcher`` and
# ``kiro_crew.sandbox_seatbelt``, and the reclaim of the launcher's stale bind-mount
# sources lives in ``kiro_crew.sandbox_mount_sweep``. The rest of what this module
# defined is carved into the owner modules in ``_CARVED_OWNERS``. Every moved name stays
# readable as ``kiro_crew.sandbox.<name>``: a name this module binds is read here, and
# every other one (``_EXPORTS_BY_OWNER``) is FORWARDED -- the mirror's module class reads
# it from its owner, resolved from :data:`sys.modules` on each use. A write or delete through this module reaches every module that holds the
# name: a name moved to the renderers or the mount sweep lands on that owner alone, as
# it did before the carve, and any other name lands on this module (when it binds the
# name) and on every carved owner that binds the same object (``kiro_crew._facade_mirror``),
# so a patch of ``kiro_crew.sandbox.<name>`` reaches every reader it reached when this
# was one module, however the test spells it. A forwarded name is absent from this
# module's namespace on purpose -- a binding here would shadow the owner for every later
# read. The path rules that moved to ``sandbox_plan`` are not forwarded: the few this
# module still binds under their old names are compatibility aliases of the plan's
# functions, and patching an alias reaches nothing the planner reads -- patch
# ``sandbox_plan.<rule>``, or build a ``PlanHost``.
#
# The imports at the top stay bound even where this module's own code does not read
# them (``# noqa: F401``): they are its surface, which callers read and tests patch.
#
# No owner imports this module: the renderers read only the plan they are handed, and
# the carved owners import each other lowest layer first.
# ``test/test_sandbox_refactor_facade.py`` pins the forwarding, the mirror and that
# direction.
# --------------------------------------------------------------------------- #
#: The modules carved out of this one, lowest layer first: the first one that binds a
#: name answers a forwarded read of it. They are imported here, before the mirror
#: indexes them, so no reader can find one half-built.
_CARVED_OWNERS: tuple[str, ...] = (
    "kiro_crew.sandbox_leaves",
    "kiro_crew.sandbox_tiers",
    "kiro_crew.sandbox_precreate",
    "kiro_crew.sandbox_seals",
    "kiro_crew.sandbox_use_checks",
    "kiro_crew.sandbox_aliases",
    "kiro_crew.sandbox_staging",
    "kiro_crew.sandbox_workspace",
    "kiro_crew.sandbox_run_dir",
    "kiro_crew.sandbox_session_services",
    "kiro_crew.sandbox_argv",
    "kiro_crew.sandbox_artifact_sweep",
    "kiro_crew.sandbox_delegation",
    "kiro_crew.sandbox_probe",
    "kiro_crew.sandbox_unavailable",
    "kiro_crew.sandbox_wrap",
    "kiro_crew.sandbox_cgroup",
    "kiro_crew.sandbox_slice",
    "kiro_crew.sandbox_slice_reclaim",
    "kiro_crew.sandbox_rlimit",
    "kiro_crew.sandbox_spawn",
)


def _import_carved_owners() -> None:
    for dotted in _CARVED_OWNERS:
        importlib.import_module(dotted)


_import_carved_owners()

#: The names moved to the renderers and the mount sweep, by owner. They owned these
#: names before the carve, so each name is read from, written to and deleted on its one
#: owner, and a write through this module never reaches another module.
_FORWARDS_BY_OWNER: dict[str, tuple[str, ...]] = {
    "kiro_crew.sandbox_seatbelt": ("_SEATBELT_PROFILE",),
    "kiro_crew.sandbox_mount_sweep": (
        "_MOUNT_SOURCE_PREFIX",
        "_MOUNT_SOURCE_MAX_AGE_SECONDS",
        "_PIN_SCAN_MAX_PASSES",
        "_MOUNT_TABLE_CACHE_MAX_ENTRIES",
        "_MOUNT_TABLE_CACHE_MAX_BYTES",
        "_PinScanCoverage",
        "_task_uid",
        "_OVERFLOW_UID_SYSCTL",
        "_overflow_uid",
        "_parse_pid_segment",
        "_mount_source_candidate_roots",
        "_mount_pinned_source_names",
        "_SWEEP_TIME_BUDGET_SECONDS",
        "_SWEEP_BUDGET_CHECK_EVERY",
        "_cleanup_stale_sandbox_mount_sources",
        "_LEGACY_MOUNT_SOURCE_RE",
        "_LEGACY_PILE_THRESHOLD",
        "_LEGACY_RESIDUE_MARKER",
        "_launcher_tmpfs_roots",
        "_bound_source_basenames",
        "_cleanup_legacy_mount_source_residue",
        "_cleanup_retired_acp_snapshot_dir",
    ),
}


def _index_forwards() -> dict[str, str]:
    """Invert the renderers' and the sweep's table into forwarded name -> owner."""
    return {name: owner for owner, names in _FORWARDS_BY_OWNER.items() for name in names}


_is_policy_cache_dir = sandbox_plan.is_policy_cache_dir


_hidden_path_contains_visible_path = sandbox_plan.hidden_path_contains_visible_path


_path_within = sandbox_plan.path_within


_agent_scrub_prefixes = sandbox_plan.scrub_prefixes


#: Forwarded name -> the dotted NAME of its owner, never the module object: the owner
#: is read from :data:`sys.modules` on each use, so a module purged and imported again
#: is seen at once instead of this table forwarding to the old copy. The carved names
#: come from the mirror's index, the renderers' and the sweep's from their table.
_EXPORTS: dict[str, str] = {}
_MIRROR = _facade_mirror.install(
    _sys.modules[__name__], _CARVED_OWNERS, excluded=(), forwards=_index_forwards()
)
_EXPORTS.update(_MIRROR.served)


def _index_by_owner() -> dict[str, tuple[str, ...]]:
    """Group the forwarded names by their owner."""
    grouped: dict[str, list[str]] = {}
    for name, owner in _EXPORTS.items():
        grouped.setdefault(owner, []).append(name)
    return {owner: tuple(sorted(names)) for owner, names in grouped.items()}


#: Owner module -> every name this module forwards to it.
_EXPORTS_BY_OWNER: dict[str, tuple[str, ...]] = _index_by_owner()


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


# Installed last, so the forwarding is live for every caller but never runs while this
# module is still binding its own names.
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

# ``from kiro_crew.sandbox import *`` binds only the names this list holds: nothing can
# enumerate what ``__getattr__`` would serve, so a forwarded name reaches a star
# importer only by being listed here. The list is DERIVED from what this module binds
# plus the forwarding table, so it is not a third list of names to keep in step. The
# bindings only the forwarding needs stay out of it, so a star import binds what it
# bound before the owners existed.
_NOT_EXPORTED = frozenset(
    {
        "ModuleType",
        "importlib",
        "sandbox_launcher",
        "sandbox_mount_sweep",
        "sandbox_plan",
        "sandbox_seatbelt",
        "supervised_tree",
    }
)
__all__ = sorted(
    name
    for name in set(globals()) | set(_EXPORTS)
    if not name.startswith("_") and name not in _NOT_EXPORTED
)

if TYPE_CHECKING:  # the forwarded names, visible to type checkers and IDEs
    from kiro_crew.sandbox_aliases import (  # noqa: F401
        _ALIAS_SCAN_DEADLINE_SECS,
        _ALIAS_SCAN_SLOTS,
        _ALIAS_WALK_MAX_ENTRIES,
        _CREW_ALIAS_CHAIN_DEGRADE_LEAVES,
        _CREW_ALIAS_TOLERATED_LEAVES,
        _CREW_HARDLINK_REFUSED_LEAVES,
        AliasCheckUnavailable,
        _alias_scan,
        _AliasMask,
        _app_data_dir_settled,
        _app_declared_leaves,
        _app_declared_readonly_leaves,
        _bounded_alias_scan,
        _children_hold,
        _establish_app_readonly_dirs,
        _first_linked_component_below,
        _hardlink_refused_leaves,
        _hidden_leaves,
        _inode_aliases_under,
        _InodeAliases,
        _masked_crew_home_roots,
        _masked_leaf_alias_search_hint,
        _masked_leaf_multilink_detail,
        _masked_leaf_pathonly_alias_detail,
        _matching_entries,
        _may_have_another_name,
        _name_check_targets,
        _referent_identity,
        _refuse_aliased_masked_leaves,
        _refuse_multilinked_credential_leaves,
        _same_entry,
        _spelling_memo,
        _spellings_on_disk,
        _SpellingsUnknown,
        _tree_holds,
        _with_resolved,
        credential_alias_refused,
        masked_credential_leaf_aliases,
    )
    from kiro_crew.sandbox_argv import (  # noqa: F401
        _ENV_BINARY_CANDIDATES,
        _LAUNCHER_INTERPRETER_FLAGS,
        _build_launcher_script,
        _build_seatbelt_profile,
        _carveout_candidates,
        _carveout_probes,
        _launcher_script_of,
        _live_plan_host,
        _log_refusals,
        _operator_layer_probes,
        _pinned_env_bin,
        _plan_cwd,
        _resolve_agent_executable,
        _sandbox_env_scrub_keys,
        _sandbox_env_unset_args,
        _spawn_plan,
        _ssh_supports_accept_new,
        _unset_env_argv,
        namespace_argv,
        sandbox_exec_argv,
    )
    from kiro_crew.sandbox_artifact_sweep import cleanup_stale_sandbox_profiles  # noqa: F401
    from kiro_crew.sandbox_cgroup import (  # noqa: F401
        _CGROUP_DEFAULT_BACKGROUND_CPU_WEIGHT,
        _CGROUP_DEFAULT_CPU_WEIGHT,
        _CGROUP_DEFAULT_MAX_PROCESSES,
        _CGROUP_DEFAULT_SCOPE_MEMORY_HIGH_PCT,
        _CGROUP_FALLBACK_MAX_MEMORY_MB,
        _CGROUP_HOST_ROOM_MB,
        _CGROUP_LINGER_REMEDY,
        _CGROUP_MEMORY_FRACTION,
        _CGROUP_SCOPE_EPOCH,
        _CGROUP_SCOPE_PROBE,
        _CGROUP_SCOPE_PROBE_AT,
        _CGROUP_SCOPE_PROBE_LOCK,
        _CGROUP_SCOPE_PROBE_SESSION,
        _CGROUP_SCOPE_PROBE_TTL_SECONDS,
        _CGROUP_WARNED,
        _CPU_DELEGATED,
        _USER_MANAGER_CGROUP_BASE,
        _agents_slice_name,
        _background_cpu_weight,
        _cgroup_limits_from_config,
        _cgroup_scope_epoch,
        _cgroup_scope_session_fingerprint,
        _cgroup_unavailable_effect,
        _compute_cgroup_scope_probe,
        _cpu_controller_delegated,
        _default_max_memory_mb,
        _instance_slice_token,
        _log_cgroup_scope_transition,
        _probe_cgroup_scope,
        _read_resource_limits,
        _scope_memory_high_mb,
        _stat_identity,
        _user_bus_reachable,
        _user_bus_socket_paths,
        _user_slice_controllers_path,
        _warn_cgroup_unavailable,
        _with_host_room,
        expire_cgroup_scope_probe,
    )
    from kiro_crew.sandbox_delegation import (  # noqa: F401
        _CONNECT_HELPER_WORKSPACE,
        _KIRO_INTERNAL_SANDBOX_KEY,
        _KIRO_INTERNAL_SETTINGS_PATH,
        _LAUNCHER_BLANKS,
        _PROC_SELF_STATUS,
        _SANDBOX_OFF_REMEDY,
        SANDBOX_LAYER_CREW,
        SANDBOX_LAYER_HARNESS,
        _command_log_label,
        _delegate_to_kiro_internal_sandbox,
        _first_json_value,
        _inherited_seccomp_mode,
        _kiro_delegation_warned,
        _kiro_settings_concat_warned,
        _sandbox_value_is_on,
        _spawns_kiro_cli,
        _unique_keys_object,
        connect_helper_spawn,
        delegated_workspace_exposes_sealed_target,
        kiro_internal_sandbox_enabled,
        kiro_internal_sandbox_switch,
        sandbox_init_remediation,
        wrapped_by_crew_sandbox,
    )
    from kiro_crew.sandbox_leaves import (  # noqa: F401
        _AUTH_STORE_STAGING_LEAF,
        _CREW_CHILD_READABLE_LEAVES,
        _CREW_CHILD_WITHHELD_LEAVES,
        _CREW_HIDDEN_DIRS,
        _CREW_HIDDEN_LEAVES,
        _CREW_HOME_DEFAULT,
        _CREW_HOME_PREFIXES,
        _CREW_READONLY_LEAVES,
        _CREW_READONLY_TARGETS,
        _CREW_SANDBOX_VISIBLE_LEAVES,
        _CREW_SEALED_MASK_LEAVES,
        _CREW_UNREADABLE_MASK_LEAVES,
        _LIVE_TARGET_LEAF,
        _LIVE_TARGET_STAGING_LEAF,
        _MD_NOTEBOOK_RETIRED_STATE_LEAVES,
        _MD_NOTEBOOK_STAGING_LEAF,
        _MD_NOTEBOOK_STATE_FILES,
        _MD_NOTEBOOK_STATE_LEAVES,
        _POLICY_CACHE_LEAF,
        _RELOCATED_CREW_HIDDEN_LEAVES,
        _SECRET_REQUEST_POLICY_LEAF,
        _UPDATE_STAGING_LEAF,
        _VOICE_RUNTIME_LEAF,
        MD_NOTEBOOK_APP_NAME,
        _crew_home_entries,
        crew_host_runtime_leaves,
    )
    from kiro_crew.sandbox_mount_sweep import (  # noqa: F401
        _LEGACY_MOUNT_SOURCE_RE,
        _LEGACY_PILE_THRESHOLD,
        _LEGACY_RESIDUE_MARKER,
        _MOUNT_SOURCE_MAX_AGE_SECONDS,
        _MOUNT_SOURCE_PREFIX,
        _MOUNT_TABLE_CACHE_MAX_BYTES,
        _MOUNT_TABLE_CACHE_MAX_ENTRIES,
        _OVERFLOW_UID_SYSCTL,
        _PIN_SCAN_MAX_PASSES,
        _SWEEP_BUDGET_CHECK_EVERY,
        _SWEEP_TIME_BUDGET_SECONDS,
        _bound_source_basenames,
        _cleanup_legacy_mount_source_residue,
        _cleanup_retired_acp_snapshot_dir,
        _cleanup_stale_sandbox_mount_sources,
        _launcher_tmpfs_roots,
        _mount_pinned_source_names,
        _mount_source_candidate_roots,
        _overflow_uid,
        _parse_pid_segment,
        _PinScanCoverage,
        _task_uid,
    )
    from kiro_crew.sandbox_precreate import (  # noqa: F401
        _CEILING_TEMP_PREFIX,
        _CREW_MASKED_PLACEHOLDER_LEAVES,
        _CREW_NOFOLLOW_READONLY_DIR_LEAVES,
        _CREW_NOFOLLOW_READONLY_FILE_LEAVES,
        _CREW_PRECREATE_HIDDEN_DIR_LEAVES,
        _CREW_PRECREATE_READONLY_DIR_LEAVES,
        _CREW_PRECREATE_READONLY_FILE_LEAVES,
        _DELEGATED_OVERLAP_LEAF_REASONS,
        _EMPTY_CEILING_DOCUMENT,
        _LIVE_TARGET_PRECREATE_CONTENT,
        _MD_NOTEBOOK_PRECREATE_CONTENT,
        _ceiling_document,
        _created_documents,
        _make_nested_ceiling_parent,
        _move_into_place,
    )
    from kiro_crew.sandbox_probe import (  # noqa: F401
        _CLONE_NEWNS,
        _CLONE_NEWUSER,
        _LINUX_REMEDY_GUIDANCE,
        _MAX_USER_NAMESPACES_PATH,
        _PROBE_CHILD_FD_SWEEP_CAP,
        _PROBE_CHILD_GONE_ERRNOS,
        _PROBE_HANDSHAKE_TIMEOUT_SECS,
        _PROBE_MS_PRIVATE,
        _PROBE_MS_REC,
        _PROBE_MULTITHREADED_REASON,
        _PROBE_SHIM_CODE,
        _PROBE_SPAWN_TIMEOUT_SECONDS,
        _PROBE_STEP_MOUNT_PRIVATE,
        _PROBE_STEP_MULTITHREADED,
        _PROBE_STEP_NEWNS,
        _PROBE_STEP_NEWUSER,
        _PROBE_TRANSIENT_RETRY_DELAY_SECS,
        _SANDBOX_BACKEND_PROBE_TIMEOUT_SECS,
        _TRANSIENT_PROBE_ERRNOS,
        _WARM_JOIN_TIMEOUT_SECS,
        _WSL_DISTRO_NAME_RE,
        _WSL_NAME_HINT,
        CONTAINER_APPARMOR_GUIDE_URL,
        REMEDY_APPARMOR_USERNS,
        REMEDY_CONTAINER_APPARMOR_USERNS,
        REMEDY_MAX_USER_NAMESPACES,
        REMEDY_MOUNT_DENIED,
        REMEDY_NO_USER_NS,
        REMEDY_USERNS_CAP_ZERO,
        REMEDY_USERNS_DENIED,
        REMEDY_WSL_NO_USER_NS,
        _close_fd_ranges,
        _close_probe_fds,
        _fd_sweep_ranges,
        _inside_kirocrew_sandbox,
        _inside_macos_sandbox,
        _last_sandbox_exec_failure,
        _linux_remedy_guidance,
        _macos_sandbox_state,
        _probe_bind_libc,
        _probe_child_death,
        _probe_child_make_private,
        _probe_child_sequence,
        _probe_child_thread_count,
        _probe_child_unshare,
        _probe_failure,
        _probe_harness_failure,
        _probe_parent_sequence,
        _probe_read_step,
        _probe_reap,
        _probe_reason_is_multithreaded_collapse,
        _probe_sandbox_exec,
        _probe_spawn_unavailable_logged,
        _probe_spawned_death,
        _probe_unshare_once,
        _probe_unshare_via_fork,
        _probe_unshare_via_spawn,
        _probe_write_identity_maps,
        _read_max_user_namespaces,
        _remedy_for_step,
        _sandbox_exec_failed,
        enclosing_sandbox_tier,
        is_docker_container,
        is_wsl,
        sandbox_exec_failure_reason,
        wsl_distro_name,
    )
    from kiro_crew.sandbox_rlimit import (  # noqa: F401
        _BUILD_NOFILE_CEILING,
        _BUILD_RESOURCE_PREEXEC,
        _EXTRACTOR_MAX_AS_BYTES,
        _EXTRACTOR_MAX_CPU_SECS,
        _EXTRACTOR_MAX_NOFILE,
        _EXTRACTOR_PREEXEC,
        _FORK_FREE_SPAWN,
        _FORK_ONLY_SPAWN_KWARGS,
        _INTERPRETER_ENOENT_DELAYS,
        _PROFILE_NICE,
        _PROFILE_OOM_BIAS,
        _RESOURCE_PREEXEC,
        _RESOURCE_SUPERVISOR_ARGV,
        _SESSION_HOST_PREEXEC,
        _SHIM_ARGV_CACHE,
        _SHIM_ARGV_SEPARATOR,
        _SHIM_CHDIR_FD_FLAG,
        _SHIM_CHDIR_FLAG,
        _SHIM_CLOSE_FDS_FLAG,
        _SHIM_CTTY_FD_FLAG,
        _SHIM_GROUP_ANCHOR_FD_FLAG,
        _SHIM_NICE_FLAG,
        _SHIM_SETSID_FLAG,
        _SHIM_START_FD_FLAG,
        _SHIM_UNAVAILABLE_LOGGED,
        _SHIM_UNSEALED_MARKER_FLAG,
        _SPAWN_SHIM_CODE,
        _SPAWN_SHIM_SOURCE,
        _UNBOUNDED_SESSION_HOST_NICE,
        _UNSET,
        RLIMIT_PROFILE_BUILD,
        RLIMIT_PROFILE_EXTRACTOR,
        RLIMIT_PROFILE_NONE,
        RLIMIT_PROFILE_SESSION_HOST,
        RLIMIT_PROFILE_TOOL,
        RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
        RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST,
        _fail_as_a_removed_interpreter,
        _fork_free_spawn_plan,
        _is_transient_interpreter_enoent,
        _needs_path_search,
        _pass_fds_including,
        _pinned_spawn_path,
        _preexec_for_profile,
        _prepare_limited_spawn,
        _resolve_spawn_target,
        _retry_interpreter_enoent,
        _rlimit_spec,
        _shim_prefix_entering_fd,
        build_resource_limit_preexec,
        create_subprocess_limited,
        extractor_resource_limit_preexec,
        fork_free_spawns,
        popen_limited,
        resource_limit_preexec,
        resource_limit_supervisor_argv,
        run_limited,
        session_host_preexec,
        spawn_shim_argv,
    )
    from kiro_crew.sandbox_run_dir import (  # noqa: F401
        _DSH_GATE_ARTIFACT_PREFIX,
        _DSH_GATE_ARTIFACT_SUFFIXES,
        _DSH_PATCH_ARTIFACT_PREFIX,
        _LAUNCHER_MAX_AGE_SECONDS,
        _LAUNCHER_SCRIPT_SUFFIX,
        _LEGACY_LAUNCHER_DIR,
        _PI_GATE_ARTIFACT_PREFIX,
        _PI_GATE_ARTIFACT_SUFFIXES,
        _PI_GATE_DIR_ARTIFACTS,
        _RUN_DIR_ARTIFACTS,
        _SANDBOX_ARTIFACT_PREFIX,
        _SEATBELT_PROFILE_SUFFIX,
        _WINDOWS_MASK_PLAN_SUFFIX,
        _ensure_run_dir,
        namespace_launcher_script_dir,
    )
    from kiro_crew.sandbox_seals import (  # noqa: F401
        _CREW_NO_ALIAS_LEAVES,
        _EMPTY_KIRO_MCP_REGISTRY,
        _LINK_WARNED,
        _LINK_WARNED_MAX,
        _MAX_REGISTRY_LINK_HOPS,
        SandboxCeilingUnsealable,
        _broken_hook_link_seals,
        _configured_kiro_hooks_dirs,
        _default_kiro_hooks_dirs,
        _is_link_or_junction,
        _linked_kiro_hook_files,
        _materialize_configured_kiro_hooks_dir,
        _materialize_kiro_hooks_dirs,
        _materialize_kiro_mcp_registry,
        _materialize_mate_ledger,
        _materialize_sealable_ceilings,
        _materialize_sealable_parent_dirs,
        _mint_gateway_id_before_seal,
        _note_established,
        _publish_empty_ceiling,
        _refuse_if_aliased_protected_leaf,
        _refuse_if_dangling_symlink,
        _refuse_if_symlink_leaf,
        _refuse_linked_models_leaf,
        _registry_chain_end,
        _require_real_dir_nofollow,
        _require_real_file_nofollow,
        _resolved_kiro_hooks_targets,
        _resolved_kiro_internal_settings_targets,
        _resolved_kiro_mcp_registry_targets,
        _sealable_absent_ceilings,
        _symlink_target_display,
        _warn_aliased_strict_leaves,
        _warn_if_alias_backed,
        _warn_link_once,
        _warn_unsealed_ceiling,
        _warn_unsealed_ceiling_parent_missing,
        require_real_model_path,
    )
    from kiro_crew.sandbox_seatbelt import _SEATBELT_PROFILE  # noqa: F401
    from kiro_crew.sandbox_session_services import (  # noqa: F401
        _BUS_ADDRESS_ENV_KEYS,
        _SESSION_SERVICE_DIR_LEAVES,
        _SESSION_SERVICES_KEPT,
        _precreate_service_dir,
        _runtime_dir_is_durable,
        _session_service_endpoints,
        session_services_kept,
    )
    from kiro_crew.sandbox_slice import (  # noqa: F401
        _CGROUP_DEFAULT_MAX_TOTAL_TASKS,
        _CGROUP_FALLBACK_MAX_TOTAL_MEMORY_MB,
        _CGROUP_TOTAL_MEMORY_FRACTION,
        _CLIENT_SCOPE_UNIT_PREFIX,
        _SCOPE_OOM_POLICY_LOCK,
        _SCOPE_OOM_POLICY_OK,
        _SCOPE_OOM_POLICY_PROBED_AT,
        _SCOPE_OOM_POLICY_RETRY_SECS,
        _SCOPE_UNIT_PREFIX,
        _SCOPE_UNIT_TOKEN_SAFE,
        _SLICE_FALLBACK_MEMORY_HIGH_MB,
        _SLICE_LIMITS_APPLIED,
        _SLICE_LIMITS_EPOCH,
        _SLICE_MEMHIGH_APPLIED,
        _SLICE_MEMHIGH_CLIMB_WARNED,
        _SLICE_MEMHIGH_DISABLED,
        _SLICE_MEMHIGH_EPOCH,
        _SLICE_MEMHIGH_EVENTS_SEEN,
        _SLICE_MEMHIGH_MUTEX,
        _SLICE_MEMHIGH_RESTORED,
        _SLICE_MEMORY_HIGH_FRACTION,
        _SLICE_OOM_SEEN,
        _SLICE_THROTTLE_EDGE_AT,
        _SLICE_THROTTLE_EDGE_HOLD_SECS,
        _SLICE_THROTTLE_PROBE_SEEN,
        _WINDOWS_INERT_LIMITS_WARNED,
        _WINDOWS_INERT_RESOURCE_LIMIT_KEYS,
        _agents_slice_cgroup_dir,
        _agents_slice_expected_cgroup_dir,
        _check_slice_memory_pressure,
        _default_max_total_memory_mb,
        _default_max_total_tasks,
        _default_slice_memory_high_mb,
        _desired_slice_memory_high,
        _ensure_agent_slice_memory_high,
        _fill_unset_parent_limits,
        _forget_stale_slice_memory_high,
        _read_cgroup_counters,
        _reapply_slice_limits_for_new_session,
        _reconcile_slice_memory_high_off_thread,
        _scope_oom_policy_props,
        _slice_limits_dir,
        _slice_limits_from_config,
        _slice_limits_unit,
        _slice_memory_events_high,
        _slice_memory_high_is_stale,
        _slice_own_high_events,
        _warn_windows_inert_resource_limits_once,
        agents_slice_throttling,
        apply_windows_resource_ceiling,
        background_scope_argv,
        cgroup_scope_argv,
        check_agents_slice_pressure,
        ensure_agents_slice_limits,
        name_scope_unit,
        probe_scope_oom_policy,
        read_cgroup_int,
        scope_parent_slice_name,
        scope_slice_of,
        scope_unit_name,
    )
    from kiro_crew.sandbox_slice_reclaim import (  # noqa: F401
        _PROC_MEMINFO,
        _SLICE_RECLAIM_CHUNK_BYTES,
        _SLICE_RECLAIM_DEFAULT_TRIGGER_PCT,
        _SLICE_RECLAIM_DISARMED,
        _SLICE_RECLAIM_EPISODE_BUDGET_SECS,
        _SLICE_RECLAIM_FILE_SHARE_MIN,
        _SLICE_RECLAIM_LAST_AT,
        _SLICE_RECLAIM_LOCK,
        _SLICE_RECLAIM_MAX_TRIGGER_PCT,
        _SLICE_RECLAIM_MIN_BYTES,
        _SLICE_RECLAIM_MIN_INTERVAL_SECS,
        _SLICE_RECLAIM_MIN_TRIGGER_PCT,
        _SLICE_RECLAIM_SKIP_LOGGED,
        _SLICE_RECLAIM_TARGET_FRACTION,
        _SLICE_RECLAIM_TARGET_GAP_PCT,
        _disarm_slice_reclaim,
        _host_swap_total_kb,
        _log_slice_reclaim_skip_once,
        _plan_slice_reclaim,
        _run_slice_reclaim_episode,
        _slice_reclaim_cannot_swap,
        _slice_reclaim_trigger_pct,
        _slice_reclaimable_file,
        _write_memory_reclaim,
        reclaim_agents_slice_page_cache,
    )
    from kiro_crew.sandbox_spawn import (  # noqa: F401
        _AWS_KEY_ENV_NAMES,
        _CGROUP_SCOPE_BUS_ENV_KEYS,
        _NAMESPACE_LAUNCHERS,
        _NAMESPACE_LAUNCHERS_LOCK,
        _SPAWN_SCRUB_ENV_PREFIXES,
        _aws_key_drop_lock,
        _aws_key_drop_logged,
        _log_dropped_aws_keys,
        _namespace_launcher_child_is_confined,
        agent_env_scrub_prefixes,
        applied_sandbox_state,
        cgroup_scope_bus_env,
        corroborate_launcher_refusal,
        credential_mask_applies,
        remember_namespace_launcher,
        sandboxed_spawn_argv,
        sandboxed_spawn_argv_async,
        scrub_agent_denied_env,
        scrub_agent_subprocess_env,
        scrub_env,
        shielded_prepare_off_loop,
        spawn_delegates_masking,
        unconfined_live_agent_pid,
        without_python_env,
        wrap_argv_async,
    )
    from kiro_crew.sandbox_staging import (  # noqa: F401
        _AUTH_STORE_LEGACY_TEMP_PREFIX,
        _AUTH_STORE_PUBLISHED_KEY_LEAF,
        _LEGACY_AUTH_SWEEP_CLEAN,
        _MD_NOTEBOOK_STATE_COMPONENTS,
        LiveTargetUnfitness,
        _create_absent_mask_target,
        _live_target_irregular_detail,
        _live_target_multilink_detail,
        _live_target_symlink_detail,
        _materialize_declared_mask_dirs,
        _materialize_env_mask_target,
        _materialize_live_target_mask_target,
        _materialize_maskable_dirs,
        _materialize_md_notebook_mask_targets,
        _materialize_pod_host_secret_mask_targets,
        _materialize_refresh_chains_mask_target,
        _materialize_signing_key_mask_target,
        _md_notebook_degraded_mask_dirs,
        _member_records_move,
        _migrate_md_notebook_legacy_state,
        _open_dir_anchored,
        _reconcile_auth_store_staging_links,
        _refuse_if_live_target_symlink,
        _refuse_unless_sole_regular_link,
        _sweep_legacy_auth_store_temps,
        _sweep_legacy_md_notebook_temps,
        _sweep_one_md_notebook_state_dir,
        live_target_pointer_unfitness,
    )
    from kiro_crew.sandbox_tiers import (  # noqa: F401
        _AGENT_DENIED_ENV_KEYS,
        _APP_BACKEND_OWNED_LEAVES,
        _CC_DIRS,
        _CC_EXPOSE_FILES,
        _CC_FILES,
        _CGROUP_AGENTS_SLICE,
        _CODER_AGENT_ENV_PREFIX,
        _IN_SANDBOX_LEVEL_VAR,
        _IN_SANDBOX_MARKER,
        _PACKAGED_INSTALL_DIR_NAMES,
        _POD_HOST_CREW_SECRET_LEAVES,
        _POD_OS_HOME_GRANT_STORE_LEAVES,
        _POD_OS_HOME_MASKED_SUBLEAVES,
        _POLICY_CACHE_META_LEAF,
        _PYTHON_ENV_PREFIXES,
        _READONLY_LAYER_CACHE,
        _READONLY_LAYER_WARNED,
        _SANDBOX_MODE_ALIASES,
        _SANDBOX_MODE_FALLBACK,
        _SENSITIVE_ENV_PREFIXES,
        _STANDARD_DIRS,
        _STRICT_DIRS,
        _TIER_ORDINALS,
        _UNLINK_EXEMPT_DIRS,
        _bundled_kas_targets_cached,
        _bundled_kiro_cli_targets_cached,
        _bundled_root_spellings,
        _caller_mask_contains,
        _clamp_sandbox_mode,
        _clamp_sandbox_mode_to_floor,
        _crew_home_alias_roots,
        _floor_mandates_sandbox,
        _gateway_package_dir,
        _governance_sandbox_floor,
        _install_root_targets_cached,
        _install_root_targets_with,
        _liftable_declared_dir,
        _liftable_declared_file,
        _mode_to_level,
        _pod_host_crew_secret_targets,
        _pod_os_home_targets,
        _policy_cache_meta_names_its_source,
        _readonly_layer_from,
        _relocated_crew_targets,
        _relocated_policy_cache_dirs,
        _resolved_install_root_targets,
        _resolved_kiro_agents_targets,
        _resolved_mate_ledger_targets,
        _resolves_to,
        _sandbox_policy,
        app_backend_secret_mask_targets,
        app_backend_visible_targets,
        app_declared_mask_targets,
        app_declared_readonly_targets,
        carveout_chain_has_planted_link,
        carveout_shadowed_by_foreign_mask,
        configured_readonly_layer,
        configured_sandbox_mode,
        crew_home_visible_spellings,
        effective_sandbox_mode,
        enterprise_policy_cache_view,
        has_coder_agent_env,
        install_root_targets_for,
        scrub_prefixes_for,
        warn_readonly_layer_unenforced,
    )
    from kiro_crew.sandbox_unavailable import (  # noqa: F401
        _CHANGED_OCCUPANT_HEAD,
        _CHANGED_OCCUPANT_TAIL,
        _LAUNCHER_REFUSAL_RE,
        _SSH_VISIBLE_TIERS,
        _TRUSTED_LAUNCHER_TIMEOUT_SECS,
        CONFIG_MISSING,
        CONFIG_UNREADABLE,
        CRON_SCRIPT_CHILD_ENV,
        LAUNCHER_EXEC_FAILURE_RE,
        LAUNCHER_EXIT_PREFIXES,
        UNSANDBOXED_BY_OPERATOR,
        UNSANDBOXED_BY_PLATFORM,
        SandboxUnavailableError,
        UnauditedSpawnRefused,
        _allow_no_isolation,
        _allow_unsandboxed_exec,
        _apparmor_userns_restricted,
        _bundled_cli_invocation,
        _classify_unavailable,
        _config_not_read,
        _config_unread_cause,
        _first_party_no_backend_passthrough,
        _forward_for_effective_tier,
        _forward_ssh_auth_sock,
        _forwards_without_consent,
        _no_backend_guidance,
        _platform_allows_unsandboxed,
        _ssh_dir_masked,
        _tier_lists_ssh,
        _unsandboxed_exec_key_declared,
        _unsandboxed_grant_source,
        _warn_first_party_unconfined_once,
        _warn_mode_off_unconfined,
        agent_confinement_evidence,
        agent_confinement_is_kirocrew_own,
        launch_refused_pipe,
        launcher_exit_line,
        launcher_refusal,
        published_config_files,
        refuse_unaudited_on_dead_fs,
        refused_by_config_save,
        ssh_auth_sock_consent_notice,
        unsandboxed_exec_permitted_by,
    )
    from kiro_crew.sandbox_use_checks import (  # noqa: F401
        _delete_file_command,
        require_unaliased_cloud_config,
        require_unaliased_launch_state,
        require_unaliased_model_file,
    )
    from kiro_crew.sandbox_workspace import (  # noqa: F401
        _MAX_LINK_HOPS,
        _VOICE_GUARD_REMEDY,
        CANONICAL_TEMP_KEYS,
        DECLARED_TEMP_REFUSAL_REASONS,
        BoundWorkspaceMismatch,
        DeclaredTempRefusal,
        _bound_agent_workspace_matches,
        _caller_can_rename,
        _close_bound_agent_workspace,
        _directory_ancestor_identities,
        _ensure_voice_runtime_directory,
        _identity_within_sealed_parent,
        _lexical_runtime_overlap,
        _literal_ancestor_guards,
        _open_directory_descriptor,
        _path_identity,
        _renameable_ancestor_guards,
        _repr_declared_temp_log_value,
        _resolution_entries,
        _restore_missing_voice_runtime_roots,
        _voice_runtime_ancestor_guards,
        _voice_runtime_guard_message,
        _voice_runtime_parent_paths,
        _voice_runtime_paths_cache,
        _voice_runtime_paths_lock,
        _voice_runtime_sandbox_paths,
        _VoiceGuardRelationship,
        assert_voice_runtime_outside_agent_workspace,
        bind_voice_safe_agent_workspace,
        bind_voice_safe_agent_workspace_async,
        bound_agent_workspace_target,
        classify_declared_temp_env,
        classify_declared_temp_path,
        declared_temp_refusal_reasons,
        format_declared_temp_refusals,
        prime_voice_runtime_sandbox_paths,
        release_bound_agent_workspace,
        resolve_bound_session_workspace,
        voice_runtime_workspace_conflict,
    )
    from kiro_crew.sandbox_wrap import (  # noqa: F401
        _INHERITED_USERNS_FAILURE_ENV,
        _UNSEALED_HELD,
        UnsealedLaunch,
        _backend,
        _background_warm,
        _holds_inherited_unshare_failure,
        _inherited_unshare_failure,
        _kick_background_warm,
        _last_unshare_failure,
        _note_unsealed_spawn,
        _probe_unshare,
        _read_inherited_userns_failure,
        _record_probe_failure,
        _record_unsealed_spawn,
        _seal_began,
        _seal_record,
        _set_inherited_userns_failure,
        _unsealed_spawn,
        _warm_thread,
        _warn_no_isolation,
        detect_backend,
        held_unsealed_note,
        held_wrap,
        prewarm_backend,
        remedy_guidance,
        remedy_recovery,
        reset_backend,
        sealed_since,
        unavailable_kind,
        unavailable_reason,
        unavailable_remedy,
        userns_available,
        warm_backend,
        wrap_argv,
    )
