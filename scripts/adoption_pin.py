#!/usr/bin/env python3
"""Release-captain tool for ``src/kiro_crew/apps/adoption-pins.json``.

    adoption_pin.py compute <repository-url> <commit> [--min-sdk-level N]
                                                        print the pin row for that commit
    adoption_pin.py freeze <name>                       print <name>'s row with its copy frozen
    adoption_pin.py verify                              re-check every row of the shipped file
    adoption_pin.py ceiling <checkout>                  which agent tools an adopted host lists

``compute`` clones the repository at the commit AND downloads its codeload archive,
computes ``treeSha256`` on both (they must match) and ``archiveSha256``, and runs
the adoption tree checks and permission parity (E9) against the shipped built-in of
the same name. The ``legacyNav`` route and icon are read from the shipped built-in's
first page. ``verify`` does the same for every row and fails on any difference. Each
row's failure, a refusal included, is reported and the run goes on to the next row, so
one failing row hides none after it; the exit status is 1 when any row failed.

A pin row can outlive its wheel copy: the copy is deleted and the row kept. For such
a name the tree checks run with no shipped built-in, as the gateway runs them, and
``legacyNav`` is carried from the name's current row. A name that is neither shipped
nor pinned is refused. Such a row must carry ``deletedCopy``, the copy's E9 input, the
input of each limit only a wheel copy supplies and the host spellings of any agent
placeholders the copy added, and a row whose copy still ships must not
(``builtin_adoption_baseline``). ``freeze`` prints the row with it, read from
the wheel copy a deletion PR is about to remove, or, once it is gone, from the parent
of the commit that deleted it, written out whole so the copy is read as the gateway's
readers read a shipped one. ``verify`` checks both rules, re-derives every
``deletedCopy`` from that parent commit, and runs E9 and E10 against it, so it reads
this checkout's git history: run it after committing the deletion, in a clone that is
not shallow. A row with a ``deletedCopy`` has no copy to fall back on, so ``verify``
also refuses one whose pinned ``minKiroCrewVersion`` is newer than this checkout's
``kiro_crew.__version__``, compared as E3 compares it (``check_min_version``): a
release cut from this tree would refuse the pin ``host_too_old`` and lose the app.

``compute`` also prints ``disclosure``, the pinned ``app.json`` read the way the store's
trust card reads a catalog row (``official_catalog.pin_disclosure``); ``verify`` checks
it for each row that carries one.

``minAppSdkLevel`` is ``--min-sdk-level`` (default 1); the tool never raises it on
its own. The tree is scanned for the App Kit seams above level 1 it uses
(``_seam_level_uses``), and a level below the highest one found is refused by both
``compute`` and ``verify``, so a tree that uses a level-2 seam needs
``--min-sdk-level 2`` or higher.

Networked: run by hand or in a network-allowed release job, never in the offline
test suite. The digest and the checks are the gateway's own
(``kiro_crew.apps.builtin_adoption_fetch`` / ``builtin_adoption_checks``), so the
tool and the runtime cannot disagree.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))

import kiro_crew  # noqa: E402
from kiro_crew.apps import agent_mcp_policy_entry, audit_sdk, backend_sdk  # noqa: E402
from kiro_crew.apps import builtin_adoption_fetch as fetch  # noqa: E402
from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL  # noqa: E402
from kiro_crew.apps.builtin_adoption_baseline import (  # noqa: E402
    deleted_copy_baseline,
    freeze_deleted_copy,
    freeze_grant_inputs,
)
from kiro_crew.apps.builtin_adoption_checks import (  # noqa: E402
    pinned_tree_refusal,
    widening_refusal,
)
from kiro_crew.apps.builtin_adoption_pins import (  # noqa: E402
    _COMMIT_RE,
    _PINS_PATH,
    _REPOSITORY_RE,
    DELETED_COPY_KEY,
    DISCLOSURE_KEY,
    LEGACY_LOG_ENTRY_TYPES_KEY,
    LEGACY_SLOT_KEY_PREFIXES_KEY,
    AdoptionPin,
    _row_error,
    parse_adoption_pins,
)
from kiro_crew.apps.core_route_grants import entry_grants_route  # noqa: E402
from kiro_crew.apps.host_data_grants import EXPORT_SESSIONS_ATTACHMENTS  # noqa: E402
from kiro_crew.apps.official_catalog import pin_disclosure  # noqa: E402
from kiro_crew.apps.version import check_min_version  # noqa: E402
from kiro_crew.dashboard.handlers import gateway_cutover  # noqa: E402
from kiro_crew.dashboard.token_auth_app_scope import EXACT_API_ENTRY_MARK  # noqa: E402

#: ``AppContext`` attributes above seam level 1, with the level that publishes each
#: (app-kit-platform.md §30, §32a, §32b, §36, §40, §44, §48, §49, §50, §51, §53, §54,
#: §55, §61). An app reads them as ``ctx.<seam>`` or feature-detects them with
#: ``getattr(<context>, "<seam>", None)``.
_CONTEXT_SEAMS = {
    "turns": 2,
    "untrusted": 2,
    "lifecycle": 2,
    "auto_approve": 2,
    "app_token": 5,
    "gateway_origin": 5,
    "chat_slots": 7,
    "webhook_source": 7,
    "verified_download": 20,
    "appearance_packs": 21,
    "skills_dir": 22,
    "is_restricted_session": 22,
    "refresh_agents": 22,
    "mcp_inventory": 25,
    "data_home": 26,
    "model_list": 26,
    "agent_roster": 26,
    "entry_point_admission": 26,
    "start_sandboxed_child": 29,
    "is_local_internal_caller": 31,
    "github_cli": 32,
    "aws_cli": 33,
    "workflows": 35,
    "members": 36,
    "aws_profiles": 39,
    "artifact_library": 39,
    "chat_launch": 40,
    "host_exports": 41,
    "slack": 50,
    "sealed_record": 54,
    "checkout_start_reservation": 57,
    "seams": 66,
    "pods": 79,
    "source": 97,
    "hosts": 105,
    "webhook_connections": 112,
    "connection_call": 121,
}

#: Host routes an app reaches through a ``permissions.api`` entry, with the namespace an
#: entry must start in to name them and the level that serves them (app-kit-platform.md
#: §52). An entry in that namespace that admits one is a use of its level; a broad entry
#: (``/api``, ``*``) names no such route and is not.
_HOST_ROUTE_NAMESPACE = "/api/gateway"
_HOST_ROUTE_LEVELS = {
    gateway_cutover.POINTER_PATH: 34,
    gateway_cutover.CUTOVER_PATH: 34,
    gateway_cutover.RESTORE_PATH: 117,
    gateway_cutover.LEASE_PATH: 34,
}

#: Methods of a context seam published after the seam, with the level that publishes
#: each, keyed ``<seam>.<method>``: ``ctx.turns.pool`` (app-kit-platform.md §32a),
#: ``ctx.aws_cli.harden_bucket`` (§51), ``ctx.slack.link_thread`` (§57),
#: ``ctx.spawn.can_require`` (level 64), ``ctx.lifecycle.request_host_exec_grant``
#: (§40) and ``ctx.chat_slots.set_hidden`` (§23a). They count
#: where the method is read off that seam of a context (``ctx.turns.pool(...)``).
_CONTEXT_SEAM_METHODS = {
    "turns.pool": 38,
    "aws_cli.harden_bucket": 51,
    "slack.link_thread": 58,
    "spawn.can_require": 64,
    "lifecycle.request_host_exec_grant": 74,
    "chat_slots.set_hidden": 103,
}

#: A receiver whose last name says it is the app's context (``ctx``, ``self._ctx``,
#: ``context``, ``app_ctx``). ``getattr``/``hasattr`` of a seam name counts on any
#: receiver, since an app reaches its context through helpers (``getattr(bound(), ...)``).
_CONTEXT_NAME = re.compile(r"ctx|context", re.IGNORECASE)

#: The text form, for a source file this interpreter cannot parse.
#: Longest name first, so ``turns.pool`` is matched whole before ``turns`` can stop at its
#: dot.
_SEAM_TEXT = re.compile(
    r"[.\"'](%s)\b"
    % "|".join(
        re.escape(name)
        for name in sorted((*_CONTEXT_SEAMS, *_CONTEXT_SEAM_METHODS), key=len, reverse=True)
    )
)

#: The public backend SDK package and the level that publishes it (app-kit-platform.md
#: §40). An app reaches it by a dotted import, a ``from kiro_crew.apps import
#: backend_sdk``, an attribute of an imported parent or a string lookup, so a file
#: that names both the root package and the package's own name counts, in any form.
_BACKEND_SDK_MODULE = backend_sdk.__name__
_BACKEND_SDK_ROOT = _BACKEND_SDK_MODULE.split(".", 1)[0]
_BACKEND_SDK_LEAF = re.compile(r"\b%s\b" % re.escape(_BACKEND_SDK_MODULE.rsplit(".", 1)[1]))

#: The backend SDK names published above the package's own level, with each one's
#: level (``backend_sdk._EXPORT_LEVELS``), and the keywords added to a name after it
#: (``backend_sdk._KEYWORD_LEVELS``). A tree imports the package in one file and calls
#: its names in others, so a name counts in any scanned file once some scanned file
#: names the package.
_BACKEND_SDK_LATER_NAMES = {**backend_sdk._EXPORT_LEVELS, **backend_sdk._KEYWORD_LEVELS}
#: Those names as whole words; ``None`` while there are none, since an empty
#: alternation would match at every word boundary.
_BACKEND_SDK_LATER_NAME = (
    re.compile(r"\b(%s)\b" % "|".join(re.escape(name) for name in sorted(_BACKEND_SDK_LATER_NAMES)))
    if _BACKEND_SDK_LATER_NAMES
    else None
)

#: The audit writer's methods published after ``record`` (``audit_sdk.METHOD_LEVELS``).
#: An in-process app reaches the writer as ``ctx.audit`` without naming any package,
#: so a method counts wherever a scanned file holds it as a word.
_AUDIT_METHOD_LEVELS = dict(audit_sdk.METHOD_LEVELS)
_AUDIT_METHOD = (
    re.compile(r"\b(%s)\b" % "|".join(re.escape(name) for name in sorted(_AUDIT_METHOD_LEVELS)))
    if _AUDIT_METHOD_LEVELS
    else None
)

#: The ``agent_mcp_policy.json`` entry keys published after the file itself
#: (``agent_mcp_policy_entry.POLICY_KEY_LEVELS``). The app's code writes the file at run
#: time, so a key counts wherever a scanned file holds it as a word.
_POLICY_KEY_LEVELS = dict(agent_mcp_policy_entry.POLICY_KEY_LEVELS)
_POLICY_KEY = (
    re.compile(r"\b(%s)\b" % "|".join(re.escape(name) for name in sorted(_POLICY_KEY_LEVELS)))
    if _POLICY_KEY_LEVELS
    else None
)

#: Directories a backend never imports from, so a test fake's ``ctx.turns`` is no use.
_UNSCANNED_DIRS = frozenset({"tests", "test", "node_modules", ".git"})


def _receiver_name(node: ast.expr) -> str:
    """The last name in *node*: ``ctx``, ``self._ctx`` and ``_bound_ctx()`` give a ctx name."""
    if isinstance(node, ast.Call):
        return _receiver_name(node.func)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _source_seams(source: str) -> set[str]:
    """The context seams *source* reaches, by attribute or by ``getattr``/``hasattr``."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {match.group(1) for match in _SEAM_TEXT.finditer(source)}
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Attribute)
            and f"{node.value.attr}.{node.attr}" in _CONTEXT_SEAM_METHODS
            and _CONTEXT_NAME.search(_receiver_name(node.value.value))
        ):
            found.add(f"{node.value.attr}.{node.attr}")
        if (
            isinstance(node, ast.Attribute)
            and node.attr in _CONTEXT_SEAMS
            and _CONTEXT_NAME.search(_receiver_name(node.value))
        ):
            found.add(node.attr)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "hasattr"}
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in _CONTEXT_SEAMS
        ):
            found.add(node.args[1].value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "hasattr"}
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Attribute)
            and isinstance(node.args[1], ast.Constant)
            and f"{node.args[0].attr}.{node.args[1].value}" in _CONTEXT_SEAM_METHODS
        ):
            found.add(f"{node.args[0].attr}.{node.args[1].value}")
    return found


