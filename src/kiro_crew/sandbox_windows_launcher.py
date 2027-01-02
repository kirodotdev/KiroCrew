"""Windows harness-mask launcher -- spawned by Kiro Crew.

The program a masked harness spawn runs first on native Windows.
``kiro_crew.sandbox_windows.mask_argv`` writes the spawn's plan to
``<config_dir>/run/kirocrew_sandbox_<pid>_<rand>.json`` and the gateway runs
``python -I -S <this file> <plan> <harness argv...>``. So it imports nothing but the
standard library.

What it does, in order (:func:`main`):

1. labels the plan's paths (:class:`Mask`), and refuses to start the harness when one
   cannot be labelled;
2. builds the harness's token (:func:`build_token`): the launcher's own token as a
   standard user, at LOW integrity;
3. starts the harness with that token and the launcher's own stdio;
4. waits, hiding the plan's paths again on every tick (:meth:`Mask.keep`): a file
   another program replaces, or moves into a hidden folder, is a new object there and
   carries no label until the next tick.

How the mask works. Every Windows object can carry a *mandatory label*: an integrity
level plus up to three rules. The kernel checks it before the access list, and a
process below the level cannot change it. A hidden path gets the label "Medium, no
read up": a Low process cannot read it, and every Medium or High process -- everything
the owner runs -- is unaffected. The folders the harness must write get a Low label.
No access list on a hidden path is ever edited.

Imported as ``kiro_crew.sandbox_windows_launcher`` the module does nothing at import
and loads no Windows library, so its plan and label rules are testable on every
platform.
"""

import sys

if __name__ == "__main__":  # pragma: no cover
    # As a script CPython prepends the script's own directory to sys.path; drop it and
    # any cwd entry so no sibling file can shadow the standard library (the Linux
    # launcher does the same, for the same reason).
    sys.path[:] = [p for p in sys.path if p not in ("", sys.path[0])]

import ctypes  # noqa: E402
import ipaddress  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import struct  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

#: Every line this launcher writes starts with this, so a reader can tell the
#: launcher's own refusal from the harness's output.
REFUSAL_PREFIX = "kirocrew-sandbox(windows): "
#: Exit code for a refusal: the harness was not started, or the keeper stopped it.
EXIT_REFUSED = 126

PLAN_VERSION = 1
#: How the gateway names a plan in its run folder (``sandbox_windows.mask_argv``).
PLAN_PREFIX = "kirocrew_sandbox_"
PLAN_SUFFIX = ".json"

#: Label rules (``SYSTEM_MANDATORY_LABEL_*``).
NO_WRITE_UP = 0x1
NO_READ_UP = 0x2
NO_EXECUTE_UP = 0x4

#: Integrity levels as binary SIDs (``S-1-16-<rid>``) and their RIDs.
LOW_RID = 0x1000
MEDIUM_RID = 0x2000
LOW = struct.pack("<BB6sI", 1, 1, b"\x00\x00\x00\x00\x00\x10", LOW_RID)
MEDIUM = struct.pack("<BB6sI", 1, 1, b"\x00\x00\x00\x00\x00\x10", MEDIUM_RID)

#: The three labels this launcher writes, as ``(rules, level)``.
HIDE = (NO_WRITE_UP | NO_READ_UP | NO_EXECUTE_UP, MEDIUM)
EXPOSE = (NO_WRITE_UP, MEDIUM)
WRITABLE = (NO_WRITE_UP, LOW)

SYSTEM_MANDATORY_LABEL_ACE_TYPE = 0x11
ACCESS_ALLOWED_ACE_TYPE = 0x00
OBJECT_INHERIT_ACE = 0x01
CONTAINER_INHERIT_ACE = 0x02
INHERIT_ONLY_ACE = 0x08
INHERITED_ACE = 0x10
_INHERIT_CHILDREN = OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE

_DACL_SECURITY_INFORMATION = 0x00000004
_LABEL_SECURITY_INFORMATION = 0x00000010
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_SE_DACL_PROTECTED = 0x1000
_SE_FILE_OBJECT = 1
_SECURITY_DESCRIPTOR_REVISION = 1
_ACL_REVISION = 2
_FILE_ALL_ACCESS = 0x001F01FF
_GENERIC_ALL = 0x10000000

_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3
_ERROR_ACCESS_DENIED = 5
_ERROR_SHARING_VIOLATION = 32
_ERROR_INSUFFICIENT_BUFFER = 122
_GONE = (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND)

#: ``CreateFileW`` for :func:`open_entry`: the rights a label read and write need, on
#: the entry itself and not on what a link there points at.
_READ_CONTROL = 0x00020000
_FILE_LIST_DIRECTORY = 0x0001
_FILE_READ_ATTRIBUTES = 0x0080
_WRITE_OWNER = 0x00080000
_FILE_SHARE_READ = 0x1
_FILE_SHARE_WRITE = 0x2
_FILE_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_BY_HANDLE_FILE_INFORMATION_SIZE = 52

#: How often the keeper checks every hidden path itself while the harness runs. A
#: tick over a real profile's list (230 paths, 48 existing) takes about 3 ms, so
#: four a second cost about one percent of one core.
KEEP_INTERVAL_MS = 250
#: The hidden FOLDERS are walked in full less often: a walk reads the label of every
#: entry, so the wait after one is at least :data:`KEEP_DUTY` times what it took,
#: between :data:`KEEP_TREE_MIN_S` and :data:`KEEP_TREE_MAX_S`. A large hidden tree
#: is walked less often, never without pause.
#: shortcut: a file moved into a hidden folder is readable until the next walk; a
#: directory-change watch would shorten that to milliseconds, never to zero.
KEEP_TREE_MIN_S = 2.0
KEEP_TREE_MAX_S = 30.0
KEEP_DUTY = 20
#: Ticks in a row a live hidden path may refuse its label before the harness is
#: stopped: five seconds of them. A failed tick is routine (a file being deleted
#: answers "access denied" until its last handle closes); a path that stays
#: unlabelled is a credential left readable.
KEEP_FAILURE_TICKS = 20
#: How often the keeper stamps its own plan file as in use. The gateway's sweep of
#: its run folder removes a file an hour old (``sandbox_artifact_sweep``), and a plan the other
#: launchers cannot read any more is a set of exposed files they hide again.
PLAN_REFRESH_S = 600.0


class Refusal(Exception):
    """The mask cannot be applied, so the harness must not run."""


class NoWriteOwner(OSError):
    """A label that has to change on an entry this account may not relabel.

    Writing a label takes WRITE_OWNER on the entry, and its access list can withhold
    that right from the entry's own owner (:func:`open_entry`).
    """


def _last_error():  # pragma: no cover
    """The calling thread's Win32 error, or 0 where there is none to read."""
    getter = getattr(ctypes, "get_last_error", None)
    return int(getter()) if getter is not None else 0


# ── The plan ──


