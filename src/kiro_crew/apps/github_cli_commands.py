"""The frozen catalog of ``gh`` commands the gateway may run for an app (``ctx.github_cli``).

The owner's ruling D5 (option A) lets the gateway run ``gh`` for an app only for the
commands the former built-in copies already ran. This module is that list, frozen from
the wheel copies' own argv builders and from the calls a copy's poster session ran
through its shell (the stale pending review it deletes and the pending review it
creates), and the matcher that holds a call to it. Nothing here names an app: a command is a shape (``GET repos/{owner}/{repo}/pulls/{number}``),
and an app declares the shapes it runs in ``permissions.githubCli``. A shape the
catalog does not hold cannot be declared, so a new one is a change here, reviewed like
any other widening. Two kinds of command do not come from the copies. Three writes on an
app's own pull requests (open one, mark it ready, re-request review) run only after the
check in :mod:`kiro_crew.apps.github_cli_ownership` against the branch prefix the app
declares. One read, ``GET repos/{owner}/{repo}/branches/{name}``, gives a branch's head
commit through its one required ``--jq`` filter, ``{name: .name, sha: .commit.sha}``.

A command fixes, for one ``gh`` invocation:

* the subcommand words (``api``, or ``search prs``);
* for ``gh api``, the HTTP method (``--method``, absent for a read) and the endpoint,
  matched whole against the shape's pattern: every placeholder is one path segment of
  GitHub's own characters (a login, a repository, a number), never ``.`` or ``..`` once
  the path is fully decoded and split, and never a ``{`` that ``gh`` would fill from the working directory's repository, and the
  query string is the literal the copy built, with only its own variable parts open
  (and the one ``labels=`` filter below). The endpoint never holds ``gh``'s other
  placeholder spelling, ``:owner``, ``:repo`` or ``:branch`` as a whole word, which
  ``gh`` fills the same way; a name with a colon (``kind:bug``) still matches, and that
  word itself passes encoded (``%3Abranch``);
* every flag the copy passes, each at most once unless the copy repeats it, and the
  exact values each may carry. A ``--jq`` filter is one of the copy's own literals,
  never free text (``gh``'s jq can read the environment), ``--input`` is only ``-``
  (stdin, never a file), a GraphQL document is one of the copy's own, and a ``-F``
  value never starts with ``@`` (``gh`` reads a file into such a value).

``--hostname`` is accepted where the copy passed it, matched and returned lowercased;
the host it names is checked by the caller against the operator's list (``github_cli_sdk``), not here. Any other token,
a flag spelled ``--flag=value``, a second endpoint or a ``--`` matches nothing.

One query part does not come from the copies: the issue list
(``GET repos/{owner}/{repo}/issues``) may end in a ``labels=`` filter, label names
percent-encoded and joined by commas, which only narrows the list the read returns.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple
from urllib.parse import unquote

#: The manifest key under ``permissions``, and the grant family that stores it.
GRANT_FAMILY = "githubCli"
GITHUB_CLI_GRANT_FAMILIES = (GRANT_FAMILY,)

#: Most arguments one call may pass after ``gh``.
MAX_ARGS = 64
#: Longest single argument, in characters (a GraphQL document is the longest).
MAX_ARG_CHARS = 64 * 1024

#: One path segment placeholder each, in GitHub's own characters.
_OWNER = r"[A-Za-z0-9._-]{1,39}"
_REPO = r"[A-Za-z0-9._-]{1,100}"
_LOGIN = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}"
_NUMBER = r"[1-9][0-9]{0,9}"
_ID = r"[1-9][0-9]{0,19}"
#: A percent-encoded name (a label, a ref), one path segment.
_ENCODED = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2}){1,600}"

_PLACEHOLDERS = {
    "{owner}": _OWNER,
    "{repo}": _REPO,
    "{login}": _LOGIN,
    "{number}": _NUMBER,
    "{id}": _ID,
    "{name}": _ENCODED,
    "{sha}": r"[0-9a-fA-F]{7,64}",
}


def _endpoint(shape: str, *, query: str = "") -> re.Pattern[str]:
    """The whole-match pattern of an endpoint *shape* and its literal query regex."""
    out = ""
    rest = shape
    while rest:
        brace = rest.find("{")
        if brace < 0:
            out += re.escape(rest)
            break
        out += re.escape(rest[:brace])
        close = rest.index("}", brace) + 1
        out += f"(?:{_PLACEHOLDERS[rest[brace:close]]})"
        rest = rest[close:]
    if query:
        out += r"\?" + query
    return re.compile(out)


@dataclass(frozen=True)
class GhCommand:
    """One frozen ``gh`` command shape.

    ``flags`` maps each flag token the copy passes to the values it may carry: a
    collection of exact strings, a pattern the value must match whole, or ``None`` for a
    flag that takes no value. ``required`` flags must appear; ``repeatable`` ones may
    appear more than once.
    """

    id: str
    words: tuple[str, ...]
    endpoint: re.Pattern[str] | None = None
    method: str = ""
    flags: Mapping[str, Collection[str] | re.Pattern[str] | None] = field(default_factory=dict)
    required: frozenset[str] = frozenset()
    repeatable: frozenset[str] = frozenset()
    writes: bool = False

    @property
    def reads_stdin(self) -> bool:
        return "--input" in self.flags


def _value_ok(rule: Collection[str] | re.Pattern[str], value: str) -> bool:
    if isinstance(rule, re.Pattern):
        return rule.fullmatch(value) is not None
    return value in rule


#: The colon spelling of the placeholders ``gh api`` fills from the working directory's
#: repository (cli/cli ``placeholderRE``), anywhere in the endpoint. ASCII ``\b``, as in Go.
_GH_COLON_PLACEHOLDER = re.compile(r":(?:owner|repo|branch)\b", re.ASCII)
#: One segment of an API endpoint's decoded URL path (a URL, never a filesystem path).
_URL_PATH_SEGMENT = re.compile(r"[^/]+")
#: Most percent-decoding passes an endpoint's path gets; one still changing after them
#: is refused, so no depth of encoding hides a segment.
_MAX_DECODE_PASSES = 4


def _fully_decoded(path: str) -> str | None:
    """*path* percent-decoded until it stops changing, or ``None`` past the bound."""
    for _ in range(_MAX_DECODE_PASSES):
        decoded = unquote(path)
        if decoded == path:
            return path
        path = decoded
    return None


def _segments_ok(endpoint: str) -> bool:
    """No segment of *endpoint*'s URL path, split after it is fully decoded, is ``.`` or ``..``.

    Splitting after decoding is what catches ``..%2F..`` and ``%252e%252e`` in a
    ``{name}`` placeholder. An encoded slash inside a real name (a label ``area%2Fui``)
    only splits into ordinary segments, so the copies' own label paths still match.
    """
    path = _fully_decoded(endpoint.partition("?")[0])
    if path is None:
        return False
    return all(seg not in (".", "..") for seg in _URL_PATH_SEGMENT.findall(path))


class GhMatch(NamedTuple):
    """What :func:`match` found for an argv.

    ``hostname`` is the lowercased ``--hostname`` (``""`` without one), and ``args`` the
    argv the check accepted, which is the one gh runs: the ``--hostname`` lowercased, every
    other token (the endpoint included) exactly as it was matched, in the caller's order.
    """

    command: GhCommand
    hostname: str
    args: tuple[str, ...]


def _match_one(command: GhCommand, args: Sequence[str]) -> GhMatch | None:
    """The :class:`GhMatch` of *args* against *command*, or ``None``."""
    words = command.words
    if tuple(args[: len(words)]) != words:
        return None
    seen: dict[str, int] = {}
    endpoint = ""
    hostname = ""
    canonical: list[str] = list(words)
    rest = list(args[len(words) :])
    i = 0
    while i < len(rest):
        token = rest[i]
        if token in command.flags:
            seen[token] = seen.get(token, 0) + 1
            if seen[token] > 1 and token not in command.repeatable:
                return None
            rule = command.flags[token]
            if rule is None:
                canonical.append(token)
                i += 1
                continue
            if i + 1 >= len(rest):
                return None
            value = rest[i + 1]
            if token == "--hostname":
                # A host name is case-insensitive; it is matched and run lowercased.
                # ASCII only: ``str.lower`` folds some non-ASCII letters (U+212A KELVIN SIGN)
                # into ASCII, so the name checked would not be the name gh is handed.
                if not value.isascii():
                    return None
                value = value.lower()
                hostname = value
            if not _value_ok(rule, value):
                return None
            canonical += [token, value]
            i += 2
            continue
        if token.startswith("-") or endpoint or command.endpoint is None:
            return None
        endpoint = token
        canonical.append(token)
        i += 1
    if command.endpoint is not None:
        if not endpoint or command.endpoint.fullmatch(endpoint) is None:
            return None
        if not _segments_ok(endpoint) or _GH_COLON_PLACEHOLDER.search(endpoint):
            return None
    if command.method and seen.get("--method") != 1:
        return None
    if any(not seen.get(flag) for flag in command.required):
        return None
    return GhMatch(command, hostname, tuple(canonical))


def match(args: Sequence[str], allowed: Iterable[str]) -> GhMatch | None:
    """The :class:`GhMatch` of the first command of *allowed* (ids) that *args* matches.

    *args* is the argv after ``gh``. ``None`` when it matches none of them. A caller runs
    the match's ``args``, never *args* itself.
    """
    for command_id in allowed:
        command = COMMANDS.get(command_id)
        if command is None:
            continue
        found = _match_one(command, args)
        if found is not None:
            return found
    return None


#: The one ``permissions.githubCli`` entry that is not a command: ``branches <prefix>*``,
#: the branch prefix the app owns, which the pull request writes are held to
#: (``github_cli_ownership``). One to four lowercase segments of letters, digits, ``_``
#: and ``-``, each ending in ``/``, so the prefix holds no ``.`` and no case to fold.
#: A first segment naming a git ref folder (``refs/``, ``heads/``, ``tags/``) is refused,
#: so a prefix can never stand for a full ref name.
_BRANCH_PREFIX_ENTRY = re.compile(
    r"branches ((?!(?:refs|heads|tags)/)(?:[a-z0-9][a-z0-9_-]{0,62}/){1,4})\*"
)


def branch_prefix_of(entry: object) -> str:
    """The prefix a ``branches <prefix>*`` entry names, ``""`` for any other value."""
    found = _BRANCH_PREFIX_ENTRY.fullmatch(entry) if isinstance(entry, str) else None
    return found.group(1) if found else ""


def declared_commands(value: Any) -> list[str]:
    """The entries a raw ``permissions.githubCli`` value declares.

    The catalog ids, each once, in catalog order, then the branch prefix entry when the
    value names exactly one; two or more name none. Anything but a list declares nothing,
    and an unknown entry is dropped, so a malformed value grants less, never more.
    """
    if not isinstance(value, list):
        return []
    wanted = {e for e in value if isinstance(e, str)}
    prefixes = sorted(e for e in wanted if branch_prefix_of(e))
    return [c for c in COMMAND_IDS if c in wanted] + (prefixes if len(prefixes) == 1 else [])


def _declared(permissions: Any) -> list[str]:
    """The commands a manifest's ``permissions`` (parsed or a raw dict) declare."""
    if isinstance(permissions, dict):
        return declared_commands(permissions.get(GRANT_FAMILY))
    return declared_commands(getattr(permissions, GRANT_FAMILY, None))


