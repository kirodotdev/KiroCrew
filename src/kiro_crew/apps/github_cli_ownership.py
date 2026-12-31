"""The check that holds an app's pull request writes to the app's own pull requests.

Three ``gh`` catalog commands write a pull request with the person's login: open one
(``POST repos/{owner}/{repo}/pulls``), mark a draft ready
(``GRAPHQL mutation markPullRequestReadyForReview``) and re-request review
(``POST repos/{owner}/{repo}/pulls/{number}/requested_reviewers``). The person's login
reaches every repository it can write, so an approved command alone would let an app
write any pull request there. The owner's ruling is that these run only on the app's own
pull requests, and that the gateway decides that, never the app's word. An app that owns
branches also edits only its own pull requests
(``PATCH repos/{owner}/{repo}/pulls/{number}``):

* The app declares the branch prefix it owns as one ``permissions.githubCli`` entry,
  ``branches <prefix>*`` (``github_cli_commands.branch_prefix_of``). It is a grant entry
  like a command: shown at install, approved by the owner, held when an update adds or
  changes it. With no approved prefix the three commands refuse.
* Open: the request body is the JSON object ``gh`` sends. Its ``head`` must be a branch
  of the same repository under the prefix (no ``owner:`` form, no ``head_repo``), its
  ``base`` a branch that is not, and it carries no key GitHub's create call does not
  document for this use. Draft is allowed.
* Mark ready and re-request review: the gateway first reads the pull request itself, with
  its own fixed read, and refuses unless the head branch is under the prefix and the head
  repository is the pull request's own repository (and, for the REST call, the one the
  endpoint names). A number or node id the app passes is only what is read; the app's own
  claim about it is never trusted. A head branch and head repository do not change once
  the pull request exists, so the read and the write see the same answer.
* Edit: with an approved prefix, the gateway reads the pull request first and refuses
  exactly as for re-request review. With none, the app owns no pull request, so the
  edit is not this check's to hold and runs as approved.

A branch is under the prefix when it starts with the prefix exactly (case counts, as it
does in git), names something after it, and is a plain short branch name: letters,
digits, ``.``, ``_``, ``-`` and ``/`` only, not a full ``refs/`` name, no empty or
``.``-led segment, no ``..``, no ``.lock`` segment end, and no trailing ``/`` or ``.``. A
base must be such a name too, outside the prefix. A JSON object that repeats a key
refuses, since another parser may keep the value this check did not read.

:func:`ownership_refusal` is pure apart from the *read* callable it is handed, so any
caller that runs ``gh`` for an app (``ctx.github_cli`` today) holds a call to the same
rule. Nothing here names an app or holds state.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from kiro_crew.apps.github_cli_commands import GhMatch, branch_prefix_of

#: ``refused`` when one of :data:`OWNED_PULL_COMMANDS` is called with no approved prefix.
BRANCH_PREFIX_MISSING = "branch_prefix_missing"
#: ``refused`` when the pull request, or the one a create would open, is not the app's.
BRANCH_NOT_OWNED = "branch_not_owned"
#: ``refused`` when the gateway's own read of the pull request failed or was unreadable.
OWNERSHIP_UNVERIFIED = "ownership_unverified"

OPEN_PULL = "POST repos/{owner}/{repo}/pulls"
MARK_READY = "GRAPHQL mutation markPullRequestReadyForReview"
REQUEST_REVIEW = "POST repos/{owner}/{repo}/pulls/{number}/requested_reviewers"
#: The catalog commands held to the app's own pull requests.
OWNED_PULL_COMMANDS = frozenset({OPEN_PULL, MARK_READY, REQUEST_REVIEW})
#: Held to the app's own pull requests only when the app has an approved prefix.
EDIT_PULL = "PATCH repos/{owner}/{repo}/pulls/{number}"

#: The body keys GitHub's create-a-pull-request call takes that an app may send.
#: ``head_repo`` (a head in another repository) and ``issue`` (turn an issue into the
#: pull request) are left out on purpose.
_OPEN_KEYS = frozenset({"title", "body", "head", "base", "draft", "maintainer_can_modify"})

#: The separator of a git ref and of a URL path, never a filesystem path's.
_REF_SEP = "/"

#: A plain ref name, at most 255 characters, of the characters :func:`owned_branch` allows.
_REF_CHARS = re.compile(r"[A-Za-z0-9._/-]{1,255}")

#: The gateway's own reads, one per checked write. The ``--jq`` keeps only the three
#: fields the check reads, so nothing else of the pull request passes through here.
_REST_OWNER_JQ = (
    "{head_ref: .head.ref, head_repo: (.head.repo.full_name // null), "
    "base_repo: .base.repo.full_name}"
)
_NODE_OWNER_QUERY = (
    "query($pr:ID!){ node(id:$pr){ ... on PullRequest{ headRefName "
    "headRepository{ nameWithOwner } repository{ nameWithOwner } } } }"
)
_NODE_OWNER_JQ = (
    ".data.node | {head_ref: .headRefName, head_repo: (.headRepository.nameWithOwner "
    "// null), base_repo: .repository.nameWithOwner}"
)

#: What a read answers: the exit code and stdout of the ``gh`` it ran, or ``None`` when
#: it could not run.
Reader = Callable[[list[str]], tuple[int, str] | None]


def approved_branch_prefix(entries: Iterable[str]) -> str:
    """The one branch prefix among *entries* (approved ``githubCli`` entries), else ``""``."""
    prefixes = {p for p in (branch_prefix_of(e) for e in entries) if p}
    return prefixes.pop() if len(prefixes) == 1 else ""


def _plain_branch(ref: object) -> bool:
    """Whether *ref* is a short branch name GitHub reads one way (see the module docstring).

    A full ref name (``refs/heads/x``) is not one: GitHub may resolve it to a branch whose
    short name the prefix check never saw.
    """
    if not isinstance(ref, str) or not _REF_CHARS.fullmatch(ref) or ref.startswith("refs/"):
        return False
    if ".." in ref or ref.endswith(("/", ".")):
        return False
    return all(
        seg and not seg.startswith(".") and not seg.endswith(".lock") for seg in ref.split(_REF_SEP)
    )


def owned_branch(ref: object, prefix: str) -> bool:
    """Whether *ref* is a plain branch name under *prefix* (see the module docstring)."""
    return (
        isinstance(ref, str)
        and bool(prefix)
        and _plain_branch(ref)
        and ref.startswith(prefix)
        and len(ref) > len(prefix)
    )


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object's pairs as a dict; a repeated key is refused, never resolved here.

    Python keeps a repeated key's last value and another parser may keep its first, so
    a body that names ``head`` twice could be checked as one branch and sent as another.
    """
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("repeated key")
    return dict(pairs)


