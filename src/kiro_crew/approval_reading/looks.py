"""Commands that only look: a dry run or a request for help.

A line may say "nothing changes" only when the tool's own rules prove it. Every
option must be one the table knows, so none can be another option's value or undo
the dry run. A tool or an option that is not listed stays as it was.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence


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
}  # fmt: skip
#: How many subcommand words may stand before ``--help``.
_HELP = {
    **dict.fromkeys(("rm", "rmdir", "unlink", "shred", "truncate", "cp", "mv", "ln", "chmod",
                     "chown", "rsync"), 0),
    **dict.fromkeys(("git", "kubectl", "terraform", "docker"), 1),
}  # fmt: skip
_DOCKER_GROUPS = ("system", "volume", "image", "container")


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


def _help(base: str, values: Sequence[str]) -> bool:
    depth = _HELP.get(base)
    if depth is None:
        return False
    if base == "docker" and values[:1] and values[0] in _DOCKER_GROUPS:
        depth = 2
    wanted = ("--help", "-help") if base == "terraform" else ("--help",)
    for value in values[: depth + 1]:
        if value in wanted:
            return True
        if value.startswith("-"):
            break
    return False


def looks_only(base: str, values: Sequence[str]) -> str:
    """The line for a command that only looks, or "" when that is not proven."""
    # A word decided at run time may be any option, one that undoes the dry run too.
    if any("$" in v or "`" in v for v in values):
        return ""
    if _help(base, values):
        return "s.help_only"
    if base == "aws" and values[:1] == ["ec2"]:
        unsure = any(
            # A shortened spelling of the option that undoes it, or words read from a file.
            (v.startswith("--no-d") and "--no-dry-run".startswith(v))
            or v.startswith("--cli-input")
            or "file://" in v
            or "fileb://" in v
            for v in values
        )
        return "s.try_cloud" if "--dry-run" in values and not unsure else ""
    args = list(values)
    if base == "git" and args[:1] == ["-C"]:
        args = args[2:]
    for words in (3, 2, 1):
        rule = _DRY.get(" ".join([base, *args[: words - 1]]))
        if rule:
            return rule.key if _dry(rule, args[words - 1 :]) else ""
    return ""