def github_cli_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return {GRANT_FAMILY: _declared(permissions)}


def _approved(app: str, declared: list[str]) -> list[str]:
    """The *declared* commands in *app*'s approved-grants set, read fresh."""
    if not declared:
        return []
    # Deferred: the facade's family imports ``point_grants``, which imports this module.
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    approved = set(staged_app_grants(app, GRANT_FAMILY, lambda: declared))
    return [c for c in declared if c in approved]


def github_cli_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``githubCliGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared commands the owner's approved set holds, which is all
    the gateway runs; ``staged`` the declared ones it does not, which the detail page
    offers for approval.
    """
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = _declared(permissions)
    if not declared:
        return {}
    approved = _approved(name, declared)
    staged = [c for c in declared if c not in approved]
    return {"githubCliGrant": {"approved": approved, "staged": staged}}


# ── The catalog ──────────────────────────────────────────────────────────────

_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
#: A GraphQL cursor or node id, as GitHub returns them (base64-shaped). Never ``@``.
_OPAQUE = r"[A-Za-z0-9+/=_-]{1,200}"
_PAGE_SIZE = r"(?:[1-9][0-9]?|100)"
#: The issue list's ``labels=`` value: label names percent-encoded and joined by
#: commas, so never a raw ``:`` (``gh`` fills ``:owner``), ``{``, ``&``, ``=`` or ``;``.
_LABELS = r"(?:[A-Za-z0-9._~,-]|%[0-9A-F]{2}){1,2000}"
_STDIN = frozenset({"-"})

# The literal ``--jq`` filters and GraphQL documents of the former built-in copies,
# copied verbatim from their argv builders.
_ISSUE_LIST_JQ = (
    ".[] | select(.pull_request == null) | {number: .number, title: .title, url: "
    ".html_url, labels: [.labels[].name], comments: .comments, reactions: "
    '(.reactions.total_count // 0), thumbs_up: (.reactions["+1"] // 0), '
    "author_association: (.author_association // null), updated_at: .updated_at, "
    "created_at: .created_at, state: .state, author: (.user.login // null), assignees: "
    '[.assignees[].login], body: (.body // "")}'
)
_LIST_PROBE_JQ = "{total_count: .total_count, top_updated_at: (.items[0].updated_at // null)}"
_ISSUE_POLL_JQ = (
    ".[] | select(.pull_request == null) | {number: .number, title: .title, url: "
    ".html_url, created_at: .created_at, author: (.user.login // null)}"
)
_REPO_COMMENT_JQ = (
    '.[] | {id: (.id | tostring), number: (.issue_url | split("/") | last | tonumber), '
    'is_pr: (.html_url | test("/pull/")), actor: (.user.login // ""), created_at: '
    '.created_at, updated_at: .updated_at, body: ((.body // "")[:4000])'
)
_EVENTS_NULLABLE_JQ = (
    ".[] | {type: .type, repo: (.repo.name // null), created_at: (.created_at // null)}"
)
_ISSUE_DETAIL_JQ = (
    '{number: .number, title: .title, body: (.body // ""), state: .state, state_reason: '
    ".state_reason, url: .html_url, author: (.user.login // null), author_association: "
    "(.author_association // null), created_at: .created_at, updated_at: .updated_at, "
    "closed_at: .closed_at, closed_by: (.closed_by.login // null), comments: .comments, "
    "locked: .locked, labels: [.labels[] | {name: .name, color: .color, description: "
    '(.description // "")}], assignees: [.assignees[].login], milestone: (if .milestone '
    "then {title: .milestone.title, state: .milestone.state, due_on: .milestone.due_on} "
    "else null end), reactions: (if .reactions then {total: .reactions.total_count, "
    'plus1: .reactions["+1"], minus1: .reactions["-1"], laugh: .reactions.laugh, hooray: '
    ".reactions.hooray, confused: .reactions.confused, heart: .reactions.heart, rocket: "
    ".reactions.rocket, eyes: .reactions.eyes} else null end)}"
)
_REF_SUMMARY_JQ = (
    "{number: .number, title: .title, state: .state, state_reason: .state_reason, url: "
    ".html_url, author: (.user.login // null), author_association: (.author_association "
    "// null), created_at: .created_at, updated_at: .updated_at, closed_at: .closed_at, "
    "comments: .comments, is_pr: (.pull_request != null), draft: (.draft // false), "
    "merged_at: (.pull_request.merged_at // null), labels: [.labels[] | {name: .name, "
    "color: .color}]}"
)
_PR_REVIEW_COMMENT_JQ = (
    '.[] | {kind: "review_comment", id: (.id // null), actor: (.user.login // null), '
    "thread_id: ((.in_reply_to_id // .id // null) | if . == null then null else tostring "
    'end), created_at: .created_at, body: (.body // ""), author_association: '
    "(.author_association // null), path: (.path // null), line: (.line // .original_line"
    " // null), url: (.html_url // null)}"
)
_DEP_ISSUE_JQ = (
    ".[] | {number: .number, title: .title, state: .state, is_pr: (.pull_request != " "null)}"
)
_PR_SEARCH_JQ = (
    ".items[] | {number: .number, title: .title, url: .html_url, state: .state, draft: "
    "(.draft // false), labels: [.labels[].name], author: (.user.login // null), "
    "author_association: (.author_association // null), updated_at: .updated_at, "
    "created_at: .created_at, closed_at: .closed_at, merged_at: (.pull_request.merged_at "
    "// null), assignees: [.assignees[].login], requested_reviewers: [], base: null, "
    'head: null, head_sha: null, body: (.body // "")}'
)
_PR_SUMMARY_JQ_BODY = (
    "{number: .number, additions: .additions, deletions: .deletions, changed_files: "
    "(.changedFiles // 0), mergeable_raw: (.mergeable // null), pr_state: (.state // "
    "null), pr_merged_at: (.mergedAt // null), head_sha: (.commits.nodes[0].commit.oid //"
    " null), rollup: (.commits.nodes[0].commit.statusCheckRollup.state // null), "
    "contexts_truncated: "
    "(.commits.nodes[0].commit.statusCheckRollup.contexts.pageInfo.hasNextPage // false),"
    " contexts: [(.commits.nodes[0].commit.statusCheckRollup.contexts.nodes[]? | {name: "
    '((.name // .context) // ""), source: ((.checkSuite.app.slug // .checkSuite.app.name)'
    ' // "status"), status: (.status // null), conclusion: ((.conclusion // .state) // '
    "null), started_at: ((.startedAt // .createdAt) // null), completed_at: (.completedAt"
    " // null)})]}"
)
_PR_READINESS_JQ_BODY = "{number: .number, merge_state_status: (.mergeStateStatus // null)}"
_PR_SUMMARY_SELECTION = (
    " number additions deletions changedFiles mergeable state mergedAt "
    "commits(last:1){nodes{commit{oid statusCheckRollup{state  "
    "contexts(first:100){pageInfo{hasNextPage} nodes{ __typename   ... on CheckRun{name "
    "conclusion status startedAt completedAt    checkSuite{app{slug name}}}   ... on "
    "StatusContext{context state createdAt} }}}}}}"
)
_PR_READINESS_SELECTION = " number mergeStateStatus"
_PR_LIST_JQ = (
    ".[] | {number: .number, title: .title, url: .html_url, state: .state, draft: (.draft"
    " // false), labels: [.labels[].name], author: (.user.login // null), "
    "author_association: (.author_association // null), updated_at: .updated_at, "
    "created_at: .created_at, closed_at: .closed_at, merged_at: .merged_at, assignees: "
    "[.assignees[].login], requested_reviewers: [.requested_reviewers[].login], base: "
    "(.base.ref // null), head: (.head.ref // null), head_sha: (.head.sha // null), body:"
    ' (.body // "")}'
)
_PR_DETAIL_JQ = (
    '{number: .number, title: .title, body: (.body // ""), state: .state, draft: (.draft '
    "// false), merged: (.merged // false), url: .html_url, author: (.user.login // "
    "null), author_association: (.author_association // null), created_at: .created_at, "
    "updated_at: .updated_at, closed_at: .closed_at, merged_at: .merged_at, merged_by: "
    "(.merged_by.login // null), comments: (.comments // 0), review_comments: "
    "(.review_comments // 0), commits: (.commits // 0), additions: (.additions // 0), "
    "deletions: (.deletions // 0), changed_files: (.changed_files // 0), mergeable: "
    ".mergeable, mergeable_state: (.mergeable_state // null), auto_merge: (if .auto_merge"
    " then {method: (.auto_merge.merge_method // null), enabled_by: "
    "(.auto_merge.enabled_by.login // null)} else null end), base: (.base.ref // null), "
    "head: (.head.ref // null), head_sha: (.head.sha // null), labels: [.labels[] | "
    '{name: .name, color: .color, description: (.description // "")}], assignees: '
    "[.assignees[].login], requested_reviewers: [.requested_reviewers[].login], "
    "milestone: (if .milestone then {title: .milestone.title, state: .milestone.state, "
    "due_on: .milestone.due_on} else null end)}"
)
_CHECK_RUN_JQ = (
    ".check_runs[] | {name: .name, status: .status, conclusion: .conclusion, url: "
    "(.details_url // .html_url // null), started_at: .started_at, completed_at: "
    '.completed_at, summary: ((.output.title // .output.summary) // ""), app: (.app.name '
    '// null), source: ((.app.slug // .app.name) // "check")}'
)
_COMMIT_STATUS_JQ = (
    '.statuses[] | {name: .context, status: "completed", conclusion: .state, url: '
    "(.target_url // null), started_at: .created_at, completed_at: .updated_at, summary: "
    '(.description // ""), app: null, source: "status"}'
)
_BRANCH_HEAD_JQ = "{name: .name, sha: .commit.sha}"
_WORKFLOW_RUN_JQ = (
    '.workflow_runs[] | {id: .id, name: (.name // .display_title // "workflow"), status: '
    ".status, conclusion: .conclusion, url: .html_url, event: (.event // null), "
    "created_at: .created_at, attempt: (.run_attempt // 1)}"
)
_ENABLE_AUTO_MERGE = (
    "mutation($pr:ID!,$method:PullRequestMergeMethod!){ "
    "enablePullRequestAutoMerge(input:{pullRequestId:$pr, mergeMethod:$method}){  "
    "pullRequest{ number autoMergeRequest{ enabledAt mergeMethod } } } }"
)
_DISABLE_AUTO_MERGE = (
    "mutation($pr:ID!){ disablePullRequestAutoMerge(input:{pullRequestId:$pr}){  "
    "pullRequest{ number autoMergeRequest{ enabledAt } } } }"
)
_MARK_READY = (
    "mutation($pr:ID!){ markPullRequestReadyForReview(input:{pullRequestId:$pr}){  "
    "pullRequest{ number isDraft } } }"
)
_RECENT_RUN_JQ = (
    '.workflow_runs[] | {id: .id, name: (.name // .display_title // "workflow"), status: '
    ".status, conclusion: .conclusion, url: .html_url, branch: (.head_branch // null), "
    "pull_requests: [(.pull_requests // [])[] | .number], created_at: .created_at, "
    "started_at: (.run_started_at // null), updated_at: (.updated_at // null)}"
)
_VIEWER_PULLS_QUERY = (
    "query($q:String!,$n:Int!,$after:String){ viewer{ login } search(query:$q, "
    "type:ISSUE, first:$n, after:$after){ pageInfo{ hasNextPage endCursor } nodes{ ... on"
    " PullRequest { number title url headRefOid author{ login } repository{ nameWithOwner"
    " } } } } }"
)
_USER_REPOS_JQ = (
    ".[] | {owner: .owner.login, repo: .name, full_name: .full_name, pushed_at: "
    ".pushed_at, private: .private, archived: .archived, can_push: .permissions.push}"
)
_EVENTS_JQ = ".[] | {type: .type, repo: .repo.name, created_at: .created_at}"
_REVIEW_QUEUE_FIELDS = "number,title,url,repository,author,updatedAt,isDraft,labels"
_REPO_VERIFY_JQ = (
    "{full_name: .full_name, private: .private, open_issues_count: .open_issues_count, "
    "description: .description, permissions: .permissions}"
)
_LABELS_JQ = '.[] | {name: .name, color: .color, description: (.description // "")}'
_COLLABORATORS_JQ = ".[] | {login: .login, role_name: (.role_name // null)}"
_OPEN_PULLS_JQ = (
    ".[] | {url: .html_url, number: .number, head_sha: .head.sha, title: .title, "
    "author: .user.login, updated_at: .updated_at, draft: .draft, "
    "labels: [(.labels // [])[] | .name]}"
)
#: The comment read's ``asked`` field around the gateway's lowercased login.
_ASKED_HEAD = ', asked: ((.body // "") | ascii_downcase | test("(?:^|[^\\\\w@.-])@'
_ASKED_TAIL = '(?:$|[^\\\\w.-]|\\\\.(?:$|[^\\\\w-]))"))}'
_REPO_COMMENTS_JQ = re.compile(
    re.escape(_REPO_COMMENT_JQ)
    + r"(?:\}|"
    + re.escape(_ASKED_HEAD)
    + r"[a-z0-9][a-z0-9-]{0,38}"
    + re.escape(_ASKED_TAIL)
    + r")"
)

_REPOSITORY_ARGS = "owner=" + _OWNER + "|name=" + _REPO
_DEPENDENCY_GRAPH_QUERY = (
    "query($owner:String!,$name:String!,$after:String){"
    "repository(owner:$owner,name:$name){"
    "issues(states:OPEN,first:100,after:$after){"
    "pageInfo{hasNextPage endCursor}"
    "nodes{number title state "
    "blockedBy(first:50){pageInfo{hasNextPage} nodes{number title state}}"
    "timelineItems(itemTypes:[CROSS_REFERENCED_EVENT],first:100){pageInfo{hasNextPage} nodes{"
    "... on CrossReferencedEvent{source{"
    "... on Issue{number title state url repository{nameWithOwner}}"
    "... on PullRequest{number title state url merged repository{nameWithOwner}}"
    "}}}}}}}}"
)


def _pull_requests_query(selection: str, batch: int) -> re.Pattern[str]:
    """The ``query=`` value of the copy's pull request reads of *selection*.

    Either the newest 100 of one state set, or one aliased ``pullRequest`` per number,
    1 to *batch* of them.
    """
    by_state = [
        "query($owner:String!,$name:String!){"
        " repository(owner:$owner,name:$name){"
        f"  pullRequests(states:[{states}], first:100,"
        "   orderBy:{field:UPDATED_AT,direction:DESC}){"
        "   nodes{" + selection + " } } } }"
        for states in ("OPEN", "CLOSED, MERGED")
    ]
    one = (
        "p"
        + _NUMBER
        + re.escape(": pullRequest(number:")
        + _NUMBER
        + re.escape("){" + selection + " }")
    )
    by_number = (
        re.escape("query($owner:String!,$name:String!){ repository(owner:$owner,name:$name){ ")
        + one
        + f"(?: {one}){{0,{batch - 1}}}"
        + re.escape(" } }")
    )
    return re.compile(
        "query=(?:" + "|".join(re.escape(q) for q in by_state) + "|" + by_number + ")"
    )


def _pull_requests_jq(body: str) -> frozenset[str]:
    return frozenset(
        {
            ".data.repository.pullRequests.nodes[] | " + body,
            ".data.repository | to_entries[] | .value | select(. != null) | " + body,
        }
    )


def _api_read(
    endpoint: str,
    *,
    query: str = "",
    jq: Collection[str] | re.Pattern[str] = (),
    paginate: bool = False,
    hostname: bool = False,
    required: frozenset[str] = frozenset(),
) -> GhCommand:
    flags: dict[str, Collection[str] | re.Pattern[str] | None] = {}
    if jq:
        flags["--jq"] = jq if isinstance(jq, re.Pattern) else frozenset(jq)
    if paginate:
        flags["--paginate"] = None
    if hostname:
        flags["--hostname"] = _HOSTNAME
    return GhCommand(
        id=f"GET {endpoint}",
        words=("api",),
        endpoint=_endpoint(endpoint, query=query),
        flags=flags,
        required=required,
    )


def _api_write(endpoint: str, method: str, *, stdin: bool) -> GhCommand:
    flags: dict[str, Collection[str] | re.Pattern[str] | None] = {"--method": frozenset({method})}
    if stdin:
        flags["--input"] = _STDIN
    return GhCommand(
        id=f"{method} {endpoint}",
        words=("api",),
        endpoint=_endpoint(endpoint),
        method=method,
        flags=flags,
        required=frozenset(flags),
        writes=True,
    )


def _graphql(
    name: str,
    *,
    raw: str,
    typed: str,
    jq: Collection[str] = (),
    writes: bool = False,
) -> GhCommand:
    flags: dict[str, Collection[str] | re.Pattern[str] | None] = {
        "-f": re.compile(raw),
        "-F": re.compile(typed),
    }
    if jq:
        flags["--jq"] = frozenset(jq)
    return GhCommand(
        id=f"GRAPHQL {name}",
        words=("api", "graphql"),
        flags=flags,
        required=frozenset({"-f"}),
        repeatable=frozenset({"-f", "-F"}),
        writes=writes,
    )


def _with_explicit_get(command: GhCommand) -> GhCommand:
    """*command*, also accepting the ``--method GET`` a write helper passes for a read."""
    return GhCommand(
        id=command.id,
        words=command.words,
        endpoint=command.endpoint,
        flags={**command.flags, "--method": frozenset({"GET"})},
    )


_CATALOG: tuple[GhCommand, ...] = (
    # Reads.
    _api_read("user", jq={".login"}),
    _api_read(
        "user/repos",
        query=f"per_page={_PAGE_SIZE}&sort=pushed&direction=desc"
        "&affiliation=owner,collaborator,organization_member",
        jq={_USER_REPOS_JQ},
    ),
    _api_read("users/{login}/events", query="per_page=100", jq={_EVENTS_JQ, _EVENTS_NULLABLE_JQ}),
    _api_read("repos/{owner}/{repo}", jq={_REPO_VERIFY_JQ}),
    _api_read(
        "repos/{owner}/{repo}/issues",
        query=(
            "(?:state=(?:open|closed)&sort=updated&direction=desc&per_page=100"
            f"|state=open&sort=created&direction=desc&per_page={_PAGE_SIZE})"
            f"(?:&labels={_LABELS})?"
        ),
        jq={_ISSUE_LIST_JQ, _ISSUE_POLL_JQ},
        paginate=True,
    ),
    _api_read(
        "repos/{owner}/{repo}/issues/comments",
        query=(
            f"sort=updated&direction=asc&per_page={_PAGE_SIZE}&page=[1-9][0-9]{{0,8}}"
            "(?:&since=(?:[A-Za-z0-9._~-]|%[0-9A-F]{2}){1,80})?"
        ),
        jq=_REPO_COMMENTS_JQ,
    ),
    _api_read("repos/{owner}/{repo}/issues/{number}", jq={_ISSUE_DETAIL_JQ, _REF_SUMMARY_JQ}),
    _api_read(
        "repos/{owner}/{repo}/issues/{number}/timeline",
        query="per_page=100",
        jq={".[]"},
        paginate=True,
    ),
    _api_read(
        "repos/{owner}/{repo}/issues/{number}/dependencies/blocked_by",
        query="per_page=100",
        jq={_DEP_ISSUE_JQ},
        paginate=True,
    ),
    _api_read(
        "search/issues",
        query=(
            "q=repo%3A" + _OWNER + "%2F" + _REPO + "%20is%3A"
            "(?:(?:issue|pr)%20state%3Aopen&sort=updated&order=desc&per_page=1"
            "|pr%20(?:is%3Aopen|is%3Amerged|is%3Aclosed%20is%3Aunmerged)"
            "(?:%20author%3A" + _LOGIN + ")?(?:%20assignee%3A" + _LOGIN + ")?"
            "(?:%20review-requested%3A" + _LOGIN + ")?"
            f"&sort=updated&order=desc&per_page={_PAGE_SIZE}&page=(?:[1-9]|10))"
        ),
        jq={_LIST_PROBE_JQ, _PR_SEARCH_JQ},
    ),
    _api_read("repos/{owner}/{repo}/labels", query="per_page=100", jq={_LABELS_JQ}, paginate=True),
    _with_explicit_get(_api_read("repos/{owner}/{repo}/labels/{name}")),
    _api_read(
        "repos/{owner}/{repo}/collaborators",
        query="per_page=100&affiliation=all",
        jq={_COLLABORATORS_JQ},
        paginate=True,
    ),
    _api_read(
        "repos/{owner}/{repo}/pulls",
        query="(?:state=(?:open|closed)&sort=updated&direction=desc&per_page=100"
        "|state=open&per_page=100)",
        jq={_PR_LIST_JQ, _OPEN_PULLS_JQ},
        paginate=True,
        hostname=True,
    ),
    _with_explicit_get(
        _api_read("repos/{owner}/{repo}/pulls/{number}", jq={_PR_DETAIL_JQ}, hostname=True)
    ),
    _api_read(
        "repos/{owner}/{repo}/pulls/{number}/files", jq={".[]"}, paginate=True, hostname=True
    ),
    _api_read(
        "repos/{owner}/{repo}/pulls/{number}/reviews", jq={".[]"}, paginate=True, hostname=True
    ),
    _api_read(
        "repos/{owner}/{repo}/pulls/{number}/reviews/{id}/comments",
        jq={".[]"},
        paginate=True,
        hostname=True,
    ),
    _api_read(
        "repos/{owner}/{repo}/pulls/{number}/comments",
        query="per_page=100",
        jq={_PR_REVIEW_COMMENT_JQ},
        paginate=True,
    ),
    _with_explicit_get(_api_read("repos/{owner}/{repo}/pulls/{number}/merge-async/{name}")),
    _api_read(
        "repos/{owner}/{repo}/commits/{sha}/check-runs",
        query="per_page=100",
        jq={_CHECK_RUN_JQ},
        paginate=True,
    ),
    _api_read(
        "repos/{owner}/{repo}/commits/{sha}/status",
        query="per_page=100",
        jq={_COMMIT_STATUS_JQ},
        paginate=True,
    ),
    _api_read(
        "repos/{owner}/{repo}/branches/{name}",
        jq={_BRANCH_HEAD_JQ},
        hostname=True,
        required=frozenset({"--jq"}),
    ),
    _api_read(
        "repos/{owner}/{repo}/actions/runs",
        query="(?:head_sha=[0-9a-fA-F]{7,64}&per_page=100|per_page=20)",
        jq={_WORKFLOW_RUN_JQ, _RECENT_RUN_JQ},
    ),
    GhCommand(
        id="search prs --review-requested=@me",
        words=("search", "prs"),
        flags={
            "--review-requested=@me": None,
            "--state=open": None,
            "--sort=updated": None,
            "--json": frozenset({_REVIEW_QUEUE_FIELDS}),
            "--limit": frozenset({"101"}),
        },
        required=frozenset(
            {"--review-requested=@me", "--state=open", "--sort=updated", "--json", "--limit"}
        ),
    ),
    _graphql(
        "query repository.issues blockedBy timelineItems",
        raw="query=" + re.escape(_DEPENDENCY_GRAPH_QUERY),
        typed=f"(?:{_REPOSITORY_ARGS}|after={_OPAQUE})",
    ),
    _graphql(
        "query repository.pullRequests summaries",
        raw=_pull_requests_query(_PR_SUMMARY_SELECTION, 100).pattern,
        typed=f"(?:{_REPOSITORY_ARGS})",
        jq=_pull_requests_jq(_PR_SUMMARY_JQ_BODY),
    ),
    _graphql(
        "query repository.pullRequests mergeStateStatus",
        raw=_pull_requests_query(_PR_READINESS_SELECTION, 50).pattern,
        typed=f"(?:{_REPOSITORY_ARGS})",
        jq=_pull_requests_jq(_PR_READINESS_JQ_BODY),
    ),
    _graphql(
        "query viewer search own open pull requests",
        raw=(
            "(?:query="
            + re.escape(_VIEWER_PULLS_QUERY)
            + "|q="
            + re.escape("is:pr is:open archived:false author:@me sort:updated-desc")
            + "(?: repo:[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}){1,5}"
            + f"|after={_OPAQUE})"
        ),
        typed="n=100",
        jq={".data"},
    ),
    # Writes.
    _api_write("repos/{owner}/{repo}/issues/{number}", "PATCH", stdin=True),
    _api_write("repos/{owner}/{repo}/issues/{number}/labels", "POST", stdin=True),
    _api_write("repos/{owner}/{repo}/issues/{number}/labels/{name}", "DELETE", stdin=False),
    _api_write("repos/{owner}/{repo}/issues/{number}/comments", "POST", stdin=True),
    _api_write("repos/{owner}/{repo}/labels", "POST", stdin=True),
    _api_write("repos/{owner}/{repo}/pulls/{number}", "PATCH", stdin=True),
    _api_write("repos/{owner}/{repo}/pulls/{number}/reviews", "POST", stdin=True),
    _api_write("repos/{owner}/{repo}/pulls/{number}/reviews/{id}", "DELETE", stdin=False),
    _api_write("repos/{owner}/{repo}/pulls/{number}/comments/{id}/replies", "POST", stdin=True),
    _api_write("repos/{owner}/{repo}/pulls/{number}/merge-async", "PUT", stdin=True),
    _api_write("repos/{owner}/{repo}/actions/runs/{id}/cancel", "POST", stdin=False),
    _api_write("repos/{owner}/{repo}/actions/runs/{id}/rerun", "POST", stdin=False),
    _api_write("repos/{owner}/{repo}/actions/runs/{id}/rerun-failed-jobs", "POST", stdin=False),
    _graphql(
        "mutation enablePullRequestAutoMerge",
        raw="query=" + re.escape(_ENABLE_AUTO_MERGE),
        typed=f"(?:pr={_OPAQUE}|method=(?:MERGE|SQUASH|REBASE))",
        writes=True,
    ),
    _graphql(
        "mutation disablePullRequestAutoMerge",
        raw="query=" + re.escape(_DISABLE_AUTO_MERGE),
        typed=f"pr={_OPAQUE}",
        writes=True,
    ),
    # Writes on the app's own pull requests only: the gateway checks each call against
    # the app's declared branch prefix before it runs (``github_cli_ownership``).
    _api_write("repos/{owner}/{repo}/pulls", "POST", stdin=True),
    _graphql(
        "mutation markPullRequestReadyForReview",
        raw="query=" + re.escape(_MARK_READY),
        typed=f"pr={_OPAQUE}",
        writes=True,
    ),
    _api_write("repos/{owner}/{repo}/pulls/{number}/requested_reviewers", "POST", stdin=True),
)

#: Every command, by id.
COMMANDS: dict[str, GhCommand] = {c.id: c for c in _CATALOG}
#: Every command id, in catalog order.
COMMAND_IDS: tuple[str, ...] = tuple(COMMANDS)


__all__ = [
    "COMMANDS",
    "COMMAND_IDS",
    "GITHUB_CLI_GRANT_FAMILIES",
    "GRANT_FAMILY",
    "MAX_ARGS",
    "MAX_ARG_CHARS",
    "GhCommand",
    "GhMatch",
    "branch_prefix_of",
    "declared_commands",
    "github_cli_grant_entries",
    "github_cli_grant_row",
    "match",
]
