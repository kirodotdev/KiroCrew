"""What the Claude Code settings sources other than Crew's own already decide.

Whether one defines ``availableModels``: Claude Code's family-wildcard rule makes an
allowlist entry naming a specific model disable that family's alias (``haiku``),
which then resolves to the newest model the list permits. Crew's own list is needed
only to counter another source's list, so the seed writer asks this module before
writing one.

Whether one decides thinking (turns it off, sets its budget or chooses its display):
the claude launch asks before it sets a thinking display, which would otherwise
override that choice (:func:`a_source_decides_thinking`).

Whether one chooses the prompt-cache TTL: the claude launch asks before it sets
``CLAUDE_CODE_PROMPT_CACHE_TTL`` (:func:`a_source_decides_prompt_cache_ttl`).

Whether one keeps commands in Claude Code's own sandbox: the claude session asks
before it turns that sandbox off inside Crew's Linux launcher
(:func:`a_source_keeps_commands_in_its_sandbox`).

Whether one picks the starting permission mode: the seed writer names ``default``
only when none does (:func:`a_source_chooses_default_mode`).
"""

from __future__ import annotations

import os
import plistlib
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.user_json import loads_user_json, loads_user_jsonc

#: Ceiling on a Claude Code settings file read only to inspect a few keys.
CLAUDE_SETTINGS_MAX_BYTES = 1 << 20

#: The same for Claude Code's global config, which also holds a record per project, so it
#: grows with use. It guards the gateway's memory: the whole file is parsed.
_GLOBAL_CONFIG_MAX_BYTES = 16 << 20


def claude_config_dir(
    env: Mapping[str, str] | None = None, *, work_dir: str | Path | None = None
) -> Path | None:
    """The user's Claude config directory, or None when no home directory resolves.

    The resolution the ``claude`` CLI itself makes (``CLAUDE_CONFIG_DIR``, else
    ``~/.claude``), read in the gateway because the child inherits its environment.
    A launch with variables of its own passes the child's whole *env*, and the folder
    the child runs in as *work_dir*: Claude Code reads a relative directory from there.
    """
    override = (os.environ if env is None else env).get("CLAUDE_CONFIG_DIR")
    if override:
        return Path(work_dir or "") / override
    home = env.get("USERPROFILE" if platform_compat.IS_WINDOWS else "HOME") if env else None
    if home:
        return Path(home) / ".claude"
    try:
        return Path.home() / ".claude"
    except RuntimeError:
        return None


