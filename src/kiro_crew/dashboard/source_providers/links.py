"""URL validation: the only way a browser-supplied string becomes a provider ref.

Exact parsed-host checks decide which instance a credential-bearing read may
reach, so a URL that merely mentions a trusted host is refused. The built-in
grammars run first, the operator allowlists next, and registered providers last.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterator
from pathlib import PurePosixPath
from urllib.parse import parse_qsl, urlparse, urlunparse

from kiro_crew.config.sections_dashboard_hosts import gitlab_url_root_segments
from kiro_crew.dashboard.source_providers import contract, hosts, plugins
from kiro_crew.dashboard.source_providers.contract import RepoRef, SourceRef
from kiro_crew.url_token_end import ends_url_at

# Path markers that identify a GitLab object, paired with the SourceRef kind
# they produce. Plain string literals matched with rfind -- deliberately not a
# regex alternation (see _parse_gitlab_path).
_GITLAB_PATH_MARKERS: tuple[tuple[str, str], ...] = (
    ("/-/merge_requests/", "change"),
    ("/-/issues/", "issue"),
    # GitLab's newer work-item URL for an issue; it shares the issue number space.
    ("/-/work_items/", "issue"),
)
# GitHub keeps issues and pull requests in one number space under two path
# segments. The captured segment is what derives the kind.
_GITHUB_PATH_RE = re.compile(r"/([^/]+)/([^/]+)/(pull|issues)/(\d+)", re.IGNORECASE)
_GITHUB_SEGMENT_KINDS = {"pull": "change", "issues": "issue"}


# Characters that terminate a raw ``https://`` token inside message text. Shared
# by every transcript scanner so the token boundary cannot drift between them.
# A non-ASCII character ends the token where :func:`ends_url_at` says so: a
# fullwidth mark such as 。 or （ does, an ellipsis (… ‥) does not.
_SOURCE_URL_STOP_CHARS = frozenset(" \t\n<>()[]{}\"'")


def _ends_source_url(char: str, stop_chars: frozenset[str]) -> bool:
    """Does *char* end a raw source-URL token?"""
    if char.isascii():
        return char in stop_chars
    return ends_url_at(char)


def iter_source_url_candidates(
    content: str,
    path_markers: tuple[str, ...],
    *,
    stop_chars: frozenset[str] = _SOURCE_URL_STOP_CHARS,
) -> Iterator[str]:
    """Yield each raw source-URL candidate in one message's text, front to back.

    This is the single token-extraction step both transcript scanners share --
    the sidebar chip derivation (:meth:`SlotProjection.source_links`) and the
    unlink-authorization predicate (:meth:`_ChatSlot.mentions_source_identity`).
    Each finds a ``https://`` run, extends it to the next boundary character,
    strips trailing punctuation, and drops it unless a path marker makes it worth
    a full :func:`parse_source_url`. Factoring only THIS out keeps the parser and
    the boundary/punctuation rules identical for both, so a change to the token
    grammar cannot silently diverge -- while each caller keeps its OWN traversal
    policy, which is deliberately different: the derivation walks newest-first
    under a parse budget and stops at ``max_links`` (it renders a bounded list on
    the event loop), whereas the predicate must scan the WHOLE transcript with no
    budget and no early exit (an early give-up would wrongly report a genuinely
    mentioned identity as absent and misauthorize a durable tombstone). Yielding
    candidates lets the derivation consume lazily and the predicate exhaustively
    from the same source.

    Each candidate's end is bounded by the NEXT ``https://`` occurrence as well as
    by ``stop_chars``. Without the next-occurrence bound, a message made of
    adjacent ``https://`` prefixes has no stop character until its very end, so
    one token would extend across the whole message and the per-candidate marker
    and parse work would go quadratic (the derivation runs synchronously during
    ``push_slots_update``). The bound also means a ``https://`` NESTED inside
    another URL (a redirect/tracking wrapper) is examined on its own, so a real
    change URL carried inside a wrapper still surfaces -- the backend
    re-validates every URL before any provider call.
    """
    search = 0
    n = len(content)
    while True:
        idx = content.find("https://", search)
        if idx == -1:
            return
        # Bound this token by the next ``https://`` as well as by a stop char, so
        # adjacent prefixes stay linear and a nested URL is examined separately.
        nxt = content.find("https://", idx + len("https://"))
        token_limit = n if nxt == -1 else nxt
        end = idx
        while end < token_limit and not _ends_source_url(content[end], stop_chars):
            end += 1
        search = idx + len("https://")
        candidate = content[idx:end].rstrip(".,!?;:*_~`")
        if any(marker in candidate for marker in path_markers):
            yield candidate


def _parse_gitlab_path(path: str) -> tuple[str, int, str]:
    """Split a GitLab MR/issue path into (project, number, kind) or raise ``ValueError``."""
    # String ops instead of a regex: the previous /(.+)/-/merge_requests/
    # pattern backtracked polynomially on adversarial paths. The
    # markers are scanned independently and the RIGHTMOST valid one wins,
    # preserving the original ``rfind`` semantics (a project path that itself
    # contains the marker text is still split at the last occurrence) without
    # reintroducing an alternating pattern.
    best: tuple[str, int, str] | None = None
    best_idx = -1
    lowered = path.lower()
    for marker, kind in _GITLAB_PATH_MARKERS:
        idx = lowered.rfind(marker)
        if idx <= 0 or idx <= best_idx:
            continue
        project = path[1:idx]
        number_text = path[idx + len(marker) :]
        if not project or not number_text.isdigit():
            continue
        # A group-level work item (an epic, /groups/<g>/-/work_items/<n>) is
        # not a project issue: the project issues API can never fetch it.
        if marker == "/-/work_items/" and project.lower().startswith("groups/"):
            continue
        best_idx = idx
        best = (project, int(number_text), kind)
    if best is None:
        raise ValueError(
            "Expected a GitLab URL like https://gitlab.com/group/project/-/merge_requests/123 "
            "or https://gitlab.com/group/project/-/issues/123."
        )
    if any(segment in {"", ".", ".."} for segment in best[0].split("/")):
        raise ValueError("Invalid GitLab project path.")
    return best


def _github_ref(host: str, path: str) -> SourceRef:
    """Build a GitHub ``SourceRef`` for an already-authorized host.

    github.com and an allowlisted GitHub Enterprise host share one path grammar;
    only the host differs, and it is kept on the ref (and in the canonical URL)
    so every provider call and every link built later targets the same instance.
    """
    match = _GITHUB_PATH_RE.fullmatch(path)
    if not match:
        raise ValueError(
            "Expected a GitHub URL like https://github.com/org/repo/pull/123 "
            "or https://github.com/org/repo/issues/123."
        )
    owner, repo, segment, number = match.groups()
    if owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError("Invalid GitHub owner/repo path.")
    normalized = urlunparse(("https", host, path, "", "", ""))
    return SourceRef(
        "github",
        normalized,
        host,
        owner,
        repo,
        int(number),
        kind=_GITHUB_SEGMENT_KINDS[segment.lower()],
    )


def _gitlab_ref(host: str, path: str, url_root: str = "") -> SourceRef:
    """Build a GitLab ``SourceRef`` for an already-authorized host.

    ``url_root`` is the instance's relative URL root from its
    ``dashboard.gitlab_hosts`` entry (``/gitlab``). It is stripped before the
    project path is split, since glab already serves the API under it, and kept
    in the canonical URL. A path outside the root is not on that instance.
    """
    project_path = path
    if url_root:
        if not path.startswith(f"{url_root}/"):
            raise ValueError(f"Expected a GitLab URL under {url_root} on {host}.")
        project_path = path[len(url_root) :]
    project, number, kind = _parse_gitlab_path(project_path)
    normalized = urlunparse(("https", host, path, "", "", ""))
    repo = project.rsplit("/", 1)[-1]
    owner = project.rsplit("/", 1)[0] if "/" in project else ""
    return SourceRef("gitlab", normalized, host, owner, repo, number, project=project, kind=kind)


# A Jira issue key: PROJECT-NUMBER where the project part starts with a letter,
# is uppercase alphanumeric, and Jira caps it at 10 characters. Mirrors the
# frontend's JIRA_KEY_RE in pullRequestLinks.ts -- the two parsers must agree so
# a chip the backend emits always re-parses on the frontend for the reveal.
_JIRA_KEY_RE = re.compile(r"[A-Z][A-Z0-9]{0,9}-\d+")


def _jira_ref(host: str, path: str) -> SourceRef:
    """Build a Jira ``SourceRef`` for an already-authorized host.

    Jira issues live at ``/browse/KEY-123``, possibly behind a context path
    (``/jira/browse/KEY-123`` on some Cloud tenants and Data Center installs).
    The prefix is preserved in the normalized URL so a self-hosted chip opens
    the real endpoint. The project key maps onto ``repo`` and the numeric tail
    onto ``number`` -- the same shape the frontend derives, so the sidebar chip
    label (``PROJ-123``) and the Issues panel identity agree end to end.
    """
    marker = "/browse/"
    browse_idx = path.find(marker)
    if browse_idx < 0:
        raise ValueError("Expected a Jira URL like https://org.atlassian.net/browse/PROJ-123.")
    # The key is the first segment after /browse/; deeper segments are Jira UI
    # state, not identity. Uppercase before validating -- Jira treats keys
    # case-insensitively and canonicalizing here keeps the dedup map in
    # state.py from splitting one issue across case variants.
    key = path[browse_idx + len(marker) :].split("/", 1)[0].upper()
    if not _JIRA_KEY_RE.fullmatch(key):
        raise ValueError("Expected a Jira URL like https://org.atlassian.net/browse/PROJ-123.")
    project_key, number_text = key.rsplit("-", 1)
    prefix = path[:browse_idx]
    normalized = urlunparse(("https", host, f"{prefix}{marker}{key}", "", "", ""))
    return SourceRef("jira", normalized, host, "", project_key, int(number_text), kind="issue")


# Linear is one hosted service: an issue lives at
# ``https://linear.app/<workspace>/issue/<TEAM>-<number>``, optionally followed by
# a title slug. The workspace is the organization's url key, the team key starts
# with a letter, and the number has no leading zero, so each spelling of one
# issue normalizes to one URL.
LINEAR_HOST = "linear.app"
_LINEAR_HOSTS = frozenset({LINEAR_HOST, "www.linear.app"})
_LINEAR_WORKSPACE_CHARS = frozenset(string.ascii_lowercase + string.digits + "-")
_LINEAR_WORKSPACE_MAX_CHARS = 64
_LINEAR_TEAM_FIRST = frozenset(string.ascii_uppercase)
_LINEAR_TEAM_REST = frozenset(string.ascii_uppercase + string.digits)
_LINEAR_TEAM_MAX_CHARS = 10
_LINEAR_NUMBER_MAX_DIGITS = 9
_LINEAR_URL_HINT = "Expected a Linear URL like https://linear.app/<workspace>/issue/ENG-123."


def is_linear_team_key(value: str) -> bool:
    """*value* is an upper-case Linear team key such as ``ENG``."""
    return (
        0 < len(value) <= _LINEAR_TEAM_MAX_CHARS
        and value[0] in _LINEAR_TEAM_FIRST
        and set(value[1:]) <= _LINEAR_TEAM_REST
    )


def is_linear_workspace(value: str) -> bool:
    """*value* is a lower-case Linear workspace url key such as ``acme``."""
    return (
        0 < len(value) <= _LINEAR_WORKSPACE_MAX_CHARS
        and set(value) <= _LINEAR_WORKSPACE_CHARS
        and value[0] != "-"
    )


def linear_issue_key(text: str) -> tuple[str, int] | None:
    """``("ENG", 77)`` for ``ENG-77`` in any letter case, else None."""
    team, dash, number = text.upper().rpartition("-")
    if (
        not dash
        or not is_linear_team_key(team)
        or not 0 < len(number) <= _LINEAR_NUMBER_MAX_DIGITS
        or not number.isascii()
        or not number.isdigit()
        or number[0] == "0"
    ):
        return None
    return team, int(number)


def linear_issue_url(workspace: str, team: str, number: int) -> str:
    """The canonical URL of one Linear issue."""
    return f"https://{LINEAR_HOST}/{workspace}/issue/{team}-{number}"


def _linear_ref(path: str) -> SourceRef:
    """Build a Linear ``SourceRef``: ``owner`` is the workspace, ``repo`` the team."""
    parts = PurePosixPath(path).parts
    # "/", workspace, "issue", key, then an optional title slug. A path that
    # PurePosixPath would normalize (an empty or "." segment) is refused.
    if (
        str(PurePosixPath(path)) != path
        or len(parts) not in (4, 5)
        or parts[0] != "/"
        or parts[2] != "issue"
    ):
        raise ValueError(_LINEAR_URL_HINT)
    workspace = parts[1].lower()
    key = linear_issue_key(parts[3])
    if not is_linear_workspace(workspace) or key is None:
        raise ValueError(_LINEAR_URL_HINT)
    team, number = key
    url = linear_issue_url(workspace, team, number)
    return SourceRef("linear", url, LINEAR_HOST, workspace, team, number, kind="issue")


# ServiceNow: one instance is ``<name>.service-now.com``, and a record's classic
# form is ``https://<instance>/<table>.do?sys_id=<sys_id>``. Only the tables
# below are read, and a record is named by its 32-hex sys_id, so each spelling
# of one record normalizes to one URL.
SERVICENOW_HOST_SUFFIX = ".service-now.com"
#: The tables a ServiceNow read may name. Every one extends ``task``, so
#: ``active``, ``number``, ``assigned_to`` and ``opened_by`` mean the same on each.
SERVICENOW_TABLES = ("incident", "problem", "change_request", "sc_req_item", "sc_task")
_SERVICENOW_LABEL_CHARS = frozenset(string.ascii_lowercase + string.digits + "-")
_SERVICENOW_LABEL_MAX_CHARS = 63
_SERVICENOW_SYS_ID_CHARS = frozenset(string.hexdigits.lower())
_SERVICENOW_SYS_ID_LENGTH = 32
_SERVICENOW_URL_HINT = (
    "Expected a ServiceNow record URL like "
    "https://<instance>.service-now.com/incident.do?sys_id=<sys_id>."
)


def is_servicenow_host(host: str) -> bool:
    """``<name>.service-now.com``: one lower-case DNS label, no port or userinfo."""
    label = host.removesuffix(SERVICENOW_HOST_SUFFIX)
    return (
        label != host
        and 0 < len(label) <= _SERVICENOW_LABEL_MAX_CHARS
        and set(label) <= _SERVICENOW_LABEL_CHARS
        and not label.startswith("-")
        and not label.endswith("-")
    )


def is_servicenow_sys_id(value: str) -> bool:
    """A lower-case 32-hex ServiceNow ``sys_id``."""
    return len(value) == _SERVICENOW_SYS_ID_LENGTH and set(value) <= _SERVICENOW_SYS_ID_CHARS


def servicenow_record_url(host: str, table: str, sys_id: str) -> str:
    """The canonical URL of one record, from a validated host, table and sys_id."""
    return f"https://{host}/{table}.do?sys_id={sys_id}"


def _servicenow_ref(host: str, path: str, query: str) -> SourceRef:
    """Build a ServiceNow ``SourceRef``: ``owner`` is the table, ``repo`` the sys_id.

    ``number`` is 0: the URL names the record by sys_id, not by its number.
    """
    table = path.removeprefix("/").removesuffix(".do")
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise ValueError(_SERVICENOW_URL_HINT) from None
    if (
        path != f"/{table}.do"
        or table not in SERVICENOW_TABLES
        or len(pairs) != 1
        or pairs[0][0] != "sys_id"
        or not is_servicenow_sys_id(pairs[0][1].lower())
    ):
        raise ValueError(_SERVICENOW_URL_HINT)
    sys_id = pairs[0][1].lower()
    url = servicenow_record_url(host, table, sys_id)
    return SourceRef("servicenow", url, host, table, sys_id, 0, kind="issue")


# Bitbucket Server keeps a pull request at
# ``<context>/projects/KEY/repos/SLUG/pull-requests/N``, optionally followed by
# the UI tab the link was copied from. Split on "/" and matched from the end, so
# no pattern backtracks over an operator-chosen context path.
_BITBUCKET_SERVER_TABS = frozenset({"overview", "diff", "commits", "builds"})
# A URL path separator, the same on every OS.
_URL_PATH_SEPARATOR = "/"
_BITBUCKET_SERVER_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}")
_BITBUCKET_SERVER_SLUG_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")
_BITBUCKET_SERVER_CONTEXT_SEGMENT_RE = re.compile(r"[A-Za-z0-9._~-]{1,64}")
_BITBUCKET_SERVER_URL_HINT = (
    "Expected a Bitbucket Server URL like "
    "https://<host>/projects/KEY/repos/repo/pull-requests/123."
)


def _bitbucket_server_ref(host: str, path: str) -> SourceRef:
    """Build a Bitbucket Server ``SourceRef`` for an already-authorized host.

    ``owner`` is the project key, ``repo`` the repository slug, and ``project``
    the instance's context path (``""`` at the root, ``/bitbucket`` behind a
    reverse proxy), so two instances sharing one host keep distinct identities
    and every REST call is built under the same context path the link used.
    The canonical URL drops the UI tab suffix.
    """
    segments = path.split(_URL_PATH_SEPARATOR)
    if len(segments) > 1 and segments[-1].lower() in _BITBUCKET_SERVER_TABS:
        segments = segments[:-1]
    if (
        len(segments) < 7
        or segments[0] != ""
        or segments[-6] != "projects"
        or segments[-4] != "repos"
        or segments[-2] != "pull-requests"
    ):
        raise ValueError(_BITBUCKET_SERVER_URL_HINT)
    key, slug, number_text = segments[-5], segments[-3], segments[-1]
    context = segments[1:-6]
    if (
        not _BITBUCKET_SERVER_KEY_RE.fullmatch(key)
        or not _BITBUCKET_SERVER_SLUG_RE.fullmatch(slug)
        or slug in {".", ".."}
        or not (number_text.isascii() and number_text.isdigit() and len(number_text) <= 15)
        or int(number_text) <= 0
        or len(context) > 8
        or any(
            segment in {".", ".."} or not _BITBUCKET_SERVER_CONTEXT_SEGMENT_RE.fullmatch(segment)
            for segment in context
        )
    ):
        raise ValueError(_BITBUCKET_SERVER_URL_HINT)
    number = int(number_text)
    prefix = "".join(f"/{segment}" for segment in context)
    canonical_path = f"{prefix}/projects/{key}/repos/{slug}/pull-requests/{number}"
    normalized = urlunparse(("https", host, canonical_path, "", "", ""))
    return SourceRef(
        contract.BITBUCKET_SERVER_PROVIDER,
        normalized,
        host,
        key,
        slug,
        number,
        project=prefix,
        kind="change",
    )


# Gerrit (PolyGerrit) keeps a change at ``<context>/c/<project>/+/<number>``,
# optionally followed by the patchset (``/2``) and the file or comment the link
# was copied from (``/2/path/to/file``, ``/comment/<id>/``). The project may span
# several segments (``platform/hal``), so the grammar is anchored on the ``c``
# and ``+`` segments around it rather than on positions from the end.
_GERRIT_PROJECT_SEGMENT_RE = re.compile(r"[A-Za-z0-9._~-]{1,128}")
_GERRIT_MAX_PROJECT_SEGMENTS = 16
_GERRIT_URL_HINT = "Expected a Gerrit URL like https://<host>/c/<project>/+/123."


def _gerrit_ref(host: str, path: str) -> SourceRef:
    """Build a Gerrit ``SourceRef`` for an already-authorized host.

    ``repo`` is the Gerrit project (slashes included), ``owner`` stays empty
    (Gerrit has no owner namespace), and ``project`` is the instance's context
    path (``""`` at the root, ``/gerrit`` behind a reverse proxy) so every REST
    call is built under the same context path the link used. The canonical URL
    keeps a patchset pin when the link carried one and drops any file or comment
    suffix; a pinned and an unpinned link to one change collapse to one identity
    because :attr:`SourceRef.identity` excludes the URL.
    """
    segments = path.split(_URL_PATH_SEPARATOR)
    if len(segments) < 5 or segments[0] != "":
        raise ValueError(_GERRIT_URL_HINT)
    # The FIRST ``c`` segment opens the change route: a context path is almost
    # never a bare ``c``, while a project may legitimately contain one.
    try:
        c_index = segments.index("c", 1)
    except ValueError:
        raise ValueError(_GERRIT_URL_HINT) from None
    try:
        plus_index = segments.index("+", c_index + 2)
    except ValueError:
        raise ValueError(_GERRIT_URL_HINT) from None
    context = segments[1:c_index]
    project_segments = segments[c_index + 1 : plus_index]
    tail = segments[plus_index + 1 :]
    if not tail:
        raise ValueError(_GERRIT_URL_HINT)
    number_text = tail[0]
    if (
        not project_segments
        or len(project_segments) > _GERRIT_MAX_PROJECT_SEGMENTS
        or any(
            segment in {".", ".."} or not _GERRIT_PROJECT_SEGMENT_RE.fullmatch(segment)
            for segment in project_segments
        )
        or not (number_text.isascii() and number_text.isdigit() and len(number_text) <= 15)
        or int(number_text) <= 0
        or len(context) > 8
        or any(
            segment in {".", ".."} or not _BITBUCKET_SERVER_CONTEXT_SEGMENT_RE.fullmatch(segment)
            for segment in context
        )
    ):
        raise ValueError(_GERRIT_URL_HINT)
    number = int(number_text)
    # A second all-digit segment is the patchset the link pins. Anything else
    # there (a ``2..3`` range, ``comment``) and everything after is UI state.
    patchset = ""
    if len(tail) > 1 and tail[1].isascii() and tail[1].isdigit() and 0 < len(tail[1]) <= 6:
        if int(tail[1]) > 0:
            patchset = f"/{int(tail[1])}"
    prefix = "".join(f"/{segment}" for segment in context)
    project = _URL_PATH_SEPARATOR.join(project_segments)
    canonical_path = f"{prefix}/c/{project}/+/{number}{patchset}"
    normalized = urlunparse(("https", host, canonical_path, "", "", ""))
    return SourceRef(
        contract.GERRIT_PROVIDER,
        normalized,
        host,
        "",
        project,
        number,
        project=prefix,
        kind="change",
    )


def parse_source_url(raw_url: str) -> SourceRef:
    """Validate and normalize a supported pull/merge-request or issue URL.

    Public GitHub and gitlab.com are always accepted. A GitHub Enterprise or
    self-managed GitLab instance is accepted only when its exact ``host[:port]``
    appears in the operator's ``dashboard.github_hosts`` or
    ``dashboard.gitlab_hosts`` allowlist, and a Bitbucket Server pull request only
    when its host is in ``dashboard.bitbucket_server_hosts`` (a Gerrit change
    likewise through ``dashboard.gerrit_hosts``), so browser input can never
    choose which instance a credential-bearing read talks to.
    Exact parsed-host checks prevent URLs that merely mention a trusted host in
    their path, query, or userinfo from reaching a provider CLI.

    Issues and pull/merge requests share this one validator so both surfaces
    inherit the same host, scheme, and path guarantees. The returned
    ``SourceRef.kind`` says which namespace the number belongs to; every
    pull-request-only caller must gate on it via :func:`_require_change_ref`.
    """
    if not isinstance(raw_url, str) or not raw_url or len(raw_url) > contract._MAX_URL_LENGTH:
        raise ValueError("A pull-request URL is required.")
    parsed = urlparse(raw_url.strip())
    if parsed.scheme != "https" or parsed.username or parsed.password:
        raise ValueError("Only HTTPS pull-request URLs without userinfo are supported.")
    # Strip a trailing dot so an absolute-FQDN URL (``gitlab.acme.internal.``)
    # matches the allowlist, whose entries are canonicalized the same way by the
    # config loader (:func:`_coerce_gitlab_hosts`). Without this the two sides
    # can never agree and the host is rejected (fails closed).
    host = (parsed.hostname or "").lower().rstrip(".")
    path = parsed.path.rstrip("/")

    if host in {"github.com", "www.github.com"}:
        return _github_ref("github.com", path)

    if host in {"gitlab.com", "www.gitlab.com"}:
        return _gitlab_ref("gitlab.com", path)

    # A URL on any port other than the default is not Linear's.
    if host in _LINEAR_HOSTS and parsed.port in (None, 443):
        return _linear_ref(path)

    # A self-managed instance may listen on a non-default port, so the allowlist
    # is matched against host and host:port -- an entry without a port does not
    # authorize an arbitrary port on the same host. An explicit :443 is treated
    # as absent, matching the browser URL API (which drops the default HTTPS
    # port) so the same URL resolves identically on both sides.
    port = parsed.port
    candidate = f"{host}:{port}" if port and port != 443 else host
    # GitHub Enterprise is checked before the GitLab and Jira allowlists. Config
    # load refuses a host listed in two of them, so this order is only a backstop.
    if host and candidate in hosts._allowed_github_hosts():
        return _github_ref(candidate, path)
    if host and candidate in hosts._allowed_gitlab_hosts():
        return _gitlab_ref(candidate, path, hosts._gitlab_url_root(candidate))
    # Bitbucket Server has no public default host, so it is recognized only
    # through its allowlist. Config load refuses a host listed under two
    # providers, so placing it after GitHub Enterprise and GitLab is a backstop.
    if host and candidate in hosts._allowed_bitbucket_server_hosts():
        return _bitbucket_server_ref(candidate, path)
    # Gerrit: the same allowlist-only recognition, for the same reason.
    if host and candidate in hosts._allowed_gerrit_hosts():
        return _gerrit_ref(candidate, path)

    # Jira: Atlassian Cloud (``*.atlassian.net``) is recognized automatically --
    # the suffix is Atlassian-operated, so it identifies the product the way
    # ``github.com`` does. Self-hosted Jira / Data Center requires an exact
    # entry in ``dashboard.jira_hosts``, the same allowlist discipline as
    # self-managed GitLab and checked AFTER it so a host an operator listed as
    # GitLab is never reinterpreted as Jira.
    is_cloud_jira = host.endswith(".atlassian.net") and len(host) > len(".atlassian.net")
    if host and (is_cloud_jira or candidate in hosts._allowed_jira_hosts()):
        return _jira_ref(candidate, path)

    # ServiceNow: the suffix is ServiceNow-operated, so it names the product the
    # way ``*.atlassian.net`` does. Which instance a read may reach is decided
    # by the stored credential's own instance (``servicenow``), not here.
    if is_servicenow_host(host) and parsed.port in (None, 443):
        return _servicenow_ref(host, path, parsed.query)

    # Registered providers are consulted LAST, so no edition plugin can reinterpret
    # a built-in host or an operator-allowlisted one, and the three built-in
    # grammars keep exactly the precedence they had. The scheme/userinfo/length
    # checks above have already run, so a plugin never sees an unvalidated URL.
    registered = plugins._parse_registered_source_url(raw_url)
    if registered is not None:
        return registered

    raise ValueError(
        "Only github.com pull requests and issues (or those on a GitHub Enterprise "
        "host listed in dashboard.github_hosts), gitlab.com merge requests and "
        "issues, merge requests or issues on a GitLab host listed in "
        "dashboard.gitlab_hosts, pull requests on a Bitbucket Server host listed "
        "in dashboard.bitbucket_server_hosts, changes on a Gerrit host listed in "
        "dashboard.gerrit_hosts, Jira issues on *.atlassian.net or a host "
        "listed in dashboard.jira_hosts, Linear issues on linear.app, and ServiceNow "
        "records on *.service-now.com are supported."
    )


def _require_change_ref(ref: SourceRef) -> SourceRef:
    """Refuse an issue ref at a pull-request-only entry point.

    Issues and pull/merge requests now come out of the same validator, so every
    pre-existing caller would otherwise accept an issue URL. That is not merely
    a wrong-shaped read: on GitHub the two namespaces share one number counter,
    so ``.../issues/58`` would be handed to ``gh pr view`` and answer about pull
    request 58 -- a different object -- and on either provider an
    owner-authenticated mutation (resolve, auto-merge, mark-ready) would be
    aimed at whatever change carries that number. Fail closed with a
    ``ValueError``, which every caller already maps to a 400.
    """
    if ref.kind != "change":
        raise ValueError("This URL points at an issue, not a pull request or merge request.")
    return ref


def _strip_git_suffix(repo: str) -> str:
    return repo[:-4] if repo.endswith(".git") else repo


def parse_repo_url(raw_url: str) -> RepoRef:
    """Validate and normalize a bare repository URL (no pull/issue number).

    Reuses the exact host, scheme, and allowlist guarantees of
    :func:`parse_source_url`: HTTPS only, no userinfo, and a host that is
    github.com, gitlab.com, or an operator-allowlisted GitHub Enterprise or
    self-managed GitLab instance (via :func:`ensure_gitlab_hosts_loaded`). Fails closed on every
    other host so browser input can never point a credential-bearing CLI at an
    arbitrary server. A pull/issue URL (extra path segments) is refused rather
    than silently truncated to its owner/repo root.
    """
    if not isinstance(raw_url, str) or not raw_url or len(raw_url) > contract._MAX_URL_LENGTH:
        raise ValueError("A repository URL is required.")
    parsed = urlparse(raw_url.strip())
    if parsed.scheme != "https" or parsed.username or parsed.password:
        raise ValueError("Only HTTPS repository URLs without userinfo are supported.")
    host = (parsed.hostname or "").lower().rstrip(".")
    path = parsed.path.rstrip("/")
    segments = [segment for segment in PurePosixPath(path).parts if segment not in ("", "/")]

    if host in {"github.com", "www.github.com"}:
        # A repo root is exactly /owner/repo. A pull/issue/tree URL carries more
        # segments and is not a repository root -- refuse it.
        if len(segments) != 2:
            raise ValueError("Expected a GitHub repository URL like https://github.com/owner/repo.")
        owner, repo = segments[0], _strip_git_suffix(segments[1])
        if owner in {".", ".."} or repo in {".", ".."} or not repo:
            raise ValueError("Invalid GitHub owner/repo path.")
        return RepoRef("github", "github.com", owner, repo)

    # gitlab.com and allowlisted self-managed GitLab are recognized as valid git
    # hosts so parsing succeeds, but contributor fetching is GitHub-only in v1
    # (fetch_app_contributors returns [] for a non-github provider). Only the
    # host is authorized here; the project path is not deeply validated.
    port = parsed.port
    candidate = f"{host}:{port}" if port and port != 443 else host
    if host and candidate in hosts._allowed_github_hosts():
        if len(segments) != 2:
            raise ValueError(
                "Expected a GitHub Enterprise repository URL like https://<host>/owner/repo."
            )
        owner, repo = segments[0], _strip_git_suffix(segments[1])
        if owner in {".", ".."} or repo in {".", ".."} or not repo:
            raise ValueError("Invalid GitHub owner/repo path.")
        return RepoRef("github", candidate, owner, repo)
    is_public_gitlab = host in {"gitlab.com", "www.gitlab.com"}
    if host and (is_public_gitlab or candidate in hosts._allowed_gitlab_hosts()):
        if len(segments) < 2:
            raise ValueError(
                "Expected a GitLab repository URL like https://gitlab.com/group/project."
            )
        gitlab_host = "gitlab.com" if is_public_gitlab else candidate
        # A relative URL root (``/gitlab``) is not part of the project path.
        root_segments = list(gitlab_url_root_segments(hosts._gitlab_url_root(gitlab_host)))
        if root_segments:
            if segments[: len(root_segments)] != root_segments:
                raise ValueError("Expected a GitLab repository URL under its URL root.")
            segments = segments[len(root_segments) :]
            if len(segments) < 2:
                raise ValueError(
                    "Expected a GitLab repository URL like https://gitlab.com/group/project."
                )
        owner = "/".join(segments[:-1])
        return RepoRef("gitlab", gitlab_host, owner, _strip_git_suffix(segments[-1]))

    raise ValueError(
        "Only github.com and gitlab.com (or a GitHub Enterprise host listed in "
        "dashboard.github_hosts, or a GitLab host listed in dashboard.gitlab_hosts) "
        "repository URLs are supported."
    )
