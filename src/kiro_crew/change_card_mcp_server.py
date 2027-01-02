"""The ``mcp.server`` change card: add, change or remove one server on the MCP page.

Raised only by ``request_server`` (``dashboard.handlers.request_server_page``), never
by ``propose_change``: an agent cannot write the MCP registries
(the "agents ask before changing gateway-trusted files" entry in docs/decisions/),
so this card is how it asks. The card shows the server's name and the real
difference of its entry; the person's Apply is the only thing that writes it.

The apply reuses the MCP page's own routes, so the card writes exactly what the
page would: ``POST /api/mcp/custom`` to add, ``PUT /api/mcp/custom/{name}`` to
change, ``POST /api/mcp/apply`` with ``uninstall`` to remove (every file, kiro-cli's
``~/.kiro/settings/mcp.json`` included). An add with ``target`` ``kiro-cli`` also turns
the page's kiro-cli toggle on (``kiroGlobal``), and the card names that file. An add with
``target`` ``project`` writes only the chat folder's own MCP file
(``POST /api/mcp/project-file``), and the card names that file. With **Use in open chats now** checked
(``use_now``, the default), ``POST /api/sessions/restart`` follows, so open chats
load the change now; unchecked, new chats get it and open chats keep what they
started with unless Apply shares the server or stops sharing it, which resets the open
chats that need that change when idle.

This module is pure: it validates the card's parameters and builds its preview
from the snapshot the dashboard reader takes. It has no Undo
(``change_card_catalog_plans.offers_no_undo``): the store keeps no revision a
reverse write could bind to.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shlex
import string
import urllib.parse
from collections.abc import Iterable
from typing import Any

# The catalog's helpers are imported where they are used: ``change_card_catalog_kinds``
# imports this module to build its kind table, so a module-level import back would
# close a cycle.

KIND_MCP_SERVER = "mcp.server"

ACTION_ADD = "add"
ACTION_CHANGE = "change"
ACTION_REMOVE = "remove"
ACTIONS = (ACTION_ADD, ACTION_CHANGE, ACTION_REMOVE)

#: The card's options the person can set before Apply (``KindDef.editable``):
#: restart open chats, and share this server with other chats and Bots.
OPTION_USE_NOW = "use_now"
OPTION_SHARE = "share"
EDITABLE = (OPTION_USE_NOW, OPTION_SHARE)
#: The asking agent's claim: does the server read or write the chat's folder?
#: Required on an add with an entry and on a change. Not editable on the card.
PARAM_USES_CHAT_FOLDER = "uses_chat_folder"
#: Where an added server goes besides the MCP page's store (``PARAM_TARGET``): kiro-cli's
#: own user registry, which kiro-cli and other Kiro tools read too. Add only.
PARAM_TARGET = "target"
TARGET_CREW = "crew"
TARGET_KIRO_CLI = "kiro-cli"
#: The chat's own folder: the project MCP file its harness reads
#: (``project_mcp_files``), and only that file. Add only.
TARGET_PROJECT = "project"
TARGETS = (TARGET_CREW, TARGET_KIRO_CLI, TARGET_PROJECT)
#: The card row that names the second file an add to kiro-cli writes.
KIRO_CLI_FILE_ROW = {"label": "Also written to", "after": "~/.kiro/settings/mcp.json"}
#: Where a ``project`` add writes. The gateway fills both from the asking chat's live
#: session (``request_server_page.request_page_change``), so the agent never picks
#: them; the card shows the file, so the person approves the exact path.
PARAM_PROJECT_FOLDER = "project_folder"
PARAM_PROJECT_FILE = "project_file"
#: The route a ``project`` add applies through.
PROJECT_FILE_ROUTE = "/api/mcp/project-file"
#: ``mcp_gateway.cwd_use`` answers (``config.integration_sections``).
CWD_USES = "uses_cwd"
CWD_NOT_USED = "not_used"
#: The change row that carries the sharing offer to the card's option, not drawn
#: as a change line: ``after`` is whether sharing is on for the server after Apply.
#: Present only for a server that is safe to share (:func:`safe_to_share`).
SHARE_OFFER_FIELD = "share_offer"

#: The change row that shows an Apply stops sharing a server. Drawn as an ordinary
#: change line, unlike the offer row, so no unshare step is hidden from the person.
SHARING_OFF_ROW = {"label": "Sharing", "before": "On", "after": "Off"}
#: The row for a server that was not shared and stays per chat. Its step records
#: that off, so the gateway's auto-share (``mcp_gateway.auto_share``) keeps it.
SHARING_KEPT_OFF_ROW = {"label": "Sharing", "after": "Off"}
#: Placeholders that stand for the chat's folder in an arg or env value.
_FOLDER_PLACEHOLDERS = (
    "${workspacefolder}",
    "${workspaceroot}",
    "${pwd}",
    "$pwd",
    "${cwd}",
    "${projectdir}",
    "${project_dir}",
)


def _names_the_chat_folder(value: str, *, filter_value: bool = False) -> bool:
    """Whether one arg or env value points at the folder the server runs in."""
    text = value.strip()
    if text.startswith("-") and "=" in text:
        text = text.split("=", 1)[1].strip()
    low = text.lower()
    if text in (".", "..", "~") or text.startswith(("./", "../", ".\\", "..\\")):
        return True
    if any(p in low for p in _FOLDER_PLACEHOLDERS):
        return True
    # A JSON array or object (an argv list, an options map) is not a path. The
    # strings it holds can be, so each one is read by this same rule. A value
    # past the size bound is not parsed and keeps the path rule below.
    if text.startswith(("[", "{")) and len(text) <= _JSON_VALUE_MAX_CHARS:
        leaves = _json_string_leaves(text)
        if leaves is not None:
            return any(_names_the_chat_folder(leaf) for leaf in leaves)
    # A bare relative path (``src``, ``data/db.sqlite``) resolves against the folder.
    # A package spec (``@scope/pkg``, ``pkg@1.2``), a flag, a URL or an absolute path
    # does not.
    if not text or text.startswith(("-", "@", "/", "~/", "$")) or "://" in text:
        return False
    if len(text) > 2 and text[1] == ":":  # a Windows drive path
        return False
    if _is_time_zone_name(text):
        # ``America/Chicago`` has a slash and names a zone, not a folder entry.
        return False
    if filter_value and not re.search(r"\s", text):
        unescaped = re.sub(r"\\.", "_", text)
        # A leading ! or ] belongs to the class. Beyond the last ] no class can
        # close, and searching a long run of [ there would take quadratic time.
        if re.search(r"[*?]", unescaped) or re.search(
            r"\[(?>!?\]?)[^]]*\]", unescaped[: unescaped.rfind("]") + 1]
        ):
            return False
    return "@" not in text and ("/" in text or low.endswith((".js", ".mjs", ".cjs", ".ts", ".py")))


#: The longest arg or env value read as JSON. An argv list or an options map is
#: far shorter; each string in a parsed value is tested, and this runs where a
#: card is built, so the work one value can cause is bounded here.
_JSON_VALUE_MAX_CHARS = 8192


def _json_string_leaves(text: str) -> list[str] | None:
    """The strings a JSON array or object holds, or None when *text* is not JSON.

    Object keys are included: a key can be a path too (a mount map), and a key
    that is a plain name does not match the path rule. Text nested too deep to
    parse is not read as JSON: the caller then keeps the path rule for it.
    """
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return None
    leaves: list[str] = []
    pending: list[Any] = [parsed]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            leaves.append(item)
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
    return leaves


#: An IANA time zone name: one of the fixed top-level areas, then a location, as
#: in ``America/Chicago`` or ``America/Argentina/Buenos_Aires``. Matched in memory,
#: since this runs on the event loop when a card is built.
_TIME_ZONE_NAME = re.compile(
    r"(?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)"
    r"(?:/[A-Za-z][A-Za-z0-9_+\-]*){1,2}"
)


def _is_time_zone_name(text: str) -> bool:
    """Whether *text* has the shape of an IANA time zone name (``Europe/Paris``)."""
    return _TIME_ZONE_NAME.fullmatch(text) is not None


def detects_chat_folder(name: str, entry: dict[str, Any] | None) -> bool:
    """Kiro Crew's own reading: does this server read or write the chat's folder?

    True when an arg or env value is ``.``, a relative path or a folder placeholder
    (``${workspaceFolder}``, ``${PWD}`` and the like), or when the command itself is
    a path relative to the folder (``./scripts/server``): a shared backend runs in
    one fixed folder, where it is not found. A bare executable name (``npx``) is
    looked up on ``PATH`` and says nothing about the folder. An IANA time zone name
    (``America/Chicago``) has a slash but is not a path. Only a single-token glob
    passed to a flag whose name contains ``filter`` (case-insensitive) is exempt:
    ``--filter foo/*`` and ``--filter=foo/*``. Explicit relative roots and folder
    placeholders still win. Other arguments and all env values keep the path rule.
    A value that is a JSON array or object (an argv list such as
    ``["/usr/bin/python3", "-m", "pkg.helper"]``) is read by the strings it holds,
    object keys included, each by the same rule, so only a relative path inside
    it counts. A value too long to be such a list keeps the path rule.
    The one shell script read word by word is ``sh`` or ``dash`` running
    ``-c 'exec <fixed path> ...'`` (:func:`_sh_execs_a_fixed_path`). The server's
    name and package are not read: a name says nothing certain about the folder. A
    remote server (``url``) runs no process here, so it has no folder to read.
    Anything this cannot read is treated as using the folder.
    """
    if not isinstance(entry, dict):
        return True
    if entry.get("url"):
        return False
    args = entry.get("args") or []
    env = entry.get("env") or {}
    if not isinstance(args, list) or not isinstance(env, dict):
        return True
    if _command_is_folder_relative(entry.get("command")):
        return True
    if _sh_execs_a_fixed_path(entry):
        return any(_names_the_chat_folder(str(v)) for v in env.values())
    options = True
    next_is_filter_value = False
    for arg in args:
        text = str(arg)
        if text == "--":
            options = False
        flag, equals, _ = text.partition("=")
        is_flag = options and flag.startswith("-")
        is_filter = is_flag and "filter" in flag.lower() and not re.search(r"\s", flag)
        filter_value = (is_filter and bool(equals)) if is_flag else next_is_filter_value
        if _names_the_chat_folder(text, filter_value=filter_value):
            return True
        next_is_filter_value = is_filter and not equals
    return any(_names_the_chat_folder(str(v)) for v in env.values())


#: Shells that read no startup file for a ``-c`` script; ``bash`` and ``zsh`` can.
_PLAIN_SHELLS = ("sh", "dash")
#: Path starts that resolve to the same place from every folder.
_FIXED_PATH_STARTS = ("/", "~/", "$HOME/", "${HOME}/")
#: Characters a POSIX shell neither expands, globs, quotes nor splits into a second command.
_INERT = frozenset(string.ascii_letters + string.digits + "._/+-= ")


def _sh_execs_a_fixed_path(entry: dict[str, Any]) -> bool:
    """Whether *entry* is ``sh``/``dash`` ``-c 'exec <fixed path> [words]'`` and nothing else.

    That script runs what a direct launch of the path runs, so it names no folder
    unless one of its words does. The path is either the whole quoted rest of the
    script, or unquoted and followed by plain words. Any other script keeps the
    usual path rule.
    """
    command, args = entry.get("command"), entry.get("args")
    if not isinstance(command, str) or os.path.basename(command.strip()) not in _PLAIN_SHELLS:
        return False
    if not isinstance(args, list) or len(args) != 2 or args[0] != "-c":
        return False
    # The server's own env could move ``$HOME`` and ``~`` or name a startup file.
    if {"HOME", "ENV", "BASH_ENV"} & set(entry.get("env") or {}):
        return False
    script = str(args[1])
    if not script.startswith("exec "):
        return False
    rest = script[len("exec ") :]
    quoted = len(rest) > 1 and rest[0] == rest[-1] == '"'
    body = rest[1:-1] if quoted else rest
    start = next((s for s in _FIXED_PATH_STARTS if body.startswith(s)), None)
    if start is None or (quoted and start == "~/"):  # a quoted ``~`` is not expanded
        return False
    tail = body[len(start) :]
    if not set(tail) <= _INERT or (quoted and " " in tail):
        return False
    return not any(_names_the_chat_folder(word) for word in body.split()[1:])


def _command_is_folder_relative(command: Any) -> bool:
    """Whether *command* is a path resolved against the folder it runs in.

    A path with a separator that is neither absolute nor home- or variable-based.
    A bare name is looked up on ``PATH``, so it is not.
    """
    if not isinstance(command, str):
        return False
    text = command.strip()
    if not text or ("/" not in text and "\\" not in text):
        return False
    if text.startswith(("/", "\\", "~", "$")) or (len(text) > 2 and text[1] == ":"):
        return False
    return "://" not in text


#: Why :func:`share_refusal` keeps a server per-chat. Only
#: :data:`REFUSED_USES_FOLDER` says anything about the chat's folder.
REFUSED_NOT_LOCAL = "not_local"
REFUSED_USES_FOLDER = "uses_folder"
REFUSED_NO_CLAIM = "no_claim"
REFUSED_DECLARED_ELSEWHERE = "declared_elsewhere"


def share_refusal(
    p: dict[str, Any], entry: dict[str, Any] | None, snapshot: dict[str, Any]
) -> str | None:
    """Why this server may not run as one copy for all chats, or None when it may.

    It may only when nothing says it uses the chat's folder: the asking agent says
    it does not, Kiro Crew's own reading (:func:`detects_chat_folder`) finds no
    sign, no earlier answer recorded that it does, and it runs a local process (a
    remote server has no launch to share). Another declaration of the name also
    keeps it per-chat: this card approves only the entry it writes. The folder
    signals are checked before that one, so :data:`REFUSED_USES_FOLDER` is returned
    whenever any of them is present.
    """
    if not isinstance(entry, dict) or not entry.get("command") or entry.get("url"):
        return REFUSED_NOT_LOCAL
    claim = p.get(PARAM_USES_CHAT_FOLDER)
    if claim is True or snapshot.get("cwd_use") == CWD_USES:
        return REFUSED_USES_FOLDER
    if detects_chat_folder(p["server"], entry):
        return REFUSED_USES_FOLDER
    if claim is not False:
        return REFUSED_NO_CLAIM
    if snapshot.get("share_exclusive") is not True:
        return REFUSED_DECLARED_ELSEWHERE
    return None


def safe_to_share(
    p: dict[str, Any], entry: dict[str, Any] | None, snapshot: dict[str, Any]
) -> bool:
    """Whether this server may run as one copy for all chats (:func:`share_refusal`)."""
    return share_refusal(p, entry, snapshot) is None


_TITLES = {
    ACTION_ADD: "Add server: {name}",
    ACTION_CHANGE: "Change server: {name}",
    ACTION_REMOVE: "Remove server: {name}",
}


def params_schema() -> dict[str, Any]:
    """The card's ``params`` schema, as ``list_change_kinds`` would show it."""
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(ACTIONS)},
            "server": {"type": "string"},
            "entry": {"type": "object"},
            OPTION_USE_NOW: {"type": "boolean"},
            OPTION_SHARE: {"type": "boolean"},
            PARAM_USES_CHAT_FOLDER: {"type": "boolean"},
            PARAM_TARGET: {"type": "string", "enum": list(TARGETS)},
            PARAM_PROJECT_FOLDER: {"type": "string"},
            PARAM_PROJECT_FILE: {"type": "string"},
        },
        "required": ["action", "server"],
        "additionalProperties": False,
    }


def clean_params(p: dict[str, Any]) -> dict[str, Any]:
    """Normalize the card's parameters. Raises ``CardCatalogError``."""
    from kiro_crew.change_card_catalog_kinds import _clean_bool, _fail, _only
    from kiro_crew.change_card_catalog_params import _check_mcp_spec_shapes, valid_mcp_name

    _only(
        p,
        {"action", "server", "entry", OPTION_USE_NOW, OPTION_SHARE, PARAM_USES_CHAT_FOLDER}
        | {PARAM_TARGET, PARAM_PROJECT_FOLDER, PARAM_PROJECT_FILE},
    )
    action = p.get("action")
    if action not in ACTIONS:
        raise _fail("invalid_param", "'action' must be add, change or remove")
    server = p.get("server")
    if not isinstance(server, str) or not valid_mcp_name(server):
        raise _fail("invalid_param", "invalid MCP server name")
    out: dict[str, Any] = {"action": action, "server": server}
    target = p.get(PARAM_TARGET, TARGET_CREW)
    if target not in TARGETS:
        raise _fail("invalid_param", "'target' must be crew, kiro-cli or project")
    if target != TARGET_CREW and action != ACTION_ADD:
        raise _fail("invalid_param", "'target' is only for adding a server")
    if target != TARGET_CREW:
        out[PARAM_TARGET] = target
    if target == TARGET_PROJECT:
        out.update(_clean_project_place(p))
    elif PARAM_PROJECT_FOLDER in p or PARAM_PROJECT_FILE in p:
        raise _fail("invalid_param", "a project folder is only for target 'project'")
    entry = p.get("entry")
    if action == ACTION_REMOVE:
        if entry is not None:
            raise _fail("invalid_param", "'entry' is not used to remove a server")
    else:
        if not isinstance(entry, dict) or not (
            isinstance(entry.get("command"), str) or isinstance(entry.get("url"), str)
        ):
            raise _fail("invalid_param", f"server '{server}' needs a command or a url")
        _check_mcp_spec_shapes(server, entry)
        from kiro_crew.dashboard.handlers.mcp_custom import _clean_spec, _validate_spec

        if action == ACTION_ADD:
            if "disabled" in entry:
                raise _fail("invalid_param", "'disabled' is not supported when adding a server")
            # The add route's own check, so a card the person approves does not
            # fail on Apply. A change is checked against the stored entry in
            # build_preview, the first place that has it.
            err = _validate_spec(entry)
            if err:
                raise _fail("invalid_param", f"server '{server}': {err}")
        out["entry"] = copy.deepcopy(entry)
        # Keep carried fields for the stored-entry check in build_preview. Only
        # normalize valid shapes; invalid changes still reach that check intact.
        if _validate_spec(entry, frozenset(entry)) is None:
            out["entry"].update(_clean_spec(entry))
    use_now = _clean_bool(p, OPTION_USE_NOW, required=False)
    out[OPTION_USE_NOW] = True if use_now is None else use_now
    share = _clean_bool(p, OPTION_SHARE, required=False)
    if share is not None:
        out[OPTION_SHARE] = share
    if action != ACTION_REMOVE:
        uses_folder = p.get(PARAM_USES_CHAT_FOLDER)
        if not isinstance(uses_folder, bool):
            raise _fail(
                "invalid_param",
                f"'{PARAM_USES_CHAT_FOLDER}' is required: true if the server reads or "
                "writes files in the chat's folder, false if it does not",
            )
        out[PARAM_USES_CHAT_FOLDER] = uses_folder
    return out


def _clean_project_place(p: dict[str, Any]) -> dict[str, str]:
    """The ``project`` add's folder and file, checked. Raises ``CardCatalogError``.

    The folder is an absolute path and the file is one of the project MCP files
    (:data:`kiro_crew.project_mcp_files.PROJECT_MCP_FILES`). Whether the folder
    exists is the route's question at Apply, when it writes.
    """
    from kiro_crew.change_card_catalog_kinds import _fail
    from kiro_crew.project_mcp_files import PROJECT_MCP_FILES

    folder, name = p.get(PARAM_PROJECT_FOLDER), p.get(PARAM_PROJECT_FILE)
    if not isinstance(folder, str) or not os.path.isabs(folder) or "\x00" in folder:
        raise _fail("invalid_param", "a project add needs the chat's folder")
    if name not in PROJECT_MCP_FILES:
        raise _fail("invalid_param", "a project add writes .kiro/settings/mcp.json or .mcp.json")
    return {PARAM_PROJECT_FOLDER: os.path.normpath(folder), PARAM_PROJECT_FILE: name}


def project_file_path(p: dict[str, Any]) -> str:
    """The file a ``project`` add writes: its folder joined with its file name."""
    return os.path.join(p[PARAM_PROJECT_FOLDER], p[PARAM_PROJECT_FILE])


def _share_steps(
    p: dict[str, Any], entry: dict[str, Any] | None, snapshot: dict[str, Any], at: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The sharing rows and the steps that carry them out after the write.

    *entry* is the server's entry after Apply. A server that is safe to share
    (:func:`safe_to_share`) gets the offer. It starts checked for a new server,
    since sharing is an optimization people would not find otherwise (the owner's
    decision), and for one already shared. Checked, Apply records that the server does not use the
    chat's folder, turns MCP server sharing on for this Kiro Crew when it is off
    (``POST /api/mcp-gateway/enable``, a broker restart, never a gateway restart),
    reads the launch the write produced and shares it with that launch pinned.
    Unchecked on a shared server, Apply stops sharing it. A server that is not safe
    to share gets no offer, and if it was shared, Apply stops sharing it; only when
    a chat-folder signal is the reason (:data:`REFUSED_USES_FOLDER`) and no answer is
    recorded yet does it also record that the server uses the folder; a recorded
    answer is never rewritten. Every unshare step comes with the
    :data:`SHARING_OFF_ROW` change line, so the card shows all that Apply does. Any
    unshare step requires a session restart even when ``use_now`` is false, since
    the old target is gone. On an add card for a server that was not shared,
    unchecked or not safe to share, Apply records the off (:func:`_kept_off`, the
    :data:`SHARING_KEPT_OFF_ROW` line), so the gateway's auto-share keeps it per chat.
    *at* is the plan index of the first step.
    """
    from kiro_crew.change_card_catalog_plans import _step_fill, _with_fills, step

    name = p["server"]
    shared = bool(snapshot.get("shared"))
    stub_path = "/api/mcp-gateway/servers/stub"
    unshare = [step("POST", stub_path, {"name": name, "stub": False})]
    if p["action"] == ACTION_REMOVE:
        return ([dict(SHARING_OFF_ROW)], unshare) if shared else ([], [])
    refusal = share_refusal(p, entry, snapshot)
    if refusal is not None:
        if not shared:
            return _kept_off(p, refusal, snapshot)
        # The operator's recorded answer is never rewritten; only a server with no
        # answer yet gets one.
        if refusal == REFUSED_USES_FOLDER and snapshot.get("cwd_use") is None:
            stop = {"name": name, "stub": False, "cwd_use": CWD_USES}
            unshare = [step("POST", stub_path, stop)]
        return [dict(SHARING_OFF_ROW)], unshare
    share = p.get(OPTION_SHARE, True if p["action"] == ACTION_ADD else shared)
    if snapshot.get("disabled"):
        # Muted entries have no launch to approve. Preserve any visible unshare.
        return ([dict(SHARING_OFF_ROW)], unshare) if shared and not share else ([], [])
    row = {"field": SHARE_OFFER_FIELD, "label": "Sharing", "after": share}
    if not share:
        if shared:
            return [dict(SHARING_OFF_ROW), row], unshare
        return [row], _kept_off(p, None, snapshot)[1]
    launch = "/api/mcp-gateway/servers/launch?" + urllib.parse.urlencode({"name": name})
    steps = []
    if not snapshot.get("sharing_on"):
        steps.append(step("POST", "/api/mcp-gateway/enable", {"enabled": True}))
    fills = [_step_fill("expected_launch", at + len(steps), "expected_launch")]
    assert entry is not None  # safe_to_share requires a local entry
    body = _with_fills(
        {
            "name": name,
            "stub": True,
            "cwd_use": CWD_NOT_USED,
            "expected_entry": {k: entry[k] for k in ("command", "args", "env") if k in entry},
        },
        fills,
    )
    return [row], [*steps, step("GET", launch), step("POST", stub_path, body, fill=fills)]


def _kept_off(
    p: dict[str, Any], refusal: str | None, snapshot: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The off an add card records for a new local server it keeps per chat.

    *refusal* is why it is not safe to share, or None when the person unticked
    the box. Without the record the gateway's auto-share would find the new
    server undecided and share it. A folder signal also records the folder
    answer when none is recorded yet. A remote server has no launch to share, a
    name another declaration also carries is not this card's to decide, and a
    change card keeps the server's current sharing, so those record nothing.
    """
    from kiro_crew.change_card_catalog_plans import step

    if p["action"] != ACTION_ADD or refusal in (REFUSED_NOT_LOCAL, REFUSED_DECLARED_ELSEWHERE):
        return [], []
    body: dict[str, Any] = {"name": p["server"], "stub": False}
    if refusal == REFUSED_USES_FOLDER and snapshot.get("cwd_use") is None:
        body["cwd_use"] = CWD_USES
    return [dict(SHARING_KEPT_OFF_ROW)], [step("POST", "/api/mcp-gateway/servers/stub", body)]


def _launch(entry: dict[str, Any] | None) -> str | None:
    if not entry:
        return None
    if entry.get("url"):
        return str(entry["url"])
    command = entry.get("command")
    if not isinstance(command, str):
        return None
    return shlex.join([command] + [str(a) for a in entry.get("args") or []])


def _env_changed(before: dict[str, Any] | None, after: dict[str, Any] | None) -> bool:
    old = (before or {}).get("env") or {}
    new = (after or {}).get("env") or {}
    return (old if isinstance(old, dict) else {}) != (new if isinstance(new, dict) else {})


#: An env or headers row's key naming each entry it touches and how: ``added``,
#: ``changed`` or ``removed``. The row's ``add`` and ``remove`` keep the values for the
#: owner's dashboard; a channel card, which everyone in the conversation reads, draws
#: the names alone (``change_card_channel_rows``).
PAIR_NAMES_KEY = "pair_names"


def pair_names(added: Iterable[Any], removed: Iterable[Any]) -> list[dict[str, str]]:
    """The ``PAIR_NAMES_KEY`` value for entries *added* and *removed*, sorted by name.

    A name on both sides changed its value. Every env and headers row of every card
    that lists entries builds it here, so a channel never needs a value to say one.
    """
    new, old = {str(k) for k in added}, {str(k) for k in removed}
    return [
        {
            "name": k,
            "change": "changed" if k in new and k in old else "added" if k in new else "removed",
        }
        for k in sorted(new | old)
    ]


def entry_rows(before: dict[str, Any] | None, after: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The rows that show how one server entry changes, field by field.

    The launch line is one before/after row. Env and headers are add/remove lists
    of ``key=value`` pairs, and a pair the change keeps is not listed. Each pair,
    old and new, on add, change and remove alike, goes through the credential
    redactor the ``mcp.add_custom`` card uses (``_display``): a secret-looking value
    is redacted, a plain value shows in full. A stored value the redactor does not
    recognise shows in full too; the agent can already read ``mcp.json`` itself.
    Any other field is a before/after row. Unchanged fields are left out.
    """
    from kiro_crew.change_card_catalog_plans import _display, _plain

    rows: list[dict[str, Any]] = []
    old_launch, new_launch = _launch(before), _launch(after)
    if old_launch != new_launch:
        is_url = bool((after or before or {}).get("url"))
        row: dict[str, Any] = {"label": "URL" if is_url else "Command"}
        if new_launch is None:
            # A removal: the line that goes away, not "becomes" nothing.
            row["remove"] = [_display(str(old_launch))]
        else:
            if old_launch is not None:
                row["before"] = _display(old_launch)
            row["after"] = _display(new_launch)
        rows.append(row)
    for field, label, sep in (("env", "Environment", "="), ("headers", "Headers", ": ")):
        old = (before or {}).get(field) or {}
        new = (after or {}).get(field) or {}
        old = old if isinstance(old, dict) else {}
        new = new if isinstance(new, dict) else {}
        removed = [k for k in old if k not in new or new[k] != old[k]]
        added = [k for k in new if k not in old or new[k] != old[k]]
        if not removed and not added:
            continue
        diff: dict[str, Any] = {"label": label, PAIR_NAMES_KEY: pair_names(added, removed)}
        if added:
            diff["add"] = [_display(f"{k}{sep}{_plain(new[k])}") for k in sorted(added)]
        if removed:
            diff["remove"] = [_display(f"{k}{sep}{_plain(old[k])}") for k in sorted(removed)]
        rows.append(diff)
    from kiro_crew.mcp_provenance import ASK_TOOLS_KEY, CHOSEN_TOOLS_KEY, MOUNT_ONLY_KEY

    # The mount-only stamp and the page's tool lists are bookkeeping, not fields anyone typed.
    skip = {"command", "args", "url", "env", "headers"}
    skip |= {MOUNT_ONLY_KEY, ASK_TOOLS_KEY, CHOSEN_TOOLS_KEY}
    for field in sorted((set(before or {}) | set(after or {})) - skip):
        old_v, new_v = (before or {}).get(field), (after or {}).get(field)
        if old_v == new_v:
            continue
        other: dict[str, Any] = {"label": field}
        if new_v is None:
            other["remove"] = [_display(_plain(old_v))]
        else:
            if old_v is not None:
                other["before"] = _display(_plain(old_v))
            other["after"] = _display(_plain(new_v))
        rows.append(other)
    return rows


#: How a change refusal names each scope ``server_state`` reports for a server it
#: cannot change (``change_cards_readers._mcp_scopes`` labels). Any other label is
#: an edition's provider file.
_SCOPE_NAMES = {
    "kirocrew": "Kiro Crew's own mcp.json",
    "kiroGlobal": "kiro-cli's settings/mcp.json in the Kiro home folder",
}


def _not_editable_reason(name: str, snapshot: dict[str, Any]) -> str:
    """Why a ``change`` cannot apply, naming the files that hold an entry for it.

    Only the scope labels and the unreadable marker are read, never a
    fingerprint's value, so nothing from the entry reaches the text. The text is
    addressed to the person: an agent cannot write those files.
    """
    from kiro_crew.dashboard.change_cards import _MCP_SCOPE_UNREADABLE

    scopes = snapshot.get("scopes")
    held: list[str] = []
    unread: list[str] = []
    for label, digest in (scopes if isinstance(scopes, dict) else {}).items():
        place = _SCOPE_NAMES.get(label, "another tool's MCP settings file")
        places = unread if digest == _MCP_SCOPE_UNREADABLE else held
        if place not in places:
            places.append(place)
    exists = bool(snapshot.get("exists"))
    check = f"could not be read as JSON, so a person can check whether '{name}' is declared there"
    store = _SCOPE_NAMES["kirocrew"]
    store_unread = store in unread
    if store_unread:
        unread.remove(store)
        parts = [f"{store}, the only file this card changes, {check}"]
    elif exists:
        parts = [f"'{name}' is not in Kiro Crew's own store, the only place this card changes"]
    elif held:
        parts = [f"no command or url for '{name}' was found"]
    else:
        parts = [f"no MCP server '{name}' was found"]
    origin = "it comes from an installed app or Kiro Crew's own agent setup and is changed there"
    if held:
        where = " and ".join(held)
        # A tool or switch turned off on the MCP page leaves an entry with no
        # launch line, and the scope labels cannot tell the two apart.
        parts.append(
            f"it has an entry in {where}, which may hold only its tool or switch settings;"
            " if an entry there has a command or url, a person can change it there or with"
            f" the tool that installed it, and if not, {origin}"
            if exists
            else f"{where} has an entry for it with no command or url, such as tool or switch"
            " settings alone or a pointer to a registry an administrator manages"
        )
    if unread:
        parts.append(f"{' and '.join(unread)} {check}")
    if exists and not held:
        parts.append(
            f"if no file declares it, {origin}"
            if unread or store_unread
            else f"no MCP settings file declares it under that name, so {origin}"
        )
    return "; ".join(parts)


def build_preview(p: dict[str, Any], snapshot: dict[str, Any], out: dict[str, Any]) -> None:
    """Fill *out* (title, changes, risk, apply) for one ``mcp.server`` card.

    *snapshot* is :func:`dashboard.handlers.request_server_page.server_state`:
    ``exists`` (the name is on the MCP page anywhere), ``editable`` (it is in the
    Kiro Crew store, the one store a change writes), ``entry`` (that stored
    entry) and ``scopes`` (the files that hold an entry for it, or could not be
    read, which a refused change names). Raises ``CardCatalogError`` for a card that cannot apply.
    """
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, RISK_TIGHTEN, _fail
    from kiro_crew.change_card_catalog_plans import step

    action, name = p["action"], p["server"]
    stored = snapshot.get("entry") if isinstance(snapshot.get("entry"), dict) else None
    if p.get(PARAM_TARGET) == TARGET_PROJECT:
        _build_project_preview(p, snapshot, out)
        return
    if action == ACTION_ADD:
        if snapshot.get("exists"):
            raise _fail("already_exists", f"an MCP server '{name}' already exists")
        from kiro_crew.dashboard.handlers.mcp_custom import _clean_spec

        after: dict[str, Any] | None = _clean_spec(p["entry"])
        rows = entry_rows(None, after)
        # Mount-only: the card shows a launch line, not an approval, so the
        # rebuild withholds the whole-server grant a page add gets.
        apply = [
            step(
                "POST",
                "/api/mcp/custom",
                {"servers": {name: p["entry"]}, "enable": True, "mount_only": True},
            )
        ]
        if p.get(PARAM_TARGET) == TARGET_KIRO_CLI:
            # The MCP page's own toggle: copy the entry just stored into kiro-cli's file.
            rows.append(dict(KIRO_CLI_FILE_ROW))
            change = {"name": name, "kirocrew": True, "kiroGlobal": True}
            apply.append(step("POST", "/api/mcp/apply", {"changes": [change]}))
        out["risk"] = RISK_CODE_EXEC
    elif action == ACTION_CHANGE:
        if not snapshot.get("editable") or stored is None:
            raise _fail(
                "not_found" if not snapshot.get("exists") else "not_editable",
                _not_editable_reason(name, snapshot),
            )
        # Build the same spec the PUT stores, including carried fields and OAuth hints.
        from kiro_crew.dashboard.handlers.mcp_custom import _build_update_spec

        after, refusal = _build_update_spec(p["entry"], stored)
        if refusal:
            raise _fail("invalid_param", f"server '{name}': {refusal[0]}")
        carried = [str(k) for k in snapshot.get("carried") or [] if k in stored]
        if "headers" in carried and "headers" in p["entry"]:
            raise _fail(
                "not_editable",
                f"'{name}' has stored header values; change them on the MCP page",
            )
        rows = entry_rows(stored, after)
        if not rows:
            raise _fail("no_change", f"'{name}' already has that entry")
        path = "/api/mcp/custom/" + urllib.parse.quote(name, safe="")
        apply = [step("PUT", path, {"spec": p["entry"]})]
        # New third-party code can run when the launch line or the env changes
        # (an env such as NODE_OPTIONS loads code). Headers reach a remote server
        # and do not.
        if _launch(stored) != _launch(p["entry"]) or _env_changed(stored, after):
            out["risk"] = RISK_CODE_EXEC
    else:
        if not snapshot.get("exists"):
            raise _fail("not_found", f"there is no MCP server '{name}'")
        after = None
        rows = entry_rows(stored, None) if stored is not None else []
        apply = [step("POST", "/api/mcp/apply", {"changes": [{"name": name, "uninstall": True}]})]
        out["risk"] = RISK_TIGHTEN
    share_rows, share_steps = _share_steps(p, after, snapshot, len(apply))
    apply += share_steps
    rows += share_rows
    # The launch read is a GET whose body is None.
    # Only a server that was shared loses a target; a kept-off record changes nothing running.
    unshares = bool(snapshot.get("shared")) and any(
        (s.get("body") or {}).get("stub") is False for s in share_steps
    )
    if p.get(OPTION_USE_NOW, True) or unshares:
        apply.append(step("POST", "/api/sessions/restart", {}))
    out["title"] = _TITLES[action].format(name=name)
    out["changes"] = rows
    out["apply"] = apply


def legacy_add_apply(apply: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*apply*, an add card's current plan, in the shape stored before ``mount_only``.

    An ``mcp.server`` add card persisted before the add stamped its entry
    mount-only carries the same ``POST /api/mcp/custom`` step without that key.
    ``rebuild_record`` accepts exactly that shape so the card is not dropped.
    """
    legacy = copy.deepcopy(apply)
    for s in legacy:
        body = s.get("body")
        if s.get("path") == "/api/mcp/custom" and isinstance(body, dict):
            body.pop("mount_only", None)
    return legacy


def _build_project_preview(
    p: dict[str, Any], snapshot: dict[str, Any], out: dict[str, Any]
) -> None:
    """The ``project`` add: one entry in the chat folder's own MCP file, nothing else.

    The server goes only into that file, not onto the MCP page, so it reaches the
    sessions that start in that folder and nowhere else; nothing is shared. The
    file the snapshot read (``project``: ``exists``, ``corrupt``, ``has_server``)
    decides whether the add can apply.
    """
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, _fail
    from kiro_crew.change_card_catalog_plans import step
    from kiro_crew.dashboard.handlers.mcp_custom import _clean_spec

    name = p["server"]
    read = snapshot.get("project")
    project: dict[str, Any] = read if isinstance(read, dict) else {}
    if project.get("corrupt"):
        raise _fail(
            "not_editable",
            f"{project_file_path(p)} is not a JSON object with mcpServers, or is a link; "
            "ask the user to fix the file, or use target 'crew'",
        )
    if project.get("has_server"):
        raise _fail("already_exists", f"'{name}' is already in {project_file_path(p)}")
    rows = entry_rows(None, _clean_spec(p["entry"]))
    rows.append({"label": "Folder", "after": p[PARAM_PROJECT_FOLDER]})
    rows.append({"label": "File", "after": p[PARAM_PROJECT_FILE]})
    body = {
        "folder": p[PARAM_PROJECT_FOLDER],
        "file": p[PARAM_PROJECT_FILE],
        "name": name,
        "spec": p["entry"],
    }
    apply = [step("POST", PROJECT_FILE_ROUTE, body)]
    if p.get(OPTION_USE_NOW, True):
        apply.append(step("POST", "/api/sessions/restart", {}))
    out["risk"] = RISK_CODE_EXEC
    out["title"] = _TITLES[ACTION_ADD].format(name=name)
    out["changes"] = rows
    out["apply"] = apply