def load_plan(path):
    """Read and validate the plan the gateway wrote. Raises :class:`Refusal`.

    The plan is the gateway's own file in its run folder. It is still checked field
    by field: a plan this launcher misreads is a mask it silently does not apply.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            plan = json.load(handle)
    except (OSError, ValueError) as exc:
        raise Refusal(f"cannot read the sandbox plan: {type(exc).__name__}") from exc
    if not isinstance(plan, dict) or plan.get("version") != PLAN_VERSION:
        raise Refusal("the sandbox plan has a version this launcher does not know")
    if not _abs_list(plan.get("hide")) or not plan["hide"]:
        raise Refusal("the sandbox plan hides nothing")
    for key in (
        "expose",
        "write",
        "grant",
        "program",
        "ceiling",
        "kiro_cli",
        "kiro_hooks",
        "kiro_home",
    ):
        if not _abs_list(plan.get(key, [])):
            raise Refusal(f"the sandbox plan has a malformed {key!r} list")
    for key in ("home", "data_home"):
        if not _is_abs(plan.get(key)):
            raise Refusal(f"the sandbox plan does not name the {key.replace('_', ' ')}")
    project = plan.get("project", "")
    if project != "" and not _is_abs(project):
        raise Refusal("the sandbox plan names a project folder that is not absolute")
    for key in ("state", "other_state"):
        recipes = plan.get(key, [])
        if not isinstance(recipes, list) or not all(_is_recipe(r) for r in recipes):
            raise Refusal(f"the sandbox plan has a malformed {key!r} list")
    set_env = plan.get("set_env", {})
    if not isinstance(set_env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in set_env.items()
    ):
        raise Refusal("the sandbox plan has a malformed environment table")
    own_hosts = plan.get("own_hosts", [])
    if not isinstance(own_hosts, list) or not all(isinstance(h, str) and h for h in own_hosts):
        raise Refusal("the sandbox plan has a malformed 'own_hosts' list")
    for key in ("hide", "expose", "write", "grant", "program", "ceiling"):
        plan[key] = [_plain(path) for path in plan.get(key, [])]
    for key in ("home", "data_home", "project"):
        plan[key] = _plain(plan.get(key, ""))
    return plan


def _plain(path):
    r"""*path* in its ordinary spelling.

    Windows also takes ``\\?\C:\x`` for ``C:\x`` and ``\\?\UNC\server\x`` for
    ``\\server\x``. The rules below compare names, and must see one folder in both
    spellings: the user folder named the long way is still the user folder.
    """
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


#: A drive's administrative share on THIS machine (``\\localhost\C$\x``, ``\\[::1]\C$\x``,
#: ``\\;LanmanRedirector\localhost\C$\x``, ``\\MYHOST\C$\x`` through one of the machine's
#: own names or addresses) and its
#: ``\\?\UNC\``, ``\\.\UNC\`` and ``\??\UNC\`` forms open the local ``C:\x`` for a local
#: administrator, and a drive letter mapped to one resolves to it. The grammar and host
#: reading of ``security.paths_resolver``'s fold and no wider (its comment names the
#: spellings it leaves), which this launcher cannot import; a test pins the two together.
#: The gateway reads the machine's own names and addresses as that fold does and writes
#: them to the plan's ``own_hosts``; :func:`fold_own_hosts` adds them here.
_ADMIN_SHARE = re.compile(
    r"^(?:[\\/]{2}(?:[?.][\\/]UNC[\\/])?|\\\?\?[\\/]UNC[\\/])"
    r"(?:;LanmanRedirector[\\/](?:;[^\\/]*[\\/])?)?"
    r"([^\\/]+)[\\/]([A-Za-z])\$(?=[\\/]|$)",
    re.ASCII | re.IGNORECASE,
)
_LOOPBACK_V4_TEXT = re.compile(r"127(?:\.\d{1,3}){3}", re.ASCII)
_OWN_HOSTS = ()


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _share_host_key(host):
    """The host a UNC server name names: an IPv6 address (bare, in brackets or as an
    ``ipv6-literal.net`` name, not IPv4-mapped) with its zone, a decimal one read as a
    number, 0 as none, or a plain dotted-decimal IPv4 one, as that address; anything else
    as its name, its ASCII letters in lower case; one trailing dot is dropped unless the
    name holds a ``:``."""
    name = (host[:-1] if host[-1:] == "." and ":" not in host else host).translate(_ASCII_LOWER)
    if name.endswith(".ipv6-literal.net"):
        text = name[: -len(".ipv6-literal.net")].replace("-", ":").replace("s", "%")
    else:
        text = name[1:-1] if name[:1] == "[" and name[-1:] == "]" else name
    if ":" in text:
        addr, _, zone = text.partition("%")
        try:
            if zone.isascii() and zone.isdigit():
                text = f"{addr}%{int(zone)}".removesuffix("%0")
            ip = ipaddress.IPv6Address(text)
        except ValueError:
            return name
        return name if ip.ipv4_mapped else ip
    if text == name:
        try:
            return ipaddress.IPv4Address(name)
        except ValueError:
            pass
    return name


def _local_admin_share(path):
    """The admin-share prefix of *path* when its host is this machine, else ``None``."""
    m = _ADMIN_SHARE.match(path)
    if m is None:
        return None
    host = _share_host_key(m[1])
    if isinstance(host, ipaddress.IPv6Address) and host.scope_id and not host.is_link_local:
        # With a zone Windows opens this machine's own address, but not the loopback one. A
        # link-local one keeps its zone: it is this machine's only on the link it names.
        host = None if host.is_loopback else ipaddress.IPv6Address(int(host))
    elif host == "localhost" or getattr(host, "is_loopback", False):
        return m
    elif _LOOPBACK_V4_TEXT.fullmatch(m[1]):
        return m
    return m if host in set(map(_share_host_key, _OWN_HOSTS)) else None


def fold_own_hosts(plan):
    """Fold a share on the plan's ``own_hosts`` (this machine's own names) to its drive too."""
    global _OWN_HOSTS
    _OWN_HOSTS = tuple(plan.get("own_hosts", []))


_DOT_DOT_SEGMENT = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")
_UNC_DEVICE_PREFIX = re.compile(r"(?:[\\/]{2}[?.]|\\\?\?)[\\/]UNC[\\/]", re.ASCII | re.IGNORECASE)


def _fold_loopback_admin_share(path, apply_dots=True):
    r"""*path* with an admin-share prefix on this machine folded to its drive.

    The steps of ``security.paths_resolver._fold_loopback_admin_share`` on Windows:
    ``\\localhost\C$\x`` is judged as ``C:\x``, and a share on another host as written.
    """
    dev = re.match(r"[\\/]{2}[.?][\\/]", path) and not path.startswith("\\\\?\\")
    prov = None if dev else re.match(r"(?ai)[\\/]{2};LanmanRedirector[\\/]+[^\\/]+(?=[\\/])", path)
    if apply_dots and (dev or prov) and re.search(r"[\\/][\\/]|\.(?:[\\/]|$)", path[3:]):
        names: list[str] = []
        for name in re.split(r"[\\/]+", path[prov.end() if prov else 4 :]):
            if name == "..":
                del names[-1:]
            elif name not in ("", "."):
                names.append(name[:-1] if name[-1:] == "." and name[-2:] != ".." else name)
        top = "\\\\" + re.sub(r"[\\/]+", r"\\", prov[0][2:]) + "\\" if prov else "\\\\.\\"
        normal = top + "\\".join(names)
        looped = _local_admin_share(normal)
        return _fold_loopback_admin_share(normal, apply_dots=False) if looped else path
    m = _local_admin_share(path)
    if m is None:
        return path
    rest = path[m.end() :]
    if _UNC_DEVICE_PREFIX.match(path) and _DOT_DOT_SEGMENT.search(rest):
        kept: list[str] = []
        for name in re.split(r"[\\/]", rest):
            if name == "..":
                if not kept:
                    return path
                kept.pop()
            elif name not in ("", "."):
                kept.append(name)
        rest = "\\" + "\\".join(kept)
    return m[2].upper() + ":" + (rest or "\\")


def _is_abs(value):
    return isinstance(value, str) and os.path.isabs(value) and "\x00" not in value


def _abs_list(value):
    return isinstance(value, list) and all(_is_abs(item) for item in value)


def _is_recipe(value):
    """A state-folder recipe: ``{"env": name, "home": [segments] | None, "leaf": str}``."""
    if not isinstance(value, dict) or not isinstance(value.get("env"), str):
        return False
    home = value.get("home")
    if home is not None and not (
        isinstance(home, list) and home and all(_is_segment(part) for part in home)
    ):
        return False
    leaf = value.get("leaf", "")
    return leaf == "" or _is_segment(leaf)


def _is_segment(value):
    """One plain path segment: no separator, no drive, no dot entry."""
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and not any(ch in value for ch in "/\\:\x00")
    )


def state_folders(recipes, environ, home):
    """The harness's own state folders: each recipe resolved against *environ*.

    A recipe names the variable the harness itself reads (``CODEX_HOME``,
    ``XDG_DATA_HOME``) and where it looks when that is unset. The launcher resolves
    them from ITS OWN environment, which is the one the harness is started with, so the
    folder labelled is the folder the harness will write. A variable that is set but
    not absolute is ignored, as the harness's own fallback would be elsewhere; a
    recipe with no fallback and no variable names nothing.

    Each folder is answered where it really is, links above it resolved: the rules
    that refuse a folder, and the label, must be about the same folder, and a
    variable can name one through a junction.
    """
    folders = []
    for recipe in recipes:
        base = environ.get(recipe["env"], "")
        if not (base and os.path.isabs(base)):
            segments = recipe.get("home")
            if not segments:
                continue
            base = os.path.join(home, *segments)
        leaf = recipe.get("leaf", "")
        folder = _plain(os.path.realpath(os.path.join(base, leaf) if leaf else base))
        if folder not in folders:
            folders.append(folder)
    return folders


def is_under(path, root):
    """Whether *path* is *root* or inside it. Case-insensitive, as the volume is, and
    a loopback admin share is the drive folder it opens."""
    target = os.path.normcase(os.path.normpath(_fold_loopback_admin_share(_plain(path))))
    base = os.path.normcase(os.path.normpath(_fold_loopback_admin_share(_plain(root))))
    return target == base or target.startswith(base.rstrip("\\/") + os.sep)


def _absent(path):
    """Whether nothing is at *path*; an entry that cannot be read is there."""
    try:
        os.lstat(path)
    except OSError as exc:
        return isinstance(exc, (FileNotFoundError, NotADirectoryError))
    return False


def _same_entry(one, other, stat, strict=True, match_absent=True):
    """Whether *stat* shows one entry; if it cannot tell, *strict* says no."""
    try:
        left, right = stat(one), stat(other)
        if left.st_ino and right.st_ino:
            return os.path.samestat(left, right)
        # Windows can return ID 0 for an entry it cannot open.
    except OSError:
        pass
    return not strict or (match_absent and _absent(one) and _absent(other))


def is_inside_entry(path, root, strict=False, *, match_absent=True):
    """Compare the ancestor whose name folds to *root* with *root* itself.

    shortcut: an unreadable ID uses the folded name where a match only restricts access.
    Other callers pass *strict*. Before creating a folder, pass ``match_absent=False``
    to keep two absent spellings distinct too.
    """
    if not is_under(path, root):
        return False
    base = os.path.normpath(_fold_loopback_admin_share(_plain(root)))
    head = os.path.normpath(_fold_loopback_admin_share(_plain(path)))
    while os.path.normcase(head) != os.path.normcase(base):
        if os.path.dirname(head) == head:
            return True
        head = os.path.dirname(head)
    return head == base or _same_entry(head, base, os.stat, strict, match_absent)


def is_entry(path, named):
    """Compare every differently spelled component without following its final link.
    The caller has found *path*, so a name that is gone by now is not a match."""
    if os.path.normcase(path) != os.path.normcase(named):
        return False
    path, named = os.path.normpath(path), os.path.normpath(named)
    while path != named and path != os.path.dirname(path):
        parent, leaf = os.path.split(path)
        other_parent, other_leaf = os.path.split(named)
        if leaf != other_leaf and not _same_entry(path, named, os.lstat, match_absent=False):
            return False
        path, named = parent, other_parent
    return True


def program_folders(plan):
    """The folders the gateway's own program runs from.

    What the plan names (the gateway's package and its interpreter's folders), and
    what this launcher can see for itself: its own folder and its interpreter's. The
    launcher and the gateway run from them above Low integrity, so a harness that
    could write one would run its own code outside the mask at the next start.
    """
    own = (os.path.dirname(os.path.abspath(__file__)), os.path.dirname(sys.executable))
    folders = [_plain(os.path.realpath(folder)) for folder in own if folder]
    return list(dict.fromkeys([*(os.path.normpath(p) for p in plan.get("program", [])), *folders]))


#: How the refusals name the folders Kiro loads from, which a project must neither be
#: nor sit in.
_KIRO_FOLDERS = "Kiro loads hooks, agents or settings from"


def project_refusal(
    project,
    home,
    data_home,
    what="the project folder",
    program=(),
    kiro_cli=(),
    kiro_home=(),
):
    """Why *project* cannot be made writable for the harness, or ``""``.

    Labelling a folder Low makes everything in it writable from Low integrity. The
    profile and the data home must never be that, so a folder that IS one of them, or
    holds one of them, is refused. So is a volume root, and so is a folder that
    holds, or sits in, one of *program* (:func:`program_folders`), a folder that is, or
    sits in, one of *kiro_cli* (the hooks, agents and settings folders Kiro loads; the
    Linux and macOS sandbox seal the first two read-only, and the MCP registry file in
    the third), and a folder that is one of *kiro_home*, the Kiro homes that hold them.
    A folder that only holds one of them, or what a link at one of them leads to, is
    not refused: an ordinary repository can hold its ``KIRO_HOME``, and a dotfiles
    folder the target of such a link. Its label reaches what it holds, except that each
    of *kiro_cli* in it, and the configured hooks folder, keeps Low out
    (:meth:`Mask._write_label`) while its own name can still be replaced. The rule
    is the same for every folder the harness is given, and *what* names which one the sentence is about: a state folder comes from
    a variable (``CODEX_HOME``) that can point anywhere.
    """
    if not project:
        return ""
    folder = os.path.normpath(_fold_loopback_admin_share(project))
    if os.path.dirname(folder) == folder:
        return f"{what} is a drive root"
    for name, protected in (("your user folder", home), ("the Kiro Crew data folder", data_home)):
        if is_inside_entry(protected, folder):
            return f"{what} is, or contains, {name}"
    if any(is_inside_entry(part, folder) or is_inside_entry(folder, part) for part in program):
        return f"{what} holds, or is inside, the Kiro Crew program this gateway runs"
    if any(is_inside_entry(folder, part) for part in kiro_cli):
        return f"{what} is, or is inside, a folder {_KIRO_FOLDERS}"
    if any(is_inside_entry(folder, part) and is_inside_entry(part, folder) for part in kiro_home):
        return f"{what} is the Kiro home, which holds the folders {_KIRO_FOLDERS}"
    return ""


# ── Labels and access lists, as pure functions over raw bytes ──


def label_acl(rules, level, flags):
    """A system access list holding one mandatory label."""
    ace = struct.pack("<BBHI", SYSTEM_MANDATORY_LABEL_ACE_TYPE, flags, 8 + len(level), rules)
    return struct.pack("<BBHHH", _ACL_REVISION, 0, 8 + len(ace) + len(level), 1, 0) + ace + level


def parse_label(raw):
    """The label in a raw system access list as ``(rules, level, flags)``, or ``None``.

    An inherit-only entry is not this object's label: it only says what a child will
    get.
    """
    if not raw or len(raw) < 8:
        return None
    _revision, _sbz, _size, count, _sbz2 = struct.unpack_from("<BBHHH", raw)
    offset = 8
    for _ in range(count):
        if offset + 8 > len(raw):
            return None
        ace_type, flags, size = struct.unpack_from("<BBH", raw, offset)
        if size < 8 or offset + size > len(raw):
            return None
        if ace_type == SYSTEM_MANDATORY_LABEL_ACE_TYPE and not flags & INHERIT_ONLY_ACE:
            (rules,) = struct.unpack_from("<I", raw, offset + 4)
            return rules, bytes(raw[offset + 8 : offset + size]), flags
        offset += size
    return None


def label_matches(current, wanted, is_dir):
    """Whether *current* (from :func:`parse_label`) already is *wanted* for this object.

    A folder's label must also reach what is created in it, so it has to carry both
    inherit flags; whether the entry was inherited or written here does not matter.
    """
    if current is None:
        return False
    rules, level, flags = current
    if (rules, level) != tuple(wanted):
        return False
    return not is_dir or (flags & _INHERIT_CHILDREN) == _INHERIT_CHILDREN


def shuts_low_out(label):
    """Whether *label* (from :func:`parse_label`) keeps a Low process from writing. An
    object with no label is Medium with no write up."""
    if label is None:
        return True
    rules, level, _flags = label
    if not rules & NO_WRITE_UP or len(level) < 4:
        return False
    return struct.unpack("<I", level[-4:])[0] > LOW_RID


def read_only_keeping(label):
    """The label that keeps Low from writing an object labelled *label* (from
    :func:`parse_label`) and lifts nothing it already denies: its rules gain no-write-up,
    and its level rises to Medium, never falls."""
    if label is None:
        return EXPOSE
    rules, level, _flags = label
    if len(level) >= 4 and struct.unpack("<I", level[-4:])[0] > MEDIUM_RID:
        return (rules | NO_WRITE_UP, level)
    return (rules | NO_WRITE_UP, MEDIUM)


def exposed_by_plans(folder):
    """Every file a plan in *folder* exposes, as spelled (:func:`is_entry` compares them).

    A session's exposed files (its MCP hand-off file, ``known_hosts``) sit inside
    folders every other masked session hides. Each launcher therefore keeps readable
    what ANY live plan exposes, and reads that from the plans themselves: they are
    the gateway's files in its run folder, which a Low-integrity process cannot
    write. A label on the file is not asked, because an ordinary Medium label is
    one any tool can leave on a credential. A plan that cannot be read (another
    spawn is still writing it) exposes nothing yet.
    """
    exposed: set = set()
    try:
        names = os.listdir(folder)
    except OSError:
        return exposed
    for name in names:
        if not (name.startswith(PLAN_PREFIX) and name.endswith(PLAN_SUFFIX)):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                plan = json.load(handle)
        except (OSError, ValueError):
            continue
        files = plan.get("expose") if isinstance(plan, dict) else None
        if isinstance(files, list) and _abs_list(files):
            exposed.update(os.path.normpath(_plain(path)) for path in files)
    return exposed


def parse_dacl(raw):
    """The entries of a raw access list as ``(type, flags, mask, sid_bytes)`` tuples."""
    _revision, _sbz, _size, count, _sbz2 = struct.unpack_from("<BBHHH", raw)
    aces = []
    offset = 8
    for _ in range(count):
        ace_type, flags, size = struct.unpack_from("<BBH", raw, offset)
        if size < 16:
            raise ValueError("malformed access-list entry")
        (mask,) = struct.unpack_from("<I", raw, offset + 4)
        aces.append((ace_type, flags, mask, bytes(raw[offset + 8 : offset + size])))
        offset += size
    return aces


def build_dacl(aces):
    """A raw access list holding *aces*."""
    body = b"".join(
        struct.pack("<BBHI", ace_type, flags, 8 + len(sid), mask) + sid
        for ace_type, flags, mask, sid in aces
    )
    size = 8 + len(body)
    if size > 0xFFFF:
        raise Refusal("an access list would grow past the size Windows allows")
    return struct.pack("<BBHHH", _ACL_REVISION, 0, size, len(aces), 0) + body


def grants_user(aces, user):
    """Whether *aces* already holds an allow entry for *user* that applies to this folder."""
    return any(
        ace_type == ACCESS_ALLOWED_ACE_TYPE and sid == user and not flags & INHERIT_ONLY_ACE
        for ace_type, flags, _mask, sid in aces
    )


# ── Win32 ──


# pragma: no cover on every function here that calls Win32, and on the launcher's own
# run below. The Windows CI shards run with --no-cov (only the Ubuntu shards measure
# coverage), so those statements are unmeasurable anywhere, not merely untested: the
# reasoning ``platform_compat_winproc.apply_job_limits`` records. They are run for
# real on the Windows shards, where ``test_sandbox_windows_mask.py`` drives this
# launcher against a scratch home. The rules above and the Mask's own logic stay
# measured, through stand-ins for these calls.
def _win():  # pragma: no cover
    """Load and prototype the Win32 calls. Windows only."""
    from ctypes import wintypes as W

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    P = ctypes.POINTER
    vp = ctypes.c_void_p

    def proto(func, restype, *argtypes):
        func.restype = restype
        func.argtypes = list(argtypes)

    proto(advapi32.GetFileSecurityW, W.BOOL, W.LPCWSTR, W.DWORD, vp, W.DWORD, P(W.DWORD))
    proto(advapi32.GetKernelObjectSecurity, W.BOOL, W.HANDLE, W.DWORD, vp, W.DWORD, P(W.DWORD))
    proto(advapi32.GetSecurityDescriptorSacl, W.BOOL, vp, P(W.BOOL), P(vp), P(W.BOOL))
    proto(advapi32.GetSecurityDescriptorDacl, W.BOOL, vp, P(W.BOOL), P(vp), P(W.BOOL))
    proto(advapi32.GetSecurityDescriptorControl, W.BOOL, vp, P(W.WORD), P(W.DWORD))
    proto(advapi32.InitializeSecurityDescriptor, W.BOOL, vp, W.DWORD)
    proto(advapi32.SetSecurityDescriptorSacl, W.BOOL, vp, W.BOOL, vp, W.BOOL)
    proto(advapi32.SetSecurityDescriptorDacl, W.BOOL, vp, W.BOOL, vp, W.BOOL)
    proto(advapi32.SetNamedSecurityInfoW, W.DWORD, W.LPCWSTR, ctypes.c_int, W.DWORD, vp, vp, vp, vp)
    proto(advapi32.SetKernelObjectSecurity, W.BOOL, W.HANDLE, W.DWORD, vp)
    proto(advapi32.GetLengthSid, W.DWORD, vp)
    proto(advapi32.OpenProcessToken, W.BOOL, W.HANDLE, W.DWORD, P(W.HANDLE))
    proto(advapi32.GetTokenInformation, W.BOOL, W.HANDLE, ctypes.c_int, vp, W.DWORD, P(W.DWORD))
    proto(advapi32.SetTokenInformation, W.BOOL, W.HANDLE, ctypes.c_int, vp, W.DWORD)
    proto(
        advapi32.CreateRestrictedToken,
        W.BOOL,
        W.HANDLE,
        W.DWORD,
        W.DWORD,
        vp,
        W.DWORD,
        vp,
        W.DWORD,
        vp,
        P(W.HANDLE),
    )
    proto(
        advapi32.CreateProcessAsUserW,
        W.BOOL,
        W.HANDLE,
        W.LPCWSTR,
        W.LPWSTR,
        vp,
        vp,
        W.BOOL,
        W.DWORD,
        vp,
        W.LPCWSTR,
        vp,
        vp,
    )
    proto(
        kernel32.CreateFileW,
        W.HANDLE,
        W.LPCWSTR,
        W.DWORD,
        W.DWORD,
        vp,
        W.DWORD,
        W.DWORD,
        W.HANDLE,
    )
    proto(kernel32.GetFileInformationByHandle, W.BOOL, W.HANDLE, vp)
    proto(kernel32.GetFinalPathNameByHandleW, W.DWORD, W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD)
    proto(kernel32.GetCurrentProcess, W.HANDLE)
    proto(kernel32.CloseHandle, W.BOOL, W.HANDLE)
    proto(kernel32.GetStdHandle, W.HANDLE, W.DWORD)
    proto(kernel32.SetHandleInformation, W.BOOL, W.HANDLE, W.DWORD, W.DWORD)
    proto(kernel32.ResumeThread, W.DWORD, W.HANDLE)
    proto(kernel32.TerminateProcess, W.BOOL, W.HANDLE, W.UINT)
    proto(kernel32.CreateJobObjectW, W.HANDLE, vp, W.LPCWSTR)
    proto(kernel32.SetInformationJobObject, W.BOOL, W.HANDLE, ctypes.c_int, vp, W.DWORD)
    proto(kernel32.AssignProcessToJobObject, W.BOOL, W.HANDLE, W.HANDLE)
    proto(kernel32.TerminateJobObject, W.BOOL, W.HANDLE, W.UINT)
    proto(kernel32.WaitForSingleObject, W.DWORD, W.HANDLE, W.DWORD)
    proto(kernel32.GetExitCodeProcess, W.BOOL, W.HANDLE, P(W.DWORD))
    proto(kernel32.Sleep, None, W.DWORD)
    return advapi32, kernel32


def _acl_bytes(address):  # pragma: no cover
    """The raw bytes of the access list at *address*."""
    size = struct.unpack_from("<BBHHH", ctypes.string_at(address, 8))[2]
    return ctypes.string_at(address, size)


def _descriptor(advapi32, path, information):  # pragma: no cover
    """*path*'s self-relative security descriptor for *information*. Raises ``OSError``."""
    from ctypes import wintypes as W

    needed = W.DWORD(0)
    advapi32.GetFileSecurityW(path, information, None, 0, ctypes.byref(needed))
    error = _last_error()
    if error != _ERROR_INSUFFICIENT_BUFFER:
        raise OSError(error, "GetFileSecurityW")
    buffer = ctypes.create_string_buffer(needed.value)
    if not advapi32.GetFileSecurityW(path, information, buffer, needed.value, ctypes.byref(needed)):
        raise OSError(_last_error(), "GetFileSecurityW")
    return buffer


