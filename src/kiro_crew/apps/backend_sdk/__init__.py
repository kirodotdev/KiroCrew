"""The public backend SDK: the host controls an app's own Python may call.

An app backend that needs a host control with no ``ctx`` seam (a sensitive-path
check, the file path gate, a no-follow read of a whole file or its first bytes or a
no-follow copy of it into a private file, outbound,
log-line and local-path redaction, a
credential or exfiltration-URL check on text it holds, an audit row, a sandboxed child
and the environment, hidden paths and git hook overrides it runs with, a process or
file-lock helper, a Windows sharing-violation retry, an owner-only lockdown or create,
a lock-file open, a long-lived sandboxed child it can read and stop, the trusted
location of a host tool, the provenance check of an executable it found, where to look
for a provider CLI and the session-bus pin its environment takes, the argv for
a Python child, the
public-address check for a URL it fetches, a verified download of a pinned file, a
media-type sniff, a descriptor-pinned path walk, copy, open and no-replace rename, a
fenced-code scan, the sandbox tier, a publish verdict, the exceptions its context
raises (its Slack seam's included), the dashboard's UI language, the model picker's id
shape, an atomic write through a pinned parent, the liveness of a process a record names, the stdio loop of its own MCP
server, the app's own sealed record, the venv checks and edition answer a pull-and-build
asks, the build checks ``pod up`` makes on a checkout it names, the write-side
sensitive-path gate, the ``aws`` CLI's location, the classes its
AWS CLI and artifact library seams raise, a thread pool of its own whose ``submit``
never waits on a thread start, the mode that runs a sandboxed child at the
install's own tier, where the running package is with the argv of a locked
frontend build, a resource-limited start of a prepared sandboxed child with a
stop of its whole tree, git in a repository it does not trust, at the strict tier
only, whether a nested repository names a driver its git call would run, and the gateway's
write-only tier with the harness permission files a mask of it leaves out, and the check of
an MCP tool call's arguments against the schema its own server lists) otherwise looks
up a private ``kiro_crew`` name by string. Those
names move between releases, so each lookup is a gap that keeps a wheel copy alive.
This package is the stable spelling of the most-used of them.

**Reachable from both backend kinds.** An in-process app (``backend.hooks``) and a
spawned one (``backend.entryPoint`` on the gateway's interpreter, the default once
its dependencies are provisioned) import it the same way. A spawned backend on its
own venv interpreter does not see ``kiro_crew`` at all and treats the package as
absent, exactly as it treats an older gateway.

**Same control, by reference.** Every name delegates to the private function the
gateway itself enforces, looked up at call time, so a check tightened in a later
release reaches the app with the wheel. Nothing here is a copy, and no name adds
reach: a spawn is wrapped in the same OS sandbox and can only keep or tighten its
tier, a read or a pinned copy refuses exactly what the private one refuses, the URL
check only refuses (it opens no connection), the content checks only answer about
text the caller already holds, the log-line pass only masks text the caller already
holds, a tool lookup or the executable check only stops a
``PATH``-planted binary, a provider CLI's search list only lists and its bus pin only sets
one variable on an environment the caller builds,
a verified download writes only into the app's own data directory, a retry or a
no-replace rename only repeats or refuses a call the app could make itself, an
owner-only or lock-file helper only decides how a file the app could create anyway is
born, a tier, policy or settings read only answers, an MCP server serves only the
app's own handlers, the sealed record read answers only for the app the gateway named, a
venv check only answers about the venv the caller names, an exception class only names
what a context seam already raises, a thread pool runs only the caller's own callables
in the caller's own process, an install argv only builds a list the caller's own sandboxed
spawn runs, a limited spawn starts only a plan the chokepoint issued, under a ceiling
never above the caller's own, and stops only a child it started, the strict git runner
runs only at the strict tier and refuses where it cannot, the nested-repo probe only
reads config with sandboxed git and only refuses, the two git names for a git the caller
runs itself run only read-only git in the caller's own process, which that process could
run anyway, and only turn hooks off or refuse, a write-tier read only lists what the
write gate already refuses, the MCP argument check only refuses, the checkout build
checks only answer about the checkout the caller names, and an audit row is attributed to
the app the gateway named.

**Level-gated.** ``SDK_LEVEL`` is the App Kit seam level of this build
(``ctx.sdk_level`` for an in-process app); the package exists from level 7. A name
added after the package carries its own level in ``_EXPORT_LEVELS``, and a keyword
added to a name after the name in ``_KEYWORD_LEVELS``, but for ``git`` (level 70) on the
git hook names, ``refresh`` (level 72) on ``node_bin_dirs``, and ``tree`` (level 75) and
``grace`` (level 101) on ``kill_and_reap``: the adoption pin tool counts a whole word, and
every tree that runs git names the first and nearly every app tree the others, so an app
that passes one checks ``SDK_LEVEL`` itself. An app reads the package
through a feature-detected import, and a later name with ``getattr(sdk, name, None)``,
and keeps its own refusal on an older gateway.

Importing the package is cheap: each name is bound on first access, so a spawned
backend that wants one helper does not load the gateway's whole security stack.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL

if TYPE_CHECKING:
    from kiro_crew.apps.backend_sdk.audit import audit_log  # noqa: F401
    from kiro_crew.apps.backend_sdk.aws_errors import AWSError  # noqa: F401
    from kiro_crew.apps.backend_sdk.checkout_build import (  # noqa: F401
        checkout_has_dist,
        checkout_has_venv,
    )
    from kiro_crew.apps.backend_sdk.children import (  # noqa: F401
        SandboxedChild,
        SandboxedChildRefused,
        start_sandboxed_child,
    )
    from kiro_crew.apps.backend_sdk.config_view import (  # noqa: F401
        is_model_picker_id,
        normalize_ui_language_tag,
        ui_language,
    )
    from kiro_crew.apps.backend_sdk.content import (  # noqa: F401
        CREDENTIAL_PLACEHOLDER,
        contains_credential_finding,
        contains_exfiltration_url,
        iter_credential_matches,
        sanitize_json_values,
    )
    from kiro_crew.apps.backend_sdk.download import (  # noqa: F401
        VerifiedDownloadError,
        verified_download,
    )
    from kiro_crew.apps.backend_sdk.errors import (  # noqa: F401
        AppSlackRefused,
        AppSlackUnavailable,
        AppSlackUnrecorded,
        CronStoreUnreadable,
        JobError,
        SpawnError,
        UnknownJobKind,
    )
    from kiro_crew.apps.backend_sdk.files import (  # noqa: F401
        FileTooLargeError,
        atomic_write,
        canonical_file_path,
        copy_file_nofollow,
        ensure_owner_only_dir,
        mkdirs_owner_only,
        owner_only_opener_for,
        pinned_parent_replace_supported,
        prepare_owner_only_sqlite,
        read_bytes_nofollow,
        read_bytes_with_retry,
        read_json_or,
        read_prefix_nofollow,
        rename_with_retry,
        replace_with_retry,
        restrict_to_owner,
    )
    from kiro_crew.apps.backend_sdk.git_checkout import checkout_filter_reason  # noqa: F401
    from kiro_crew.apps.backend_sdk.git_hooks import (  # noqa: F401
        GitHookScanError,
        git_hook_disable_args,
        git_hook_disable_args_async,
    )
    from kiro_crew.apps.backend_sdk.git_isolated import run_git_isolated  # noqa: F401
    from kiro_crew.apps.backend_sdk.git_nested import nested_repo_driver_reason  # noqa: F401
    from kiro_crew.apps.backend_sdk.git_packs import reap_stale_tmp_packs  # noqa: F401
    from kiro_crew.apps.backend_sdk.git_scope import (  # noqa: F401
        worktree_probe_failure_is_empty_scope,
    )
    from kiro_crew.apps.backend_sdk.git_unsandboxed import (  # noqa: F401
        git_hook_disable_args_unsandboxed,
        nested_repo_driver_reason_unsandboxed,
    )
    from kiro_crew.apps.backend_sdk.host_data_errors import (  # noqa: F401
        ArtifactNotFoundError,
        ArtifactValidationError,
    )
    from kiro_crew.apps.backend_sdk.host_install import (  # noqa: F401
        frontend_build_argv,
        running_package_dir,
    )
    from kiro_crew.apps.backend_sdk.host_policy import (  # noqa: F401
        gitlab_ambient_token_allowed,
        gitlab_hosts,
        publish_denied_reason,
    )
    from kiro_crew.apps.backend_sdk.limited_spawn import spawn_limited  # noqa: F401
    from kiro_crew.apps.backend_sdk.liveness import (  # noqa: F401
        current_process_identity,
        pid_identity_alive,
    )
    from kiro_crew.apps.backend_sdk.markdown import iter_fence_spans  # noqa: F401
    from kiro_crew.apps.backend_sdk.mcp_arguments import check_mcp_tool_arguments  # noqa: F401
    from kiro_crew.apps.backend_sdk.mcp_server import serve_mcp_tools  # noqa: F401
    from kiro_crew.apps.backend_sdk.media import RASTER_SNIFF_BYTES, sniff_raster_mime  # noqa: F401
    from kiro_crew.apps.backend_sdk.paths import (  # noqa: F401
        DENIED_ROOT_PARTS,
        WINDOWS_DEVICE_STEMS,
        contains_sensitive_path,
        is_sensitive_path,
        is_sensitive_write_path,
    )
    from kiro_crew.apps.backend_sdk.pinned import (  # noqa: F401
        PinnedPathRefusal,
        copy_file_pinned,
        fd_real_path,
        is_reparse_point,
        pin_parent,
        supports_pinned_walk,
    )
    from kiro_crew.apps.backend_sdk.pinned_leaf import (  # noqa: F401
        RENAME_NOREPLACE_AVAILABLE,
        open_file_no_reparse,
        rename_noreplace,
    )
    from kiro_crew.apps.backend_sdk.pools import blocking_pool  # noqa: F401
    from kiro_crew.apps.backend_sdk.process import (  # noqa: F401
        IS_LINUX,
        IS_MACOS,
        IS_POSIX,
        IS_WINDOWS,
        address_covers_loopback,
        awake_now,
        file_lock,
        first_linked_ancestor,
        is_link_or_junction,
        kill_and_reap,
        open_create_or_existing,
        open_lock_file,
        rmtree_force,
        stat_owned_by_current_user,
    )
    from kiro_crew.apps.backend_sdk.python_spawn import spawn_python  # noqa: F401
    from kiro_crew.apps.backend_sdk.redaction import (  # noqa: F401
        ScrubResult,
        redact_local_paths,
        redact_log_line,
        scrub_outbound,
    )
    from kiro_crew.apps.backend_sdk.sealed_record import (  # noqa: F401
        SealedRecordUnreadable,
        read_sealed_record,
    )
    from kiro_crew.apps.backend_sdk.spawn import (  # noqa: F401
        INSTALL_SANDBOX_MODE,
        OutputLimitExceeded,
        SandboxUnavailableError,
        configured_sandbox_mode,
        effective_sandbox_mode,
        minimal_env,
        run_sandboxed,
        run_sandboxed_async,
        sandboxed_argv,
        sandboxed_argv_async,
        stricter_sandbox_mode,
    )
    from kiro_crew.apps.backend_sdk.tools import (  # noqa: F401
        agent_template_host_values,
        apply_session_bus_address,
        aws_executable,
        find_node_tool,
        isolated_python_argv,
        node_bin_dirs,
        nvm_version_bin_dirs,
        provider_executable_candidates,
        trusted_git_bin,
        trusted_system_bin,
        uv_executable,
        vetted_executable,
    )
    from kiro_crew.apps.backend_sdk.urls import (  # noqa: F401
        UrlRejectedError,
        address_is_not_public,
        vet_public_url,
    )
    from kiro_crew.apps.backend_sdk.venv_sync import (  # noqa: F401
        dep_sync_module_path,
        edition_configured,
        installed_package_origin,
        locked_console_scripts,
        venv_not_mapped_to,
    )
    from kiro_crew.apps.backend_sdk.write_tier import (  # noqa: F401
        harness_permission_leaves,
        write_tier_home_paths,
    )

#: The App Kit seam level this gateway provides; the package exists from level 7.
SDK_LEVEL: int = APP_SDK_LEVEL

#: The seam level that publishes this package.
BACKEND_SDK_LEVEL = 7

#: Public name -> the submodule that binds it.
_LAZY_EXPORTS: dict[str, str] = {
    "audit_log": "audit",
    "AWSError": "aws_errors",
    "checkout_has_dist": "checkout_build",
    "checkout_has_venv": "checkout_build",
    "is_model_picker_id": "config_view",
    "normalize_ui_language_tag": "config_view",
    "ui_language": "config_view",
    "SandboxedChild": "children",
    "SandboxedChildRefused": "children",
    "start_sandboxed_child": "children",
    "CREDENTIAL_PLACEHOLDER": "content",
    "contains_credential_finding": "content",
    "contains_exfiltration_url": "content",
    "iter_credential_matches": "content",
    "sanitize_json_values": "content",
    "VerifiedDownloadError": "download",
    "verified_download": "download",
    "AppSlackRefused": "errors",
    "AppSlackUnavailable": "errors",
    "AppSlackUnrecorded": "errors",
    "CronStoreUnreadable": "errors",
    "JobError": "errors",
    "SpawnError": "errors",
    "UnknownJobKind": "errors",
    "FileTooLargeError": "files",
    "atomic_write": "files",
    "canonical_file_path": "files",
    "copy_file_nofollow": "files",
    "ensure_owner_only_dir": "files",
    "mkdirs_owner_only": "files",
    "owner_only_opener_for": "files",
    "pinned_parent_replace_supported": "files",
    "prepare_owner_only_sqlite": "files",
    "read_bytes_nofollow": "files",
    "read_bytes_with_retry": "files",
    "read_json_or": "files",
    "read_prefix_nofollow": "files",
    "rename_with_retry": "files",
    "replace_with_retry": "files",
    "restrict_to_owner": "files",
    "checkout_filter_reason": "git_checkout",
    "GitHookScanError": "git_hooks",
    "git_hook_disable_args": "git_hooks",
    "git_hook_disable_args_async": "git_hooks",
    "run_git_isolated": "git_isolated",
    "nested_repo_driver_reason": "git_nested",
    "reap_stale_tmp_packs": "git_packs",
    "worktree_probe_failure_is_empty_scope": "git_scope",
    "git_hook_disable_args_unsandboxed": "git_unsandboxed",
    "nested_repo_driver_reason_unsandboxed": "git_unsandboxed",
    "ArtifactNotFoundError": "host_data_errors",
    "ArtifactValidationError": "host_data_errors",
    "frontend_build_argv": "host_install",
    "running_package_dir": "host_install",
    "gitlab_ambient_token_allowed": "host_policy",
    "gitlab_hosts": "host_policy",
    "publish_denied_reason": "host_policy",
    "spawn_limited": "limited_spawn",
    "current_process_identity": "liveness",
    "pid_identity_alive": "liveness",
    "iter_fence_spans": "markdown",
    "check_mcp_tool_arguments": "mcp_arguments",
    "serve_mcp_tools": "mcp_server",
    "RASTER_SNIFF_BYTES": "media",
    "sniff_raster_mime": "media",
    "DENIED_ROOT_PARTS": "paths",
    "WINDOWS_DEVICE_STEMS": "paths",
    "contains_sensitive_path": "paths",
    "is_sensitive_path": "paths",
    "is_sensitive_write_path": "paths",
    "PinnedPathRefusal": "pinned",
    "copy_file_pinned": "pinned",
    "fd_real_path": "pinned",
    "is_reparse_point": "pinned",
    "pin_parent": "pinned",
    "supports_pinned_walk": "pinned",
    "RENAME_NOREPLACE_AVAILABLE": "pinned_leaf",
    "open_file_no_reparse": "pinned_leaf",
    "rename_noreplace": "pinned_leaf",
    "blocking_pool": "pools",
    "IS_LINUX": "process",
    "IS_MACOS": "process",
    "IS_POSIX": "process",
    "IS_WINDOWS": "process",
    "address_covers_loopback": "process",
    "awake_now": "process",
    "file_lock": "process",
    "first_linked_ancestor": "process",
    "is_link_or_junction": "process",
    "kill_and_reap": "process",
    "open_create_or_existing": "process",
    "open_lock_file": "process",
    "rmtree_force": "process",
    "stat_owned_by_current_user": "process",
    "spawn_python": "python_spawn",
    "ScrubResult": "redaction",
    "redact_local_paths": "redaction",
    "redact_log_line": "redaction",
    "scrub_outbound": "redaction",
    "INSTALL_SANDBOX_MODE": "spawn",
    "OutputLimitExceeded": "spawn",
    "SandboxUnavailableError": "spawn",
    "configured_sandbox_mode": "spawn",
    "effective_sandbox_mode": "spawn",
    "minimal_env": "spawn",
    "run_sandboxed": "spawn",
    "run_sandboxed_async": "spawn",
    "sandboxed_argv": "spawn",
    "sandboxed_argv_async": "spawn",
    "stricter_sandbox_mode": "spawn",
    "agent_template_host_values": "tools",
    "apply_session_bus_address": "tools",
    "aws_executable": "tools",
    "find_node_tool": "tools",
    "isolated_python_argv": "tools",
    "node_bin_dirs": "tools",
    "nvm_version_bin_dirs": "tools",
    "provider_executable_candidates": "tools",
    "trusted_git_bin": "tools",
    "trusted_system_bin": "tools",
    "uv_executable": "tools",
    "vetted_executable": "tools",
    "UrlRejectedError": "urls",
    "address_is_not_public": "urls",
    "vet_public_url": "urls",
    "SealedRecordUnreadable": "sealed_record",
    "read_sealed_record": "sealed_record",
    "dep_sync_module_path": "venv_sync",
    "edition_configured": "venv_sync",
    "installed_package_origin": "venv_sync",
    "locked_console_scripts": "venv_sync",
    "venv_not_mapped_to": "venv_sync",
    "harness_permission_leaves": "write_tier",
    "write_tier_home_paths": "write_tier",
}

#: Public name -> the App Kit seam level that publishes it, for each name added after
#: ``BACKEND_SDK_LEVEL``. A name absent here is published at ``BACKEND_SDK_LEVEL``.
#: The adoption pin tool (``scripts/adoption_pin.py``) counts a tree's use of a name
#: at this level, so a host older than the name keeps the wheel copy.
_EXPORT_LEVELS: dict[str, int] = {
    "canonical_file_path": 14,
    "RASTER_SNIFF_BYTES": 14,
    "sniff_raster_mime": 14,
    "UrlRejectedError": 14,
    "address_is_not_public": 14,
    "vet_public_url": 14,
    "PinnedPathRefusal": 14,
    "copy_file_pinned": 14,
    "fd_real_path": 14,
    "is_reparse_point": 14,
    "pin_parent": 14,
    "supports_pinned_walk": 14,
    "CREDENTIAL_PLACEHOLDER": 17,
    "contains_exfiltration_url": 17,
    "iter_credential_matches": 17,
    "GitHookScanError": 17,
    "git_hook_disable_args": 17,
    "git_hook_disable_args_async": 17,
    "DENIED_ROOT_PARTS": 17,
    "OutputLimitExceeded": 17,
    "minimal_env": 17,
    "address_covers_loopback": 18,
    "agent_template_host_values": 18,
    "nvm_version_bin_dirs": 18,
    "trusted_git_bin": 18,
    "trusted_system_bin": 18,
    "uv_executable": 18,
    "VerifiedDownloadError": 20,
    "verified_download": 20,
    "read_bytes_with_retry": 21,
    "rename_with_retry": 21,
    "replace_with_retry": 21,
    "restrict_to_owner": 21,
    "worktree_probe_failure_is_empty_scope": 21,
    "iter_fence_spans": 21,
    "WINDOWS_DEVICE_STEMS": 21,
    "RENAME_NOREPLACE_AVAILABLE": 21,
    "open_file_no_reparse": 21,
    "rename_noreplace": 21,
    "redact_local_paths": 21,
    "mkdirs_owner_only": 22,
    "owner_only_opener_for": 22,
    "prepare_owner_only_sqlite": 22,
    "read_json_or": 22,
    "open_create_or_existing": 22,
    "open_lock_file": 22,
    "stat_owned_by_current_user": 22,
    "reap_stale_tmp_packs": 22,
    "awake_now": 22,
    "find_node_tool": 22,
    "isolated_python_argv": 22,
    "node_bin_dirs": 22,
    "contains_credential_finding": 22,
    "sanitize_json_values": 22,
    "gitlab_hosts": 22,
    "publish_denied_reason": 22,
    "configured_sandbox_mode": 22,
    "effective_sandbox_mode": 22,
    "JobError": 22,
    "SpawnError": 22,
    "UnknownJobKind": 22,
    "checkout_filter_reason": 22,
    "gitlab_ambient_token_allowed": 22,
    "is_model_picker_id": 26,
    "normalize_ui_language_tag": 26,
    "ui_language": 26,
    "CronStoreUnreadable": 27,
    "current_process_identity": 27,
    "pid_identity_alive": 27,
    "pinned_parent_replace_supported": 27,
    "serve_mcp_tools": 28,
    "SandboxedChild": 29,
    "SandboxedChildRefused": 29,
    "start_sandboxed_child": 29,
    "read_prefix_nofollow": 46,
    "vetted_executable": 46,
    "stricter_sandbox_mode": 48,
    "AppSlackRefused": 50,
    "AppSlackUnavailable": 50,
    "AppSlackUnrecorded": 50,
    "apply_session_bus_address": 52,
    "provider_executable_candidates": 52,
    "SealedRecordUnreadable": 54,
    "read_sealed_record": 54,
    "dep_sync_module_path": 55,
    "edition_configured": 55,
    "installed_package_origin": 55,
    "locked_console_scripts": 55,
    "venv_not_mapped_to": 55,
    "aws_executable": 60,
    "is_sensitive_write_path": 60,
    "AWSError": 61,
    "ArtifactNotFoundError": 61,
    "ArtifactValidationError": 61,
    "copy_file_nofollow": 62,
    "blocking_pool": 68,
    "INSTALL_SANDBOX_MODE": 69,
    "frontend_build_argv": 72,
    "running_package_dir": 72,
    "spawn_limited": 75,
    "run_git_isolated": 77,
    "nested_repo_driver_reason": 81,
    "spawn_python": 87,
    "harness_permission_leaves": 89,
    "write_tier_home_paths": 89,
    "check_mcp_tool_arguments": 92,
    "redact_log_line": 96,
    "git_hook_disable_args_unsandboxed": 98,
    "nested_repo_driver_reason_unsandboxed": 98,
    "checkout_has_dist": 100,
    "checkout_has_venv": 100,
}

#: Keyword -> the App Kit seam level that publishes it, for a keyword added to a name
#: after the name itself: ``max_output_bytes`` and ``reap_group`` on
#: ``run_sandboxed_async``, ``extra_hidden_dirs``, ``hide_data_home_secrets``,
#: ``hide_data_home`` and ``hide_kiro_home`` on the four spawn names (the last two on
#: ``start_sandboxed_child`` too), ``parent_dir_fd`` on ``atomic_write``, and
#: ``win_offset`` on ``file_lock``. A keyword is not an attribute of the package, so
#: it is not in ``__all__``; the adoption pin tool counts a tree's use of one as it
#: counts an ``_EXPORT_LEVELS`` name. ``git`` on ``git_hook_disable_args`` and its
#: async form (level 70) is not listed: the tool counts a whole word, and a tree that
#: runs git names that word whether or not it passes the keyword, so it would pin
#: every such tree at 70. An app that passes ``git=`` checks
#: ``SDK_LEVEL >= 70`` itself; an older gateway refuses the keyword with ``TypeError``.
#: ``refresh`` on ``node_bin_dirs`` (level 72) is not listed for the same reason: nearly
#: every app tree names the word (a page or a list it refreshes), so it would pin them all
#: at 72. An app that passes ``refresh=`` checks ``SDK_LEVEL >= 72`` itself; an older
#: gateway refuses the keyword with ``TypeError``. ``tree`` on ``kill_and_reap`` (level 75)
#: is not listed either: a file tree, a process tree or a worktree puts the word in nearly
#: every app tree. An app passes ``tree=True`` only for a ``Process`` from
#: ``spawn_limited`` or ``spawn_python``, a level-75 or level-87 name the tool does count,
#: so the pin is at least 75 either way. ``grace`` on ``kill_and_reap`` (level 101) is not
#: listed for the same reason as ``tree`` (a grace period is named in many app trees). An
#: app that passes ``grace=`` checks ``SDK_LEVEL >= 101`` itself; an older gateway refuses
#: the keyword with ``TypeError``.
_KEYWORD_LEVELS: dict[str, int] = {
    "max_output_bytes": 17,
    "extra_hidden_dirs": 18,
    "hide_data_home_secrets": 21,
    "parent_dir_fd": 27,
    "hide_data_home": 71,
    "reap_group": 82,
    "hide_kiro_home": 94,
    "win_offset": 126,
}

__all__ = sorted({"SDK_LEVEL", "BACKEND_SDK_LEVEL", *_LAZY_EXPORTS})


def __getattr__(name: str) -> Any:
    submodule = _LAZY_EXPORTS.get(name)
    if submodule is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f"{__name__}.{submodule}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
