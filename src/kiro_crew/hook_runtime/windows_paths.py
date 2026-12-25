"""The Windows path screens: UNC shape, the extended-length fold, the trusted-root
probe gate, the read tier's unfamiliar-share test and the drive letters mapped to a
share, OS-layer representability and one link target's normalization.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

import ntpath
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _APPROVER_PRESENT,
        _DRIVE_ABS_RE,
        _DRIVE_PREFIX_RE,
        _MAX_SCREENED_PATH_DEPTH,
        ToolCall,
        _unc_agents_root,
        _unc_data_home_root,
        logger,
        target_paths,
    )


def is_unc_shape(raw: str) -> bool:
    """True for a UNC-shaped path: two leading separators, either style.

    One exception, because Windows ``os.readlink`` returns an ordinary local target in
    EXTENDED-LENGTH form -- ``\\\\?\\C:\\Users\\...`` -- which starts with two separators and
    would otherwise be judged a network share, refusing every local symlink as if it reached a
    host over SMB. A real UNC in that form is ``\\\\?\\UNC\\server\\share``; ``\\\\?\\C:`` is a
    LOCAL drive path. So a ``\\\\?\\`` prefix whose remainder is drive-absolute (``C:\\...``) is
    NOT a share. The distinction is exactly the one the readlink-chain walker already draws
    (``\\\\?\\UNC\\`` -> share, ``\\\\?\\<drive>:`` -> local): ``\\\\?\\UNC\\...`` stays a share,
    and other extended namespaces (``\\\\?\\GLOBALROOT\\...``, ``\\\\?\\Volume{guid}\\...``,
    device paths) stay shaped-as-UNC so they are refused fail-closed rather than admitted as
    local. The fold is case-insensitive because the OS honours the ``UNC`` component that way.

    The NT-namespace prefix ``\\??\\`` gets the same answer: ``\\??\\UNC\\server\\share`` names
    a share and ``\\??\\C:\\...`` a local drive, so only a drive-absolute remainder is local.
    """
    if len(raw) >= 4 and raw[:4] in ("\\\\?\\", "\\??\\"):
        # Extended-length or NT-namespace prefix. A drive-absolute remainder is a plain local
        # path, not a share; ``UNC\...`` and every other namespace remain UNC-shaped (refused).
        return not _DRIVE_ABS_RE.match(raw[4:])
    return len(raw) >= 2 and raw[0] in "\\/" and raw[1] in "\\/"


def unc_root_refused(raw: str) -> bool:
    """Whether a project root names a network share this host must not resolve.

    Windows only: there any two leading separators (``\\\\h\\s``, ``//h/s``,
    ``/\\h\\s``) name a host, and resolving the text opens a connection to it.
    On POSIX a doubled leading slash is an ordinary local path. Three roots stay
    allowed: a WSL distro (``\\\\wsl.localhost\\<distro>``, ``\\\\wsl$\\<distro>``),
    which Windows serves from the local machine; a share under a root this
    gateway writes to (:func:`unc_probe_allowed`); and a share a drive letter of
    this logon session is mapped to, as a folder's project directory admits it
    (``chat_folders_paths._validate_project_dir``): a mapped drive's folder
    resolves to that spelling. The text itself is never resolved; it is judged as
    ``realpath`` normalizes it before opening it, so ``/??/UNC/h/s`` and
    ``/./??/UNC/h/s`` count as the ``\\??\\UNC\\h\\s`` they become. The first call
    resolves and caches the gateway's own trusted roots, so an async caller runs
    it off the loop.
    """
    if os.name != "nt":
        return False
    try:
        raw = ntpath.normpath(raw)
    except ValueError:  # a NUL byte: realpath cannot open the text either
        return False
    if not is_unc_shape(raw):
        return False
    # "\\host\distro\..." splits to ["", "", host, distro, ...].
    parts = raw.split("\\")
    if (
        len(parts) >= 4
        and parts[2].casefold() in ("wsl.localhost", "wsl$")
        and parts[3] not in ("", ".", "..")
    ):
        return False
    if unc_probe_allowed(raw):
        return False
    # A spelling with no "\\server\share" of its own ("\??\UNC\...") matches no mapping.
    share = _share_of(raw)
    return not share or share not in _mapped_shares()


def _fold_extended_length_local(raw: str) -> str:
    r"""Fold a ``\\?\<drive>:\...`` extended-length LOCAL path to plain ``<drive>:\...``.

    Only a DRIVE-absolute remainder is folded. ``\\?\UNC\...`` and every other
    extended namespace (``\\?\GLOBALROOT\...``, ``\\?\Volume{guid}\...``, device
    paths) are returned unchanged, so ``is_unc_shape`` still reports them
    UNC-shaped and the UNC trusted-root gate refuses them fail-closed --
    stripping the prefix there would launder a share (or a kernel object) into a
    local-looking string. The lexical twin of the readlink-target ``\\?\`` fold
    in :func:`validate_file_path`; a cheap string test with no filesystem or
    network I/O.
    """
    if len(raw) >= 4 and raw[:4] == "\\\\?\\" and _DRIVE_ABS_RE.match(raw[4:]):
        return raw[4:]
    return raw


def unc_probe_allowed(raw: str) -> bool:
    """Whether a UNC-shaped path may touch the filesystem on Windows.

    A UNC path names a HOST, so resolving or stat-ing untrusted text
    (``\\\\evil\\share\\x.png`` or ``//evil/share/x.png`` echoed in any message
    or query) makes Windows open an SMB connection to that host -- an outbound
    credential probe the attacker controls. Filesystem access is therefore
    restricted to UNC paths under directories this gateway itself writes to:
    the data home (on a roaming profile the home directory is itself a UNC
    share, the one legitimate source of UNC attachment paths), the temp
    directory (channel-side image staging), and the kiro agents directory
    (``apps.bridges._register_agents`` and ``agent.rebuild_agent_config``
    write the managed specs there -- see ``kiro_agents_dir()``'s docstring;
    on a roaming profile it sits on the same UNC share as the data home, and
    without it every user-level agent spec read is silently refused).
    The comparison is purely lexical (``normpath``/``normcase``) and BOTH
    resolving roots are memoized per configuration (``_unc_data_home_root``,
    ``_unc_agents_root``), so this check never touches the network itself.
    """
    try:
        cand = os.path.normcase(os.path.normpath(raw))
    except (ValueError, OSError):
        return False
    roots: tuple[Path, ...] = (Path(tempfile.gettempdir()),)
    for extra in (_unc_data_home_root(), _unc_agents_root()):
        if extra is not None:
            roots += (extra,)
    for root in roots:
        rootn = os.path.normcase(os.path.normpath(str(root)))
        if not is_unc_shape(rootn):
            continue
        if cand == rootn or cand.startswith(rootn.rstrip("\\/") + os.sep):
            return True
    return False


def _share_text(raw: str) -> str | None:
    r"""*raw* with every ``/`` as ``\`` and a share's namespace spelling as ``\\host\...``.

    After ``\\?\``, ``\??\`` or ``\\.\`` the object namespace's links are followed by
    name alone, case-insensitively: ``Global\`` stays in that namespace and
    ``GLOBALROOT\`` goes to its root, where ``GLOBAL??\``, ``??\`` and ``DosDevices\``
    lead back. ``UNC\`` in the namespace, or a redirector under the root's ``Device\``
    (``Mup``, ``LanmanRedirector``, ``WebDavRedirector``, past any ``;`` parts), opens
    ``\\host\share``. Any other name in the namespace (a drive letter, ``Volume{...}``,
    ``pipe``), ``SystemRoot`` and a disk, pipe, mailslot or null device under ``Device\`` name
    this machine: *raw* comes back unchanged. ``None`` for anything else under the
    root, which no string can place, and for a namespace path with an empty, ``.``,
    ``..`` or dot- or space-ended part: Windows rewrites those parts before opening a
    ``\\.\`` path (``\\.\pipe\..\UNC\h\s`` opens ``\\h\s``). A UNC path's run of
    separators is one, as Windows reads it.
    """
    text = raw.replace("/", "\\")
    if text[:4] not in ("\\\\?\\", "\\??\\", "\\\\.\\"):
        if text[:2] == "\\\\":
            text = "\\\\" + "\\".join(part for part in text[2:].split("\\") if part)
        return text
    if any(
        part in ("", ".", "..") or part[-1] in ". " for part in text[4:].rstrip("\\").split("\\")
    ):
        return None
    rest, at_root = text[4:], False
    while rest:
        name, _, tail = rest.partition("\\")
        name = name.upper()
        if not at_root and name == "UNC":
            return "\\\\" + tail
        if not at_root and name in ("GLOBAL", "GLOBALROOT"):
            rest, at_root = tail, name == "GLOBALROOT"
        elif not at_root:
            break
        elif name in ("GLOBAL??", "??", "DOSDEVICES"):
            rest, at_root = tail, False
        elif name == "SYSTEMROOT":
            break
        elif name != "DEVICE":
            return None
        else:
            device, _, path = tail.partition("\\")
            device = device.upper()
            if device in ("MUP", "LANMANREDIRECTOR", "WEBDAVREDIRECTOR"):
                while path.startswith(";"):
                    path = path.partition("\\")[2]
                return "\\\\" + path
            stem = device.rstrip("0123456789")
            disks = ("HARDDISKVOLUME", "HARDDISKVOLUMESHADOWCOPY", "HARDDISK", "CDROM", "FLOPPY")
            if (stem != device and stem in disks) or device in ("NAMEDPIPE", "MAILSLOT", "NULL"):
                break
            return None
    return text


def _unc_folder_holds(folder: str, cand: str) -> bool:
    """Whether the UNC-shaped *folder* is the normalized *cand* or a folder above it."""
    if not is_unc_shape(folder):
        return False
    text = _share_text(folder)
    if text is None:
        return False
    try:
        root = os.path.normcase(os.path.normpath(text))
    except (ValueError, OSError):
        return False
    return cand == root or cand.startswith(root.rstrip("\\/") + os.sep)


def share_read_needs_card(raw: str, *, project_dir: str = "") -> bool:
    r"""Whether a read of *raw* asks first on Windows: a network share no place below covers.

    Opening ``\\host\share\...`` (also ``//host/share``, ``\\?\UNC\host\share``,
    ``\??\UNC\host\share`` and the other namespace spellings :func:`_share_text`
    reads) makes Windows sign in to that host, so the read-only tier
    leaves such a read to the approval card instead of approving it. These places
    keep the auto-approval, checked in this order:

    * a folder under :func:`unc_probe_allowed` (the data home, temp, the agents folder);
    * a WSL distro's own files, ``\\wsl.localhost\<distro>`` and ``\\wsl$\<distro>``,
      which this machine serves rather than a host on the network;
    * the user's home folder when it is itself a share (a roaming profile);
    * at or under *project_dir*, the session's own folder as the host holds it;
    * a share a drive letter of this logon session is mapped to (:func:`_mapped_shares`).

    Lexical only: ``normpath``/``normcase`` and the mapped-drive table, never a stat,
    a resolve or an open of *raw*. Off Windows ``//x/y`` is a local path: ``False``.
    """
    if os.name != "nt" or not is_unc_shape(raw):
        return False
    text = _share_text(raw)
    if text is None:
        # An object-namespace path no string can place may reach a share: it asks too.
        return True
    parts = text.split("\\")
    if parts[1] == "??" or parts[2] in ("?", "."):
        # A device or volume namespace (``\\?\Volume{...}``, ``\\.\pipe``) names
        # this machine, not a share: its verdict is the classifier's.
        return False
    if len(parts) < 4 or not parts[2] or not parts[3]:
        # No host or no share (a bare ``//``, one ``\\s`` regex escape): nothing to sign in to.
        return False
    if (
        len(parts) >= 4
        and parts[2].casefold() in ("wsl.localhost", "wsl$")
        and parts[3] not in ("", ".", "..")
    ):
        return False
    if unc_probe_allowed(text):
        return False
    try:
        cand = os.path.normcase(os.path.normpath(text))
    except (ValueError, OSError):
        return True
    if _unc_folder_holds(os.path.expanduser("~"), cand) or _unc_folder_holds(project_dir, cand):
        return False
    return _share_of(text) not in _mapped_shares()


def _command_words(command: str) -> list[str]:
    r"""The words of a shell line, each also without an option name or a provider prefix.

    The words of each of these readings of the line count, every one reading the line
    itself, where a typographic quote (U+201C to U+201E, U+2018 to U+201B) is a plain
    character, and the two that say so also its ASCII copy, those quotes read as ASCII
    ones:

    * as PowerShell passes them, on the line and on its ASCII copy: ``; | & < > ,`` and
      any space splitting words, a ``"..."`` or ``'...'`` span keeping its spaces in one
      word and an unclosed quote running to the end;
    * on the line alone, the same ``"`` and ``'`` quoting with only ``; | & < > ,``, a
      space, tab, CR or LF splitting words, and once more with only ``"`` quoting and a
      ``^`` outside a ``"`` span dropped (``^^`` keeps one);
    * as cmd.exe passes the line to a program: every CR deleted, ``"`` toggling its quote
      state and ``^x`` outside that state giving ``x`` (a ``^"`` gives a ``"`` that toggles
      nothing); that line then read as the program's argv, ``"`` quoting (an unclosed
      quote running to the end) and only a space or tab splitting words;
    * as bash passes them: ``'...'`` literal, a ``\`` inside ``"..."`` escaping only
      ``$``, a backtick, ``"``, ``\`` and a line break, ``\x`` outside quotes giving ``x``,
      a ``$`` outside quotes right before a quote dropped (``$'...'`` escapes, an
      expansion, are not decoded), and only a space, tab or LF and ``| & ; ( ) < >``
      splitting words, so a CR or a no-break space stays in one;
    * with quotes and backticks dropped and ``; | & < > ,`` and any space splitting, on
      the line and on its ASCII copy, so the pieces a shell joins are judged joined and
      cmd.exe's plain ``'`` is read too.

    A word also counts as the text after its last ``::`` (PowerShell's ``FileSystem::``),
    after the first ``:`` of an option (``-Path:x``, ``/g:x``, PowerShell's en, em and bar
    dashes too), after its first ``=`` (``--file=x``) and, when one of those dashes and a
    character that is not one start it, after those two (``-f//host/share/x``), so an
    option's value is judged as the path it names.
    """
    plain = command.translate(
        str.maketrans("\u201c\u201d\u201e\u2018\u2019\u201a\u201b", "\"\"\"''''")
    )
    passed: list[str] = []
    for line, quotes, blanks, caret in (
        (command, "\"'", "", False),
        (plain, "\"'", "", False),
        (command, "\"'", " \t\r\n", False),
        (command, '"', " \t\r\n", True),
    ):
        pieces, word, quote, escaped = [], "", "", False
        for char in line:
            if caret and char == "^" and not quote and not escaped:
                escaped = True
                continue
            escaped = False
            if char == quote:
                quote = ""
            elif quote:
                word += char
            elif char in quotes:
                quote = char
            elif (char in blanks if blanks else char.isspace()) or char in ";|&<>,":
                pieces.append(word)
                word = ""
            else:
                word += char
        passed += filter(None, (*pieces, word))
    line, quoted, escaped = "", False, False
    for char in command.replace("\r", ""):
        if escaped:
            line += char
            escaped = False
        elif char == "^" and not quoted:
            escaped = True
        else:
            line += char
            quoted ^= char == '"'
    pieces, word = [], ""
    for index, span in enumerate(line.split('"')):
        if index % 2:
            word += span
        else:
            first, *rest = span.replace("\t", " ").split(" ")
            word += first
            for piece in rest:
                pieces.append(word)
                word = piece
    passed += filter(None, (*pieces, word))
    pieces, word, quote, escaped = [], "", "", False
    for index, char in enumerate(command):
        if escaped:
            escaped = False
            if quote and char not in '$`"\\\n':
                word += "\\" + char
            elif char != "\n":
                word += char
        elif char == "\\" and quote != "'":
            escaped = True
        elif char == quote:
            quote = ""
        elif quote:
            word += char
        elif char in "'\"":
            quote = char
        elif char in " \t\n|&;()<>":
            pieces.append(word)
            word = ""
        elif char != "$" or command[index + 1 : index + 2] not in ("'", '"'):
            word += char
    passed += filter(None, (*pieces, word))
    flat: list[str] = []
    for line in (command, plain):
        for char in "\"'`":
            line = line.replace(char, "")
        for char in ";|&<>,":
            line = line.replace(char, " ")
        flat += line.split()
    words: list[str] = []
    for word in dict.fromkeys((*flat, *passed)):
        words.append(word)
        provided = word.rsplit("::", 1)[-1]
        if provided != word:
            words.append(provided)
        if word[:1] in "-/\u2013\u2014\u2015" and ":" in word:
            words.append(word.split(":", 1)[1])
        if "=" in word:
            words.append(word.split("=", 1)[1])
        if word[:1] in "-\u2013\u2014\u2015" and word[1:2] not in "-\u2013\u2014\u2015":
            words.append(word[2:])
    return words


def reads_unfamiliar_share(
    command: str | None, raw_params: object = None, *, project_dir: str = ""
) -> bool:
    """Whether a read call names a share :func:`share_read_needs_card` asks for.

    A shell call is judged by the words of *command*; any other call by the paths
    ``target_paths`` reads from *raw_params* (a truncated scan is judged by the
    paths it found). Windows only.
    """
    if os.name != "nt":
        return False
    if command:
        candidates: list[str] = _command_words(command)
    else:
        candidates = list(target_paths(raw_params if isinstance(raw_params, Mapping) else None))
    return any(share_read_needs_card(word, project_dir=project_dir) for word in candidates)


def share_read_asks(call: ToolCall, command: str | None = None) -> bool:
    """Whether the read-only tier leaves *call*, a read it would approve, to the card.

    Where a person can answer (:func:`approver_present`), a Windows read of a share no
    exemption covers (:func:`reads_unfamiliar_share`, with the session's own folder)
    gets what an unproven call of its shape gets: the card, never a refusal. A shell
    call is judged by its recovered *command*, any other call by its params. Outside
    ``approver_present``, where nobody can answer and a withheld approval is a
    refusal, the tier judges the read as before.
    """
    return _APPROVER_PRESENT.get() and reads_unfamiliar_share(
        command, call.raw_params, project_dir=call.session_cwd
    )


def _share_of(raw: str) -> str:
    """The case-folded ``\\\\server\\share`` a UNC-shaped *raw* starts with, lexically."""
    try:
        drive = ntpath.splitdrive(ntpath.normpath(raw))[0]
    except ValueError:  # a NUL byte in the path
        return ""
    if drive[:8].upper() == "\\\\?\\UNC\\":
        drive = "\\\\" + drive[8:]
    return ntpath.normcase(drive)


def _mapped_shares() -> frozenset[str]:
    """The case-folded ``\\\\server\\share`` of every drive letter mapped to a share.

    A drive linked below a share's top folder counts as that share.
    """
    return frozenset(_share_of(remote) for remote in _mapped_drives().values())


def _mapped_drives() -> dict[str, str]:
    """Each drive letter (``Z:``) linked to a network name, and that name.

    Windows only. ``WNetGetConnectionW`` reads the name each drive letter of this
    logon session is linked to (a remembered drive that is not connected answers an
    error, not a reconnect). Unreadable: none.
    """
    if os.name != "nt":
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        mpr = ctypes.WinDLL("mpr", use_last_error=True)  # type: ignore[attr-defined]
        get = mpr.WNetGetConnectionW
        get.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        get.restype = wintypes.DWORD
        drives = {}
        for root in getattr(os, "listdrives")():
            size = wintypes.DWORD(1024)
            remote = ctypes.create_unicode_buffer(size.value)
            if get(root[:2], remote, ctypes.byref(size)) == 0 and remote.value:
                drives[root[:2]] = remote.value
        return drives
    except Exception:  # noqa: BLE001 - an unreadable table maps nothing
        logger.debug("mapped drive letters unreadable", exc_info=True)
        return {}


def _is_representable_path(raw: str) -> bool:
    """Can the OS path layer represent this string at all?

    ``realpath``/``lstat`` raise on a string the filesystem cannot carry:
    ``ValueError`` for an embedded NUL, and ``UnicodeEncodeError`` (a
    ``ValueError`` subclass) for a lone surrogate the platform's own error
    handler cannot round-trip. Callers of :func:`validate_file_path` treat only
    ``None`` as a refusal, so such a path reached ``validate_file_path``'s resolution and
    surfaced from the dashboard file handlers as an uncaught HTTP 500 rather than
    the 400 it is.

    Scoped to strings that are genuinely unrepresentable, and nothing else. This
    is a SHARED chokepoint -- ``safe_read_file_bytes_nolink`` routes through it,
    and its callers include diagnostics that deliberately enumerate a file whose
    name holds a control character in order to report on it (an agent-writeable
    directory can contain one, and the reporting layer escapes the name for
    display). Refusing a broader class here would turn such a report into "could
    not be compared" and so suppress the finding it exists to make. A path whose
    control characters must be refused is refused by the boundary that receives
    it, not here: see ``_validate_dashboard_path`` in the dashboard file
    handlers. Only NUL is refused here, because no file can be named with one, so
    no consumer loses a real name.

    Nor is this "refuse anything a sanitizer would alter". A canonically
    decomposed name is the form macOS stores and a name may legally end in a
    space; both differ from their sanitized form and both resolve correctly.

    The encoding attempt is the discriminator rather than a character list,
    because it asks the question the syscall will ask: it accepts a surrogate the
    platform's own error handler round-trips -- ``surrogateescape`` for a POSIX
    name holding non-UTF-8 bytes, ``surrogatepass`` for an unpaired surrogate in
    a legal NTFS name -- and rejects one it cannot. Both the encoding and the
    error handler are read from ``sys``, which is what makes this the same
    operation as ``os.fsencode`` on every platform rather than only on POSIX.
    ``sys`` rather than ``os`` because ``hooks.os`` -- the ``os`` this function
    reads -- is substituted wholesale by tests exercising the Windows gates, and a
    check a stub can silently remove is not a check.
    """
    if "\x00" in raw:
        return False
    try:
        raw.encode(sys.getfilesystemencoding(), sys.getfilesystemencodeerrors())
    except (UnicodeError, ValueError):
        return False
    return True


def _normalize_windows_link_target(link_path: str, raw_target: str) -> str | None:
    r"""Normalize one Windows link target without traversing through the link.

    The return value is safe to screen as a new path. Untrusted UNC targets,
    ambiguous drive/root-relative targets, and extended device namespaces are
    refused before any filesystem probe can follow them.
    """
    target = raw_target
    if target[:8].upper() == "\\\\?\\UNC\\":
        target = "\\\\" + target[8:]
    elif target.startswith("\\\\?\\"):
        if not _DRIVE_ABS_RE.match(target[4:]):
            return None
        target = target[4:]

    if is_unc_shape(target):
        if not unc_probe_allowed(target):
            return None
    elif _DRIVE_ABS_RE.match(target):
        pass
    elif target[:1] in "\\/" or _DRIVE_PREFIX_RE.match(target):
        return None
    else:
        target = os.path.normpath(os.path.join(os.path.dirname(link_path), target))

    if target.count("\\") + target.count("/") > _MAX_SCREENED_PATH_DEPTH:
        return None
    return target