def _open_no_follow(kernel32, path, access, shares):  # pragma: no cover
    """Open *path* itself with *access*, trying each sharing mode of *shares* in turn.

    Returns the handle and the sharing mode that worked. Raises ``OSError``.
    """
    for share in shares:
        handle = kernel32.CreateFileW(
            path,
            access,
            share,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if handle not in (None, _INVALID_HANDLE):
            return handle, share
        error = _last_error()
        if error != _ERROR_SHARING_VIOLATION or share == shares[-1]:
            raise OSError(error, "CreateFileW")
    raise OSError(_ERROR_SHARING_VIOLATION, "CreateFileW")


def _entry_facts(kernel32, handle):  # pragma: no cover
    """The attributes of the object behind *handle*, and what tells it from any other."""
    information = ctypes.create_string_buffer(_BY_HANDLE_FILE_INFORMATION_SIZE)
    if not kernel32.GetFileInformationByHandle(handle, information):
        raise OSError(_last_error(), "GetFileInformationByHandle")
    (attributes,) = struct.unpack_from("<I", information)
    # Volume serial number and the 64-bit file index.
    identity = struct.unpack_from("<I", information, 28) + struct.unpack_from(
        "<II", information, 44
    )
    return attributes, identity


def open_entry(kernel32, path):  # pragma: no cover
    """A handle on *path* itself and whether it is a folder, or ``None`` for a link.

    Every label is read and written through this handle, never through the path
    again. A path is looked up each time it is used, so a harness that can write a
    folder could swap a junction in under a name between a check and the write, and
    the write would then label whatever the junction points at. The open does not
    follow a symlink, a junction or any other reparse point, and the answer to "is
    it a link" comes from the handle.

    A folder's handle lists it and shares no delete. While it is open the folder
    cannot be renamed, deleted or replaced, and neither can a folder above it, so
    the names listed in it are its own (:meth:`Mask._walk`). Windows applies the
    sharing rules only to a handle that asks for an object's contents. A file is
    never opened for its contents (a credential another program holds open would
    refuse), so the first open asks for none; a folder is then opened again to list
    it, and that handle is kept once it is shown to be the same object. A file
    another program holds open for deletion is opened with full sharing; a folder in
    that state is refused. Raises ``OSError`` with the Win32 error.

    A label write takes WRITE_OWNER, which an access list can withhold from the entry's
    own owner (an SSH key on Windows often gives its owner Modify alone). Such an entry is
    opened to read its label only: a label already right passes, and one that has to
    change is refused by the write (:class:`NoWriteOwner`).
    """
    plain = _READ_CONTROL | _WRITE_OWNER
    careful = _FILE_SHARE_READ | _FILE_SHARE_WRITE
    try:
        handle, share = _open_no_follow(kernel32, path, plain, (careful, _FILE_SHARE_ALL))
    except OSError as exc:
        if exc.errno != _ERROR_ACCESS_DENIED:
            raise
        plain = _READ_CONTROL
        handle, share = _open_no_follow(kernel32, path, plain, (careful, _FILE_SHARE_ALL))
    held = _INVALID_HANDLE
    try:
        attributes, identity = _entry_facts(kernel32, handle)
        if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            return None
        if not attributes & _FILE_ATTRIBUTE_DIRECTORY:
            kept, handle = handle, _INVALID_HANDLE
            return kept, False
        if share == _FILE_SHARE_ALL:
            raise OSError(_ERROR_SHARING_VIOLATION, "the folder is held open for deletion")
        held, _share = _open_no_follow(kernel32, path, plain | _FILE_LIST_DIRECTORY, (careful,))
        if _entry_facts(kernel32, held)[1] != identity:
            raise OSError(_ERROR_PATH_NOT_FOUND, "the folder was replaced while it was opened")
        kept, held = held, _INVALID_HANDLE
        return kept, True
    finally:
        for leftover in (handle, held):
            if leftover not in (None, _INVALID_HANDLE):
                kernel32.CloseHandle(leftover)


def entry_label(advapi32, kernel32, path):  # pragma: no cover
    """The attributes and the label of *path* itself, a link not followed.

    Opened to read only, for an object this account may not relabel. Raises ``OSError``.
    """
    access = _READ_CONTROL | _FILE_READ_ATTRIBUTES
    handle, _share = _open_no_follow(kernel32, path, access, (_FILE_SHARE_ALL,))
    try:
        return _entry_facts(kernel32, handle)[0], read_label(advapi32, handle)
    finally:
        kernel32.CloseHandle(handle)


def link_count(kernel32, handle):  # pragma: no cover
    """How many names the file behind *handle* has: more than one for a hard link."""
    information = ctypes.create_string_buffer(_BY_HANDLE_FILE_INFORMATION_SIZE)
    if not kernel32.GetFileInformationByHandle(handle, information):
        raise OSError(_last_error(), "GetFileInformationByHandle")
    return struct.unpack_from("<I", information, 40)[0]


def final_path(kernel32, handle):  # pragma: no cover
    """Where the object behind *handle* really is, as a drive path."""
    size = 520
    while True:
        buffer = ctypes.create_unicode_buffer(size)
        length = kernel32.GetFinalPathNameByHandleW(handle, buffer, size, 0)
        if not length:
            raise OSError(_last_error(), "GetFinalPathNameByHandleW")
        if length < size:
            break
        size = length + 1
    return _plain(buffer.value)


def close_entry(kernel32, handle):  # pragma: no cover
    """Release a handle :func:`open_entry` returned."""
    kernel32.CloseHandle(handle)


def read_label(advapi32, handle):  # pragma: no cover
    """The mandatory label of the object behind *handle* as ``(rules, level, flags)``,
    or ``None``."""
    from ctypes import wintypes as W

    needed = W.DWORD(0)
    advapi32.GetKernelObjectSecurity(
        handle, _LABEL_SECURITY_INFORMATION, None, 0, ctypes.byref(needed)
    )
    error = _last_error()
    if error != _ERROR_INSUFFICIENT_BUFFER:
        raise OSError(error, "GetKernelObjectSecurity")
    buffer = ctypes.create_string_buffer(needed.value)
    if not advapi32.GetKernelObjectSecurity(
        handle, _LABEL_SECURITY_INFORMATION, buffer, needed.value, ctypes.byref(needed)
    ):
        raise OSError(_last_error(), "GetKernelObjectSecurity")
    present, defaulted, sacl = W.BOOL(), W.BOOL(), ctypes.c_void_p()
    if not advapi32.GetSecurityDescriptorSacl(
        buffer, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted)
    ):
        raise OSError(_last_error(), "GetSecurityDescriptorSacl")
    if not present.value or not sacl.value:
        return None
    return parse_label(_acl_bytes(sacl.value))


