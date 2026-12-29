"""``ctx.pods`` (seam level 79): a pinned pod's API, and the owner's sign-in token for it.

What is pinned, per the ruling on the pod seam ("no raw token in app code except for an
owner request"): the capability exists only for a manifest that declares
``permissions.pods`` as the literal ``true``, a staged flag grant an install approves
and an update that adds it holds for the owner, and every call re-reads that grant,
before the pod's lock and again once it holds it; the pin is compared with
``expected_checkout`` under the pod's lock in the hold the call runs in, and a mismatch
or a missing pin refuses with nothing sent; ``api`` returns the pod's answer with the
credential the gateway minted scrubbed out, and the credential is in no log or audit
row; a route that mints, returns or manages a credential is refused with nothing sent,
read or write; ``api`` sends the reads as ``GET`` and, per the owner's ruling that
trusting the app is the consent, the writes as named with their body, and a method
outside ``METHODS`` is refused before the lock, the mint or the send; a hold of the pod's lock ends by one budget however the pod
paces its answer, the mint's included, with the socket closed and the lock free;
``mint_token`` hands the token only to the machine owner's own request, never to an app
token, a teammate or a call with no request; every call writes one Security Event Log
row under ``app:<name>``; a call's exchange runs on the seam's own bounded pool, built
off the event loop, with its caller's context; and nothing of the seam is in the
backend SDK, the sandboxed backend's surface.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import inspect
import json
import logging
import re
import socket
import socketserver
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from redaction_structured_cases import link_token
from shared_crew_host_isolation import host_isolation  # noqa: F401 - a fixture
from teammate_caller import enable_teammates, publish_teammate
from test_pod_api import stub_gateway  # noqa: F401 - a fixture: the pod's private socket

import kiro_crew.platform as crew_platform
from kiro_crew import loopback_http
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import execution, flag_grant, host_exec_grants, manager, pods_cli, pods_grant
from kiro_crew.apps import pods_sdk as pods
from kiro_crew.apps import point_grants
from kiro_crew.apps.app_redaction import redacted_for_app
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.apps.update_consent import widened_permissions
from kiro_crew.dashboard.handlers.source_providers import (
    is_host_owner_dashboard_request,
    is_owner_dashboard_request,
)
from kiro_crew.dashboard.instance_pane_route_class import (
    _DENY_LISTED,
    APP_REFUSED_READS,
    OWNER_ONLY_READS,
)
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.pod import read_json
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import runtime_client
from kiro_crew.pod.config import PodConfig
from kiro_crew.shared_crew import owner as crew_owner
from kiro_crew.shared_crew import people
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "pod-app"
POD = "wt"
OWNER = "U0OWNER"
#: What the stub pod gateway accepts as its credential (``test_pod_api``'s fixture).
FIXTURE_TOKEN = "fixture-token"
#: What a mint answers in the tests that do not reach a pod.
MINTED = "pod-signin-sentinel-74"
#: The client's own mint, kept before any fixture replaces it.
_REAL_MINT = runtime_client.mint_token


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture(autouse=True)
def _pod_plane(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's pod registry, pod homes and data home are its own."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    _floor_monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    _floor_monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    (tmp_path / "env").mkdir()


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The grant holds unless a test sets ``refusal``."""
    state = {"refusal": ""}
    monkeypatch.setattr(pods, "grant_refusal", lambda _app: state["refusal"])
    return state


@pytest.fixture()
def checkout(tmp_path: Path) -> Path:
    """The checkout pod :data:`POD` is pinned to."""
    path = tmp_path / "wts" / POD
    path.mkdir(parents=True)
    rt.write_env_file(PodConfig.load(), POD, {"CHECKOUT": str(path)})
    _hold_both_families()
    return path


def _listener_record(address: str, port: int = 18423) -> Path:
    """Where the pod's gateway records its listener at *address* on *port*."""
    from kiro_crew.instances import run_marker

    run = PodConfig.load().home_dir(POD) / run_marker.RUN_DIR_NAME
    run.mkdir(parents=True, exist_ok=True)
    return run / run_marker.listener_secret_file_name(port, address)


def _hold_both_families(secret: str = "generation-1") -> None:
    """The pod's gateway holds 127.0.0.1 and [::1] on its port, as one generation: the
    port the ``events`` fixture pins and the one the pod's name derives."""
    from kiro_crew.instances import run_marker

    for port in {18423, rt.derive_port(PodConfig.load(), POD)}:
        for address in ("127.0.0.1", "::1"):
            _listener_record(address, port).write_text(secret + "\n")
        live = _listener_record("127.0.0.1", port).with_name(run_marker.secret_file_name(port))
        live.write_text(secret + "\n")


