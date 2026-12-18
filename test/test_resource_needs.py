"""Tests for ``resource_status(needs=[...])``: one read-only check per need, one line each.

The disk check runs as shipped against temp work trees; the deferral,
deadline, cap and dedupe cases stand a blocking check in for the disk one, so
the timing comes from an event, not a sleep.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from kiro_crew import resource_needs as rn
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.validation import MCP_CORE_SCHEMAS, ValidationError, validate_tool_args

DISK_REFUSED = "  Disk: refused (not a directory under agent.subagent_cwd_allowed_roots)"

TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


@pytest.fixture(autouse=True)
def fresh_pools(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Each case gets its own check pool, so a thread another case left blocked
    (and still holding a slot) never fills this case's pool, in any test order."""
    _floor_monkeypatch.setattr(rn, "_WALL_SLACK_SECS", FALLBACK_TIMEOUT_SECS)
    _floor_monkeypatch.setattr(
        rn,
        "_CHECK_SLOTS",
        {kind: threading.BoundedSemaphore(rn.POOL_SIZE) for kind in rn._CHECK_SLOTS},
    )


@pytest.fixture
def release() -> Iterator[threading.Event]:
    """Ends every blocking check a case started, pass or fail."""
    event = threading.Event()
    yield event
    event.set()


def _blocking(release: threading.Event, calls: list[str] | None = None) -> Callable[..., str]:
    def check(arg: str = "") -> str:
        if calls is not None:
            calls.append(arg)
        assert release.wait(FALLBACK_TIMEOUT_SECS)
        return "ready"

    return check


def _block(needs: list[str]) -> list[str]:
    lines = rn.need_lines(needs)
    assert lines[0].startswith("Task needs")
    return lines[1:]


def test_no_needs_adds_nothing() -> None:
    assert rn.need_lines([]) == []
    assert rn.need_lines(["", "  "]) == []


def test_handler_output_is_unchanged_without_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.mcp_tools import spawn

    started: list[object] = []
    monkeypatch.setattr(rn, "start", lambda needs: started.append(needs))
    for args in ({}, {"needs": []}):
        assert isinstance(spawn.resource_status("resource_status", args), str)
    assert started == []
    # All-blank needs reach ``start``, which answers None: the plain text comes back.
    assert isinstance(spawn.resource_status("resource_status", {"needs": [" "]}), str)
    assert started == [[" "]]