def write_label(advapi32, handle, wanted, is_dir):  # pragma: no cover
    """Give the object behind *handle* the label *wanted*. Returns whether anything
    was written.

    Read back afterwards: a volume that keeps no access lists accepts the write and
    keeps nothing, and that must be a refusal, never a silent pass.
    """
    if label_matches(read_label(advapi32, handle), wanted, is_dir):
        return False
    rules, level = wanted
    acl = ctypes.create_string_buffer(label_acl(rules, level, _INHERIT_CHILDREN if is_dir else 0))
    descriptor = ctypes.create_string_buffer(64)
    if not advapi32.InitializeSecurityDescriptor(descriptor, _SECURITY_DESCRIPTOR_REVISION):
        raise OSError(_last_error(), "InitializeSecurityDescriptor")
    if not advapi32.SetSecurityDescriptorSacl(descriptor, True, acl, False):
        raise OSError(_last_error(), "SetSecurityDescriptorSacl")
    if not advapi32.SetKernelObjectSecurity(handle, _LABEL_SECURITY_INFORMATION, descriptor):
        error = _last_error()
        if error == _ERROR_ACCESS_DENIED:
            # The handle holds no WRITE_OWNER: open_entry could only open it to read.
            raise NoWriteOwner(error, "SetKernelObjectSecurity")
        raise OSError(error, "SetKernelObjectSecurity")
    if not label_matches(read_label(advapi32, handle), wanted, is_dir):
        raise OSError(0, "the label did not stay on the object")
    return True


