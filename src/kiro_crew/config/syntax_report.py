"""Name a JSON syntax error in ``config.json`` / ``config.local.json`` for a person.

The loader treats a file that does not parse as absent: it logs one WARNING per
load, marks the file degraded and runs on defaults, which leaves the file itself
untouched. That is the right recovery, but nothing told the person who saved the
broken file: the terminal and the dashboard both read "all systems running" while
every setting they had made was ignored. :func:`find_config_syntax_errors` reads
the two hand-edited files as the person sees them on disk and returns one
:class:`ConfigSyntaxError` per file that does not parse, carrying the path, the
line and column, and one concrete fix. The gateway prints it at start and posts it
as a bell note (``notifications/config_syntax_note.py``).

Read-only: the broken copy is never repaired or moved here. No text from the file is
quoted: the report reaches the terminal, the log and the bell, and the line that
fails to parse is the one most likely to hold a value in a shape no masking
recognises (unquoted, or half-quoted).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from kiro_crew.config import loosening_provenance
from kiro_crew.config.loader_locations import config_local_path, config_path
from kiro_crew.config.resolution import ConfigNotUtf8Error
from kiro_crew.user_json import strip_utf8_bom


def _read_regular_config_bytes(path: Path) -> bytes:
    """The bytes of *path*, refusing a *path* that is not a regular file.

    A name pointed at a FIFO or ``/dev/zero`` raises ``OSError`` here, as the
    loader's own read does, instead of blocking or never ending. An absent file
    raises ``FileNotFoundError``.
    """
    return loosening_provenance.read_regular_with_retry(path)


def _serves_endorsed_copy(leaf: str, disk: bytes) -> bool:
    """True when the loader parses the gateway-endorsed copy of *leaf*, not *disk*.

    Where the sandbox seals these files, a file that differs from its endorsed copy
    loads as that copy (``loosening_provenance.reconcile``), so a broken hand edit
    leaves the last approved settings in effect rather than defaults. A copy that
    cannot be read, or does not parse either, leaves the loader on its degraded path.
    Which bytes are served is the loader's own answer, asked of ``reconcile``.
    """
    try:
        served = loosening_provenance.reconcile(leaf, disk)
    except OSError:
        return False
    if served == disk:
        return False
    try:
        json.loads(strip_utf8_bom(served.decode("utf-8")))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return True


def position_sentence(path: Path | str, line: int, column: int, message: str) -> str:
    """The one sentence that says where a config file stops parsing and the parser's reason."""
    return f"{path} has a JSON syntax error on line {line}, column {column}: {message}."


@dataclass(frozen=True)
class ConfigSyntaxError:
    """One config file that does not parse as JSON, and where."""

    path: Path
    line: int
    column: int
    message: str
    fix: str
    #: ``<path>.bak`` when one exists: the copy the last settings migration took,
    #: which can be older than the edit that broke the file.
    backup: Path | None = None
    #: True for ``config.local.json``: the loader keeps ``config.json`` and drops
    #: only the overlay, so its settings are not on defaults.
    overlay: bool = False
    #: True when the loader serves the gateway-endorsed copy instead of this file:
    #: the last approved settings are in effect and the edit waits for review.
    endorsed: bool = False
    #: Set when the file does not decode as UTF-8, so no JSON was parsed.
    not_utf8: ConfigNotUtf8Error | None = None

    def summary(self) -> str:
        """One line: the file, the position and the parser's reason."""
        if self.not_utf8 is not None:
            return self.not_utf8.summary()
        return position_sentence(self.path, self.line, self.column, self.message)

    def explain(self) -> str:
        """The summary and the fix, for a terminal or a note body."""
        lines = [self.summary()]
        if self.endorsed:
            # A pending edit is applied only through Settings > Security; a restart
            # alone keeps serving the endorsed copy.
            lines.append(
                "Kiro Crew is ignoring this edit and running on the last settings it "
                "approved; it will not save over the file until you apply or discard the edit."
            )
            lines.append(
                f"To fix it: {self.fix}, save the file, then apply the change in "
                "Settings > Security (or run `kirocrew config pending`)."
            )
            self._append_backup(lines)
            return "\n".join(lines)
        # The gateway and dashboard writers refuse a file that does not parse (``save``
        # and ``read_config_for_update`` raise ConfigReadError). The interactive
        # ``config set --local`` (the overlay) and ``config set --file`` (config.json)
        # reset a corrupt file on purpose (``on_corrupt="reset"`` in ``cli_config``).
        if self.overlay:
            ignored = (
                "Kiro Crew is ignoring the overrides in this file and running on config.json alone"
            )
            resetter = "`kirocrew config set --local`"
        else:
            ignored = "Kiro Crew is ignoring this file and running on default settings in its place"
            resetter = "`kirocrew config set --file`"
        lines.append(
            f"{ignored}; it will not save over the file until it parses again, "
            f"but {resetter} replaces it."
        )
        lines.append(f"To fix it: {self.fix}, save the file, then restart Kiro Crew.")
        self._append_backup(lines)
        return "\n".join(lines)

    def _append_backup(self, lines: list[str]) -> None:
        if self.backup is not None:
            lines.append(
                f"An earlier copy from a settings migration is at {self.backup}; "
                "it may be older than your last edit."
            )


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _column_of(text: str, pos: int) -> int:
    return pos - (text.rfind("\n", 0, pos) + 1) + 1


