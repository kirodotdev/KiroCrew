"""Gateway-held, sandbox-sealed enablement grants for apps that run code OUTSIDE the sandbox.

An app that runs code outside the agent sandbox (Dev Fleet's "pod" execs worktree
code on the host) must not be enable-able from inside the jail. The
``apps/<name>/installed.json`` enablement record cannot carry that authorization: it
lives under the agent-writable, renamable ``apps/<name>`` directory, so a sandboxed
shell can rename the directory aside (the read-only bind moves with the renamed
directory on the namespace launcher, see ``sandbox_argv`` "a renamed parent carries
the read-only mount with it"), recreate the path, and write ``enabled: true`` into a
fresh, unmasked file. A gateway reading that record would start a pod outside the
sandbox -- the exact containment boundary the gate exists to hold.

This module keeps the authorization as a marker under a TOP-LEVEL crew-home directory
(``host-exec-grants/``) the sandbox seals read-only and pre-creates, which -- as a
direct crew-home child -- is the pattern the sandbox does not let an agent rename
around (``aws-control-staging``, ``quarantined-clones``), unlike a leaf nested under
``apps/``.

The marker is written ONLY outside the sandbox, from actions no app token reaches: an
enable (``enable_app``, from the owner's dashboard, the host CLI or a default install),
an owner registration (``register_external_app``; dashboard-token-auth, "Who can
mint one") and the owner's own yes on the grant card an app raises for an install
enabled before the grant existed (``apps/host_exec_grant_card.py``, reached as
``ctx.lifecycle.request_host_exec_grant`` for the app's own name). A forged
``installed.json`` alone (for example on the boot re-registration of a builtin) never
mints it. It is revoked on every write that disables the app and on
uninstall, so a disabled app can never keep one.

These functions are generic -- they act on whatever app name they are handed and know
no specific app id, so core (`sandbox_leaves`, `manager_records`, `manager_uninstall`)
stays app-agnostic. Every app gets the marker on its owner's enable, and it is read as
the owner's enable for any app: by an app's own gate through
``ctx.lifecycle.host_exec_granted`` (Dev Fleet's pod gate among them), the app-token
exchange and scope check (``dashboard/token_auth_tokens.py``,
``dashboard/token_auth_app_scope.py``) and the core-route grant seam
(``apps/core_route_grants.py``). The exchange's refusal audit
(``dashboard/app_token_denials.py``) counts every name without one under one key.
"""

from __future__ import annotations

import logging

from kiro_crew.apps.manifest_names import KEBAB_RE
from kiro_crew.atomic_write import fsync_dir
from kiro_crew.config.paths import config_dir

logger = logging.getLogger(__name__)

#: Top-level crew-home directory holding one empty marker file per app the owner has
#: enabled through the authenticated enable path, and each app's own
#: ``<app>.record.json`` (``sealed_record_sdk``). Sealed read-only in the sandbox and
#: pre-created so it exists (and is a mount point) before any spawn. Mirrored by name
#: in ``sandbox_leaves._CREW_READONLY_LEAVES`` / ``_CREW_CHILD_READABLE_LEAVES`` and
#: ``sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES``.
GRANTS_LEAF = "host-exec-grants"


def _is_app_name(name: object) -> bool:
    """Whether *name* has the grammar every app name has: kebab case
    (``manifest_names.KEBAB_RE``), so no dot, no separator and no upper case. Only the
    grammar, not the reserved names ``app_name_error`` also refuses, so an app installed
    under a name reserved later keeps its grant. Every function here asks it before a
    path is built, so no other file in the folder, an app's dotted ``<app>.record.json``
    among them, is ever written, removed or read as a grant.
    """
    return isinstance(name, str) and KEBAB_RE.fullmatch(name) is not None


def _grant_path(name: str):
    return config_dir() / GRANTS_LEAF / name


def grant_host_exec(name: str) -> bool:
    """Record, from the unsandboxed gateway, that *name* is owner-enabled to run
    outside the sandbox. Call ONLY from an enable, an owner registration or the owner's
    yes on an app's grant card (above).
    A write failure is logged, never raised, and
    returns False so the caller can report it; every reader fails CLOSED on a
    missing grant. A name that is not an app name is refused the same way, logged and
    answered False with nothing written.
    """
    if not _is_app_name(name):
        logger.warning("refused a host-exec grant for %r: not an app name", name)
        return False
    try:
        path = _grant_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    except OSError:
        logger.warning("could not record host-exec grant for %r", name, exc_info=True)
        return False
    return True


def revoke_host_exec(name: str) -> bool:
    """Remove *name*'s grant. Safe to call for any app on any write that disables it
    and on uninstall: a no-op when no grant exists.

    ``False`` when the marker is still there (it could not be removed), so a caller that
    reports an uninstall or a disable says so instead of reporting success. Never raises.
    A name that is not an app name holds no grant (``host_exec_granted`` answers False for
    it), so it is the no-grant no-op: nothing is removed and the answer is True. A removal
    is synced to disk before this returns; a sync the disk refuses is logged, and the
    removal stands.
    """
    if not _is_app_name(name):
        return True
    try:
        path = _grant_path(name)
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("could not revoke host-exec grant for %r", name, exc_info=True)
        return False
    else:
        fsync_dir(path.parent, best_effort=True)
    return True


def host_exec_granted(name: str) -> bool:
    """Whether the gateway recorded an owner-authenticated grant for *name*.

    The pod gate's authority. Unforgeable from the sandbox: the grant directory is
    sealed read-only and cannot be renamed around, and the marker is written only on an
    enable, an owner registration or the owner's yes on an app's grant card. A forged
    ``installed.json`` alone never produces one.

    A name that is not an app name (``_is_app_name``) is never granted.
    """
    if not _is_app_name(name):
        return False
    try:
        return _grant_path(name).is_file()
    except OSError:
        return False