class Mask:
    """The plan's paths, bound to the Win32 calls that label them."""

    def __init__(self, plan, advapi32, kernel32, environ, plan_path=None, clock=time.monotonic):
        self._advapi32 = advapi32
        self._kernel32 = kernel32
        self._plan = plan
        self._home = plan["home"]
        #: Seconds on a clock that never goes back; a test hands in its own.
        self._clock = clock
        #: This launcher's own plan file, and when the keeper next stamps it.
        self._plan_path = plan_path
        self._plan_stamp_due = clock() + PLAN_REFRESH_S
        #: Where the gateway keeps the plans of every live masked spawn.
        self._plan_folder = os.path.dirname(plan_path) if plan_path else None
        #: The exposed files, as spelled, and their folded names, which a walk asks first.
        self._own_expose = {os.path.normpath(p) for p in plan.get("expose", [])}
        self._expose = set(self._own_expose)
        self._expose_names = {os.path.normcase(p) for p in self._expose}
        #: The plan files the exposed set was last read from, as (name, mtime) pairs;
        #: ``False`` until the first read, ``None`` for a folder that cannot be listed.
        self._plans_seen: object = False
        self._hide = [os.path.normpath(p) for p in plan["hide"]]
        self._hidden = {os.path.normcase(_fold_loopback_admin_share(p)) for p in self._hide}
        #: The configured hooks folder, links resolved, which a write folder labels
        #: read-only instead of writable (:meth:`_write_label`).
        self._kiro_hooks = [os.path.normpath(p) for p in plan.get("kiro_hooks", [])]
        #: Every folder a write folder labels read-only: the configured hooks folder and
        #: the folders Kiro loads hooks, agents and settings from (the plan's ``kiro_cli``).
        self._kiro_read_only = [
            *self._kiro_hooks,
            *(os.path.normpath(p) for p in plan.get("kiro_cli", [])),
        ]
        #: The policy files the governance variables name, as spelled (:meth:`_ceiling_held`).
        self._ceiling_paths = [os.path.normpath(p) for p in plan.get("ceiling", [])]
        self._state = state_folders(plan.get("state", []), environ, self._home)
        own_state = {_fold_loopback_admin_share(folder) for folder in self._state}
        self._other_state = [
            folder
            for folder in state_folders(plan.get("other_state", []), environ, self._home)
            # This harness's own folder named through a loopback share is still its own.
            if _fold_loopback_admin_share(folder) not in own_state
        ]
        #: Paths the last keeper tick could not label, with how many ticks in a row.
        self._failures = {}
        #: When the keeper next walks the hidden folders in full, on :attr:`_clock`.
        self._trees_due = 0.0

    def write_folders(self):
        """Every folder the harness may write, in the order they are labelled."""
        folders = [*self._state]
        for folder in self._plan.get("write", []):
            folder = _plain(os.path.realpath(folder))
            if folder not in folders:
                folders.append(folder)
        return folders

    def _kiro_rules(self):
        """The folders besides the two homes that :func:`project_refusal` keeps out."""
        return {
            "program": program_folders(self._plan),
            "kiro_cli": [os.path.normpath(p) for p in self._plan.get("kiro_cli", [])],
            "kiro_home": [os.path.normpath(p) for p in self._plan.get("kiro_home", [])],
        }

    def _check_policy_files(self, folder):
        if any(
            os.path.lexists(path) and is_inside_entry(path, folder) for path in self._ceiling_paths
        ):
            reason = "a folder the harness writes holds a governance policy file"
            raise Refusal(f"{reason}; the harness was not started")

    def apply(self, user):
        """Label everything once, before the harness starts. Raises :class:`Refusal`."""
        rules = self._kiro_rules()
        project = self._plan.get("project", "")
        reason = project_refusal(
            project and _plain(os.path.realpath(project)),
            self._home,
            self._plan["data_home"],
            **rules,
        )
        if reason:
            # A folder below one of Kiro's folders is refused too.
            where = "another folder" if reason.endswith(_KIRO_FOLDERS) else "a folder below it"
            raise Refusal(
                f"{reason}, and a masked harness needs a project folder it can be given "
                f"write access to; start the session in {where}"
            )
        for folder in self.write_folders():
            reason = project_refusal(
                folder,
                self._home,
                self._plan["data_home"],
                "a folder the harness writes",
                **rules,
            )
            if not reason and any(is_under(folder, hidden) for hidden in self._hide):
                reason = "a folder the harness writes is on the credential mask"
            if reason:
                # No path: a state folder's location can come from the environment.
                raise Refusal(f"{reason}; the harness was not started")
            self._check_policy_files(folder)
        self._read_exposed()
        try:
            for folder in self._plan.get("grant", []):
                self.grant(os.path.realpath(folder), user)
            for folder in self._state:
                os.makedirs(folder, exist_ok=True)
            self._make_kiro_folders()
            for folder in self.write_folders():
                self.label_writable(folder)
            self.label_kiro_hooks()
        except OSError as exc:
            raise Refusal(
                "a folder the harness must write could not be prepared "
                f"(error {exc.errno}); the harness was not started"
            ) from exc
        failed: list = []
        # A policy file that is not held answers "access denied" (_ceiling_held).
        first_error = OSError(_ERROR_ACCESS_DENIED, "not held")
        started = self._clock()
        for path in self._hide:
            if self._in_other_low_state(path):
                continue
            error = self._hide_with_retry(path)
            if error is not None:
                if not failed:
                    first_error = error
                failed.append(path)
        for path in self._ceiling_paths:
            if path not in failed and not self._ceiling_held(path):
                failed.append(path)
        # This was a full walk; the keeper's next one is due as after any other.
        self._trees_due = self._clock() + tree_walk_delay(self._clock() - started)
        if failed:
            # The count, the error and the right a label write lacked only: a hidden
            # path can itself be a secret.
            why = f"first error {first_error.errno or -1}"
            if isinstance(first_error, NoWriteOwner):
                why = (
                    "a file or folder in one needs its label written, which takes the "
                    "WRITE_OWNER right, and its access list does not give this account "
                    f"that right; error {first_error.errno}"
                )
            raise Refusal(
                f"{len(failed)} hidden path(s) could not be protected ({why}); the "
                "harness was not started"
            )

    def _stamp_plan(self):
        """Mark this launcher's plan as in use, every :data:`PLAN_REFRESH_S`.

        The other launchers read what this harness is exposed from the plan file,
        and the gateway's sweep takes a run file by its age alone.
        """
        if not self._plan_path or self._clock() < self._plan_stamp_due:
            return
        self._plan_stamp_due = self._clock() + PLAN_REFRESH_S
        try:
            os.utime(self._plan_path)
        except OSError:
            # Gone or not writable. The others then hide this harness's exposed
            # files: it reads less, and no credential becomes readable.
            pass

    def _read_exposed(self):
        """Take the exposed files of every live plan beside this one (:func:`exposed_by_plans`)."""
        if not self._plan_folder:
            return
        try:
            with os.scandir(self._plan_folder) as entries:
                seen = sorted(
                    (entry.name, entry.stat().st_mtime_ns)
                    for entry in entries
                    if entry.name.startswith(PLAN_PREFIX) and entry.name.endswith(PLAN_SUFFIX)
                )
        except OSError:
            seen = None
        if seen == self._plans_seen:
            return  # The same plans as on the last tick: nothing to read again.
        self._plans_seen = seen
        self._expose = self._own_expose | exposed_by_plans(self._plan_folder)
        self._expose_names = {os.path.normcase(p) for p in self._expose}
        # A file a plan stopped or started exposing can sit deep in a hidden folder.
        self._trees_due = 0.0

    def _in_other_low_state(self, path):
        """Whether *path* sits in another masked harness's state folder that is Low.

        That harness has run under the mask on this host. Hiding its sign-in file now
        would break its running session, so the folder is left as it is.
        """
        for folder in self._other_state:
            if not is_inside_entry(path, folder, strict=True):
                continue
            try:
                current = self._label_of(folder)
            except OSError:
                continue
            if current is not None and (current[0], current[1]) == WRITABLE:
                return True
        return False

    def _hide_with_retry(self, path):
        """Hide *path*; the ``OSError`` it stays unprotected with, else ``None``."""
        for attempt in range(3):
            try:
                self._hide_path(path)
                return None
            except OSError as exc:
                if exc.errno in _GONE:
                    return None  # Not there yet: the keeper labels it when it appears.
                if attempt == 2:
                    return exc
                # A file in the middle of being deleted answers "access denied".
                self._kernel32.Sleep(50)
        return None

    def _label_of(self, path):
        """*path*'s own label, or ``None`` for a link or an object that carries none."""
        entry = open_entry(self._kernel32, path)
        if entry is None:
            return None
        try:
            return read_label(self._advapi32, entry[0])
        finally:
            close_entry(self._kernel32, entry[0])

    def _walk(self, path, wanted_for, on_error, on_link=None):
        """Label *path* and everything below it. False when *path* is a link.

        Each entry is opened once (:func:`open_entry`) and labelled through that
        handle. A link is never labelled and never entered. A folder's handle is kept
        open while its entries are walked, so none of the names read in it can be
        another folder by the time it is opened.

        *wanted_for(path, is_dir)* answers the label, or ``None`` to leave the entry
        and what is below it alone. An entry below *path* that cannot be labelled goes
        to *on_error(path, error)*, and the walk goes on unless that raises. An entry
        that is gone by the time it is opened is skipped. A link below *path* is
        passed by, and named to *on_link(path)* when one is given.

        A file with more than one name (a hard link) is never made writable, nor
        relabelled read-only by a write folder's walk. Its
        names share one label, and the other names are not this walk's to judge:
        package managers link a project's packages to a shared store, and a gateway
        installed from the same store runs those files. It stays readable and can be
        replaced by a new file, which is how those tools update it.
        """
        entry = open_entry(self._kernel32, path)
        if entry is None:
            return False
        handle, is_dir = entry
        try:
            wanted = wanted_for(path, is_dir)
            if wanted is None:
                return True
            write_walk = wanted == WRITABLE or wanted_for == self._write_label
            if write_walk and not is_dir and link_count(self._kernel32, handle) > 1:
                return True
            if wanted == EXPOSE and wanted_for == self._write_label:
                # A hooks entry: what its own label already denies Low stays denied.
                wanted = read_only_keeping(read_label(self._advapi32, handle))
            write_label(self._advapi32, handle, wanted, is_dir)
            if is_dir:
                for name in os.listdir(path):
                    child = os.path.join(path, name)
                    try:
                        if not self._walk(child, wanted_for, on_error, on_link) and on_link:
                            on_link(child)
                    except OSError as exc:
                        if exc.errno not in _GONE:
                            on_error(child, exc)
        finally:
            close_entry(self._kernel32, handle)
        return True

    def _hide_label(self, path, is_dir):
        """A hidden folder is hidden; a file in it is, unless a live plan exposes that
        very file (:func:`is_entry`)."""
        if is_dir or os.path.normcase(path) not in self._expose_names:
            return HIDE
        return EXPOSE if any(is_entry(path, exposed) for exposed in self._expose) else HIDE

    def _hide_path(self, path, failed=None, deep=True):
        """Hide *path* and what is below it. Raises ``OSError``; a path that is not
        there raises one of :data:`_GONE`.

        A file created in a labelled folder inherits the label, but one MOVED in from
        outside keeps the label it came with, which is none. So a folder is walked in
        full at start and whenever the keeper's tree walk is due. Between those
        (*deep* false) only the folder's own label is checked, and a folder that
        lacks it, because it appeared since, is walked there and then.

        With *failed* (the keeper) an entry that cannot be protected is added to it
        and the walk goes on, so one busy file does not leave the rest of the tree
        unvisited. Without it (the start) the first such entry raises.
        """

        def on_error(entry, error):
            if failed is None:
                raise error
            failed.append(entry)

        def on_link(entry):
            # The harness can follow a link in a hidden folder whatever label the
            # link carries, so one that leads off the mask is a credential the mask
            # does not cover. What it points at is not labelled: a link's target is
            # not this launcher's to choose.
            if self._on_mask(entry):
                return
            if failed is None:
                raise Refusal(
                    "a hidden credential folder holds a link to a place the mask does "
                    "not cover, so what it points at would stay readable; the harness "
                    "was not started"
                )
            failed.append(entry)

        try:
            if not deep:
                entry = open_entry(self._kernel32, path)
                if entry is None:
                    raise OSError(0, "the hidden path is a link")
                handle, is_dir = entry
                try:
                    changed = write_label(
                        self._advapi32, handle, self._hide_label(path, is_dir), is_dir
                    )
                finally:
                    close_entry(self._kernel32, handle)
                if not (is_dir and changed):
                    return
            if not self._walk(path, self._hide_label, on_error, on_link):
                # The plan names resolved paths, so a link here appeared after it was
                # written. Labelling through it would mark whatever it points at.
                raise OSError(0, "the hidden path is a link")
        except OSError as exc:
            spared = exc.errno == _ERROR_ACCESS_DENIED and any(
                is_entry(path, policy) for policy in self._ceiling_paths
            )
            if not spared or not self._ceiling_held(path, leaf=True):
                raise

    def _ceiling_held(self, path, leaf=False):
        """Whether no Low process can put another file at the ``ceiling`` name *path*: that
        takes a write or create right on it or a folder above it, which no-write-up denies on
        each, and removing it fails its loader closed. A missing path holds; an unreadable
        label, or with *leaf* a folder or link, does not."""
        names = [path]
        while os.path.dirname(names[-1]) != names[-1]:
            names.append(os.path.dirname(names[-1]))
        try:
            facts = [entry_label(self._advapi32, self._kernel32, name) for name in names]
        except OSError as exc:
            return exc.errno in _GONE
        odd = (_FILE_ATTRIBUTE_DIRECTORY | _FILE_ATTRIBUTE_REPARSE_POINT) if leaf else 0
        return not facts[0][0] & odd and all(shuts_low_out(label) for _a, label in facts)

    def _on_mask(self, link):
        """Whether what *link* points at is itself a hidden path, or inside one."""
        try:
            target = os.path.realpath(link)
        except OSError:
            return False
        return self._is_hidden(target)

    def _is_hidden(self, path, *, match_absent=True):
        """Whether *path* is a hidden path, or inside one, and not at its case sibling."""
        return any(
            is_inside_entry(path, hidden, strict=True, match_absent=match_absent)
            for hidden in self._hide
        )

    def _write_label(self, path, _is_dir):
        """Everything in a write folder is writable, but a hidden path inside it, also
        when the folder is named through a loopback share, which is left to the hide pass,
        and each folder Kiro loads hooks, agents and settings from, the configured hooks
        folder too, with everything in it, which keeps Low out and lifts nothing its label
        already denies (:func:`read_only_keeping`).

        shortcut: such a folder's own name is still in a Low folder, so the harness can
        rename or replace it from there. A name holds only when every folder above it keeps
        Low out too (:meth:`_ceiling_held`), so refusing the session is the only stronger
        answer, and a project start is never refused for it.
        """
        hidden = os.path.normcase(_fold_loopback_admin_share(path)) in self._hidden
        read_only = any(is_inside_entry(path, folder) for folder in self._kiro_read_only)
        # A hidden path's case sibling is not made writable either, but in a Kiro folder
        # it keeps Low out like the rest of it.
        if hidden and (not read_only or self._is_hidden(path)):
            return None
        return EXPOSE if read_only else WRITABLE

    def _make_kiro_folders(self):
        """Create each absent configured hooks folder, and each absent folder Kiro loads
        hooks, agents and settings from that a write folder holds, before anything is
        labelled, as the Linux and macOS launchers do for the hooks folders, so the labels
        below reach it: one the harness made after the start would inherit a write
        folder's writable label. One a write folder holds that is still absent afterwards
        raises ``OSError``, which refuses the session (:meth:`apply`), because the harness
        could create it there and write in it. A configured hooks folder no write folder
        holds is passed by when it cannot be made."""
        write = self.write_folders()
        for folder in self._kiro_read_only:
            held = any(is_inside_entry(folder, root) for root in write)
            if folder not in self._kiro_hooks and not held:
                continue
            if self._is_hidden(folder, match_absent=False):
                continue
            if not held:
                try:
                    self._make_folder(folder)
                except OSError:
                    pass
                continue
            self._make_folder(folder)
            if not os.path.lexists(folder):
                raise OSError(_ERROR_PATH_NOT_FOUND, "a Kiro folder could not be made")

    def _make_folder(self, path):
        """Create *path* and its missing parents without following a link on the way.

        The nearest folder that exists is opened (:func:`open_entry`) and must sit where
        it is named; while its handle is held neither it nor a folder above it can be
        renamed or replaced. Each missing name is then created in the held folder above
        it and opened in turn, so a link another session puts at a name is never
        entered: creating stops there and nothing below it is made.
        """
        missing = []
        here = path
        while not os.path.lexists(here):
            parent = os.path.dirname(here)
            if parent == here:
                return
            missing.append(os.path.basename(here))
            here = parent
        if not missing:
            return
        held = []
        try:
            for name in [None, *reversed(missing)]:
                if name is not None:
                    here = os.path.join(here, name)
                    try:
                        os.mkdir(here)
                    except FileExistsError:
                        pass  # Made meanwhile: judged below as one made here would be.
                entry = open_entry(self._kernel32, here)
                if entry is None:
                    return
                held.append(entry[0])
                real = final_path(self._kernel32, entry[0])
                if not entry[1] or os.path.normcase(real) != os.path.normcase(here):
                    return
        finally:
            for handle in held:
                close_entry(self._kernel32, handle)

    def label_kiro_hooks(self):
        """Label configured hooks folders and the Kiro folders held by write folders.

        Visit them directly: a write walk can stop at a case sibling above them.
        Keep hidden entries and files with a second name as they are. A missing
        folder, a link, or an entry that cannot be labelled is passed by.
        """
        writes = self.write_folders()
        for folder in self._kiro_read_only:
            if folder not in self._kiro_hooks and not any(
                is_inside_entry(folder, root) for root in writes
            ):
                continue
            if self._is_hidden(folder):
                continue
            try:
                held = open_entry(self._kernel32, folder)
            except OSError:
                continue
            if held is None:
                continue
            try:
                # Held, it and every folder above it stay put, so the walk labels the
                # folder named and not one a link put on the way meanwhile.
                real = final_path(self._kernel32, held[0])
                if os.path.normcase(real) == os.path.normcase(folder):
                    self._walk(folder, self._write_label, lambda _entry, _error: None)
            except OSError:
                continue
            finally:
                close_entry(self._kernel32, held[0])

    def label_writable(self, folder):
        """Make *folder* writable from Low integrity, with everything in it.

        Walked in full on every spawn, like a hidden folder and for the same reason:
        a file moved in since the last spawn kept the label it came with, and the
        harness could read it but not write it. A label that is already right is
        read, not written. An entry that cannot be labelled is left as it is: the
        harness cannot write it, which is the safe side. A folder that is a hidden
        path, or sits in one, is refused: labelling it would open, until the hide
        pass, what another running session must not read. So is a held folder
        that holds a policy file or that :func:`project_refusal` refuses.
        shortcut: a file moved in while the session runs stays read-only for the
        harness until the next spawn; the keeper could walk these folders too.
        """
        folder = _plain(os.path.realpath(folder))
        if not os.path.isdir(folder):
            raise OSError(_ERROR_PATH_NOT_FOUND, "not a folder")
        if any(is_under(folder, hidden) for hidden in self._hide):
            raise OSError(0, "the folder is on the credential mask")
        held = open_entry(self._kernel32, folder)
        if held is None:
            raise OSError(_ERROR_PATH_NOT_FOUND, "the folder is a link")
        try:
            # Held, the folder and every folder above it stay where they are. So the
            # folder walked below is the one the rules were asked about, as long as
            # the handle sits at the path they were asked about.
            real = final_path(self._kernel32, held[0])
            if os.path.normcase(real) != os.path.normcase(folder):
                raise OSError(_ERROR_PATH_NOT_FOUND, "the folder is reached through a link")
            # Judged again on the held folder: the one judged before it was held can
            # since have been swapped for a link to a folder Kiro loads from.
            reason = project_refusal(
                real, self._home, self._plan["data_home"], "the folder", **self._kiro_rules()
            )
            if reason:
                raise OSError(0, reason)
            self._check_policy_files(real)
            if not self._walk(folder, self._write_label, lambda _entry, _error: None):
                raise OSError(_ERROR_PATH_NOT_FOUND, "the folder is a link")
        finally:
            close_entry(self._kernel32, held[0])

    def grant(self, folder, user):  # pragma: no cover
        """Let *user* into a folder Crew created, when its access list names no user.

        A folder an elevated gateway creates grants SYSTEM, Administrators and OWNER
        RIGHTS only, and the harness runs as a standard user. Only the folders
        the plan lists (the session's scratch and private state) are ever edited,
        and only while they name no user: once a folder does, a harness may have
        written in it, and this by-path edit is not made again.
        """
        from ctypes import wintypes as W

        if not os.path.isdir(folder):
            return
        buffer = _descriptor(self._advapi32, folder, _DACL_SECURITY_INFORMATION)
        control, revision = W.WORD(), W.DWORD()
        if not self._advapi32.GetSecurityDescriptorControl(
            buffer, ctypes.byref(control), ctypes.byref(revision)
        ):
            raise OSError(_last_error(), "GetSecurityDescriptorControl")
        present, defaulted, dacl = W.BOOL(), W.BOOL(), ctypes.c_void_p()
        if not self._advapi32.GetSecurityDescriptorDacl(
            buffer, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
        ):
            raise OSError(_last_error(), "GetSecurityDescriptorDacl")
        if not present.value or not dacl.value:
            return  # No list at all: everyone is already let in.
        aces = parse_dacl(_acl_bytes(dacl.value))
        if grants_user(aces, user):
            return
        explicit = [ace for ace in aces if not ace[1] & INHERITED_ACE]
        acl = ctypes.create_string_buffer(
            build_dacl(
                [*explicit, (ACCESS_ALLOWED_ACE_TYPE, _INHERIT_CHILDREN, _FILE_ALL_ACCESS, user)]
            )
        )
        information = _DACL_SECURITY_INFORMATION
        if control.value & _SE_DACL_PROTECTED:
            information |= _PROTECTED_DACL_SECURITY_INFORMATION
        # The named call, on purpose: it carries the new entry to what the folder
        # already holds.
        error = self._advapi32.SetNamedSecurityInfoW(
            folder, _SE_FILE_OBJECT, information, None, None, acl, None
        )
        if error:
            raise OSError(error, "SetNamedSecurityInfoW")

    def keep(self):
        """One keeper tick. True when a path stayed unprotected for
        :data:`KEEP_FAILURE_TICKS` ticks in a row.

        The start labelled everything that existed. Every tick finds what changed at
        a hidden path itself: one that did not exist yet, and a file another program
        replaced, which is how a sign-in file is usually rewritten. A file moved into
        a hidden folder is found by walking the folder, which costs a label read per
        entry, so the trees are walked when :func:`tree_walk_delay` says the next walk
        is due. Reading a label that is already right writes nothing.
        """
        self._stamp_plan()
        self._read_exposed()
        deep = self._clock() >= self._trees_due
        started = self._clock()
        failed: list = []
        for path in self._hide:
            try:
                if self._in_other_low_state(path):
                    continue
                self._hide_path(path, failed, deep)
            except OSError as exc:
                if exc.errno not in _GONE:
                    failed.append(path)
        failed += [path for path in self._ceiling_paths if not self._ceiling_held(path)]
        if failed:
            # Something is unprotected: look at everything again on the next tick, so
            # an entry deep in a folder is counted tick by tick like any other.
            self._trees_due = 0.0
        elif deep:
            self._trees_due = self._clock() + tree_walk_delay(self._clock() - started)
        self._failures = {path: self._failures.get(path, 0) + 1 for path in failed}
        return any(count >= KEEP_FAILURE_TICKS for count in self._failures.values())


