"""Fleet probe: a process's argv stays a list from the ``/proc`` read to every decision.

``/proc/<pid>/cmdline`` separates arguments with NUL, which is the only form that says
where each argument ends. The probe joins that argv with spaces once, because the
banned-operation rules are patterns over the command line as text. Splitting the joined
text back into words cannot recover the arguments: a program path or an argument that
holds a space reads as two words, and the program path is what decides who owns a
process whose cwd cannot be read.

So these guards hold the probe to two rules, read from its syntax tree:

* every whitespace join and every whitespace split in the probe is listed here with
  the reason it does not re-read an argv as words, so a new one fails until it is
  reviewed;
* the text a whitespace join produces is only matched by a pattern or tested for
  being empty, never handed to a function or split.

A separator computed at run time (``sep.join``) is outside what a syntax tree can
judge, and is not covered.
"""

from __future__ import annotations

import ast
import collections

from pipeline_conductor_fleet_probe_helpers import SCRIPT

#: The probe and the two owner modules it loads by path.
PROBE_FILES = ("fleet_probe.py", "fleet_probe_processes.py", "fleet_probe_sessions.py")

#: Every whitespace join in the probe: (file, enclosing function, name it is bound to).
LISTED_JOINS = collections.Counter(
    {
        # The banned-operation rules are patterns over the command line as text: an
        # operator's rule reads it whole, a built-in rule with argv[0] cut to its file
        # name.
        ("fleet_probe.py", "_host_lines", "cmd"): 1,
        ("fleet_probe.py", "_host_lines", "builtin_cmd"): 1,
        # A transcript row's text parts, which are prose and never an argv.
        ("fleet_probe_sessions.py", "_text_of", ""): 1,
    }
)

#: Every whitespace split in the probe: (file, enclosing function, call). None of them
#: reads an argv. Each splits a kernel record whose fields never hold a space, or ONE
#: argv element's value the way the program that receives it splits that value.
LISTED_SPLITS = collections.Counter(
    {
        # /proc/<pid>/stat after the parenthesised comm: numeric fields.
        ("fleet_probe.py", "_proc_starttime_ticks", "split"): 1,
        # /proc/uptime: two numbers.
        ("fleet_probe.py", "_proc_age_secs", "split"): 1,
        # One /proc/meminfo line: a key, a number and a unit.
        ("fleet_probe.py", "_host_lines", "split"): 1,
        # An ``-o addopts=...`` value, split the way pytest splits its ini addopts.
        ("fleet_probe_processes.py", "_addopts_override", "shlex.split"): 1,
    }
)

#: Methods that read a joined command line as text without splitting it.
_TEXT_READS = frozenset({"search", "match", "fullmatch", "finditer", "findall"})

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_whitespace(node: ast.expr | None) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value != ""
        and node.value.isspace()
    )


def _parents(tree: ast.Module) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _enclosing(node: ast.AST, parents: dict[ast.AST, ast.AST], kinds: tuple) -> ast.AST | None:
    current = parents.get(node)
    while current is not None and not isinstance(current, kinds):
        current = parents.get(current)
    return current


