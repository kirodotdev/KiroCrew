"""Security event log rows: ``ctx.audit`` for code that holds no context."""

from __future__ import annotations

import os
from types import ModuleType

from kiro_crew.apps.audit_sdk import AuditSDK
from kiro_crew.apps.backend_sdk import _platform

#: The variable a spawned backend's app name arrives in (api-reference.md,
#: "Backend Environment Variables").
APP_NAME_ENV = "KIROCREW_APP_NAME"
#: The variable an app's own MCP server finds its data folder in (seam level 83,
#: api-reference.md, "MCP Server Environment Variables").
DATA_DIR_ENV = "KIROCREW_APP_DATA_DIR"


def spawned_app_name() -> str:
    """The app this process acts for: the ``KIROCREW_APP_NAME`` the gateway set, or ``""``.

    A spawned backend carries the name alone. An app's MCP server also carries
    ``KIROCREW_APP_DATA_DIR`` (seam level 83), and there the name counts only while that
    folder is the app's own data folder in this process's data home. A server whose data
    home is not the gateway's therefore acts for no app, as a process without the name
    does, instead of acting for the app in another data home. Creates nothing.
    """
    name = os.environ.get(APP_NAME_ENV, "").strip()
    folder = os.environ.get(DATA_DIR_ENV)
    if not name or folder is None:
        return name
    from kiro_crew.apps.manifest_names import is_app_dir_name
    from kiro_crew.config.paths import peek_data_home

    if not is_app_dir_name(name):
        return ""
    return name if _same_folder(folder, str(peek_data_home() / "apps" / name / "data")) else ""


def _same_folder(a: str, b: str, pathmod: ModuleType = os.path) -> bool:
    """Whether *a* and *b* spell one folder, compared as written: no link is followed."""
    return bool(pathmod.normcase(pathmod.abspath(a)) == pathmod.normcase(pathmod.abspath(b)))


def audit_log(app_name: str | None = None) -> AuditSDK:
    """The audit writer for *app_name*, or for this spawned backend's own app.

    The same writer ``ctx.audit`` is: ``record(operation, outcome, *, resources="",
    error="")`` appends one row to the gateway's append-only security event log,
    attributed ``app:<name>``, with the operation prefixed ``<name>.``, every field
    redacted downstream, and never raises. Without *app_name* the name is the
    ``KIROCREW_APP_NAME`` the gateway set when it spawned this process
    (:func:`spawned_app_name`). Attribution is cooperative, as it is for ``ctx.audit``:
    it says which app wrote the row, not proof of it.

    Raises ``LookupError`` when no name is given and :func:`spawned_app_name` is
    empty, so a writer that would attribute rows to nobody is refused when it is
    built rather than dropping every row silently. In a backend that booted no
    platform, building the writer resolves the context its rows are redacted under,
    the one boot would compose (seam level 21), and raises
    ``PlatformCompositionError`` where boot would refuse it.

    Its ``record_or_raise`` (seam level 17), the fail-closed form of ``record``,
    writes only under the name the gateway set: with no *app_name*, or with the same
    name as ``KIROCREW_APP_NAME``. A writer for any other *app_name* refuses it with
    ``LookupError``; an in-process backend uses ``ctx.audit.record_or_raise``. Its
    ``record_tool_invocation`` (seam level 92), the ``tool_invocation`` row for one call
    to the app's own MCP server, follows the same rule for every row: a writer for
    another name writes none, and refuses a critical one with ``LookupError``. In an
    MCP server whose data home is not the gateway's, :func:`spawned_app_name` is
    ``""``, so no writer there is gateway-named and no tool row is written.
    """
    spawned_as = spawned_app_name()
    name = (app_name if app_name is not None else spawned_as).strip()
    if not name:
        raise LookupError(
            f"no app name: pass app_name, or call this from a backend the gateway "
            f"spawned (it sets {APP_NAME_ENV})"
        )
    _platform.ensure_context()
    return AuditSDK(name, named_by_gateway=name == spawned_as)
