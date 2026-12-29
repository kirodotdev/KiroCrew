"""``kirocrew models [NAME] [--json]``: the model names ``--model`` accepts.

The list is the running gateway's own ``GET /api/models`` answer, the one the
dashboard picker shows: the configured backend's catalog with its cache and
entitlement narrowing. The CLI reads it through the same owner-verified secret
send as ``kirocrew spawn`` (``cli_commands_gateway_api._gateway_send``), so it
never spawns ``kiro-cli`` itself and never forks a second copy of that logic.

With no NAME it prints each model's exact ``--model`` string, its label and a
default marker. With NAME it says whether the name is in the list and, when it
is not, the closest names. ``--json`` prints the same data for scripts. A
degraded gateway answer (signed out, list unavailable) is reported with the
gateway's own message and exits 1, as the picker shows its notice. A cold
answer (``auto`` alone marked ``"cold": true`` until a session records the
account's list) is reported the same way: that row is not the account's list,
so no name is judged against it, as the picker keeps a pinned name while cold.

shortcut: the gateway serves a cached list without saying how old it is, so this
command cannot flag a stale list; add an age field to ``/api/models`` when a
reader needs it.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
import urllib.error
import urllib.request

from kiro_crew.cli_commands_gateway_api import (
    _client_port,
    _gateway_send,
    _internal_secret,
    _peer_refusal,
)
from kiro_crew.loopback_http import loopback_url_host
from kiro_crew.terminal_safe import safe_terminal_line

# The ``code`` values ``/api/models`` puts on a 503: signed out (kiro-cli, or the
# bundled KAS engine), and the degraded answers a retry can clear. Any other code
# (a missing bundle, no sandbox) is printed without inviting a retry.
_SIGNED_OUT_CODES = frozenset({"kiro_prerequisite_required", "kas_bundle_sign_in_required"})
_RETRYABLE_CODES = frozenset({"model_list_unavailable", "model_list_revalidating"})
# Only a route that starts no probe marks its answer cold, so the list fills
# when a session starts, not by waiting.
_NOT_RECORDED = "model list not recorded yet for this account; start a chat, then try again"
_AUTO = "auto"
# The description ``/api/models`` gives a configured default it adds itself.
_ADDED_DEFAULT = "Configured default"


def configured_default() -> str:
    """The configured ``agent.model``, with unset and ``default`` read as ``auto``."""
    from kiro_crew.config import KiroCrewConfig

    try:
        model = str(getattr(KiroCrewConfig.load().agent, "model", "") or "").strip()
    except Exception:
        model = ""
    return _AUTO if model.lower() in ("", "default", _AUTO) else model


def model_rows(payload: object, default: str) -> list[dict[str, object]]:
    """The ``/api/models`` rows as ``{name, label, description, default}``.

    A row without a string ``model_name`` names nothing ``--model`` could take,
    so it is dropped.
    """
    rows: list[dict[str, object]] = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        name = row.get("model_name")
        if not isinstance(name, str) or not name.strip():
            continue
        label = row.get("display_name")
        description = row.get("description")
        rows.append(
            {
                "name": name,
                "label": label if isinstance(label, str) and label else name,
                "description": description if isinstance(description, str) else "",
                "default": name == default,
            }
        )
    return rows


def check_name(name: str, names: list[str]) -> tuple[bool, list[str]]:
    """Whether *name* is a listed model, and if not up to three closest names.

    ``auto`` is always accepted: it is the configured default's own spelling and
    means "let the backend pick". Closeness ignores case, so ``Claude-Sonnet``
    still suggests ``claude-sonnet``.
    """
    if name in names or name.strip().lower() == _AUTO:
        return True, []
    by_fold = {n.lower(): n for n in names}
    close = difflib.get_close_matches(name.lower(), list(by_fold), n=3, cutoff=0.5)
    return False, [by_fold[c] for c in close]


def _marked_cold(payload: object) -> bool:
    """Whether any ``/api/models`` row carries ``"cold": true``, as the picker reads it.

    The mark is on the lone ``auto`` row ``models_kas_bundle._cold_response``
    serves while no session has recorded the signed-in account's list.
    """
    return isinstance(payload, list) and any(
        isinstance(row, dict) and row.get("cold") is True for row in payload
    )


def _fetch(port: int) -> tuple[object | None, str]:
    """GET ``/api/models`` from the gateway: ``(payload, "")`` or ``(None, error)``."""
    req = urllib.request.Request(
        f"http://{loopback_url_host(port)}:{port}/api/models",
        headers={"X-Internal-Secret": _internal_secret(port)},
    )
    try:
        # The gateway answers a cold catalog within its own 10 s bound.
        with _gateway_send(req, port, 20, "cli_models_list") as resp:
            payload = json.loads(resp.read())
        if _marked_cold(payload):
            return None, _NOT_RECORDED
        return payload, ""
    except _peer_refusal() as exc:
        return None, f"gateway ownership not verified: {exc}"
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        message = str(body.get("error") or f"{exc.code} {exc.reason}")
        code = body.get("code")
        if code in _SIGNED_OUT_CODES:
            return None, f"the backend is signed out: {message}"
        if code in _RETRYABLE_CODES:
            return None, f"model list unavailable: {message}; try again in a moment"
        return None, f"model list unavailable: {message}"
    except (urllib.error.URLError, OSError) as exc:
        from kiro_crew.loopback_http import deadline_expired

        if deadline_expired(exc):
            return None, f"gateway on port {port} is up but did not answer in time; try again"
        return None, f"gateway not running (cannot reach dashboard on port {port})"
    except ValueError:
        return None, "gateway returned an unreadable answer"


def unoffered_model_error(name: str) -> str:
    """Why *name* is not a ``--model`` the running gateway offers, or ``""``.

    The text is what ``kirocrew models NAME`` prints, as one line, plus a pointer
    to ``kirocrew models``. ``""`` judges nothing: the list could not be read (no
    gateway, signed out, ownership not verified), it is empty, or it holds only
    ``auto``, which the session's own pin guard does not trust as the account's
    list either (``session_handle_model_selection.set_model``), and the configured
    default the gateway adds itself while the backend has advertised no list
    (Strands never does; the others until their first session).
    """
    payload, error = _fetch(_client_port(None))
    if payload is None or error:
        return ""
    rows = model_rows(payload, "")
    names = [str(r["name"]) for r in rows]
    if not any(
        str(r["name"]).strip().lower() != _AUTO and r["description"] != _ADDED_DEFAULT for r in rows
    ):
        return ""
    valid, closest = check_name(name, names)
    return "" if valid or _session_would_run(name, names) else unoffered_text(name, closest)


def _session_would_run(name: str, names: list[str]) -> bool:
    """Whether a session would run *name* as one of the listed *names*.

    Both sides are first taken to the id a session is sent
    (``KiroCrewConfig.acp_effective_model``: ``opus-4.8-1m`` is sent to kiro as
    ``claude-opus-4.8``), then folded the way ``AcpSessionProvider.set_model``
    accepts an explicit pick (another letter case, the catalog spelling, the
    bare half of a pair-id harness's ``<model>[<effort>]`` rows), so a name the
    session would run is not refused.
    """
    from kiro_crew.agent_sdk.drivers.acp import resolve_pin_spelling_on
    from kiro_crew.config import KiroCrewConfig

    try:
        cfg = KiroCrewConfig.load()
    except Exception:
        return bool(resolve_pin_spelling_on(name, names, backend=""))
    backend = str(cfg.agent.acp_backend or "")

    def sent(model: str) -> str:
        return cfg.acp_effective_model(None, model, global_model="") or model

    return bool(
        resolve_pin_spelling_on(name, names, backend=backend)
        or resolve_pin_spelling_on(sent(name), [sent(n) for n in names], backend=backend)
    )


def unoffered_text(name: str, closest: list[str] | None = None) -> str:
    """The one-line refusal for a ``--model`` the backend does not offer."""
    text = f"{safe_terminal_line(name)} is not a model this backend offers"
    if closest:
        text += " (closest: " + ", ".join(safe_terminal_line(c) for c in closest) + ")"
    return text + "; run `kirocrew models` to list the names it offers"


def _models(args: argparse.Namespace) -> int:
    """Run ``kirocrew models``; returns the process exit code."""
    as_json = bool(getattr(args, "json", False))
    payload, error = _fetch(_client_port(getattr(args, "port", None)))
    if payload is None:
        if as_json:
            print(json.dumps({"error": error}))
        else:
            print(f"Error: {error}", file=sys.stderr)
        return 1
    default = configured_default()
    rows = model_rows(payload, default)
    name = getattr(args, "name", None)
    if name is not None:
        valid, closest = check_name(name, [str(r["name"]) for r in rows])
        if as_json:
            print(json.dumps({"name": name, "valid": valid, "closest": closest}))
        elif valid:
            print(f"{safe_terminal_line(name)} is a valid --model name")
        else:
            print(f"{safe_terminal_line(name)} is not a model this backend offers")
            if closest:
                print("Closest: " + ", ".join(safe_terminal_line(c) for c in closest))
        return 0 if valid else 1
    if as_json:
        print(json.dumps({"default": default, "models": rows}))
        return 0
    if not rows:
        print("No models listed.")
        return 0
    width = max(len(safe_terminal_line(str(r["name"]))) for r in rows)
    for r in rows:
        shown = safe_terminal_line(str(r["name"]))
        mark = "*" if r["default"] else " "
        # The label is shown only when it says more than the name itself.
        label = safe_terminal_line(str(r["label"]))
        extra = safe_terminal_line(str(r["description"]))
        line = f"{mark} {shown.ljust(width)}  {label if label != shown else ''}".rstrip()
        print(f"{line}  ({extra})" if extra else line)
    if not any(r["default"] for r in rows):
        print(f"\nConfigured default {safe_terminal_line(default)} is not in this list.")
    else:
        print("\n* configured default")
    return 0
