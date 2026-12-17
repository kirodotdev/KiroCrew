"""The KAS Node watch script on fixture data, and one run the way the workflow runs it.

Fixture data only: no network and no `gh`. Each fixture case writes a pin file, a
release list and the label's issues under `tmp_path`, then reads what the script
printed, whether it wrote a body and which issues it would close. The fixture
cases call the script's `main(argv)` in process; only the real-pin-file case runs
it as a subprocess, the way `kas-node-watch.yml` runs it. The pin-reader cases
read the checkout's own pin files. The last tests read that workflow.
"""

from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from real_adapter_gate import pinned_version
from skill_script_helpers import load_skill_script

from kiro_crew.acp.kas_pin import KAS_PIN_VERSION
from kiro_crew.agent_sdk.backends import BASELINE_SELECTABLE_BACKENDS
from kiro_crew.cloud import ec2
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO_ROOT / ".github" / "scripts" / "kas_node_watch.py"
_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "kas-node-watch.yml"

_WATCH = load_skill_script("kas_node_watch_under_test", _SCRIPT)

_PIN_SOURCE = '"""Fixture pin."""\n\nKAS_PIN_VERSION = "0.66.117-node22.23.4"\n'
_BEHIND_TITLE = "KAS pin bundles Node 22.23.4; Node 22.23.5 is out"
_CLAUDE_FILE = "src/kiro_crew/acp/client_claude_session.py"
_CLAUDE_TITLE = "claude: pinned 0.107.0, a newer release is out"
# The registry as the clock below finds it: 0.113.0 is a week old, 0.114.0 is not.
_CLAUDE = {
    "time": {
        "modified": "2026-12-03T15:11:30.042Z",
        "0.107.0": "2026-11-13T10:00:00.000Z",
        "0.113.0": "2026-11-26T13:38:00.000Z",
        "0.114.0": "2026-12-01T20:11:00.000Z",
        "0.114.1-preview.3": "2026-11-20T09:00:00.000Z",
    }
}
_NOW = "2026-12-04T06:00:00"


def _release(version: str) -> dict[str, object]:
    return {"version": version, "date": "2026-11-11", "lts": "Jod", "security": True}


def _issue(number: int, title: str, state: str = "open", login: str = "") -> dict[str, object]:
    return {"number": number, "title": title, "state": state, "login": login or _WATCH.WATCH_LOGIN}


def _args(
    tmp_path: Path, index: object, issues: tuple = (), row: str = "node", root: Path | None = None
) -> tuple[list[str], Path, Path]:
    if root is None:
        root = tmp_path
        (tmp_path / _WATCH.PIN_PATH).parent.mkdir(parents=True)
        (tmp_path / _WATCH.PIN_PATH).write_text(_PIN_SOURCE, encoding="utf-8")
        (tmp_path / _CLAUDE_FILE).write_text('CLAUDE_ACP_TESTED_VERSION = "0.107.0"\n', "utf-8")
    if index is not None:  # None: the download failed and left no file
        (tmp_path / "index.json").write_text(json.dumps(index), encoding="utf-8")
    lines = "".join(json.dumps(issue) + "\n" for issue in issues)
    (tmp_path / "issues.jsonl").write_text(lines, encoding="utf-8")
    body, close = tmp_path / "body.md", tmp_path / "close.txt"
    argv = ["--row", row, "--root", str(root), "--index", str(tmp_path / "index.json")]
    argv += ["--issues", str(tmp_path / "issues.jsonl"), "--now", _NOW]
    return [*argv, "--body-out", str(body), "--close-out", str(close)], body, close


def _run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    index: object,
    issues: tuple = (),
    row: str = "node",
) -> tuple[int, str, str, Path, Path]:
    argv, body, close = _args(tmp_path, index, issues, row)
    code = _WATCH.main(argv)
    out, err = capsys.readouterr()
    return code, out, err, body, close


