"""The weekly harness smoke's own logic, without a harness.

``harness-smoke-weekly.yml`` runs the probe's smoke checks at the pin and at latest;
the pieces tested here decide what those runs mean: the stub model's one scripted
tool call (``harness_probe/stub_model.py``), what ``--latest``
installs (``real_adapters/install_adapters.py``), and the report that merges both runs and
plans each harness's issue (``.github/scripts/harness_smoke_report.py``).
"""

from __future__ import annotations

import inspect
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from skill_script_helpers import load_skill_script

_ROOT = Path(__file__).resolve().parents[1]
_STUB = load_skill_script(
    "stub_model_under_test", _ROOT / "test/real_adapters/harness_probe/stub_model.py"
)
_INSTALL = load_skill_script(
    "install_adapters_under_test", _ROOT / "test/real_adapters/install_adapters.py"
)
_REPORT = load_skill_script(
    "harness_smoke_report_under_test", _ROOT / ".github/scripts/harness_smoke_report.py"
)
_PROBE = load_skill_script(
    "real_adapter_harness_probe_under_test", _ROOT / "test/test_real_adapter_harness_probe.py"
)
_WORKFLOW = _ROOT / ".github/workflows/harness-smoke-weekly.yml"

_BASH = {"name": "Bash", "input_schema": {"properties": {"command": {"type": "string"}}}}


def _anthropic(*messages, tools=(_BASH,)) -> dict:
    return {"messages": list(messages), "tools": list(tools)}


def test_the_stub_calls_the_shell_tool_once_for_a_tool_marker():
    prompt = {"role": "user", "content": [{"type": "text", "text": "SMOKE-TOOL[echo hi] go"}]}
    assert _STUB.scripted_call(_anthropic(prompt)) == ("Bash", {"command": "echo hi"})
    # Once the call's result is back, the model answers in text.
    result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t"}]}
    assert _STUB.scripted_call(_anthropic(prompt, {"role": "assistant"}, result)) is None
    # A request that offers no shell tool (a title or summary request) gets text.
    assert _STUB.scripted_call(_anthropic(prompt, tools=())) is None
    # A later text prompt is not a tool prompt.
    later = {"role": "user", "content": "SMOKE-TEXT hi"}
    assert _STUB.scripted_call(_anthropic(prompt, result, later)) is None
    # An unterminated or empty marker is not a tool prompt (parsed by find, not a regex).
    for text in ("SMOKE-TOOL[a" * 5000, "SMOKE-TOOL[] go"):
        assert _STUB.scripted_call(_anthropic({"role": "user", "content": text})) is None
    # The command ends at the first `]`.
    first = {"role": "user", "content": "SMOKE-TOOL[ls] then SMOKE-TOOL[pwd]"}
    assert _STUB.scripted_call(_anthropic(first)) == ("Bash", {"command": "ls"})


def test_the_stub_shapes_the_arguments_from_the_tool_s_own_schema():
    codex = {
        "type": "function",
        "name": "shell",
        "parameters": {"properties": {"command": {"type": "array"}}},
    }
    body = {
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "SMOKE-TOOL[ls]"}]}]
    }
    assert _STUB.scripted_call({**body, "tools": [codex]}) == (
        "shell",
        {"command": ["bash", "-lc", "ls"]},
    )
    opencode = {
        "type": "function",
        "function": {
            "name": "bash",
            "parameters": {
                "properties": {"command": {"type": "string"}, "description": {"type": "string"}},
                "required": ["command", "description"],
            },
        },
    }
    chat = {"messages": [{"role": "user", "content": "SMOKE-TOOL[ls]"}], "tools": [opencode]}
    assert _STUB.scripted_call(chat) == ("bash", {"command": "ls", "description": "smoke"})
    # A tool-role message is the chat wire's result.
    chat["messages"].append({"role": "tool", "content": "ok"})
    assert _STUB.scripted_call(chat) is None


_NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def _npm_entry(**times: str) -> dict:
    return {"time": {"created": "2026-01-01T00:00:00.000Z", **times}}