@pytest.fixture()
def events(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What ran, in order: the pod's lock, the pin read, the pod call and the mint.

    After :func:`checkout` planted the pin, so its own lock is not in the record.
    """
    seen: list[str] = []
    real_mutex, real_pin = rt.pod_name_mutex, read_json.pin

    @contextlib.contextmanager
    def _mutex(cfg: PodConfig, name: str) -> Iterator[None]:
        with real_mutex(cfg, name):
            seen.append("lock")
            try:
                yield
            finally:
                seen.append("unlock")

    def _pin(cfg: PodConfig, name: str) -> dict[str, str | None]:
        seen.append("pin")
        return real_pin(cfg, name)

    def _pod_api(cfg: PodConfig, name: str, method: str, path: str, **kw: Any) -> tuple[int, str]:
        if path == "/api/version":
            seen.append("version")
            return 200, json.dumps({"version": POD_VERSION[0]})
        seen.append(f"pod_api {method} {path} write={kw['allow_write']} data={kw['data']}")
        return 200, '{"ok": true}'

    def _mint(cfg: PodConfig, name: str, ttl: str = "2h", *, deadline: float) -> str:
        seen.append(f"mint {ttl}")
        return MINTED

    monkeypatch.setattr(rt, "pod_name_mutex", _mutex)
    monkeypatch.setattr(read_json, "pin", _pin)
    monkeypatch.setattr(rt, "pod_api", _pod_api)
    monkeypatch.setattr(rt, "mint_token", _mint)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, name: 18423)
    monkeypatch.setattr(pods, "_send_id", lambda: "pod-sid")
    return seen


#: The gateway version the test pod reports; a test sets it to try an older pod.
POD_VERSION = ["0.18.0"]

#: The marks every message the seam sends carries: no person typed it.
_MARKS = {"launch_origin": "software", "turn_origin": "agent"}


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def _refused(coro: Any) -> str:
    with pytest.raises(pods.AppPodRefused) as caught:
        _run(coro)
    return caught.value.code


def _api(checkout: Path | str, method: str = "GET", path: str = "/status", **kw: Any) -> Any:
    return pods.AppPodsSDK(APP).api(POD, method, path, expected_checkout=str(checkout), **kw)


def _request(who: str) -> Any:
    """A dashboard request as the token middleware leaves it, for *who*."""
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER)
    request = make_mocked_request("POST", f"/api/apps/{APP}/pod-token", app=app)
    if who == "teammate":
        publish_teammate(request)
        return request
    request["is_dashboard_user"] = True
    request["app"] = APP if who == "app" else ""
    request["user"] = {"owner": OWNER, "app": f"app:{APP}", "stranger": "allowlisted-2"}[who]
    return request


def _mint(checkout: Path | str, request: Any) -> Any:
    sdk_ = pods.AppPodsSDK(APP)
    return sdk_.mint_token(POD, expected_checkout=str(checkout), request=request)


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_the_literal_true_declares_it() -> None:
    for loose in ("true", 1, None):
        assert Permissions.from_dict({"pods": loose}).pods is False
    declared = Permissions.from_dict({"pods": True})
    assert declared.pods is True and declared.to_dict() == {"pods": True}


def test_the_context_carries_the_seam_only_for_a_declaring_app(tmp_path: Path) -> None:
    assert build_app_context(APP, tmp_path, permissions={}).pods is None
    assert build_app_context(APP, tmp_path, permissions={"pods": "true"}).pods is None
    declared = build_app_context(APP, tmp_path, permissions={"pods": True})
    assert isinstance(declared.pods, pods.AppPodsSDK)
    assert declared.pods.app_name == APP
    assert declared.pods.Refused is pods.AppPodRefused
    assert declared.pods.Failed is pods.AppPodFailed


def test_the_grant_is_an_explicit_only_staged_family() -> None:
    family = pods_grant.GRANT_FAMILY
    assert family in point_grants.point_grant_families()
    assert family in point_grants.explicit_only_grant_families()
    assert pods_grant.pods_grant_entries({"pods": True}) == {family: list(pods_grant.GRANT_ENTRIES)}
    assert pods_grant.GRANT_ENTRIES == (pods_grant.GRANT_ENTRY, pods_grant.LIFECYCLE_ENTRY)
    for loose in ({"pods": "true"}, {"pods": 1}, {}):
        assert pods_grant.pods_grant_entries(loose) == {family: []}


def test_the_reading_refuses_in_order_and_when_it_cannot_read(monkeypatch) -> None:
    state: dict[str, Any] = {"declares": True, "approved": True, "enabled": True}

    def _live(name: str) -> AppManifest | None:
        return _manifest(pods=True) if state["declares"] else _manifest()

    monkeypatch.setattr(manager, "get_app_manifest", _live)
    monkeypatch.setattr(
        manager,
        "staged_app_grants",
        lambda _n, _f, read: list(read()) if state["approved"] else [],
    )
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: state["enabled"])
    assert pods.grant_refusal(APP) == ""
    state["enabled"] = False
    assert pods.grant_refusal(APP) == flag_grant.NOT_ENABLED
    state["approved"] = False
    assert pods.grant_refusal(APP) == flag_grant.NOT_APPROVED
    state["declares"] = False
    assert pods.grant_refusal(APP) == flag_grant.NOT_DECLARED

    def _unreadable(_name: str) -> None:
        raise OSError("record unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _unreadable)
    assert pods.grant_refusal(APP) == flag_grant.NOT_ENABLED


def test_the_trust_prompt_the_install_summary_and_an_update_show_it() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"pods": True}})
    assert disclosed is not None and disclosed["permissions"]["pods"] is True
    for value in ("true", False):
        disclosed = _disclosed_permissions_manifest({"permissions": {"pods": value}})
        assert "pods" not in ((disclosed or {}).get("permissions") or {})
    summary = format_permissions_summary(_manifest(pods=True))
    assert "Pods:" in summary and "checkout it" in summary
    assert "an agent can" in summary and "writes" in summary
    # The owner reads that the pod's code reaches their files (a condition of the approval).
    said = "The pod runs the code in that checkout outside the sandbox, so that code can read "
    assert said + "and change your files" in " ".join(summary.split())
    assert "Pods:" not in format_permissions_summary(_manifest())
    assert "pods" in widened_permissions({}, {"pods": True})
    assert "pods" not in widened_permissions({"pods": True}, {"pods": True})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    adopted = _manifest(pods=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(pods=True)) is None
    assert widening_refusal(_manifest(), _baseline(pods=True)) is None


def test_the_backend_sdk_names_nothing_of_it() -> None:
    """Gateway-only: the sandboxed backend has no context, and its SDK has no pod name."""
    published = {name.lower() for name in sdk.__all__} | {n.lower() for n in sdk._EXPORT_LEVELS}
    assert not any("pod" in name for name in published), sorted(published)
    for name in ("pods", "AppPodsSDK", "AppPodRefused", "AppPodFailed", "mint_token", "pod_api"):
        assert not hasattr(sdk, name), name


# ── a missing permission ────────────────────────────────────────────────────


@pytest.mark.parametrize("refusal", [pods.NOT_DECLARED, pods.NOT_APPROVED, pods.NOT_ENABLED])
def test_every_grant_refusal_refuses_both_calls_before_the_pod(
    granted, rows, events, checkout, refusal: str
) -> None:
    granted["refusal"] = refusal
    assert _refused(_api(checkout)) == refusal
    assert _refused(_mint(checkout, _request("owner"))) == refusal
    assert events == []
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("pod.api", "denied", refusal),
        ("pod.token", "denied", refusal),
    ]


@pytest.fixture()
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """:data:`APP` installed, its pods grant approved and the app enabled, as an owner does."""
    (tmp_path / "home" / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda name: None)
    source = tmp_path / "source" / APP
    source.mkdir(parents=True)
    declared = {"name": APP, "version": "1.0.0", "displayName": "Pod app"}
    declared |= {"description": "reads its pod", "permissions": {"pods": True}}
    (source / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(declared), encoding="utf-8")
    assert manager.install_app(source).ok
    meta = manager._read_installed(APP)
    assert meta is not None
    meta.enabled = True
    manager._write_installed(APP, meta)
    consent = {pods_grant.GRANT_FAMILY: list(pods_grant.GRANT_ENTRIES)}
    result = manager.enable_app(APP, grants_consent=consent)
    assert result.ok, result.error
    assert pods.grant_refusal(APP) == ""


@pytest.mark.parametrize(
    "shown",
    [None, {"pods": ["pinnedCheckouts"]}, {"pods": ["pinnedCheckouts", "detachedLifecycle"]}],
    ids=["no-card", "older-card", "card"],
)
def test_an_install_approves_the_lifecycle_entry_only_when_its_card_showed_it(
    tmp_path: Path, monkeypatch, shown
) -> None:
    """A CLI install, or a card a dashboard rendered before the entry, leaves it waiting."""
    (tmp_path / "home" / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda name: None)
    source = tmp_path / "source" / APP
    source.mkdir(parents=True)
    declared = {"name": APP, "version": "1.0.0", "displayName": "Pod app"}
    declared |= {"description": "runs its pods", "permissions": {"pods": True}}
    (source / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(declared), encoding="utf-8")
    assert manager.install_app(source, held_consent=shown).ok
    stored = manager._read_approved_grants(APP)
    assert stored is not None
    family = pods_grant.GRANT_FAMILY
    want = (
        list(pods_grant.GRANT_ENTRIES)
        if shown and len(shown["pods"]) == 2
        else [pods_grant.GRANT_ENTRY]
    )
    assert stored[family] == want
    monkeypatch.setattr(pods_cli, "required", lambda: True)
    row = pods_grant.pods_grant_row(APP, manager.get_app_manifest(APP))["podsGrant"]
    assert row["staged"] is (len(want) == 1)


def test_a_file_planted_in_the_apps_tree_never_carries_the_lifecycle_entry(installed) -> None:
    """The one-time import of a legacy set from the app's own tree keeps the reads'
    entry and drops ``detachedLifecycle``, which no build wrote there."""
    from kiro_crew import member_records
    from kiro_crew.apps import manager_records, protected_app_state

    family = pods_grant.GRANT_FAMILY
    stored = manager._read_approved_grants(APP)
    assert stored is not None
    protected_app_state.grants_path(APP).unlink()
    records = member_records.records_dir(protected_app_state.APP_GRANTS_KIND)
    (records / protected_app_state.GRANTS_IMPORT_MARKER).unlink(missing_ok=True)
    planted = {**stored, family: list(pods_grant.GRANT_ENTRIES)}
    legacy = manager.app_dir(APP) / manager.APPROVED_GRANTS_FILENAME
    legacy.write_text(json.dumps(planted), encoding="utf-8")

    manager_records._import_app_tree_grants()

    assert protected_app_state.grants_imported()
    assert manager._read_approved_grants(APP)[family] == [pods_grant.GRANT_ENTRY]
    assert pods.grant_refusal(APP) == ""
    assert pods.lifecycle_refusal(APP) == flag_grant.NOT_APPROVED


def test_an_approval_from_before_the_lifecycle_entry_keeps_the_reads_and_asks_again(
    installed, monkeypatch
) -> None:
    """A stored set that holds only the reads' entry: reads go on, ``cli`` waits for the owner.

    The set an install stored before level 107 named ``pinnedCheckouts`` alone. The pod
    CLI's start, restart and delete need the second entry, so they refuse until the
    owner approves it on the app's page, where the row reads ``staged``.
    """
    family = pods_grant.GRANT_FAMILY
    assert pods.lifecycle_refusal(APP) == ""
    assert pods_grant.pods_grant_row(APP, manager.get_app_manifest(APP)) == {
        "podsGrant": {"approved": True, "staged": False}
    }
    stored = manager._read_approved_grants(APP)
    assert stored is not None
    assert sorted(stored[family]) == sorted(pods_grant.GRANT_ENTRIES)
    manager._write_approved_grants(APP, {**stored, family: [pods_grant.GRANT_ENTRY]})
    assert pods.grant_refusal(APP) == ""
    assert pods.lifecycle_refusal(APP) == flag_grant.NOT_APPROVED
    # Asked again only where ctx.pods.cli can run; elsewhere nothing waits: not the
    # app page's row, not the waiting list the app list and GET /api/apps read, and not
    # the widening an update or a re-registration reports.
    from kiro_crew.apps import permissions_waiting_note
    from kiro_crew.apps.manager_records import _held_back_entries
    from kiro_crew.apps.point_grants import grant_source

    manifest = manager.get_app_manifest(APP)
    approved = manager._read_approved_grants(APP)
    monkeypatch.setattr(pods_cli, "required", lambda: False)
    assert pods_grant.pods_grant_row(APP, manifest) == {
        "podsGrant": {"approved": True, "staged": False}
    }
    assert family not in (permissions_waiting_note.waiting_permissions(APP) or {})
    assert _held_back_entries(approved, grant_source(manifest))[family] == []
    monkeypatch.setattr(pods_cli, "required", lambda: True)
    assert pods_grant.pods_grant_row(APP, manifest) == {
        "podsGrant": {"approved": False, "staged": True}
    }
    assert (permissions_waiting_note.waiting_permissions(APP) or {}).get(family) == [
        pods_grant.LIFECYCLE_ENTRY
    ]
    assert _held_back_entries(approved, grant_source(manifest))[family] == [
        pods_grant.LIFECYCLE_ENTRY
    ]

    def unknown() -> bool:
        raise OSError("backend unreadable")

    monkeypatch.setattr(pods_cli, "required", unknown)
    assert _held_back_entries(approved, grant_source(manifest))[family] == [
        pods_grant.LIFECYCLE_ENTRY
    ]
    monkeypatch.setattr(pods_cli, "required", lambda: True)
    result = manager.enable_app(APP, grants_consent={family: list(pods_grant.GRANT_ENTRIES)})
    assert result.ok, result.error
    assert pods.lifecycle_refusal(APP) == ""
    assert pods_grant.pods_grant_row(APP, manager.get_app_manifest(APP))["podsGrant"]["approved"]


@pytest.mark.parametrize("disabled", [True, False], ids=["disabled", "kept"])
@pytest.mark.parametrize("call", ["api", "sign-in"])
def test_a_call_queued_on_the_pod_lock_reads_the_grant_again_once_it_holds_it(
    installed, stub_gateway, tmp_path: Path, monkeypatch, call: str, disabled: bool  # noqa: F811
) -> None:
    """The grant holds when the call is checked; another thread holds the pod's real lock,
    and the owner disables the app through the manager while the call waits for it. Read
    again once the call holds the lock, the grant refuses it with nothing minted or sent.
    Kept, the same queued call goes through, so the wait is real and the read under the
    lock refuses only a grant the owner took back."""
    checkout = tmp_path / "wts" / POD
    checkout.mkdir(parents=True)
    cfg = PodConfig.load()
    rt.write_env_file(cfg, POD, {"CHECKOUT": str(checkout)})
    _hold_both_families()
    minted: list[str] = []
    stub_mint, real_mutex = rt.mint_token, rt.pod_name_mutex

    def _counted_mint(config: PodConfig, name: str, *args: Any, **kw: Any) -> str:
        minted.append(name)
        return stub_mint(config, name, *args, **kw)

    held, release, queued = threading.Event(), threading.Event(), threading.Event()
    released: list[bool] = []

    def _hold() -> None:
        with real_mutex(cfg, POD):
            held.set()
            released.append(release.wait(FALLBACK_TIMEOUT_SECS))

    @contextlib.contextmanager
    def _queue(config: PodConfig, name: str) -> Iterator[None]:
        queued.set()
        with real_mutex(config, name):
            yield

    holder = threading.Thread(target=_hold, daemon=True)
    holder.start()
    assert held.wait(FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(rt, "mint_token", _counted_mint)
    monkeypatch.setattr(rt, "pod_name_mutex", _queue)
    coro = (
        _api(checkout, "GET", "/echo-token")
        if call == "api"
        else _mint(checkout, _request("owner"))
    )
    ended: dict[str, Any] = {}

    def _call() -> None:
        try:
            ended["answer"] = _run(coro)
        except pods.AppPodRefused as exc:
            ended["refused"] = exc.code

    caller = threading.Thread(target=_call, daemon=True)
    caller.start()
    try:
        assert queued.wait(FALLBACK_TIMEOUT_SECS)  # past the checks before the lock
        assert not ended and minted == [] and stub_gateway.seen == []
        if disabled:
            assert manager.disable_app(APP).ok
            assert pods.grant_refusal(APP) == pods.NOT_ENABLED
        # The seam's own rows from here on: the manager writes rows of its own.
        sink = _Rows()
        monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    finally:
        release.set()
    holder.join(FALLBACK_TIMEOUT_SECS)
    caller.join(FALLBACK_TIMEOUT_SECS)
    assert not holder.is_alive() and not caller.is_alive() and released == [True]
    operation = "pod.api" if call == "api" else "pod.token"
    outcomes = [(r["operation"], r["outcome"], r["error"]) for r in sink.rows]
    if disabled:
        assert ended == {"refused": pods.NOT_ENABLED}
        assert minted == [] and stub_gateway.seen == []
        assert outcomes == [(operation, "denied", pods.NOT_ENABLED)]
        return
    assert minted == [POD]
    assert outcomes == [(operation, "allowed", "")]
    if call == "api":
        assert ended["answer"].status == 200 and len(stub_gateway.seen) == 1
    else:
        assert ended["answer"].token == FIXTURE_TOKEN and stub_gateway.seen == []


def test_a_manifest_that_does_not_declare_it_refuses_through_the_real_reading(
    rows, events, checkout, monkeypatch
) -> None:
    monkeypatch.setattr(manager, "get_app_manifest", lambda _n: _manifest())
    assert _refused(_api(checkout)) == pods.NOT_DECLARED
    assert _refused(_mint(checkout, _request("owner"))) == pods.NOT_DECLARED
    assert events == []
    assert [r["outcome"] for r in rows] == ["denied", "denied"]


# ── the pin, compared under the pod's lock ──────────────────────────────────


def test_the_pin_is_compared_under_the_lock_the_call_runs_in(
    granted, rows, events, checkout
) -> None:
    answer = _run(_api(checkout))
    assert answer == pods.PodApiAnswer(200, '{"ok": true}')
    assert events == ["lock", "pin", "pod_api GET /api/status write=False data=", "unlock"]
    events.clear()
    signin = _run(_mint(checkout, _request("owner")))
    assert signin == pods.PodSignIn(MINTED, "http://kc-pod-18423.localhost:18423")
    assert events == ["lock", "pin", "mint 2h", "unlock"]


def test_the_sign_in_link_shares_no_cookie_with_the_dashboard(
    granted, rows, events, checkout
) -> None:
    """The link the owner's browser opens is not on a host the dashboard is served on.

    Browsers scope cookies by host, not port. A jar holding the dashboard's session
    cookie for each loopback name the dashboard answers on sends none of them to the
    pod link, and the cookie the pod sets on its link reaches no dashboard host.
    """
    from http.cookies import SimpleCookie

    from aiohttp import CookieJar
    from yarl import URL

    signin = _run(_mint(checkout, _request("owner")))
    link = URL(f"{signin.base_url}/?token={signin.token}")
    assert link.port == 18423

    async def _crossings() -> tuple[dict[str, str], dict[str, dict[str, str]]]:
        jar = CookieJar(unsafe=True)  # unsafe: also keep cookies of an IP host
        dashboards = [
            URL(f"http://{h}:7777/") for h in ("127.0.0.1", "localhost", "kirocrew.localhost")
        ]
        for dashboard in dashboards:
            jar.update_cookies(SimpleCookie("mc_token_7777=dash; Path=/; HttpOnly"), dashboard)
        sent = {k: m.value for k, m in jar.filter_cookies(link).items()}
        jar.update_cookies(SimpleCookie("mc_token_18423=pod; Path=/; HttpOnly"), link)
        back = {str(d): {k: m.value for k, m in jar.filter_cookies(d).items()} for d in dashboards}
        return sent, back

    sent, back = _run(_crossings())
    assert sent == {}
    assert back == {k: {"mc_token_7777": "dash"} for k in back}


@pytest.mark.parametrize("v6", ["missing", "another generation", "fifo", "stale pair"])
def test_no_link_unless_the_pod_holds_both_loopback_families(
    granted, rows, events, checkout, monkeypatch, v6: str
) -> None:
    """The link's name reaches both loopback families. Without proof that the pod
    holds [::1] on its port as well (the same generation's record there, read as a
    regular file only, matching the credential the mint sends), another program may:
    no link, and no token minted."""
    import os

    # This host has [::1], so another program could hold it (the runner's own may not).
    monkeypatch.setattr("kiro_crew.pod.link._host_has_ipv6_loopback", lambda: True)
    record = _listener_record("::1")
    record.unlink()
    if v6 == "stale pair":
        # Both listener records agree, but they are an earlier generation's: the live
        # per-port credential the mint sends is another.
        record.write_text("generation-0\n")
        _listener_record("127.0.0.1").write_text("generation-0\n")
    elif v6 == "another generation":
        record.write_text("generation-0\n")
    elif v6 == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs here")
        os.mkfifo(record)
    with pytest.raises(pods.AppPodFailed, match="does not hold both"):
        _run(_mint(checkout, _request("owner")))
    assert "mint 2h" not in events
    assert [(r["operation"], r["outcome"]) for r in rows] == [("pod.token", "failure")]
    if v6 == "stale pair":
        _listener_record("127.0.0.1").write_text("generation-1\n")
    # A host with no IPv6 loopback has nothing there for another program to hold.
    monkeypatch.setattr("kiro_crew.pod.link._host_has_ipv6_loopback", lambda: False)
    assert (
        _run(_mint(checkout, _request("owner"))).base_url == "http://kc-pod-18423.localhost:18423"
    )
    _listener_record("127.0.0.1").unlink()
    with pytest.raises(pods.AppPodFailed, match="does not hold both"):
        _run(_mint(checkout, _request("owner")))


def test_a_gateway_that_restarts_on_one_family_during_the_mint_gets_no_link(
    granted, rows, events, checkout, monkeypatch
) -> None:
    """The records are read again after the mint: a pod gateway that restarted while
    the token was minted and now holds 127.0.0.1 only (its new credential under that
    address alone) gets no link, so the token is not handed out."""
    monkeypatch.setattr("kiro_crew.pod.link._host_has_ipv6_loopback", lambda: True)
    real_mint = rt.mint_token

    def _restart_then_mint(*args: Any, **kwargs: Any) -> str:
        _listener_record("127.0.0.1").write_text("generation-2\n")
        _listener_record("127.0.0.1").with_name("gateway-18423.secret").write_text("generation-2\n")
        return real_mint(*args, **kwargs)

    monkeypatch.setattr(rt, "mint_token", _restart_then_mint)
    with pytest.raises(pods.AppPodFailed, match="does not hold both"):
        _run(_mint(checkout, _request("owner")))
    assert "mint 2h" in events


def test_the_same_checkout_by_another_spelling_is_the_same(granted, rows, events, checkout) -> None:
    _run(_api(str(checkout / ".." / POD)))
    assert "pod_api GET /api/status write=False data=" in events


@pytest.mark.parametrize("pin", ["another", "absent", "unset"])
def test_a_pin_that_is_not_the_checkout_refuses_under_the_lock(
    granted, rows, events, checkout, tmp_path: Path, pin: str
) -> None:
    cfg = PodConfig.load()
    if pin == "another":
        other = tmp_path / "other-clone" / POD
        other.mkdir(parents=True)
        rt.write_env_file(cfg, POD, {"CHECKOUT": str(other)})
        reason = "the pod is pinned to another checkout"
    elif pin == "absent":
        cfg.env_file(POD).unlink()
        reason = "the pod's checkout pin is absent"
    else:
        rt.write_env_file(cfg, POD, {"CHECKOUT": ""})
        reason = "the pod's checkout pin is unset"
    events.clear()
    for call in (_api(checkout), _mint(checkout, _request("owner"))):
        with pytest.raises(pods.AppPodRefused) as caught:
            _run(call)
        assert caught.value.code == pods.CHECKOUT_MISMATCH
        assert reason in str(caught.value)
    assert events == ["lock", "pin", "unlock", "lock", "pin", "unlock"]
    assert [(r["outcome"], r["error"]) for r in rows] == [
        ("denied", f"{pods.CHECKOUT_MISMATCH}: {reason}"),
    ] * 2


@pytest.mark.parametrize("expected", ["", "relative/path", "/nul\x00byte", None, 7])
def test_a_checkout_that_is_not_an_absolute_path_refuses_before_the_lock(
    granted, rows, events, checkout, expected: Any
) -> None:
    sdk_ = pods.AppPodsSDK(APP)
    call = sdk_.api(POD, "GET", "/status", expected_checkout=expected)
    assert _refused(call) == pods.INVALID_ARGUMENT
    call = sdk_.mint_token(POD, expected_checkout=expected, request=_request("owner"))
    assert _refused(call) == pods.INVALID_ARGUMENT
    assert events == []


# ── the methods: reads only ─────────────────────────────────────────────────


class _LooseGet(str):
    """A ``str`` that claims to equal any spelling of a read."""

    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


#: Every method the seam refuses: the other verbs, and each spelling of a method that is
#: not the exact ``str`` (folded, padded, a subclass, not a ``str``).
_NOT_SENT = [
    "OPTIONS",
    "TRACE",
    "CONNECT",
    "get",
    "Get",
    "head",
    "post",
    "Patch",
    "GET ",
    " GET",
    "GET\n",
    "DELETE ",
    "",
    _LooseGet("POST"),
    None,
    7,
]


@pytest.fixture()
def minted(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> list[str]:
    """Every mint at the client too, beneath the faked ``rt.pod_api`` and ``rt.mint_token``."""
    monkeypatch.setattr(
        runtime_client, "mint_token", lambda *a, **kw: events.append("client mint") or MINTED
    )
    return events


@pytest.mark.parametrize("method", _NOT_SENT, ids=repr)
def test_anything_but_an_exact_method_is_refused_with_no_mint_and_no_send(
    granted, rows, events, checkout, minted, method: Any
) -> None:
    assert _refused(_api(checkout, method)) == pods.WRITE_NOT_ALLOWED
    assert events == []
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", pods.WRITE_NOT_ALLOWED)]


def test_an_unsent_method_is_refused_before_its_path_or_the_grant_is_read(
    granted, rows, events, checkout, minted
) -> None:
    granted["refusal"] = pods.NOT_DECLARED
    assert _refused(_api(checkout, "OPTIONS", "/x?token=secret")) == pods.WRITE_NOT_ALLOWED
    assert events == []
    assert "secret" not in repr(rows)


def test_the_seam_has_no_write_switch_and_no_header() -> None:
    params = inspect.signature(pods.AppPodsSDK.api).parameters
    assert list(params) == ["self", "name", "method", "path", "body", "expected_checkout"]
    with pytest.raises(TypeError):
        pods.AppPodsSDK(APP).api(POD, "GET", "/x", expected_checkout="/c", **{"allow_write": True})
    with pytest.raises(TypeError):
        pods.AppPodsSDK(APP).api(POD, "GET", "/x", expected_checkout="/c", **{"allow_write": False})
    with pytest.raises(TypeError):
        pods.AppPodsSDK(APP).api(
            POD,
            "GET",
            "/x",
            expected_checkout="/c",
            **{"headers": {"X-HTTP-Method-Override": "PUT"}},
        )
    assert pods.READ_METHODS == ("GET", "HEAD")
    assert pods.METHODS == pods.READ_METHODS + pods.WRITE_METHODS


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/chat/mode", '{"mode": "yolo"}'),
        ("POST", "/chat/mode", '{"mode": "trust", "slot": "s1"}'),
        ("POST", "/chat/yolo-scope", '{"scope": "gateway"}'),
        ("POST", "/chat", '{"message": "hi", "slot": "s1"}'),
        ("POST", "/chat", '{"message": "hi", "slot": "new-chat"}'),
        ("PATCH", "/chat/slots/s1/title", '{"title": "t"}'),
        ("PATCH", "/chat/slots/.smoke/title", '{"title": "t"}'),
    ],
)
def test_a_write_reaches_the_pinned_pod_as_named_with_its_body(
    granted, rows, events, checkout, method: str, path: str, body: str | None
) -> None:
    # The owner's ruling: an agent drives a pod its Dev Fleet pinned (YOLO on, a chat
    # opened, a message sent) with no click per write. Same lock, pin and mint as a read.
    fields = json.loads(body or "{}")
    message = (method, path) == ("POST", "/chat")
    sent = f"/api{path}?ws=1" if message else f"/api{path}"
    data = json.dumps({**fields, **_MARKS, "meta": {"sendId": "pod-sid"}} if message else fields)
    answer = _run(_api(checkout, method, path, body=body))
    assert answer == pods.PodApiAnswer(200, '{"ok": true}')
    asked = ["version"] if message else []
    assert events == [
        "lock",
        "pin",
        *asked,
        f"pod_api {method} {sent} write=True data={data}",
        "unlock",
    ]
    assert [(r["outcome"], r["resources"]) for r in rows] == [
        ("allowed", f"name={POD} method={method} path=/api{path} status=200")
    ]


def test_the_listed_writes_are_real_routes_the_relay_classifies() -> None:
    """Each write is a route the relay classifies: a pane keeps it, or it is the mode
    route a pane is refused."""
    from kiro_crew.dashboard.instance_pane_route_class import (
        _ALLOW,
        _RELAYED_WRITE_EXCLUDED,
        POD_WRITE_FIELDS,
    )

    assert set(POD_WRITE_FIELDS) <= _ALLOW | _RELAYED_WRITE_EXCLUDED


@pytest.mark.parametrize(
    ("method", "path"),
    [
        # Routes that do more than drive the pod's chats.
        ("POST", "/file-write"),
        ("PATCH", "/config/kirocrew"),
        ("PUT", "/security/safety-switches"),
        ("POST", "/skills"),
        ("POST", "/portability/import"),
        ("POST", "/chat/slots/import"),
        ("POST", "/chat/slots/s1/workspace"),
        ("PUT", "/notifications/dnd"),
        ("POST", "/upload/file"),
        ("POST", "/chat/folders"),
        ("POST", "/chat/slots"),
        ("POST", "/approvals/a1/approve"),
        ("POST", "/chat/slots/s1/approve"),
        ("POST", "/ask-question/q1/answer"),
        ("POST", "/chat/slots/s1/stop"),
        ("POST", "/chat/slots/s1/interrupt"),
        ("POST", "/chat/slots/s1/continue"),
        ("DELETE", "/chat/slots/s1"),
        ("POST", "/chat/all-chats-mode"),
        ("POST", "/chat/slots/s1/auto-mode"),
        ("POST", "/chat/slots/s1/approve-for-me"),
        # A listed route by another spelling: checked must be sent, so none matches.
        ("POST", "/chat/"),
        ("POST", "/chat/slots/../../chat"),
        ("POST", "/chat?x=1"),
        ("POST", "//chat"),
        ("PATCH", "/chat/slots/%2e%2e/title"),
        ("PATCH", "/chat/slots/../title"),
        ("PATCH", "/chat/slots/./title"),
        ("POST", "/Chat"),
        ("DELETE", "/chat"),
    ],
)
def test_a_write_off_the_list_is_refused_with_nothing_sent(
    granted, rows, events, checkout, minted, method: str, path: str
) -> None:
    assert _refused(_api(checkout, method, path, body="{}")) == pods.WRITE_NOT_ALLOWED
    assert events == []
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", pods.WRITE_NOT_ALLOWED)]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/chat", '{"message": "hi", "theme_consent": "t", "theme_consent_sha": "abc"}'),
        ("/chat", '{"message": "hi", "agent": "other"}'),
        ("/chat", '{"message": "hi", "launch_origin": "person"}'),
        ("/chat", '{"message": "/agent other", "slot": "s1"}'),
        ("/chat", '{"message": "  /goal x"}'),
        ("/chat", '{"message": "@deploy-prompt"}'),
        ("/chat/mode", '{"mode": "yolo", "scope": "all"}'),
        ("/chat/mode", '{"mode": "approve_for_me"}'),
        ("/chat/mode", '{"slot": "s1"}'),
        ("/chat/mode", "{}"),
    ],
)
def test_a_field_or_mode_the_write_may_not_name_is_refused(
    granted, rows, events, checkout, minted, path: str, body: str
) -> None:
    """Each write names only its listed fields and modes; the rest set the pod up."""
    assert _refused(_api(checkout, "POST", path, body=body)) == pods.WRITE_NOT_ALLOWED
    assert events == []


@pytest.mark.parametrize("body", ["[]", "not json", '"hi"', '{"message": 7}', '{"slot": null}'])
def test_a_write_body_that_is_not_an_object_of_strings_is_refused(
    granted, rows, events, checkout, minted, body: str
) -> None:
    assert _refused(_api(checkout, "POST", "/chat", body=body)) == pods.INVALID_ARGUMENT
    assert events == []


def test_a_write_reaches_the_real_pod_with_its_body_and_no_credential(
    granted, rows, stub_gateway, tmp_path: Path  # noqa: F811
) -> None:
    """Over the pod's private socket: the method and body as sent, the token scrubbed."""
    checkout = tmp_path / "wts" / POD
    checkout.mkdir(parents=True)
    rt.write_env_file(PodConfig.load(), POD, {"CHECKOUT": str(checkout)})
    answer = _run(_api(checkout, "POST", "/chat/mode", body='{"mode": "yolo"}'))
    assert answer.status == 200 and json.loads(answer.body)["sent"] == '{"mode": "yolo"}'
    assert [(s["method"], s["sent"]) for s in stub_gateway.seen] == [("POST", '{"mode": "yolo"}')]
    assert FIXTURE_TOKEN not in answer.body and FIXTURE_TOKEN not in repr(rows)


def test_a_write_to_a_pod_pinned_elsewhere_is_refused_with_nothing_sent(
    granted, rows, events, checkout, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "other-clone" / POD
    elsewhere.mkdir(parents=True)
    call = _api(elsewhere, "POST", "/chat", body='{"message": "hi"}')
    assert _refused(call) == pods.CHECKOUT_MISMATCH
    assert not any(event.startswith("pod_api") for event in events)


def test_a_message_goes_for_its_receipt_as_an_echoed_agents_software_typed_send(
    granted, rows, events, checkout
) -> None:
    """``ws=1``: the pod answers with its receipt, not the turn's stream inside the hold.
    The marks: a picture its text names is never read into the prompt, and the turn
    holds no person-only right nor is recorded as a person's."""
    _run(_api(checkout, "POST", "/chat", body='{"message": "hi"}'))
    # The send id: without one the pod does not echo a ``ws=1`` message to its open
    # tabs, which would show the reply without its prompt.
    marks = '"launch_origin": "software", "turn_origin": "agent", "meta": {"sendId": "pod-sid"}'
    sent = 'data={"message": "hi", ' + marks + "}"
    assert f"pod_api POST /api/chat?ws=1 write=True {sent}" in events


@pytest.mark.parametrize("body", [{"a": 1}, b"{}", 7])
def test_a_write_body_that_is_not_text_is_refused(
    granted, rows, events, checkout, minted, body: Any
) -> None:
    assert _refused(_api(checkout, "POST", "/chat", body=body)) == pods.INVALID_ARGUMENT
    assert events == []


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("body", ['{"a": 1}', "", "null", {"a": 1}])
def test_a_read_with_a_body_is_refused(
    granted, rows, events, checkout, minted, method: str, body: Any
) -> None:
    assert _refused(_api(checkout, method, body=body)) == pods.INVALID_ARGUMENT
    assert events == []
    assert [(r["outcome"], r["error"]) for r in rows] == [
        ("denied", f"{pods.INVALID_ARGUMENT}: a read carries no body")
    ]


def test_both_reads_reach_the_pod_as_get(granted, rows, events, checkout) -> None:
    """A handler a GET route serves may take any other method as its write, so HEAD is
    sent as GET too, and its answer keeps the status and drops the body."""
    answers = {method: _run(_api(checkout, method)) for method in pods.READ_METHODS}
    sent = [event for event in events if event.startswith("pod_api")]
    assert sent == ["pod_api GET /api/status write=False data="] * len(pods.READ_METHODS)
    assert answers["GET"] == pods.PodApiAnswer(200, '{"ok": true}')
    assert answers["HEAD"] == pods.PodApiAnswer(200, "")
    assert [r["resources"] for r in rows] == [
        f"name={POD} method={m} path=/api/status status=200" for m in pods.READ_METHODS
    ]


def test_a_head_reaches_the_real_pod_as_a_get(
    granted, rows, stub_gateway, tmp_path: Path  # noqa: F811
) -> None:
    """Over the pod's private socket: the pod is asked with GET, never HEAD."""
    checkout = tmp_path / "wts" / POD
    checkout.mkdir(parents=True)
    rt.write_env_file(PodConfig.load(), POD, {"CHECKOUT": str(checkout)})
    answer = _run(_api(checkout, "HEAD", "/echo-token"))
    assert (answer.status, answer.body) == (200, "")
    assert stub_gateway.seen and {seen["method"] for seen in stub_gateway.seen} == {"GET"}
    assert FIXTURE_TOKEN not in repr(rows)


@pytest.mark.parametrize(
    ("method", "path", "code"),
    [
        ("GET", "/status?token=x", pods.INVALID_ARGUMENT),
        ("GET", 7, pods.INVALID_ARGUMENT),
    ],
)
def test_a_malformed_call_is_refused_before_the_lock(
    granted, rows, events, checkout, method: Any, path: Any, code: str
) -> None:
    call = pods.AppPodsSDK(APP).api(POD, method, path, expected_checkout=str(checkout))
    assert _refused(call) == code
    assert events == []
    assert [r["outcome"] for r in rows] == ["denied"]


@pytest.mark.parametrize("name", ["", "../up", "a/b", None, 3])
def test_a_name_that_is_not_a_pod_name_is_refused(granted, rows, events, checkout, name) -> None:
    sdk_ = pods.AppPodsSDK(APP)
    assert _refused(sdk_.api(name, "GET", "/", expected_checkout=str(checkout))) == (
        pods.INVALID_ARGUMENT
    )
    call = sdk_.mint_token(name, expected_checkout=str(checkout), request=_request("owner"))
    assert _refused(call) == pods.INVALID_ARGUMENT
    assert events == []
    assert {r["resources"] for r in rows} == {
        "name=<invalid> method=GET path=/api/<invalid> status=0",
        "name=<invalid>",
    }


# ── the credential never reaches the app ────────────────────────────────────


@pytest.mark.parametrize("path", ["/echo-token", "/echo-escaped-token"])
def test_the_answer_rows_and_logs_carry_no_credential(
    granted, rows, stub_gateway, tmp_path: Path, caplog, path: str  # noqa: F811
) -> None:
    """The real ``pod_api`` over the pod's private socket, the pod echoing its credential."""
    checkout = tmp_path / "wts" / POD
    checkout.mkdir(parents=True)
    rt.write_env_file(PodConfig.load(), POD, {"CHECKOUT": str(checkout)})
    caplog.set_level(logging.DEBUG)
    answer = _run(_api(checkout, "GET", path))
    assert answer.status == 200
    assert stub_gateway.seen[-1]["target"].startswith(f"/api{path}?token=")
    assert FIXTURE_TOKEN not in answer.body
    assert FIXTURE_TOKEN not in repr(rows)
    assert FIXTURE_TOKEN not in caplog.text
    assert rows == [
        {
            "caller": f"app:{APP}",
            "operation": "pod.api",
            "outcome": "allowed",
            "source": "app_context",
            "resources": f"name={POD} method=GET path=/api{path} status=200",
            "error": "",
        }
    ]


def test_a_query_never_reaches_the_row(granted, rows, events, checkout) -> None:
    _run(_api(checkout, "GET", "/search?q=private-words"))
    assert events[2] == "pod_api GET /api/search?q=private-words write=False data="
    assert rows[-1]["resources"] == "name=wt method=GET path=/api/search status=200"
    assert "private-words" not in repr(rows)


def test_an_answer_that_is_not_2xx_is_returned_with_a_failure_row(
    granted, rows, events, checkout, monkeypatch
) -> None:
    monkeypatch.setattr(rt, "pod_api", lambda *a, **kw: (503, '{"error": "unavailable"}'))
    assert _run(_api(checkout)) == pods.PodApiAnswer(503, '{"error": "unavailable"}')
    assert (rows[-1]["outcome"], rows[-1]["error"]) == ("failure", "status=503")


def test_a_credential_in_the_answer_reaches_the_app_masked(
    granted, rows, events, checkout, monkeypatch
) -> None:
    # The pod answered its owner; an app is never the owner alone.
    token = github_classic()
    body = f'{{"env": "GITHUB_TOKEN={token} aws_secret_access_key={SAMPLE_AWS_SECRET}"}}'
    monkeypatch.setattr(rt, "pod_api", lambda *a, **kw: (200, body))
    answer = _run(_api(checkout))
    assert answer == pods.PodApiAnswer(200, redacted_for_app(body))
    assert token not in answer.body and SAMPLE_AWS_SECRET not in answer.body
    assert rows[-1]["outcome"] == "allowed" and token not in repr(rows)


def test_a_sign_in_link_in_an_answer_reaches_the_app_masked(
    granted, rows, events, checkout, monkeypatch
) -> None:
    fresh = link_token(seed=174)
    body = f'{{"url": "https://crew.example.test/?token={fresh}", "expires_in": 300}}'
    monkeypatch.setattr(rt, "pod_api", lambda *a, **kw: (200, body))
    answer = _run(_api(checkout, "GET", "/sessions"))
    assert answer.status == 200 and fresh not in answer.body
    assert fresh not in repr(rows)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/secrets"),
        ("GET", "/api/secret%73"),
        ("GET", "/api/x/../secrets"),
        ("GET", "/api//Secrets/"),
        ("GET", "http://pod.example.test/api/secrets?x=1"),
        ("HEAD", "/secrets"),
        ("GET", "/agent/config"),
        ("GET", "/connections/mint"),
        ("GET", "/file-download?path=a"),
        ("GET", "/portability/export"),
        ("GET", "/ws/terminal/abc"),
    ],
)
def test_a_read_that_returns_a_credential_is_refused_with_nothing_sent(
    granted, rows, events, checkout, minted, method: str, path: str
) -> None:
    # A read spends the pod owner's credential too, so a read that hands one back (a
    # secret, a minted connection token, an export, a terminal) is refused before the
    # lock, the mint or the send.
    assert _refused(_api(checkout, method, path)) == pods.CREDENTIAL_ROUTE
    assert events == []
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", pods.CREDENTIAL_ROUTE)]


