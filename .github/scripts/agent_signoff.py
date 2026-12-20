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

    marker          COMMENT_BODY (or stdin) AUTHOR REPO DEFAULT_BRANCH -> JSON {present, ok, on_behalf_of,
                                                                     grant_path, notice}
    grant-problems  the grant entry's text on stdin, LOGIN -> one problem per line
    render          ON_BEHALF_OF GRANT_PATH                 -> the hidden agent record line
    run-age         CREATED_AT                              -> `old` when the run cannot read
                                                               agent sign-off, else `current`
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
# Markdown code: a fence of three or more backticks or tildes at column 0, and an inline code
# span that is the only pair of backtick runs in its paragraph.
_FENCE_RE = re.compile(r"(`{3,}|~{3,})")
_BACKTICKS_RE = re.compile(r"`+")
# Anything that can move text between code and prose, or that this reader does not model: a
# character outside printable ASCII (Unicode spaces end lines differently), a lone carriage
# return, a backslash escape, any `<` that does not open an HTML comment (raw HTML, an
# autolink, a declaration), a line indented by a tab or four spaces (indented code, list
# content), and a fence run anywhere but at the start of its line.
_UNPLAIN_RE = re.compile(
    r"[^\x20-\x7e\n\t]|\\|<(?!!--)|^(?:\t| {4})[ \t]*\S|[^\n`~](?:`{3,}|~{3,})", re.MULTILINE
)
# Text beside a span that can open another inline context (a link, a table cell, a quote, HTML,
# an extended autolink, which runs through a backtick to the next space).
_SPAN_NEIGHBOUR_RE = re.compile(r"[<>\[\]|]|://|www\.", re.IGNORECASE)
# What may stand right before and right after a span: nothing, a space, or plain punctuation.
_SPAN_EDGE_BEFORE = (" ", "")
_SPAN_EDGE_AFTER = (" ", "", ".", ",", ";", ":", "!", "?", ")")
_GRANT_PATH = r"docs/decisions/[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\.md"
_GRANT_PATH_RE = re.compile(rf"\A{_GRANT_PATH}\Z")
_GRANT_URL_RE = re.compile(
    rf"https://github\.com/(?P<repo>[\w.-]+/[\w.-]+)/blob/(?P<ref>[\w./-]+?)/(?P<path>{_GRANT_PATH})"
)

# When agent sign-off reached the default branch. A re-run repeats a run at its own revision,
# and a lane or Sensitive Change run created before this ran a workflow that cannot read an
# agent sign-off. GitHub's run objects carry no workflow
# revision, so the run's created_at is the signal. Fixed, because the rollout happened once.
SIGNOFF_SINCE = "2026-12-19T11:18:41Z"
_TIMESTAMP_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")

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


def without_code(body: str) -> str:
    """``body`` with its Markdown fenced blocks and inline code spans taken out.

    A person who quotes the marker syntax in code shows it as text; it marks nothing. Every
    reader of a marker goes through this one function, so a marker in code is neither accepted
    nor refused. A span becomes the word ``code`` so a marker sharing a line with one still
    does not stand on a line of its own.

    Only the plainest Markdown is read, so a misread keeps text and fails toward refusing, never
    toward hiding a real marker. A body holding anything ``_UNPLAIN_RE`` names, or an HTML
    comment outside an inline span that runs past its line, is returned as it is. Otherwise only two shapes are code:

    - a fence opened at column 0, at the start of the body or after a blank line, and closed by
      a column-0 fence of the same character, at least as long, followed by nothing but spaces
      or tabs; a body with any other fence line is read whole;
    - an inline span that is the only pair of equal backtick runs in its paragraph, on one line,
      opened at the start of the line or after a space, closed before a space, plain
      punctuation or the end of the line, with none of ``< > [ ] |``, ``://`` or ``www.``
      anywhere else in that paragraph.

    shortcut: a marker quoted in any other shape is still refused, as on main; upgrade if a real
    record trips on one.
    """
    text = (body or "").replace("\r\n", "\n")
    if _UNPLAIN_RE.search(text):
        return body or ""
    lines = text.split("\n")
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        opened = _FENCE_RE.match(line)
        after_blank = i == 0 or not lines[i - 1].strip()
        # A backtick fence's info string holds no backtick; otherwise it is a code span.
        if opened and after_blank and not (opened[1][0] == "`" and "`" in line[opened.end() :]):
            close = _closing_fence(lines, i + 1, opened[1])
            if close is not None:
                # A word in its place, so text before and after the fence never joins up.
                kept.append("code")
                i = close + 1
                continue
        kept.append(line)
        i += 1
    # A fence line left over is one GitHub may pair differently (it interrupts a paragraph, or
    # sits where a comment may have ended), so the body is read whole.
    if any(_FENCE_RE.match(line) for line in kept):
        return body or ""
    out = _without_spans(kept)
    # An HTML comment left open past its line can end inside what looks like code, so a body
    # with one is read whole. Read after the spans go: a span is taken out only when no `<`
    # stands anywhere else in its paragraph, so its backtick opens before any comment could,
    # and a `<!--` inside it is code, as GitHub shows it.
    if any(_comment_open_after(line, False) for line in out):
        return body or ""
    return "\n".join(out)