def test_latest_is_the_release_the_pin_watch_would_move_to():
    entries = {
        # 1.2.0 is the newest at least 7 days old; 1.3.0 is too new to count yet.
        "a": _npm_entry(
            **{
                "1.0.0": "2026-11-01T00:00:00.000Z",
                "1.2.0": "2026-12-01T00:00:00.000Z",
                "1.3.0": "2026-12-10T00:00:00.000Z",
            }
        ),
        # Nothing newer than the pin is old enough: latest is the pin.
        "@s/b": _npm_entry(
            **{"2.0.0": "2026-11-01T00:00:00.000Z", "2.1.0": "2026-12-12T00:00:00.000Z"}
        ),
        # A prerelease pin takes a newer prerelease of its own word, never a beta.
        "c": _npm_entry(
            **{
                "0.2.2-rc.5": "2026-11-01T00:00:00.000Z",
                "0.2.2-rc.6": "2026-11-20T00:00:00.000Z",
                "0.3.0-beta.1": "2026-11-21T00:00:00.000Z",
            }
        ),
    }
    pins = {"a": "1.0.0", "@s/b": "2.0.0", "c": "0.2.2-rc.5"}
    assert _INSTALL.latest_versions(pins, _NOW, entry=entries.__getitem__) == {
        "a": "1.2.0",
        "@s/b": "2.0.0",
        "c": "0.2.2-rc.6",
    }


def test_latest_reuses_the_pin_watch_s_rule_rather_than_a_copy():
    source = (_ROOT / "test/real_adapters/install_adapters.py").read_text(encoding="utf-8")
    assert "watch.newer_release(" in source and "watch.aged_cutoff(" in source
    assert "AGED_DAYS =" not in source and "timedelta" not in source


def _goose(tag: str, at: str, digest: str | None = "sha256:ab", **flags) -> dict:
    asset = {"name": _INSTALL.GOOSE_ASSET, "browser_download_url": f"https://x/{tag}.tar.bz2"}
    if digest:
        asset["digest"] = digest
    return {
        "tag_name": tag,
        "published_at": at,
        "draft": flags.get("draft", False),
        "prerelease": flags.get("prerelease", False),
        "assets": [asset],
    }


def test_latest_goose_is_the_aged_release_and_needs_a_published_digest():
    pin = json.loads((_ROOT / "test/real_adapters/goose.json").read_text(encoding="utf-8"))
    major, minor, _patch = (int(part) for part in pin["version"].split("."))
    aged, fresh = f"v{major}.{minor + 1}.0", f"v{major}.{minor + 2}.0"
    releases = [
        _goose(fresh, "2026-12-13T00:00:00Z"),
        _goose(f"v{major + 1}.0.0-rc.1", "2026-12-01T00:00:00Z", prerelease=True),
        _goose(aged, "2026-12-01T00:00:00Z"),
        _goose(f"v{pin['version']}", "2026-11-01T00:00:00Z"),
    ]
    assert _INSTALL.goose_release(True, _NOW, releases) == {
        "version": aged.lstrip("v"),
        "url": f"https://x/{aged}.tar.bz2",
        "sha256": "ab",
    }
    # Nothing newer is old enough: the pin, with goose.json's own digest.
    assert _INSTALL.goose_release(True, _NOW, releases[:2] + releases[3:]) == pin
    with pytest.raises(ValueError, match="no sha256 digest"):
        _INSTALL.goose_release(True, _NOW, [_goose(aged, "2026-12-01T00:00:00Z", digest=None)])


def _record(
    directory: Path,
    backend: str,
    version: str,
    failed: tuple[str, ...] = (),
    skipped: tuple[str, ...] = (),
) -> None:
    scenarios = {
        name: {"status": "fail" if name in failed else "skipped" if name in skipped else "pass"}
        for name in ("turn", "cancel")
    }
    record = {"ok": True, "agent_version": version, "scenarios": scenarios}
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{backend}.json").write_text(json.dumps(record), encoding="utf-8")
    # The smoke step copies versions.json in before any record, so a leg with a record ran.
    versions = directory / "versions.json"
    if not versions.exists():
        versions.write_text("{}", encoding="utf-8")


def test_the_report_names_a_latest_only_red_and_a_missing_record(tmp_path):
    pin, latest = tmp_path / "pin", tmp_path / "latest"
    _record(pin, "claude", "0.113.0")
    _record(latest, "claude", "0.117.1", failed=("cancel",))
    _record(pin, "pi", "0.0.35", failed=("turn",))
    _record(latest, "pi", "0.0.36")
    _record(pin, "goose", "1.61.1")
    summary = _REPORT.summarize(pin, latest)
    assert summary["claude"]["verdict"] == "red-latest"
    assert summary["claude"]["latest"]["failed"] == ["cancel"]
    assert summary["pi"]["verdict"] == "red-pin"
    # No record at latest: its session never started, which is red.
    assert summary["goose"]["latest"]["status"] == "missing"
    assert summary["goose"]["verdict"] == "red-latest"


