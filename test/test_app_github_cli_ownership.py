"""The app's pull request writes through ``ctx.github_cli`` reach only its own pull requests.

What is pinned: the three commands (open, mark ready, re-request review) refuse with no
approved ``branches <prefix>*`` entry; an open's body names a head branch under the
prefix in the same repository and a base outside it; mark ready and re-request review
run only after the gateway's own read of the pull request shows a head branch under the
prefix in the pull request's own repository; a prefix trick, a fork head or a failed read
refuses; an app with an approved prefix edits only its own pull requests the same way;
and every refusal is one denial row while the read and the write are audited under the
write's command id.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

import pytest

from kiro_crew import github_runner
from kiro_crew.apps import github_cli_commands as catalog
from kiro_crew.apps import github_cli_ownership as own
from kiro_crew.apps import github_cli_sdk as gh_sdk
from kiro_crew.apps import host_exec_grants, manager
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.permissions import format_permissions_summary

APP = "factory-app"
PREFIX_ENTRY = "branches factory/*"
DECLARED = [own.OPEN_PULL, own.MARK_READY, own.REQUEST_REVIEW, PREFIX_ENTRY]
_FAKE_GH = os.path.abspath(os.path.join(os.sep, "opt", "gh", "bin", "gh"))

OPEN_ARGS = ["api", "--method", "POST", "repos/o/r/pulls", "--input", "-"]
REVIEW_ARGS = [
    "api",
    "--method",
    "POST",
    "repos/o/r/pulls/7/requested_reviewers",
    "--input",
    "-",
]
READY_ARGS = ["api", "graphql", "-f", "query=" + catalog._MARK_READY, "-F", "pr=PR_kwDOAbc"]
EDIT_PULL = "PATCH repos/{owner}/{repo}/pulls/{number}"
EDIT_ARGS = ["api", "--method", "PATCH", "repos/o/r/pulls/7", "--input", "-"]


def _body(**fields: Any) -> str:
    return json.dumps({"title": "t", "head": "factory/issue-1", "base": "main", **fields})


def _pull(head_ref: str = "factory/issue-1", head_repo: Any = "o/r", base_repo: str = "o/r"):
    return json.dumps({"head_ref": head_ref, "head_repo": head_repo, "base_repo": base_repo})


# ── the rule ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "ref, owned",
    [
        ("factory/issue-1", True),
        ("factory/a/b.c_d-e", True),
        ("factory/", False),
        ("factory", False),
        ("factory-evil/x", False),
        ("factoryx/y", False),
        ("Factory/x", False),
        ("FACTORY/x", False),
        ("factory/../main", False),
        ("factory/x/..", False),
        ("factory//x", False),
        ("factory/.x", False),
        ("factory/x.lock", False),
        ("factory/x.", False),
        ("factory/x/", False),
        ("owner:factory/x", False),
        ("factory/x@{1}", False),
        ("factory/x y", False),
        ("factory/x\n", False),
        ("factory/" + "x" * 300, False),
        ("other/factory/x", False),
        ("refs/heads/factory/x", False),
        (7, False),
        (None, False),
    ],
)
def test_a_branch_is_owned_only_under_the_exact_prefix(ref: Any, owned: bool) -> None:
    assert own.owned_branch(ref, "factory/") is owned


def test_no_prefix_owns_nothing() -> None:
    assert own.owned_branch("factory/x", "") is False


@pytest.mark.parametrize(
    "entries, prefix",
    [
        ([PREFIX_ENTRY], "factory/"),
        (["branches team/factory/*"], "team/factory/"),
        ([own.OPEN_PULL], ""),
        ([], ""),
    ],
)
def test_the_approved_prefix_is_the_one_entry(entries: list[str], prefix: str) -> None:
    assert own.approved_branch_prefix(entries) == prefix


@pytest.mark.parametrize(
    "value",
    [
        "branches Factory/*",
        "branches factory*",
        "branches factory",
        "branches ../*",
        "branches fac.tory/*",
        "branches /factory/*",
        "branches factory//*",
        "branches a/b/c/d/e/*",
        "branches  factory/*",
        "branches factory/*x",
        "branches refs/*",
        "branches refs/heads/*",
        "branches heads/*",
        "branches tags/*",
    ],
)
def test_a_malformed_prefix_entry_declares_nothing(value: str) -> None:
    assert catalog.branch_prefix_of(value) == ""
    assert catalog.declared_commands([value]) == []


def test_two_prefix_entries_declare_neither() -> None:
    declared = catalog.declared_commands([own.OPEN_PULL, PREFIX_ENTRY, "branches other/*"])
    assert declared == [own.OPEN_PULL]


def test_the_prefix_entry_is_kept_after_the_commands() -> None:
    assert catalog.declared_commands([PREFIX_ENTRY, own.OPEN_PULL, PREFIX_ENTRY]) == [
        own.OPEN_PULL,
        PREFIX_ENTRY,
    ]


def _match(args: list[str]) -> catalog.GhMatch:
    matched = catalog.match(args, catalog.COMMAND_IDS)
    assert matched is not None, args
    return matched


class _Reader:
    def __init__(self, answer: tuple[int, str] | None) -> None:
        self.answer = answer
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> tuple[int, str] | None:
        self.calls.append(argv)
        return self.answer


@pytest.mark.parametrize("args", [OPEN_ARGS, REVIEW_ARGS, READY_ARGS])
def test_no_prefix_refuses_every_pull_request_write(args: list[str]) -> None:
    reader = _Reader((0, _pull()))
    assert own.ownership_refusal(_match(args), _body(), "", reader) == own.BRANCH_PREFIX_MISSING
    assert reader.calls == []


def test_a_command_outside_the_set_is_not_this_checks_to_refuse() -> None:
    matched = _match(["api", "user", "--jq", ".login"])
    assert own.ownership_refusal(matched, None, "", _Reader(None)) == ""


@pytest.mark.parametrize(
    "body, refused",
    [
        (_body(), ""),
        (_body(draft=True), ""),
        (_body(maintainer_can_modify=False, body="text"), ""),
        (_body(head="feature/x"), own.BRANCH_NOT_OWNED),
        (_body(head="factory-evil/x"), own.BRANCH_NOT_OWNED),
        (_body(head="factory/../main"), own.BRANCH_NOT_OWNED),
        (_body(head="Factory/x"), own.BRANCH_NOT_OWNED),
        (_body(head="someone:factory/x"), own.BRANCH_NOT_OWNED),
        (_body(head_repo="someone/r"), own.BRANCH_NOT_OWNED),
        (_body(issue=5), own.BRANCH_NOT_OWNED),
        (_body(base="factory/other"), own.BRANCH_NOT_OWNED),
        (_body(base=""), own.BRANCH_NOT_OWNED),
        (_body(base=None), own.BRANCH_NOT_OWNED),
        (_body(base="refs/heads/factory/x"), own.BRANCH_NOT_OWNED),
        (_body(base="main/../factory/x"), own.BRANCH_NOT_OWNED),
        (_body(head="refs/heads/factory/x"), own.BRANCH_NOT_OWNED),
        ('{"title":"t","head":"main","head":"factory/x","base":"main"}', own.BRANCH_NOT_OWNED),
        ('{"title":"t","head":"factory/x","base":"factory/y","base":"main"}', own.BRANCH_NOT_OWNED),
        (json.dumps({"head": "factory/x"}), own.BRANCH_NOT_OWNED),
        (json.dumps([_body()]), own.BRANCH_NOT_OWNED),
        ("not json", own.BRANCH_NOT_OWNED),
        ("", own.BRANCH_NOT_OWNED),
    ],
)
def test_an_open_names_a_head_under_the_prefix_and_a_base_outside_it(
    body: str, refused: str
) -> None:
    reader = _Reader(None)
    assert own.ownership_refusal(_match(OPEN_ARGS), body, "factory/", reader) == refused
    assert reader.calls == []


@pytest.mark.parametrize(
    "answer, refused",
    [
        ((0, _pull()), ""),
        ((0, _pull(head_repo="O/R", base_repo="o/R")), ""),
        ((0, _pull(head_ref="feature/x")), own.BRANCH_NOT_OWNED),
        ((0, _pull(head_ref="factory-evil/x")), own.BRANCH_NOT_OWNED),
        ((0, _pull(head_repo="someone/r")), own.BRANCH_NOT_OWNED),
        ((0, _pull(head_repo=None)), own.BRANCH_NOT_OWNED),
        ((0, _pull(base_repo="other/repo", head_repo="other/repo")), own.BRANCH_NOT_OWNED),
        ((0, "null"), own.OWNERSHIP_UNVERIFIED),
        (
            (0, '{"head_ref":"main","head_ref":"factory/x","head_repo":"o/r","base_repo":"o/r"}'),
            own.OWNERSHIP_UNVERIFIED,
        ),
        ((0, "not json"), own.OWNERSHIP_UNVERIFIED),
        ((1, _pull()), own.OWNERSHIP_UNVERIFIED),
        (None, own.OWNERSHIP_UNVERIFIED),
    ],
)
def test_a_re_request_runs_only_on_a_pull_request_the_gateway_read_as_owned(
    answer: tuple[int, str] | None, refused: str
) -> None:
    reader = _Reader(answer)
    assert own.ownership_refusal(_match(REVIEW_ARGS), "{}", "factory/", reader) == refused
    assert reader.calls == [["api", "repos/o/r/pulls/7", "--jq", own._REST_OWNER_JQ]]


@pytest.mark.parametrize(
    "answer, refused",
    [
        ((0, _pull()), ""),
        ((0, _pull(head_ref="main")), own.BRANCH_NOT_OWNED),
        ((0, _pull(head_repo="fork/r")), own.BRANCH_NOT_OWNED),
        (
            (0, json.dumps({"head_ref": None, "head_repo": None, "base_repo": None})),
            own.BRANCH_NOT_OWNED,
        ),
        ((2, ""), own.OWNERSHIP_UNVERIFIED),
    ],
)
def test_a_mark_ready_reads_the_node_it_was_given(
    answer: tuple[int, str] | None, refused: str
) -> None:
    reader = _Reader(answer)
    assert own.ownership_refusal(_match(READY_ARGS), None, "factory/", reader) == refused
    [argv] = reader.calls
    assert argv[:4] == ["api", "graphql", "-f", "query=" + own._NODE_OWNER_QUERY]
    assert argv[4:6] == ["-F", "pr=PR_kwDOAbc"]


def test_a_mark_ready_naming_two_nodes_is_not_read() -> None:
    args = [*READY_ARGS, "-F", "pr=PR_other"]
    reader = _Reader((0, _pull()))
    assert own.ownership_refusal(_match(args), None, "factory/", reader) == (
        own.OWNERSHIP_UNVERIFIED
    )
    assert reader.calls == []


# ── through ctx.github_cli ─────────────────────────────────────────────────


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    class _Rows:
        def __init__(self) -> None:
            self.rows: list[dict[str, Any]] = []

        def log_api_access(self, **kwargs: Any) -> None:
            self.rows.append(kwargs)

    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, Any]:
    state: dict[str, Any] = {"declared": list(DECLARED), "approved": None}

    def _manifest(name: str) -> AppManifest | None:
        if name != APP:
            return None
        return AppManifest.from_dict(
            {"name": APP, "version": "1.0.0", "permissions": {"githubCli": state["declared"]}}
        )

    def _staged(name: str, family: str, read_declared: Any) -> list[str]:
        declared = list(read_declared() or [])
        approved = state["approved"]
        return declared if approved is None else [e for e in declared if e in approved]

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(manager, "staged_app_grants", _staged)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.source_providers.hosts.github_hosts_blocking", lambda: frozenset()
    )
    return state


@pytest.fixture()
def gh(monkeypatch) -> dict[str, Any]:
    """A recording ``gh``: the ownership read answers ``state["pull"]``, a write ``{}``."""
    state: dict[str, Any] = {"pull": _pull(), "read_rc": 0, "calls": []}
    monkeypatch.setattr(github_runner, "resolve_gh", lambda **_: _FAKE_GH)

    def _run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        state["calls"].append(list(argv))
        if "--jq" in argv and argv[-1] in (own._REST_OWNER_JQ, own._NODE_OWNER_JQ):
            return subprocess.CompletedProcess(
                argv, state["read_rc"], stdout=state["pull"].encode(), stderr=b""
            )
        return subprocess.CompletedProcess(argv, 0, stdout=b"{}", stderr=b"")

    monkeypatch.setattr(github_runner.subprocess, "run", _run)
    return state


def _sdk() -> gh_sdk.GithubCliSDK:
    return gh_sdk.GithubCliSDK(APP)


def test_an_open_on_the_apps_own_branch_runs_once(granted, rows, gh) -> None:
    result = _sdk().run(OPEN_ARGS, input_text=_body(draft=True))
    assert result.ok and result.command == own.OPEN_PULL
    assert gh["calls"] == [[_FAKE_GH, *OPEN_ARGS]]


def test_an_open_off_the_prefix_runs_nothing_and_is_one_denial(granted, rows, gh) -> None:
    result = _sdk().run(OPEN_ARGS, input_text=_body(head="main-copy"))
    assert (result.refused, result.command) == (own.BRANCH_NOT_OWNED, own.OPEN_PULL)
    assert gh["calls"] == []
    assert [(r["outcome"], r["error"], r["resources"]) for r in rows] == [
        ("denied", own.BRANCH_NOT_OWNED, own.OPEN_PULL)
    ]


def test_a_prefix_the_owner_has_not_approved_refuses(granted, rows, gh) -> None:
    granted["approved"] = [own.OPEN_PULL, own.MARK_READY, own.REQUEST_REVIEW]
    for args, text in ((OPEN_ARGS, _body()), (REVIEW_ARGS, "{}"), (READY_ARGS, None)):
        assert _sdk().run(args, input_text=text).refused == own.BRANCH_PREFIX_MISSING
    assert gh["calls"] == []
    assert _sdk().commands() == (own.OPEN_PULL, own.MARK_READY, own.REQUEST_REVIEW)


def test_no_prefix_declared_refuses(granted, rows, gh) -> None:
    granted["declared"] = [own.OPEN_PULL]
    assert _sdk().run(OPEN_ARGS, input_text=_body()).refused == own.BRANCH_PREFIX_MISSING
    assert gh["calls"] == []


def test_a_re_request_reads_the_pull_request_first(granted, rows, gh) -> None:
    result = _sdk().run(REVIEW_ARGS, input_text='{"reviewers": ["octocat"]}')
    assert result.ok and result.command == own.REQUEST_REVIEW
    assert gh["calls"] == [
        [_FAKE_GH, "api", "repos/o/r/pulls/7", "--jq", own._REST_OWNER_JQ],
        [_FAKE_GH, *REVIEW_ARGS],
    ]
    targets = [r["resources"] for r in rows if r.get("outcome") == "invoked"]
    assert targets == [
        f"{own.REQUEST_REVIEW} ownership read host=github.com",
        f"{own.REQUEST_REVIEW} host=github.com",
    ]


@pytest.mark.parametrize(
    "pull, rc, refused",
    [
        (_pull(head_repo="fork/r"), 0, own.BRANCH_NOT_OWNED),
        (_pull(head_ref="someone-else/x"), 0, own.BRANCH_NOT_OWNED),
        (_pull(), 1, own.OWNERSHIP_UNVERIFIED),
    ],
)
def test_someone_elses_pull_request_is_read_and_left_alone(
    granted, rows, gh, pull, rc, refused
) -> None:
    gh.update(pull=pull, read_rc=rc)
    for args, text in ((READY_ARGS, None), (REVIEW_ARGS, "{}")):
        gh["calls"].clear()
        result = _sdk().run(args, input_text=text)
        assert result.refused == refused
        assert len(gh["calls"]) == 1 and "--jq" in gh["calls"][0]
    assert [r["error"] for r in rows if r.get("outcome") == "denied"] == [refused, refused]


@pytest.mark.parametrize(
    "pull, refused",
    [
        (_pull(), ""),
        (_pull(head_ref="someone-else/x"), own.BRANCH_NOT_OWNED),
        (_pull(head_repo="fork/r"), own.BRANCH_NOT_OWNED),
    ],
)
def test_an_app_that_owns_branches_edits_only_its_own_pull_requests(
    granted, rows, gh, pull, refused
) -> None:
    granted["declared"] = [*DECLARED, EDIT_PULL]
    gh["pull"] = pull
    result = _sdk().run(EDIT_ARGS, input_text='{"title": "t"}')
    assert (result.refused, result.command) == (refused, EDIT_PULL)
    read = [_FAKE_GH, "api", "repos/o/r/pulls/7", "--jq", own._REST_OWNER_JQ]
    writes = [] if refused else [[_FAKE_GH, *EDIT_ARGS]]
    assert gh["calls"] == [read, *writes]


def _host_unlisted(monkeypatch, _granted: dict[str, Any]) -> None:
    monkeypatch.setattr(gh_sdk, "_listed_hosts", lambda: frozenset())


def _app_off(monkeypatch, _granted: dict[str, Any]) -> None:
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: False)


def _approved(*entries: str) -> Any:
    return lambda _monkeypatch, granted: granted.update(approved=list(entries))


def _other_prefix(_monkeypatch, granted: dict[str, Any]) -> None:
    granted["declared"] = [e for e in granted["declared"] if e != PREFIX_ENTRY]
    granted["declared"].append("branches elsewhere/*")


@pytest.mark.parametrize(
    "take, refused",
    [
        (_approved(PREFIX_ENTRY), gh_sdk.COMMAND_NOT_APPROVED),
        (_approved(own.REQUEST_REVIEW, own.MARK_READY, EDIT_PULL), None),
        (_other_prefix, own.OWNERSHIP_UNVERIFIED),
        (_host_unlisted, gh_sdk.HOST_NOT_ALLOWED),
        (_app_off, gh_sdk.NOT_ENABLED),
    ],
    ids=["command", "prefix", "other prefix", "host", "app off"],
)
def test_a_write_whose_approval_went_during_the_ownership_read_is_not_sent(
    granted, rows, gh, monkeypatch, take, refused
) -> None:
    granted["declared"] = [*DECLARED, EDIT_PULL]
    kept = dict(granted)
    fake = github_runner.subprocess.run
    for args, text, command in (
        (REVIEW_ARGS, "{}", own.REQUEST_REVIEW),
        (READY_ARGS, None, own.MARK_READY),
        (EDIT_ARGS, "{}", EDIT_PULL),
    ):
        gh["calls"].clear()
        rows.clear()
        with monkeypatch.context() as during:

            def _read_then_taken(argv: list[str], **kwargs: Any) -> Any:
                answer = fake(argv, **kwargs)
                take(during, granted)
                return answer

            during.setattr(github_runner.subprocess, "run", _read_then_taken)
            result = _sdk().run(args, input_text=text)
        granted.clear()
        granted.update(kept)
        if refused is None and command == EDIT_PULL:
            # With no prefix the App's edits are not held to its own branches.
            assert result.ok
            continue
        assert result.refused == (refused or own.BRANCH_PREFIX_MISSING)
        assert len(gh["calls"]) == 1 and "--jq" in gh["calls"][0]
        assert [r["error"] for r in rows if r.get("outcome") == "denied"] == [result.refused]


def test_the_install_summary_lists_the_prefix_with_the_commands() -> None:
    manifest = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"githubCli": DECLARED}}
    )
    summary = format_permissions_summary(manifest)
    assert PREFIX_ENTRY in summary and own.OPEN_PULL in summary


def test_an_update_that_changes_the_prefix_holds_it(granted) -> None:
    granted["approved"] = [own.OPEN_PULL, "branches old/*"]
    row = catalog.github_cli_grant_row(APP, {"permissions": {"githubCli": DECLARED}})
    assert row["githubCliGrant"]["approved"] == [own.OPEN_PULL]
    assert PREFIX_ENTRY in row["githubCliGrant"]["staged"]
