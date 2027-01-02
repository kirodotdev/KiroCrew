"""The KEYSTONE primary enable for computer use.

State lives in ``<config_dir>/computer_use.json`` — **not** in ``config.json``.
That is a security decision with a precedent in this repo: the denied-command
opt-out is deliberately kept off ``config.json`` BECAUSE it is a security
ceiling, and ``security.py`` records the reasoning. A primary enable for full
desktop observation plus input synthesis is the same class of control, so it
gets the same treatment.

The mechanics that make it un-flippable by the agent:

* the leaf is on ``security._CREW_SECRET_LEAVES``, so ``is_sensitive_path``
  blocks agent reads AND writes on the tool path, and
  ``is_sensitive_bash_command`` blocks the shell forms (``cat``, ``>``,
  ``tar -x`` into the trust root);
* the only writer is the dashboard PUT handler, which does not route through the
  agent tool gate;
* every read fails soft to ``{}`` → **DISABLED**. A missing, unreadable,
  truncated or hand-mangled file must never mean "enabled" — fail-safe for a
  gate whose open position hands out the operator's whole desktop.

Modeled on ``hooks.load_denied_commands_state()``, which has the identical
contract and the identical failure posture.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, fsync_dir, on_event_loop, text_bytes
from kiro_crew.computer_use.types import (
    STATE_FILE_NAME,
    STATE_KEY_DESKTOP_AGENT_SCREENSHOTS,
    STATE_KEY_ENABLED,
    STATE_KEY_KEEP_SCREEN_AWAKE,
    STATE_KEY_VIRTUAL_DESKTOP,
    PolicyConfig,
)
from kiro_crew.config import live as config_live
from kiro_crew.config import loader as config_loader
from kiro_crew.config import loosening_provenance
from kiro_crew.config.loader_document import _config_write_lock
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

# Owner-only: the file records a security decision, and its ``allowed_apps`` list
# names applications the operator automates — mildly sensitive on its own.
_STATE_FILE_MODE = 0o600

SaveListener = Callable[[dict], None]
_save_listeners: list[SaveListener] = []  # process-cache-ok: each entry is removed by its owner
_save_listeners_lock = threading.Lock()

#: The governance scope that turns desktop control on.
_GOVERNANCE_SCOPE = "capabilities.computer_use"

#: The governance scope that lets the owner keep the screen awake during a run.
_KEEP_SCREEN_AWAKE_SCOPE = "capabilities.keep_screen_awake"


def computer_use_state_path() -> Path:
    """Path to the keystone ``computer_use.json``.

    Delegates to ``config.loader.computer_use_state_path()`` when that helper is
    present so there is a single canonical definition (and so the suite's usual
    ``patch("kiro_crew.config.loader.…")`` redirection keeps working). The
    fallback computes the same path from ``config_dir()`` — resolved through the
    loader module attribute, not a direct import, so a test that patches
    ``config.loader.config_dir`` still redirects us.
    """
    dedicated = getattr(config_loader, "computer_use_state_path", None)
    if callable(dedicated):
        path = dedicated()
        return path if isinstance(path, Path) else Path(path)
    return config_loader.config_dir() / STATE_FILE_NAME


#: The unusable file version the last WARNING named: (path, problem, content digest).
#: The path is part of the key, so a read of another data home (each test's own
#: ``tmp_path``) never matches it; ``None`` after a usable or absent read, so the
#: next breakage is named again. An unreadable file has no bytes, so every
#: unreadable version of one path is one version here.
#: shortcut: unlocked, so two threads reading one new bad version may both warn;
#: add a lock if duplicate lines ever matter.
_warned_version: "tuple[str, str, bytes] | None" = None


def _read_state() -> "tuple[dict, str | None, tuple[str, str, bytes] | None]":
    """The keystone state, why a PRESENT file gave none, and that file version's key.

    The reason is fixed text naming the error type, never the file's contents.
    It and the key are ``None`` for an absent file and for a usable one.
    """
    path = None
    try:
        path = computer_use_state_path()
        # Where the namespace sandbox seals this file, serve the gateway-endorsed copy
        # when the on-disk bytes differ or the file is missing or unreadable, so a
        # direct in-sandbox rewrite or delete of ``enabled`` (or any key) is ignored;
        # the plain read off Linux. See loosening_provenance.
        eff = loosening_provenance.reconciled_bytes(loosening_provenance.LEAF_COMPUTER_USE, path)
    except Exception as exc:
        logger.debug("computer_use.json load failed; treating as disabled", exc_info=True)
        problem = f"could not be read ({type(exc).__name__})"
        return {}, problem, (str(path), problem, b"")
    if eff is None:
        return {}, None, None
    digest = hashlib.sha256(eff).digest()
    try:
        # One leading UTF-8 byte-order mark (a Windows editor's "UTF-8 with BOM") is
        # not content, as for denied_commands.json; anything else that fails stays off.
        raw = loads_user_json(eff.decode("utf-8"))
    except Exception as exc:
        logger.debug("computer_use.json load failed; treating as disabled", exc_info=True)
        problem = f"could not be parsed ({type(exc).__name__})"
        return {}, problem, (str(path), problem, digest)
    if not isinstance(raw, dict):
        problem = "is not a JSON object"
        return {}, problem, (str(path), problem, digest)
    return raw, None, None


def _problem_text(problem: str) -> str:
    return f"{STATE_FILE_NAME} {problem}; computer use stays off. Fix or re-save the file."


def load_state() -> dict:
    """Read the keystone state (fail-soft to ``{}``).

    Returns ``{}`` — which :func:`is_enabled` reads as DISABLED — when the file
    is absent, unreadable, not valid JSON, or not a JSON object. A corrupt
    ceiling file must not be interpreted generously. A file saved with one
    leading UTF-8 byte-order mark reads like the same file without it. A file
    that is present but unusable logs a WARNING naming the file and the error
    type, once per version of the file.
    """
    global _warned_version
    state, problem, version = _read_state()
    if problem is None:
        _warned_version = None
        return state
    if version != _warned_version:
        _warned_version = version
        logger.warning("%s", _problem_text(problem))
    return state


def load_state_for_report() -> "tuple[dict, str | None]":
    """One read of the keystone for ``kirocrew computer doctor``: the state
    :func:`load_state` would return, and why a present file gave none.

    The reason is ``None`` when the file is absent or usable. Never raises and logs
    no WARNING: the doctor prints the reason itself.
    """
    state, problem, _version = _read_state()
    return state, None if problem is None else _problem_text(problem)


def is_enabled(state: "dict | None" = None, *, audit_tool: str = "") -> bool:
    """True only when the keystone explicitly says ``enabled: true``.

    Strict identity against ``True`` rather than a truthiness test: a
    hand-edited ``"enabled": "false"`` (a truthy non-empty string) or
    ``"enabled": 1`` must not enable desktop control. The only spelling that
    enables the feature is a real JSON ``true``, which is what the dashboard
    writes.

    *state* lets a caller that already loaded the file avoid a second read
    inside one dispatch.

    The opt-in is ANDed with the ``computer_use`` governance key: a policy that
    pins it off keeps the feature off, and an LTS build is off until a
    policy turns it on (RFC D3; :func:`locked_by_policy`).
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_ENABLED) is True and not locked_by_policy(audit_tool=audit_tool)


