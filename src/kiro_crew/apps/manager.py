"""App Manager — install, uninstall, enable, disable lifecycle for KiroCrew apps.

Apps are installed to ``~/.kiro/crew/apps/{name}/``.  Each installed app has an
``installed.json`` metadata file tracking version, timestamp, and enabled state.

The manager validates manifests, copies app files, and delegates resource
registration (agents, skills, crons) to bridge functions.
"""

from __future__ import annotations

import importlib as _importlib
import sys as _sys
from typing import TYPE_CHECKING

from kiro_crew import _facade_mirror

# This module is the facade of the app manager owners, and every name is reached
# through it as ``kiro_crew.apps.manager.<name>``: a read is served by the owner that binds
# the name, and a write -- ``monkeypatch.setattr``, ``mock.patch`` -- reaches every owner
# holding it (:mod:`kiro_crew._facade_mirror`). Owners never import this module, and each
# imports only the owners listed before it in ``_OWNERS``. New work goes to the owner of
# its responsibility:
#
#   ``manager_records`` -- An installed app's on-disk state: paths, installed.json, approved grants, update fencing.
#   ``manager_tree`` -- Validating a source directory and copying it into the tree an install leaves.
#   ``manager_install`` -- install_app and update_app, with the per-app lifecycle lock they share.
#   ``manager_activation`` -- enable_app, disable_app and the governance check every activation passes.
#   ``manager_builtins`` -- Built-in apps: registration, default-on backfill, orphans, migrated cleanup.
#   ``manager_external`` -- register_external_app: the record of a self-managed app.
#   ``manager_uninstall`` -- uninstall_app and the agent.apps_trusted grant it drops and restores.
#   ``manager_lookup`` -- list_apps, get_app, enablement reads, and which installed app owns an agent.
#   ``manager_adopt`` -- adopting a builtin-owned record onto its own repository, recovering one, and sweeping an update's leftovers.