def _seam_level_uses(tree: Path) -> dict[str, int]:
    """Every App Kit seam above level 1 that the app tree at *tree* uses, with its level.

    The manifest's declarations (``agentTools`` and ``permissions.agentTurns`` /
    ``workerAutoApprove`` at level 2, ``credentialMasks`` at level 3,
    ``agentReadOnlyDirs``, an exact ``permissions.api`` entry,
    ``permissions.chatSlots``, ``permissions.desktopCapabilities`` and
    ``permissions.webhookSource`` at level 7, a directory entry in
    ``credentialMasks``, a shortcut's ``platformAccelerators`` and
    ``contributes.memoryProviders`` at level 8, and at level 10
    ``permissions.chatLaunch`` and any ``credentialMasks`` again, where the agent tool
    gate fences an installed app's masks as it fences the built-ins', a page's
    ``opensPathParam`` at level 21, ``permissions.mcpInventory`` at level 25,
    ``permissions.sandboxedChildren`` at level 29, ``permissions.githubCli`` at level
    32, ``permissions.awsCli`` at level 33, a ``permissions.api`` entry that admits a
    host route a later level serves, at that level, ``permissions.workflows`` at
    level 35, ``permissions.members`` at level 36, ``permissions.hostData`` at level
    39, 41 with an ``export.*`` entry and 67 with ``export.sessions.attachments``,
    ``permissions.unattended`` at level 44,
    ``permissions.slack`` at level 50, ``ownerCeilings`` at level 59,
    ``permissions.pods`` at level 79, ``permissions.pullRequests`` at level 97,
    ``permissions.hosts`` at level 105, ``permissions.webhookConnections`` at
    level 112, a fifth ``desktop.windows`` entry at level 119 and
    ``permissions.chatLaunch.ownKey`` at level 120), the context
    seams any non-test
    ``.py`` file reaches, the backend SDK package (level 7) any of them names, and,
    once one of them names the package,
    each backend SDK name or keyword published above level 7 that any of them
    mentions, at that name's level,
    and each audit writer method published after ``record`` that any of them
    mentions, at its level, and each ``agent_mcp_policy.json`` entry key published
    after the file that any of them mentions, at its level. A miss lets a pin adopt on a host without the seam, so the
    scan errs wide: a false hit only asks for a higher ``--min-sdk-level``.
    """
    raw = json.loads((tree / "app.json").read_text(encoding="utf-8"))
    permissions = raw.get("permissions")
    permissions = permissions if isinstance(permissions, dict) else {}
    uses: dict[str, int] = {}
    if "agentTools" in raw:
        uses["app.json agentTools"] = 2
    for flag in ("agentTurns", "workerAutoApprove"):
        if permissions.get(flag) is True:
            uses[f"app.json permissions.{flag}"] = 2
    masks = raw.get("credentialMasks")
    if masks:
        uses["app.json credentialMasks"] = 3
    if raw.get("agentReadOnlyDirs"):
        uses["app.json agentReadOnlyDirs"] = 7
    api = permissions.get("api")
    if isinstance(api, list) and any(
        isinstance(entry, str) and entry.strip().startswith(EXACT_API_ENTRY_MARK) for entry in api
    ):
        uses["app.json permissions.api exact entry"] = 7
    if isinstance(api, list) and any(
        isinstance(entry, str)
        and not entry.strip().startswith(EXACT_API_ENTRY_MARK)
        and "*" in entry.strip().split("/")[:-1]
        for entry in api
    ):
        uses["app.json permissions.api one-segment wildcard"] = 23
    for route, route_level in _HOST_ROUTE_LEVELS.items():
        if isinstance(api, list) and any(
            isinstance(entry, str) and entry_grants_route(entry, route, _HOST_ROUTE_NAMESPACE)
            for entry in api
        ):
            uses[f"app.json permissions.api {route}"] = route_level
    if permissions.get("chatSlots") is True:
        uses["app.json permissions.chatSlots"] = 7
    if permissions.get("desktopCapabilities"):
        uses["app.json permissions.desktopCapabilities"] = 7
    if permissions.get("webhookSource") is True:
        uses["app.json permissions.webhookSource"] = 7
    if permissions.get("mcpInventory") is True:
        uses["app.json permissions.mcpInventory"] = 25
    if isinstance(masks, list) and any(isinstance(m, str) and m.endswith("/") for m in masks):
        uses["app.json credentialMasks directory"] = 8
    desktop = raw.get("desktop")
    desktop = desktop if isinstance(desktop, dict) else {}
    shortcuts = desktop.get("shortcuts")
    if isinstance(shortcuts, list) and any(
        isinstance(s, dict) and "platformAccelerators" in s for s in shortcuts
    ):
        uses["app.json desktop.shortcuts platformAccelerators"] = 8
    windows = desktop.get("windows")
    if isinstance(windows, list) and len(windows) > 4:
        uses["app.json desktop.windows fifth window"] = 119
    contributes = raw.get("contributes")
    if isinstance(contributes, dict) and contributes.get("memoryProviders"):
        uses["app.json contributes.memoryProviders"] = 8
    if masks:
        # A former built-in's masks were on the tool gate's static rows; below level 10
        # the adopted copy's would be fenced by the OS sandbox only.
        uses["app.json credentialMasks tool gate"] = 10
    if "chatLaunch" in permissions:
        uses["app.json permissions.chatLaunch"] = 10
        launch = permissions["chatLaunch"]
        if isinstance(launch, dict) and launch.get("ownKey") is True:
            uses["app.json permissions.chatLaunch ownKey"] = 120
    ui = raw.get("ui")
    pages = ui.get("pages") if isinstance(ui, dict) else None
    if isinstance(pages, list) and any(
        isinstance(p, dict) and "opensPathParam" in p for p in pages
    ):
        uses["app.json ui.pages opensPathParam"] = 21
    if permissions.get("sandboxedChildren") is True:
        uses["app.json permissions.sandboxedChildren"] = 29
    if isinstance(permissions.get("githubCli"), list) and permissions["githubCli"]:
        uses["app.json permissions.githubCli"] = 32
    if isinstance(permissions.get("awsCli"), list) and permissions.get("awsCli"):
        uses["app.json permissions.awsCli"] = 33
    if isinstance(permissions.get("workflows"), list) and permissions["workflows"]:
        uses["app.json permissions.workflows"] = 35
    if permissions.get("members") is True:
        uses["app.json permissions.members"] = 36
    if permissions.get("unattended") is True:
        uses["app.json permissions.unattended"] = 44
    if permissions.get("slack") is True:
        uses["app.json permissions.slack"] = 50
    if raw.get("ownerCeilings"):
        uses["app.json ownerCeilings"] = 59
    if permissions.get("pods") is True:
        uses["app.json permissions.pods"] = 79
    if permissions.get("pullRequests") is True:
        uses["app.json permissions.pullRequests"] = 97
    if permissions.get("hosts") is True:
        uses["app.json permissions.hosts"] = 105
    if permissions.get("connectionCalls"):
        uses["app.json permissions.connectionCalls"] = 121
    if permissions.get("webhookConnections") is True:
        uses["app.json permissions.webhookConnections"] = 112
    if isinstance(permissions.get("hostData"), list) and permissions.get("hostData"):
        entries = {str(e) for e in permissions["hostData"]}
        exports = any(e.startswith("export.") for e in entries)
        uses["app.json permissions.hostData"] = (
            67 if EXPORT_SESSIONS_ATTACHMENTS in entries else 41 if exports else 39
        )
    later_sdk_names: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(tree):
        dirnames[:] = sorted(d for d in dirnames if d not in _UNSCANNED_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if path.suffix != ".py" or path.is_symlink():
                continue
            if filename.startswith("test_") or filename == "conftest.py":
                continue
            source = path.read_text(encoding="utf-8", errors="replace")
            for seam in _source_seams(source):
                uses.setdefault(f"ctx.{seam}", {**_CONTEXT_SEAMS, **_CONTEXT_SEAM_METHODS}[seam])
            if _BACKEND_SDK_ROOT in source and _BACKEND_SDK_LEAF.search(source):
                uses.setdefault(_BACKEND_SDK_MODULE, backend_sdk.BACKEND_SDK_LEVEL)
            if _BACKEND_SDK_LATER_NAME is not None:
                later_sdk_names.update(m.group(1) for m in _BACKEND_SDK_LATER_NAME.finditer(source))
            if _AUDIT_METHOD is not None:
                for match in _AUDIT_METHOD.finditer(source):
                    uses[f"ctx.audit.{match.group(1)}"] = _AUDIT_METHOD_LEVELS[match.group(1)]
            if _POLICY_KEY is not None:
                for match in _POLICY_KEY.finditer(source):
                    key = match.group(1)
                    uses[f"agent_mcp_policy.json {key}"] = _POLICY_KEY_LEVELS[key]
    if _BACKEND_SDK_MODULE in uses:
        for name in sorted(later_sdk_names):
            uses[f"{_BACKEND_SDK_MODULE}.{name}"] = _BACKEND_SDK_LATER_NAMES[name]
    return uses


def _sdk_level_refusal(name: str, level: int, uses: dict[str, int]) -> str | None:
    """Why *level* cannot be the pin's ``minAppSdkLevel`` for a tree with *uses*."""
    needed = max(uses.values(), default=1)
    if level >= needed:
        return None
    evidence = ", ".join(sorted(seam for seam, seam_level in uses.items() if seam_level > level))
    return (
        f"{name}: minAppSdkLevel {level} is below App Kit seam level {needed}, which the "
        f"pinned tree uses ({evidence}); compute it with --min-sdk-level {needed} or higher"
    )


def _host_version_refusal(name: str, min_version: str) -> str | None:
    """Why a release cut from this tree would refuse *name*'s pinned tree (E3).

    The gateway's own comparison against this tree's ``kiro_crew.__version__``, so a
    prerelease or build suffix counts as its release: ``0.15.0-rc.2`` adopts a
    ``0.15.0`` minimum and refuses ``0.16.0``.
    """
    if check_min_version(min_version) is None:
        return None
    return (
        f"{name}: minKiroCrewVersion {min_version} is newer than this tree's version "
        f"{kiro_crew.__version__}; this release would refuse to adopt it (host_too_old)"
    )


def _shipped(name: str) -> tuple[Path, dict[str, Any]] | None:
    from kiro_crew.apps.execution import _shipped_builtin_apps

    for root, manifest_name in _shipped_builtin_apps():
        if manifest_name == name:
            return root, json.loads((root / "app.json").read_text(encoding="utf-8"))
    return None


def _current_row(name: str) -> dict[str, Any]:
    """*name*'s row in the shipped table, the only record of the app once its wheel copy is gone.

    The row of that name that validates: the table may also hold rows that do not,
    which ``verify`` reports and goes past.
    """
    document = json.loads(_PINS_PATH.read_text(encoding="utf-8"))
    if name not in parse_adoption_pins(document):
        raise SystemExit(f"{name}: no shipped built-in and no pin row of that name")
    return next(row for row in document["pins"] if not _row_error(row) and row["name"] == name)


#: Where the wheel copies live, relative to the checkout root.
_BUILTINS_REL = "src/kiro_crew/apps/builtins"


def _git(*args: str) -> str:
    """Run git on this checkout and return its output."""
    return subprocess.run(
        ["git", *args],
        cwd=_ROOT,
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    ).stdout


def _deleted_copy(name: str) -> tuple[str, str]:
    """``(revision, package directory)`` of *name*'s wheel copy before the commit that deleted it.

    The revision is that commit's parent; the most recent deletion wins. The copy is
    found by its manifest ``name``, so no package directory is spelled here.
    """
    pathspec = f"{_BUILTINS_REL}/*/app.json"
    log = _git("log", "--diff-filter=D", "--name-only", "--format=commit %H", "--", pathspec)
    depth = _BUILTINS_REL.count("/") + 2
    commit = ""
    for line in log.splitlines():
        if line.startswith("commit "):
            commit = line.split()[1]
        elif commit and line.endswith("/app.json") and line.count("/") == depth:
            raw = json.loads(_git("show", f"{commit}^:{line}"))
            if isinstance(raw, dict) and raw.get("name") == name:
                return f"{commit}^", line.rsplit("/", 1)[0]
    raise SystemExit(
        f"{name}: this checkout has no commit that deletes a wheel copy of that name"
        " (a shallow clone has no history; fetch it, or commit the deletion first)"
    )


def _deleted_copy_root(name: str, dest: Path) -> Path:
    """*name*'s deleted wheel copy, its whole package directory, written under *dest*.

    Read from the revision :func:`_deleted_copy` finds and extracted by the gateway's own
    archive reader, which refuses a link or a path outside the package. The directory
    keeps the package's name, which the credential masks' built-in leg reads the app's
    name from.
    """
    revision, package = _deleted_copy(name)
    leaf = package.rsplit("/", 1)[1]
    tar = subprocess.run(
        ["git", "archive", "--format=tar", f"--prefix={leaf}/", f"{revision}:{package}"],
        cwd=_ROOT,
        check=True,
        capture_output=True,
        timeout=120,
    ).stdout
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / f"{leaf}.tar.gz"
    archive.write_bytes(gzip.compress(tar))
    root = dest / leaf
    root.mkdir()
    fetch._extract_archive(archive, root, root=leaf)
    return root


def _frozen_deleted_copy(name: str) -> dict[str, Any]:
    """The ``deletedCopy`` of *name*'s wheel copy as the commit that deleted it found it."""
    with tempfile.TemporaryDirectory() as tmp:
        return freeze_deleted_copy(_deleted_copy_root(name, Path(tmp)))


def _frozen_copy(name: str) -> dict[str, Any]:
    """The ``deletedCopy`` *name*'s row freezes: from the shipped copy, else the deleted one."""
    shipped = _shipped(name)
    return freeze_deleted_copy(shipped[0]) if shipped is not None else _frozen_deleted_copy(name)


def _clone(repository: str, commit: str, dest: Path) -> None:
    """Check *commit* out into *dest* under the gateway's STAGE git posture.

    ``anonymous_git_env`` drops the system and global git config, so no
    ``core.autocrlf`` (Git for Windows' installer default) or LFS filter rewrites
    the checkout into a tree the runtime would not measure.
    """
    from kiro_crew.apps.registry_pipeline.subprocess_env import anonymous_git_env

    env = anonymous_git_env()
    subprocess.run(
        ["git", "-c", f"core.hooksPath={os.devnull}", "init", "-q", str(dest)],
        check=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    for argv in (
        ["fetch", "-q", "--depth", "1", "--", repository, commit],
        ["checkout", "-q", "--detach", "FETCH_HEAD"],
    ):
        subprocess.run(
            ["git", "-c", f"core.hooksPath={os.devnull}", *argv],
            cwd=dest,
            check=True,
            encoding="utf-8",
            env=env,
            timeout=300,
        )


def _download(url: str, dest: Path) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "kiro-crew-adoption-pin"})
    digest = hashlib.sha256()
    with fetch._open_archive(request) as response, open(dest, "wb") as out:
        while chunk := response.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


