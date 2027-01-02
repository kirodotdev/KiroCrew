"""The checks a change-card proposal's parameters pass.

:func:`validate_params` normalizes and bounds a proposal's parameters and refuses
unknown keys, so a card can only carry the fields its kind declares, and
:func:`check_editable` refuses a re-preview that changes a field the kind does not mark
editable. The per-field cleaners the kind modules share (``_fail``, ``_clean_str``,
``_only`` and the rest) live in :mod:`kiro_crew.change_card_catalog_kinds`, next to the
:data:`KINDS` table they serve. A new check on a kind's parameters goes here.

Served through :mod:`kiro_crew.change_card_catalog`, which callers import and tests
patch; its mirror (:mod:`kiro_crew._facade_mirror`) carries such a patch to this
module, and this module never imports it.
"""

from __future__ import annotations

import copy
import io
import json
import re
import tokenize
import unicodedata
from datetime import datetime
from typing import Any

from kiro_crew import change_card_app_kinds as _app_kinds
from kiro_crew import change_card_hook as _hook_kind
from kiro_crew import change_card_mcp_server as _mcp_server_kind
from kiro_crew import change_card_memory as _memory_kind
from kiro_crew import change_card_memory_send as _memory_send_kind
from kiro_crew import change_card_owner_kinds as _owner_kinds
from kiro_crew import change_card_project_mcp as _project_mcp_kind
from kiro_crew import change_card_restart as _restart_kind
from kiro_crew import change_card_skill_kinds as _skill_kinds
from kiro_crew import change_card_theme_install as _theme_install_kind
from kiro_crew import mate_capability_catalog as _mate_catalog
from kiro_crew import member_goals as _goals
from kiro_crew.change_card_catalog_kinds import (
    _APP_NAME_RE,
    _AT_RE,
    _CONFIG_PATH_RE,
    _CREWMATE_DESCRIPTION_MAX,
    _CREWMATE_GOAL_MAX,
    _CREWMATE_NAME_MAX,
    _CRON_EXPR_RE,
    _ID_RE,
    _KR_TEXT_MAX,
    _KR_VALUE_MAX,
    _LIST_ITEM_MAX,
    _LIST_OPS,
    _LONG_TERM_GOAL_MAX,
    _MAX_CAPABILITY_OPS,
    _MAX_CUSTOM_SERVERS,
    _MAX_LIST_ITEMS,
    _MCP_NAME_RE,
    _NAME_MAX,
    _PARAMS_MAX_BYTES,
    _PATTERN_MAX,
    _SETTING_ID_RE,
    _SLUG_RE,
    _TEMPLATE_LIST_FIELDS,
    _TEMPLATE_NAME_RE,
    _TEXT_MAX,
    _WORKFLOW_HIDDEN_BREAKS,
    _WORKFLOW_SLUG_RE,
    CHECK_IN_FIELDS,
    CREWMATE_FORMAT_VERSIONS,
    FOLDER_STEERING_DIR_MAX,
    KIND_CONNECTION_CONNECT,
    KIND_CREWMATE_CAPABILITIES,
    KIND_CREWMATE_CHECK_INS,
    KIND_CREWMATE_CREATE,
    KIND_CREWMATE_DASHBOARD_PAGE,
    KIND_CREWMATE_GOAL,
    KIND_CREWMATE_IMPORT,
    KIND_CREWMATE_KEY_RESULTS,
    KIND_CREWMATE_MEMORY,
    KIND_CREWMATE_UPDATE,
    KIND_FOLDER_STEERING,
    KIND_HOOK_CREATE,
    KIND_MCP_ADD_CUSTOM,
    KIND_MCP_INSTALL,
    KIND_MCP_SERVER,
    KIND_MCP_TOGGLE,
    KIND_MEMORY_SEND,
    KIND_PROJECT_MCP_SERVER,
    KIND_SCHEDULE_CREATE,
    KIND_SCHEDULE_UPDATE,
    KIND_SECRET_SAVE,
    KIND_SETTING_CHANGE,
    KIND_TEMPLATE_MCP_SERVER,
    KIND_TEMPLATE_UPDATE,
    KIND_THEME_INSTALL,
    KIND_TRUST_APP,
    KIND_WORKFLOW_SAVE,
    KIND_WORKFLOW_UPDATE,
    KINDS,
    NOT_IMPORTED_CODES,
    TEMPLATE_SERVER_SOURCES,
    WORKFLOW_SOURCE_MAX,
    _clean_bool,
    _clean_str,
    _fail,
    _goal_text,
    _member_name,
    _only,
)
from kiro_crew.config.sections import MEMBER_APPROVAL_MODES
from kiro_crew.terminal_safe import _is_invisible, escape_hidden_characters  # noqa: F401


def _clean_cron(params: dict[str, Any], *, required: bool) -> tuple[str | None, str | None]:
    expr = _clean_str(params, "cron_expr", required=required, max_len=100, pattern=_CRON_EXPR_RE)
    if expr is not None and len(expr.split()) != 5:
        raise _fail("invalid_cron", "'cron_expr' must have 5 fields")
    tz = _clean_str(params, "timezone", required=False, max_len=64, allow_empty=True)
    return expr, (tz or None)