#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.apps.manager_records",
    "kiro_crew.apps.manager_tree",
    "kiro_crew.apps.manager_install",
    "kiro_crew.apps.manager_activation",
    "kiro_crew.apps.manager_builtins",
    "kiro_crew.apps.manager_external",
    "kiro_crew.apps.manager_uninstall",
    "kiro_crew.apps.manager_lookup",
    "kiro_crew.apps.manager_adopt",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.apps.manager_activation import (  # noqa: F401
        _APPROVED_NOT_IN_EFFECT,
        _STILL_ON,
        _app_activation_denied,
        _enable_without_grant,
        _not_in_effect,
        _owner_enable_unrecorded,
        _session_approval_consent_unrecorded_on_disk,
        disable_app,
        enable_app,
        mark_session_approval_consent_pending,
        revoke_agent_tools,
        session_approval_consent_candidates,
    )
    from kiro_crew.apps.manager_adopt import (  # noqa: F401
        _LEFTOVER_STEM_RE,
        _SWAP_LEFTOVER_RE,
        _leftover_owner_dead,
        _recover_whole_tree_swap,
        _retired_trees,
        _sweep_dead_keep_marks,
        _sweep_dead_leftovers,
        _tree_stem,
        adopt_builtin_record,
        logger,
        readopt_record,
        recover_interrupted_adoption,
        swap_leftover_names,
        sweep_completed_swap_leftovers,
        sweep_interrupted_updates,
    )
    from kiro_crew.apps.manager_builtins import (  # noqa: F401
        _BUILTIN_APPS,
        _DEFAULT_ON_BACKFILL,
        _DEFAULT_ON_BUILTINS,
        _REQUIRED_BUILTIN_FIELDS,
        RETIRED_RECORD_SUFFIX,
        _adoption_pin_names,
        _app_declares_backend,
        _audit_default_on_backfill,
        _builtin_owns_install,
        _dirfd_ops_supported,
        _edition_builtin_apps,
        _edition_bundled_app_names,
        _effective_migrated_to,
        _is_adopted_record,
        _orphaned_builtins_cache,
        _rmtree_dirfd,
        _validate_builtin_app,
        _wheel_copy_released,
        backfill_default_on_builtins,
        builtin_approved_grants,
        builtin_owns_installed,
        cleanup_migrated_builtin,
        detect_orphaned_builtins,
        folded_switch_state,
        invalidate_orphan_cache,
        migrated_builtin_cleanup_applies,
        register_builtin_apps,
        resolve_mcp_backend_url,
        shipped_builtin_names,
    )
    from kiro_crew.apps.manager_external import (  # noqa: F401
        register_external_app,
    )
    from kiro_crew.apps.manager_install import (  # noqa: F401
        _LIFECYCLE_LOCKS,
        _REGISTRY_SOURCE_REPOSITORY,
        AdoptionProvenance,
        UpdateWaits,
        _effective_source_repository,
        app_lifecycle_lock,
        install_app,
        registry_source_repository,
        update_app,
    )
    from kiro_crew.apps.manager_lookup import (  # noqa: F401
        AgentOwner,
        _absence_is_genuine,
        _add_adoption_row,
        _add_shadowed_builtin_row,
        _adoption_rows_context,
        _app_agent_names,
        _app_agent_registration,
        _app_display_name,
        _app_registered_agent,
        _declared_agents,
        _declared_reader,
        _installed_records,
        _owner_json,
        _record_absent,
        _screened_spec_path,
        app_agent_backend_refusal,
        app_agent_launch_refusal,
        app_command_agent_refusal,
        app_enabled_state,
        get_app,
        installed_app_names,
        is_app_enabled,
        list_apps,
        missing_agent_reason,
        owning_app_for_agent,
        set_app_provenance,
        set_app_source,
        settle_app_grants,
    )
    from kiro_crew.apps.manager_records import (  # noqa: F401
        _ALWAYS_STORED_FAMILIES,
        _APPROVE_DECLARED_KEY,
        _APPROVE_DECLARED_TEXT,
        _AWAITING_MANIFEST_KEY,
        _AWAITING_MANIFEST_TEXT,
        _EXPLICIT_ONLY_FAMILIES,
        _GRANT_AND_SCOPE_WIDENING,
        _GRANT_WIDENING,
        _MISSING_RECORD_ERRNOS,
        _RECORD_READ_CAP,
        _RECORDED_NAMES_SETTLE_NS,
        _SCOPE_WIDENING,
        _STALE_SIGNATURE,
        _TOKEN_CUTOFF_STEP,
        _TOKEN_FLOOR_MAX_LEAD,
        _TREE_SWAP_LAST_CAP,
        _VALID_LIFECYCLE,
        _VALID_ORIGIN,
        _VALID_RESOURCES,
        APP_MANIFEST_FILENAME,
        APPROVED_GRANTS_FILENAME,
        INSTALLED_META_FILENAME,
        MEMBER_THREADS_CONSENT_KEY,
        SESSION_APPROVAL_PENDING_KEY,
        STAGED_GRANT_FAMILIES,
        UPDATE_STAGING_DIRNAME,
        UPDATE_TREE_PHASES,
        AppResult,
        InstalledApp,
        InstalledRecordShapeError,
        SessionControlWidening,
        _approved_grants,
        _approved_grants_after_manifest_change,
        _approved_grants_path,
        _approved_grants_row,
        _approved_grants_snapshot,
        _approved_grants_stored,
        _approved_grants_text,
        _card_approved_agent_tools,
        _config_keys_refresh_lock,
        _consented_grant_entries,
        _credential_free_source_metadata,
        _declared_grant_entries,
        _disabled_before_upgrade,
        _effective_approved_grants,
        _enabled_on_disk,
        _FolderSignature,
        _freeze_declared,
        _held_back_entries,
        _import_app_tree_grants,
        _import_app_tree_grants_locked,
        _is_sidecar_entry,
        _known_app_grants,
        _live_manifest,
        _manifest_reader,
        _next_token_cutoff,
        _now_iso,
        _parse_approved_grants,
        _pending_session_approval_after_manifest_change,
        _read_approved_grants,
        _read_enabled,
        _read_installed,
        _read_not_before,
        _read_record_bytes,
        _read_schema_version,
        _record_lock_path,
        _record_lock_state,
        _recorded_app_names,
        _recorded_names_cache,
        _RecordedNames,
        _restore_approved_grants,
        _scan_installed_app_config_keys,
        _session_approval_consent_unrecorded,
        _session_control_widening,
        _staged_app_grants,
        _SwapState,
        _tree_swap,
        _tree_swap_guard,
        _tree_swap_last,
        _tree_swap_mark,
        _tree_swap_paths,
        _tree_swap_seq,
        _tree_swap_spanned,
        _tree_swap_state,
        _tree_swap_trees,
        _tree_swaps_active,
        _turned_off,
        _update_in_progress,
        _update_marker_dir,
        _update_retired_tree_prefix,
        _update_tree_prefix,
        _UpdateMarker,
        _widening_entries,
        _write_approve_declared,
        _write_approved_grants,
        _write_awaiting_manifest,
        _write_installed,
        app_data_dir,
        app_dir,
        app_record_lock,
        app_token_cutoff,
        app_token_iat_floor,
        approved_manifest_permissions,
        apps_dir,
        get_app_manifest,
        held_back_app_grants,
        hold_app_record_lock,
        holds_app_record_locks,
        refresh_app_config_keys,
        staged_app_grants,
    )
    from kiro_crew.apps.manager_tree import (  # noqa: F401
        _COPY_IGNORE,
        _DEPS_STAGING_SWEEP_RE,
        InstalledTreeRefused,
        _check_min_version,
        _check_path_safety,
        _copy_app_tree,
        _is_generated_deps_artifact_name,
        _keep_mark,
        _list_pinned,
        _lstat_pinned,
        _min_version_refusal_code,
        _move_entry,
        _move_in_new_entries,
        _move_into,
        _move_out_old_entries,
        _names_pinned,
        _new_pinned_dir,
        _owned_data_dir,
        _pin,
        _pinned_app_dir,
        _put_back_data,
        _remove_any_shape,
        _remove_in,
        _remove_tree,
        _remove_unpinned_tree,
        _rename_pinned,
        _reserved_name_code,
        _restore_old_entries,
        _swapped_root_entries,
        _temp_data_name_obstruction,
        _update_trees,
        _validate_manifest,
        _validate_source_path,
        copy_app_tree_as_installed,
        copy_skips_name,
        ensure_update_staging_dir,
        gateway_data_dir_obstruction,
        git_checkout_obstruction,
        preserved_data_awaits,
    )
    from kiro_crew.apps.manager_uninstall import (  # noqa: F401
        _APP_DELETE_USES_DIR_FD,
        _UNINSTALL_RETRY_HINT,
        _app_entry_exists_at,
        _count_uninstall,
        _drop_trust_grant,
        _has_trust_grant,
        _holds_base_grant,
        _remove_posix_app_entry,
        _restore_trust_grant,
        _rmtree_app_dir,
        _same_directory_at_path,
        _trust_grant_local,
        _trust_grant_repository,
        _uninstall_labels,
        kept_data_refusal,
        trust_grant_removal_blocked,
        uninstall_app,
    )

