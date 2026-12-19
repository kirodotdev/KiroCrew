#!/usr/bin/env python3
"""agent_signoff.py -- the one definition of an agent sign-off and the grant it rests on.

Two gates record a decision a person is accountable for: an ``/ai-review override``
(``ai-review-human-override.yml``) and a Sensitive Change review record
(``sensitive_change_review.py``). An AI agent may post either from its owner's own account, but
only as a labelled agent sign-off, so the record never says the owner did it in person. The
comment carries, on lines of their own:

    <!-- agent-signoff on_behalf_of=<owner-login> grant=<link to the owner's grant entry> -->
    Agent sign-off on behalf of @<owner-login>.

``on_behalf_of`` must be the comment's own author. The grant is a decision entry on the default
branch, ``https://github.com/<owner>/<repo>/blob/<default-branch>/docs/decisions/<entry>.md``,
whose text holds the line ``Agent sign-off grant: @<owner-login>``. Decision entries are
immutable and land through review, so the owner's standing permission is on record before any
agent uses it.

A comment with no marker is a person's own record and is judged exactly as before. A comment
whose marker is malformed, names someone else, or cites no valid grant is refused: it is never
read as a person's record.

This module only reads text it is given. Every read of GitHub or of the grant file is the
caller's. Stdlib only: the override handler fetches it from the default branch into a bare
runner.

Command line (input from the environment or stdin, output on stdout):

    marker          COMMENT_BODY AUTHOR REPO DEFAULT_BRANCH -> JSON {present, ok, on_behalf_of,
                                                                     grant_path, notice}
    grant-problems  the grant entry's text on stdin, LOGIN -> one problem per line
    render          ON_BEHALF_OF GRANT_PATH                 -> the hidden agent record line
"""

from __future__ import annotations

import json
import os
import re
import sys