def test_the_report_keeps_skipped_scenarios_explicit_without_marking_red(tmp_path):
    pin, latest = tmp_path / "pin", tmp_path / "latest"
    _record(pin, "deepseek", "0.2.2-rc.5", skipped=("turn", "cancel"))
    _record(latest, "deepseek", "0.2.2-rc.6", skipped=("cancel", "turn"))
    summary = _REPORT.summarize(pin, latest)
    assert summary["deepseek"]["pin"]["skipped"] == ["cancel", "turn"]
    assert summary["deepseek"]["latest"]["skipped"] == ["cancel", "turn"]
    assert summary["deepseek"]["pin"]["status"] == "pass"
    assert summary["deepseek"]["verdict"] == "green"
    issue_body = _REPORT.body("deepseek", summary["deepseek"], "")
    assert "| turn | skipped | skipped |" in issue_body
    assert "| cancel | skipped | skipped |" in issue_body


def test_the_smoke_parametrization_contains_only_supported_pairs():
    ids = set(_PROBE.SMOKE_CASE_IDS)
    for backend in _PROBE._NO_TURN:
        assert {case for case in ids if case.startswith(f"{backend}-")} == {
            f"{backend}-resume",
            f"{backend}-close",
        }
    source = inspect.getsource(_PROBE.test_the_harness_passes_the_smoke_scenario)
    assert "xfail" not in source


@pytest.mark.parametrize(
    "version",
    ["0.115.0", "0.2.2-rc.5", "1.0.0+build.7", "v1.62.0"],
)
def test_a_release_shaped_version_reaches_the_issue_as_is(version):
    assert _REPORT.safe_version(version) == version


@pytest.mark.parametrize(
    "version",
    ["", "1.0 [x](https://e.invalid)", "1.0`", "1.0\n@someone", "1" * 65, None, 7, ["1.0"]],
)
def test_any_other_version_is_missing(version):
    assert _REPORT.safe_version(version) == "missing"


def test_an_untrusted_latest_record_cannot_write_into_the_issue(tmp_path):
    pin, latest = tmp_path / "pin", tmp_path / "latest"
    _record(pin, "claude", "0.113.0")
    hostile = "9.9.9 [see](https://e.invalid) @team"
    latest.mkdir()
    (latest / "versions.json").write_text(
        json.dumps({_REPORT.PACKAGES["claude"]: hostile}), encoding="utf-8"
    )
    record = {
        "ok": True,
        "agent_version": "`x`",
        "scenarios": {
            "turn": {"status": "fail"},
            "cancel": {"status": "<img src=x>"},
            "error": {"status": "fail", "detail": "boom ``` \n# heading"},
        },
    }
    (latest / "claude.json").write_text(json.dumps(record), encoding="utf-8")
    entry = _REPORT.summarize(pin, latest)["claude"]
    assert entry["latest"]["version"] == entry["latest"]["agent_version"] == "missing"
    assert entry["verdict"] == "red-latest"
    assert _REPORT.plan("claude", entry, []) == f"create\t{_REPORT.title('claude', 'missing')}"
    text = _REPORT.body("claude", entry, "")
    assert "e.invalid" not in text and "<img" not in text and "``" not in text
    assert "| cancel | pass | - |" in text
    assert "The session at latest failed: `boom ''' # heading`" in text


def _issue(number, title, state="open", login=None):
    return {"number": number, "title": title, "state": state, "login": login or _REPORT.WATCH_LOGIN}


def test_the_plan_creates_comments_or_closes_only_the_smoke_s_own_issue():
    red = {"verdict": "red-latest", "latest": {"version": "0.117.1", "status": "fail"}}
    green = {"verdict": "green", "latest": {"version": "0.117.1", "status": "pass"}}
    due = _REPORT.title("claude", "0.117.1")
    pin_watch = _issue(1, "claude: pinned 0.113.0, a newer release is out")
    persons = _issue(2, f"claude: {_REPORT.SMOKE_MARK} by hand", login="a-person")
    assert _REPORT.plan("claude", red, [pin_watch, persons]) == f"create\t{due}"
    smoke = _issue(3, _REPORT.title("claude", "0.116.0"))
    assert _REPORT.plan("claude", red, [pin_watch, smoke]) == f"comment\t3\t{due}"
    assert _REPORT.plan("claude", green, [pin_watch, smoke]) == "close\t3"
    assert _REPORT.plan("claude", green, [pin_watch]) == ""


