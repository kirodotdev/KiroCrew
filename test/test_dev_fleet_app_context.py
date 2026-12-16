"""Dev Fleet per-worktree context and the fleet payload's honesty fields.

Covers issue and ticket links, the purpose one-liner, the payload fields that
disclose where pods cannot run, the CLI entry point the pods use, and pod-down.
"""

from __future__ import annotations

import json
import sys
import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import gateway_cutover_facade as cutover_mod
import pytest
from dev_fleet_app_helpers import _reset_shutdown_admission_state  # noqa: F401 - fixture
from dev_fleet_app_helpers import _sweep_staged_sync_tempdirs  # noqa: F401 - fixture
from dev_fleet_app_helpers import _venv_maps_to_the_synced_checkout  # noqa: F401 - fixture
from dev_fleet_host_fixtures import backend_pointer_fixture  # noqa: F401 - fixture
from dev_fleet_pod_cli_helpers import _pod_cli_reads_the_runtime  # noqa: F401 - fixture

import kiro_crew.apps.builtins.dev_fleet.server as mod
from kiro_crew import platform_compat
from kiro_crew.apps import backend_sdk
from kiro_crew.apps.builtins.dev_fleet import fleet_state as fleet_state_mod
from kiro_crew.apps.builtins.dev_fleet import live as live_mod
from kiro_crew.apps.builtins.dev_fleet import pod_cli as pod_cli_mod
from kiro_crew.apps.builtins.dev_fleet import repository as repository_mod
from kiro_crew.apps.builtins.dev_fleet import runtime as runtime_mod
from kiro_crew.apps.builtins.dev_fleet import worktree_ops as worktree_ops_mod
from kiro_crew.pod import runtime as pinned_rt
from kiro_crew.testing.module_table import load_private_copy
from kiro_crew.testing.synthetic_credentials import github_classic

# The fleet payload is the backend's: its pointer read goes to Kiro Crew's route.
pytestmark = pytest.mark.usefixtures("backend_pointer")

# Per-worktree context: issue/ticket links + purpose one-liner


# --- issue-ref extraction ---
def test_extract_issue_refs_keyworded_and_bare_with_dedup():
    txt = "Fixes #12, Closes #34 and Resolves #56. See also #12 and bare #78."
    assert mod._extract_issue_refs(txt) == [12, 34, 56, 78]


def test_extract_issue_refs_rejects_hex_and_alnum_and_empty():
    # #fff / #1a2b (colours) and #12abc must NOT be parsed as issue refs.
    assert mod._extract_issue_refs("colour #fff border #1a2b tag #12abc") == []
    assert mod._extract_issue_refs("") == []
    assert mod._extract_issue_refs(None) == []  # type: ignore[arg-type]


def test_extract_issue_refs_boundaries():
    # Trailing punctuation / parens still yield the number.
    assert mod._extract_issue_refs("bump (#120) then #7.") == [120, 7]


# --- ticket-id extraction ---
def test_extract_ticket_ids_matches_and_dedups():
    txt = "TT-123 blocked by JIRA-4567; TT-123 again; PROJECT-9"
    assert mod._extract_ticket_ids(txt) == ["TT-123", "JIRA-4567", "PROJECT-9"]


def test_extract_ticket_ids_none_present():
    assert mod._extract_ticket_ids("no tickets here, just words") == []
    assert mod._extract_ticket_ids("") == []


# --- ticket-url template rendering ---
def test_render_ticket_url_with_template():
    assert mod._render_ticket_url("https://t.example/{id}", "TT-9") == "https://t.example/TT-9"


def test_render_ticket_url_empty_or_no_placeholder_returns_none():
    assert mod._render_ticket_url("", "TT-9") is None
    assert mod._render_ticket_url("https://t.example/browse", "TT-9") is None


# --- version-bump detection + summary pick ---
def test_is_version_bump():
    assert mod._is_version_bump("chore: bump version to 1.2.3") is True
    assert mod._is_version_bump("Bump version") is True
    assert mod._is_version_bump("1.2.3") is True
    assert mod._is_version_bump("release 2.0.0") is True
    assert mod._is_version_bump("feat: add pagination") is False


def test_pick_summary_skips_version_bumps():
    subjects = ["chore: bump version 1.2.3", "feat: add real feature", "wip"]
    assert mod._pick_summary(subjects) == "feat: add real feature"


def test_pick_summary_falls_back_to_latest_when_all_bumps():
    subjects = ["chore: bump version 1.2.3", "release 1.2.2"]
    assert mod._pick_summary(subjects) == "chore: bump version 1.2.3"
    assert mod._pick_summary([]) is None