MARKER_PREFIX = "<!-- agent-signoff"
GRANT_LINE = "Agent sign-off grant:"
_LOGIN = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_LOGIN_RE = re.compile(rf"\A{_LOGIN}\Z")
_MARKER_RE = re.compile(
    rf"<!-- agent-signoff on_behalf_of=(?P<login>{_LOGIN}) grant=(?P<url>\S+) -->"
)
_VISIBLE_RE = re.compile(rf"Agent sign-off on behalf of @(?P<login>{_LOGIN})\.?")
# Presence is judged loosely so a near-miss is refused instead of passing as a person's record.
_LOOSE_MARKER_RE = re.compile(r"<!--\s*agent[\s_-]*sign[\s_-]*off", re.IGNORECASE)
# The visible line counts as a mark only when it names an account, so a person's prose that
# merely mentions agent sign-off stays a person's record.
_LOOSE_VISIBLE_RE = re.compile(r"agent[\s_-]*sign[\s_-]*off\s+on\s+behalf\s+of\s+@", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
_GRANT_PATH = r"docs/decisions/[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\.md"
_GRANT_PATH_RE = re.compile(rf"\A{_GRANT_PATH}\Z")
_GRANT_URL_RE = re.compile(
    rf"https://github\.com/(?P<repo>[\w.-]+/[\w.-]+)/blob/(?P<ref>[\w./-]+?)/(?P<path>{_GRANT_PATH})"
)

REFUSED = "Agent sign-off not recorded:"
USAGE = (
    "An agent sign-off carries, on lines of their own, "
    "`<!-- agent-signoff on_behalf_of=<your-login> grant=<link> -->` and "
    "`Agent sign-off on behalf of @<your-login>.`, where the link is your grant entry under "
    "docs/decisions/ on the default branch. See docs/ci/ci-and-reviews.md#agent-sign-off."
)


def _lines(body: str) -> list[str]:
    # A comment posted from Windows or through some clients ends its lines in CRLF.
    return [line.rstrip("\r").strip() for line in (body or "").split("\n")]


def has_marker(body: str) -> bool:
    """True when ``body`` carries anything that looks like an agent sign-off, anywhere.

    Deliberately loose (any case, any spacing, inline or on its own line, the hidden marker or
    the visible line): a near-miss must be judged and refused, never read as a person's record.
    """
    return bool(_LOOSE_MARKER_RE.search(body or "") or _LOOSE_VISIBLE_RE.search(body or ""))


def without_signoff_lines(body: str) -> str:
    """``body`` as a reader sees it, with every agent sign-off line removed.

    HTML comments go first, the same normalization ``parse_marker`` uses to find the visible
    line, so an attribution split by a comment cannot leave a fragment behind to fill a field.
    """
    kept = [
        line
        for line in _HTML_COMMENT_RE.sub("", body or "").split("\n")
        if not (_LOOSE_MARKER_RE.search(line) or _LOOSE_VISIBLE_RE.search(line))
    ]
    return "\n".join(kept)


def _visible_lines(body: str) -> list[str]:
    """The lines a reader sees: HTML comments removed, including ones that span lines."""
    return _lines(_HTML_COMMENT_RE.sub("", body or ""))


def parse_marker(body: str, author: str, repo: str, default_branch: str) -> dict:
    """Read the agent sign-off marker of ``body``.

    ``present`` is False only when ``has_marker`` finds nothing: a person's own record.
    Otherwise ``ok`` says whether there is exactly one marker, on a line of its own, well
    formed, naming ``author``, with exactly one visible attribution line outside any HTML
    comment, linking a grant entry on ``default_branch`` of ``repo``. The grant's text is the
    caller's to read and judge with ``grant_problems``.
    """
    lines = _lines(body)
    marked = [line for line in lines if line.startswith(MARKER_PREFIX)]
    result = {
        "present": has_marker(body),
        "ok": False,
        "on_behalf_of": "",
        "grant_path": "",
        "notice": "",
    }
    if not result["present"]:
        return result

    def refuse(why: str) -> dict:
        result["notice"] = f"{REFUSED} {why} {USAGE}"
        return result

    if len(_LOOSE_MARKER_RE.findall(body or "")) > 1:
        return refuse("the comment carries more than one agent sign-off marker.")
    if len(marked) != 1:
        return refuse("the agent sign-off marker must stand on a line of its own, spelled exactly.")
    match = _MARKER_RE.fullmatch(marked[0])
    if match is None:
        return refuse("the agent sign-off marker is malformed.")
    login = match["login"]
    if login.lower() != (author or "").lower():
        return refuse(
            f"the marker says it is on behalf of @{login}, but @{author} posted it; an agent "
            "signs only for the account it posts from."
        )
    shown = [line for line in _visible_lines(body) if _LOOSE_VISIBLE_RE.search(line)]
    visible = [m for m in (_VISIBLE_RE.fullmatch(line) for line in shown) if m]
    if len(shown) != 1 or len(visible) != 1 or visible[0]["login"].lower() != login.lower():
        return refuse(f"the comment needs one visible line `Agent sign-off on behalf of @{login}.`")
    url = _GRANT_URL_RE.fullmatch(match["url"])
    if url is None:
        return refuse(f"`{match['url']}` is not a link to an entry under docs/decisions/.")
    if url["repo"].lower() != (repo or "").lower() or url["ref"] != default_branch:
        return refuse(
            f"the grant must be an entry on `{default_branch}` of {repo}, not on "
            f"`{url['ref']}` of {url['repo']}."
        )
    result.update(ok=True, on_behalf_of=login, grant_path=url["path"])
    return result


def grant_problems(entry_text: str, login: str) -> list[str]:
    """Why ``entry_text`` does not grant agent sign-off for ``login``. Empty means it does."""
    want = f"{GRANT_LINE} @{login}".lower()
    for line in _lines(entry_text):
        if line.lower() == want:
            return []
    return [f"the grant entry has no line `{GRANT_LINE} @{login}`"]


def render_record(on_behalf_of: str, grant_path: str) -> str:
    """The hidden agent line of the bot comment. Every field is checked, never free text."""
    if not _LOGIN_RE.match(on_behalf_of or ""):
        raise ValueError(f"not a login: {on_behalf_of!r}")
    if not _GRANT_PATH_RE.match(grant_path or ""):
        raise ValueError(f"not a grant entry path: {grant_path!r}")
    return f"<!-- ai-review-agent-signoff on_behalf_of={on_behalf_of} grant={grant_path} -->"


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    env = os.environ.get
    if command == "marker":
        print(
            json.dumps(
                parse_marker(
                    env("COMMENT_BODY", ""),
                    env("AUTHOR", ""),
                    env("REPO", ""),
                    env("DEFAULT_BRANCH", ""),
                )
            )
        )
        return 0
    if command == "grant-problems":
        for problem in grant_problems(sys.stdin.read(), env("LOGIN", "")):
            print(problem)
        return 0
    if command == "render":
        try:
            print(render_record(env("ON_BEHALF_OF", ""), env("GRANT_PATH", "")))
        except ValueError as exc:
            print(f"render: {exc}", file=sys.stderr)
            return 2
        return 0
    print("usage: agent_signoff.py marker|grant-problems|render", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