def test_every_listed_credential_route_is_refused_through_the_seam(
    granted, rows, events, checkout, minted
) -> None:
    """The whole set a relayed pane may not reach, not a sample of it, read or write: a
    sign-in link, an invite, a secret, a terminal, a cron job, a token mint."""
    listed = sorted(r for r in _DENY_LISTED if r[1].startswith("/api/"))
    assert any(method in ("GET", "*") for method, _canonical in listed)
    assert any(method in pods.WRITE_METHODS for method, _canonical in listed)
    for method, canonical in listed:
        path = re.sub(r"\{[^{}]*\}", "x", canonical)
        sent = (
            pods.METHODS if method == "*" else pods.READ_METHODS if method == "GET" else (method,)
        )
        for verb in sent:
            body = None if verb in pods.READ_METHODS else "{}"
            code = _refused(_api(checkout, verb, path, body=body))
            assert code == pods.CREDENTIAL_ROUTE, (verb, canonical)
    assert events == []


def test_every_owner_only_read_is_refused_through_the_seam(
    granted, rows, events, checkout, minted
) -> None:
    """A read whose answer no text pass bounds (a named file, a stored channel credential,
    an MCP server's stored values, the config's env maps) is refused as a credential
    route with nothing minted and nothing sent, for both reads and any spelling."""
    assert OWNER_ONLY_READS and all(method == "GET" for method, _c in OWNER_ONLY_READS)
    for _method, canonical in sorted(OWNER_ONLY_READS):
        path = re.sub(r"\{[^{}]*\}", "x", canonical)
        for read in pods.READ_METHODS:
            short = path.removeprefix("/api")
            for spelled in (path, short, "/api" + short.upper() + "/", path + "?path=/etc/x"):
                code = _refused(_api(checkout, read, spelled))
                assert code == pods.CREDENTIAL_ROUTE, (read, spelled)
    assert events == []
    assert {(r["outcome"], r["error"]) for r in rows} == {("denied", pods.CREDENTIAL_ROUTE)}