def _loads(text: str | None) -> Any:
    return json.loads(text or "", object_pairs_hook=_unique_keys)


def _flag_values(args: Sequence[str], flag: str) -> list[str]:
    return [args[i + 1] for i, token in enumerate(args[:-1]) if token == flag]


def _endpoint_of(args: Sequence[str]) -> list[str]:
    """The endpoint's path segments of an accepted ``gh api`` argv."""
    for i, token in enumerate(args):
        if i == 0 or token.startswith("-") or args[i - 1] in ("--method", "--input"):
            continue
        return token.partition("?")[0].split(_REF_SEP)
    return []


def _same_repo(a: object, b: object) -> bool:
    """GitHub owner and repository names compare without case."""
    return isinstance(a, str) and isinstance(b, str) and bool(a) and a.lower() == b.lower()


def _open_refusal(segments: Sequence[str], input_text: str | None, prefix: str) -> str:
    try:
        body = _loads(input_text)
    except ValueError:
        return BRANCH_NOT_OWNED
    if not isinstance(body, dict) or not set(body) <= _OPEN_KEYS or len(segments) != 4:
        return BRANCH_NOT_OWNED
    head, base = body.get("head"), body.get("base")
    if not owned_branch(head, prefix) or not _plain_branch(base):
        return BRANCH_NOT_OWNED
    if str(base).startswith(prefix):
        return BRANCH_NOT_OWNED
    return ""


def _read_refusal(read: Reader, argv: list[str], repo: str, prefix: str) -> str:
    answer = read(argv)
    if answer is None or answer[0] != 0:
        return OWNERSHIP_UNVERIFIED
    try:
        pull = _loads(answer[1])
    except ValueError:
        return OWNERSHIP_UNVERIFIED
    if not isinstance(pull, dict):
        return OWNERSHIP_UNVERIFIED
    base_repo = pull.get("base_repo")
    if not _same_repo(pull.get("head_repo"), base_repo):
        return BRANCH_NOT_OWNED
    if repo and not _same_repo(base_repo, repo):
        return BRANCH_NOT_OWNED
    if not owned_branch(pull.get("head_ref"), prefix):
        return BRANCH_NOT_OWNED
    return ""


def ownership_refusal(matched: GhMatch, input_text: str | None, prefix: str, read: Reader) -> str:
    """Why the app may not run *matched* on this pull request, ``""`` when it may.

    *matched* is the catalog's accepted argv, *input_text* the stdin it would send,
    *prefix* the app's approved branch prefix (``""`` for none) and *read* runs one of
    the gateway's fixed reads (the argv after ``gh``) with the same login and host. A
    command outside :data:`OWNED_PULL_COMMANDS` is not this check's to refuse, apart from
    :data:`EDIT_PULL` with a *prefix*.
    """
    command_id = matched.command.id
    if command_id not in OWNED_PULL_COMMANDS and not (command_id == EDIT_PULL and prefix):
        return ""
    if not prefix:
        return BRANCH_PREFIX_MISSING
    args = list(matched.args)
    if command_id == OPEN_PULL:
        return _open_refusal(_endpoint_of(args), input_text, prefix)
    if command_id == MARK_READY:
        typed = _flag_values(args, "-F")
        if len(typed) != 1 or not typed[0].startswith("pr="):
            return OWNERSHIP_UNVERIFIED
        argv = [
            "api",
            "graphql",
            "-f",
            "query=" + _NODE_OWNER_QUERY,
            "-F",
            typed[0],
            "--jq",
            _NODE_OWNER_JQ,
        ]
        return _read_refusal(read, argv, "", prefix)
    segments = _endpoint_of(args)
    if len(segments) != (5 if command_id == EDIT_PULL else 6):
        return OWNERSHIP_UNVERIFIED
    owner, repo, number = segments[1], segments[2], segments[4]
    argv = ["api", f"repos/{owner}/{repo}/pulls/{number}", "--jq", _REST_OWNER_JQ]
    return _read_refusal(read, argv, f"{owner}/{repo}", prefix)


__all__ = [
    "BRANCH_NOT_OWNED",
    "BRANCH_PREFIX_MISSING",
    "EDIT_PULL",
    "MARK_READY",
    "OPEN_PULL",
    "OWNED_PULL_COMMANDS",
    "OWNERSHIP_UNVERIFIED",
    "REQUEST_REVIEW",
    "Reader",
    "approved_branch_prefix",
    "owned_branch",
    "ownership_refusal",
]