def locked_by_policy(*, audit_tool: str = "") -> bool:
    """True when governance keeps desktop control off whatever the opt-in says.

    *audit_tool*, from an enforcement call, writes the decision to SEL.
    """
    from kiro_crew.edition_locks import policy_permits

    return not policy_permits(_GOVERNANCE_SCOPE, audit_tool=audit_tool)


def locked_by_edition() -> bool:
    """True when this build keeps desktop control off and no policy term can turn it on."""
    from kiro_crew.edition_locks import locked_by_edition as scope_locked_by_edition

    return scope_locked_by_edition(_GOVERNANCE_SCOPE)


def keep_screen_awake(state: "dict | None" = None, *, audit_tool: str = "") -> bool:
    """Whether the owner turned on keeping the screen awake while Computer Use acts.

    Kept in the keystone (not ``config.json``) because the hold also keeps the
    screen saver and its lock from starting on macOS and Windows, which is the
    owner's call, not the agent's. Only a real JSON ``true`` turns it on, and a
    policy that pins ``capabilities.keep_screen_awake`` off keeps it off
    (:func:`keep_screen_awake_locked_by_policy`).
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_KEEP_SCREEN_AWAKE) is True and not keep_screen_awake_locked_by_policy(
        audit_tool=audit_tool
    )


def virtual_desktop(state: "dict | None" = None) -> bool:
    """Whether the owner turned on the private desktop of a Linux gateway with no screen.

    Kept in the keystone (not ``config.json``) because the apps Computer Use opens on
    that desktop run outside the agent's sandbox, which is the owner's call, not the
    agent's. Only a real JSON ``true`` turns it on; the Start and Stop setup actions
    are its only writers, and the config PUT refuses the key.
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_VIRTUAL_DESKTOP) is True


def desktop_agent_screenshots() -> bool:
    """Whether the owner let the desktop agent's ``computer_*`` results carry screenshots.

    Kept in the keystone (not ``config.json``) because it decides whether pixels of the
    operator's screen reach the model for a chat the desktop agent runs, which is the
    owner's call, not the agent's. On unless the owner turned it off
    (:func:`desktop_agent_screenshots_choice`). Never raises.
    """
    return desktop_agent_screenshots_choice() is not False