def test_a_pin_behind_the_newest_of_its_major_files_one_issue(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, body, _ = _run(tmp_path, capsys, [_release("v22.23.5"), _release("v22.23.4")])

    assert code == 0, err
    assert out == _BEHIND_TITLE + "\n"
    text = body.read_text(encoding="utf-8")
    assert "22.23.4" in text and "22.23.5" in text
    assert "`KAS_PIN_VERSION` in `src/kiro_crew/acp/kas_pin.py`" in text
    assert '"Node patch release" row' in text and "`packaging/kas-al2/README.md`" in text
    assert "closes this issue itself once the pin is current" in text
    assert "until the next 22.x release" in text
    assert text.rstrip().endswith("<sub>Filed by `.github/workflows/kas-node-watch.yml`.</sub>")
    assert "security" not in text.lower()
    assert "@" not in text


def test_a_pin_on_the_newest_release_files_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, body, _ = _run(tmp_path, capsys, [_release("v22.23.4"), _release("v22.23.3")])

    assert code == 0, err
    assert out == ""
    assert not body.exists()


@pytest.mark.parametrize("state", ["open", "closed"])
@pytest.mark.parametrize("row", ["node", "claude"])
def test_a_title_already_filed_open_or_closed_is_named_but_not_filed_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], row: str, state: str
) -> None:
    # The workflow keeps an open issue with this title and closes the watch's others.
    index, title = [_release("v22.23.5"), _release("v22.23.4")], _BEHIND_TITLE
    if row == "claude":
        index, title = _CLAUDE, _CLAUDE_TITLE
    issues = (_issue(1, "Some other issue", "closed"), _issue(2, title, state, "a-person"))
    code, out, err, body, close = _run(tmp_path, capsys, index, issues, row)

    assert code == 0, err
    assert out == title + "\n"
    assert not body.exists()
    assert close.read_text(encoding="utf-8") == ""


def test_only_the_pins_major_counts_whatever_the_index_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `22.9.0` sorts after `22.23.6` as a string and the true newest is not first.
    index = [
        _release("v27.0.0-alpha"),
        _release("v24.11.1"),
        _release("v22.9.0"),
        _release("v22.23.4"),
        _release("v22.23.6"),
        _release("v20.19.9"),
    ]

    code, out, err, body, _ = _run(tmp_path, capsys, index)

    assert code == 0, err
    assert out == "KAS pin bundles Node 22.23.4; Node 22.23.6 is out\n"
    assert "24.11.1" not in body.read_text(encoding="utf-8")


@pytest.mark.parametrize("index", [[{"date": "2026-11-11"}], None], ids=["malformed", "missing"])
@pytest.mark.parametrize("row", ["node", "claude"])
def test_a_malformed_or_never_downloaded_index_is_an_error_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], row: str, index: object
) -> None:
    code, out, err, body, close = _run(tmp_path, capsys, index, row=row)

    assert code != 0
    assert out == ""
    assert err.startswith("kas_node_watch: ")
    assert not body.exists() and not close.exists()


def test_the_real_pin_file_parses_to_its_bundled_node(tmp_path: Path) -> None:
    # The module's one real interpreter child: the script run as the workflow runs it.
    pinned = KAS_PIN_VERSION.split("-node", 1)[1]
    major = pinned.split(".", 1)[0]
    newer = f"v{major}.999.0"
    argv, body, _ = _args(tmp_path, [_release(newer), _release(f"v{pinned}")], root=_REPO_ROOT)

    result = subprocess.run(
        [sys.executable, str(_SCRIPT), *argv],
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"KAS pin bundles Node {pinned}; Node {newer[1:]} is out\n"
    assert body.exists()


@pytest.mark.parametrize(
    ("listed", "title"),
    [
        (
            ["v24.12.0", "v22.25.0", "v22.24.0"],
            "Run on AWS bootstrap pins Node 22.24.0; Node 22.25.0 is out",
        ),
        (["v24.12.0", "v22.24.0", "v22.23.5"], ""),
    ],
    ids=["behind", "current"],
)
def test_the_ec2_bootstrap_node_row_files_one_issue_while_its_pin_is_behind(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], listed: list[str], title: str
) -> None:
    template = tmp_path / _WATCH._EC2
    template.parent.mkdir(parents=True)
    template.write_text("      if ! node_floor_ok; then\n        NODE_V=v22.24.0\n", "utf-8")

    code, out, err, body, _ = _run(tmp_path, capsys, [_release(v) for v in listed], row="ec2-node")

    assert code == 0, err
    assert out == (title and title + "\n")
    assert body.exists() == bool(title)
    if title:
        text = body.read_text(encoding="utf-8")
        assert "Node 22.25.0 as the newest 22.x release" in text and "24.12.0" not in text
        assert f"`NODE_V` in `{_WATCH._EC2}`" in text and "`SHASUMS256.txt.asc`" in text
        assert "`test/test_cloud_ec2.py`" in text and "`docs/system-specs/modules/cloud.md`" in text


