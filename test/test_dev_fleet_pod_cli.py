"""``pod_cli``: Dev Fleet's reads of pod state through the ``kirocrew pod`` CLI.

No real CLI runs. ``runtime._run_cmd`` is replaced with a recorder that answers each
``pod`` verb, so each test sees the exact argv a reader hands the CLI and what each kind
of failure becomes: a refusal or a run with no answer is raised, never read as "no pods".
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from test_dev_fleet_app_context import _fleet_with

from kiro_crew.apps.builtins.dev_fleet import fleet_state, pod_cli, repository, runtime
from kiro_crew.testing.synthetic_credentials import github_classic

_ROW = {"name": "repo-wt-a", "port": 7811, "health": 200, "unit": "u-a", "home": "/h/a"}
_ORPHAN = {"name": "repo-wt-gone", "home": "/h/gone", "age": 60, "unused": True}
_USAGE = {
    "memory_current": 100,
    "memory_max": None,
    "cpu_usage_nsec": 5,
    "tasks_current": 3,
    "invocation_id": "inv-1",
}


class _Cli:
    """A recorded ``runtime._run_cmd`` answering each ``pod`` argv tail from *answers*.

    Any other command (a ``gh`` batch the fleet build asks) fails without running.
    """

    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str, str]]):
        self.answers = answers
        self.calls: list[dict] = []

    @property
    def verbs(self) -> list[list[str]]:
        return [call["argv"][2:] for call in self.calls]

    async def __call__(self, cmd, **kw):
        if cmd[:2] != ["kc", "pod"]:
            return 1, "", "not run in this test"
        self.calls.append({"argv": list(cmd), **kw})
        return self.answers[tuple(cmd[2:])]


@pytest.fixture
def cli(monkeypatch):
    """Install a :class:`_Cli` as the only way to the pod CLI; the test fills its answers."""
    recorder = _Cli({})
    monkeypatch.setattr(runtime, "_run_cmd", recorder)
    monkeypatch.setattr(runtime, "_find_cli", lambda: ["kc"])
    monkeypatch.setattr(runtime, "_warm_build_path", AsyncMock())
    monkeypatch.setattr(runtime, "_build_env", lambda **_kw: {"PATH": "/trusted"})
    monkeypatch.setattr(repository, "_repo", lambda: "/repo")
    return recorder


@pytest.mark.asyncio
async def test_a_call_is_the_apps_own_cli_child_in_the_repo(cli):
    cli.answers[("ls", "--json")] = (0, json.dumps([_ROW]), "")

    listed = await pod_cli.listing()

    assert listed == pod_cli.PodListing({"repo-wt-a": _ROW}, None)
    [call] = cli.calls
    assert call["argv"] == ["kc", "pod", "ls", "--json"]
    assert call["cwd"] == "/repo"
    assert call["env"] == {"PATH": "/trusted", "KIROCREW_POD_REPO": "/repo"}
    assert call["timeout"] == pod_cli._LIST_TIMEOUT_SECS
    # The sandboxed standard tier every other pod CLI call of the app runs at.
    assert "mode" not in call


@pytest.mark.asyncio
async def test_a_refusal_is_raised_with_the_clis_message_redacted(cli, monkeypatch):
    monkeypatch.setattr(runtime, "_redact", lambda text: f"<redacted {text}>")
    cli.answers[("ls", "--json")] = (1, "", "pod: cannot read the pod root\n")

    with pytest.raises(pod_cli.PodCliError) as caught:
        await pod_cli.listing()

    assert str(caught.value) == "<redacted pod: cannot read the pod root>"
    assert caught.value.refused is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "message", "refused"),
    [
        ((-1, "", "timeout (30s)"), "timeout (30s)", False),
        ((2, "", ""), "pod ls exited 2", True),
        ((0, "not json", ""), "pod ls returned unparseable JSON", False),
        ((0, json.dumps({"pods": []}), ""), "pod ls returned an unexpected row shape", False),
        ((0, json.dumps([{"port": 1}]), ""), "pod ls returned an unexpected row shape", False),
    ],
)
async def test_no_failure_reads_as_no_pods(cli, answer, message, refused):
    cli.answers[("ls", "--json")] = answer

    with pytest.raises(pod_cli.PodCliError) as caught:
        await pod_cli.listing()

    assert str(caught.value) == message
    assert caught.value.refused is refused


@pytest.mark.asyncio
async def test_the_orphans_form_is_one_call_for_both_answers(cli):
    doc = {"pods": [_ROW], "orphans": [_ORPHAN]}
    cli.answers[("ls", "--json", "--orphans")] = (0, json.dumps(doc), "")

    listed = await pod_cli.listing(orphans=True)

    assert listed == pod_cli.PodListing({"repo-wt-a": _ROW}, (_ORPHAN,))
    assert cli.verbs == [["ls", "--json", "--orphans"]]


@pytest.mark.asyncio
async def test_an_orphans_refusal_still_lists_the_running_pods(cli):
    """``--orphans`` refuses whole on an unlistable pod root; the pods are still known."""
    cli.answers[("ls", "--json", "--orphans")] = (1, "", "pod: cannot list the pod homes")
    cli.answers[("ls", "--json")] = (0, json.dumps([_ROW]), "")

    listed = await pod_cli.listing(orphans=True)

    assert listed == pod_cli.PodListing({"repo-wt-a": _ROW}, None)
    assert cli.verbs == [["ls", "--json", "--orphans"], ["ls", "--json"]]


@pytest.mark.asyncio
async def test_an_orphans_call_with_no_answer_is_not_repeated(cli):
    cli.answers[("ls", "--json", "--orphans")] = (-1, "", "timeout (30s)")

    with pytest.raises(pod_cli.PodCliError, match="timeout"):
        await pod_cli.listing(orphans=True)

    assert cli.verbs == [["ls", "--json", "--orphans"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "doc",
    [[_ROW], {"pods": [_ROW]}, {"pods": [_ROW], "orphans": [{"home": "/h"}]}],
)
async def test_an_orphans_document_of_another_shape_raises(cli, doc):
    cli.answers[("ls", "--json", "--orphans")] = (0, json.dumps(doc), "")

    with pytest.raises(pod_cli.PodCliError, match="unexpected"):
        await pod_cli.listing(orphans=True)


@pytest.mark.asyncio
async def test_the_usage_form_rides_on_the_listing_it_is_asked_with(cli):
    """``--usage`` is one flag on the one listing, with the orphans and without them."""
    rows = [{**_ROW, "usage": _USAGE}]
    cli.answers[("ls", "--json", "--orphans", "--usage")] = (
        0,
        json.dumps({"pods": rows, "orphans": []}),
        "",
    )
    cli.answers[("ls", "--json", "--usage")] = (0, json.dumps(rows), "")

    with_orphans = await pod_cli.listing(orphans=True, usage=True)
    alone = await pod_cli.listing(usage=True)

    assert with_orphans == pod_cli.PodListing({"repo-wt-a": rows[0]}, ())
    assert alone == pod_cli.PodListing({"repo-wt-a": rows[0]}, None)
    assert cli.verbs == [["ls", "--json", "--orphans", "--usage"], ["ls", "--json", "--usage"]]


@pytest.mark.asyncio
async def test_an_orphans_refusal_keeps_the_usage_it_was_asked_for(cli):
    cli.answers[("ls", "--json", "--orphans", "--usage")] = (1, "", "pod: cannot list")
    cli.answers[("ls", "--json", "--usage")] = (0, json.dumps([{**_ROW, "usage": None}]), "")

    listed = await pod_cli.listing(orphans=True, usage=True)

    assert listed == pod_cli.PodListing({"repo-wt-a": {**_ROW, "usage": None}}, None)
    assert cli.verbs == [["ls", "--json", "--orphans", "--usage"], ["ls", "--json", "--usage"]]


def _down_doc(outcome, *, pin="pinned", refused=None, had_home=None, error=None):
    """What ``kirocrew pod down --json`` prints: one object on every exit."""
    return json.dumps(
        {
            "name": "w",
            "outcome": outcome,
            "pin": pin,
            "checkout": "/c" if pin == "pinned" else None,
            "was_up": None,
            "had_home": had_home,
            "refused": refused,
            "error": error,
        }
    )


_DOWN = ("down", "w", "--json", "--expect-checkout", "/c")


@pytest.mark.asyncio
@pytest.mark.parametrize("expect_missing", [False, True])
async def test_a_down_is_one_pinned_call_with_both_expect_flags(cli, expect_missing):
    """``--expect-checkout`` always, and ``--expect-missing`` only when asked: each guard
    runs under the pod's name lock, before anything is stopped."""
    argv = (*_DOWN, "--expect-missing") if expect_missing else _DOWN
    cli.answers[argv] = (0, _down_doc("reclaimed", had_home=True), "")

    report = await pod_cli.down(
        "w", "/c", expect_missing=expect_missing, timeout=95
    )  # flake-ok: a fake's argument, not a wait

    assert report == pod_cli.DownReport("reclaimed", "pinned", None, True, None)
    [call] = cli.calls
    assert call["argv"] == ["kc", "pod", *argv]
    assert call["cwd"] == "/repo"
    assert call["env"] == {"PATH": "/trusted", "KIROCREW_POD_REPO": "/repo"}
    assert call["timeout"] == 95


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rc", "doc", "want"),
    [
        (0, _down_doc("stopped", had_home=True), ("stopped", "pinned", None, True, None)),
        (0, _down_doc("reclaimed", had_home=False), ("reclaimed", "pinned", None, False, None)),
        (
            1,
            _down_doc("handed_over", had_home=True, error="claimed"),
            ("handed_over", "pinned", None, True, "claimed"),
        ),
        (
            1,
            _down_doc("failed", pin="absent", refused="expect_checkout", error="no pin"),
            ("failed", "absent", "expect_checkout", None, "no pin"),
        ),
        (
            1,
            _down_doc("failed", refused="expect_missing", error="back on disk"),
            ("failed", "pinned", "expect_missing", None, "back on disk"),
        ),
        (
            1,
            _down_doc("failed", had_home=True, error="in use"),
            ("failed", "pinned", None, True, "in use"),
        ),
    ],
)
async def test_a_down_is_read_whole_on_every_exit(cli, rc, doc, want):
    cli.answers[_DOWN] = (rc, doc, "")

    report = await pod_cli.down("w", "/c", timeout=95)  # flake-ok: a fake's argument, not a wait

    assert report == pod_cli.DownReport(*want)
    assert report.done is (want[0] in ("stopped", "reclaimed"))


