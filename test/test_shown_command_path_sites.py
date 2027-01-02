"""Each path-looking value product code splices raw into command text is listed here.

A command Kiro Crew shows a person in backticks, or hands an agent as one command line,
is pasted as written, so a path in it goes through ``shell_quoted`` (or ``shlex.quote``):
unquoted, a folder named ``my (copy)`` is a bash syntax error and a space splits the
path. This test lists each raw value whose expression looks like a path but holds
something else, with what it holds, so a new raw path fails until it is quoted or listed.

Command text is an f-string field inside a backtick span that holds more than the field,
or a field of an f-string that starts with ``cd `` or holds `` && ``. A value is quoted
when it is a ``shell_quoted``, ``shlex.quote``, ``shlex.join`` or ``*_shell_quoted``
call, or a name its function bound to one. A field inside ``"..."`` is not counted:
a space, ``(`` and ``+`` are literal there. The scan cannot see command text built
with ``%`` or ``.format``, a command assembled across functions, or a path held under
a name that does not look like one.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import PurePath

import file_facts
import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_shown_command_path_sites")

_QUOTERS = frozenset(
    {"shell_quoted", "quote", "join", "_shell_quoted", "_sh_quote", "list2cmdline"}
)
_LOOKS_LIKE_A_PATH = re.compile(
    r"path|dir\b|_dir|root|dest|script|checkout|worktree|file|folder|home|cwd|executable|"
    r"binary|python|repo|target|shown",
    re.IGNORECASE,
)

#: The managed machine's fixed paths, all under ``/projects``, spliced into its setup script.
_MANAGED_MACHINE_PATHS = (
    "CREW_HOME",
    "PIDFILE",
    "PIPX_HOME",
    "PYTHON_BIN",
    "ROOT",
    "SANDBOX_DIR",
    "XDG_DATA_HOME",
)

#: The Lightsail host's fixed paths, spliced into its user data and install scripts.
_LIGHTSAIL_HOST_PATHS = (
    ("cloud/lightsail_install.py", "LOG_FILE"),
    ("cloud/lightsail_install.py", "STATE_DIR"),
    ("cloud/lightsail_install.py", "STATE_FILE"),
    ("cloud/lightsail_install.py", "home"),
    ("cloud/lightsail_userdata.py", "state_dir"),
)

#: ``(file under src/kiro_crew, value expression)``: what the raw value holds instead.
_LISTED_RAW_VALUES = {
    ("browser_harness/helper_worker.py", "_FOLDER_INPUT_FLAG"): "a JavaScript property name",
    ("cloud/login.py", "_LOGIN_PID_PATH"): "a $KC_LOGIN_DIR path, always inside double quotes",
    ("cloud/login.py", "_login_dir_guard()"): "a shell snippet, not a path",
    **{site: "a fixed path with no space" for site in _LIGHTSAIL_HOST_PATHS},
    ("cloud/lightsail_userdata.py", "lightsail_install.prep_script()"): "a shell snippet",
    ("dashboard/chat_turn/slash_commands.py", "shown or workflow_ref"): "a /workflow argument",
    ("dashboard/source_providers/runner.py", "executable"): "gh or glab",
    ("managed_env/install.py", "PYTHON_CANDIDATES"): "interpreter names, split on purpose",
    **{("managed_env/install.py", name): "a fixed path" for name in _MANAGED_MACHINE_PATHS},
    ("pod/provision.py", "MIN_PYTHON[0]"): "a version number",
    ("pod/provision.py", "MIN_PYTHON[1]"): "a version number",
    ("pod/provision.py", "checkout.name"): "a pod name, validated to letters, digits and . _ -",
    ("slack/interactions_settings.py", "shown"): "a Slack channel name",
}


def _call_name(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _quoted_names(function: ast.AST) -> set[str]:
    """Names *function* binds to a quoting call, so a later field naming one is quoted."""
    return {
        target.id
        for node in ast.walk(function)
        if isinstance(node, ast.Assign) and _call_name(node.value) in _QUOTERS
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _command_values(joined: ast.JoinedStr, source: str, quoted_names: frozenset[str]):
    """The raw values *joined* splices into command text, as source expressions."""
    parts = joined.values
    literal = "".join(str(p.value) if isinstance(p, ast.Constant) else "\0" for p in parts)
    whole_command = literal.lstrip().startswith("cd ") or " && " in literal
    offset = 0
    for part in parts:
        if isinstance(part, ast.Constant):
            offset += len(str(part.value))
            continue
        before, after = literal[:offset], literal[offset + 1 :]
        offset += 1
        value = part.value
        if _call_name(value) in _QUOTERS:
            continue
        if isinstance(value, ast.Name) and value.id in quoted_names:
            continue
        if before.count("`") % 2 == 1:
            opened = before[before.rfind("`") + 1 :]
            closed = after.split("`", 1)[0]
            if not opened.strip() and not closed.strip():
                continue
            context = opened
        elif whole_command:
            context = before[before.rfind("\n") + 1 :]
        else:
            continue
        if context.count('"') % 2 == 1:
            continue
        yield ast.get_source_segment(source, value) or ""


def _is_product_code(relative: PurePath) -> bool:
    return not (
        relative.parts[0] == "_vendor"
        or "tests" in relative.parts
        or relative.name.startswith("test_")
    )


@file_facts.per_text
def _raw_command_paths(source: str) -> set[str]:
    """Path-looking raw values in command text, each read against its own function."""
    found: set[str] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return found
    pending: list[tuple[ast.AST, frozenset[str]]] = [(tree, frozenset())]
    while pending:
        node, quoted_names = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            quoted_names = frozenset(_quoted_names(node))
        if isinstance(node, ast.JoinedStr):
            for expression in _command_values(node, source, quoted_names):
                if _LOOKS_LIKE_A_PATH.search(expression):
                    found.add(expression)
        pending.extend((child, quoted_names) for child in ast.iter_child_nodes(node))
    return found


@functools.lru_cache(maxsize=1)
def _scan() -> frozenset[tuple[str, str]]:
    root = source_corpus.src_root()
    raw: set[tuple[str, str]] = set()
    with source_corpus.untraced():
        for path, text in source_corpus.iter_source_texts():
            relative = path.relative_to(root)
            if _is_product_code(relative):
                raw |= {(relative.as_posix(), e) for e in _raw_command_paths(text)}
    return frozenset(raw)


def test_every_raw_path_in_shown_command_text_is_listed() -> None:
    raw = _scan()
    unlisted = sorted(raw - _LISTED_RAW_VALUES.keys())
    no_longer_raw = sorted(_LISTED_RAW_VALUES.keys() - raw)
    assert not unlisted, f"quote these with shell_quoted(), or list them with why: {unlisted}"
    assert not no_longer_raw, f"drop these from _LISTED_RAW_VALUES: {no_longer_raw}"


def test_the_scan_flags_a_raw_path_and_passes_a_quoted_one() -> None:
    source = (
        "def note(dest, name):\n"
        "    q = shlex.quote(dest)\n"
        '    a = f"clear it with `git worktree remove {dest}`"\n'
        '    b = f"clear it with `git worktree remove {shell_quoted(dest)}`"\n'
        '    c = f"or `rm -rf {q}`, or open `{dest}`, or `pod up {name}`"\n'
        '    d = f"cd {root} && make"\n'
        "    e = f'run `bash \"{dest}\"`'\n"
    )
    assert _raw_command_paths(source) == {"dest", "root"}
    assert ("dashboard/source_providers/runner.py", "executable") in _scan()