# --- html origin parsing (issue link base) ---
def test_parse_html_repo_base_variants():
    p = mod._parse_html_repo_base
    assert p("git@github.com:kirodotdev/KiroCrew.git") == "https://github.com/kirodotdev/KiroCrew"
    assert (
        p("https://github.com/kirodotdev/KiroCrew.git") == "https://github.com/kirodotdev/KiroCrew"
    )
    assert p("https://github.com/kirodotdev/KiroCrew") == "https://github.com/kirodotdev/KiroCrew"
    assert (
        p("ssh://git@github.com/kirodotdev/KiroCrew.git")
        == "https://github.com/kirodotdev/KiroCrew"
    )
    assert p("") is None
    assert p("not a url") is None


# --- _pr_query_one carries title, hides body, and _redact_pr drops internals ---
@pytest.mark.asyncio
async def test_pr_query_one_carries_title_and_hides_body():
    payload = json.dumps(
        [
            {
                "number": 42,
                "state": "OPEN",
                "url": "https://github.com/o/r/pull/42",
                "isDraft": False,
                "title": "My PR title",
                "body": "Fixes #7",
                "headRefOid": "a" * 40,
            }
        ]
    )
    with patch.object(
        runtime_mod, "_run_cmd", new_callable=AsyncMock, return_value=(0, payload, "")
    ):
        pr = await mod._pr_query_one("o/r", "feat/x")
    assert pr is not None
    assert pr["title"] == "My PR title"
    assert pr["_body"] == "Fixes #7"
    assert pr["_head_oid"] == "a" * 40
    assert "body" not in pr  # moved to internal _body
    assert "headRefOid" not in pr
    redacted = mod._redact_pr(pr)
    assert redacted["title"] == "My PR title"
    assert redacted["number"] == 42
    assert "_body" not in redacted  # internal fields dropped from payload
    assert "_repo" not in redacted
    assert "_head_oid" not in redacted


# --- _build_context: parses PR body + commits, builds links ---
@pytest.mark.asyncio
async def test_build_context_parses_pr_body_and_commits():
    log = (
        "feat(dev-fleet): surface context\x1fFixes #147\nrelated #99\x1e"
        "wip TT-5 progress\x1f\x1e"
    )
    with (
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value=log),
        patch.object(
            fleet_state_mod,
            "_html_repo_base",
            new_callable=AsyncMock,
            return_value="https://github.com/kirodotdev/KiroCrew",
        ),
        patch.object(
            repository_mod,
            "_load_dev_fleet_cfg",
            return_value={"ticket_url_template": "https://t.example/{id}"},
        ),
    ):
        ctx = await mod._build_context("feat/thing", "/wt/thing", {"_body": "Closes #147\nsee #12"})
    # ordered-unique across pr body + commit subjects + commit bodies
    assert [i["number"] for i in ctx["issues"]] == [147, 12, 99]
    assert ctx["issues"][0]["url"] == "https://github.com/kirodotdev/KiroCrew/issues/147"
    assert [t["id"] for t in ctx["tickets"]] == ["TT-5"]
    assert ctx["tickets"][0]["url"] == "https://t.example/TT-5"
    assert ctx["summary"] == "feat(dev-fleet): surface context"


@pytest.mark.asyncio
async def test_build_context_graceful_when_git_fails():
    # git log fails (returns None) and there is no PR — issues empty, but a
    # ticket in the BRANCH NAME still resolves; never raises.
    with (
        patch.object(
            repository_mod, "_upstream_remote", new_callable=AsyncMock, return_value="origin"
        ),
        patch.object(repository_mod, "_git", new_callable=AsyncMock, return_value=None),
        patch.object(fleet_state_mod, "_html_repo_base", new_callable=AsyncMock, return_value=None),
        patch.object(repository_mod, "_load_dev_fleet_cfg", return_value={}),
    ):
        ctx = await mod._build_context("TT-42-fix-thing", "/wt/x", None)
    assert ctx["issues"] == []
    assert [t["id"] for t in ctx["tickets"]] == ["TT-42"]
    assert ctx["tickets"][0]["url"] is None  # no template configured
    assert ctx["summary"] is None


@pytest.mark.asyncio
async def test_context_cached_skips_main_and_base():
    empty = {"issues": [], "tickets": [], "summary": None}
    assert await mod._context_cached(None, "/wt", None) == empty
    assert await mod._context_cached(mod.BASE_BRANCH, "/wt", None) == empty


@pytest.mark.asyncio
async def test_context_cached_serves_from_cache(monkeypatch):
    calls = []

    async def fake_build(branch, path, pr, facts_key=None):
        calls.append(branch)
        return {"issues": [{"number": 1, "url": None}], "tickets": [], "summary": "s"}

    monkeypatch.setattr(fleet_state_mod, "_build_context", fake_build)
    mod._CTX_CACHE.pop("feat/cache-me", None)
    try:
        a = await mod._context_cached("feat/cache-me", "/wt", None)
        b = await mod._context_cached("feat/cache-me", "/wt", None)
        assert a == b
        assert len(calls) == 1  # second call served from cache
    finally:
        mod._CTX_CACHE.pop("feat/cache-me", None)