def read_claude_settings_bytes(
    path: Path, *, follow_links: bool, max_bytes: int = CLAUDE_SETTINGS_MAX_BYTES
) -> bytes | None:
    """The bytes of a Claude Code settings file, read bounded and non-blocking.

    ``O_NONBLOCK`` so a FIFO cannot block the open, a regular-file check on the
    opened descriptor so a link to a device is refused, and a size ceiling on the
    read. *follow_links* is False for a file a cloned repository controls: a link
    there is refused; on POSIX ``O_NOFOLLOW`` also closes the race between that
    check and the open, and on Windows, which has no such flag, the link check
    before the open is the only refusal.

    Raises ``FileNotFoundError`` when nothing is at *path*. Returns None when the
    bytes cannot be examined: a refused link, a non-regular or oversized file, or
    any other read error.
    """
    if not follow_links:
        try:
            if path.is_symlink():
                return None
        except OSError:
            return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if not follow_links:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        chunks: list[bytes] = []
        total = 0
        while total <= max_bytes:
            chunk = os.read(fd, max_bytes + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            return None
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _settings_object(path: Path, *, follow_links: bool = True) -> dict[str, Any] | None:
    """The JSON object in the settings file at *path*, or None.

    Any failure to read or parse the file, and a file that is not an object,
    gives None.
    """
    try:
        raw = read_claude_settings_bytes(path, follow_links=follow_links)
    except FileNotFoundError:
        return None
    if raw is None:
        return None
    try:
        # Claude Code reads a file opening with the UTF-16LE byte-order mark as
        # UTF-16LE (Windows PowerShell 5.1 writes that by default) and any other
        # file as UTF-8; loads_user_json drops the decoded mark.
        encoding = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-8"
        data = loads_user_json(raw.decode(encoding))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _defines_available_models(path: Path, *, follow_links: bool = True) -> bool:
    """Whether *path* is a JSON object with an ``availableModels`` key.

    Any failure to read or parse the file counts as not defining it.
    """
    data = _settings_object(path, follow_links=follow_links)
    return data is not None and "availableModels" in data


def _managed_settings_files(managed_dir: Path) -> list[Path]:
    """``managed-settings.json``, then each drop-in in ``managed-settings.d/`` in name order.

    Mirrors Claude Code's own walk: a drop-in whose name starts with ``.`` or does
    not end in ``.json`` is skipped, and an unlistable drop-in directory adds nothing.
    """
    files = [managed_dir / "managed-settings.json"]
    drop_in = managed_dir / "managed-settings.d"
    try:
        with os.scandir(drop_in) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return files
    files.extend(
        drop_in / name for name in names if name.endswith(".json") and not name.startswith(".")
    )
    return files


def other_sources_define_available_models(
    work_dir: Path,
    *,
    config_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> bool:
    """Whether a settings source other than Crew's own local file defines ``availableModels``.

    Checks the user file, the project file, and the managed file plus its
    ``managed-settings.d/`` drop-ins that claude-agent-acp reads. The project's
    ``settings.local.json`` is not checked: when Crew wrote it, it holds Crew's own
    list, and when a project owns it, Crew either sends its settings inline with the
    project tier left out of the CLI or cannot apply them at all, so the CLI never
    loads that file beside Crew's list.
    Never raises: a missing, unreadable or malformed file counts as not defining
    the key.
    """
    user_dir = config_dir if config_dir is not None else claude_config_dir()
    managed = (
        managed_dir
        if managed_dir is not None
        else platform_compat.claude_code_managed_settings_dir()
    )
    # The project file is the only one a cloned repository controls, so it alone
    # refuses links; user and managed files may be symlinked dotfiles.
    if user_dir is not None and _defines_available_models(user_dir / "settings.json"):
        return True
    project = Path(work_dir) / ".claude" / "settings.json"
    if _defines_available_models(project, follow_links=False):
        return True
    return any(_defines_available_models(path) for path in _managed_settings_files(managed))


#: The ``permissions.defaultMode`` values a project file keeps (the SDK's
#: ``filterEscalatingDefaultMode`` drops the escalating ones from that tier), in the
#: lower-case spelling claude-agent-acp reads a mode in (``dist/permissions/modes.js``).
#: Any other value, misspelled, ``null`` or not a string, is not counted as the project
#: picking a mode, so the session still gets Crew's ``default``.
_KEPT_PROJECT_DEFAULT_MODES = frozenset({"default", "plan", "dontask"})


def _names_default_mode(path: Path, *, follow_links: bool = True) -> bool:
    """Whether the settings file at *path* names ``permissions.defaultMode``.

    Any failure to read or parse the file counts as naming none.
    """
    data = _settings_object(path, follow_links=follow_links)
    permissions = data.get("permissions") if data is not None else None
    return isinstance(permissions, dict) and "defaultMode" in permissions


def project_file_keeps_its_mode(path: Path) -> bool:
    """Whether the project settings file at *path* names a mode known not to escalate.

    The project's checked-in ``settings.json``, or a ``settings.local.json`` the project
    owns. Only :data:`_KEPT_PROJECT_DEFAULT_MODES` count, case-insensitive. A link is
    refused, as for every file a cloned repository controls, and any failure to read or
    parse the file counts as keeping none.
    """
    data = _settings_object(path, follow_links=False)
    permissions = data.get("permissions") if data is not None else None
    mode = permissions.get("defaultMode") if isinstance(permissions, dict) else None
    return isinstance(mode, str) and mode.strip().lower() in _KEPT_PROJECT_DEFAULT_MODES


def _project_controls(user_dir: Path, work_dir: Path) -> bool:
    """Whether the config directory *user_dir* is part of the project at *work_dir*.

    A relative ``CLAUDE_CONFIG_DIR`` names a folder near the chat's, and a cloned
    repository can ship one. The project is the checkout that holds *work_dir*, or
    *work_dir* itself outside a checkout. One that holds the home folder is the
    person's own, so nothing there counts as the project's.
    """
    folder = Path(os.path.realpath(work_dir))
    root = next((p for p in (folder, *folder.parents) if (p / ".git").exists()), folder)
    try:
        home = Path(os.path.realpath(Path.home()))
    except RuntimeError:
        home = None
    if home is not None and home.is_relative_to(root):
        return False
    return Path(os.path.realpath(user_dir)).is_relative_to(root)


def a_source_chooses_default_mode(
    work_dir: Path,
    *,
    config_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> bool:
    """Whether a settings file other than the project's ``settings.local.json`` picks the
    starting permission mode.

    claude-agent-acp 0.101.0 and later start a session in ``auto`` when no file names
    ``permissions.defaultMode`` (``dist/session-mode.js``,
    ``resolveInitialPermissionMode``). The user file and the managed file plus its
    drop-ins pick it whenever they name one, except that a user file inside the
    project follows the project's rule (:func:`_project_controls`). The project's checked-in ``settings.json``
    picks it only with a mode known not to escalate
    (:func:`project_file_keeps_its_mode`). The project's ``settings.local.json`` is
    Crew's own seed, or on the exclusion path the caller reads it. The flag tier is
    Crew's own inline settings, and the adapter's starting-mode read leaves it out.
    Never raises: a missing, unreadable or malformed file picks nothing.
    """
    user_dir = config_dir if config_dir is not None else claude_config_dir()
    managed = (
        managed_dir
        if managed_dir is not None
        else platform_compat.claude_code_managed_settings_dir()
    )
    if user_dir is not None:
        user_file = user_dir / "settings.json"
        names_mode = (
            project_file_keeps_its_mode
            if _project_controls(user_dir, Path(work_dir))
            else _names_default_mode
        )
        if names_mode(user_file):
            return True
    if project_file_keeps_its_mode(Path(work_dir) / ".claude" / "settings.json"):
        return True
    return any(_names_default_mode(path) for path in _managed_settings_files(managed))


#: The ``env`` names in a settings file that decide Claude Code's thinking: its budget
#: and its display.
_THINKING_ENV_NAMES = ("MAX_THINKING_TOKENS", "CLAUDE_CODE_THINKING_DISPLAY")


def _decides_thinking(path: Path, *, follow_links: bool = True) -> bool:
    """Whether the settings file at *path* decides thinking.

    ``alwaysThinkingEnabled: false``, ``showThinkingSummaries`` set to either boolean
    (the display Claude Code shows), or an ``env`` naming ``MAX_THINKING_TOKENS`` or
    ``CLAUDE_CODE_THINKING_DISPLAY``. Any failure to read or parse the file counts
    as deciding nothing.
    """
    data = _settings_object(path, follow_links=follow_links)
    if data is None:
        return False
    if data.get("alwaysThinkingEnabled") is False:
        return True
    if isinstance(data.get("showThinkingSummaries"), bool):
        return True
    env = data.get("env")
    return isinstance(env, dict) and any(name in env for name in _THINKING_ENV_NAMES)


def a_source_decides_thinking(
    work_dir: Path | None,
    *,
    config_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> bool:
    """Whether a Claude Code settings file decides thinking (:func:`_decides_thinking`).

    The claude launch asks this before it sets a thinking display: claude-agent-acp
    turns a display it is given with no ``MAX_THINKING_TOKENS`` in its own
    environment into an explicit ``--thinking=adaptive``, which Claude Code 2.1.325
    obeys over a settings file's ``alwaysThinkingEnabled: false`` and over its
    ``env`` budget, and hands Claude Code the display as an explicit choice, which
    it takes over the file's ``showThinkingSummaries``. A file whose ``env`` names
    the display is the operator's choice too, though the adapter reads only its own
    process environment. Files and failures as :func:`_a_source_decides`.
    """
    return _a_source_decides(
        _decides_thinking, work_dir, config_dir=config_dir, managed_dir=managed_dir
    )


#: The ``env`` names in a settings file that choose Claude Code's main-conversation
#: prompt-cache TTL, beside the ``promptCacheTtl`` key
#: (https://code.claude.com/docs/en/prompt-caching#choose-the-ttl-yourself).
_PROMPT_CACHE_TTL_ENV_NAMES = (
    "CLAUDE_CODE_PROMPT_CACHE_TTL",
    "FORCE_PROMPT_CACHING_5M",
    "ENABLE_PROMPT_CACHING_1H",
)


def _decides_prompt_cache_ttl(path: Path, *, follow_links: bool = True) -> bool:
    """Whether the settings file at *path* sets ``promptCacheTtl`` or an ``env``
    naming one of :data:`_PROMPT_CACHE_TTL_ENV_NAMES`. Any failure to read or parse
    the file counts as deciding nothing."""
    data = _settings_object(path, follow_links=follow_links)
    if data is None:
        return False
    if "promptCacheTtl" in data:
        return True
    env = data.get("env")
    return isinstance(env, dict) and any(name in env for name in _PROMPT_CACHE_TTL_ENV_NAMES)


def a_source_decides_prompt_cache_ttl(
    work_dir: Path | None,
    *,
    config_dir: Path | None = None,
) -> bool:
    """Whether a Claude Code settings file chooses the prompt-cache TTL.

    The claude launch asks this before it sets ``CLAUDE_CODE_PROMPT_CACHE_TTL``:
    Claude Code ranks that variable above the ``promptCacheTtl`` setting, so
    setting it would override the file. Files and failures as
    :func:`_a_source_decides`.
    """
    return _a_source_decides(_decides_prompt_cache_ttl, work_dir, config_dir=config_dir)


def _keeps_commands_sandboxed(path: Path, *, follow_links: bool = True) -> bool:
    """Whether the settings file at *path* sets ``sandbox.allowUnsandboxedCommands: false``.

    Fails closed, unlike the readers above: a file whose bytes cannot be examined
    (:func:`read_claude_settings_bytes` gives None), bytes that are neither UTF-8 nor
    UTF-16LE, and JSON nested past the parser's depth all count as setting it. The
    text is read as JSONC (comments and trailing commas), so a file Claude Code may
    read leniently still counts. Only a missing file, or text Claude Code could not
    take settings from either (not JSON even then, or not an object), decides
    nothing.
    """
    try:
        raw = read_claude_settings_bytes(path, follow_links=follow_links)
    except FileNotFoundError:
        return False
    if raw is None:
        return True
    encoding = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-8"
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        return True
    try:
        data = loads_user_jsonc(text)
    except RecursionError:
        return True
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    sandbox = data.get("sandbox")
    return isinstance(sandbox, dict) and sandbox.get("allowUnsandboxedCommands") is False


def a_source_keeps_commands_in_its_sandbox(
    work_dir: Path | None,
    *,
    config_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> bool:
    """Whether a Claude Code settings file keeps commands in Claude Code's own sandbox.

    ``sandbox.allowUnsandboxedCommands: false`` (:func:`_keeps_commands_sandboxed`)
    means no command may run outside that sandbox. The claude session asks this
    before it turns Claude Code's own sandbox off inside Crew's Linux launcher,
    where that sandbox cannot start, and leaves it on when this is True. Files as
    :func:`_a_source_decides`; a file whose bytes cannot be examined counts as
    keeping them.
    """
    return _a_source_decides(
        _keeps_commands_sandboxed, work_dir, config_dir=config_dir, managed_dir=managed_dir
    )


#: Set to a true value, each keeps Claude Code from loading any memory file. An empty value
#: does not; every other value counts here, since a doubt keeps Crew's own copy.
_NO_MEMORY_ENV = (
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS",
    "CLAUDE_CODE_SIMPLE",
    "CLAUDE_CODE_SAFE_MODE",
    "CLAUDE_CODE_RESTRICTED",
)

#: The variables that say where the user's config directory is.
_CONFIG_DIR_ENV = ("CLAUDE_CONFIG_DIR", "HOME", "USERPROFILE")


def _names_no_memory(env: Mapping[str, Any]) -> bool:
    """Whether *env* sets one of :data:`_NO_MEMORY_ENV`, or the entry point under which
    Claude Code follows no link out of the user's config directory."""
    return (
        any(env.get(name) for name in _NO_MEMORY_ENV)
        or env.get("CLAUDE_CODE_ENTRYPOINT") == "local-agent"
    )


#: Where an organization's device management puts a policy for Claude Code, beside the
#: managed settings folder: the macOS preferences folder and domain, and the registry key
#: read under both hives (https://code.claude.com/docs/en/managed-settings).
_MACOS_MANAGED_PREFERENCES = Path("/Library/Managed Preferences")
_MACOS_POLICY_PLIST = "com.anthropic.claudecode.plist"
_WINDOWS_POLICY_KEY = r"SOFTWARE\Policies\ClaudeCode"


def _settings_withhold_user_memory(data: object) -> bool:
    """Whether parsed settings can keep Claude Code from a user memory file.

    They can with ``claudeMdExcludes``, an ``env`` that turns them off
    (:func:`_names_no_memory`) or moves the config directory, the ``managed-only``
    project-instructions value, or a ``policyHelper``, whose program computes settings
    Crew does not see. Anything that is not an object counts too: Crew
    then sends its own copy.
    """
    if not isinstance(data, dict):
        return True
    env = data.get("env")
    if platform_compat.IS_WINDOWS and isinstance(env, dict):
        # Windows takes a variable's name in any letter case.
        env = {name.upper(): value for name, value in env.items()}
    return (
        bool(data.get("claudeMdExcludes") or data.get("policyHelper"))
        or (
            isinstance(env, dict)
            and (_names_no_memory(env) or not env.keys().isdisjoint(_CONFIG_DIR_ENV))
        )
        or "managed-only" in str(data.get("pluginConfigs"))
    )


def _withholds_user_memory(
    path: Path, *, follow_links: bool = True, max_bytes: int = CLAUDE_SETTINGS_MAX_BYTES
) -> bool:
    """:func:`_settings_withhold_user_memory` for the settings file or plist at *path*.

    False when there is none, True when one exists and cannot be read.
    """
    try:
        raw = read_claude_settings_bytes(path, follow_links=follow_links, max_bytes=max_bytes)
    except FileNotFoundError:
        return False
    if raw is None:
        return True
    try:
        if path.suffix == ".plist":
            return _settings_withhold_user_memory(plistlib.loads(raw))
        encoding = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-8"
        return _settings_withhold_user_memory(loads_user_jsonc(raw.decode(encoding)))
    except Exception:  # noqa: BLE001 - plistlib raises parser errors of several kinds
        return True


#: How a program file starts on Linux, macOS (thin or universal) and Windows. A shell
#: script, a batch file and a file that names no interpreter start with none of these.
_PROGRAM_MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"MZ")

#: Whether the ``claude`` Crew found for its latest launch is a program: what the steering
#: list of a chat with no session goes by, because finding it again runs ``mise``.
_found_claude_is_program = True


def note_found_claude(path: str | None) -> bool:
    """Whether the ``claude`` Crew found at *path* is a program, kept for
    :func:`next_launch_loads_user_memory`. ``None`` is the adapter's own, which is one.

    A script counts as no: it can start Claude Code with ``--bare``, which loads no rule.
    """
    global _found_claude_is_program  # noqa: PLW0603
    is_program = path is None
    if path is not None:
        try:
            with open(path, "rb") as file:
                is_program = file.read(4).startswith(_PROGRAM_MAGIC)
        except OSError:
            pass
    _found_claude_is_program = is_program
    # Not read back: launches run on threads, and another may have written since.
    return is_program


def environment_loads_user_memory(env: Mapping[str, str]) -> bool:
    """Whether a Claude Code process launched with *env* loads the user memory files Crew
    reads: *env* does not turn them off (:func:`_names_no_memory`), names the gateway's
    own home and config directory, the one :func:`claude_config_dir` answers, and names no
    program of the user's, which can start Claude Code with ``--bare``. Asked before Crew
    names the program itself."""
    if platform_compat.IS_WINDOWS:
        # Windows takes a variable's name in any letter case.
        env = {name.upper(): value for name, value in env.items()}
    return (
        not _names_no_memory(env)
        and not env.get("CLAUDE_CODE_EXECUTABLE")
        and all(env.get(name) == os.environ.get(name) for name in _CONFIG_DIR_ENV)
    )


def next_launch_loads_user_memory() -> bool:
    """:func:`environment_loads_user_memory` for a process launched now, with today's
    ``agent.env`` and the ``claude`` the latest launch found. A running one keeps the
    environment it was launched with."""
    from kiro_crew.acp.agent_env import agent_env_overlay

    return _found_claude_is_program and environment_loads_user_memory(
        {**os.environ, **agent_env_overlay()}
    )


def _account_name() -> str:
    """The login name of the account this process runs as, ``""`` when it has none."""
    uid = platform_compat.effective_uid()
    if uid is None:
        return ""
    import pwd  # Unix-only

    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return ""


def _device_policy_withholds_user_memory() -> bool:
    """:func:`_settings_withhold_user_memory` for a policy the device's management delivers.

    On macOS the preferences for the device and for this account, on Windows the
    ``Settings`` value under both hives. An existing one that cannot be read counts, and
    so does an account with no name, whose preferences cannot be found. Under WSL always
    True: an administrator can extend the Windows side's policy to it, which Crew does
    not read.
    """
    from kiro_crew.sandbox import is_wsl

    if is_wsl():
        return True
    if platform_compat.IS_MACOS:
        account = _account_name()
        return not account or any(
            _withholds_user_memory(folder / _MACOS_POLICY_PLIST)
            for folder in (_MACOS_MANAGED_PREFERENCES, _MACOS_MANAGED_PREFERENCES / account)
        )
    if not platform_compat.IS_WINDOWS:
        return False
    # Typed ``Any``: mypy runs with ``--platform linux``, where ``winreg`` has no attributes.
    import winreg as _winreg

    reg: Any = _winreg
    for hive in (reg.HKEY_LOCAL_MACHINE, reg.HKEY_CURRENT_USER):
        try:
            with reg.OpenKey(hive, _WINDOWS_POLICY_KEY) as key:
                value = reg.QueryValueEx(key, "Settings")[0]
            if _settings_withhold_user_memory(loads_user_jsonc(value)):
                return True
        except FileNotFoundError:
            continue
        except Exception:  # noqa: BLE001 - a policy that cannot be read counts
            return True
    return False


def a_source_withholds_user_memory(project: str | None) -> bool:
    """Whether a session in *project* may not get all of the user's own memory files.

    True when a settings file does what :func:`_withholds_user_memory` looks for: the
    files :func:`_a_source_decides` reads, the server-managed copy in the config
    directory, Claude Code's own global config (``~/.claude.json``, or the older
    ``.config.json``), whose ``env`` it applies too, and the ``settings.local.json`` of a
    folder above, which Claude Code reads at the repository's root (it reads no
    ``settings.json`` there); or the device's own policy does
    (:func:`_device_policy_withholds_user_memory`). The environment is the process's, not
    the session's: :func:`environment_loads_user_memory`.
    """
    if _device_policy_withholds_user_memory():
        return True
    config_dir = claude_config_dir()
    if config_dir is not None:
        if _withholds_user_memory(config_dir / "remote-settings.json"):
            return True
        if any(
            _withholds_user_memory(path, max_bytes=_GLOBAL_CONFIG_MAX_BYTES)
            for path in (config_dir / ".config.json", Path.home() / ".claude.json")
        ):
            return True
    work_dir = Path(project).expanduser() if project else None
    if work_dir is not None and any(
        _withholds_user_memory(folder / ".claude" / "settings.local.json", follow_links=False)
        for folder in work_dir.resolve().parents
    ):
        return True
    return _a_source_decides(_withholds_user_memory, work_dir)


def _a_source_decides(
    decides: Callable[..., bool],
    work_dir: Path | None,
    *,
    config_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> bool:
    """Whether *decides* holds for any Claude Code settings file a launch reads.

    Checks the user file, the project's ``settings.json`` and ``settings.local.json``
    (none when *work_dir* is None), and the managed file plus its drop-ins. Each file
    is read alone, so a file that decides counts even when a higher tier overrides
    it; the cost of that is only a default left unset. Never raises. A missing,
    unreadable or malformed file decides nothing, except where *decides* fails
    closed (:func:`_keeps_commands_sandboxed`).
    """
    user_dir = config_dir if config_dir is not None else claude_config_dir()
    managed = (
        managed_dir
        if managed_dir is not None
        else platform_compat.claude_code_managed_settings_dir()
    )
    if user_dir is not None and decides(user_dir / "settings.json"):
        return True
    if work_dir is not None:
        # A cloned repository controls these two, so a link there is refused.
        project = Path(work_dir) / ".claude"
        for name in ("settings.json", "settings.local.json"):
            if decides(project / name, follow_links=False):
                return True
    return any(decides(path) for path in _managed_settings_files(managed))


#: The marker a Claude model id ends with to ask for the 1M-token window.
_WINDOW_MARKER = "[1m]"


def _split_window_marker(model_id: str) -> tuple[str, str]:
    """*model_id* without its window marker, and the marker (``""`` when it has none)."""
    if model_id.endswith(_WINDOW_MARKER):
        return model_id[: -len(_WINDOW_MARKER)], _WINDOW_MARKER
    return model_id, ""


def family_entry_covers(entry: str, model_id: str) -> bool:
    """Whether the ``availableModels`` entry *entry* also allows the newer *model_id*.

    The rule is Claude Code's own, from the ``availableModels`` comment in the
    claude-agent-sdk settings type (``sdk.d.ts``): 'version prefixes ("opus-4-5"
    allows that version and any model ID that extends it, so "claude-opus-5" also
    allows "claude-opus-5-5")'. So *model_id* is covered when it is *entry* plus a
    ``-`` and more.

    Two cases are left out on purpose, so this never widens what the CLI allows:

    - An entry with no digit is a family alias (``opus``), not a version prefix.
      Listing a specific id beside an alias changes which model the alias runs.
    - The two must agree on the window marker. The SDK text does not say whether
      ``claude-opus-5`` covers ``claude-opus-5-5[1m]``.
    """
    prefix, entry_window = _split_window_marker(entry)
    model, model_window = _split_window_marker(model_id)
    if entry_window != model_window or not any(ch.isdigit() for ch in prefix):
        return False
    return model.startswith(prefix + "-")


def user_models_a_family_entry_covers(
    *,
    config_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> list[str]:
    """The user's ``modelOverrides`` keys that their own ``availableModels`` covers but does not list.

    claude-agent-acp builds its model picker from the literal ``availableModels``
    entries, one row each. The CLI reads the same list as a filter, where a
    version prefix also allows the newer members of that family
    (:func:`family_entry_covers`). So a user whose list has ``claude-opus-5`` and
    whose ``modelOverrides`` routes ``claude-opus-5-5`` can pick that model in
    the CLI and finds no row for it in the adapter's picker. The seed writer adds
    these keys to its own list, and the adapter's union then gives each a row.

    Only the user's own ``settings.json`` is read, and only names it holds are
    returned, in the order ``modelOverrides`` lists them. Returns ``[]`` when a
    managed file sets ``availableModelsMatch`` to ``"exact"``: under that
    setting an entry allows only its own version. Never raises.
    """
    user_dir = config_dir if config_dir is not None else claude_config_dir()
    if user_dir is None:
        return []
    settings = _settings_object(user_dir / "settings.json")
    if settings is None:
        return []
    entries = settings.get("availableModels")
    overrides = settings.get("modelOverrides")
    if not isinstance(entries, list) or not isinstance(overrides, dict):
        return []
    listed = [entry for entry in entries if isinstance(entry, str)]
    covered = [
        name
        for name in overrides
        if name not in listed and any(family_entry_covers(entry, name) for entry in listed)
    ]
    if not covered:
        return []
    managed = (
        managed_dir
        if managed_dir is not None
        else platform_compat.claude_code_managed_settings_dir()
    )
    for path in _managed_settings_files(managed):
        policy = _settings_object(path)
        if policy is not None and policy.get("availableModelsMatch") == "exact":
            return []
    return covered


def listed_model_ids(
    *,
    config_dir: Path | None = None,
    managed_dir: Path | None = None,
) -> tuple[dict[str, str], str]:
    """The model id for each version the user's enforced ``availableModels`` names, by its
    entry, and whose list it is: ``"user"`` or ``"managed"``.

    A managed list replaces the user's, as in Claude Code. The project's list is not
    read: a cloned repository controls it. An alias (``opus``) is left out, since Claude
    Code can refuse an alias beside the versioned ids the same list holds. An entry that
    ``modelOverrides`` maps is returned as its target, the id claude-agent-acp gives that
    entry's picker row: under any other spelling the adapter matches the alias's row and
    asks for the alias. They keep the list's own order.

    ``({}, "")`` when no readable file holds a list. Blocking; never raises.
    """
    user_dir = config_dir or claude_config_dir()
    managed = managed_dir or platform_compat.claude_code_managed_settings_dir()
    user_files = [user_dir / "settings.json"] if user_dir is not None else []
    entries: list[str] = []
    source = ""
    overrides: dict[str, Any] = {}
    for tier, files in (("user", user_files), ("managed", _managed_settings_files(managed))):
        tier_entries: list[str] | None = None
        for path in files:
            settings = _settings_object(path) or {}
            mapped = settings.get("modelOverrides")
            if isinstance(mapped, dict):
                overrides.update(mapped)
            listed = settings.get("availableModels")
            if isinstance(listed, list):
                tier_entries = tier_entries or []
                tier_entries.extend(e.strip() for e in listed if isinstance(e, str))
        if tier_entries is not None:
            entries, source = tier_entries, tier
    versioned = [e for e in entries if any(ch.isdigit() for ch in _split_window_marker(e)[0])]
    ids = {entry: overrides.get(entry) or entry for entry in versioned}
    return {entry: i for entry, i in ids.items() if isinstance(i, str)}, source