def test_a_harness_behind_files_one_issue_named_for_its_pin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, body, close = _run(tmp_path, capsys, _CLAUDE, row="claude")

    assert code == 0, err
    assert out == _CLAUDE_TITLE + "\n"
    text = body.read_text(encoding="utf-8")
    assert "0.113.0" in text and "2026-11-26" in text and "0.114" not in text
    assert f"`CLAUDE_ACP_TESTED_VERSION` in `{_CLAUDE_FILE}`" in text
    assert "`packaging/acp-adapters/package.json`" in text
    assert "`test/fixtures/acp_frames/claude/`" in text and "`_meta.note`" in text
    assert "/blob/main/docs/guides/harness-auto-update.md" in text
    assert "`chore/auto-update-claude`" in text and "dependabot" not in text.lower()
    assert text.rstrip().endswith("<sub>Filed by `.github/workflows/kas-node-watch.yml`.</sub>")
    assert close.read_text(encoding="utf-8") == ""


def test_the_close_list_leaves_an_issue_a_person_filed_under_the_label_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = (
        _issue(1, "claude: pinned 0.94.0, a newer release is out"),
        _issue(2, "Move claude-agent-acp to 0.113.0", login="a-person"),
        _issue(3, "claude: pinned 0.93.0, a newer release is out", "closed"),
    )
    # Closing by title alone, every open issue but the due one, takes the person's too.
    by_title = [i["number"] for i in issues if i["state"] == "open" and i["title"] != _CLAUDE_TITLE]
    assert by_title == [1, 2]

    code, out, err, body, close = _run(tmp_path, capsys, _CLAUDE, issues, "claude")

    assert code == 0, err
    assert out == _CLAUDE_TITLE + "\n" and body.exists()
    assert close.read_text(encoding="utf-8") == "1\n"


def test_the_close_list_leaves_the_weekly_smoke_issue_under_the_label_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # harness-smoke-weekly.yml files under the same label, as the same bot login.
    smoke = load_skill_script(
        "harness_smoke_report_under_test",
        _REPO_ROOT / ".github" / "scripts" / "harness_smoke_report.py",
    )
    assert smoke.SMOKE_MARK == _WATCH.SMOKE_MARK
    issues = (
        _issue(1, "claude: pinned 0.94.0, a newer release is out"),
        _issue(2, smoke.title("claude", "0.117.1")),
    )

    code, out, err, body, close = _run(tmp_path, capsys, _CLAUDE, issues, "claude")

    assert code == 0, err
    assert close.read_text(encoding="utf-8") == "1\n"