def test_a_down_report_describes_its_outcome_and_reason():
    assert pod_cli.DownReport("stopped", "pinned", None, True, None).describe() == (
        "pod down ended stopped"
    )
    assert pod_cli.DownReport("failed", "absent", "expect_checkout", None, "x").describe() == (
        "pod down ended failed: x"
    )


@pytest.mark.asyncio
async def test_a_down_keeps_no_credential_from_the_clis_reason(cli):
    secret = github_classic(seed=21)
    cli.answers[_DOWN] = (1, _down_doc("failed", error=f"stop failed: {secret}"), "")

    report = await pod_cli.down("w", "/c", timeout=95)  # flake-ok: a fake's argument, not a wait

    assert secret not in report.error
    assert report.error == runtime._redact(f"stop failed: {secret}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "message", "refused"),
    [
        ((0, "not json", ""), "pod down returned unparseable JSON", False),
        ((2, "", "usage: kirocrew pod down"), "usage: kirocrew pod down", True),
        ((-1, "", "timeout (95s)"), "timeout (95s)", False),
        ((0, _down_doc("failed"), ""), "pod down returned an unexpected answer (exit 0)", False),
        ((1, _down_doc("stopped"), ""), "pod down returned an unexpected answer (exit 1)", True),
        ((1, _down_doc("gone"), ""), "pod down returned an unexpected answer (exit 1)", True),
        (
            (0, json.dumps(["stopped"]), ""),
            "pod down returned an unexpected answer (exit 0)",
            False,
        ),
    ],
)
async def test_a_down_with_no_answer_raises(cli, answer, message, refused):
    """Nothing is known about what such a call did, so it is never read as an outcome."""
    cli.answers[_DOWN] = answer

    with pytest.raises(pod_cli.PodCliError) as caught:
        await pod_cli.down("w", "/c", timeout=95)  # flake-ok: a fake's argument, not a wait

    assert (str(caught.value), caught.value.refused) == (message, refused)


