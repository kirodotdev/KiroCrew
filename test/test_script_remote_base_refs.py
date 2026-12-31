"""No script in the repository hands git a remote's base by its short name.

git resolves a short ``origin/<base>`` to a local branch, tag or other ref of that
name before ``refs/remotes/origin/<base>``, and only warns that the name is
ambiguous; ``upstream/<base>`` reads the same way. So a script that builds the short
form reads a namesake whenever a clone holds one. The scans below fail on a script or
a command line that builds one for either remote, at the start of a ref or right
after a range's ``..``, in every scripts directory of the repository, the workflows,
and the kirocrew-prepare-pr profile commands. A line that needs the short name itself
(preflight asks git what it resolves to) carries ``# short-origin-ok: <reason>``, or
``// short-origin-ok: <reason>`` in JavaScript.
"""

from __future__ import annotations

import ast
import json
import os
import re
import string
import subprocess
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import default_timeout

REPO = Path(__file__).resolve().parents[1]
PREPARE_PR = REPO / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
#: The scripts directories outside ``src/``, the workflows among them.
FIXED_ROOTS = (
    REPO / "scripts",
    REPO / ".github",
    REPO / "website" / "scripts",
    REPO / "website" / "electron" / "scripts",
)
#: Every directory the repository keeps scripts in.
SCRIPT_ROOTS = (
    *FIXED_ROOTS,
    *sorted(path for path in (REPO / "src").rglob("scripts") if path.is_dir()),
)
PYTHON = (".py",)
COMMAND_LINES = (".sh", ".bash", ".ps1", ".psm1", ".yml", ".yaml")
JAVASCRIPT = (".mjs", ".js", ".cjs")
REMOTES = ("origin", "upstream")
_REMOTE = "(?:{})".format("|".join(REMOTES))
#: A name that holds a remote: ``remote``, ``self._remote``, ``remote_name``,
#: ``upstream``. ``origin`` is left out: the capture scripts use it for an HTTP origin.
_REMOTE_VARIABLE = r"(?:\w*_)?(?:remote(?:_name)?|upstream)"
REMOTE_NAME = re.compile(_REMOTE_VARIABLE, re.IGNORECASE)
ALLOWED = re.compile(r"(?:#|//)\s*short-origin-ok:\s*\S.{9,}")
# Where a ref starts in a command line: not after a word or a path (a full
# ``refs/remotes/origin/...`` has a slash before it), but after a range's ``..``.
_REF_START = r"(?<![\w/-])(?<![^.]\.)"
# A short ref in a command line: the remote's name, then a name, a variable, a quote
# or a template field after the slash.
SHELL_SHORT_REF = re.compile(_REF_START + _REMOTE + r"""/[\w.${"'-]""")
# A remote held in a shell variable at the head of a ref: ``"$remote/$base"``, with or
# without a default (``"${REMOTE:-origin}/$base"``, ``${REMOTE:=origin}``).
SHELL_REMOTE_REF = re.compile(
    _REF_START + r"\$\{?" + _REMOTE_VARIABLE + r"(?::?[-=+?][^}/]*)?\}?/", re.IGNORECASE
)
# A git command string that ends with the remote's prefix, its base joined on after it.
_REF_AT_COMMAND_END = re.compile(_REF_START + _REMOTE + r"/$")
# A JavaScript literal that is a short ref or starts one, alone or after a range's
# ``..``: ``'origin/main'``, ``'origin/' + base``, a template ``HEAD..origin/${base}``.
JS_SHORT_REF = re.compile(
    r"""(['"`])(?:[^\s'"`]*?\.\.)?""" + _REMOTE + r"""/[^\s'"`]*?(?:\1|\$\{)"""
)
# The same with the remote held in a variable: a template ``${remote}/...`` or
# ``remote + '/'``.
JS_REMOTE_REF = re.compile(
    r"""`(?:[^\s'"`]*?\.\.)?\$\{\s*[\w.]*(?:remote(?:name)?|upstream)\s*\}/"""
    r"""|\b[\w.]*(?:remote(?:name)?|upstream)\s*\+\s*['"`]/""",
    re.IGNORECASE,
)
# A git command written as one JavaScript string, first or after ``&&`` or ``||``: its
# words read as a command line. A ``;`` is left out, because prose uses it too
# (``'directory chip resolved; git refs inert'``).
_JS_GIT_START = r"""['"`](?:[^'"`]*?(?:&&|\|\|)\s*)?git\s"""
JS_GIT_COMMAND = re.compile(_JS_GIT_START + r"""([^'"`]*)""")
# A JavaScript file that runs git, read from its code lines only. Anywhere else a ref
# is display text: the capture scripts render fixture data such as a worktree card's
# ``base: 'origin/HEAD'``, and their comments name git commands.
JS_RUNS_GIT = re.compile(r"""['"`]git['"`]|\bgit\(|""" + _JS_GIT_START)
# The text of a Python string build marks each formatted value as one of these two.
_OTHER_VALUE = "\x00"
_A_REMOTE = "\x01"
# A short ref in a build that is one ref: at its start or right after a range's
# ``..``, the remote's name and a name or a value after the slash, or a value that
# holds a remote and a slash.
_SHORT_REF_IN_BUILD = re.compile(r"(?:^|\.\.)(?:" + _REMOTE + r"/[\w.\x00\x01-]|\x01/)")