def _clean_at(params: dict[str, Any]) -> str:
    """A one-shot ``at``: a real local date-time, normalized, with no offset.

    An offset is refused rather than honoured so the card has ONE zone, the
    ``timezone`` field the user sees and can edit; ``2026-10-04T09:00-04:00``
    beside ``timezone: America/Los_Angeles`` would otherwise mean two instants.
    """
    value = _clean_str(params, "at", max_len=32, pattern=_AT_RE)
    assert value is not None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise _fail("invalid_at", "'at' is not a real date and time") from None
    return parsed.isoformat(timespec="minutes" if parsed.second == 0 else "seconds")


#: Longest source line a card accepts, in characters. A longer line scrolls past
#: the card's edge, and what it does there is read only by scrolling sideways.
WORKFLOW_LINE_MAX = 160
#: A run of this many spaces after a line's first non-blank character is refused:
#: it can push the rest of the line off the card, so ``pass`` + spaces + ``; x()``
#: reads as ``pass``.
_WORKFLOW_GAP_MIN = 8
#: Widest leading indentation a card accepts, in columns (a tab counts to the next
#: multiple of 8). Deeper indentation can push a whole line off the card's edge.
WORKFLOW_INDENT_MAX = 40
#: Most combining marks (``Mn``/``Me``) a comment may stack in a row. A longer run
#: draws over the lines above and below it and can cover code there.
_WORKFLOW_MARKS_MAX = 2