# ── The token ──

_TOKEN_USER = 1
_TOKEN_DEFAULT_DACL = 6
_TOKEN_INTEGRITY_LEVEL = 25
_SE_GROUP_INTEGRITY = 0x00000020
_LUA_TOKEN = 0x4
_TOKEN_ALL_ACCESS = 0xF01FF
_SYSTEM = struct.pack("<BB6sI", 1, 1, b"\x00\x00\x00\x00\x00\x05", 18)
_ADMINISTRATORS = struct.pack("<BB6sII", 1, 2, b"\x00\x00\x00\x00\x00\x05", 32, 544)


def _sid_and_attributes():  # pragma: no cover
    from ctypes import wintypes as W

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", W.DWORD)]

    return SidAndAttributes


def _token_info(advapi32, token, info_class):  # pragma: no cover
    from ctypes import wintypes as W

    needed = W.DWORD(0)
    advapi32.GetTokenInformation(token, info_class, None, 0, ctypes.byref(needed))
    buffer = ctypes.create_string_buffer(needed.value)
    if not advapi32.GetTokenInformation(
        token, info_class, buffer, needed.value, ctypes.byref(needed)
    ):
        raise Refusal(f"cannot read the launcher's token (error {_last_error()})")
    return buffer


def _first_sid(advapi32, buffer):  # pragma: no cover
    """The SID a ``TOKEN_USER`` or ``TOKEN_MANDATORY_LABEL`` buffer starts with."""
    pair = ctypes.cast(buffer, ctypes.POINTER(_sid_and_attributes())).contents
    return ctypes.string_at(pair.Sid, advapi32.GetLengthSid(pair.Sid))