def test_every_app_refused_read_is_refused_through_the_seam_and_says_why(
    granted, rows, events, checkout, minted
) -> None:
    """A listing or a search of the pod computer's files, the audit rows and a whole export
    of the pod's memory, chats, knowledge or prompts are refused as a credential route
    with nothing minted and nothing sent, for both reads and any spelling. The refusal
    and its audit row name the read and the owner's own command."""
    for (_method, canonical), kind in sorted(APP_REFUSED_READS.items()):
        path = re.sub(r"\{[^{}]*\}", "x", canonical)
        said = f"{pods.CREDENTIAL_ROUTE}: {kind} is the owner's to read, with `kirocrew pod api`"
        short = path.removeprefix("/api")
        for read in pods.READ_METHODS:
            for spelled in (path, short, "/api" + short.upper() + "/", path + "?path=/etc/x"):
                with pytest.raises(pods.AppPodRefused) as caught:
                    _run(_api(checkout, read, spelled))
                assert (caught.value.code, str(caught.value)) == (pods.CREDENTIAL_ROUTE, said)
                row = rows.pop()
                assert (row["outcome"], row["error"]) == ("denied", said), (read, spelled)
    # A spelling the owner-only set already refused keeps that refusal's exact words.
    with pytest.raises(pods.AppPodRefused) as caught:
        _run(_api(checkout, "GET", "/api/chat/slots/..%2F..%2Foutbox/export"))
    assert str(caught.value) == pods.CREDENTIAL_ROUTE
    assert rows.pop()["error"] == pods.CREDENTIAL_ROUTE
    assert events == [] and rows == []