def desktop_agent_screenshots_choice() -> "bool | None":
    """What the owner chose there, in one read, or ``None``: on because they never touched it.

    Only their switch writes the leaf, so an absent one was never touched. A leaf that is there
    and is anything but a JSON ``true``, and a file that cannot be read, are ``False``. Never
    raises.
    """
    try:
        data, problem = load_state_for_report()
        if problem is not None:
            return False
        if STATE_KEY_DESKTOP_AGENT_SCREENSHOTS not in data:
            return None
        return data[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS] is True
    except Exception:
        logger.debug("desktop agent screenshot switch read failed", exc_info=True)
        return False


def keep_screen_awake_locked_by_policy(*, audit_tool: str = "") -> bool:
    """True when governance forbids keeping the screen awake whatever the owner chose.

    *audit_tool*, from an enforcement call, writes the decision to SEL.
    """
    from kiro_crew.edition_locks import policy_permits

    return not policy_permits(_KEEP_SCREEN_AWAKE_SCOPE, audit_tool=audit_tool)


def load_policy_config(state: "dict | None" = None) -> PolicyConfig:
    """Operator target policy (allow-list / extra denials) from the keystone.

    Raises :class:`PolicyStateError` for ONE case: a present-but-malformed
    ``allowed_apps``. Everything else is coerced, because an empty
    ``extra_denied_apps`` only means "no extra denials" (fail-closed on its own),
    while an empty ``allowed_apps`` means "every app that is not denied" — so
    silently coercing a malformed allow-list would convert an operator's
    restriction into no restriction at all. The dispatcher catches this and refuses
    the action naming the file; refusing is the safe direction for a value that was
    clearly INTENDED to narrow something.

    Note that an ABSENT ``allowed_apps`` is still the documented "no allow-list"
    case and is not an error.
    """
    keystone = PolicyConfig.from_state(load_state() if state is None else state)
    return dataclasses.replace(keystone, bot_name=dashboard_bot_name())


def dashboard_bot_name() -> str:
    """The ``dashboard.bot_name`` in force, as the branding route serves it; ``""`` if unset."""
    cfg = config_live.snapshot() or config_loader.KiroCrewConfig.load()
    name = cfg.dashboard.bot_name
    return name if isinstance(name, str) else ""


def save_state(state: dict, *, resolving_pending: bool = False) -> None:
    """Write the keystone state atomically, owner-only.

    Callers must pass the COMPLETE object (read-modify-write): this replaces the
    file wholesale, and the dashboard handler is responsible for refusing to
    mutate a corrupt file rather than clobbering it — resetting a populated but
    unparseable ceiling to defaults would be a silent security downgrade.

    Raises on failure (``OSError``) so the HTTP handler can report a real error;
    the read path is the only fail-soft direction here. A save while the file has a
    change made outside Kiro Crew pending raises ``PendingEditBlocksSave``, except
    from the owner's Apply or Discard (*resolving_pending*).
    """
    if not isinstance(state, dict):
        raise ValueError("computer_use.json state must be a dict")
    path = computer_use_state_path()
    payload: dict[str, Any] = dict(state)
    text = text_bytes(json.dumps(payload, indent=2) + "\n")
    # Endorse these exact bytes BEFORE the rename publishes them, so load_state honours
    # the enabled switch it just saved and drops one written directly inside a sandbox
    # (the per-file read-only bind stops covering this file after a rename), and
    # nothing landed on the name around the rename is endorsed. The same bytes are
    # published, so the copy equals the file on every platform. Under the file's sidecar
    # lock, so a gateway starting beside this save (the CLI) does not take it for one that
    # was interrupted (loosening_provenance.adopt_interrupted_save). Beside *path* itself,
    # never a link's target: the rename replaces the link.
    with _config_write_lock(path):
        with loosening_provenance.endorsing(
            loosening_provenance.LEAF_COMPUTER_USE, text, resolving_pending=resolving_pending
        ):
            # Synced, folder included, before the save's in-flight note is removed: a
            # rename lost in a crash would bring back the older state beside no note.
            durable = not on_event_loop()
            atomic_write(path, text, fsync=durable, mode=_STATE_FILE_MODE)
            if durable:
                fsync_dir(path.parent, best_effort=True)
    with _save_listeners_lock:
        listeners = list(_save_listeners)
    for listener in listeners:
        try:
            listener(dict(payload))
        except Exception:  # noqa: BLE001 -- a listener never fails the save it follows
            logger.warning("computer_use.json save listener failed", exc_info=True)


def add_save_listener(listener: SaveListener) -> Callable[[], None]:
    """Call *listener* with a copy of the state after each :func:`save_state` that wrote.

    It runs on the saving thread, after the file is published, so it must not block;
    an exception it raises is logged and never reaches the save. Returns the
    unregister callable, which removes this exact listener only.
    """
    with _save_listeners_lock:
        _save_listeners.append(listener)

    def _remove() -> None:
        with _save_listeners_lock:
            for index, present in enumerate(_save_listeners):
                if present is listener:
                    del _save_listeners[index]
                    return

    return _remove
