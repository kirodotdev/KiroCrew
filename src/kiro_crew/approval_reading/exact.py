"""The exact list of commands that may be said to only look or to change nothing.

A row names a program, its subcommand and every option it may carry. There is no
prefix, no name pattern and no list of bad spellings: a command with no row here
gets its usual line. ``calm`` decides what may stand around a listed command.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from kiro_crew.security.shell_commands import ShellWord

from .steps import _as_written_word, _value


@dataclass(frozen=True)
class _Dry:
    key: str
    #: One whole option that takes no value.
    plain: str
    #: Options whose value is the next word, or follows ``=``.
    valued: tuple[str, ...] = ()
    #: One whole option that makes the run a dry one.
    flag: str = r"--dry-run|-[A-Za-z]*n[A-Za-z]*"


#: An option that reads its words from a file is in no row: that file is not read here.
_DRY = {
    "rsync": _Dry(
        "s.try_copy",
        r"-[avrnzPhqcubtlpogDHAXWxSRium]+"
        r"|--(?:dry-run|delete(?:-(?:after|before|during|delay|excluded))?|archive|verbose"
        r"|recursive|compress|progress|partial|human-readable|stats|itemize-changes|checksum"
        r"|update|quiet|remove-source-files)",
        ("--exclude", "--include"),
    ),
    "kubectl delete": _Dry(
        "s.try_delete",
        r"--dry-run=(?:client|server)|--(?:all|force|now|ignore-not-found|all-namespaces|recursive)"
        r"|-[AR]|--(?:wait|cascade|grace-period)=\w+",
        ("-n", "--namespace", "-l", "--selector", "--context", "--cluster", "--field-selector"),
        r"--dry-run=(?:client|server)",
    ),
    "git rm": _Dry("s.try_delete", r"-[rfqn]+|--(?:dry-run|force|cached|quiet|ignore-unmatch|sparse)"),
    "git add": _Dry("s.try_add", r"-[Aufvn]+|--(?:dry-run|all|update|force|verbose|ignore-errors|sparse)"),
    "git clean": _Dry("s.try_delete", r"-[dfqxXn]+|--(?:dry-run|force|quiet)", ("-e", "--exclude")),
    # Not ``--no-verify``: the line says the project's own checks still run.
    "git push": _Dry(
        "s.try_push",
        r"-[fqvnud]+|--(?:dry-run|force|force-with-lease(?:=.*)?|quiet|verbose|tags|all|delete"
        r"|mirror|prune|porcelain|set-upstream|follow-tags|atomic)",
    ),
    # ``git commit -n`` skips the checks; only the long form is a dry run.
    "git commit": _Dry(
        "s.try_commit",
        r"-[aqvsn]+|--(?:dry-run|all|quiet|verbose|amend|no-verify|signoff|allow-empty)",
        ("-m", "--message"),
        r"--dry-run",
    ),
    **{
        f"aws s3 {verb}": _Dry(
            "s.try_cloud",
            r"--(?:dryrun|recursive|delete|quiet|only-show-errors|no-progress)",
            ("--exclude", "--include", "--profile", "--region", "--acl"),
            r"--dryrun",
        )
        for verb in ("cp", "mv", "rm", "sync")
    },
    **{
        f"aws ec2 {verb}-instances": _Dry(
            "s.try_cloud",
            r"--dry-run",
            ("--instance-ids", "--profile", "--region"),
            r"--dry-run",
        )
        for verb in ("start", "stop", "reboot", "terminate")
    },
}  # fmt: skip

#: Commands whose whole text is these words and then the request for help.
_HELP = frozenset(
    [(p,) for p in ("rm", "rmdir", "unlink", "shred", "truncate", "cp", "mv", "ln", "chmod",
                    "chown", "rsync")]
    + [("git", sub) for sub in ("push", "clean", "add", "rm", "commit")]
    + [("terraform", sub) for sub in ("plan", "apply", "destroy")]
    + [("kubectl", "delete")]
    + [("docker", group, "prune") for group in ("system", "volume", "image", "container")]
)  # fmt: skip

_GH_READS = frozenset(
    {("pr", "view"), ("pr", "list"), ("pr", "status"), ("pr", "diff"), ("pr", "checks"),
     ("issue", "view"), ("issue", "list"), ("run", "view"), ("run", "list")}
)  # fmt: skip
_GH_VALUED = frozenset(
    {"-R", "--repo", "--json", "-q", "--jq", "-t", "--template", "-L", "--limit", "-s", "--state",
     "--job", "--attempt"}
)  # fmt: skip
_GH_FLAGS = frozenset(
    {"-c", "--comments", "--log", "--log-failed", "--patch", "--name-only", "--required",
     "--exit-status", "-w", "--web"}
)  # fmt: skip
_API_VALUED = frozenset({"-q", "--jq", "-t", "--template", "--cache", "-p", "--preview"})
_API_FLAGS = frozenset({"--paginate", "--slurp", "-i", "--include", "--silent", "--verbose"})
_API_SENT = ("-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header")

#: Cloud operations known to only read, each named whole.
_CLOUD_READS = frozenset({("ec2", "describe-instances")})
_CLOUD_VALUED = frozenset({"--profile", "--region", "--output", "--query"})
_CLOUD_MANY = frozenset({"--instance-ids", "--filters"})

#: ``git apply`` options that keep a check a check.
_APPLY = frozenset({"--check", "--stat", "--numstat", "--summary", "--verbose", "-v"})

_KILL_TARGET = re.compile(r'%\d+|(")?\$(?:!|\w+|\{\w+\})(?(1)")')

#: Every sentence a row can give.
SENTENCES = frozenset(
    {rule.key for rule in _DRY.values()}
    | {"s.help_only", "d.check_id", "d.check_named", "d.github_read", "d.cloud_read",
       "d.git_apply_check"}
)  # fmt: skip


def _dry(rule: _Dry, args: Sequence[str]) -> bool:
    dry = False
    index = 0
    while index < len(args):
        value = args[index]
        if value == "--":
            break
        if value.startswith("-") and value != "-":
            name, eq, _ = value.partition("=")
            if name in rule.valued:
                index += 0 if eq else 1
            elif not re.fullmatch(rule.plain, value):
                return False
            elif re.fullmatch(rule.flag, value):
                dry = True
        index += 1
    return dry


def _operands(
    args: Sequence[str],
    valued: frozenset[str],
    flags: frozenset[str],
    many: frozenset[str] = frozenset(),
) -> list[str] | None:
    """The words that are no option, or None when an option is not in the row."""
    found: list[str] = []
    index = 0
    while index < len(args):
        value = args[index]
        name, eq, _ = value.partition("=")
        index += 1
        if name in many:
            while index < len(args) and not args[index].startswith("-"):
                index += 1
        elif name in valued:
            index += 0 if eq else 1
        elif value in flags:
            continue
        elif value.startswith("-"):
            return None
        else:
            found.append(value)
    return found


def _api(args: Sequence[str]) -> bool:
    method = ""
    fields: list[tuple[str, str]] = []
    operands: list[str] = []
    index = 0
    while index < len(args):
        value = args[index]
        name, eq, given = value.partition("=")
        if value in _API_SENT or value in _API_VALUED:
            name, given = value, "".join(args[index + 1 : index + 2])
            index += 1
        elif not eq and re.match(r"-[XfFHqt].", value):
            name, given = value[:2], value[2:]
        if name in ("-X", "--method"):
            method = given.upper()
        elif name in ("-f", "--raw-field", "-F", "--field"):
            fields.append((name, given))
        elif name in ("-H", "--header"):
            # Another header can turn a read into a write on the far side.
            if not given.lower().startswith("accept:"):
                return False
        elif not value.startswith("-"):
            operands.append(value)
        elif name not in _API_VALUED and value not in _API_FLAGS:
            return False
        index += 1
    # "@" makes a typed field the content of a file, which is not read here.
    typed = [f.partition("=")[2] for n, f in fields if n in ("-F", "--field")]
    if len(operands) != 1 or any(v.startswith("@") for v in typed):
        return False
    if operands[0] == "graphql":
        queries = [f.partition("=")[2].lstrip() for _, f in fields if f.startswith("query=")]
        return (
            method in ("", "GET", "POST")
            and len(queries) == 1
            and queries[0].startswith(("{", "query"))
            and not re.search(r"mutation|subscription", queries[0], re.I)
        )
    return method == "GET" or (not method and not fields)


def _gh(args: Sequence[str]) -> bool:
    if args[:1] == ["api"]:
        return _api(args[1:])
    words = _operands(args, _GH_VALUED, _GH_FLAGS)
    return words is not None and tuple(words[:2]) in _GH_READS


def _kill(words: Sequence[ShellWord]) -> str:
    """The line for ``kill`` with signal 0, which only asks whether programs run."""
    raws = [w.raw for w in words]
    if raws[:1] == ["-0"]:
        targets = words[1:]
    elif raws[:1] in (["-s"], ["-n"]) and raws[1:2] == ["0"]:
        targets = words[2:]
    else:
        return ""
    ids = []
    for word in targets:
        value = _value(word)
        if value is not None and value.isdigit():
            ids.append(value)
        elif not _KILL_TARGET.fullmatch(word.raw):
            return ""
    if not targets:
        return ""
    return "d.check_id" if len(ids) == len(targets) else "d.check_named"


def listed(words: Sequence[ShellWord]) -> str:
    """The calm sentence the row for *words* gives, or "" when there is no row."""
    if not words:
        return ""
    base, rest = words[0].raw, list(words[1:])
    if base == "kill":
        return _kill(rest)
    args: list[str] = []
    for word in rest:
        value = _value(word)
        # ``{owner}`` is gh's own placeholder; a brace the shell expands has a comma or "..".
        held = base == "gh" and "{" in word.raw and not re.search(r"[*?\[$`,]|\.\.", word.raw)
        if value is None and held:
            value = word.raw
        if value is None or not (held or _as_written_word(word)) or "file://" in value:
            return ""
        if "fileb://" in value or "$(" in value or "`" in value:
            return ""
        args.append(value)
    if args[-1:] in (["--help"], ["-help"]) and (base, *args[:-1]) in _HELP:
        return "s.help_only" if args[-1] == "--help" or base == "terraform" else ""
    if base == "gh":
        if args[:1] in (["-R"], ["--repo"]):
            args = args[2:]
        return "d.github_read" if _gh(args) else ""
    if base == "git" and args[:1] == ["-C"]:
        args = args[2:]
    if base == "git" and args[:1] == ["apply"]:
        options = [a for a in args[1:] if a.startswith("-")]
        checks = {"--check", "--stat"} & set(options) and set(options) <= _APPLY
        return "d.git_apply_check" if checks else ""
    if base == "aws":
        found = _operands(args, _CLOUD_VALUED, frozenset({"--no-cli-pager"}), _CLOUD_MANY)
        if found is not None and tuple(found) in _CLOUD_READS:
            return "d.cloud_read"
    for count in (3, 2, 1):
        rule = _DRY.get(" ".join([base, *args[: count - 1]]))
        if rule:
            return rule.key if _dry(rule, args[count - 1 :]) else ""
    return ""