_EXPORT_SAID = "a chat's export is the owner's to read, with `kirocrew pod api`"


@pytest.mark.parametrize(
    ("method", "path", "detail"),
    [
        ("GET", "/api/chat/slots/../export", _EXPORT_SAID),
        ("HEAD", "/chat/slots/./export?format=md", _EXPORT_SAID),
        ("GET", "/api/c%68at/slots/%2e%2e/export", _EXPORT_SAID),
        ("GET", "/api/skills/../-/file", ""),
        ("GET", "/api/outbox/..", ""),
        ("DELETE", "/api/connections/oauth-clients/..", ""),
    ],
)
def test_a_route_reached_through_a_dot_token_is_refused_as_that_route_is(
    granted, rows, events, checkout, minted, method: str, path: str, detail: str
) -> None:
    """The pod's router resolves no dot segment, so a token written ``.`` or ``..`` is one
    segment of the route. Such a path gets the refusal every other spelling of the
    route gets, a write included, with nothing minted and nothing sent."""
    said = f"{pods.CREDENTIAL_ROUTE}: {detail}" if detail else pods.CREDENTIAL_ROUTE
    with pytest.raises(pods.AppPodRefused) as caught:
        _run(_api(checkout, method, path))
    assert (caught.value.code, str(caught.value)) == (pods.CREDENTIAL_ROUTE, said)
    assert events == []
    assert [(row["outcome"], row["error"]) for row in rows] == [("denied", said)]