@pytest.mark.parametrize(
    ("pin", "listed", "newer"),
    [
        # The pin is newer than every release that is a week old.
        ("0.6.0", {"0.5.0": "2026-11-25", "0.6.0": "2026-11-28", "0.6.1": "2026-11-30"}, ""),
        # A prerelease pin counts its own kind of prerelease and a plain release.
        ("0.2.0-rc.2", {"0.2.0-rc.2": "2026-09-29", "0.2.2-rc.5": "2026-11-18"}, "0.2.2-rc.5"),
        ("0.2.0-rc.2", {"0.2.0-rc.2": "2026-09-29", "0.2.3-alpha.3": "2026-11-20"}, ""),
        ("0.2.0-rc.2", {"0.2.0-rc.2": "2026-09-29", "0.2.0": "2026-11-20"}, "0.2.0"),
        # A plain pin skips prereleases.
        ("1.0.100", {"1.0.100": "2026-10-19", "1.0.121-2": "2026-11-26"}, ""),
        # A pin that names a line owns that line's releases.
        ("0.1", {"0.1.15": "2026-09-22", "0.1.17": "2026-11-13"}, ""),
        ("0.1", {"0.1.15": "2026-09-22", "0.2.0": "2026-11-13"}, "0.2.0"),
        # A pin missing from the list is older than everything listed.
        ("1.50.1", {"1.61.1": "2026-11-26"}, "1.61.1"),
        # A patch to an older line, published after the pin, is not newer: no pin moves down.
        ("0.113.0", {"0.113.0": "2026-11-10", "0.112.5": "2026-11-20"}, ""),
        # The highest release wins, not the last one published; 10 sorts above 9.
        ("0.9.0", {"0.9.0": "2026-11-01", "0.10.0": "2026-11-18", "0.9.1": "2026-11-20"}, "0.10.0"),
        ("0.2.0-rc.9", {"0.2.0-rc.9": "2026-11-01", "0.2.0-rc.10": "2026-11-18"}, "0.2.0-rc.10"),
        # A word where the pin has a number is compared, not an error.
        (
            "0.2.0-rc.9",
            {"0.2.0-rc.9": "2026-11-01", "0.2.0-rc.beta": "2026-11-18"},
            "0.2.0-rc.beta",
        ),
        # A tag that is not a version is never a target.
        ("1.50.1", {"1.61.1": "2026-11-20", "stable": "2026-11-26"}, "1.61.1"),
        # A list with no dates: behind when its newest release is not the pin.
        ("2.37.1", "3.8.2", "3.8.2"),
        ("3.8.2", "3.8.2", ""),
    ],
)
def test_newer_means_published_after_the_pin_and_a_week_old(
    pin: str, listed: dict[str, str] | str, newer: str
) -> None:
    assert _WATCH.newer_release(pin, listed, "2026-11-27T06:00:00") == newer


def test_each_kind_of_release_list_is_read() -> None:
    pin = {row: pins[0] for row, pins in _WATCH.ROWS.items()}
    at = "2026-11-26T00:09:20Z"
    tagged = {"tagName": "v1.61.1", "publishedAt": at, "isDraft": False, "isPrerelease": False}
    beta = {**tagged, "tagName": "v1.62.0-beta", "isPrerelease": True}
    agents = [{"id": "goose", "version": "9"}, {"id": "antigravity-acp", "version": "5"}]

    assert _WATCH.listed_releases(pin["goose"], [tagged, beta]) == {"1.61.1": at}
    assert _WATCH.listed_releases(pin["antigravity"], {"agents": agents}) == "5"
    assert _WATCH.listed_releases(pin["kiro-cli"], {"version": "3.8.2", "packages": []}) == "3.8.2"
    assert "modified" not in _WATCH.listed_releases(pin["claude"], _CLAUDE)


def test_a_pypi_release_dates_from_its_first_file_that_is_not_yanked() -> None:
    harness = next(pin for pin in _WATCH.ROWS["strands"] if pin.package == "strands-harness")
    first, later = "2026-12-04T10:00:00.000001Z", "2026-12-05T08:00:00.000001Z"
    doc = {
        "info": {"version": "0.8.0"},
        "releases": {
            "0.7.0": [{"upload_time_iso_8601": later}, {"upload_time_iso_8601": first}],
            # Every file yanked, or none uploaded: not a release anyone installs.
            "0.7.1": [{"upload_time_iso_8601": later, "yanked": True}],
            "0.8.0": [],
        },
    }

    assert harness.url == "https://pypi.org/pypi/strands-harness/json"
    assert _WATCH.listed_releases(harness, doc) == {"0.7.0": first}