def integrity_rid(advapi32, token):  # pragma: no cover
    """*token*'s integrity level as its RID."""
    raw = _first_sid(advapi32, _token_info(advapi32, token, _TOKEN_INTEGRITY_LEVEL))
    return struct.unpack_from("<I", raw, len(raw) - 4)[0]


def _security_descriptor(advapi32, aces):  # pragma: no cover
    """An absolute security descriptor holding *aces*, with the buffers it points into."""
    acl = ctypes.create_string_buffer(build_dacl(aces))
    descriptor = ctypes.create_string_buffer(64)
    if not advapi32.InitializeSecurityDescriptor(descriptor, _SECURITY_DESCRIPTOR_REVISION):
        raise Refusal(f"cannot build a security descriptor (error {_last_error()})")
    if not advapi32.SetSecurityDescriptorDacl(descriptor, True, acl, False):
        raise Refusal(f"cannot build a security descriptor (error {_last_error()})")
    return descriptor, acl


def build_token(advapi32, kernel32):  # pragma: no cover
    """The harness's primary token and the user SID it runs as. Raises :class:`Refusal`.

    One ``CreateRestrictedToken`` call over the launcher's own token, which is what
    lets a process without the assign-primary-token privilege start a child with it.
    ``LUA_TOKEN`` makes it a standard user: an administrator group becomes deny-only
    and the privileges that read through any file mask (backup, debug, take
    ownership) are gone. No restricting SID is added: a token that carries one cannot
    use Windows' own TLS.
    """
    from ctypes import wintypes as W

    own = W.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_ALL_ACCESS, ctypes.byref(own)
    ):
        raise Refusal(f"cannot open the launcher's token (error {_last_error()})")
    token = W.HANDLE()
    try:
        if integrity_rid(advapi32, own) < MEDIUM_RID:
            raise Refusal(
                "this gateway already runs below Medium integrity, so there is no level "
                "left to run the harness at"
            )
        if not advapi32.CreateRestrictedToken(
            own, _LUA_TOKEN, 0, None, 0, None, 0, None, ctypes.byref(token)
        ):
            raise Refusal(f"cannot build the harness's token (error {_last_error()})")
    finally:
        kernel32.CloseHandle(own)
    try:
        user = _first_sid(advapi32, _token_info(advapi32, token, _TOKEN_USER))
        _set_low_integrity(advapi32, token)
        _open_token_to_user(advapi32, token, user)
    except Refusal:
        kernel32.CloseHandle(token)
        raise
    return token, user


def _set_low_integrity(advapi32, token):  # pragma: no cover
    level = ctypes.create_string_buffer(LOW)
    label = _sid_and_attributes()(ctypes.cast(level, ctypes.c_void_p), _SE_GROUP_INTEGRITY)
    if not advapi32.SetTokenInformation(
        token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label), ctypes.sizeof(label)
    ):
        raise Refusal(f"cannot lower the harness's integrity level (error {_last_error()})")


def _open_token_to_user(advapi32, token, user):  # pragma: no cover
    """Let the harness reach what it creates, and its own token.

    A token built from an elevated one keeps a default access list that names the
    Administrators group, which the harness does not hold: every process, thread
    and pipe it then creates is closed to itself, and it cannot start a child.
    """
    grants = [
        (ACCESS_ALLOWED_ACE_TYPE, 0, _GENERIC_ALL, user),
        (ACCESS_ALLOWED_ACE_TYPE, 0, _GENERIC_ALL, _SYSTEM),
    ]
    acl = ctypes.create_string_buffer(build_dacl(grants))
    pointer = ctypes.c_void_p(ctypes.addressof(acl))
    if not advapi32.SetTokenInformation(
        token, _TOKEN_DEFAULT_DACL, ctypes.byref(pointer), ctypes.sizeof(pointer)
    ):
        raise Refusal(f"cannot set the harness's default access list (error {_last_error()})")
    descriptor, _keep = _security_descriptor(
        advapi32, [*grants, (ACCESS_ALLOWED_ACE_TYPE, 0, _GENERIC_ALL, _ADMINISTRATORS)]
    )
    if not advapi32.SetKernelObjectSecurity(token, _DACL_SECURITY_INFORMATION, descriptor):
        raise Refusal(f"cannot open the harness's token to itself (error {_last_error()})")


# ── The child ──