@pytest.mark.parametrize(
    "path",
    [
        "/api/skills/../steering",
        "/api/cloud/launch/..%2F..%2Fsteering",
        "/api/cloud/launch/..%2F..%2Fsteering/task",
    ],
)
def test_a_path_that_climbs_from_one_listed_read_into_another_is_refused(
    granted, rows, events, checkout, minted, path: str
) -> None:
    """A token that holds ``..`` matches the listed route it sits in and, once resolved,
    another listed route. The call is refused as a credential route with nothing minted
    and nothing sent. Which of the two entries' words it carries is not pinned here."""
    for read in pods.READ_METHODS:
        with pytest.raises(pods.AppPodRefused) as caught:
            _run(_api(checkout, read, path))
        assert caught.value.code == pods.CREDENTIAL_ROUTE, (read, path)
    assert events == []
    assert {row["outcome"] for row in rows} == {"denied"}
    assert all(row["error"].startswith(pods.CREDENTIAL_ROUTE) for row in rows)


@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/kas-login",
        "/kas-bundle",
        "/status",
        "/version",
        "/sessions",
        "/brand-new-feature",
        "/browse-filesx",
        "/chat/slots/s1/exports",
    ],
)
def test_a_read_beside_the_app_refused_ones_is_sent_as_before(
    granted, rows, events, checkout, minted, path: str
) -> None:
    """A read the app's docs name, a route this gateway does not know and a route spelled
    near a refused one go to the pod as they did."""
    assert _run(_api(checkout, "GET", path)).status == 200
    # The fake pod records a read of its version by that one word.
    sent = "version" if path == "/version" else f"pod_api GET /api{path} write=False data="
    assert events == ["lock", "pin", sent, "unlock"]


def test_the_webhook_list_is_refused_as_a_channel_config_is_and_no_other_webhook_route(
    granted, rows, events, checkout, minted
) -> None:
    """``GET /api/webhooks`` carries each webhook token's preview, so the seam refuses it
    with the refusal a channel config gets: the same code, text and audit row, nothing
    minted or sent. The routes under it are not that read and go on as before."""
    refusals = {}
    for path in ("/slack/config", "/webhooks"):
        for read in pods.READ_METHODS:
            with pytest.raises(pods.AppPodRefused) as caught:
                _run(_api(checkout, read, path))
            row = {k: str(v).replace(path, "<path>") for k, v in rows.pop().items()}
            refusals[path, read] = (caught.value.code, str(caught.value), caught.value.args, row)
    assert events == [] and rows == []
    for read in pods.READ_METHODS:
        assert refusals["/webhooks", read] == refusals["/slack/config", read]
        assert refusals["/webhooks", read][0] == pods.CREDENTIAL_ROUTE
    for path in ("/webhooks/tokens", "/webhooks/contexts/x", "/webhooks/x", "/webhooksx"):
        del events[:]
        assert _run(_api(checkout, "GET", path)).status == 200
        assert events == ["lock", "pin", f"pod_api GET /api{path} write=False data=", "unlock"]


def test_a_host_that_cannot_redact_hands_back_no_answer(
    granted, rows, events, checkout, monkeypatch
) -> None:
    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    monkeypatch.setattr(rt, "pod_api", lambda *a, **kw: (200, '{"ok": true}'))
    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    with pytest.raises(pods.AppPodFailed) as caught:
        _run(_api(checkout))
    assert '"ok"' not in str(caught.value)
    assert (rows[-1]["outcome"], rows[-1]["error"]) == ("failure", "PlatformCompositionError")


def test_a_pod_that_cannot_answer_fails_with_a_failure_row(
    granted, rows, events, checkout, monkeypatch
) -> None:
    def _down(*_a: Any, **_kw: Any) -> None:
        raise rt.PodError("pod 'wt' is not running, so there is nothing to call.")

    monkeypatch.setattr(rt, "pod_api", _down)
    with pytest.raises(pods.AppPodFailed) as caught:
        _run(_api(checkout))
    assert caught.value.code == pods.POD_FAILED and "is not running" in str(caught.value)
    assert (rows[-1]["outcome"], rows[-1]["error"]) == ("failure", "PodError")


def test_an_unproven_owner_of_the_port_withholds_the_credential(
    granted, rows, events, checkout, monkeypatch
) -> None:
    def _unproven(*_a: Any, **_kw: Any) -> None:
        raise rt.PodOwnershipUnproven("could not prove ownership of :18423")

    monkeypatch.setattr(rt, "pod_api", _unproven)
    monkeypatch.setattr(rt, "mint_token", _unproven)
    assert _refused(_api(checkout)) == pods.OWNERSHIP_UNPROVEN
    assert _refused(_mint(checkout, _request("owner"))) == pods.OWNERSHIP_UNPROVEN
    assert [(r["operation"], r["outcome"]) for r in rows] == [
        ("pod.api", "denied"),
        ("pod.token", "denied"),
    ]


# ── the owner's sign-in token ───────────────────────────────────────────────


def test_the_owner_gets_the_token_for_that_one_response(
    granted, rows, events, checkout, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    signin = _run(_mint(checkout, _request("owner")))
    assert signin.token == MINTED
    assert MINTED not in repr(rows) and MINTED not in caplog.text
    assert rows == [
        {
            "caller": f"app:{APP}",
            "operation": "pod.token",
            "outcome": "allowed",
            "source": "app_context",
            "resources": f"name={POD} ttl={pods.TOKEN_TTL}",
            "error": "",
        }
    ]


@pytest.mark.parametrize(
    ("who", "code", "gate_rows"),
    [("app", pods.APP_TOKEN, 0), ("stranger", pods.NOT_OWNER, 1), ("none", pods.NO_REQUEST, 0)],
)
def test_anyone_but_the_owner_is_refused_with_no_token_minted(
    granted, rows, events, checkout, who: str, code: str, gate_rows: int
) -> None:
    request = None if who == "none" else _request(who)
    assert _refused(_mint(checkout, request)) == code
    assert not any(event.startswith("mint") for event in events)
    gate = [r for r in rows if r["operation"] != "pod.token"]
    assert len(gate) == gate_rows
    assert all(r["resources"] == "non_owner_block" for r in gate)
    seam = [r for r in rows if r["operation"] == "pod.token"]
    assert [(r["caller"], r["outcome"], r["error"]) for r in seam] == [
        (f"app:{APP}", "denied", code)
    ]


@pytest.mark.usefixtures("host_isolation")
def test_a_teammate_who_passes_the_owner_gate_is_refused(
    granted, rows, events, checkout, monkeypatch, tmp_path: Path
) -> None:
    enable_teammates(monkeypatch)
    people.reset_for_tests()
    crew_owner.set_owner_subject(OWNER)
    try:
        request = _request("teammate")
        assert is_owner_dashboard_request(request), "premise: the shared gate admits them"
        assert not is_host_owner_dashboard_request(request)
        assert _refused(_mint(checkout, request)) == pods.NOT_OWNER
    finally:
        people.reset_for_tests()
    assert not any(event.startswith("mint") for event in events)
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("pod.token", "denied", pods.NOT_OWNER)
    ]


# ── the seam's own pool ─────────────────────────────────────────────────────