def _ends_its_line(text: str, pos: int) -> bool:
    """True when only whitespace follows *pos* up to the end of its line."""
    newline = text.find("\n", pos + 1)
    return not text[pos + 1 : newline if newline >= 0 else len(text)].strip()


def _previous_token(text: str, pos: int) -> int:
    """The index of the last non-whitespace character before *pos*, or -1."""
    i = min(pos, len(text)) - 1
    while i >= 0 and text[i].isspace():
        i -= 1
    return i


def _fix_for(text: str, err: json.JSONDecodeError) -> str:
    """One concrete edit for the commonest hand-edit mistakes, else a generic one.

    "At the end of line N" is said only when the token it is about ends that line;
    on a line that goes on (a one-line file), the edit is placed by its column. A
    comma is added only before a next value (not at the end of the file, where a
    bracket is missing, nor before a closing bracket that does not match), and
    removed only when a closing bracket follows it.
    """
    prev = _previous_token(text, err.pos)
    at = text[err.pos : err.pos + 1]
    if (
        err.msg.startswith("Expecting ',' delimiter")
        and prev >= 0
        and at.strip()
        and at not in "}]"
    ):
        if _ends_its_line(text, prev):
            return f"add a comma at the end of line {_line_of(text, prev)}"
        return f"add a comma on line {err.lineno} just before column {err.colno}"
    comma = -1
    if err.msg.startswith("Illegal trailing comma"):
        # Python 3.13+ names the trailing comma itself.
        comma = err.pos if at == "," else prev
    elif err.msg.startswith(("Expecting property name", "Expecting value")) and at in ("}", "]"):
        comma = prev
    if comma >= 0 and text[comma] == ",":
        if _ends_its_line(text, comma):
            return f"remove the comma at the end of line {_line_of(text, comma)}"
        return (
            f"remove the comma on line {_line_of(text, comma)} at column {_column_of(text, comma)}"
        )
    return f"correct the JSON on line {err.lineno} at column {err.colno}"


def syntax_error_in(path: Path, *, overlay: bool = False) -> ConfigSyntaxError | None:
    """The syntax error in the config file at *path*, or None when it parses or is absent.

    A file that is not UTF-8 is reported too, at the first byte that does not decode.

    Read as the person sees it on disk, BOM dropped: the report is about the bytes
    they edited. Line ends are read as the loader's ``read_config_text`` reads them,
    with universal newlines, so a lone CR ends a line as it does in an editor and the
    line and column are the ones the live watcher's note names. The endorsed-copy
    check gets the bytes as read. Read through :func:`_read_regular_config_bytes`, so
    a name pointed at a FIFO or a device is refused instead of blocking or never
    ending. An absent or unreadable file is the loader's warning to give, not a syntax
    error, so it reads as None here.
    """
    not_utf8: ConfigNotUtf8Error | None = None
    try:
        disk = _read_regular_config_bytes(path)
        text = strip_utf8_bom(disk.decode("utf-8")).replace("\r\n", "\n").replace("\r", "\n")
        json.loads(text)
        return None
    except (OSError, RecursionError):
        return None
    except UnicodeDecodeError as err:
        not_utf8 = ConfigNotUtf8Error(path, err)
        line, column, message = not_utf8.line, not_utf8.column, "not UTF-8 text"
        fix = not_utf8.fix
    except json.JSONDecodeError as err:
        line, column, message, fix = err.lineno, err.colno, err.msg, _fix_for(text, err)
    backup = Path(str(path) + ".bak")
    return ConfigSyntaxError(
        path=path,
        line=line,
        column=column,
        message=message,
        fix=fix,
        backup=backup if backup.is_file() else None,
        overlay=overlay,
        endorsed=_serves_endorsed_copy(
            (
                loosening_provenance.LEAF_CONFIG_LOCAL
                if overlay
                else loosening_provenance.LEAF_CONFIG
            ),
            disk,
        ),
        not_utf8=not_utf8,
    )


#: The longest text the repeat scan parses, in characters or bytes; a longer one is
#: not scanned. A text this long of nothing but small arrays, the slowest shape,
#: took the scan about 0.1 s where it was measured.
REPEAT_SCAN_MAX = 256 * 1024
#: How many repeated names one warning lists, and how much of each. The scan stops
#: at one more, which is how the warning knows there are more.
_REPEATS_NAMED = 10
_REPEAT_NAME_CHARS = 80