def script_files(suffixes: tuple[str, ...]) -> list[Path]:
    """Every file with one of ``suffixes`` under a scripts directory."""
    found = set()
    for root in SCRIPT_ROOTS:
        for path in root.rglob("*"):
            parts = set(path.relative_to(REPO).parts)
            if path.suffix in suffixes and path.is_file() and not parts & {"node_modules"}:
                found.add(path)
    return sorted(found)


def _text(node: ast.AST) -> str | None:
    is_text = isinstance(node, ast.Constant) and isinstance(node.value, str)
    return node.value if is_text else None


def _lists_remotes(node: ast.AST | None) -> bool:
    items = node.elts if isinstance(node, (ast.Tuple, ast.List, ast.Set)) else []
    return any(_text(item) in REMOTES for item in items)


def _remote_loop_names(tree: ast.AST) -> set[str]:
    """The names a loop binds to remote names: ``for remote in ("upstream", "origin")``,
    or a loop over a name assigned such a tuple."""
    remote_lists = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and _lists_remotes(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            remote_lists |= {target.id for target in targets if isinstance(target, ast.Name)}
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.For, ast.comprehension)):
            continue
        over = node.iter
        listed = isinstance(over, ast.Name) and over.id in remote_lists
        if isinstance(node.target, ast.Name) and (listed or _lists_remotes(over)):
            names.add(node.target.id)
    return names