def test_the_handler_defers_and_never_holds_the_worker(
    release: threading.Event, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_shared_calls import DeferredTool, drive_deferred
    from kiro_crew.mcp_tools import spawn

    # The default bound: the event, not a short timeout, ends the check, so a
    # slow start cannot turn the answer into "timed out" (D7).
    monkeypatch.setattr(rn, "_check_disk", _blocking(release))
    plain = spawn.resource_status("resource_status", {})
    deferred = spawn.resource_status("resource_status", {"needs": [f"disk:{tmp_path}"]})
    assert isinstance(deferred, DeferredTool)
    # The check is still blocked, so a step answers "not yet" instead of waiting.
    assert deferred.step() is None
    release.set()
    text = drive_deferred(deferred)
    assert "Task needs" not in plain
    assert text.split("\n\nTask needs")[1].endswith("Disk: ready")


def test_schema_bounds() -> None:
    schema = MCP_CORE_SCHEMAS["resource_status"]
    (field,) = schema.fields
    from kiro_crew.mcp_tools.spawn_parts.schemas import schemas

    (tool,) = [t for t in schemas() if t["name"] == "resource_status"]
    advertised = tool["inputSchema"]["properties"]["needs"]
    assert (advertised["maxItems"], advertised["items"]["maxLength"]) == (
        field.max_items,
        field.item_max_len,
    )
    for removed in ("github", "ci:", "aws", "pod"):
        assert removed not in advertised["description"]
    assert validate_tool_args({}, schema) == {}
    assert validate_tool_args({"needs": ["disk:/w"]}, schema) == {"needs": ["disk:/w"]}
    for bad in (
        {"needs": "disk:/w"},
        {"needs": [1]},
        {"needs": ["disk:/w"] * (field.max_items + 1)},
        {"needs": ["x" * (field.item_max_len + 1)]},
        {"bogus": 1},
    ):
        with pytest.raises(ValidationError):
            validate_tool_args(bad, schema)


@pytest.mark.parametrize(
    "need,why",
    [
        ("disk:relative", "not a directory under"),
        ("disk:", "not a directory under"),
        ("foo", "not recognized"),
    ],
)
def test_a_refused_need_starts_no_check(
    need: str, why: str, release: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(rn, "_check_disk", _blocking(release, calls))
    run = rn.start([need])
    assert run is not None and run.settled()
    (line,) = run.lines()[1:]
    assert "refused (" in line and why in line
    assert calls == []


@pytest.mark.parametrize(
    "need,kind",
    [
        ("github", "github"),
        ("ci:kirodotdev/KiroCrew", "ci"),
        ("aws", "aws"),
        ("net:github.com", "net"),
        ("pod:demo", "pod"),
    ],
)
def test_a_removed_need_is_unknown_and_starts_nothing(
    need: str, kind: str, release: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(rn, "_check_disk", _blocking(release, calls))
    run = rn.start([need])
    # Settled on start: every runnable need gets a pending check, so none was started.
    assert run is not None and run.settled()
    assert run.lines()[1] == (f"  Need '{kind}': refused (not recognized; known: disk:<path>)")
    assert calls == []


def test_an_unknown_need_echoes_only_a_plain_word() -> None:
    (plain,) = _block(["foo"])
    assert "'foo'" in plain
    (secret,) = _block([TOKEN])
    assert TOKEN not in secret and "?" in secret


@pytest.mark.parametrize(
    "case,guard_accepts",
    [
        ("in-root dir", True),
        ("in-root missing", False),
        ("outside", False),
        ("..", False),
        ("link A to B", True),
        ("link out", False),
        ("link out missing", False),
        ("case-only sibling", False),
        ("relative", False),
    ],
)
def test_disk_uses_spawn_cwd_guard(
    case: str, guard_accepts: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import resource_status
    from kiro_crew.subagent import validate_cwd
    from kiro_crew.testing.links import make_dir_link

    base = tmp_path.resolve()
    root_a, root_b, outside = (base / name for name in ("RootA", "root-b", "outside"))
    child = root_a / "child"
    for directory in (child, root_b, outside):
        directory.mkdir(parents=True)
    paths = {
        "in-root dir": child,
        "in-root missing": root_a / "missing",
        "outside": outside,
        "..": root_a / ".." / outside.name,
        "case-only sibling": base / "roota",
        "relative": Path("relative"),
    }
    if case.startswith("link "):
        target = {"link A to B": root_b, "link out": outside, "link out missing": base / "missing"}[
            case
        ]
        paths[case] = root_a / "link"
        if case == "link out missing":
            # A link to a missing target is made by removing the target after
            # linking: Windows cannot create a directory link to nothing.
            target.mkdir()
        make_dir_link(paths[case], target)
        if case == "link out missing":
            target.rmdir()
    if case == "case-only sibling":
        paths[case].mkdir(exist_ok=True)
    roots = [str(root_a), str(root_b)]
    monkeypatch.setattr(rn, "_allowed_roots", lambda: roots)
    measured: list[str] = []

    def measure(path: str) -> resource_status.TempHeadroom:
        measured.append(path)
        return resource_status.TempHeadroom(path, 50, 75, 3000)

    monkeypatch.setattr(resource_status, "temp_headroom", measure)
    path = str(paths[case])
    resolved, error = validate_cwd(path, roots)
    (line,) = _block([f"disk:{path}"])
    if IS_WINDOWS and case in {"link A to B", "case-only sibling"}:
        # The disk pre-check refuses reparse points and case-mismatched input even
        # when Windows resolves them to a directory the cwd guard accepts.
        assert line == DISK_REFUSED
        assert measured == []
    else:
        assert (not error) == guard_accepts
        if error:
            assert line == DISK_REFUSED
            assert measured == []
        else:
            assert line == f"  Disk: {resolved}, 50% space free, 75% inodes free (3000 inodes)"
            assert measured == [resolved]


@pytest.mark.parametrize(
    "case", ["outside", "case-only sibling", "no roots", "UNC", "..", "relative", "non-printable"]
)
def test_disk_precheck_refuses_before_the_cwd_guard(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    root = tmp_path / "workspace"
    path = {
        "outside": str(tmp_path / "outside"),
        "case-only sibling": str(tmp_path / "Workspace"),
        "no roots": str(root),
        "UNC": "//server/share/file",
        "..": str(root / "existing" / ".."),
        "relative": "relative/path",
        "non-printable": str(root / "a\nb"),
    }[case]
    realpaths: list[str] = []
    calls: list[str] = []
    roots = [] if case == "no roots" else [str(root)]
    monkeypatch.setattr(rn, "_allowed_roots", lambda: roots)
    monkeypatch.setattr(rn, "_realpath", lambda value: realpaths.append(value) or value)
    monkeypatch.setattr(rn, "_validate_cwd", lambda cwd, _: (calls.append(cwd) or cwd, ""))
    assert _block([f"disk:{path}"]) == [DISK_REFUSED]
    assert calls == []
    assert realpaths == (roots if case in {"outside", "case-only sibling"} else [])


@pytest.mark.parametrize("reparse_at_leaf", [False, True])
def test_windows_disk_refuses_a_reparse_point_before_the_cwd_guard(
    reparse_at_leaf: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    root = tmp_path / "workspace"
    parent = root / "parent"
    path = parent / "leaf"
    reparse = path if reparse_at_leaf else parent
    monkeypatch.setattr(rn, "IS_WINDOWS", True)
    monkeypatch.setattr(rn, "_allowed_roots", lambda: [str(root)])
    screened: list[str] = []
    monkeypatch.setattr(
        rn,
        "_is_reparse_point",
        lambda value: screened.append(value) or value == str(reparse),
    )
    calls: list[str] = []
    monkeypatch.setattr(rn, "_validate_cwd", lambda cwd, _: (calls.append(cwd) or cwd, ""))
    assert _block([f"disk:{path}"]) == [DISK_REFUSED]
    assert screened == ([str(parent), str(path)] if reparse_at_leaf else [str(parent)])
    assert calls == []


@pytest.mark.parametrize("result", ["exception", "non-printable", "unmeasurable"])
def test_disk_handles_guard_and_measurement_failures(
    result: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import resource_status

    def guard(path: str, _roots: list[str]) -> tuple[str, str]:
        if result == "exception":
            raise RuntimeError("details of the refused path")
        return (f"{path}\nname" if result == "non-printable" else path, "")

    monkeypatch.setattr(rn, "_allowed_roots", lambda: [str(tmp_path)])
    monkeypatch.setattr(rn, "_validate_cwd", guard)
    monkeypatch.setattr(resource_status, "temp_headroom", lambda _: None)
    expected = (
        "  Disk: unreadable (cannot be measured)" if result == "unmeasurable" else DISK_REFUSED
    )
    assert _block([f"disk:{tmp_path}"]) == [expected]


def test_a_check_that_raises_is_unreadable_not_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_path: str) -> str:
        raise OSError(TOKEN)

    monkeypatch.setattr(rn, "_check_disk", broken)
    (line,) = _block([f"disk:{tmp_path}"])
    # The type only: an exception's text can carry what a check read.
    assert line == "  Disk: unreadable (OSError)"


def test_a_hung_check_reads_timed_out(
    release: threading.Event, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The event holds the check past any deadline, so a zero bound is exact (D7).
    monkeypatch.setattr(rn, "DISK_CHECK_TIMEOUT_SECS", 0)
    monkeypatch.setattr(rn, "_WALL_SLACK_SECS", 0)
    monkeypatch.setattr(rn, "_check_disk", _blocking(release))
    assert _block([f"disk:{tmp_path / 'stalled'}"]) == ["  Disk: unreadable (timed out)"]


def test_the_deadline_covers_the_disk_check(
    manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    manual_clock.install(monkeypatch, rn)
    before = manual_clock.monotonic()
    run = rn.NeedsRun([])
    assert run.deadline == before + rn.DISK_CHECK_TIMEOUT_SECS + rn._WALL_SLACK_SECS


def test_running_checks_share_a_cap(
    release: threading.Event, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    need = f"disk:{tmp_path}"
    monkeypatch.setattr(rn, "_CHECK_SLOTS", {"disk": threading.BoundedSemaphore(1)})
    monkeypatch.setattr(rn, "_check_disk", _blocking(release))
    first = rn.start([need])
    assert first is not None
    second = rn.start([need])
    try:
        assert second is not None
        # Admission reserves slots synchronously, before the threads start.
        assert second.lines()[1].endswith("unreadable (too many earlier checks still running)")
    finally:
        release.set()
        first.wait()
        if second is not None:
            second.wait()
    assert all(line.endswith(": ready") for line in first.lines()[1:])
    assert _block([need])[0].endswith(": ready")


def test_a_repeated_need_runs_once(
    release: threading.Event, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    release.set()
    monkeypatch.setattr(rn, "_check_disk", _blocking(release, calls))
    need = f"disk:{tmp_path}"
    lines = _block([need, need, f" {need} "])
    assert lines == ["  Disk: ready"]
    assert calls == [str(tmp_path)]


def test_many_needs_answer_in_one_bound(
    release: threading.Event, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rn, "DISK_CHECK_TIMEOUT_SECS", 0)
    monkeypatch.setattr(rn, "_WALL_SLACK_SECS", 0)
    monkeypatch.setattr(rn, "_check_disk", _blocking(release))
    (field,) = MCP_CORE_SCHEMAS["resource_status"].fields
    disks = [f"disk:{tmp_path / f'p{i}'}" for i in range(field.max_items)]
    lines = _block(disks)
    assert len(lines) == field.max_items
    assert all(line.endswith(": unreadable (timed out)") for line in lines)


def test_disk_works_in_a_fresh_interpreter(tmp_path: Path) -> None:
    """The tool server imports this module without the rest of the suite: the cwd
    guard must resolve through its own facade there too, or every disk need is refused."""

    code = (
        "import sys\n"
        "from kiro_crew import resource_needs as rn\n"
        "rn._allowed_roots = lambda: [sys.argv[1]]\n"
        "print(rn.need_lines(['disk:' + sys.argv[1]])[1])\n"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(rn.__file__).resolve().parents[1])}
    out = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout
    assert "space free" in out, out