# --- fleet payload carries the new context fields per worktree ---
@pytest.mark.asyncio
async def test_build_fleet_payload_has_context_fields():
    sentinel = {
        "issues": [{"number": 147, "url": "https://github.com/o/r/issues/147"}],
        "tickets": [{"id": "TT-5", "url": None}],
        "summary": "feat: do the thing",
    }
    worktrees = [
        {"path": "/repo", "branch": "main", "is_main": True},
        {"path": "/repo-wt-x", "branch": "feat/x", "is_main": False},
    ]
    ginfo = {
        "branch": "feat/x",
        "head": "abc1234",
        "dirty": False,
        "ahead": 0,
        "behind": 0,
        "last_updated_at": 111,
    }
    pr = {"number": 9, "state": "OPEN", "url": "u", "title": "T"}
    with (
        patch.object(live_mod, "_live_worktree_path", new_callable=AsyncMock, return_value=None),
        patch.object(
            repository_mod, "_discover_worktrees", new_callable=AsyncMock, return_value=worktrees
        ),
        patch.object(runtime_mod, "_load_cfg", return_value=None),
        patch.object(repository_mod, "_git_info", new_callable=AsyncMock, return_value=ginfo),
        patch.object(fleet_state_mod, "_pr_status_cached", new_callable=AsyncMock, return_value=pr),
        patch.object(repository_mod, "_git_ahead", new_callable=AsyncMock, return_value=0),
        patch.object(
            fleet_state_mod, "_context_cached", new_callable=AsyncMock, return_value=sentinel
        ),
    ):
        fleet = await mod._build_fleet()
    rows = {w["name"]: w for w in fleet["worktrees"]}
    feat = rows["repo-wt-x"]
    assert feat["issues"] == sentinel["issues"]
    assert feat["tickets"] == sentinel["tickets"]
    assert feat["summary"] == "feat: do the thing"
    assert feat["pr"]["title"] == "T"  # title carried into the payload
    # main row still present and carries empty context (no crash)
    assert rows["main"]["summary"] is None
    assert rows["main"]["issues"] == []


# Non-Linux honesty: the fleet payload must DISCLOSE that pods cannot run here,
# and must still report build state (a plain filesystem fact).
async def _fleet_with(worktrees, **patches):
    """Build a fleet payload with everything external stubbed out."""
    ginfo = {
        "branch": "feat/x",
        "head": "abc1234",
        "dirty": False,
        "ahead": 0,
        "behind": 0,
        "last_updated_at": 111,
    }
    defaults = {
        "_live_worktree_path": AsyncMock(return_value=None),
        "_discover_worktrees": AsyncMock(return_value=worktrees),
        "_git_info": AsyncMock(return_value=ginfo),
        "_pr_status_cached": AsyncMock(return_value=None),
        "_git_ahead": AsyncMock(return_value=0),
        "_context_cached": AsyncMock(return_value={"issues": [], "tickets": [], "summary": None}),
        # No test here starts a real pod CLI: a listing must be given to be read.
        "listing": AsyncMock(side_effect=pod_cli_mod.PodCliError("no pod CLI in this test")),
    }
    owners = {
        "_live_worktree_path": live_mod,
        "_discover_worktrees": repository_mod,
        "_git_info": repository_mod,
        "_pr_status_cached": fleet_state_mod,
        "_git_ahead": repository_mod,
        "_context_cached": fleet_state_mod,
        "_POD_AVAILABLE": runtime_mod,
        "_POD_IMPORTED": runtime_mod,
        "_POD_ERROR": runtime_mod,
        "_load_cfg": runtime_mod,
        "listing": pod_cli_mod,
    }
    with ExitStack() as stack:
        for attr, repl in defaults.items():
            stack.enter_context(patch.object(owners[attr], attr, repl))
        for attr, value in patches.items():
            stack.enter_context(patch.object(owners[attr], attr, value))
        return await mod._build_fleet()


def _pod_row(name: str, port: int, health: int) -> dict:
    """One ``pod ls --json`` row, as the pinned CLI prints it."""
    return {"name": name, "port": port, "health": health, "unit": f"u-{name}", "home": f"/h/{name}"}


@pytest.mark.asyncio
async def test_fleet_pod_health_is_identity_gated_not_a_bare_port_probe():
    """A squatter's 200 must not paint this worktree's row healthy.

    A pod's port (derived across 199 slots, or pinned by hand) is often held by
    another pod or the live gateway, so the row reads health from the identity-gated
    probe, which needs the pod NAME as well as the port: the ``pod ls --json`` row of
    that name (``test_the_pod_listing_health_is_the_identity_gated_probe`` pins the
    CLI's side). The app never probes the port itself.
    """
    foreign = pinned_rt.HEALTH_FOREIGN
    rows = {"repo-wt-x": _pod_row("repo-wt-x", 7811, foreign)}
    listing = AsyncMock(return_value=pod_cli_mod.PodListing(rows, ()))
    bare_probe = MagicMock()
    with patch.object(pinned_rt, "health", bare_probe):
        fleet = await _fleet_with(
            [{"path": "/repo-wt-x", "branch": "feat/x", "is_main": False}],
            _POD_AVAILABLE=True,
            _POD_IMPORTED=True,
            listing=listing,
        )

    row = {w["name"]: w for w in fleet["worktrees"]}["repo-wt-x"]
    bare_probe.assert_not_called()
    assert (row["running"], row["port"]) == (True, 7811)
    # Not a 2xx/401/403, so the frontend's `health >= 200` test renders this row
    # as unhealthy rather than as an open pod.
    assert row["health"] == foreign
    assert row["health"] < 200