#: Where :func:`_measure` extracts the pinned archive under its work directory.
_PINNED_TREE_DIR = "extracted"


def _measure(pin: AdoptionPin, work: Path) -> dict[str, Any]:
    """Fetch *pin* both ways under *work* and return the row it should be."""
    from kiro_crew.apps.manifest import AppManifest

    checkout = work / "checkout"
    _clone(pin.repository, pin.commit, checkout)
    archive = work / "archive.tar.gz"
    archive_sha = _download(pin.archive_url, archive)
    pin = AdoptionPin(**{**pin.__dict__, "archive_sha256": archive_sha})
    git_tree = fetch.adoption_tree_digest(checkout)
    extracted = work / _PINNED_TREE_DIR
    extracted.mkdir()
    fetch._extract_archive(archive, extracted, root=pin.archive_root)
    archive_tree = fetch.adoption_tree_digest(extracted)
    if git_tree != archive_tree:
        raise SystemExit(f"{pin.name}: git and archive trees differ ({git_tree} != {archive_tree})")
    manifest = AppManifest.from_json_file(extracted / "app.json")
    shipped = _shipped(pin.name)
    deleted_copy: dict[str, Any] | None = None
    frozen_servers: Any = None
    if shipped is None:
        current = _current_row(pin.name)
        page = current["legacyNav"]
        shipped_manifest = None
        deleted_copy = current.get(DELETED_COPY_KEY)
        if deleted_copy is None:
            raise SystemExit(
                f"{pin.name}: no shipped built-in and the row carries no {DELETED_COPY_KEY};"
                " print it with `adoption_pin.py freeze` and add it to the row"
            )
        baseline = deleted_copy
        frozen_servers = deleted_copy.get("mcpServers")
    else:
        page = (shipped[1].get("ui", {}).get("pages") or [{}])[0]
        shipped_manifest = AppManifest.from_json_file(shipped[0] / "app.json")
        baseline = freeze_grant_inputs(shipped[1])
    refusal = pinned_tree_refusal(
        pin,
        manifest,
        extracted,
        shipped_manifest=shipped_manifest,
        frozen_servers=frozen_servers,
    )
    if refusal:
        raise SystemExit(f"{pin.name}: the pinned tree is refused: {refusal}")
    sdk_refusal = _sdk_level_refusal(pin.name, pin.min_app_sdk_level, _seam_level_uses(extracted))
    if sdk_refusal:
        raise SystemExit(sdk_refusal)
    widening = widening_refusal(manifest, deleted_copy_baseline(baseline))
    if widening:
        copy = "shipped" if shipped is not None else "deleted"
        raise SystemExit(
            f"{pin.name}: the pinned tree declares more than the {copy} copy ({widening})"
        )
    row = {
        "name": pin.name,
        "repository": pin.repository,
        "commit": pin.commit,
        "version": manifest.version,
        "treeSha256": git_tree,
        "archiveSha256": archive_sha,
        "minAppSdkLevel": pin.min_app_sdk_level,
        "legacyNav": {"route": page.get("route", ""), "icon": page.get("icon", "")},
    }
    if deleted_copy is not None:
        row[DELETED_COPY_KEY] = deleted_copy
    # Read from the extracted tree whose digest is `treeSha256`: what the store's
    # trust card shows when a catalog row takes this pin.
    row[DISCLOSURE_KEY] = pin_disclosure(
        json.loads((extracted / "app.json").read_text(encoding="utf-8"))
    )
    current = _current_pin(pin.name)
    prefixes = pin.legacy_slot_key_prefixes or (
        current.legacy_slot_key_prefixes if current is not None else ()
    )
    if prefixes:
        row[LEGACY_SLOT_KEY_PREFIXES_KEY] = list(prefixes)
    entry_types = pin.legacy_log_entry_types or (
        current.legacy_log_entry_types if current is not None else ()
    )
    if entry_types:
        row[LEGACY_LOG_ENTRY_TYPES_KEY] = list(entry_types)
    return row