@pytest.mark.asyncio
async def test_a_status_is_one_call_for_one_pod(cli):
    doc = {"name": "repo-wt-a", "status": "down", "backend_present": False, "home": "/h/a"}
    cli.answers[("status", "repo-wt-a", "--json")] = (0, json.dumps(doc), "")

    assert await pod_cli.status("repo-wt-a") == doc
    assert cli.verbs == [["status", "repo-wt-a", "--json"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "doc", [[], {"status": "up"}, {"status": "up", "backend_present": "no"}, {"status": "?"}]
)
async def test_a_status_of_another_shape_raises(cli, doc):
    cli.answers[("status", "w", "--json")] = (0, json.dumps(doc), "")

    with pytest.raises(pod_cli.PodCliError, match="unexpected shape"):
        await pod_cli.status("w")


@pytest.mark.asyncio
async def test_a_backend_the_cli_could_not_ask_is_a_refusal_not_absent(cli):
    """NOTE-3: no ``launchctl`` on macOS is a ``pod status`` refusal, never an absent backend."""
    refusal = "pod: pods need `launchctl`, which was not found on PATH."
    cli.answers[("status", "w", "--json")] = (1, "", refusal + "\n")

    with pytest.raises(pod_cli.PodCliError) as caught:
        await pod_cli.status("w")

    assert (str(caught.value), caught.value.refused) == (refusal, True)


@pytest.mark.asyncio
async def test_a_fleet_refresh_runs_one_pod_ls_and_never_pod_status(cli, monkeypatch):
    """NOTE-2: a refresh asks the CLI once, whatever the number of worktrees and pods.

    On Windows every ``pod status --json`` process creates a scheduled task, so a poll
    that asked it per worktree would create one per worktree on every refresh.
    """
    rows = [{**_ROW, "name": f"repo-wt-{i}", "unit": f"u-{i}", "usage": _USAGE} for i in range(3)]
    doc = {"pods": rows, "orphans": [_ORPHAN]}
    cli.answers[("ls", "--json", "--orphans", "--usage")] = (0, json.dumps(doc), "")
    monkeypatch.setattr(fleet_state, "_POD_CPU_SAMPLES", {})
    monkeypatch.setattr(fleet_state, "_pod_home_size", AsyncMock(return_value=5))
    worktrees = [
        {"path": "/repo", "branch": "main", "is_main": True},
        *({"path": f"/repo-wt-{i}", "branch": f"b{i}", "is_main": False} for i in range(4)),
    ]

    fleet = await _fleet_with(
        worktrees, _POD_AVAILABLE=True, _POD_IMPORTED=False, listing=pod_cli.listing
    )

    assert cli.verbs == [["ls", "--json", "--orphans", "--usage"]]
    by_name = {w["name"]: w for w in fleet["worktrees"]}
    assert [n for n in sorted(by_name) if by_name[n]["running"]] == [
        "repo-wt-0",
        "repo-wt-1",
        "repo-wt-2",
    ]
    assert by_name["repo-wt-0"]["port"] == 7811
    # The readout is the listing's own: no second process asked for it.
    assert by_name["repo-wt-0"]["pod_resources"] == {
        "mem_current": 100,
        "mem_max": None,
        "cpu_pct": None,
        "tasks": 3,
        "home_bytes": 5,
    }
    assert fleet["fleet_totals"]["orphan_pods"] == 1
    assert fleet["fleet_totals"]["pod_home_bytes"] == 15


@pytest.mark.asyncio
async def test_a_fleet_refresh_the_cli_cannot_answer_shows_no_pod_state(cli):
    cli.answers[("ls", "--json", "--orphans", "--usage")] = (-1, "", "timeout (30s)")

    fleet = await _fleet_with(
        [{"path": "/repo-wt-a", "branch": "b", "is_main": False}],
        _POD_AVAILABLE=True,
        _POD_IMPORTED=False,
        listing=pod_cli.listing,
    )

    [row] = fleet["worktrees"]
    assert row["running"] is False
    assert fleet["fleet_totals"]["orphan_pods"] is None