def repeated_keys(text: str | bytes) -> tuple[str, ...]:
    """The dotted names of the object members *text* gives more than once, in file order.

    At most eleven: the scan stops there.

    A JSON object that names a member twice still parses: ``json.loads`` keeps the
    last copy and says nothing, so a section pasted twice into ``config.json`` loads
    as its second copy alone. This names each such member (``hooks``,
    ``agent.approval_mode``, ``agents.a.tags[0].id``) and never a value. A repeat
    inside a copy that itself lost to a later copy is not named: the member that
    holds it is.

    Reads *text* only and parses it a second time, so the document the loader
    builds is never the one inspected here. The cost is one more parse of at most
    :data:`REPEAT_SCAN_MAX` characters, and one walk of its objects when one of
    them repeats a name. A longer text, one that does not parse and one nested too
    deep name nothing.
    """
    if len(text) > REPEAT_SCAN_MAX:
        return ()
    # Each object that repeats a name, kept alive so its ``id`` stays its own.
    found: list[tuple[dict, list[str]]] = []

    def _collect(pairs: list[tuple[str, object]]) -> dict:
        members = dict(pairs)
        if len(members) != len(pairs):
            seen: set[str] = set()
            names: dict[str, None] = {}
            for name, _value in pairs:
                if name in seen:
                    names[name] = None
                seen.add(name)
            found.append((members, list(names)))
        return members

    try:
        root = json.loads(text, object_pairs_hook=_collect)
    except (ValueError, RecursionError):
        return ()
    if not found or not isinstance(root, (dict, list)):
        return ()
    repeats = {id(members): names for members, names in found}
    dotted: list[str] = []
    # An explicit stack, since a walk by recursion could fail on nesting the parser
    # took. Only objects and arrays with members are walked, and each entry links to
    # its parent's, so a path is built only for an object that repeats a name.
    stack: list[tuple[dict | list, tuple | None]] = [(root, None)]
    while stack and len(dotted) <= _REPEATS_NAMED:
        node, link = stack.pop()
        if id(node) in repeats:
            parts = []
            at = link
            while at is not None:
                at, part = at
                parts.append(f"[{part}]" if isinstance(part, int) else f".{part}")
            prefix = "".join(reversed(parts))
            dotted.extend(f"{prefix}.{name}".removeprefix(".") for name in repeats[id(node)])
        members = node.items() if isinstance(node, dict) else enumerate(node)
        inner = [(value, (link, at)) for at, value in members if type(value) in (dict, list)]
        stack.extend(reversed([entry for entry in inner if entry[0]]))
    return tuple(dotted[: _REPEATS_NAMED + 1])


def log_repeated_keys(log: logging.Logger, file_name: str, text: str | bytes) -> tuple[str, ...]:
    """Warn once on *log* that *file_name* repeats the members :func:`repeated_keys` finds.

    Only names are logged, as ``repr`` and cut short, so a name that holds a line
    break cannot start a log line of its own. Returns the names; nothing is logged
    for a text with none. Never raises: the scan only reports, so a failure in it
    reads as no repeat and the load that called it goes on.
    """
    try:
        names = repeated_keys(text)
    except Exception:  # noqa: BLE001 - reporting must not fail the load
        return ()
    if names:
        shown = ", ".join(repr(name[:_REPEAT_NAME_CHARS]) for name in names[:_REPEATS_NAMED])
        log.warning(
            "Config: %s names these keys more than once: %s%s. The last copy of each is "
            "in effect and the earlier copies are ignored. Remove the copies you do not want.",
            file_name,
            shown,
            " and more" if len(names) > _REPEATS_NAMED else "",
        )
    return names


def config_unreadable_fields() -> dict[str, str | int]:
    """Where ``config.json`` stops parsing, for a refused save's answer. BLOCKING: reads it.

    Always the file's path; the line, column and the parser's reason when the file
    does not parse. A file that parses but still can't be read as settings (not one
    object, not UTF-8, no read permission) has no JSON position, so only the path. The
    page that drew a screen before the app builds its sentence from these, since
    the bell note that names the line can't be opened from there.
    """
    path = config_path()
    found = syntax_error_in(path)
    if found is None or found.not_utf8 is not None:
        return {"path": str(path)}
    return {"path": str(path), "line": found.line, "column": found.column, "reason": found.message}


def find_config_syntax_errors() -> list[ConfigSyntaxError]:
    """The syntax errors in ``config.json`` then ``config.local.json``. BLOCKING: reads files."""
    found = [
        syntax_error_in(config_path()),
        syntax_error_in(config_local_path(), overlay=True),
    ]
    return [err for err in found if err is not None]