if TYPE_CHECKING:  # names it serves from outside the family, from their homes
    import asyncio  # noqa: F401
    import contextlib  # noqa: F401
    import errno  # noqa: F401
    import functools  # noqa: F401
    import ipaddress  # noqa: F401
    import json  # noqa: F401
    import logging  # noqa: F401
    import math  # noqa: F401
    import os  # noqa: F401
    import re  # noqa: F401
    import shutil  # noqa: F401
    import stat  # noqa: F401
    import threading  # noqa: F401
    import time  # noqa: F401
    from collections import (  # noqa: F401
        OrderedDict,
    )
    from collections.abc import (  # noqa: F401
        Iterable,
    )
    from contextlib import (  # noqa: F401
        contextmanager,
    )
    from contextvars import (  # noqa: F401
        ContextVar,
    )
    from dataclasses import (  # noqa: F401
        asdict,
        dataclass,
        field,
        replace,
    )
    from pathlib import (  # noqa: F401
        Path,
    )
    from typing import (  # noqa: F401
        Any,
        Callable,
        Iterator,
        NamedTuple,
        Sequence,
    )
    from urllib.parse import (  # noqa: F401
        urlparse,
    )

    from kiro_crew import (  # noqa: F401
        member_records,
        pinned_fs,
        platform_compat,
    )
    from kiro_crew.apps import (  # noqa: F401
        agent_readonly_dirs,
        credential_masks,
        protected_app_state,
    )
    from kiro_crew.apps.admission import (  # noqa: F401
        app_admission_denied,
    )
    from kiro_crew.apps.builtin_fold import (  # noqa: F401
        carry_folded_switch,
    )
    from kiro_crew.apps.composer_action_grants import (  # noqa: F401
        composer_action_grant_row,
    )
    from kiro_crew.apps.desktop_capabilities import (  # noqa: F401
        desktop_capabilities_grant_row,
    )
    from kiro_crew.apps.discovery import (  # noqa: F401
        discover_builtin_apps,
    )
    from kiro_crew.apps.execution import (  # noqa: F401
        APP_NAME_RE,
        app_execution_denied,
        exempt_from_admission,
        repository_bound_grant_denied,
        shipped_builtin_app_root,
    )
    from kiro_crew.apps.host_exec_grants import (  # noqa: F401
        grant_host_exec,
        host_exec_granted,
        revoke_host_exec,
    )
    from kiro_crew.apps.link_open_grants import (  # noqa: F401
        link_open_grant_row,
    )
    from kiro_crew.apps.link_preview_grants import (  # noqa: F401
        link_preview_grant_row,
    )
    from kiro_crew.apps.manifest import (  # noqa: F401
        RESERVED_APP_NAME_CODE,
        AppManifest,
        Permissions,
        app_name_error,
        contain_command_agents,
        cron_permission_error,
        is_reserved_app_name,
    )
    from kiro_crew.apps.message_action_grants import (  # noqa: F401
        message_action_grant_row,
    )
    from kiro_crew.apps.owner_approved_families import (  # noqa: F401
        OWNER_APPROVED_FAMILIES as _OWNER_APPROVED_FAMILIES,
    )
    from kiro_crew.apps.point_grants import (  # noqa: F401
        explicit_only_grant_families,
        grant_source,
        point_grant_families,
    )
    from kiro_crew.apps.protected_app_state import (  # noqa: F401
        owner_disabled,
    )
    from kiro_crew.apps.selection_action_grants import (  # noqa: F401
        selection_action_grant_row,
    )
    from kiro_crew.apps.user_session_reach import (  # noqa: F401
        user_session_reach_grant_row,
    )
    from kiro_crew.apps.worker_auto_approve import (  # noqa: F401
        WORKER_AUTO_APPROVE_GRANT_FAMILIES,
    )
    from kiro_crew.apps.worker_auto_approve import (  # noqa: F401
        revoke_app as revoke_worker_auto_approve,
    )
    from kiro_crew.apps.worker_auto_approve import (  # noqa: F401
        worker_auto_approve_grant_row,
    )
    from kiro_crew.atomic_write import (  # noqa: F401
        atomic_write,
        fsync_dir,
        rename_with_retry,
        replace_with_retry,
    )
    from kiro_crew.config.loader import (  # noqa: F401
        ConfigReadError,
        config_dir,
        config_local_path,
        config_path,
        read_config_text,
        read_endorsed_config_text,
        update_config_locked,
    )
    from kiro_crew.edition_locks import (  # noqa: F401
        runtime_fabric_on,
    )
    from kiro_crew.jsonl_util import (  # noqa: F401
        open_regular_nofollow,
    )
    from kiro_crew.loop_lock import (  # noqa: F401
        LoopBoundLock,
    )
    from kiro_crew.owner_only_files import (  # noqa: F401
        OWNER_ONLY_FILE_MODE,
        ensure_directory,
        mkdirs_owner_only,
    )
    from kiro_crew.pinned_fs import (  # noqa: F401
        supports_pinned_walk,
    )
    from kiro_crew.platform import (  # noqa: F401
        current_context,
        safe_context_call,
    )
    from kiro_crew.platform_compat import (  # noqa: F401
        is_link_or_junction,
        pid_exists,
        pinned_directory,
        rmtree_force,
    )
    from kiro_crew.sel import (  # noqa: F401
        sel,
    )