def test_npm_s_stderr_reaches_the_job_log(monkeypatch):
    # A failed `npm ci` / `npm install` must leave npm's own error in the log, and
    # only stdout (parsed by callers, kept off $GITHUB_ENV) is captured.
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout=" out\n")

    monkeypatch.setattr(_INSTALL, "subprocess", SimpleNamespace(run=run, PIPE=subprocess.PIPE))
    assert _INSTALL._npm("ci", cwd=Path(".")) == "out"
    assert seen["stdout"] == subprocess.PIPE
    assert not seen.get("capture_output") and "stderr" not in seen


def test_goose_is_fetched_over_https_only(tmp_path):
    pin = {"version": "1.0.0", "url": "file:///etc/passwd", "sha256": "ab"}
    with pytest.raises(ValueError, match="non-https url: file:///etc/passwd"):
        _INSTALL.install_goose(pin, tmp_path)
    with pytest.raises(ValueError, match="non-https"):
        _INSTALL.install_goose({**pin, "url": "http://x/goose.tar.bz2"}, tmp_path)


def test_a_leg_that_did_not_install_files_nothing_and_fails_the_report(tmp_path, capsys):
    pin, latest, issues, plans = (tmp_path / name for name in ("pin", "latest", "issues", "plan"))
    for backend in _REPORT.PACKAGES:
        _record(pin, backend, "1.0.0")
    # The latest leg's install failed: its directory is empty, or not there at all.
    latest.mkdir()
    issues.mkdir()
    for backend in _REPORT.PACKAGES:
        smoke = _issue(7, _REPORT.title(backend, "1.0.1"))
        (issues / f"{_REPORT.label(backend)}.jsonl").write_text(
            json.dumps(smoke) + "\n", encoding="utf-8"
        )
    out = tmp_path / "summary.json"
    argv = ["--pin", str(pin), "--latest", str(latest), "--out", str(out)]
    code = _REPORT.main(argv + ["--issues", str(issues), "--plan-dir", str(plans)])
    assert code == _REPORT.NO_RUN_EXIT != 0
    assert "no versions.json from the latest run" in capsys.readouterr().err
    summary = json.loads(out.read_text(encoding="utf-8"))
    for backend in _REPORT.PACKAGES:
        assert summary[backend]["latest"]["status"] == "no-run"
        assert summary[backend]["verdict"] == "no-run"
        # No create, no comment and no close: the open smoke issue is left as it is.
        assert (plans / f"{backend}.plan").read_text(encoding="utf-8") == ""
        assert not (plans / f"{backend}.md").exists()
    # Both legs ran: exit 0.
    for backend in _REPORT.PACKAGES:
        _record(latest, backend, "1.0.1")
    assert _REPORT.main(argv) == 0


def test_a_cached_failed_probe_run_backs_no_later_check(monkeypatch):
    # The first check's run failed and was cached; a later check of the same run must
    # still fail rather than read a record of a session that never started. Here, not
    # in the probe module: a test there that calls ``_run`` reaches the adapter gate
    # and must then carry the lane's marker.
    key = ("fake-backend", False, "harness_smoke.py", "")
    failed = {"ok": False, "error": "RuntimeError: no session", "scenarios": {}}
    monkeypatch.setitem(_PROBE._RUNS, key, failed)
    with pytest.raises(AssertionError, match="fake-backend: RuntimeError: no session"):
        _PROBE._run("fake-backend", None, script="harness_smoke.py")
    monkeypatch.setitem(_PROBE._RUNS, key, {**failed, "ok": True})
    assert _PROBE._run("fake-backend", None, script="harness_smoke.py")["ok"] is True


def _driver_hangs(argv, **kwargs):
    raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output=b"started", stderr=b"stuck")


def _driver_writes_nothing(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 1, stdout="started", stderr="stuck")