def test_the_pod_listing_health_is_the_identity_gated_probe(monkeypatch, capsys):
    """The pinned CLI's ``pod ls --json`` health is ``rt.health`` given the pod's NAME."""
    import argparse

    from kiro_crew.pod import cli as pod_cli_host

    seen: list[tuple] = []

    def _health(cfg, name, port, timeout=3):
        seen.append((name, port))
        return pod_cli_host.rt.HEALTH_FOREIGN

    monkeypatch.setattr(pod_cli_host.rt, "active_names", lambda cfg: {"repo-wt-x"})
    monkeypatch.setattr(pod_cli_host.rt, "derive_port", lambda cfg, name: 7811)
    monkeypatch.setattr(pod_cli_host.rt, "health", _health)
    monkeypatch.setattr(
        pod_cli_host, "_limits_of", lambda cfg, name: SimpleNamespace(as_json=lambda: {})
    )
    monkeypatch.setattr(pod_cli_host.read_json, "identity", lambda cfg, name: {})
    monkeypatch.setattr(pod_cli_host.read_json, "provisioned", lambda cfg, name: None)
    pod_cli_host._ls(SimpleNamespace(), argparse.Namespace(json=True, orphans=False))

    assert seen == [("repo-wt-x", 7811)]
    [row] = json.loads(capsys.readouterr().out)
    assert (row["name"], row["port"]) == ("repo-wt-x", 7811)
    assert row["health"] == pod_cli_host.rt.HEALTH_FOREIGN


@pytest.mark.asyncio
async def test_fleet_enumerates_active_pods_once_for_all_worktrees():
    """Fleet polling must not run one full service-manager query per row."""
    listing = AsyncMock(return_value=pod_cli_mod.PodListing({}, ()))
    worktrees = [
        {"path": "/repo", "branch": "main", "is_main": True},
        *[
            {"path": f"/repo-wt-{idx}", "branch": f"feat/{idx}", "is_main": False}
            for idx in range(4)
        ],
    ]
    fleet = await _fleet_with(
        worktrees,
        _POD_AVAILABLE=True,
        _POD_IMPORTED=True,
        listing=listing,
    )

    listing.assert_awaited_once_with(orphans=True, usage=True)
    assert all(not row["running"] for row in fleet["worktrees"])


@pytest.mark.asyncio
async def test_fleet_payload_marks_an_inferred_main_checkout():
    with patch.object(repository_mod, "MAIN_REPO_INFERRED", True):
        fleet = await _fleet_with([{"path": mod.MAIN_REPO, "branch": "main", "is_main": True}])

    assert fleet["main_repo"] == mod.MAIN_REPO
    assert fleet["main_repo_inferred"] is True


@pytest.mark.asyncio
async def test_fleet_payload_redacts_credentials_in_main_repo():
    sensitive = f"/tmp/{github_classic(seed=142)}/checkout"
    with patch.object(repository_mod, "_repo", return_value=sensitive):
        fleet = await _fleet_with([{"path": "/repo", "branch": "main", "is_main": True}])

    assert "ghp_" not in fleet["main_repo"]
    assert "[REDACTED" in fleet["main_repo"]


@pytest.mark.asyncio
async def test_fleet_payload_preserves_ordinary_main_repo_path():
    ordinary = "/home/user/oss/KiroCrew"
    with patch.object(repository_mod, "_repo", return_value=ordinary):
        fleet = await _fleet_with([{"path": "/repo", "branch": "main", "is_main": True}])

    assert fleet["main_repo"] == ordinary


@pytest.mark.asyncio
async def test_fleet_payload_discloses_why_pods_are_unavailable():
    """_POD_ERROR computed but read by NOTHING leaves a non-Linux user with pod
    controls that silently fail. It must reach the payload."""
    reason = "Pods are Linux systemd --user units; this host is darwin."
    fleet = await _fleet_with(
        [{"path": "/repo", "branch": "main", "is_main": True}],
        _POD_AVAILABLE=False,
        _POD_ERROR=reason,
        _load_cfg=lambda: None,
    )
    assert fleet["pods_available"] is False
    assert fleet["pods_unavailable_reason"] == reason