def _function_name(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    function = _enclosing(node, parents, _FUNCTIONS)
    return function.name if isinstance(function, _FUNCTIONS) else "<module>"


def _split_kind(call: ast.Call) -> str | None:
    """The kind of whitespace split *call* is, or None when it splits on something else."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None
    owner = func.value.id if isinstance(func.value, ast.Name) else None
    if owner in ("shlex", "re") and func.attr == "split":
        return f"{owner}.split"
    if func.attr in ("split", "rsplit"):
        keywords = {keyword.arg: keyword.value for keyword in call.keywords}
        separator = call.args[0] if call.args else keywords.get("sep")
        if separator is None or (isinstance(separator, ast.Constant) and separator.value is None):
            return func.attr
        if isinstance(separator, ast.Constant) and isinstance(separator.value, str):
            return func.attr if _is_whitespace(separator) else None
        # A computed separator, or a compiled pattern's split of a text: either can
        # split on whitespace, so it has to be listed too.
        return func.attr
    if func.attr in ("partition", "rpartition") and call.args and _is_whitespace(call.args[0]):
        return func.attr
    return None


def _census(source: str, name: str):
    """The whitespace joins, the whitespace splits, and every read of joined text
    that is neither a pattern match nor an emptiness test, in one module's source."""
    tree = ast.parse(source)
    parents = _parents(tree)
    joins: collections.Counter = collections.Counter()
    splits: collections.Counter = collections.Counter()
    joined: dict[str, set[str]] = collections.defaultdict(set)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        kind = _split_kind(node)
        if kind is not None:
            splits[(name, _function_name(node, parents), kind)] += 1
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "join" and _is_whitespace(func.value):
            statement = _enclosing(node, parents, (ast.stmt,))
            bound = ""
            if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
                target = statement.targets[0]
                bound = target.id if isinstance(target, ast.Name) else ""
            function = _function_name(node, parents)
            joins[(name, function, bound)] += 1
            if bound:
                joined[function].add(bound)
    misreads = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
            continue
        if node.id not in joined.get(_function_name(node, parents), set()):
            continue
        parent = parents[node]
        if isinstance(parent, ast.If) and parent.test is node:
            continue
        if (
            isinstance(parent, ast.Call)
            and node in parent.args
            and isinstance(parent.func, ast.Attribute)
            and parent.func.attr in _TEXT_READS
        ):
            continue
        misreads.append(f"{name}:{node.lineno}: {ast.unparse(parent)}")
    return joins, splits, misreads


def _probe_census():
    joins: collections.Counter = collections.Counter()
    splits: collections.Counter = collections.Counter()
    misreads: list[str] = []
    for name in PROBE_FILES:
        found = _census((SCRIPT.parent / name).read_text(encoding="utf-8"), name)
        joins += found[0]
        splits += found[1]
        misreads += found[2]
    return joins, splits, misreads


def test_every_whitespace_join_in_the_probe_is_listed():
    joins, _splits, _misreads = _probe_census()
    assert joins == LISTED_JOINS


def test_every_whitespace_split_in_the_probe_is_listed():
    """A split of the joined command line is the defect these guards exist for: cut at
    its first space, ``/work/My Projects/.venv/bin/python`` reads as ``/work/My``."""
    _joins, splits, _misreads = _probe_census()
    assert splits == LISTED_SPLITS


def test_the_joined_command_line_is_only_matched_by_the_rules():
    _joins, _splits, misreads = _probe_census()
    assert misreads == []


def test_the_proc_read_splits_the_command_line_on_nul():
    """The control for the census: the read the joined text comes from is in the tree
    the scan walks, so an empty result above is not a scan that read nothing."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    nul_splits = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "split"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "\0"
    ]
    assert len(nul_splits) == 1


#: The shape the probe had before ownership read argv: the joined text handed to a
#: helper that cut the program path at its first space. The separator is spelled as an
#: escape, which the syntax tree reads as the space it is.
PLANTED = """
def scan(argv, entry, fleet):
    cmd = "\\x20".join(argv)
    if cmd:
        if RULE.search(cmd):
            return owner(entry, fleet, cmd), cmd.split(" ", 1)[0], shlex.split(cmd)
    return None
"""


def test_a_planted_join_then_split_is_reported_by_every_guard():
    joins, splits, misreads = _census(PLANTED, "planted.py")
    assert joins == collections.Counter({("planted.py", "scan", "cmd"): 1})
    assert splits == collections.Counter(
        {("planted.py", "scan", "split"): 1, ("planted.py", "scan", "shlex.split"): 1}
    )
    reads = sorted(read.split(": ", 1)[1] for read in misreads)
    assert reads == ["cmd.split", "owner(entry, fleet, cmd)", "shlex.split(cmd)"]