def _refuse_non_ascii_code(source: str) -> None:
    """Refuse a non-ASCII character anywhere but inside a comment.

    A card must show exactly what will run, and letters from other scripts can
    draw like ASCII ones (a Cyrillic ``е`` beside a Latin ``e``, a mathematical
    ``𝚎``), so two names, keys or compared strings that look the same on the card
    would run as different ones. Every non-ASCII character must therefore sit
    inside a comment token; code, names and string literals are ASCII. A script
    that cannot be read as Python tokens is refused too, since then which text is
    a comment is unknown. A comment may hold non-ASCII text, but never more than
    :data:`_WORKFLOW_MARKS_MAX` combining marks in a row.
    """
    comments: dict[int, list[tuple[int, int]]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                comments.setdefault(tok.start[0], []).append((tok.start[1], tok.end[1]))
    except (tokenize.TokenError, SyntaxError) as exc:
        raise _fail(
            "invalid_param",
            "'source' cannot be read as Python tokens, so which text is a comment "
            f"is unknown: {str(exc)[:200]}",
        ) from None
    for number, line in enumerate(source.split("\n"), start=1):
        marks = 0
        for col, ch in enumerate(line):
            marks = marks + 1 if unicodedata.category(ch) in ("Mn", "Me") else 0
            if marks > _WORKFLOW_MARKS_MAX:
                raise _fail(
                    "invalid_param",
                    f"'source' line {number} stacks more than {_WORKFLOW_MARKS_MAX} "
                    "combining marks in a row, which draw over the lines around it "
                    "on the card; remove them",
                )
            if ch.isascii():
                continue
            if any(lo <= col < hi for lo, hi in comments.get(number, ())):
                continue
            raise _fail(
                "invalid_param",
                f"'source' has U+{ord(ch):04X} on line {number} outside a comment; "
                "non-ASCII text in code or strings is not accepted on an "
                "agent-proposed workflow card; save it from the Workflows tab instead",
            )


def _refuse_hidden_line_tails(source: str) -> None:
    """Refuse a line whose end the card would draw out of sight.

    A line over :data:`WORKFLOW_LINE_MAX` characters, or one with a tab or a run
    of :data:`_WORKFLOW_GAP_MIN` spaces after its first non-blank character, can
    hold code past the card's edge. Leading indentation may use either, up to
    :data:`WORKFLOW_INDENT_MAX` columns on every line.
    """
    gap = " " * _WORKFLOW_GAP_MIN
    for number, line in enumerate(source.split("\n"), start=1):
        if len(line) > WORKFLOW_LINE_MAX:
            raise _fail(
                "invalid_param",
                f"'source' line {number} is {len(line)} characters long; a card shows "
                f"lines of at most {WORKFLOW_LINE_MAX} so nothing runs past its edge; "
                "split the line",
            )
        body = line.lstrip(" \t")
        indent = len(line[: len(line) - len(body)].expandtabs(8))
        if indent > WORKFLOW_INDENT_MAX:
            raise _fail(
                "invalid_param",
                f"'source' line {number} is indented {indent} columns; a card accepts "
                f"at most {WORKFLOW_INDENT_MAX} so the line never starts out of sight; "
                "indent less",
            )
        if "\t" in body:
            raise _fail(
                "invalid_param",
                f"'source' line {number} has a tab after its first non-blank character, "
                "which can push the rest of the line out of sight on the card; use one "
                "space",
            )
        if gap in body:
            raise _fail(
                "invalid_param",
                f"'source' line {number} has a run of {_WORKFLOW_GAP_MIN} or more spaces "
                "after its first non-blank character, which can push the rest of the "
                "line out of sight on the card; use one space",
            )


def _workflow_source(params: dict[str, Any]) -> str:
    """A card's workflow script: Windows line ends read as ``\\n``, then bounded.

    The script is what Apply sends and what the card shows, so it is normalized
    once here and every later copy is this one.
    """
    raw = params.get("source")
    if isinstance(raw, str):
        params = {**params, "source": raw.replace("\r\n", "\n")}
    value = _clean_str(params, "source", max_len=WORKFLOW_SOURCE_MAX)
    assert value is not None
    line = 1
    for ch in value:
        # The owner approves the script as the card draws it, so every character
        # must read the way Python runs it.
        if ch == "\n":
            line += 1
            continue
        where = f"'source' has U+{ord(ch):04X} on line {line}"
        if ch in _WORKFLOW_HIDDEN_BREAKS:
            raise _fail(
                "invalid_param",
                f"{where}, a line separator Python does not end a line at; use a plain "
                "line break",
            )
        if unicodedata.category(ch) == "Cf":
            # Bidi controls and zero-width characters reorder or hide what the
            # card shows ("Trojan Source").
            raise _fail(
                "invalid_param",
                f"{where}, an invisible formatting character (a bidi control or "
                "zero-width character) that makes the script read differently from "
                "how it runs; remove it",
            )
        if _is_invisible(ch):
            raise _fail(
                "invalid_param",
                f"{where}, a character that draws as nothing or as blank space (a "
                "variation selector, filler or joiner), so the script reads "
                "differently from how it runs; remove it",
            )
        if unicodedata.category(ch) == "Cc" and ch != "\t":
            raise _fail(
                "invalid_param",
                f"{where}, a control character the card cannot draw; remove it",
            )
    if unicodedata.normalize("NFC", value) != value:
        # A decomposed ``e`` + U+0301 draws like the precomposed ``é`` yet is
        # other text.
        number = next(
            (
                i
                for i, text in enumerate(value.split("\n"), start=1)
                if unicodedata.normalize("NFC", text) != text
            ),
            1,
        )
        raise _fail(
            "invalid_param",
            f"'source' line {number} is not in Unicode NFC form (a letter and its "
            "accent are stored apart), so it can draw like other text; save it "
            "composed",
        )
    _refuse_non_ascii_code(value)
    _refuse_hidden_line_tails(value)
    if len(json.dumps(value)) - 2 > WORKFLOW_SOURCE_MAX:
        raise _fail(
            "invalid_param",
            f"'source' is too large for a card (at most {WORKFLOW_SOURCE_MAX} bytes once "
            "encoded); save it from Customize -> Workflows",
        )
    return value


def workflow_save_slug(params: dict[str, Any]) -> str:
    """The ``/workflow`` slug a ``workflow.save`` card saves under: asked for, else derived.

    A card without a slug still shows and pins one: the slug the library derives
    from the name, sent with ``exact_slug`` so a taken one is refused rather than
    suffixed into a command the card never showed.
    """
    slug = params.get("slug")
    if slug:
        return str(slug)
    from kiro_crew.workflows.library import derived_slug

    return derived_slug(str(params.get("name") or ""))


def _str_list(value: Any, key: str, *, max_len: int = 512) -> list[str]:
    if not isinstance(value, list) or len(value) > _MAX_LIST_ITEMS:
        raise _fail("invalid_param", f"'{key}' must be a list of at most {_MAX_LIST_ITEMS}")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or len(item) > max_len:
            raise _fail("invalid_param", f"'{key}' items must be non-empty strings")
        if item not in out:
            out.append(item)
    return out


def _template_clear(params: dict[str, Any]) -> tuple[str, ...]:
    """The ``template.update`` list fields a card empties, named in ``clear``.

    A list of names rather than ``fields: {"allowedTools": []}``, because a client
    that drops empty containers delivers that request with the key missing.
    """
    if "clear" not in params:
        return ()
    names = params["clear"]
    if not isinstance(names, list) or not all(
        isinstance(n, str) and n in _TEMPLATE_LIST_FIELDS for n in names
    ):
        raise _fail(
            "invalid_param",
            "'clear' must list template fields to empty: " + ", ".join(_TEMPLATE_LIST_FIELDS),
        )
    return tuple(dict.fromkeys(names))


def _check_mcp_spec_shapes(name: str, spec: dict[str, Any]) -> None:
    """Refuse a custom MCP spec whose launch fields have the wrong type.

    The preview builds a launch line from these and the apply step sends them
    verbatim, so a wrong shape is a bad request (400), never a crash (500).
    """
    for key in ("command", "url"):
        if key in spec and not isinstance(spec[key], str):
            raise _fail("invalid_param", f"server '{name}' {key} must be a string")
    if "args" in spec:
        args = spec["args"]
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise _fail("invalid_param", f"server '{name}' args must be a list of strings")
    for key in ("env", "headers"):
        if key in spec:
            values = spec[key]
            if not isinstance(values, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in values.items()
            ):
                raise _fail("invalid_param", f"server '{name}' {key} must map strings to strings")


#: A ``.crewmate`` skill or script name (rfc-crewmate-share.md §5.2).
_IMPORT_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_IMPORT_SCRIPT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.py:[A-Za-z_][A-Za-z0-9_]{0,63}$")
_IMPORT_SKILL_SOURCE_RE = re.compile(r"^(?:bundled|app:[a-z0-9][a-z0-9_-]{0,63})$")
_IMPORT_TEMPLATE_RE = re.compile(r"^builtin:[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_IMPORT_MAX_CRONS = 16
_IMPORT_MAX_SKILLS = 32


def _import_parts(p: dict[str, Any]) -> dict[str, Any]:
    """The parts of a ``crewmate.import`` card beyond its name, each as its route takes it."""
    from kiro_crew.config.sections_agent_fields import _safe_avatar
    from kiro_crew.members import MEMBER_RULES_MAX_CHARS

    out: dict[str, Any] = {}
    rules = _clean_str(p, "rules", required=False, max_len=MEMBER_RULES_MAX_CHARS, allow_empty=True)
    if rules:
        out["rules"] = rules
    crons = p.get("crons")
    if crons is not None:
        if not isinstance(crons, list) or len(crons) > _IMPORT_MAX_CRONS:
            raise _fail("invalid_param", f"'crons' must be a list of at most {_IMPORT_MAX_CRONS}")
        clean_crons = []
        for job in crons:
            if not isinstance(job, dict):
                raise _fail("invalid_param", "each cron must be an object")
            _only(job, {"name", "message", "cron_expr", "timezone", "script"}, "crons")
            expr, tz = _clean_cron(job, required=True)
            c: dict[str, Any] = {"name": _clean_str(job, "name"), "cron_expr": expr}
            if tz:
                c["timezone"] = tz
            script = _clean_str(job, "script", required=False, pattern=_IMPORT_SCRIPT_RE)
            if script:
                c["script"] = script
            message = _clean_str(job, "message", required=not script, max_len=_TEXT_MAX)
            if message:
                c["message"] = message
            clean_crons.append(c)
        if clean_crons:
            out["crons"] = clean_crons
    skills = p.get("skills")
    if skills is not None:
        if not isinstance(skills, list) or len(skills) > _IMPORT_MAX_SKILLS:
            raise _fail("invalid_param", f"'skills' must be a list of at most {_IMPORT_MAX_SKILLS}")
        refs = []
        for ref in skills:
            if not isinstance(ref, dict):
                raise _fail("invalid_param", "each skill must be an object")
            _only(ref, {"name", "source"}, "skills")
            refs.append(
                {
                    "name": _clean_str(ref, "name", pattern=_IMPORT_PART_RE),
                    "source": _clean_str(ref, "source", pattern=_IMPORT_SKILL_SOURCE_RE),
                }
            )
        if len({r["name"] for r in refs}) != len(refs):
            raise _fail("invalid_param", "'skills' names one skill twice")
        if refs:
            out["skills"] = refs
    traits = p.get("avatar_traits")
    if traits is not None:
        if not isinstance(traits, dict):
            raise _fail("invalid_param", "'avatar_traits' must be an object")
        face = _safe_avatar({"kind": "ghost", "traits": traits}).get("traits")
        if face:
            out["avatar_traits"] = face
    for key in ("model_hint", "reasoning_effort_hint"):
        hint = _clean_str(p, key, required=False, max_len=72, allow_empty=True)
        if hint:
            out[key] = hint
    template = _clean_str(p, "dashboard_template", required=False, pattern=_IMPORT_TEMPLATE_RE)
    if template:
        out["dashboard_template"] = template
    digest = _clean_str(p, "bundle_sha256", required=False, pattern=_SHA256_RE)
    if digest:
        out["bundle_sha256"] = digest
    return out


def validate_params(kind: str, params: Any) -> dict[str, Any]:
    """Normalize *params* for *kind*. Raises :class:`CardCatalogError`."""
    if kind not in KINDS:
        raise _fail("unknown_kind", f"unknown card kind '{str(kind)[:64]}'")
    if not isinstance(params, dict):
        raise _fail("invalid_params", "params must be an object")
    try:
        size = len(json.dumps(params, ensure_ascii=False))
    except (TypeError, ValueError):
        raise _fail("invalid_params", "params must be JSON") from None
    if size > _PARAMS_MAX_BYTES:
        raise _fail("invalid_params", "params are too large")
    p = params
    out: dict[str, Any]
    f: dict[str, Any]
    if kind == KIND_SETTING_CHANGE:
        _only(p, {"setting_id", "path", "value", "op", "item"})
        if ("setting_id" in p) == ("path" in p):
            raise _fail("invalid_param", "give exactly one of 'setting_id' or 'path'")
        if "setting_id" in p:
            out = {"setting_id": _clean_str(p, "setting_id", max_len=200, pattern=_SETTING_ID_RE)}
        else:
            out = {"path": _clean_str(p, "path", max_len=200, pattern=_CONFIG_PATH_RE)}
        if "op" in p or "item" in p:
            # List membership: one item added to or removed from a string list.
            if "value" in p:
                raise _fail("invalid_param", "give either 'value' or 'op' with 'item', not both")
            if p.get("op") not in _LIST_OPS:
                raise _fail("invalid_param", "'op' must be 'add' or 'remove'")
            if not isinstance(p.get("item"), str):
                raise _fail("invalid_param", "'item' must be a string")
            out["op"] = p["op"]
            out["item"] = _clean_str(p, "item", max_len=_LIST_ITEM_MAX)
            return out
        if "value" not in p:
            raise _fail("missing_param", "'value' is required")
        if isinstance(p["value"], list):
            raise _fail("invalid_param", "'value' must be a scalar or a record")
        out["value"] = copy.deepcopy(p["value"])
        return out
    if kind == KIND_SCHEDULE_CREATE:
        _only(p, {"name", "message", "cron_expr", "at", "timezone"})
        if ("cron_expr" in p) == ("at" in p):
            raise _fail("invalid_param", "give exactly one of 'cron_expr' or 'at'")
        out = {
            "name": _clean_str(p, "name"),
            "message": _clean_str(p, "message", max_len=_TEXT_MAX),
        }
        if "at" in p:
            out["at"] = _clean_at(p)
            tz = _clean_str(p, "timezone", required=False, max_len=64, allow_empty=True)
        else:
            out["cron_expr"], tz = _clean_cron(p, required=True)
        if tz:
            out["timezone"] = tz
        return out
    if kind == KIND_SCHEDULE_UPDATE:
        _only(p, {"id", "fields"})
        job_id = _clean_str(p, "id", pattern=_ID_RE)
        fields = p.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise _fail("invalid_param", "'fields' must be a non-empty object")
        _only(fields, {"name", "message", "cron_expr", "timezone"}, "fields")
        f = {}
        if "name" in fields:
            f["name"] = _clean_str(fields, "name")
        if "message" in fields:
            f["message"] = _clean_str(fields, "message", max_len=_TEXT_MAX)
        if "cron_expr" in fields:
            f["cron_expr"] = _clean_cron(fields, required=True)[0]
        if "timezone" in fields:
            f["timezone"] = _clean_str(fields, "timezone", max_len=64, allow_empty=True) or ""
        return {"id": job_id, "fields": f}
    if kind == KIND_CREWMATE_CREATE:
        _only(p, {"name", "goal", "schedule", "model"})
        out = {
            "name": _member_name(p, "name", max_len=_CREWMATE_NAME_MAX),
            "goal": _clean_str(p, "goal", max_len=_CREWMATE_GOAL_MAX),
        }
        # Entitlement is judged where the pin is written: the create POST runs
        # the same model check crewmate.update's PUT does, so an id this account
        # cannot serve fails the card's first step and no Bot is made.
        model = _clean_str(p, "model", required=False, max_len=64, allow_empty=True)
        if model:
            out["model"] = model
        schedule = p.get("schedule")
        if schedule is not None:
            if not isinstance(schedule, dict):
                raise _fail("invalid_param", "'schedule' must be an object")
            _only(schedule, {"cron_expr", "timezone"}, "schedule")
            expr, tz = _clean_cron(schedule, required=True)
            out["schedule"] = {"cron_expr": expr, **({"timezone": tz} if tz else {})}
        return out
    if kind == KIND_CREWMATE_IMPORT:
        _only(p, set(KINDS[kind].params_schema["properties"]))
        if p.get("format_version") not in CREWMATE_FORMAT_VERSIONS:
            raise _fail("invalid_param", "'format_version' is not one this version reads")
        out = {
            "name": _member_name(p, "name", max_len=_CREWMATE_NAME_MAX),
            "format_version": p["format_version"],
        }
        for key, max_len in (("description", _CREWMATE_DESCRIPTION_MAX), ("sender", 64)):
            text = _clean_str(p, key, required=False, max_len=max_len, allow_empty=True)
            if text:
                out[key] = text
        if p.get("goal") is not None:
            out["goal"] = _goal_text(p, "goal", max_len=_LONG_TERM_GOAL_MAX, multiline=True)
        out.update(_import_parts(p))
        left_out = _str_list(p.get("not_imported", []), "not_imported", max_len=32)
        if not set(left_out) <= set(NOT_IMPORTED_CODES):
            raise _fail("invalid_param", "'not_imported' names a part this version does not know")
        if left_out:
            out["not_imported"] = left_out
        from kiro_crew import crewmate_carried

        carried = crewmate_carried.validate(p.get("carried"))
        if carried:
            if "bundle_sha256" not in out:
                raise _fail("invalid_param", "carried files need the file they came from")
            out["carried"] = carried
        return out
    if kind == KIND_CREWMATE_UPDATE:
        _only(p, {"name", "fields"})
        name = _member_name(p, "name")
        fields = p.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise _fail("invalid_param", "'fields' must be a non-empty object")
        _only(
            fields,
            {
                "description",
                "display_name",
                "model",
                "reasoning_effort",
                "approval_mode",
            },
            "fields",
        )
        f = {}
        for key in fields:
            f[key] = _clean_str(
                fields, key, max_len=_TEXT_MAX if key == "description" else 64, allow_empty=True
            )
        if "approval_mode" in f and f["approval_mode"] not in MEMBER_APPROVAL_MODES:
            raise _fail(
                "invalid_param",
                "'approval_mode' must be one of " + ", ".join(MEMBER_APPROVAL_MODES),
            )
        return {"name": name, "fields": f}
    if kind == KIND_CREWMATE_CAPABILITIES:
        _only(p, {"member", "draft", "origins"})
        member = _member_name(p, "member")
        draft = p.get("draft")
        if not isinstance(draft, dict):
            raise _fail("invalid_param", "'draft' must be an object")
        _only(draft, {"operations", "enroll"}, "draft")
        ops = draft.get("operations")
        if not isinstance(ops, list) or not ops or len(ops) > _MAX_CAPABILITY_OPS:
            raise _fail("invalid_param", "'draft.operations' must be a non-empty list")
        clean_ops = []
        for op in ops:
            if not isinstance(op, dict):
                raise _fail("invalid_param", "each operation must be an object")
            _only(op, {"section", "id", "action", "value"}, "operation")
            if op.get("action") not in ("set", "remove", "inherit"):
                raise _fail("invalid_param", "operation action must be set, remove or inherit")
            if not isinstance(op.get("section"), str) or not isinstance(op.get("id"), str):
                raise _fail("invalid_param", "operation needs section and id")
            if op["section"] == "toolsSettings":
                # A Bot's tool settings (its blocked commands among them) come off
                # only by a person's own Remove in its Abilities settings.
                raise _fail("invalid_param", "a Bot's tool settings are not changed by a card")
            if op["action"] == "set" and "value" not in op:
                raise _fail("invalid_param", "a set operation needs a value")
            clean_ops.append(copy.deepcopy(op))
        clean_draft: dict[str, Any] = {"operations": clean_ops}
        if "enroll" in draft:
            clean_draft["enroll"] = _clean_bool(draft, "enroll")
        out_caps: dict[str, Any] = {"member": member, "draft": clean_draft}
        if "origins" in p:
            try:
                out_caps["origins"] = _mate_catalog.clean_origins(p["origins"])
            except ValueError as exc:
                raise _fail("invalid_param", str(exc)) from None
        return out_caps
    if kind == KIND_CREWMATE_GOAL:
        _only(p, {"member", "long_term", "goal_id", "heartbeat"})
        out_goal: dict[str, Any] = {
            "member": _member_name(p, "member"),
            "long_term": _goal_text(p, "long_term", max_len=_LONG_TERM_GOAL_MAX, multiline=True),
        }
        if "heartbeat" in p:
            out_goal["heartbeat"] = _clean_bool(p, "heartbeat")
        if "goal_id" in p:
            if not _goals.is_goal_id(p["goal_id"]):
                raise _fail("invalid_param", "'goal_id' must be one of the Bot's goal ids")
            out_goal["goal_id"] = p["goal_id"]
        return out_goal
    if kind == KIND_CREWMATE_KEY_RESULTS:
        _only(p, {"member", "items"})
        raw = p.get("items")
        if not isinstance(raw, list) or not raw:
            raise _fail("invalid_param", "'items' must hold at least one key result")
        items: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                raise _fail("invalid_param", "each key result is {text, target, goal_ids?}")
            _only(item, {"text", "target", "goal_ids"}, "key result")
            kr: dict[str, Any] = {
                "text": _goal_text(item, "text", max_len=_KR_TEXT_MAX, multiline=False),
                "target": _goal_text(item, "target", max_len=_KR_VALUE_MAX, multiline=False),
            }
            if any((k["text"], k["target"]) == (kr["text"], kr["target"]) for k in items):
                raise _fail("invalid_param", "two key results have the same text and target")
            if "goal_ids" in item:
                links = item["goal_ids"]
                if not isinstance(links, list) or not all(_goals.is_goal_id(g) for g in links):
                    raise _fail("invalid_param", "'goal_ids' is a list of the Bot's goal ids")
                kr["goal_ids"] = list(dict.fromkeys(links))
            items.append(kr)
        return {"member": _member_name(p, "member"), "items": items}
    if kind == KIND_CREWMATE_CHECK_INS:
        _only(p, {"member", *CHECK_IN_FIELDS})
        out_ci: dict[str, Any] = {"member": _member_name(p, "member")}
        for key in ("daily", "weekly", "monthly", "heartbeat"):
            if key in p:
                out_ci[key] = _clean_bool(p, key)
        for key, low, high in (("weekday", 0, 6), ("month_day", 1, _goals.MAX_MONTH_DAY)):
            if key in p:
                v = p[key]
                if not isinstance(v, int) or isinstance(v, bool) or not low <= v <= high:
                    raise _fail("invalid_param", f"'{key}' must be {low} to {high}")
                out_ci[key] = v
        if "time" in p:
            t = p["time"]
            if not isinstance(t, str) or not _goals.is_check_in_time(t):
                raise _fail("invalid_param", "'time' must be HH:MM (24-hour)")
            out_ci["time"] = t
        if "interval" in p:
            if not _goals.is_heartbeat_interval(p["interval"]):
                raise _fail(
                    "invalid_param",
                    "'interval' must be one of "
                    + ", ".join(str(m) for m in _goals.HEARTBEAT_INTERVALS),
                )
            out_ci["interval"] = p["interval"]
        if len(out_ci) == 1:
            raise _fail("invalid_param", "give at least one check-in or its timing")
        return out_ci
    if kind == KIND_CREWMATE_DASHBOARD_PAGE:
        _only(p, {"member"})
        return {"member": _member_name(p, "member")}
    if kind == KIND_TEMPLATE_UPDATE:
        _only(p, {"template", "fields", "clear"})
        template = _clean_str(p, "template", pattern=_TEMPLATE_NAME_RE)
        clear = _template_clear(p)
        fields = p.get("fields")
        if fields is None and clear:
            # ``clear`` is a whole request on its own: a client that drops empty
            # containers delivers no ``fields`` when it held only ``[]`` values.
            fields = {}
        if not isinstance(fields, dict) or not (fields or clear):
            raise _fail(
                "invalid_param",
                "'fields' must be a non-empty object; to empty a list field, name it in 'clear'",
            )
        _only(fields, {*_TEMPLATE_LIST_FIELDS, "model"}, "fields")
        f = {}
        for key in _TEMPLATE_LIST_FIELDS:
            if key in fields:
                f[key] = _str_list(fields[key], key)
            if key in clear:
                if f.get(key):
                    raise _fail(
                        "invalid_param", f"'{key}' is named in 'clear' and given items in 'fields'"
                    )
                f[key] = []
        if "model" in fields:
            f["model"] = _clean_str(fields, "model", max_len=64, allow_empty=True)
        # Normalized to the plain replacement, so the preview, the apply step, the
        # person's edit and Undo read one shape whichever spelling the agent used.
        return {"template": template, "fields": f}
    if kind == KIND_TEMPLATE_MCP_SERVER:
        from kiro_crew import template_mcp_additions as _additions

        _only(p, {"template", "server", "entry", "origin", "mount_only"})
        out_srv: dict[str, Any] = {
            "template": _clean_str(p, "template", pattern=_TEMPLATE_NAME_RE),
            "server": _clean_str(p, "server") or "",
        }
        try:
            # The record's own rule, so a card never names a server the record
            # would refuse. One path segment, so no "/": the Undo names it in its path.
            _additions._check_server(out_srv["server"])
        except _additions.AdditionError:
            raise _fail(
                "invalid_param",
                "'server' can't be added to an agent template: use up to 64 letters, digits,"
                " '.', '_', '-' or ':', starting and ending with a letter or digit",
            ) from None
        if "mount_only" in p:
            if not isinstance(p["mount_only"], bool):
                raise _fail("invalid_param", "'mount_only' must be a boolean")
            if p["mount_only"]:
                out_srv["mount_only"] = True
        entry = p.get("entry")
        if not isinstance(entry, dict):
            raise _fail("invalid_param", "'entry' must be an object")
        try:
            # The record's own rule, so a card never carries an entry the record
            # would refuse, and never a trust key (autoApprove, allowedTools).
            out_srv["entry"] = _additions.validate_entry(entry)
        except _additions.AdditionError as exc:
            raise _fail("invalid_param", f"'entry' refused: {exc}") from None
        origin = p.get("origin")
        if not isinstance(origin, dict):
            raise _fail("invalid_param", "'origin' must be an object")
        _only(origin, {"source", "registry_id", "registry_name"}, "origin")
        source = origin.get("source")
        if source not in TEMPLATE_SERVER_SOURCES:
            raise _fail("invalid_param", "'origin.source' must be gateway or registry")
        if source == "registry":
            out_srv["origin"] = {
                "source": source,
                "registry_id": _clean_str(origin, "registry_id", max_len=200),
            }
            if origin.get("registry_name"):
                out_srv["origin"]["registry_name"] = _clean_str(origin, "registry_name", max_len=60)
        else:
            if len(origin) > 1:
                raise _fail(
                    "invalid_param",
                    "'origin.registry_id' and 'origin.registry_name' are only for a registry server",
                )
            out_srv["origin"] = {"source": source}
        return out_srv
    if kind == KIND_MCP_INSTALL:
        _only(p, {"provider", "id"})
        return {
            "provider": _clean_str(p, "provider", max_len=32, pattern=_SLUG_RE),
            "id": _clean_str(p, "id", max_len=256, pattern=_MCP_NAME_RE),
        }
    if kind == KIND_MCP_ADD_CUSTOM:
        _only(p, {"servers", "enable"})
        servers = p.get("servers")
        if not isinstance(servers, dict) or not servers or len(servers) > _MAX_CUSTOM_SERVERS:
            raise _fail("invalid_param", "'servers' must be a non-empty object of servers")
        clean: dict[str, Any] = {}
        for name, spec in servers.items():
            if not isinstance(name, str) or not valid_mcp_name(name):
                raise _fail("invalid_param", "invalid MCP server name")
            if not isinstance(spec, dict) or not (
                isinstance(spec.get("command"), str) or isinstance(spec.get("url"), str)
            ):
                raise _fail("invalid_param", f"server '{name}' needs a command or a url")
            _check_mcp_spec_shapes(name, spec)
            clean[name] = copy.deepcopy(spec)
        enable = p.get("enable", True)
        if not isinstance(enable, bool):
            raise _fail("invalid_param", "'enable' must be a boolean")
        return {"servers": clean, "enable": enable}
    if kind == KIND_MCP_SERVER:
        return _mcp_server_kind.clean_params(p)
    if kind == KIND_HOOK_CREATE:
        return _hook_kind.clean_params(p)
    if kind == KIND_PROJECT_MCP_SERVER:
        return _project_mcp_kind.clean_params(p)
    if kind == _restart_kind.KIND_RESTART_GATEWAY:
        return _restart_kind.clean_params(p)
    if kind in _owner_kinds.KINDS:
        return _owner_kinds.clean(kind, p)
    if kind in _app_kinds.KINDS:
        return _app_kinds.clean(kind, p)
    if kind in _skill_kinds.KINDS:
        return _skill_kinds.clean(kind, p)
    if kind == KIND_CREWMATE_MEMORY:
        return _memory_kind.clean_params(p)
    if kind == KIND_MEMORY_SEND:
        return _memory_send_kind.clean_params(p)
    if kind == KIND_MCP_TOGGLE:
        _only(p, {"name", "server", "tool", "enabled"})
        enabled = _clean_bool(p, "enabled")
        if "tool" in p or "server" in p:
            if "name" in p:
                raise _fail("invalid_param", "give either name, or server and tool")
            return {
                "server": _clean_str(p, "server", pattern=_MCP_NAME_RE),
                "tool": _clean_str(p, "tool", max_len=256, pattern=_MCP_NAME_RE),
                "enabled": enabled,
            }
        return {"name": _clean_str(p, "name", pattern=_MCP_NAME_RE), "enabled": enabled}
    if kind == KIND_THEME_INSTALL:
        return _theme_install_kind.clean_params(p)
    if kind == KIND_CONNECTION_CONNECT:
        _only(p, {"slug"})
        return {"slug": _clean_str(p, "slug", max_len=64, pattern=_SLUG_RE)}
    if kind == KIND_SECRET_SAVE:
        # No ``value`` field exists: a secret's value is typed by the person into
        # the card and sent by the browser straight to the vault route.
        _only(p, {"name"})
        return {"name": _clean_str(p, "name", max_len=_NAME_MAX)}
    if kind == KIND_TRUST_APP:
        _only(p, {"name", "repository"})
        out = {"name": _clean_str(p, "name", max_len=64, pattern=_APP_NAME_RE)}
        repo = _clean_str(p, "repository", required=False, max_len=512)
        if repo:
            out["repository"] = repo
        return out
    if kind == KIND_FOLDER_STEERING:
        _only(p, {"folder", "steering_dirs", "clear"})
        folder = _clean_str(p, "folder", pattern=_ID_RE)
        if _clean_bool(p, "clear", required=False):
            # The spelling of ``steering_dirs: []`` that survives a client which drops
            # an empty list, normalized to that list so every later step reads one shape.
            if p.get("steering_dirs"):
                raise _fail(
                    "invalid_param", "'clear' empties the list, so give it without 'steering_dirs'"
                )
            return {"folder": folder, "steering_dirs": []}
        if "steering_dirs" not in p:
            raise _fail(
                "invalid_param",
                "'steering_dirs' is required; to empty the list, pass 'clear': true",
            )
        return {
            "folder": folder,
            "steering_dirs": _str_list(
                p.get("steering_dirs"), "steering_dirs", max_len=FOLDER_STEERING_DIR_MAX
            ),
        }
    if kind == KIND_WORKFLOW_SAVE:
        _only(p, {"source", "name", "description", "slug"})
        out = {
            "source": _workflow_source(p),
            "name": _clean_str(p, "name", max_len=_NAME_MAX),
            "description": _clean_str(
                p, "description", required=False, max_len=_TEXT_MAX, allow_empty=True
            )
            or "",
        }
        slug = _clean_str(
            p, "slug", required=False, max_len=64, pattern=_WORKFLOW_SLUG_RE, allow_empty=True
        )
        if slug:
            out["slug"] = slug
        return out
    if kind == KIND_WORKFLOW_UPDATE:
        _only(p, {"workflow", "source", "name", "description"})
        out = {
            "workflow": _clean_str(p, "workflow", max_len=128, pattern=_SLUG_RE),
            "source": _workflow_source(p),
        }
        if "name" in p:
            out["name"] = _clean_str(p, "name", max_len=_NAME_MAX)
        if "description" in p:
            out["description"] = (
                _clean_str(p, "description", max_len=_TEXT_MAX, allow_empty=True) or ""
            )
        return out
    # KIND_DENIED_COMMAND
    action = p.get("action")
    if action == "add":
        _only(p, {"action", "pattern", "note"})
        pattern = _clean_str(p, "pattern", max_len=_PATTERN_MAX)
        try:
            re.compile(pattern or "")
        except re.error:
            raise _fail("invalid_param", "'pattern' is not a valid regex") from None
        note = _clean_str(p, "note", required=False, max_len=200, allow_empty=True) or ""
        return {"action": "add", "pattern": pattern, "note": note}
    if action == "toggle":
        _only(p, {"action", "id", "enabled"})
        return {
            "action": "toggle",
            "id": _clean_str(p, "id", pattern=_ID_RE),
            "enabled": _clean_bool(p, "enabled"),
        }
    raise _fail("invalid_param", "'action' must be 'add' or 'toggle'")


def valid_mcp_name(name: str) -> bool:
    return (
        bool(name)
        and len(name) <= _NAME_MAX
        and ".." not in name
        and bool(_MCP_NAME_RE.fullmatch(name))
    )


def check_editable(kind: str, old: dict[str, Any], new: dict[str, Any]) -> None:
    """Refuse a re-preview that changes a field the kind does not mark editable."""
    editable = set(KINDS[kind].editable)
    for key in set(old) | set(new):
        if key not in editable and old.get(key) != new.get(key):
            raise _fail("field_not_editable", f"'{key}' cannot be changed on this card")