def _holds_a_remote(node: ast.AST, loop_names: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in loop_names or bool(REMOTE_NAME.fullmatch(node.id))
    return isinstance(node, ast.Attribute) and bool(REMOTE_NAME.fullmatch(node.attr))


def _sum_operands(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [*_sum_operands(node.left), *_sum_operands(node.right)]
    return [node]


def _percent_parts(template: str, values: ast.expr) -> list[str | ast.expr | None]:
    """``template % values``, a field read in order (``%s``) or by key (``%(base)s``)."""
    args = values.elts if isinstance(values, ast.Tuple) else [values]
    by_key = (
        {_text(key): value for key, value in zip(values.keys, values.values) if key is not None}
        if isinstance(values, ast.Dict)
        else {}
    )
    parts: list[str | ast.expr | None] = []
    position = end = 0
    for field in re.finditer(r"%(?:\((\w+)\))?s", template):
        parts.append(template[end : field.start()])
        key = field.group(1)
        if key is None:
            parts.append(args[position] if position < len(args) else None)
            position += 1
        else:
            parts.append(ast.Name(id=key) if REMOTE_NAME.fullmatch(key) else by_key.get(key))
        end = field.end()
    parts.append(template[end:])
    return parts


def _format_parts(call: ast.Call, template: str) -> list[str | ast.expr | None]:
    parts: list[str | ast.expr | None] = []
    position = 0
    for literal, field, _spec, _conversion in string.Formatter().parse(template):
        parts.append(literal)
        if field is None:
            continue
        if field == "" or field.isdigit():
            index = int(field) if field else position
            if not field:
                position += 1
            parts.append(call.args[index] if index < len(call.args) else None)
            continue
        # A field named for a remote holds one, whatever the call passes for it.
        passed = [keyword.value for keyword in call.keywords if keyword.arg == field]
        named = REMOTE_NAME.fullmatch(field) or not passed
        parts.append(ast.Name(id=field) if named else passed[0])
    return parts


def _build_parts(node: ast.AST) -> list[str | ast.expr | None] | None:
    """A string ``node`` builds, as its text and the values formatted into it, in order.

    None when ``node`` builds no string. A value that cannot be told is ``None``.
    """
    if isinstance(node, ast.JoinedStr):
        return [part.value for part in node.values]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        operands = _sum_operands(node)
        if all(_text(operand) is None for operand in operands):
            return None
        return [operand if _text(operand) is None else _text(operand) for operand in operands]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        template = _text(node.left)
        return None if template is None else _percent_parts(template, node.right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        template = _text(node.func.value)
        if node.func.attr != "format" or template is None:
            return None
        try:
            return _format_parts(node, template)
        except (ValueError, IndexError):
            return None
    text = _text(node)
    return None if text is None else [text]


def _mark(part: str | ast.expr | None, loop_names: set[str]) -> str:
    """One part of a build as text: its own text, a string constant formatted into it
    (``"{}/{}".format("origin", base)``), or a mark for any other value."""
    if isinstance(part, str):
        return part
    if part is None:
        return _OTHER_VALUE
    constant = _text(part)
    if constant is not None:
        return constant
    return _A_REMOTE if _holds_a_remote(part, loop_names) else _OTHER_VALUE


def _builds_a_short_ref(parts: list[str | ast.expr | None], loop_names: set[str]) -> bool:
    text = "".join(_mark(part, loop_names) for part in parts).removesuffix("\n")
    # Text with whitespace is a message that mentions the base. One trailing newline
    # does not count: that is the ref written to git's stdin.
    # shortcut: a git command written as one shell string reads as a message too; add a
    # rule for it if a script ever runs git through shell=True.
    return not any(ch.isspace() for ch in text) and bool(_SHORT_REF_IN_BUILD.search(text))


def short_ref_builds(source: str) -> list[int]:
    """The lines of Python ``source`` that build a short remote ref."""
    lines = source.splitlines()
    tree = ast.parse(source)
    loop_names = _remote_loop_names(tree)
    found = set()
    for node in ast.walk(tree):
        parts = _build_parts(node)
        if parts is None or not _builds_a_short_ref(parts, loop_names):
            continue
        if not ALLOWED.search(lines[node.lineno - 1]):
            found.add(node.lineno)
    return sorted(found)


def names_a_short_ref(command: str) -> bool:
    """Does one command line name a short remote ref?"""
    return bool(SHELL_SHORT_REF.search(command) or SHELL_REMOTE_REF.search(command))


def command_short_ref_lines(text: str) -> list[int]:
    """The lines of a shell, PowerShell or workflow file that name a short remote ref.

    A comment line is prose: a workflow explains what its probe checks there.
    """
    return [
        number
        for number, line in enumerate(text.splitlines(), 1)
        if not line.lstrip().startswith("#")
        and not ALLOWED.search(line)
        and names_a_short_ref(line)
    ]


def _js_git_command_names_a_short_ref(command: str) -> bool:
    return names_a_short_ref(command) or bool(_REF_AT_COMMAND_END.search(command))


def _js_builds_a_short_ref(line: str) -> bool:
    if JS_SHORT_REF.search(line) or JS_REMOTE_REF.search(line):
        return True
    commands = (git.group(1) for git in JS_GIT_COMMAND.finditer(line))
    return any(_js_git_command_names_a_short_ref(command) for command in commands)


def js_short_ref_lines(text: str) -> list[int]:
    """The lines of a JavaScript file that build a short remote ref, if it runs git."""
    code = [
        (number, line)
        for number, line in enumerate(text.splitlines(), 1)
        if not line.lstrip().startswith(("//", "*", "/*"))
    ]
    if not any(JS_RUNS_GIT.search(line) for _, line in code):
        return []
    return [
        number for number, line in code if not ALLOWED.search(line) and _js_builds_a_short_ref(line)
    ]


@pytest.mark.parametrize(
    ("suffixes", "scan", "floor"),
    [
        (PYTHON, short_ref_builds, 100),
        (COMMAND_LINES, command_short_ref_lines, 50),
        (JAVASCRIPT, js_short_ref_lines, 100),
    ],
    ids=["python", "command-lines", "javascript"],
)
def test_no_script_builds_a_short_remote_ref(suffixes, scan, floor) -> None:
    missing = [root.relative_to(REPO).as_posix() for root in FIXED_ROOTS if not root.is_dir()]
    assert not missing, "a scripts directory the scan reads is gone: {}".format(missing)
    files = script_files(suffixes)
    assert len(files) > floor, "the scan found too few files to mean anything"

    offenders = [
        "{}:{}".format(path.relative_to(REPO).as_posix(), line)
        for path in files
        for line in scan(path.read_text(encoding="utf-8"))
    ]

    assert not offenders, (
        "these lines build a short <remote>/<name> ref, which a local branch, tag or "
        "other ref of that name shadows; spell refs/remotes/<remote>/<name>, or mark a "
        "line that needs the short name with '# short-origin-ok: <reason>': " + ", ".join(offenders)
    )


@pytest.mark.parametrize(
    "source",
    [
        'ref = "origin/" + base',
        'ref = "origin/%s" % base',
        'ref = "origin/{}".format(base)',
        'ref = f"origin/{base}"',
        'ref = "origin/main"',
        'ref = "origin/main\\n"',
        'ref = "origin/%s\\n" % base',
        'ref = "origin/{}\\n".format(base)',
        'ref = f"origin/{base}\\n"',
        'run(["git", "merge-base", "HEAD", "origin/main"])',
        'ref = "origin/" + base  # short-origin-ok: too short',
        'ref = "upstream/main"',
        'ref = f"upstream/{branch}"',
        'ref = f"{remote}/{branch}"',
        'ref = f"{self._remote}/{branch}"',
        'ref = f"{upstream}/{BASE_BRANCH}"',
        'ref = remote + "/" + branch',
        'ref = "%s/%s" % (remote, branch)',
        'ref = "{}/{}".format(remote, branch)',
        'ref = "{remote}/{branch}".format(remote=name, branch=branch)',
        'ref = "{r}/{b}".format(r=remote_name, b=branch)',
        'refs = [f"{name}/{branch}" for name in ("upstream", "origin")]',
        'count = git("rev-list", "--count", f"HEAD..origin/{base}")',
        'count = git("rev-list", "--count", f"HEAD..{remote}/{base}")',
        'span = "HEAD..origin/main"',
        'span = start + "..origin/" + branch',
        'ref = "origin/%(base)s" % {"base": base}',
        'ref = "%(remote)s/%(base)s" % {"remote": name, "base": base}',
        'ref = "{}/{}".format("origin", base)',
        'ref = "%s/%s" % ("origin", base)',
    ],
)
def test_the_scan_finds_each_way_a_script_builds_one(source: str) -> None:
    assert short_ref_builds(source) == [1]


@pytest.mark.parametrize(
    "source",
    [
        'for name in ("upstream", "origin"):\n    ref = f"{name}/{branch}"\n',
        'REMOTES = ("upstream", "origin")\nfor name in REMOTES:\n    ref = f"{name}/{branch}"\n',
    ],
    ids=["a-tuple", "a-name-for-a-tuple"],
)
def test_the_scan_finds_a_loop_over_the_remotes(source: str) -> None:
    assert short_ref_builds(source) == [source.count("\n")]


@pytest.mark.parametrize(
    "source",
    [
        'ref = "refs/remotes/origin/" + base',
        'ref = "refs/remotes/origin/{}".format(base)',
        'ref = f"refs/remotes/{remote}/{branch}"',
        'print("STALE: origin/{} gained a commit".format(base))',
        'print("origin/{}:     {}".format(base, sha))',
        'name = base[len("origin/") :] if base.startswith("origin/") else base',
        'prefixes = ("refs/remotes/origin/", "origin/")',
        'note = "push_guard: squash onto origin/" + base',
        'ref = "origin/" + base  # short-origin-ok: the probe asks what this name resolves to',
        'path = f"{root}/{name}"',
        'url = f"{remote_url}/pulls"',
        'url = f"{upstream_url}/pulls"',
        'path = "{}/{}".format(root, name)',
        'for name in ("a", "b"):\n    path = f"{name}/{leaf}"',
        'span = f"{base}..HEAD"',
        'span = "refs/remotes/origin/main..HEAD"',
        'span = f"HEAD..refs/remotes/{remote}/{base}"',
        'log(f"rebased onto origin/{base}")',
        'fail("git fetch origin {} failed, so origin/{} may be stale".format(base, base))',
        'path = "%(root)s/%(name)s" % {"root": root, "name": name}',
    ],
)
def test_the_scan_leaves_messages_full_refs_and_marked_lines_alone(source: str) -> None:
    assert short_ref_builds(source) == []


@pytest.mark.parametrize(
    ("line", "short"),
    [
        ('BASE="$(git merge-base HEAD origin/main)" && X="$BASE" true', True),
        ("git diff --quiet origin/main -- website/src", True),
        ('git rev-parse "upstream/$BASE"', True),
        ('git diff "origin/${{ github.base_ref }}...HEAD"', True),
        ('git merge-base HEAD "$remote/$base"', True),
        ('git merge-base HEAD "${REMOTE}/main"', True),
        ('git rev-list --count "HEAD..origin/$BASE"', True),
        ('git log "HEAD...$remote/main"', True),
        ('git diff origin/"$BASE"', True),
        ('git diff "${REMOTE:-origin}/$BASE"', True),
        ('git diff "${REMOTE:=origin}/$BASE"', True),
        ('git diff "$UPSTREAM/main"', True),
        ("git diff \"${{ format('origin/{0}', github.base_ref) }}\"", True),
        ('ref = f"origin/{base}"', True),
        ('BASE="$(git merge-base HEAD refs/remotes/origin/main)" && X="$BASE" true', False),
        ('git merge-base HEAD "refs/remotes/$remote/$base"', False),
        ('git rev-list --count "HEAD..refs/remotes/origin/$BASE"', False),
        ('name="${REF#origin/}"', False),
        ('case "$REF" in origin/*) ;; esac', False),
        ("python3 scripts/check_brand_name.py --test", False),
        ("# probe `merge-base --is-ancestor HEAD^1 origin/main` first", False),
        ("git diff origin/main  # short-origin-ok: shows the namesake itself", False),
    ],
)
def test_the_command_line_scan_tells_a_short_base_from_a_full_one(line: str, short: bool) -> None:
    assert bool(command_short_ref_lines(line)) is short


@pytest.mark.parametrize(
    ("line", "short"),
    [
        ("const BASE_REF = process.env.BASE_REF || 'origin/main'", True),
        ("git(['show', `origin/${base}:${path}`])", True),
        ("const ref = 'upstream/' + base", True),
        ("git(['rev-parse', `${remote}/${base}`])", True),
        ("const ref = remote + '/' + base", True),
        ("const ref = upstream + '/' + base", True),
        ("git(['rev-list', `HEAD..origin/${base}`])", True),
        ("git(['rev-list', `HEAD..${remote}/${base}`])", True),
        ("execSync(`git diff origin/${base}`)", True),
        ("execSync('git diff origin/' + base)", True),
        ("execSync(`cd repo && git diff origin/${base}`)", True),
        ("const BASE_REF = process.env.BASE_REF || 'refs/remotes/origin/main'", False),
        ("git(['rev-parse', `refs/remotes/${remote}/${base}`])", False),
        ("git(['rev-list', `HEAD..refs/remotes/origin/${base}`])", False),
        ("execSync(`git diff refs/remotes/origin/${base}`)", False),
        ("console.log(`cannot read the catalogs at origin/${base}`)", False),
        ("page.locator('text=Before (origin/main)')", False),
        (" * Run it against a build of origin/main.", False),
        ("const ref = 'origin/main' // short-origin-ok: the namesake under test", False),
    ],
)
def test_the_javascript_scan_tells_a_short_base_from_a_full_one(line: str, short: bool) -> None:
    script = "import { execFileSync } from 'node:child_process'\nexecFileSync('git', [])\n"
    assert bool(js_short_ref_lines(script + line)) is short


def test_the_javascript_scan_reads_only_a_file_that_runs_git() -> None:
    assert js_short_ref_lines("const card = { base: 'origin/HEAD' }\n") == []
    assert (
        js_short_ref_lines("// run `git diff` first\nconst card = { base: 'origin/HEAD' }\n") == []
    )
    assert js_short_ref_lines("execSync(`git diff origin/${base}`)\n") == [1]


def test_no_profile_command_names_the_base_by_its_short_name() -> None:
    """A profile command has no exemption: each one runs as a gate on every PR."""
    profiles = sorted((PREPARE_PR / "profiles").glob("*.json"))
    assert profiles, "no bundled profile found"

    offenders = []
    for path in profiles:
        data = json.loads(path.read_text(encoding="utf-8"))
        commands = [*data.get("setup", []), *data.get("gates", [])]
        assert commands, "{} lists no setup or gate commands".format(path.name)
        offenders += [
            "{}: {}".format(path.name, command)
            for command in commands
            if names_a_short_ref(command)
        ]

    assert not offenders, (
        "these profile commands read the base as a short <remote>/<name>, which a local "
        "ref of that name shadows; spell refs/remotes/<remote>/<name>: " + "; ".join(offenders)
    )


@pytest.fixture
def hermetic_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scripts run git with the ambient environment, so the settings go there."""
    for name in _GIT_LOCATION_VARS:
        monkeypatch.delenv(name, raising=False)
    settings = {
        "GIT_TEMPLATE_DIR": "",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    # Pointing GIT_CONFIG_GLOBAL away drops the suite's global file, so the
    # maintenance entries go on the environment too.
    settings.update(git_maintenance_off_entries({**os.environ, **settings}))
    for key, value in settings.items():
        monkeypatch.setenv(key, value)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )


def test_check_skill_split_reads_origins_main_past_a_namesake(
    hermetic_git, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """origin's main holds a rule line the split dropped. A local branch named
    ``origin/main`` holds the split itself, so a base read by the short name has
    nothing to lose and the check passes."""
    repo = tmp_path / "clone"
    skill = repo / "src" / "kiro_crew" / "builtin_skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    skill.write_text("# Demo\n\nkeep me\nlose me\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    skill.write_text("# Demo\n\nkeep me\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "split")
    _git(repo, "branch", "origin/main", "HEAD")
    split = load_skill_script(
        "remote_base_refs_check_skill_split", REPO / "scripts" / "check_skill_split.py"
    )
    monkeypatch.chdir(repo)

    assert split.main([]) == 1
    assert "MISSING demo: lose me" in capsys.readouterr().out