#: Set by a test's caller, read inside the pod exchange it starts.
_CALLER_MARK: contextvars.ContextVar[str] = contextvars.ContextVar("pods_caller_mark", default="")


#: The pod exchanges, as the bound methods ``asyncio.to_thread`` would hand a pool.
_EXCHANGES = {pods.AppPodsSDK._api: "_api", pods.AppPodsSDK._mint: "_mint"}


def _pod_exchange_in(*callables: Any) -> str:
    """The pod exchange among *callables*, or ``""``.

    ``asyncio.to_thread`` submits ``functools.partial(Context.run, func, *args)``, so a
    partial's callee and arguments are searched too.
    """
    pending = list(callables)
    while pending:
        item = pending.pop()
        if isinstance(item, functools.partial):
            pending += [item.func, *item.args]
        name = _EXCHANGES.get(getattr(item, "__func__", None))
        if name:
            return name
    return ""


class _SharedPoolTripwire(ThreadPoolExecutor):
    """A loop's default executor for one test: it runs what it is given, except a pod
    exchange, which it records and refuses. The seam hands its exchange to its own pool,
    so on the seam's pool nothing is refused, while ``asyncio.to_thread`` lands here."""

    def __init__(self) -> None:
        super().__init__(max_workers=1, thread_name_prefix="shared-pool-tripwire")
        self.refused: list[str] = []

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        exchange = _pod_exchange_in(fn, *args)
        if exchange:
            self.refused.append(exchange)
            raise AssertionError(f"the pod exchange {exchange} reached the loop's shared pool")
        return super().submit(fn, *args, **kwargs)


def test_a_pod_read_never_runs_its_exchange_on_the_shared_pool(
    granted, rows, events, checkout, monkeypatch
) -> None:
    """A read's exchange runs on a thread of the seam's own pool and never reaches the
    loop's shared one, with the same steps, answer and row."""
    ran_on: list[str] = []
    stub_api = rt.pod_api

    def _api_on(*args: Any, **kw: Any) -> tuple[int, str]:
        ran_on.append(threading.current_thread().name)
        return stub_api(*args, **kw)

    monkeypatch.setattr(rt, "pod_api", _api_on)
    shared = _SharedPoolTripwire()

    async def _scenario() -> Any:
        asyncio.get_running_loop().set_default_executor(shared)
        return await _api(checkout)

    assert _run(_scenario()) == pods.PodApiAnswer(200, '{"ok": true}')
    assert shared.refused == []
    assert len(ran_on) == 1 and ran_on[0].startswith("mc-pods_"), ran_on
    assert events == ["lock", "pin", "pod_api GET /api/status write=False data=", "unlock"]
    assert [(r["operation"], r["outcome"]) for r in rows] == [("pod.api", "allowed")]


@pytest.mark.parametrize("call", ["api", "sign-in"])
def test_a_call_takes_the_pod_lock_on_the_seams_own_pool(
    granted, rows, checkout, monkeypatch, call: str
) -> None:
    """The pod's lock is taken, and so waited for, on a thread of the seam's own pool,
    never on the loop's shared one; the call ends with the same answer and the same one
    row."""
    real_mutex = rt.pod_name_mutex
    locked_on: list[str] = []

    @contextlib.contextmanager
    def _mutex(config: PodConfig, name: str) -> Iterator[None]:
        locked_on.append(threading.current_thread().name)
        with real_mutex(config, name):
            yield

    monkeypatch.setattr(rt, "pod_name_mutex", _mutex)
    monkeypatch.setattr(rt, "pod_api", lambda *a, **k: (200, '{"ok": true}'))
    monkeypatch.setattr(rt, "mint_token", lambda *a, **k: MINTED)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, name: 18423)
    shared = _SharedPoolTripwire()

    async def _scenario() -> Any:
        asyncio.get_running_loop().set_default_executor(shared)
        if call == "api":
            return await _api(checkout)
        return await _mint(checkout, _request("owner"))

    answer = _run(_scenario())
    assert shared.refused == []
    assert locked_on and all(name.startswith("mc-pods_") for name in locked_on), locked_on
    if call == "api":
        assert answer == pods.PodApiAnswer(200, '{"ok": true}')
    else:
        assert answer == pods.PodSignIn(MINTED, "http://kc-pod-18423.localhost:18423")
    operation = "pod.api" if call == "api" else "pod.token"
    assert [(r["operation"], r["outcome"]) for r in rows] == [(operation, "allowed")]


@pytest.mark.parametrize("call", ["api", "sign-in"])
def test_the_callers_context_reaches_the_pod_exchange(
    granted, rows, events, checkout, monkeypatch, call: str
) -> None:
    """The exchange sees the context variables its caller set, as a call through
    ``asyncio.to_thread`` does."""
    seen: list[str] = []
    stub_api, stub_mint = rt.pod_api, rt.mint_token

    def _api_seen(*args: Any, **kw: Any) -> tuple[int, str]:
        seen.append(_CALLER_MARK.get())
        return stub_api(*args, **kw)

    def _mint_seen(*args: Any, **kw: Any) -> str:
        seen.append(_CALLER_MARK.get())
        return stub_mint(*args, **kw)

    monkeypatch.setattr(rt, "pod_api", _api_seen)
    monkeypatch.setattr(rt, "mint_token", _mint_seen)

    async def _scenario() -> Any:
        _CALLER_MARK.set("set by the caller")
        if call == "api":
            return await _api(checkout)
        return await _mint(checkout, _request("owner"))

    _run(_scenario())
    assert seen == ["set by the caller"]


@pytest.fixture()
def cold_pod_pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[threading.Thread]]:
    """No pod pool yet, as after a gateway start; yields the thread of each build.

    Building the pool starts its threads on the building thread, so the thread a build
    runs on is the thread that waits for those starts. The pool the test builds is shut
    down after it, and the process's own pool is put back.
    """
    built_on: list[threading.Thread] = []

    class _RecordingPool(EnqueueOnlyThreadPoolExecutor):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            built_on.append(threading.current_thread())
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(pods, "_pool", None)
    monkeypatch.setattr(pods, "EnqueueOnlyThreadPoolExecutor", _RecordingPool)
    yield built_on
    built = pods._pool
    if built is not None:
        built.shutdown(wait=True)


def test_the_first_pod_call_builds_the_pod_pool_off_the_event_loop(
    cold_pod_pool: list[threading.Thread], granted, rows, events, checkout
) -> None:
    """The first call after a gateway start builds the pool, and the event loop every
    chat shares does not wait for the build's thread starts."""
    loop_threads: list[threading.Thread] = []

    async def _scenario() -> Any:
        loop_threads.append(threading.current_thread())
        return await _api(checkout)

    assert _run(_scenario()) == pods.PodApiAnswer(200, '{"ok": true}')
    assert len(cold_pod_pool) == 1 and len(loop_threads) == 1
    assert cold_pod_pool[0] is not loop_threads[0]
    assert pods._pool is not None


def test_the_pod_pool_is_created_once_bounded_and_named() -> None:
    pool = pods._pod_executor()
    assert pool is pods._pod_executor()
    assert pool._thread_name_prefix == "mc-pods"
    assert pool._max_workers == pods.MAX_POD_WORKERS