def _closing_fence(lines: list[str], start: int, fence: str) -> int | None:
    """The index of the line that closes ``fence``, or None when nothing does."""
    for j in range(start, len(lines)):
        closing = _FENCE_RE.match(lines[j])
        if (
            closing
            and closing[1][0] == fence[0]
            and len(closing[1]) >= len(fence)
            and not lines[j][closing.end() :].strip(" \t")
        ):
            return j
    return None


def _without_spans(lines: list[str]) -> list[str]:
    """``lines`` with the one inline code span of each paragraph that holds only one taken out."""
    out: list[str] = []
    paragraph: list[str] = []
    for line in lines + [""]:
        if line.strip():
            paragraph.append(line)
            continue
        runs = [(n, m) for n, item in enumerate(paragraph) for m in _BACKTICKS_RE.finditer(item)]
        if len(runs) == 2 and runs[0][0] == runs[1][0] and runs[0][1][0] == runs[1][1][0]:
            n, (first, second) = runs[0][0], (runs[0][1], runs[1][1])
            item = paragraph[n]
            # The whole paragraph but the span: a table row, a link or a comment on any of its
            # lines can put the two backticks in separate contexts.
            beside = "\n".join(
                paragraph[:n] + [item[: first.start()] + item[second.end() :]] + paragraph[n + 1 :]
            )
            before = item[first.start() - 1 : first.start()]
            after = item[second.end() : second.end() + 1]
            if (
                not _SPAN_NEIGHBOUR_RE.search(beside)
                and before in _SPAN_EDGE_BEFORE
                and after in _SPAN_EDGE_AFTER
            ):
                paragraph[n] = item[: first.start()] + "code" + item[second.end() :]
        out.extend(paragraph)
        out.append(line)
        paragraph = []
    return out[:-1]


def _comment_open_after(line: str, open_: bool) -> bool:
    """Whether an HTML comment is still open at the end of ``line``."""
    pos = 0
    while True:
        found = line.find("-->" if open_ else "<!--", pos)
        if found < 0:
            return open_
        pos = found + (3 if open_ else 4)
        open_ = not open_


def _looks_marked(text: str) -> bool:
    return bool(_LOOSE_MARKER_RE.search(text) or _LOOSE_VISIBLE_RE.search(text))


def has_marker(body: str) -> bool:
    """True when ``body`` carries anything that looks like an agent sign-off outside code.

    Deliberately loose (any case, any spacing, inline or on its own line, the hidden marker or
    the visible line): a near-miss must be judged and refused, never read as a person's record.
    """
    return _looks_marked(without_code(body))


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

    ``present`` is False only when ``has_marker`` finds nothing: a person's own record. Both
    read ``body`` through ``without_code``, so a marker quoted in code is neither.
    Otherwise ``ok`` says whether there is exactly one marker, on a line of its own, well
    formed, naming ``author``, with exactly one visible attribution line outside any HTML
    comment, linking a grant entry on ``default_branch`` of ``repo``. The grant's text is the
    caller's to read and judge with ``grant_problems``.
    """
    body = without_code(body)
    lines = _lines(body)
    marked = [line for line in lines if line.startswith(MARKER_PREFIX)]
    result = {
        "present": _looks_marked(body),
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


def run_predates_signoff(created_at: str) -> bool:
    """True when a run created at ``created_at`` cannot read an agent sign-off.

    A value that is not a GitHub UTC timestamp counts as old: an unknown revision is never
    assumed to read the record. shortcut: a pull request into a branch cut before the rollout
    runs that branch's workflows however late it starts, and is judged as on main (a re-run
    refuses a valid grant, a lane note says "Human judgment"); upgrade to reading the run's
    workflow file if a release backport needs agent sign-off.
    """
    if not _TIMESTAMP_RE.match(created_at or ""):
        return True
    return created_at < SIGNOFF_SINCE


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
                    # A body too large for one environment entry comes on stdin instead.
                    (
                        os.environ["COMMENT_BODY"]
                        if "COMMENT_BODY" in os.environ
                        else sys.stdin.read()
                    ),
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
    if command == "run-age":
        print("old" if run_predates_signoff(env("CREATED_AT", "")) else "current")
        return 0
    if command == "render":
        try:
            print(render_record(env("ON_BEHALF_OF", ""), env("GRANT_PATH", "")))
        except ValueError as exc:
            print(f"render: {exc}", file=sys.stderr)
            return 2
        return 0
    print("usage: agent_signoff.py marker|grant-problems|render|run-age", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