def test_the_strands_row_watches_its_python_packages_from_their_pip_pins() -> None:
    pins = _WATCH.ROWS["strands"]
    pypi = [pin for pin in pins if pin.url.startswith("https://pypi.org/")]
    assert {pin.package for pin in pypi} >= {"strands-harness", "strands-agents"}
    newer = {"releases": {"99.0.0": [{"upload_time_iso_8601": "2026-01-01"}]}}
    lists = [
        newer if pin is pypi[-1] else {"time": {}} if not pin.url else {"releases": {}}
        for pin in pins
    ]
    title, body = _WATCH.harness_due(
        "strands", _REPO_ROOT, lists, datetime.fromisoformat(_NOW), "o/r"
    )

    expected = " and ".join(_product_pin(pin.file, pin.key) for pin in pins)
    assert title == f"strands: pinned {expected}, a newer release is out" and "==" not in title
    assert f"- `{pypi[-1].package}` is pinned to " in body and "99.0.0" in body
    assert "`test/real_adapters/strands-requirements.txt`" in body


def test_a_row_of_two_pins_is_behind_when_either_is_and_names_both() -> None:
    lists = [{"time": {"99.0.0": "2026-01-01"}}, {"time": {}}]
    title, body = _WATCH.harness_due("pi", _REPO_ROOT, lists, datetime.fromisoformat(_NOW), "o/r")

    pins = " and ".join(_product_pin(pin.file, pin.key) for pin in _WATCH.ROWS["pi"])
    assert title == f"pi: pinned {pins}, a newer release is out"
    assert "99.0.0" in body and "no newer release is 7 days old" in body


def _product_pin(pin_file: str, pin_key: str) -> str:
    """The pin as the product, the lane or the build reads it."""
    if pin_file.endswith(".json"):
        return pinned_version(pin_key)
    if pin_file.endswith(".yaml"):  # the bootstrap's shell assigns it on one line
        (value,) = re.findall(rf"^ *{pin_key}=v(\S+)$", ec2.load_template(), re.MULTILINE)
        return value
    if not pin_key:
        return "".join((_REPO_ROOT / pin_file).read_text(encoding="utf-8").split())
    module = pin_file.removeprefix("src/").removesuffix(".py").replace("/", ".")
    value = getattr(importlib.import_module(module), pin_key)
    if isinstance(value, str) and "==" in value:  # a pip requirement pins after `==`
        return value.rpartition("==")[2]
    return ".".join(str(number) for number in value) if isinstance(value, tuple) else value


@pytest.mark.parametrize("pin", _WATCH.PINS, ids=lambda pin: pin.package)
def test_every_pin_reader_returns_the_value_the_product_uses(pin: tuple[str, ...]) -> None:
    assert _WATCH.read_pin(_REPO_ROOT, pin) == _product_pin(pin[2], pin[3])


def test_every_selectable_backend_has_a_row() -> None:
    covered = {backend for row in _WATCH.ROWS for backend in _WATCH.BACKENDS.get(row, (row,))}

    assert BASELINE_SELECTABLE_BACKENDS <= covered


def test_the_workflow_checks_out_every_pin_file_and_closes_from_the_scripts_list() -> None:
    steps = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["watch"]["steps"]

    assert {pin.file for pin in _WATCH.PINS} <= set(steps[0]["with"]["sparse-checkout"].split())
    assert 'for number in $(cat "$dir/close.txt")' in steps[-1]["run"]
    assert steps[-1]["run"].count("gh issue close") == 1


def test_runs_go_one_at_a_time_and_the_running_one_is_never_cancelled() -> None:
    # Two runs side by side both list the titles before either files the due one.
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))

    assert workflow["concurrency"] == {"group": "kas-node-watch", "cancel-in-progress": False}


def _title(row: str) -> str:
    """The watch's title for `row` at the checkout's own pins, so no test names a release."""
    return _WATCH.harness_title(row, _REPO_ROOT)


def _bumps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], issues: tuple = (), heads: tuple = ()
) -> tuple[int, str, str]:
    (tmp_path / "issues.jsonl").write_text("".join(json.dumps(i) + "\n" for i in issues), "utf-8")
    (tmp_path / "heads.txt").write_text("".join(f"{head}\n" for head in heads), "utf-8")
    argv = ["--bumps", "--root", str(_REPO_ROOT), "--issues", str(tmp_path / "issues.jsonl")]
    code = _WATCH.main([*argv, "--heads", str(tmp_path / "heads.txt")])
    out, err = capsys.readouterr()
    return code, out, err


