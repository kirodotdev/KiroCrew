"""A pull-request URL copied with a comment anchor or a query string still names the PR.

``…/pull/4411`` and ``…/pull/4411/files`` are read as a forge reference, so they find
every session that names pull request 4411 (its sigil form, ``pr 4411``, its URL). The
link GitHub's "Copy link" gives for a comment ends in ``#issuecomment-…`` or
``#discussion_r…``, and a diff view adds ``?w=1``. Those must find the same sessions,
not only a session that quotes the exact anchor.
"""

from __future__ import annotations

import pytest
from named_cases_helpers import named_cases

from kiro_crew import history
from kiro_crew.history import ConversationLog

_URL = "https://github.com/kirodotdev/KiroCrew/pull/4411"
_MR_URL = "https://gitlab.com/grp/proj/-/merge_requests/12"


def _corpus(tmp_path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path)
    log.append("url_only", "assistant", f"opened {_URL} for app sync")
    log.append("hash_form", "assistant", "babysitting PR #4411 to green")
    log.append("prose_form", "assistant", "rebased pr 4411 onto main")
    log.append("longer_number", "assistant", "opened /pull/44110 as a follow-up")
    return log


_ANCHORED = named_cases(
    "test_a_pr_url_with_an_anchor_finds_every_spelling",
    "query",
    [
        f"{_URL}#issuecomment-2471185",
        f"{_URL}#discussion_r1849923",
        f"{_URL}?w=1",
        "https://github.com/kirodotdev/KiroCrew/issues/4411#issuecomment-1",
        f"{_URL}#pullrequestreview-99",
    ],
    ids=["comment", "review-thread", "query-string", "issue-comment", "review"],
)


@pytest.mark.parametrize(
    "query",
    [
        *_ANCHORED,
        *named_cases(
            "test_the_forms_that_already_named_the_pr_still_do",
            "query",
            [_URL, f"{_URL}/files", f"{_URL}/files#diff-7b3c", f"({_URL})"],
            ids=["plain", "path-tail", "path-then-anchor", "closing-paren"],
        ),
    ],
)
def test_every_form_of_the_pr_url_finds_every_spelling(tmp_path, query):
    log = _corpus(tmp_path)

    keys = {s["key"] for s in log.search_sessions(query, 10)}

    assert keys == {"url_only", "hash_form", "prose_form"}, query


def test_a_gitlab_note_link_finds_every_spelling_of_the_merge_request(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("mr_url", "assistant", f"opened {_MR_URL} for review")
    log.append("bang_form", "assistant", "rebased !12 onto main")
    log.append("prose_form", "assistant", "merge request 12 is green")
    log.append("github_family", "assistant", "#12 is a GitHub issue")
    log.append("longer_number", "assistant", "rebased !120 as well")

    keys = {s["key"] for s in log.search_sessions(f"{_MR_URL}#note_5", 10)}

    assert keys == {"mr_url", "bang_form", "prose_form"}


@pytest.mark.parametrize(
    ("token", "number", "merge", "repo"),
    [
        (f"{_URL}#issuecomment-1", "4411", False, "kirodotdev/kirocrew"),
        (f"{_URL}?w=1", "4411", False, "kirodotdev/kirocrew"),
        (f"{_MR_URL}#note_5", "12", True, "grp/proj"),
        (f"{_URL}?back=/o/r/issues/9", "4411", False, "kirodotdev/kirocrew"),
        (f"{_URL}#see-/o/r/issues/9", "4411", False, "kirodotdev/kirocrew"),
    ],
)
def test_an_anchored_url_reads_as_the_item_and_its_repo(token, number, merge, repo):
    ref = history._parse_forge_ref(token.casefold(), ())

    assert ref is not None
    assert (ref.number, ref.merge_request, ref.repo) == (number, merge, repo)


@pytest.mark.parametrize(
    "token",
    [f"{_URL}#issuecomment-1\n", f"{_URL}?w=1\n", "https://github.com/o/r/pull/44a#x"],
)
def test_an_anchored_url_is_still_judged_whole(token):
    assert history._parse_forge_ref(token.casefold(), ()) is None