_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_STARTF_USESTDHANDLES = 0x00000100
_HANDLE_FLAG_INHERIT = 0x00000001
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_EXTENDED_LIMIT_INFORMATION = 9
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 0x102
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def child_environment(plan, environ):
    """The harness's environment: *environ* with the plan's own variables over it.

    Names are compared case-insensitively, as Windows does: a lower-case spelling of a
    name the plan sets is the same variable.
    """
    env = dict(environ)
    for name, value in plan.get("set_env", {}).items():
        for existing in [key for key in env if key.upper() == name.upper()]:
            del env[existing]
        env[name] = value
    return env


def trust_project_for_git(environ, project):
    """Let ``git`` in the harness work in *project*: its own folder, and no other.

    An elevated gateway creates folders owned by the Administrators group. The
    harness holds that group as deny-only, so ``git`` there reports "dubious
    ownership" and refuses every command. ``safe.directory`` is added for the
    project and what is below it, through the ``GIT_CONFIG_*`` variables of the
    harness's own environment: no git config file is written, and no ``git`` outside
    this harness sees it. Entries the environment already carries are kept.
    """
    if not project:
        return
    try:
        count = int(environ.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        return  # Not a number: git refuses it either way, and it is not ours to repair.
    root = project.replace("\\", "/").rstrip("/")
    for value in (root, root + "/*"):
        environ[f"GIT_CONFIG_KEY_{count}"] = "safe.directory"
        environ[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    environ["GIT_CONFIG_COUNT"] = str(count)


def _environment_block(env):
    # Windows wants the block sorted by name, case-insensitively.
    items = sorted(env.items(), key=lambda item: item[0].upper())
    return "".join(f"{key}={value}\x00" for key, value in items) + "\x00"


def _job_limits():  # pragma: no cover
    """A ``JOBOBJECT_EXTENDED_LIMIT_INFORMATION`` that ends a Job with its last handle."""
    from ctypes import wintypes as W

    class Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", W.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", W.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", W.DWORD),
            ("SchedulingClass", W.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", Basic),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    limits = Extended()
    limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    return limits


def hold_harness_tree(kernel32, process):  # pragma: no cover
    """Put the suspended harness *process* in a Job of this launcher's. Returns the Job.

    Every process the harness starts joins the Job, and none can leave it: the Job
    allows no breakaway. It ends, with every process still in it, when its one
    handle closes, which is when this launcher returns and when it is killed. So no
    process the harness started runs on without the keeper that hides credentials
    from it.
    """
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise Refusal(f"cannot create a Job for the harness (error {_last_error()})")
    limits = _job_limits()
    if not kernel32.SetInformationJobObject(
        job, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
    ) or not kernel32.AssignProcessToJobObject(job, process):
        error = _last_error()
        kernel32.CloseHandle(job)
        raise Refusal(f"cannot hold the harness in a Job (error {error})")
    return job


def start_harness(advapi32, kernel32, token, user, argv, env):  # pragma: no cover
    """Start *argv* under *token* with the launcher's stdio.

    Returns its process handle and the Job that holds its tree
    (:func:`hold_harness_tree`). Created suspended and resumed only once it exists in
    full and sits in that Job, so a failure before the resume leaves nothing running.
    """
    from ctypes import wintypes as W

    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", W.DWORD),
            ("lpReserved", W.LPWSTR),
            ("lpDesktop", W.LPWSTR),
            ("lpTitle", W.LPWSTR),
            ("dwX", W.DWORD),
            ("dwY", W.DWORD),
            ("dwXSize", W.DWORD),
            ("dwYSize", W.DWORD),
            ("dwXCountChars", W.DWORD),
            ("dwYCountChars", W.DWORD),
            ("dwFillAttribute", W.DWORD),
            ("dwFlags", W.DWORD),
            ("wShowWindow", W.WORD),
            ("cbReserved2", W.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", W.HANDLE),
            ("hStdOutput", W.HANDLE),
            ("hStdError", W.HANDLE),
        ]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("hProcess", W.HANDLE),
            ("hThread", W.HANDLE),
            ("dwProcessId", W.DWORD),
            ("dwThreadId", W.DWORD),
        ]

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("nLength", W.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", W.BOOL),
        ]

    startup = StartupInfo()
    startup.cb = ctypes.sizeof(startup)
    handles = []
    for std in (-10, -11, -12):
        handle = kernel32.GetStdHandle(std & 0xFFFFFFFF)
        if handle and handle != _INVALID_HANDLE:
            kernel32.SetHandleInformation(handle, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
        handles.append(handle)
    startup.hStdInput, startup.hStdOutput, startup.hStdError = handles
    startup.dwFlags = _STARTF_USESTDHANDLES
    # The process and its first thread would otherwise take the LAUNCHER's default
    # access list, which on an elevated gateway names Administrators and not the user.
    descriptor, _keep = _security_descriptor(
        advapi32,
        [
            (ACCESS_ALLOWED_ACE_TYPE, 0, _GENERIC_ALL, user),
            (ACCESS_ALLOWED_ACE_TYPE, 0, _GENERIC_ALL, _SYSTEM),
            (ACCESS_ALLOWED_ACE_TYPE, 0, _GENERIC_ALL, _ADMINISTRATORS),
        ],
    )
    attributes = SecurityAttributes(
        ctypes.sizeof(SecurityAttributes), ctypes.cast(descriptor, ctypes.c_void_p), False
    )
    command_line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    block = ctypes.create_unicode_buffer(_environment_block(env))
    info = ProcessInformation()
    if not advapi32.CreateProcessAsUserW(
        token,
        None,
        command_line,
        ctypes.byref(attributes),
        ctypes.byref(attributes),
        True,
        _CREATE_SUSPENDED | _CREATE_UNICODE_ENVIRONMENT,
        block,
        None,
        ctypes.byref(startup),
        ctypes.byref(info),
    ):
        raise Refusal(f"cannot start the harness (error {_last_error()})")
    try:
        job = hold_harness_tree(kernel32, info.hProcess)
    except Refusal:
        kernel32.TerminateProcess(info.hProcess, EXIT_REFUSED)
        kernel32.CloseHandle(info.hThread)
        kernel32.CloseHandle(info.hProcess)
        raise
    kernel32.ResumeThread(info.hThread)
    kernel32.CloseHandle(info.hThread)
    return info.hProcess, job


def tree_walk_delay(walk_s):
    """Seconds until the keeper next walks the hidden folders, after a walk of *walk_s*."""
    return min(KEEP_TREE_MAX_S, max(KEEP_TREE_MIN_S, walk_s * KEEP_DUTY))


def _say(message):
    try:
        sys.stderr.write(REFUSAL_PREFIX + message + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def _own_temp(mask, environ):
    """A temp folder the harness can write, when its own ``TEMP`` is not one.

    A session's ``TEMP`` is its scratch, which the plan lists. A version or read-back
    child inherits the gateway's, which stays unwritable from Low integrity, so it gets
    a folder of its own, removed when it exits.
    """
    current = environ.get("TEMP", "")
    if current and any(is_inside_entry(current, folder, True) for folder in mask.write_folders()):
        return None
    return tempfile.mkdtemp(prefix="kirocrew-mask-")


def main(args):
    """Run ``<plan> <harness argv...>``. Returns the exit code."""
    if len(args) < 2:
        _say("usage: sandbox_windows_launcher.py <plan> <command> [args...]")
        return EXIT_REFUSED
    if os.name != "nt":
        _say("this launcher runs on Windows only")
        return EXIT_REFUSED
    return _run(args)


def _run(args):  # pragma: no cover
    """:func:`main` on Windows: label, start the harness, keep the mask, end its tree."""
    from ctypes import wintypes as W

    own_temp = None
    try:
        plan = load_plan(args[0])
        fold_own_hosts(plan)
        advapi32, kernel32 = _win()
        environ = child_environment(plan, dict(os.environ))
        trust_project_for_git(environ, plan.get("project", ""))
        mask = Mask(plan, advapi32, kernel32, environ, os.path.abspath(args[0]))
        token, user = build_token(advapi32, kernel32)
        try:
            mask.apply(user)
            own_temp = _own_temp(mask, environ)
            if own_temp is not None:
                mask.grant(own_temp, user)
                mask.label_writable(own_temp)
                environ["TEMP"] = environ["TMP"] = own_temp
            process, job = start_harness(advapi32, kernel32, token, user, args[1:], environ)
        finally:
            kernel32.CloseHandle(token)
    except Refusal as exc:
        _say(str(exc))
        _remove_temp(own_temp)
        return EXIT_REFUSED
    except OSError as exc:
        _say(f"the mask could not be prepared (error {exc.errno}); the harness was not started")
        _remove_temp(own_temp)
        return EXIT_REFUSED
    try:
        # The harness owns Ctrl+C; this process only waits for it.
        for name in ("SIGINT", "SIGBREAK"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), signal.SIG_IGN)
        while True:
            waited = kernel32.WaitForSingleObject(process, KEEP_INTERVAL_MS)
            if waited == _WAIT_OBJECT_0:
                break
            if waited != _WAIT_TIMEOUT:
                error = _last_error()
                kernel32.TerminateJobObject(job, EXIT_REFUSED)
                _say(f"lost track of the harness (error {error}); it was stopped")
                return EXIT_REFUSED
            try:
                unkept = mask.keep()
            except Exception:  # noqa: BLE001 -- a keeper that cannot run is a mask not kept
                unkept = True
            if unkept:
                kernel32.TerminateJobObject(job, EXIT_REFUSED)
                _say("a hidden path could not be kept protected; the harness was stopped")
                return EXIT_REFUSED
        code = W.DWORD()
        if not kernel32.GetExitCodeProcess(process, ctypes.byref(code)):
            return EXIT_REFUSED
        return int(code.value)
    finally:
        # The keeper stops here, so whatever the harness left running stops with it.
        kernel32.TerminateJobObject(job, EXIT_REFUSED)
        kernel32.CloseHandle(job)
        kernel32.CloseHandle(process)
        _remove_temp(own_temp)


#: How long :func:`_remove_temp` tries. An ended process lets go within 0.1 s, also on a
#: busy machine.
_LET_GO_SECS = 2.0


def _remove_temp(folder):
    """Delete *folder*, which a process that has just ended can still hold for a moment."""
    give_up = time.monotonic() + _LET_GO_SECS
    while folder:
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder) or time.monotonic() >= give_up:
            return
        time.sleep(0.02)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