@pytest.mark.parametrize("driver", [_driver_hangs, _driver_writes_nothing])
def test_a_smoke_run_that_leaves_no_record_starts_the_harness_once(
    driver, monkeypatch, tmp_path, tmp_path_factory
):
    # A hung harness must cost its run bound once, not once per scenario check: six
    # checks x 600 s would outlast the job, which then uploads nothing and the report
    # files nothing. The module's own names alone are rebound (no real git, node or
    # harness), so the same worker's other subprocess users see the real module.
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0) if argv[0] == "git" else driver(argv, **kwargs)

    fake = SimpleNamespace(
        run=run,
        SubprocessError=subprocess.SubprocessError,
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    monkeypatch.setattr(_PROBE, "subprocess", fake)
    monkeypatch.setattr(_PROBE, "shutil", SimpleNamespace(which=lambda name: f"/fake/bin/{name}"))
    monkeypatch.setitem(_PROBE._ADAPTERS, "fake-backend", [])
    monkeypatch.setattr(_PROBE, "_RUNS", {})
    out = tmp_path / "records"
    monkeypatch.setenv(_PROBE.SMOKE_OUT_ENV, str(out))
    for _ in range(2):
        with pytest.raises(AssertionError, match=r"(?s)fake-backend: .*started\nstuck"):
            _PROBE._run("fake-backend", tmp_path_factory, script="harness_smoke.py")
    assert [argv[0] for argv in calls] == ["git", _PROBE.sys.executable]
    record = _PROBE._RUNS[("fake-backend", False, "harness_smoke.py", "")]
    assert record["ok"] is False
    # No record reaches the report: it shows the harness missing, a red.
    assert not out.exists()


def test_the_workflow_writes_issues_from_the_report_job_alone():
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    assert "permissions" not in jobs["smoke"]
    assert jobs["report"]["permissions"] == {"contents": "read", "issues": "write"}
    # No secret reaches the stub-backed runs.
    assert "secrets." not in _WORKFLOW.read_text(encoding="utf-8")
    # The unlocked latest leg restores and saves no cache.
    for step in jobs["smoke"]["steps"]:
        uses = step.get("uses", "")
        if uses.startswith("astral-sh/setup-uv"):
            assert step["with"]["enable-cache"] == "${{ matrix.versions == 'pin' }}"
        if uses.startswith("actions/setup-node"):
            assert "cache" not in step.get("with", {})
    # A red at latest is the report's to judge, not the run's; an install still fails it.
    steps = {step.get("name", ""): step for step in jobs["smoke"]["steps"]}
    smoke = steps["Run the smoke scenarios"]
    assert smoke["continue-on-error"] == "${{ matrix.versions == 'latest' }}"
    # Each harness hangs at most the probe's run bound once: installs plus every
    # smoke harness hanging still ends inside the job, so its records upload.
    run_s = inspect.signature(_PROBE._run).parameters["run_s"].default
    installs_s = 15 * 60
    budget_s = jobs["smoke"]["timeout-minutes"] * 60
    assert budget_s >= installs_s + len(_PROBE.SMOKE_BACKENDS) * run_s + 10 * 60
    install = steps["Install the adapters (${{ matrix.versions }})"]
    assert "continue-on-error" not in install
    # versions.json reaches the records only once every setup step has passed.
    copy = 'cp "$RUNNER_TEMP/adapters/versions.json" "$HARNESS_SMOKE_OUT/versions.json"'
    assert copy in smoke["run"]
    assert "HARNESS_SMOKE_OUT=" in install["run"] and "cp " not in install["run"]
    # The report's "a leg did not run" exit fails the job after the plans are acted on.
    report = {step.get("name", ""): step for step in jobs["report"]["steps"]}
    act = report["Open, update or close each harness's smoke issue"]
    assert act["env"]["REPORT_EXIT"] == "${{ steps.merge.outputs.report_exit }}"
    assert 'if [ "$REPORT_EXIT" = 3 ]' in act["run"]
    # Mondays, before KAS Node Watch's 15:00 run reads the same labels.
    assert workflow[True]["schedule"] == [{"cron": "0 12 * * 1"}]


def test_the_smoke_sessions_ask_no_permission_mode():
    # The permission scenario checks the mode Crew's own seed starts claude in, the
    # one every Crew caller gets, so the driver must not choose one itself.
    source = (_ROOT / "test/real_adapters/harness_probe/harness_smoke.py").read_text(
        encoding="utf-8"
    )
    assert "permission_mode" not in source