def _current_pin(name: str) -> AdoptionPin | None:
    """*name*'s current row, for the keys written by hand that a recompute carries.

    The legacy slot-key prefixes and log entry types are never measured, so a recompute
    at a new commit carries them from the row it replaces. A name with no row, or no
    readable table, has none.
    """
    try:
        document = json.loads(_PINS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parse_adoption_pins(document).get(name)


def _draft_pin(
    repository: str, commit: str, name: str, version: str, min_sdk_level: int
) -> AdoptionPin:
    row = {
        "name": name,
        "repository": repository,
        "commit": commit,
        "version": version,
        "treeSha256": "0" * 64,
        "archiveSha256": "0" * 64,
        "minAppSdkLevel": min_sdk_level,
        "legacyNav": {"route": "/x", "icon": "X"},
    }
    pins = parse_adoption_pins({"schemaVersion": 1, "pins": [row]})
    if name not in pins:
        raise SystemExit(
            "repository, commit or version has the wrong shape (see adoption-pins.json rules)"
        )
    return pins[name]


def _compute(repository: str, commit: str, min_sdk_level: int = 1) -> int:
    if not 1 <= min_sdk_level <= APP_SDK_LEVEL:
        raise SystemExit(
            f"--min-sdk-level must be between 1 and this build's App Kit level {APP_SDK_LEVEL}"
        )
    if not _REPOSITORY_RE.fullmatch(repository) or repository.endswith(".git"):
        raise SystemExit("repository must be https://github.com/<owner>/<repo>, without .git")
    if not _COMMIT_RE.fullmatch(commit):
        raise SystemExit("commit must be a full 40-character lowercase sha")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        probe = work / "probe"
        _clone(repository, commit, probe)
        raw = json.loads((probe / "app.json").read_text(encoding="utf-8"))
        # The probe stays for the TemporaryDirectory cleanup, which clears the
        # read-only bit git sets on its objects (a bare rmtree fails on Windows).
        draft = _draft_pin(repository, commit, raw["name"], raw["version"], min_sdk_level)
        row = _measure(draft, work)
    print(json.dumps(row, indent=2))
    return 0


def _ceiling(checkout: str) -> int:
    """Print, tool by tool, what an adopted host lists of *checkout*'s ``agentTools``.

    Offline: the checkout's ``app.json`` against the ceiling this build holds the app's
    adopted record to (``app_agent_tools.frozen_entries``: its wheel copy, else the
    block its pin row froze). ``frozen`` lists there at once with no grant; ``beyond``
    waits for the owner's approval on the app's page (``app_agent_tools.ceiling_entries``),
    and on a core older than that rule lists nowhere. A tool is frozen when its grant
    entry is one the ceiling declares, the identity the page and an update use. A beyond
    tool never lists when its name is reserved for another shipped app, and none of them
    does when the rest of the block could never list (a ``strictSession`` tool among
    them, or a namespace the wheel does not vouch for), as ``ToolApproval.approvable``
    counts. A pinned app with an empty ceiling is checked the same way.

    Exit 1 only for a completed comparison with a tool beyond, so a release knows its
    owners have tools to approve before the catalog row moves. Exit 2, before any count,
    when no comparison can run: the host would refuse the checkout's ``app.json`` (a
    link, a hardlink, too large: the host's own read,
    ``app_agent_tools.read_manifest_data_nolink``), the manifest or its block does not
    parse or validate, no pin row of this build names the app, or this build cannot
    verify a ceiling for it.
    """
    from dataclasses import replace

    from kiro_crew.apps.agent_tool_grants import tool_entry
    from kiro_crew.apps.app_agent_tools import (
        _rest_may_list,
        frozen_entries,
        read_manifest_data_nolink,
        shipped_tools,
    )
    from kiro_crew.apps.app_frame import process_backed
    from kiro_crew.apps.builtin_adoption_pins import adoption_pin
    from kiro_crew.apps.manifest import AppManifest
    from kiro_crew.hooks import FileTooLargeError
    from kiro_crew.platform_compat import is_link_or_junction

    def refused(reason: str) -> int:
        print(f"{checkout}: no comparison: {reason}", file=sys.stderr)
        return 2

    root = Path(checkout)
    try:
        if is_link_or_junction(root) or is_link_or_junction(root / "app.json"):
            raise ValueError("a link, which adoption refuses")
        raw = read_manifest_data_nolink(root.resolve())
    except (
        OSError,
        UnicodeError,
        ValueError,
        RecursionError,
        RuntimeError,
        FileTooLargeError,
    ) as exc:
        return refused(f"the host refuses this app.json: {exc}")
    try:
        manifest = AppManifest.from_dict(raw)
    except (TypeError, ValueError, RecursionError) as exc:
        return refused(f"app.json does not parse: {exc}")
    name, block = manifest.name, manifest.agentTools
    errors = manifest.validate(app_root=root.resolve()) + block.validate(
        name, process_backed(manifest)
    )
    if errors:
        return refused(f"{name}: the manifest does not validate: {'; '.join(errors)}")
    frozen = frozen_entries(name)
    if frozen is None:
        return refused(f"{name}: this build's ceiling for it cannot be verified")
    ceiling = [t for t in shipped_tools() if t.app == name]
    if adoption_pin(name) is None:
        # Only a pinned app is adopted: an unpinned one has no adopted host to compare.
        return refused(f"{name}: no pin row of this build names this app")
    taken = {t.name for t in shipped_tools() if t.app != name}
    digest = hashlib.sha256(json.dumps(raw.get("agentTools"), sort_keys=True).encode()).hexdigest()
    print(f"{name} {manifest.version}: agentTools sha256 {digest}")
    beyond = []
    for decl in block.tools:
        entry = tool_entry(block.route, decl)
        if entry not in frozen:
            beyond.append(decl)
        print(f"{'frozen' if entry in frozen else 'beyond'} {entry}")
    for gone in sorted({t.name for t in ceiling} - {t.name for t in block.tools}):
        print(f"absent {gone}")
    at_once = len(block.tools) - len(beyond)
    if beyond and not _rest_may_list(name, replace(block, tools=beyond)):
        never, waiting = len(beyond), 0
    else:
        never = sum(1 for d in beyond if d.name in taken)
        waiting = len(beyond) - never
    counts = [f"{at_once} list at once", f"{waiting} wait for the owner's approval"]
    if never:
        counts.append(
            f"{never} never list (a strictSession tool, another namespace or a reserved name)"
        )
    print(f"on an adopted host: {', '.join(counts)}")
    return 1 if beyond else 0


def _freeze(name: str) -> int:
    """Print *name*'s current row with the ``deletedCopy`` its wheel copy freezes."""
    row = {**_current_row(name), DELETED_COPY_KEY: _frozen_copy(name)}
    print(json.dumps(row, indent=2))
    return 0


#: What ends one row's check without ending the run, beside the ``SystemExit`` each of
#: the tool's own refusals raises: a clone or download that failed, a pinned tree the
#: gateway's archive reader refuses, and a pinned ``app.json`` that does not parse.
_ROW_FAILURES = (subprocess.SubprocessError, OSError, ValueError, fetch.AdoptionRefused)


def _row_failures(name: str, pin: AdoptionPin) -> list[str]:
    """Why *name*'s row fails ``verify``, one message each; ``[]`` when it passes.

    A refusal ends the row's check with the message ``compute`` would end on, so the
    caller goes on to the next row.
    """
    from kiro_crew.apps.manifest import AppManifest

    try:
        with tempfile.TemporaryDirectory() as tmp:
            row = _measure(pin, Path(tmp))
            pinned = AppManifest.from_json_file(Path(tmp) / _PINNED_TREE_DIR / "app.json")
        expected = {
            "version": pin.version,
            "treeSha256": pin.tree_sha256,
            "archiveSha256": pin.archive_sha256,
            "legacyNav": {"route": pin.legacy_route, "icon": pin.legacy_icon},
            # Carried from the row only while no wheel copy ships, so a row whose copy
            # ships and that carries one differs here.
            DELETED_COPY_KEY: json.loads(pin.deleted_copy) if pin.deleted_copy else None,
        }
        if pin.disclosure:
            # Optional: a row without it is never taken by a store row.
            expected[DISCLOSURE_KEY] = json.loads(pin.disclosure)
        actual = {key: row.get(key) for key in expected}
        if actual == expected and row.get(DELETED_COPY_KEY) is not None:
            # What the row froze must be the copy the deletion removed, no wider.
            actual[DELETED_COPY_KEY] = _frozen_deleted_copy(name)
    except SystemExit as exc:
        return [str(exc.code)]
    except _ROW_FAILURES as exc:
        return [f"{name}: {type(exc).__name__}: {exc}"]
    failures = []
    if actual != expected:
        failures.append(f"{name}: shipped {expected} but measured {actual}")
    # Only a row whose copy is gone: a shipped copy still serves a release that
    # refuses the pin.
    too_new = (
        _host_version_refusal(name, pinned.minKiroCrewVersion or "") if pin.deleted_copy else None
    )
    if too_new:
        failures.append(too_new)
    return failures


def _verify() -> int:
    """Check every row, report each one that fails, and return 1 if any did."""
    document = json.loads(_PINS_PATH.read_text(encoding="utf-8"))
    pins = parse_adoption_pins(document)
    table_valid = len(pins) == len(document.get("pins", []))
    if not table_valid:
        # The rows that do validate are still checked below.
        print("a row of the shipped pin file does not validate", file=sys.stderr)
    failed = []
    for name, pin in sorted(pins.items()):
        failures = _row_failures(name, pin)
        for message in failures:
            print(message, file=sys.stderr)
        if failures:
            failed.append(name)
        else:
            print(f"{name}: ok")
    if failed:
        print(f"{len(failed)} of {len(pins)} rows failed: {', '.join(failed)}", file=sys.stderr)
    return 0 if table_valid and not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    compute = sub.add_parser("compute")
    compute.add_argument("repository")
    compute.add_argument("commit")
    compute.add_argument(
        "--min-sdk-level",
        type=int,
        default=1,
        metavar="N",
        help="the row's minAppSdkLevel; required at or above the highest seam level the tree uses",
    )
    freeze = sub.add_parser("freeze")
    freeze.add_argument("name")
    sub.add_parser("verify")
    ceiling = sub.add_parser("ceiling")
    ceiling.add_argument("checkout", help="an app checkout whose app.json to compare")
    args = parser.parse_args(argv)
    if args.command == "compute":
        return _compute(args.repository, args.commit, args.min_sdk_level)
    if args.command == "freeze":
        return _freeze(args.name)
    if args.command == "ceiling":
        return _ceiling(args.checkout)
    return _verify()


if __name__ == "__main__":
    raise SystemExit(main())