@pytest.mark.asyncio
async def test_fleet_payload_reports_no_reason_when_pods_work():
    fleet = await _fleet_with(
        [{"path": "/repo", "branch": "main", "is_main": True}],
        _POD_AVAILABLE=True,
        _POD_ERROR="",
        _load_cfg=lambda: None,
    )
    assert fleet["pods_available"] is True
    assert fleet["pods_unavailable_reason"] is None


@pytest.mark.parametrize("schtasks", [r"C:\Windows\System32\schtasks.exe", None])
def test_pod_gate_admits_windows_when_task_scheduler_resolves(monkeypatch, schtasks):
    """Windows pods are Task Scheduler tasks, and ``schtasks.exe`` is looked up the way the
    pod CLI looks it up: the backend SDK's fixed-folder ``trusted_system_bin``. With the
    gate false, ``_load_cfg`` is None and the pod identity and removal checks are
    skipped. The gate runs at import, so the test loads a private copy of the module."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        backend_sdk, "trusted_system_bin", lambda name: schtasks if name == "schtasks" else None
    )
    probe = load_private_copy(
        runtime_mod.__name__, f"_dev_fleet_runtime_gate_{uuid.uuid4().hex}", monkeypatch
    )

    if schtasks:
        assert (probe._POD_AVAILABLE, probe._POD_ERROR) == (True, "")
    else:
        assert probe._POD_AVAILABLE is False
        assert "schtasks.exe" in probe._POD_ERROR
        assert "systemd" not in probe._POD_ERROR


@pytest.mark.asyncio
async def test_fleet_payload_says_live_state_is_known_when_the_pointer_reads():
    fleet = await _fleet_with(
        [{"path": "/repo", "branch": "main", "is_main": True}],
        _load_cfg=lambda: None,
    )
    assert fleet["live_state_known"] is True


@pytest.mark.asyncio
async def test_fleet_payload_says_live_state_is_unknown_on_a_pointer_outage():
    """A broker outage must not render as "nothing is live": the rows still come
    back (no badge), and one field says the live/staged state is UNKNOWN so the
    surface can tell the user to check the gateway instead of staging a cutover."""

    async def _down(*, fresh=False):
        raise live_mod.PointerUnavailable("gateway not answering")

    with patch.object(live_mod, "pointer_state", _down):
        fleet = await _fleet_with(
            [{"path": "/repo", "branch": "main", "is_main": True}],
            _load_cfg=lambda: None,
        )
    assert fleet["live_state_known"] is False
    assert fleet["staged_target"] is None
    assert fleet["staged_cancel_available"] is False
    assert len(fleet["worktrees"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("live_path", "verified", "expected"),
    [
        ("/repo", True, True),
        ("/repo", False, False),
        (None, True, True),
    ],
)
async def test_fleet_payload_live_verified_says_whether_the_live_row_is_confirmed(
    live_path, verified, expected
):
    """A live row taken from the pointer alone (a packaged gateway cannot confirm
    it runs that checkout) has live_verified false, so the page shows "live?"
    instead of asserting it. The row keeps is_live for the guards."""

    async def _state(*, fresh=False):
        return live_mod.PointerState(
            live=live_path, staged=None, staged_cancel_available=False, live_verified=verified
        )

    with patch.object(live_mod, "pointer_state", _state):
        fleet = await _fleet_with(
            [{"path": "/repo", "branch": "main", "is_main": True}],
            _load_cfg=lambda: None,
        )
    assert fleet["live_state_known"] is True
    assert fleet["live_verified"] is expected
    assert fleet["worktrees"][0]["is_live"] is (live_path is not None)


# Kiro Crew's own answer (``cutover._staged_cancel_available``) mirrors the cutover's
# cancel branch's own precondition (not can_restart), NOT _gateway_service_active
# (which also goes true for the foreground last resort, where the pointer-only cancel
# still works). Otherwise the dashboard offers a cancel that /make-live refuses with
# staged_cutover_pending.
@pytest.mark.asyncio
async def test_staged_cancel_available_truth_table(monkeypatch):
    # The gateway's own probe: no pointer provider, so this process asks its manager.
    monkeypatch.setattr(cutover_mod, "_POINTER_PROVIDER", None)
    # No service backend at all: nothing to drive, cancel accepted.
    with patch.object(cutover_mod, "_gateway_backend", return_value=None):
        assert await cutover_mod._staged_cancel_available() is True
    # Drivable manager (unit status ok): the cutover refuses the pointer-only
    # cancel, so the payload must say unavailable.
    with (
        patch.object(cutover_mod, "_gateway_backend", return_value=object()),
        patch.object(
            cutover_mod, "_live_user_unit_status", new_callable=AsyncMock, return_value="ok"
        ),
    ):
        assert await cutover_mod._staged_cancel_available() is False
    # Manager present but not drivable (e.g. system unit): cancel accepted,
    # including the foreground-eligible codes, where _gateway_service_active
    # would report True but can_restart stays False.
    with (
        patch.object(cutover_mod, "_gateway_backend", return_value=object()),
        patch.object(
            cutover_mod,
            "_live_user_unit_status",
            new_callable=AsyncMock,
            return_value="no_user_unit",
        ),
    ):
        assert await cutover_mod._staged_cancel_available() is True


# staged_cancel_available: the payload carries Kiro Crew's own answer for the
# pointer-only cancel (its route computes it against the cutover's precondition),
# and only while a stage is pending, so the dashboard never offers a cancel the
# cutover refuses with staged_cutover_pending.
@pytest.mark.asyncio
async def test_fleet_payload_reports_staged_cancel_available_with_stage(backend_pointer):
    backend_pointer.state = live_mod.PointerState(
        live=None, staged="/w/other", staged_cancel_available=True
    )
    fleet = await _fleet_with(
        [{"path": "/repo", "branch": "main", "is_main": True}],
        _load_cfg=lambda: None,
    )
    assert fleet["staged_cancel_available"] is True


@pytest.mark.asyncio
async def test_fleet_payload_staged_cancel_false_without_stage(backend_pointer):
    """No stage pending: the field is False whatever the route says, and it comes
    from the one pointer read the payload takes, so the polled fleet endpoint asks
    nothing more for a control that cannot render anyway."""
    backend_pointer.state = live_mod.PointerState(
        live=None, staged=None, staged_cancel_available=True
    )
    fleet = await _fleet_with(
        [{"path": "/repo", "branch": "main", "is_main": True}],
        _load_cfg=lambda: None,
    )
    assert fleet["staged_cancel_available"] is False
    assert backend_pointer.reads == [False]


# The service facts: whether Restart shows, why not, and the manual command all come
# from the service object of the same pointer read as the rows (Kiro Crew's own
# restart check), never from a probe of the backend's own.
def _gateway_service(**fields) -> "live_mod.GatewayService":
    base = {
        "manager": None,
        "active": False,
        "start_id": None,
        "reason": "the gateway does not run as a systemd --user service",
        "manual_restart_command": "kirocrew restart",
    }
    return live_mod.GatewayService(**{**base, **fields})


_HINT = (
    ". The running gateway does not belong to any known worktree, so "
    "restarting it would not apply a Pull+Build of the main checkout"
)
_UNKNOWN = "the gateway's service state could not be read, so Dev Fleet cannot restart it for you"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("live_path", "service", "expected"),
    [
        pytest.param(
            "/repo",
            _gateway_service(manager="foreground", active=True, start_id="4242", reason=None),
            (True, None, "kirocrew restart"),
            id="active",
        ),
        pytest.param(
            "/repo",
            _gateway_service(),
            (False, "the gateway does not run as a systemd --user service", "kirocrew restart"),
            id="manual-live-known",
        ),
        pytest.param(
            None,
            _gateway_service(),
            (
                False,
                "the gateway does not run as a systemd --user service" + _HINT,
                "kirocrew restart",
            ),
            id="manual-nothing-live",
        ),
        pytest.param("/repo", None, (False, _UNKNOWN, None), id="unread-service"),
    ],
)
async def test_fleet_service_fields_come_from_the_pointer_read(
    backend_pointer, live_path, service, expected
):
    backend_pointer.state = live_mod.PointerState(
        live=live_path, staged=None, staged_cancel_available=False, service=service
    )
    fleet = await _fleet_with(
        [{"path": "/repo", "branch": "main", "is_main": True}],
        _load_cfg=lambda: None,
    )
    assert (
        fleet["gateway_service_active"],
        fleet["gateway_service_reason"],
        fleet["manual_restart"],
    ) == expected
    # One pointer read for the whole payload: the service facts ride on it.
    assert backend_pointer.reads == [False]


@pytest.mark.asyncio
async def test_fleet_service_fields_while_the_pointer_read_fails():
    async def _outage(*, fresh=False):
        raise live_mod.PointerUnavailable("gateway live-target route unreachable")

    with patch.object(live_mod, "pointer_state", _outage):
        fleet = await _fleet_with(
            [{"path": "/repo", "branch": "main", "is_main": True}],
            _load_cfg=lambda: None,
        )
    assert fleet["live_state_known"] is False
    assert fleet["gateway_service_active"] is False
    # Unknown, not "nothing is live": no worktree hint.
    assert fleet["gateway_service_reason"] == _UNKNOWN
    assert fleet["manual_restart"] is None


@pytest.mark.asyncio
async def test_build_state_is_reported_even_where_pods_cannot_run(tmp_path):
    """Regression: has_venv/has_dist sat behind the pod-runnable gate, so every
    worktree showed as "not built" off Linux even when it was fully built.
    They are plain filesystem checks — knowable on every platform."""
    wt = tmp_path / "repo-wt-built"
    binp = wt / ".venv" / ("Scripts" if platform_compat.IS_WINDOWS else "bin")
    binp.mkdir(parents=True)
    exe = binp / ("kirocrew.exe" if platform_compat.IS_WINDOWS else "kirocrew")
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    (wt / "src" / "kiro_crew" / "static" / "dist").mkdir(parents=True)

    fleet = await _fleet_with(
        [
            {"path": str(tmp_path / "repo"), "branch": "main", "is_main": True},
            {"path": str(wt), "branch": "feat/x", "is_main": False},
        ],
        # Pods cannot run, and _load_cfg therefore yields no config — the exact
        # state a macOS or Windows host is in.
        _POD_AVAILABLE=False,
        _POD_ERROR="pods require Linux systemd",
        _load_cfg=lambda: None,
    )
    row = {w["name"]: w for w in fleet["worktrees"]}["repo-wt-built"]
    assert row["has_venv"] is True
    assert row["has_dist"] is True
    # Pod state stays false — it genuinely cannot be known here.
    assert row["running"] is False
    assert row["port"] is None


@pytest.mark.asyncio
async def test_main_checkout_build_state_is_probed(tmp_path):
    """Regression: the build-state probes were gated on ``not is_main``,
    so a fully provisioned MAIN checkout always rendered as unprovisioned —
    during a cutover that reads as "the cutover failed". Build state is a plain
    filesystem check and is knowable for every worktree, main included; only
    the POD-state check legitimately skips main."""
    main_co = tmp_path / "repo"
    binp = main_co / ".venv" / ("Scripts" if platform_compat.IS_WINDOWS else "bin")
    binp.mkdir(parents=True)
    exe = binp / ("kirocrew.exe" if platform_compat.IS_WINDOWS else "kirocrew")
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    (main_co / "src" / "kiro_crew" / "static" / "dist").mkdir(parents=True)

    fleet = await _fleet_with(
        [{"path": str(main_co), "branch": "main", "is_main": True}],
        _POD_AVAILABLE=False,
        _POD_ERROR="pods require Linux systemd",
        _load_cfg=lambda: None,
    )
    (row,) = fleet["worktrees"]
    assert row["is_main"] is True
    assert row["has_venv"] is True
    assert row["has_dist"] is True
    # Pod state still never applies to main.
    assert row["running"] is False
    assert row["port"] is None


@pytest.mark.asyncio
async def test_unstamped_main_venv_reads_built_but_a_worktree_needs_the_stamp(
    tmp_path, monkeypatch
):
    """Regression: Pull + Build rebuilds the MAIN checkout's venv without writing
    the provision stamp, so a stamp-gated probe reported a freshly synced main
    as unbuilt. Main gets the presence-only venv probe; a worktree with the same
    unstamped venv still reads as not built, because provision owns its venv."""
    from kiro_crew.pod import provision as prov

    def _venv(root):
        binp = root / ".venv" / ("Scripts" if platform_compat.IS_WINDOWS else "bin")
        binp.mkdir(parents=True)
        exe = binp / ("kirocrew.exe" if platform_compat.IS_WINDOWS else "kirocrew")
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)

    main_co = tmp_path / "repo"
    wt = tmp_path / "repo-wt-unstamped"
    _venv(main_co)
    _venv(wt)
    # A resolvable build input with no matching stamp: the state of every venv
    # Pull + Build has just rebuilt.
    monkeypatch.setattr(prov, "_is_current", lambda checkout, artifact: False)

    fleet = await _fleet_with(
        [
            {"path": str(main_co), "branch": "main", "is_main": True},
            {"path": str(wt), "branch": "feat/x", "is_main": False},
        ],
        _POD_AVAILABLE=False,
        _POD_ERROR="pods require Linux systemd",
        _load_cfg=lambda: None,
    )
    rows = {w["is_main"]: w for w in fleet["worktrees"]}
    assert rows[True]["has_venv"] is True
    assert rows[False]["has_venv"] is False


# _find_cli must target a RUNNABLE entry point
def test_find_cli_targets_kiro_crew_package(nonbundled_python_without_user_site):
    """_find_cli must invoke the ``kiro_crew`` package (its __main__), not
    ``kiro_crew.cli`` — the latter has no __main__ guard and no-ops silently."""
    import sys

    assert mod._find_cli() == [sys.executable, "-s", "-P", "-m", "kiro_crew"]


def test_kiro_crew_module_entry_actually_runs():
    """The entry point _find_cli uses must actually run main() and emit output.

    Guards the root cause of #220: ``python -m kiro_crew.cli`` imported the
    module, ran no main(), and exited 0 with EMPTY output — so every pod op was
    a silent no-op reported as success. A runnable entry prints usage on --help.
    """
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "kiro_crew", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip(), "entry point produced no output (silent no-op regression)"


# _pod_down post-stop verification
def _down_answer(outcome, *, pin="pinned", refused=None, error=None):
    """What ``kirocrew pod down --json`` prints and exits with for one *outcome*."""
    doc = {
        "name": "kirocrew-wt-x",
        "outcome": outcome,
        "pin": pin,
        "checkout": "/worktrees/kirocrew-wt-x" if pin == "pinned" else None,
        "was_up": None,
        "had_home": None,
        "refused": refused,
        "error": error,
    }
    return (0 if outcome in ("stopped", "reclaimed") else 1), json.dumps(doc), ""


def _pod_down_stubs(answer, **active):
    """The worktree, its guard and one ``pod down`` answer; *active* is ``active_names``."""
    return [
        patch.object(
            repository_mod,
            "_find_worktree",
            new_callable=AsyncMock,
            return_value=({"path": "/worktrees/kirocrew-wt-x"}, None),
        ),
        patch.object(
            worktree_ops_mod, "_pod_checkout_guard", new_callable=AsyncMock, return_value=None
        ),
        patch.object(runtime_mod, "_run_cmd", new_callable=AsyncMock, return_value=answer),
        patch.object(runtime_mod, "_load_cfg", return_value=object()),
        patch.object(runtime_mod, "_POD_AVAILABLE", True),
        patch.object(pinned_rt, "active_names", **active),
    ]


async def _pod_down_with(answer, **active):
    with ExitStack() as stack:
        for cm in _pod_down_stubs(answer, **active):
            stack.enter_context(cm)
        result = await mod._pod_down("kirocrew-wt-x")
        return result, runtime_mod._run_cmd.await_args_list


@pytest.mark.asyncio
async def test_pod_down_fails_closed_when_still_active():
    """A stop the CLI reports must NOT be reported as success if the unit is still up."""
    result, _ = await _pod_down_with(_down_answer("stopped"), return_value={"kirocrew-wt-x"})
    assert result["ok"] is False
    assert "still active" in result["error"]


@pytest.mark.asyncio
async def test_pod_down_ok_when_unit_gone():
    """``stopped`` AND the unit not active -> genuine success, from one pinned stop."""
    result, calls = await _pod_down_with(_down_answer("stopped"), return_value=set())
    assert result == {"ok": True, "error": None}
    [call] = calls
    assert call.args[0][-6:] == [
        "pod",
        "down",
        "kirocrew-wt-x",
        "--json",
        "--expect-checkout",
        "/worktrees/kirocrew-wt-x",
    ]


@pytest.mark.asyncio
async def test_pod_down_fails_closed_when_verify_raises():
    """If the post-stop active-state check errors, fail closed (never claim ok)."""
    result, _ = await _pod_down_with(_down_answer("stopped"), side_effect=RuntimeError("boom"))
    assert result["ok"] is False
    assert "cannot verify pod shutdown" in result["error"]


@pytest.mark.asyncio
async def test_pod_down_leaves_an_unpinned_home_to_pod_prune():
    """No pin at all: nothing this checkout started is there to stop, so Stop succeeds.

    The CLI refused on the pin before anything was stopped, so a HOME left behind
    under no pin stays, for ``kirocrew pod prune``: it is attributable to no checkout.
    """
    answer = _down_answer("failed", pin="absent", refused="expect_checkout", error="no pin")
    result, calls = await _pod_down_with(answer, return_value=set())
    assert result == {"ok": True, "error": None}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_pod_down_of_a_running_pod_with_no_pin_reports_the_failure():
    """A RUNNING pod whose pin is absent was not stopped, and the post-stop liveness check
    says so: Stop never reports success for it."""
    answer = _down_answer("failed", pin="absent", refused="expect_checkout", error="no pin")
    result, _ = await _pod_down_with(answer, return_value={"kirocrew-wt-x"})
    assert result == {"ok": False, "error": "pod still active after shutdown"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        _down_answer("failed", refused="expect_checkout", error="pinned to /elsewhere"),
        _down_answer("failed", pin="unset", refused="expect_checkout", error="no CHECKOUT"),
        _down_answer("failed", pin="unreadable", refused="expect_checkout", error="unreadable"),
        _down_answer("failed", error="stop failed"),
        _down_answer("handed_over", error="a new pod claimed the name"),
    ],
)
async def test_pod_down_reports_every_other_answer_as_not_stopped(answer):
    """Only a pin refusal with NO pin reads as nothing to stop; every other answer that is
    not ``stopped`` or ``reclaimed`` is a failure, with the CLI's outcome and reason."""
    result, _ = await _pod_down_with(answer, return_value=set())
    doc = json.loads(answer[1])
    assert result == {
        "ok": False,
        "error": (
            f"pod 'kirocrew-wt-x' was not stopped: pod down ended {doc['outcome']}: "
            f"{doc['error']}"
        ),
    }


@pytest.mark.asyncio
async def test_pod_down_nonzero_rc_is_failure():
    """A non-zero CLI exit with no answer is surfaced as failure, its output kept."""
    result, _ = await _pod_down_with((1, "", "pod: stop failed"), return_value=set())
    assert result == {"ok": False, "error": "pod: stop failed"}