def test_a_host_that_refuses_the_pod_pool_a_thread_runs_the_read_as_before(
    granted, rows, events, checkout, monkeypatch, caplog
) -> None:
    """A pool the host cannot start a thread for leaves the read on the shared pool with
    the same answer and row, and keeps nothing, so the next call tries the build again."""

    def _refused(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(pods, "_pool", None)
    monkeypatch.setattr(pods, "EnqueueOnlyThreadPoolExecutor", _refused)
    caplog.set_level(logging.WARNING, logger=pods.__name__)
    assert _run(_api(checkout)) == pods.PodApiAnswer(200, '{"ok": true}')
    assert pods._pool is None
    assert [(r["operation"], r["outcome"]) for r in rows] == [("pod.api", "allowed")]
    assert "pod pool unavailable (RuntimeError)" in caplog.text


# ── a hold of the pod's lock is bounded ─────────────────────────────────────

#: How much a pacing pod sends before it hangs up: far past the budget on the test's
#: clock and never a whole head, so a deadline that never fires fails the test instead of
#: hanging it, however far ahead of the client the pod runs.
_PACED_UNITS = 2_000
#: The status of each pacing answer whose head arrives whole and whose body never ends.
_STREAMED = {"body": b"200 OK", "error": b"500 Internal Server Error", "refused": b"403 Forbidden"}


class _PacedPod(socketserver.StreamRequestHandler):
    """A pod gateway that keeps its answer open a little at a time, on the test's clock.

    ``body``, ``error`` and ``refused`` send a whole head (200, 500 and 403), wait until
    the client reads the body, then send a frame every 5 s for as long as it listens, as
    a server-sent-events route does. ``head`` sends the status line and headers one byte
    every 19 s, inside the 20 s a mint's wait allows and the 30 s a request's does, so
    the head never ends. Every pause is the clock's, never a real sleep.
    """

    clock: ManualClock
    mode: str
    body_read: threading.Event

    def handle(self) -> None:
        request = b""
        while not request.endswith(b"\r\n\r\n"):
            byte = self.rfile.read(1)
            if not byte:
                return
            request += byte
        method, target = request.decode("latin-1").split(" ", 2)[:2]
        cast(Any, self.server).seen.append({"method": method, "target": target})
        try:
            if self.mode in _STREAMED:
                status = _STREAMED[self.mode]
                self._send(b"HTTP/1.1 " + status + b"\r\nContent-Type: text/event-stream\r\n\r\n")
                if not self.body_read.wait(FALLBACK_TIMEOUT_SECS):
                    return  # the client never read the body: the test fails, not hangs
                for _ in range(_PACED_UNITS):
                    self._send(b"data: tick\n\n", pause=5)
            else:
                for byte in b"HTTP/1.1 200 OK\r\nX-Paced: " + b"a" * _PACED_UNITS:
                    self._send(bytes([byte]), pause=19)
        except OSError:
            return  # the caller hung up, which is what its deadline does

    def _send(self, data: bytes, *, pause: float = 0.0) -> None:
        self.wfile.write(data)
        if pause:
            self.clock.advance(pause)


@pytest.fixture()
def paced(
    stub_gateway, granted, monkeypatch: pytest.MonkeyPatch, tmp_path: Path  # noqa: F811
) -> SimpleNamespace:
    """The stub pod answering through :class:`_PacedPod` on a clock only the pod moves.

    Records the sockets the bounded hold opens and, as each hold lets go of the pod's
    lock, which of them were still open.
    """
    clock = ManualClock()
    clock.install(monkeypatch, pods)
    clock.install(monkeypatch, loopback_http)
    state = SimpleNamespace(
        server=stub_gateway,
        clock=clock,
        body_read=threading.Event(),
        opened=[],
        open_at_unlock=[],
        checkout=tmp_path / "wts" / POD,
    )
    state.checkout.mkdir(parents=True)
    rt.write_env_file(PodConfig.load(), POD, {"CHECKOUT": str(state.checkout)})
    _hold_both_families()

    class _Counted(loopback_http._DeadlineSocket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            state.opened.append(self)

    real_mutex, real_read, real_cause = rt.pod_name_mutex, rt._read_capped, rt._mint_403_cause

    @contextlib.contextmanager
    def _mutex(cfg: PodConfig, name: str) -> Iterator[None]:
        with real_mutex(cfg, name):
            try:
                yield
            finally:
                state.open_at_unlock.append([s for s in state.opened if s.fileno() != -1])

    def _read(stream: Any, *args: Any) -> str:
        state.body_read.set()
        return real_read(stream, *args)

    def _cause(exc: Any, name: str) -> str:
        state.body_read.set()
        return real_cause(exc, name)

    def _pace(mode: str) -> None:
        handler = type("_Paced", (_PacedPod,), {})
        handler.clock, handler.mode, handler.body_read = clock, mode, state.body_read
        monkeypatch.setattr(stub_gateway, "RequestHandlerClass", handler)

    def _taken_by_another_thread() -> bool:
        taken = threading.Event()

        def _take() -> None:
            with real_mutex(PodConfig.load(), POD):
                taken.set()

        thread = threading.Thread(target=_take, daemon=True)
        thread.start()
        thread.join(FALLBACK_TIMEOUT_SECS)
        return taken.is_set()

    monkeypatch.setattr(loopback_http, "_DeadlineSocket", _Counted)
    monkeypatch.setattr(rt, "pod_name_mutex", _mutex)
    monkeypatch.setattr(rt, "_read_capped", _read)
    monkeypatch.setattr(rt, "_mint_403_cause", _cause)
    state.pace, state.taken_by_another_thread = _pace, _taken_by_another_thread
    return state


def _out_of_time(what: str) -> str:
    return f"{pods.POD_FAILED}: {what} did not finish within {pods.HOLD_BUDGET_SECS:g} seconds"


def _assert_bounded(
    paced: SimpleNamespace, rows: list[dict[str, Any]], row: dict[str, Any]
) -> None:
    """The hold closed every socket before it let go, the lock is free, one row says so."""
    assert paced.opened, "the hold went through the deadline socket"
    assert paced.open_at_unlock == [[]]
    assert paced.taken_by_another_thread()
    assert rows == [{"caller": f"app:{APP}", "source": "app_context", **row}]
    assert FIXTURE_TOKEN not in repr(rows)


@pytest.mark.parametrize("mode", ["body", "error", "head"])
def test_a_read_the_pod_keeps_open_fails_by_the_budget_and_frees_the_lock(
    paced, rows, mode: str
) -> None:
    """(a) a body that streams forever, a non-2xx answer's included; (b) a head sent one
    byte at a time."""
    paced.pace(mode)
    with pytest.raises(pods.AppPodFailed) as caught:
        _run(_api(paced.checkout, "GET", "/stream"))
    assert str(caught.value) == _out_of_time(f"GET /api/stream on pod {POD!r}")
    assert "tick" not in str(caught.value) and FIXTURE_TOKEN not in str(caught.value)
    assert [seen["target"].split("?", 1)[0] for seen in paced.server.seen] == ["/api/stream"]
    assert paced.body_read.is_set() is (mode != "head")
    _assert_bounded(
        paced,
        rows,
        {
            "operation": "pod.api",
            "outcome": "failure",
            "resources": f"name={POD} method=GET path=/api/stream status=0",
            "error": "PodError",
        },
    )


@pytest.mark.parametrize("answer", ["head", "refused"])
@pytest.mark.parametrize("call", ["api", "sign-in"])
def test_a_mint_the_pod_keeps_open_fails_by_the_budget_and_frees_the_lock(
    paced, rows, monkeypatch, call: str, answer: str
) -> None:
    """(c) the pod's answer to the mint, the api's own and the owner's sign-in, kept
    open: a head sent one byte at a time, or a refusal whose body never ends. The mint
    is in the hold, so the budget bounds it too."""
    monkeypatch.setattr(rt, "mint_token", _REAL_MINT)
    monkeypatch.setattr(rt, "port_owner", lambda *a, **k: rt.OWNER_POD)
    monkeypatch.setattr(rt, "_pod_mint_secret", lambda *a, **k: "pod-secret-for-the-test")
    paced.pace(answer)
    if call == "api":
        coro = _api(paced.checkout, "GET", "/status")
        what = f"GET /api/status on pod {POD!r}"
        row = {
            "operation": "pod.api",
            "resources": f"name={POD} method=GET path=/api/status status=0",
        }
    else:
        coro = _mint(paced.checkout, _request("owner"))
        what = f"the sign-in for pod {POD!r}"
        row = {"operation": "pod.token", "resources": f"name={POD} ttl={pods.TOKEN_TTL}"}
    with pytest.raises(pods.AppPodFailed) as caught:
        _run(coro)
    assert str(caught.value) == _out_of_time(what)
    assert [seen["target"].split("?", 1)[0] for seen in paced.server.seen] == ["/api/token/local"]
    assert paced.body_read.is_set() is (answer == "refused")
    _assert_bounded(paced, rows, {**row, "outcome": "failure", "error": "PodError"})


@pytest.mark.parametrize("answer", ["head", "refused"])
def test_the_mint_over_tcp_ends_by_its_deadline_with_its_socket_closed(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """A host with no ``AF_UNIX`` mints over loopback TCP, and the deadline bounds that
    exchange too: a head sent one byte at a time runs out of it, and a refusal ends the
    call at once. Either way the call returns with every socket it opened closed."""
    clock = ManualClock()
    clock.install(monkeypatch, loopback_http)
    opened: list[socket.socket] = []

    class _Counted(loopback_http._DeadlineSocket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            opened.append(self)

    body_read = threading.Event()
    handler = type("_Paced", (_PacedPod,), {"clock": clock, "mode": answer, "body_read": body_read})
    server = socketserver.TCPServer(("127.0.0.1", 0), handler)
    cast(Any, server).seen = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(loopback_http, "_DeadlineSocket", _Counted)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)
    monkeypatch.setattr(rt, "derive_port", lambda *a, **k: server.server_address[1])
    monkeypatch.setattr(rt, "port_owner", lambda *a, **k: rt.OWNER_POD)
    monkeypatch.setattr(rt, "_pod_mint_secret", lambda *a, **k: "pod-secret-for-the-test")
    monkeypatch.setattr(rt, "_attested_gateway_tcp_verifier", lambda *a, **k: lambda sock: None)
    deadline = clock.monotonic() + pods.HOLD_BUDGET_SECS
    try:
        with pytest.raises(rt.PodError) as caught:
            _REAL_MINT(
                PodConfig.load(),
                POD,
                deadline=deadline,  # flake-ok: a manual-clock instant
            )
    finally:
        body_read.set()  # a refused pod waits for a body read the TCP mint never makes
        server.shutdown()
        server.server_close()
        thread.join(FALLBACK_TIMEOUT_SECS)
    assert opened and [s.fileno() for s in opened] == [-1] * len(opened)
    assert [seen["target"].split("?", 1)[0] for seen in cast(Any, server).seen] == [
        "/api/token/local"
    ]
    message = str(caught.value)
    assert "pod-secret-for-the-test" not in message
    if answer == "head":
        assert "ran past its deadline" in message and clock.monotonic() >= deadline
    else:
        assert "HTTP Error 403" in message


def test_each_message_gets_a_fresh_send_id_the_pod_accepts() -> None:
    from kiro_crew.dashboard.chat_delivery import normalize_send_id

    first, second = pods._send_id(), pods._send_id()
    assert first != second
    assert normalize_send_id(first) == first and normalize_send_id(second) == second


@pytest.mark.parametrize("version", ["0.14.3", "0.11.9", "", "not-a-version"])
def test_a_message_to_a_pod_that_does_not_mark_agent_turns_is_refused(
    granted, rows, events, checkout, version: str
) -> None:
    """A pod before 0.15.0 drops ``turn_origin`` or ``launch_origin`` and would run the
    message with a person's rights or read a picture it names, so it is refused unsent,
    under the pin's lock; so is an unreadable version."""
    old = POD_VERSION[0]
    POD_VERSION[0] = version
    try:
        refused = _refused(_api(checkout, "POST", "/chat", body='{"message": "hi"}'))
    finally:
        POD_VERSION[0] = old
    assert refused == pods.WRITE_NOT_ALLOWED
    assert events == ["lock", "pin", "version", "unlock"]


def test_a_mode_write_asks_no_version(granted, rows, events, checkout) -> None:
    _run(_api(checkout, "POST", "/chat/mode", body='{"mode": "trust"}'))
    assert "version" not in events


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_a_read_of_the_chat_route_asks_no_version(granted, rows, events, checkout, method) -> None:
    POD_VERSION[0], old = "0.11.0", POD_VERSION[0]
    try:
        _run(_api(checkout, method, "/chat?ws=1"))
    finally:
        POD_VERSION[0] = old
    assert "version" not in events