def test_a_behind_no_sign_in_harness_is_listed_for_one_upgrade_pr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # pi is one row of two pins: one issue, one line, one branch.
    issues = (_issue(7, _title("pi")), _issue(8, _title("claude")), _issue(9, "Another issue"))
    heads = ("chore/auto-update-codex", "fix/something-else")

    code, out, err = _bumps(tmp_path, capsys, issues, heads)

    assert code == 0, err
    assert out == "claude\t8\tchore/auto-update-claude\npi\t7\tchore/auto-update-pi\n"
    assert _title("pi").count(" and ") == 1


@pytest.mark.parametrize(
    ("issue", "heads"),
    [
        # An upgrade pull request is open from the row's branch; a draft is open too.
        (_issue(8, "claude"), ("chore/auto-update-claude",)),
        # A person closed the watch's issue by hand to leave the release out.
        (_issue(8, "claude", "closed"), ()),
        # A person's issue under the same title is not the watch saying the row is behind.
        (_issue(8, "claude", login="a-person"), ()),
        # Rows that need a sign-in, or that the owner left out, are never listed.
        (_issue(8, "copilot"), ()),
        (_issue(8, "kiro-cli"), ()),
    ],
    ids=["open-pr", "closed-by-hand", "a-persons-issue", "needs-sign-in", "left-out"],
)
def test_a_row_that_is_held_or_left_out_is_not_listed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], issue: dict[str, object], heads: tuple
) -> None:
    issue = {**issue, "title": _title(str(issue["title"]))}

    code, out, err = _bumps(tmp_path, capsys, (issue,), heads)

    assert (code, out) == (0, ""), err


def test_no_issue_for_the_pins_as_they_are_lists_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Every pin current: the watch has no open issue. Its issue for an older pin, still
    # open until its next run closes it, does not make the moved pin due.
    stale = _issue(8, "claude: pinned 0.0.1, a newer release is out")

    assert _bumps(tmp_path, capsys)[:2] == (0, "")
    assert _bumps(tmp_path, capsys, (stale,))[:2] == (0, "")


def test_an_unread_list_of_issues_or_open_pull_requests_is_an_error_not_no_bump(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "issues.jsonl").write_text(json.dumps(_issue(8, _title("claude"))) + "\n", "utf-8")
    argv = ["--bumps", "--root", str(_REPO_ROOT), "--issues", str(tmp_path / "issues.jsonl")]

    assert _WATCH.main([*argv, "--heads", str(tmp_path / "never-downloaded.txt")]) != 0
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("kas_node_watch: ")
    with pytest.raises(SystemExit):  # no list of open pull requests at all
        _WATCH.main(argv)
    assert capsys.readouterr().out == ""


def test_every_row_is_either_bumped_by_itself_or_left_out_by_name() -> None:
    # A new row has to choose: its recordings re-take with no sign-in, or it is listed here.
    left_out = {
        "node",
        "ec2-node",
        "copilot",
        "mimocode",
        "antigravity",
        "antigravity-cli",
        "kiro-cli",
    }

    assert set(_WATCH.AUTO) | left_out == set(_WATCH.ROWS)
    assert not set(_WATCH.AUTO) & left_out


def test_the_issue_of_a_left_out_row_sends_nobody_to_the_weekly_job() -> None:
    lists = [{"time": {"99.0.0": "2026-01-01"}}]
    _, body = _WATCH.harness_due("copilot", _REPO_ROOT, lists, datetime.fromisoformat(_NOW), "o/r")

    assert "A person moves these pins." in body and "auto-update" not in body
    assert (_REPO_ROOT / _WATCH.GUIDE_PATH).is_file()


def test_dependabot_opens_no_version_pull_request_beside_the_upgrade() -> None:
    # One upgrade pull request per harness: a second one for the same pin is Dependabot's.
    text = (_REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    limits = {
        u["directory"]: u.get("open-pull-requests-limit") for u in yaml.safe_load(text)["updates"]
    }

    assert limits["/test/real_adapters"] == 0 and limits["/packaging/acp-adapters"] == 0
