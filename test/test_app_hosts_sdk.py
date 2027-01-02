"""``ctx.hosts`` (seam level 105): an app's own remote hosts, inside the owner's limits.

What is pinned: the seam exists only for a manifest that declares ``permissions.hosts``
as the literal ``true``, a staged flag grant an install approves and an update that adds
it holds for the owner, and every call re-reads it; a launch runs the owner's own launch
work (``cloud_launch_start``) with the injected engine, stamped with the app's name and
an expiry; the limits (hosts per app, lifetime, sizes) refuse before anything is created
and are read again inside the launch lock; a removal acts only on a job the app launched,
with the tag, profile and region taken from the job; the lifetime sweep removes an
expired app host whatever the grant says and never touches the owner's; every call writes
one Security Event Log row as ``app:<name>``; and no sign-in code, raw AWS text or
credential reaches an answer or a row.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

import pytest

from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import hosts_attach, hosts_grant
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.apps import point_grants
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.apps.update_consent import widened_permissions
from kiro_crew.cloud import aws
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import sizes
from kiro_crew.config.sections_app_hosts import DEFAULT_SIZES, AppHostsConfig
from kiro_crew.dashboard import cloud_app_hosts_sweep as sweep
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.deploy import profiles
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "host-app"
OTHER_APP = "other-app"
PROFILE = "dev"
REGION = "us-west-2"
INSTANCE = "i-0abc123456789def0"
#: A sign-in code a parked job holds; it must never reach an app.
DEVICE_CODE = "WXYZ-9876"


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


class _Handle:
    already_logged_in = True
    url = ""
    code = ""
    ports: list = []

    def wait(self, cancel: Any) -> bool:
        return True

    def close(self) -> None:
        pass


def stack_id_for(tag: str, region: str = REGION, n: int = 1) -> str:
    """The id CloudFormation gives the *n*-th stack named for *tag* (a rebuild gets a new one)."""
    return (
        f"arn:aws:cloudformation:{region}:123456789012:stack/kirocrew-{tag}/"
        f"0000000{n}-aaaa-bbbb-cccc-0123456789ab"
    )


class _Engine:
    """The injected launch engine: no AWS call, every step succeeds."""

    def __init__(self) -> None:
        self.provisioned: list[dict[str, str]] = []

    def preflight(self, profile: str, region: str) -> None:
        pass

    def provision(
        self,
        *,
        tag: str,
        size_key: str,
        profile: str,
        region: str,
        on_stack_id: Optional[Callable[[str], None]] = None,
    ) -> str:
        self.provisioned.append({"tag": tag, "size": size_key, "profile": profile})
        if on_stack_id is not None:
            on_stack_id(stack_id_for(tag, region))
        return INSTANCE

    def begin_signin(self, *, instance_id: str, profile: str, region: str) -> _Handle:
        return _Handle()

    def register(self, *, instance_id: str, tag: str, profile: str, region: str) -> None:
        pass

    def teardown(self, *, tag: str, profile: str, region: str) -> bool:
        return True


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's data home is its own, with one registered profile, on a POSIX host."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    _floor_monkeypatch.setattr(hc.sys, "platform", "linux")
    profiles.save_registry({"profiles": [profiles.make_entry(PROFILE, REGION)], "default": PROFILE})
    # An installed app has a gateway secret; a launch is refused without its identity.
    _floor_monkeypatch.setattr(hosts_attach, "current_install", lambda _app: "install-one")


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The grant holds unless a test sets ``refusal``."""
    state = {"refusal": ""}
    monkeypatch.setattr(hosts, "grant_refusal", lambda _app: state["refusal"])
    return state


@pytest.fixture()
def limits(monkeypatch: pytest.MonkeyPatch) -> dict[str, Optional[AppHostsConfig]]:
    """The owner's ``app_hosts`` section; a test replaces ``cfg`` to change it (``None``:
    the config read lost a layer)."""
    holder: dict[str, Optional[AppHostsConfig]] = {"cfg": AppHostsConfig()}
    monkeypatch.setattr(hosts, "_limits", lambda: holder["cfg"])
    return holder


@pytest.fixture()
def engine() -> _Engine:
    return _Engine()


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """The seam's clock, held still: a test moves ``now`` itself."""
    held = {"now": time.time()}
    monkeypatch.setattr(hosts, "time", SimpleNamespace(time=lambda: held["now"]))
    return held


@pytest.fixture()
def state(tmp_path: Path, engine: _Engine) -> SimpleNamespace:
    return SimpleNamespace(
        owner_id="owner-1",
        cloud_launch_sync=True,
        cloud_launch_engine=engine,
        cloud_launch_store=lj.LaunchJobStore(root=tmp_path / "launch-jobs"),
    )


@pytest.fixture()
def deletes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Every EC2 stack delete, as ``(tag, profile, region)``; no AWS call is made.

    As ``ec2.destroy(wait=False)`` answers: the first delete of a tag is accepted, and a
    later one finds the stack gone.
    """
    seen: list[tuple[str, str, str]] = []

    def _destroy(
        tag: str, profile: str, region: str, wait: bool = True, stack_id: str = ""
    ) -> dict:
        assert stack_id == stack_id_for(tag, region), "an app's host is deleted by its id"
        again = any(s[0] == tag for s in seen)
        seen.append((tag, profile, region))
        if again:
            return {"tag": tag, "destroyed": True, "already_absent": True}
        return {"tag": tag, "destroyed": True, "waited": False}

    def _find_stack(tag: str, *a: Any, stack_id: str = "") -> Any:
        # Present until a delete of the tag was accepted.
        return None if any(s[0] == tag for s in seen) else {"StackName": f"kirocrew-{tag}"}

    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", _destroy)
    monkeypatch.setattr(hc.ec2, "find_stack", _find_stack)
    monkeypatch.setattr(hc.ec2, "wait_for_delete", lambda *a, **k: True)
    monkeypatch.setattr(hc.connect_mod, "unregister_instance", lambda *a: True)
    monkeypatch.setattr(hc.source_mod, "delete_source", lambda *a: None)
    return seen


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _sdk(state: Any, app: str = APP) -> hosts.AppHostsSDK:
    return hosts.AppHostsSDK(app, http_app={"state": state})


def _refused(coro: Any) -> str:
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(coro)
    return caught.value.code


def _launch(state: Any, app: str = APP, **kw: Any) -> Any:
    args: dict[str, Any] = {"provider_id": "aws_ec2", "profile": PROFILE, "size_key": "light"}
    args.update(kw)
    return _sdk(state, app).launch(**args)


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def _jobs(state: Any) -> list[lj.LaunchJob]:
    return list(state.cloud_launch_store.list())


def _owner_job(state: Any, *, status: str = lj.DONE, tag: str = "kc-owner") -> lj.LaunchJob:
    job = state.cloud_launch_store.create(profile=PROFILE, region=REGION, size_key="light")
    job.status, job.tag, job.instance_id = status, tag, "i-0owner000000000001"
    state.cloud_launch_store.save(job)
    return job


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_the_literal_true_declares_it() -> None:
    for loose in ("true", 1, None):
        assert Permissions.from_dict({"hosts": loose}).hosts is False
    declared = Permissions.from_dict({"hosts": True})
    assert declared.hosts is True and declared.to_dict() == {"hosts": True}


def test_the_context_carries_the_seam_only_for_a_declaring_app(tmp_path: Path) -> None:
    assert build_app_context(APP, tmp_path, permissions={}).hosts is None
    assert build_app_context(APP, tmp_path, permissions={"hosts": "true"}).hosts is None
    declared = build_app_context(APP, tmp_path, permissions={"hosts": True})
    assert isinstance(declared.hosts, hosts.AppHostsSDK)
    assert declared.hosts.app_name == APP
    assert declared.hosts.Refused is hosts.AppHostRefused
    assert declared.hosts.Failed is hosts.AppHostFailed


def test_the_grant_is_an_explicit_only_staged_family() -> None:
    family = hosts_grant.GRANT_FAMILY
    assert family in point_grants.point_grant_families()
    assert family in point_grants.explicit_only_grant_families()
    entries = hosts_grant.hosts_grant_entries({"hosts": True})
    assert entries == {family: [hosts_grant.GRANT_ENTRY]}
    for loose in ({"hosts": "true"}, {"hosts": 1}, {}):
        assert hosts_grant.hosts_grant_entries(loose) == {family: []}


def test_the_trust_prompt_the_install_summary_and_an_update_show_it() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"hosts": True}})
    assert disclosed is not None and disclosed["permissions"]["hosts"] is True
    summary = format_permissions_summary(_manifest(hosts=True))
    assert "Hosts:" in summary and "never your own machines" in summary
    assert "Hosts:" not in format_permissions_summary(_manifest())
    assert "hosts" in widened_permissions({}, {"hosts": True})
    assert "hosts" not in widened_permissions({"hosts": True}, {"hosts": True})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    assert widening_refusal(_manifest(hosts=True), _baseline()) == "permission_widening"
    assert widening_refusal(_manifest(hosts=True), _baseline(hosts=True)) is None


def test_the_backend_sdk_names_nothing_of_it() -> None:
    """Gateway-only: the sandboxed backend has no context and no host name."""
    for name in ("hosts", "AppHostsSDK", "AppHostRefused", "AppHostFailed"):
        assert not hasattr(sdk, name), name


# ── the grant ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("refusal", [hosts.NOT_DECLARED, hosts.NOT_APPROVED, hosts.NOT_ENABLED])
def test_every_grant_refusal_refuses_every_call_with_nothing_launched(
    granted, rows, limits, state, engine, refusal: str
) -> None:
    owner = _owner_job(state)
    granted["refusal"] = refusal
    calls = [
        _sdk(state).providers(),
        _sdk(state).limits(),
        _sdk(state).list(),
        _launch(state),
        _sdk(state).status(owner.id),
        _sdk(state).remove(owner.id),
    ]
    for call in calls:
        assert _refused(call) == refusal
    assert engine.provisioned == []
    assert [j.id for j in _jobs(state)] == [owner.id]
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        (op, "denied", refusal)
        for op in (
            "hosts.providers",
            "hosts.limits",
            "hosts.list",
            "hosts.launch",
            "hosts.status",
            "hosts.remove",
        )
    ]
    assert {r["caller"] for r in rows} == {f"app:{APP}"}


def test_a_manifest_that_does_not_declare_it_refuses_through_the_real_reading(
    rows, limits, state, monkeypatch
) -> None:
    from kiro_crew.apps import manager

    monkeypatch.setattr(manager, "get_app_manifest", lambda _n: _manifest())
    assert _refused(_launch(state)) == hosts.NOT_DECLARED
    assert _jobs(state) == []


def test_without_the_gateway_state_the_seam_is_unavailable(granted, rows, limits) -> None:
    assert _refused(hosts.AppHostsSDK(APP).list()) == hosts.HOSTS_UNAVAILABLE


# ── launch ──────────────────────────────────────────────────────────────────


def test_a_launch_runs_the_owners_launch_stamped_with_the_app_and_an_expiry(
    granted, rows, limits, state, engine
) -> None:
    before = time.time()
    host = _run(_launch(state, label="verify #42"))
    job = state.cloud_launch_store.get(host["job_id"])
    assert job is not None and job.status == lj.DONE
    assert job.launched_by == APP and job.label == "verify #42"
    assert job.profile == PROFILE and job.region == REGION and job.signin_skipped is True
    assert before + 4 * 3600 <= job.expires_at <= time.time() + 4 * 3600
    assert engine.provisioned == [{"tag": job.tag, "size": "light", "profile": PROFILE}]
    assert host["status"] == lj.DONE and host["live"] is True
    assert host["instance_id"] == INSTANCE
    assert set(host) == {
        "job_id",
        "provider_id",
        "profile",
        "region",
        "size_key",
        "label",
        "status",
        "steps",
        "tag",
        "instance_id",
        "signin_skipped",
        "sign_in",
        "signed_in",
        "awaiting_owner_signin",
        "signin_waiting_since",
        "pod_key_sent",
        "created_at",
        "expires_at",
        "removed_at",
        "removing",
        "removal_requested_at",
        "removal_failures",
        "created_nothing",
        "error_detail",
        "error_source",
        "counts_against_limit",
        "forget_allowed_at",
        "may_remain",
        "live",
        "error",
        "pods",
        "pods_offered",
        "can_run_pods",
        "removal",
        "attach",
    }
    assert host["removal"] == "delete" and host["attach"] is False
    [row] = rows
    assert row["operation"] == "hosts.launch" and row["outcome"] == "allowed"
    assert row["resources"] == f"job={job.id} provider=aws_ec2 size=light sign_in=skip"
    assert PROFILE not in json.dumps(row)


def test_the_providers_leave_out_a_lane_that_asks_for_a_confirmation(
    granted, rows, limits, state, monkeypatch
) -> None:
    def _row(lane: str, confirm: str = "") -> SimpleNamespace:
        return SimpleNamespace(
            id=lane, kind=lane, label=lane, posix_only=True, confirm_before_launch=confirm
        )

    lanes = [_row("aws_ec2"), _row("aws_fargate", "img <- secret"), _row("kiro_managed_env")]
    monkeypatch.setattr(
        "kiro_crew.platform.provisioner_listing.offered_provisioners", lambda: lanes
    )
    assert [p["id"] for p in _run(_sdk(state).providers())] == ["aws_ec2", "ssh_attach"]
    assert _refused(_launch(state, provider_id="aws_fargate")) == hosts.UNKNOWN_PROVIDER
    assert _refused(_launch(state, provider_id="kiro_managed_env")) == hosts.UNKNOWN_PROVIDER
    monkeypatch.setattr(hc.sys, "platform", "win32")
    assert _run(_sdk(state).providers()) == []
    assert _jobs(state) == []


def test_a_profile_outside_the_owners_registry_is_refused(granted, rows, limits, state) -> None:
    assert _refused(_launch(state, profile="prod-admin")) == hosts.UNKNOWN_PROFILE
    assert _refused(_launch(state, profile="bad profile!")) == hosts.INVALID_ARGUMENT
    assert _jobs(state) == []


def test_the_empty_profile_is_the_registrys_default(granted, rows, limits, state) -> None:
    host = _run(_launch(state, profile=""))
    # The launch uses the owner's default; its name stays the owner's.
    assert state.cloud_launch_store.get(host["job_id"]).profile == PROFILE
    assert host["profile"] == "" and host["region"] == REGION


@pytest.mark.parametrize(
    "kw",
    [
        {"label": "x" * (hosts.MAX_LABEL_CHARS + 1)},
        {"label": "two\nlines"},
        {"ttl_hours": True},
        {"ttl_hours": 0},
        {"ttl_hours": float("nan")},
        {"skip_signin": "yes"},
        {"provider_id": 7},
    ],
)
def test_an_argument_that_is_not_one_is_refused(granted, rows, limits, state, kw) -> None:
    assert _refused(_launch(state, **kw)) == hosts.INVALID_ARGUMENT
    assert _jobs(state) == []


# ── limits ──────────────────────────────────────────────────────────────────


def test_the_default_sizes_are_the_two_cheapest_tiers() -> None:
    cheapest = sorted(sizes.TIERS_BY_KEY.values(), key=lambda t: t.approx_usd_per_hr)[:2]
    assert list(DEFAULT_SIZES) == [t.key for t in cheapest]
    cfg = AppHostsConfig()
    assert (cfg.max_live_per_app, cfg.lifetime_hours) == (2, 4)


def test_the_section_clamps_what_it_loads() -> None:
    cfg = AppHostsConfig.from_raw({"max_live_per_app": 99, "lifetime_hours": 0, "sizes": "x"})
    assert (cfg.max_live_per_app, cfg.lifetime_hours, cfg.sizes) == (20, 1, [])
    assert AppHostsConfig.from_raw({"sizes": [" power ", 3, "power"]}).sizes == ["power"]


def test_the_limits_come_from_the_owners_config(granted, rows, state, tmp_path) -> None:
    (tmp_path / "home" / "config.json").write_text(
        json.dumps({"app_hosts": {"max_live_per_app": 1, "lifetime_hours": 2}}), encoding="utf-8"
    )
    answer = _run(_sdk(state).limits())
    assert answer == {
        "max_live_per_app": 1,
        "lifetime_hours": 2,
        "sizes": ["light", "light-x86"],
        "live": 0,
        "has_saved_key": False,
        "has_saved_pod_key": False,
        "max_attached_per_app": 3,
        "attached": 0,
        "max_pods_per_host": 3,
        "max_bundle_bytes": 64 * 1024 * 1024,
        "max_pod_phase_secs": 1800,
    }


def test_a_size_outside_the_list_is_refused(granted, rows, limits, state) -> None:
    assert _refused(_launch(state, size_key="power")) == hosts.SIZE_NOT_ALLOWED
    limits["cfg"] = AppHostsConfig(sizes=["power"])
    assert _run(_launch(state, size_key="power"))["size_key"] == "power"


def test_a_lifetime_longer_than_the_owners_is_refused(granted, rows, limits, state, clock) -> None:
    too_long = _launch(state, ttl_hours=5)  # flake-ok: a host lifetime, not a wait
    assert _refused(too_long) == hosts.LIFETIME_TOO_LONG
    host = _run(_launch(state, ttl_hours=0.5))  # flake-ok: a host lifetime, not a wait
    assert host["expires_at"] == clock["now"] + 1800


def test_the_hosts_per_app_limit_counts_only_its_own_live_hosts(
    granted, rows, limits, state
) -> None:
    _owner_job(state)
    _run(_launch(state, app=OTHER_APP))
    _run(_launch(state))
    _run(_launch(state))
    assert _refused(_launch(state)) == hosts.HOST_LIMIT_REACHED
    assert sum(1 for j in _jobs(state) if j.launched_by == APP) == 2
    # A failed launch that left nothing frees its slot.
    gone = next(j for j in _jobs(state) if j.launched_by == APP)
    gone.status, gone.rolled_back, gone.instance_id = lj.FAILED, True, ""
    state.cloud_launch_store.save(gone)
    assert _run(_launch(state))["status"] == lj.DONE
    limits["cfg"] = AppHostsConfig(max_live_per_app=0)
    assert _refused(_launch(state, app=OTHER_APP)) == hosts.HOST_LIMIT_REACHED


def test_the_limit_is_read_again_inside_the_launch_lock(
    granted, rows, limits, state, monkeypatch
) -> None:
    """Hosts that land after the checks before the lock are still counted inside it."""
    from kiro_crew.dashboard import cloud_launch_start

    real = cloud_launch_start.start_launch

    async def _two_land_first(st: Any, **kw: Any) -> Any:
        for _ in range(2):
            job = st.cloud_launch_store.create(
                profile=PROFILE, region=REGION, size_key="light", launched_by=APP
            )
            job.status = lj.DONE
            st.cloud_launch_store.save(job)
        return await real(st, **kw)

    monkeypatch.setattr(cloud_launch_start, "start_launch", _two_land_first)
    assert _refused(_launch(state)) == hosts.HOST_LIMIT_REACHED
    assert len(_jobs(state)) == 2


def test_a_launch_while_another_runs_is_refused(granted, rows, limits, state, engine) -> None:
    _owner_job(state, status=lj.RUNNING)
    assert _refused(_launch(state)) == hosts.LAUNCH_ALREADY_RUNNING
    assert engine.provisioned == []
    assert len(_jobs(state)) == 1


# ── list, status and remove: only its own ───────────────────────────────────


def test_list_and_status_show_only_the_apps_own_hosts(granted, rows, limits, state) -> None:
    owner = _owner_job(state)
    other = _run(_launch(state, app=OTHER_APP))
    mine = _run(_launch(state))
    assert [h["job_id"] for h in _run(_sdk(state).list())] == [mine["job_id"]]
    assert _run(_sdk(state).status(mine["job_id"]))["job_id"] == mine["job_id"]
    for foreign in (owner.id, other["job_id"], "0123456789ab"):
        assert _refused(_sdk(state).status(foreign)) == hosts.UNKNOWN_HOST
    assert _refused(_sdk(state).status("../../etc")) == hosts.INVALID_ARGUMENT


def test_remove_never_touches_a_host_the_app_did_not_launch(
    granted, rows, limits, state, deletes
) -> None:
    owner = _owner_job(state)
    other = _run(_launch(state, app=OTHER_APP))
    for foreign in (owner.id, other["job_id"]):
        assert _refused(_sdk(state).remove(foreign)) == hosts.UNKNOWN_HOST
    assert deletes == []
    assert all(not j.removed_at for j in _jobs(state))


def test_remove_deletes_the_jobs_own_stack_and_records_it_once_confirmed(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    asked = _run(_sdk(state).remove(host["job_id"]))
    assert deletes == [(job.tag, PROFILE, REGION)]
    # Accepted, not confirmed: the host still stands and still counts.
    assert asked["removing"] is True and asked["removed_at"] == 0 and asked["live"] is True
    assert [h["job_id"] for h in _run(_sdk(state).list())] == [host["job_id"]]
    _due_now(state, host["job_id"])
    confirmed = _run(_sdk(state).remove(host["job_id"]))
    assert confirmed["removed_at"] > 0 and confirmed["live"] is False
    assert confirmed["removing"] is False
    assert _run(_sdk(state).list()) == []
    again = _run(_sdk(state).remove(host["job_id"]))
    assert again["removed_at"] == confirmed["removed_at"] and len(deletes) == 2
    removes = [r for r in rows if r["operation"] == "hosts.remove"]
    assert [r["outcome"] for r in removes] == ["allowed", "allowed", "allowed"]
    assert removes[0]["resources"].endswith("state=removing")


def test_remove_of_a_launch_still_running_cancels_it(granted, rows, limits, state, deletes) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    job.status = lj.RUNNING
    state.cloud_launch_store.save(job)
    removed = _run(_sdk(state).remove(job.id))
    assert removed["status"] == lj.CANCELLED and deletes == []


# ── the lifetime sweep ──────────────────────────────────────────────────────


def test_the_sweep_removes_expired_app_hosts_whatever_the_grant_says(
    granted, rows, limits, state, deletes
) -> None:
    expired = _run(_launch(state, ttl_hours=1))  # flake-ok: a host lifetime, not a wait
    fresh = _run(_launch(state, app=OTHER_APP))
    owner = _owner_job(state)
    granted["refusal"] = hosts.NOT_ENABLED
    rows.clear()
    later = time.time() + 2 * 3600
    # The first pass asks for the delete; the next finds the stack gone.
    assert _run(hosts.expire_hosts(state, now=later)) == []
    assert _run(hosts.expire_hosts(state, now=later)) == [expired["job_id"]]
    tags = {j.id: j.tag for j in _jobs(state)}
    assert deletes == [(tags[expired["job_id"]], PROFILE, REGION)] * 2
    assert state.cloud_launch_store.get(fresh["job_id"]).removed_at == 0
    assert state.cloud_launch_store.get(owner.id).removed_at == 0
    assert [(r["caller"], r["operation"], r["outcome"]) for r in rows] == [
        (f"app:{APP}", "hosts.expire", "allowed"),
        (f"app:{APP}", "hosts.confirm", "allowed"),
    ]
    assert {r["source"] for r in rows} == {hosts.SWEEP_SOURCE}
    assert _run(hosts.expire_hosts(state, now=later)) == []


def test_the_sweep_loop_survives_a_failed_pass(monkeypatch) -> None:
    calls: list[str] = []
    waits: list[float] = []

    async def _pass(_state: Any) -> list[str]:
        calls.append("pass")
        if len(calls) == 1:
            raise RuntimeError("boom")
        return []

    async def _sleep(secs: float) -> None:
        waits.append(secs)
        if len(waits) > 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(sweep, "sweep_once", _pass)
    with pytest.raises(asyncio.CancelledError):
        _run(sweep.run(SimpleNamespace(), sleep=_sleep))
    assert calls == ["pass", "pass"]
    interval = sweep.SWEEP_INTERVAL_SECS
    assert waits == [sweep.FIRST_SWEEP_DELAY_SECS, interval, interval]


# ── nothing secret crosses ──────────────────────────────────────────────────


def test_no_sign_in_code_aws_text_or_credential_reaches_the_app_or_a_row(
    granted, rows, limits, state
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    job.status = lj.AWAITING_SIGNIN
    job.signin = lj.SigninPrompt(
        url=f"https://view.example/?user_code={DEVICE_CODE}", code=DEVICE_CODE
    )
    job.error = f"denied: aws_secret_access_key={SAMPLE_AWS_SECRET} token {github_classic()}"
    job.error_detail = (
        f"arn:aws:iam::123456789012:role/x {SAMPLE_AWS_SECRET}\n"
        "User: arn:aws:sts::123456789012:assumed-role/Admin/pat-signin is not authorized"
    )
    state.cloud_launch_store.save(job)
    answers = [_run(_sdk(state).status(job.id)), _run(_sdk(state).list())]
    text = json.dumps(answers) + json.dumps(rows)
    assert DEVICE_CODE not in text
    assert SAMPLE_AWS_SECRET not in text
    assert github_classic() not in text
    assert "123456789012" not in text and "pat-signin" not in text
    # The app still reads which call failed and why.
    assert "assumed-role/Admin/<session> is not authorized" in answers[0]["error_detail"]
    assert answers[0]["status"] == lj.AWAITING_SIGNIN


# ── the job record ──────────────────────────────────────────────────────────


def test_a_job_file_from_before_the_fields_loads_as_the_owners() -> None:
    job = lj.LaunchJob.from_dict({"id": "0123456789ab", "profile": "p", "region": "r"})
    assert (job.launched_by, job.label, job.expires_at, job.removed_at) == ("", "", 0.0, 0.0)
    assert hosts.is_live(job, "") is False
    for bad in ("soon", True, -5, None):
        assert lj.LaunchJob.from_dict({"id": "0123456789ab", "expires_at": bad}).expires_at == 0.0
    stamped = lj.LaunchJob(
        id="0123456789ab",
        profile="p",
        region="r",
        size_key="light",
        launched_by=APP,
        expires_at=5.0,
        label="l",
    )
    assert lj.LaunchJob.from_dict(stamped.to_dict()).launched_by == APP


# ── a lane with its own teardown, and removals the lane must confirm ──

#: A lane whose engine owns its teardown; ``profile`` is an AWS profile, as on every lane.
LANE = "devbox"


class _LaneEngine(_Engine):
    """An engine that owns its teardown."""

    def __init__(self, store: Any = None) -> None:
        super().__init__()
        self.teardown_ok = True
        self.forget_jobs = False
        self.store = store
        self.teardowns: list[str] = []

    def teardown(self, *, tag: str, profile: str, region: str) -> bool:
        self.teardowns.append(tag)
        if self.teardown_ok and self.forget_jobs:
            for job in self.store.list():
                if job.tag == tag:
                    self.store.delete(job.id)
        return self.teardown_ok


@pytest.fixture()
def lane(state, limits, monkeypatch) -> _LaneEngine:
    """The gateway offers :data:`LANE`, driven by a :class:`_LaneEngine`."""
    row = SimpleNamespace(
        id=LANE,
        kind=LANE,
        label="Dev box",
        posix_only=False,
        confirm_before_launch="",
        step_labels=(),
    )
    monkeypatch.setattr(
        "kiro_crew.platform.provisioner_listing.offered_provisioners", lambda: [row]
    )
    engine = _LaneEngine(state.cloud_launch_store)
    state.cloud_launch_engine = engine
    limits["cfg"] = AppHostsConfig(sizes=["lane-size"])
    return engine


def _lane_launch(state: Any, **kw: Any) -> Any:
    return _launch(state, provider_id=LANE, size_key="lane-size", **kw)


def test_a_failed_teardown_leaves_the_host_live_and_counts_a_failure(
    granted, rows, lane, state, deletes, caplog, clock
) -> None:
    host = _run(_lane_launch(state))
    lane.teardown_ok = False
    rows.clear()
    with caplog.at_level("WARNING", logger="kiro_crew.apps.hosts_sdk"):
        with pytest.raises(hosts.AppHostFailed) as caught:
            _run(_sdk(state).remove(host["job_id"]))
    assert caught.value.code == hosts.HOST_FAILED
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.removed_at == 0 and job.removal_failures == 1
    assert job.removal_retry_at == clock["now"] + hosts.REMOVAL_BACKOFF_SECS
    assert hosts.is_live(job, APP)
    [row] = rows
    assert (row["operation"], row["outcome"], row["error"]) == (
        "hosts.remove",
        "failure",
        hosts.TEARDOWN_UNCONFIRMED,
    )
    assert "failed (1 in a row)" in caplog.text
    view = _run(_sdk(state).status(host["job_id"]))
    assert view["live"] is True and view["removing"] is True and view["removal_failures"] == 1


def test_the_sweep_retries_a_failed_removal_after_its_backoff(
    granted, rows, lane, state, deletes, caplog
) -> None:
    host = _run(_lane_launch(state, ttl_hours=1))  # flake-ok: a host lifetime, not a wait
    lane.teardown_ok = False
    later = time.time() + 2 * 3600
    with caplog.at_level("WARNING", logger="kiro_crew.apps.hosts_sdk"):
        assert _run(hosts.expire_hosts(state, now=later)) == []
    assert len(lane.teardowns) == 1
    retry_at = state.cloud_launch_store.get(host["job_id"]).removal_retry_at
    # Inside the backoff nothing is tried; past it, a second failure doubles the wait.
    assert _run(hosts.expire_hosts(state, now=retry_at - 1)) == []
    assert len(lane.teardowns) == 1
    with caplog.at_level("WARNING", logger="kiro_crew.apps.hosts_sdk"):
        assert _run(hosts.expire_hosts(state, now=max(later, retry_at + 1))) == []
    job = state.cloud_launch_store.get(host["job_id"])
    assert len(lane.teardowns) == 2 and job.removal_failures == 2
    assert caplog.text.count("the sweep tries again") == 2
    lane.teardown_ok = True
    assert _run(hosts.expire_hosts(state, now=job.removal_retry_at + 1)) == [host["job_id"]]
    assert state.cloud_launch_store.get(host["job_id"]).removed_at > 0
    failures = [r for r in rows if r["operation"] == "hosts.expire" and r["outcome"] == "failure"]
    assert [r["error"] for r in failures] == [hosts.TEARDOWN_UNCONFIRMED] * 2


def test_the_backoff_is_bounded() -> None:
    assert hosts.removal_backoff_secs(1) == hosts.REMOVAL_BACKOFF_SECS
    assert hosts.removal_backoff_secs(2) == 2 * hosts.REMOVAL_BACKOFF_SECS
    assert hosts.removal_backoff_secs(10_000) == hosts.REMOVAL_BACKOFF_MAX_SECS


def test_a_removal_whose_lane_deleted_the_record_is_a_removal(
    granted, rows, lane, state, deletes
) -> None:
    host = _run(_lane_launch(state))
    lane.forget_jobs = True
    removed = _run(_sdk(state).remove(host["job_id"]))
    assert removed["job_id"] == host["job_id"] and removed["profile"] == host["profile"]
    assert removed["removed_at"] > 0 and removed["live"] is False
    assert state.cloud_launch_store.get(host["job_id"]) is None
    assert rows[-1]["outcome"] == "allowed"
    swept_launch = _lane_launch(state, ttl_hours=1)  # flake-ok: a lifetime
    swept = _run(swept_launch)
    assert _run(hosts.expire_hosts(state, now=time.time() + 7200)) == [swept["job_id"]]


def test_an_ec2_delete_still_unconfirmed_after_the_grace_counts_as_a_failure(
    granted, rows, limits, state, monkeypatch, deletes
) -> None:
    monkeypatch.setattr(hc.ec2, "destroy", lambda *a, **k: {"destroyed": True, "waited": False})
    host = _run(_launch(state))
    assert _run(_sdk(state).remove(host["job_id"]))["removing"] is True
    job = state.cloud_launch_store.get(host["job_id"])
    checks = next(
        n
        for n in range(1, 50)
        if hosts.accepted_for_at_least(n) >= hosts.REMOVAL_CONFIRM_GRACE_SECS
    )
    job.removal_checks, job.removal_retry_at = checks, time.time() - 1
    state.cloud_launch_store.save(job)
    rows.clear()
    _run(_sdk(state).status(host["job_id"]))
    assert state.cloud_launch_store.get(host["job_id"]).removal_failures == 1
    assert [(r["operation"], r["outcome"]) for r in rows][0] == ("hosts.confirm", "failure")


def test_the_grace_counts_from_the_accepted_delete_not_the_first_ask(
    granted, rows, limits, state, monkeypatch, deletes
) -> None:
    # A delete refused for longer than the grace (a denied DeleteStack), then let through:
    # the accepted delete is waited on, not failed at once.
    monkeypatch.setattr(hc.ec2, "destroy", lambda *a, **k: {"destroyed": True, "waited": False})
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    job.removal_requested_at = time.time() - 10 * hosts.REMOVAL_CONFIRM_GRACE_SECS
    job.removal_failures, job.removal_checks = 3, 0
    state.cloud_launch_store.save(job)
    removed = _run(_sdk(state).remove(host["job_id"]))
    assert removed["removing"] is True
    after = state.cloud_launch_store.get(host["job_id"])
    assert after.removal_failures == 3 and after.removal_checks == 1


def test_accepted_for_at_least_adds_the_waits_between_checks() -> None:
    assert hosts.accepted_for_at_least(0) == 0
    assert hosts.accepted_for_at_least(3) == 30.0 + 30.0 + 60.0


# ── a failed launch stays readable; one read for a list view ──


class _FailingEngine(_Engine):
    """Fails the provision step before anything is made, as a refused boundary does."""

    def provision(self, *, tag: str, size_key: str, profile: str, region: str) -> str:
        exc = RuntimeError("the boundary policy differs; nothing was created")
        exc.created_nothing = True  # type: ignore[attr-defined]
        raise exc

    def teardown(self, *, tag: str, profile: str, region: str) -> bool:
        return True

    def resource_exists(self, *, tag: str, profile: str, region: str) -> bool:
        return False


def _fail_next(state: Any) -> None:
    state.cloud_launch_engine = _FailingEngine()


def test_a_failed_launch_stays_listed_until_removed_and_counts_for_nothing(
    granted, rows, limits, state, deletes
) -> None:
    limits["cfg"] = AppHostsConfig(max_live_per_app=1)
    _fail_next(state)
    first = _run(_launch(state))
    failed = _run(_sdk(state).status(first["job_id"]))
    assert failed["status"] == lj.FAILED and failed["live"] is False
    assert "boundary policy differs" in failed["error"]
    # A second launch on the same lane is admitted (the failure counts for nothing) and
    # leaves the first one's record in place.
    second = _run(_launch(state))
    listed = [h["job_id"] for h in _run(_sdk(state).list())]
    assert first["job_id"] in listed and second["job_id"] in listed
    assert _run(_sdk(state).limits())["live"] == 0
    removed = _run(_sdk(state).remove(first["job_id"]))
    assert removed["removed_at"] > 0 and deletes == []
    assert [h["job_id"] for h in _run(_sdk(state).list())] == [second["job_id"]]
    # A launch after that keeps the removed record: only the sweep retires it, a day on.
    third = _run(_launch(state))
    ids = {j.id for j in _jobs(state)}
    assert {first["job_id"], second["job_id"], third["job_id"]} <= ids


def test_the_owners_launch_does_not_clear_an_apps_failed_record(
    granted, rows, limits, state
) -> None:
    _fail_next(state)
    app_failed = _run(_launch(state))
    owner_failed = state.cloud_launch_store.create(profile=PROFILE, region=REGION, size_key="light")
    lj.run_launch(owner_failed, state.cloud_launch_store, state.cloud_launch_engine)
    state.cloud_launch_store.create(profile=PROFILE, region=REGION, size_key="light")
    ids = {j.id for j in _jobs(state)}
    assert app_failed["job_id"] in ids and owner_failed.id not in ids


def test_the_sweep_retires_a_failed_launch_only_after_its_retention(
    granted, rows, limits, state
) -> None:
    _fail_next(state)
    host = _run(_launch(state, ttl_hours=1))  # flake-ok: a host lifetime, not a wait
    ended = state.cloud_launch_store.get(host["job_id"]).updated_at
    # Past its lifetime but inside the retention: still listed.
    assert _run(hosts.expire_hosts(state, now=ended + 2 * 3600)) == []
    assert [h["job_id"] for h in _run(_sdk(state).list())] == [host["job_id"]]
    later = ended + hosts.FAILED_HOST_RETENTION_SECS + 1
    assert _run(hosts.expire_hosts(state, now=later)) == [host["job_id"]]
    assert _run(_sdk(state).list()) == []


def test_providers_say_profile_is_an_aws_profile_on_every_lane(
    granted, rows, limits, state, monkeypatch
):
    ec2_row = SimpleNamespace(id="aws_ec2", kind="aws_ec2", label="EC2", posix_only=True)
    other = SimpleNamespace(id="other", kind="other", label="", posix_only=False)
    monkeypatch.setattr(
        "kiro_crew.platform.provisioner_listing.offered_provisioners", lambda: [ec2_row, other]
    )
    aws_profile = {"kind": "aws_profile"}
    answer = _run(_sdk(state).providers())
    # The lane rows also carry the lane row keys (``hosts_sdk.lane_row``) and core's own
    # attach lane comes last; this test is about ``profile`` and ``api_key_sign_in``.
    assert answer[-1]["id"] == "ssh_attach"
    picked = ("id", "kind", "label", "profile", "api_key_sign_in")
    assert [{k: row[k] for k in picked} for row in answer[:-1]] == [
        {
            "id": "aws_ec2",
            "kind": "aws_ec2",
            "label": "EC2",
            "profile": aws_profile,
            "api_key_sign_in": False,
        },
        {
            "id": "other",
            "kind": "other",
            "label": "other",
            "profile": aws_profile,
            "api_key_sign_in": False,
        },
    ]


def test_overview_is_one_read_and_one_row(granted, rows, limits, state) -> None:
    host = _run(_launch(state))
    rows.clear()
    answer = _run(_sdk(state).overview())
    assert set(answer) == {"providers", "limits", "hosts"}
    # The merged shapes: the lane row with its profile and key flag, the pod limits and
    # the saved-key flags.
    assert set(answer["providers"][0]) == {
        "id",
        "kind",
        "label",
        "short_label",
        "pods",
        "bills",
        "sizes",
        "attach",
        "removal",
        "profile",
        "api_key_sign_in",
        "billing",
        "shapes",
    }
    assert set(answer["limits"]) == {
        "max_live_per_app",
        "lifetime_hours",
        "sizes",
        "live",
        "max_attached_per_app",
        "attached",
        "max_pods_per_host",
        "max_bundle_bytes",
        "max_pod_phase_secs",
        "has_saved_key",
        "has_saved_pod_key",
    }
    assert answer["providers"] == _run(_sdk(state).providers())
    assert answer["limits"] == _run(_sdk(state).limits())
    assert answer["hosts"] == _run(_sdk(state).list())
    assert [h["job_id"] for h in answer["hosts"]] == [host["job_id"]]
    first = rows[0]
    assert (first["operation"], first["outcome"]) == ("hosts.overview", "allowed")
    assert (
        first["resources"] == "providers=3 hosts=1"
    )  # the built-in lane, the Lightsail lane and core's own attach lane
    assert [r["operation"] for r in rows] == [
        "hosts.overview",
        "hosts.providers",
        "hosts.limits",
        "hosts.list",
    ]


def test_overview_is_refused_without_the_grant(granted, rows, limits, state) -> None:
    granted["refusal"] = hosts.NOT_APPROVED
    assert _refused(_sdk(state).overview()) == hosts.NOT_APPROVED
    assert [(r["operation"], r["outcome"]) for r in rows] == [("hosts.overview", "denied")]


# ── a removal is confirmed on its own short schedule ──


def _due_now(state: Any, job_id: str) -> None:
    job = state.cloud_launch_store.get(job_id)
    job.removal_retry_at = hosts.time.time() - 1
    state.cloud_launch_store.save(job)


def test_the_confirmation_schedule_is_30_60_120_then_the_sweep() -> None:
    delays = [hosts.confirm_check_delay(n) for n in range(5)]
    assert delays == [30.0, 30.0, 60.0, 300.0, 300.0]


def test_a_watching_caller_sees_the_removal_confirmed_when_its_check_is_due(
    granted, rows, limits, state, deletes, clock
) -> None:
    host = _run(_launch(state))
    asked = _run(_sdk(state).remove(host["job_id"]))
    assert asked["removing"] is True and asked["removal_requested_at"] > 0
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.removal_checks == 1
    assert job.removal_retry_at == clock["now"] + 30
    # Not due yet: a read checks nothing.
    assert _run(_sdk(state).status(host["job_id"]))["removing"] is True
    assert len(deletes) == 1
    _due_now(state, host["job_id"])
    rows.clear()
    view = _run(_sdk(state).status(host["job_id"]))
    assert view["removed_at"] > 0 and view["live"] is False and len(deletes) == 2
    assert [(r["operation"], r["outcome"]) for r in rows] == [
        ("hosts.confirm", "allowed"),
        ("hosts.status", "allowed"),
    ]


def test_removing_again_before_the_check_is_due_asks_the_lane_nothing(
    granted, rows, limits, state, monkeypatch
) -> None:
    calls: list[str] = []

    def _destroy(tag: str, *a: Any, **k: Any) -> dict:
        calls.append(tag)
        return {"destroyed": True, "waited": False}

    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", _destroy)
    monkeypatch.setattr(hc, "_start_teardown_watch", lambda *a, **k: None)
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))
    for _ in range(8):
        assert _run(_sdk(state).remove(host["job_id"]))["removing"] is True
    job = state.cloud_launch_store.get(host["job_id"])
    assert len(calls) == 1 and job.removal_checks == 1 and job.removal_failures == 0


@pytest.mark.parametrize("read", ["list", "overview"])
def test_a_check_that_finds_the_host_still_there_writes_no_row_and_waits_longer(
    granted, rows, limits, state, monkeypatch, clock, read: str
) -> None:
    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": INSTANCE})
    destroys: list[str] = []

    def _destroy(tag: str, *a: Any, **k: Any) -> dict:
        destroys.append(tag)
        return {"destroyed": True, "waited": False}

    monkeypatch.setattr(hc.ec2, "destroy", _destroy)
    monkeypatch.setattr(hc.ec2, "find_stack", lambda tag, *a, **k: {"StackName": f"kirocrew-{tag}"})
    monkeypatch.setattr(hc, "_start_teardown_watch", lambda *a, **k: None)
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))
    for checks, delay in ((2, 30.0), (3, 60.0), (4, 300.0)):
        _due_now(state, host["job_id"])
        rows.clear()
        _run(getattr(_sdk(state), read)())
        job = state.cloud_launch_store.get(host["job_id"])
        assert job.removal_checks == checks and job.removed_at == 0
        assert job.removal_retry_at == clock["now"] + delay
        assert [r["operation"] for r in rows] == [f"hosts.{read}"]
    # A check that finds the stack still there sends no second delete.
    assert len(destroys) == 1


def test_the_sweep_wakes_for_a_due_check(granted, rows, limits, state, deletes) -> None:
    assert _run(sweep.next_wait(state)) == sweep.SWEEP_INTERVAL_SECS
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))
    wait = _run(sweep.next_wait(state))
    assert sweep.MIN_SWEEP_GAP_SECS <= wait <= 31
    _due_now(state, host["job_id"])
    assert _run(sweep.next_wait(state)) == sweep.MIN_SWEEP_GAP_SECS
    assert _run(hosts.expire_hosts(state)) == [host["job_id"]]


def test_a_host_being_removed_still_counts_and_the_refusal_says_so(
    granted, rows, limits, state, deletes
) -> None:
    limits["cfg"] = AppHostsConfig(max_live_per_app=1)
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(_launch(state))
    assert caught.value.code == hosts.HOST_LIMIT_REACHED
    assert "1 of them is being removed" in caught.value.detail
    assert "still count until the cloud confirms" in caught.value.detail


class _StepFailingEngine(_Engine):
    def __init__(self, step: str) -> None:
        super().__init__()
        self.step = step

    def preflight(self, profile: str, region: str) -> None:
        if self.step == "preflight":
            raise RuntimeError("preflight said no")

    def provision(self, *, tag: str, size_key: str, profile: str, region: str) -> str:
        if self.step == "provision":
            raise RuntimeError("provision said no")
        return INSTANCE

    def begin_signin(self, *, instance_id: str, profile: str, region: str) -> _Handle:
        if self.step == "signin":
            raise RuntimeError("signin said no")
        return _Handle()

    def register(self, *, instance_id: str, tag: str, profile: str, region: str) -> None:
        if self.step == "connect":
            raise RuntimeError("connect said no")

    def teardown(self, *, tag: str, profile: str, region: str) -> bool:
        return True

    def resource_exists(self, *, tag: str, profile: str, region: str) -> bool:
        return False


@pytest.mark.parametrize("step", ["preflight", "provision", "signin", "connect"])
def test_a_launch_that_fails_at_any_step_stays_listed_with_its_reason(
    granted, rows, limits, state, step: str
) -> None:
    state.cloud_launch_engine = _StepFailingEngine(step)
    host = _run(_launch(state, skip_signin=False))
    [listed] = _run(_sdk(state).list())
    assert listed["job_id"] == host["job_id"] and listed["status"] == lj.FAILED
    assert f"{step} said no" in listed["error"]
    failed_steps = [s["key"] for s in listed["steps"] if s["state"] == lj.STEP_FAILED]
    assert failed_steps == [step]
    assert _run(_sdk(state).status(host["job_id"]))["status"] == lj.FAILED


# ── a removal or a limit the app does not see change under it ──


def test_a_removal_asked_of_a_running_launch_outlives_the_workers_own_saves(state) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    stale = state.cloud_launch_store.get(job.id)
    asked = state.cloud_launch_store.keep_removal_request(job.id, 1000.0)
    assert asked is not None and asked.removal_requested_at == 1000.0
    # The launch worker's own copy, read before the ask, saved after a cancel whose
    # rollback did not confirm.
    stale.status, stale.instance_id = lj.CANCELLED, INSTANCE
    stale.step(lj.STEP_PROVISION).state = lj.STEP_FAILED
    stale.expires_at = time.time() + 3600
    state.cloud_launch_store.save(stale)
    swept = state.cloud_launch_store.get(job.id)
    assert swept.removal_requested_at == 1000.0 and hosts.is_live(swept, APP)
    assert hosts._sweep_due(swept, time.time()) is True
    # A later ask keeps the first one's time.
    assert (
        state.cloud_launch_store.keep_removal_request(job.id, 2000.0).removal_requested_at == 1000.0
    )


def test_an_owner_cancel_alone_leaves_a_live_host_to_its_lifetime(state) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    job.status, job.instance_id = lj.CANCELLED, INSTANCE
    job.step(lj.STEP_PROVISION).state = lj.STEP_FAILED
    job.expires_at = time.time() + 3600
    state.cloud_launch_store.save(job)
    assert hosts.is_live(job, APP) and hosts._sweep_due(job, time.time()) is False
    assert hosts._sweep_due(job, job.expires_at) is True


def test_a_cancelled_launch_whose_rollback_confirmed_is_gone(state) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    job.status, job.instance_id = lj.CANCELLED, INSTANCE
    job.tag, job.stack_id = "kc-gone00", stack_id_for("kc-gone00")
    job.step(lj.STEP_PROVISION).state = lj.STEP_DONE

    class _Gone:
        def teardown(self, **_kw: Any) -> bool:
            return True

    lj._rollback_cancelled_stack(job, state.cloud_launch_store, _Gone())
    assert job.rolled_back is True and hosts.is_gone(job)
    assert not hosts.counts_against_limit(job, APP)


def test_admission_checks_the_size_and_lifetime_it_reads_under_the_lock(
    granted, rows, monkeypatch, state
) -> None:
    reads = {"n": 0}
    later = AppHostsConfig(sizes=["light-x86"], lifetime_hours=1)

    def _limits() -> AppHostsConfig:
        reads["n"] += 1
        return AppHostsConfig() if reads["n"] == 1 else later

    monkeypatch.setattr(hosts, "_limits", _limits)
    assert _refused(_launch(state)) == hosts.SIZE_NOT_ALLOWED
    reads["n"] = 0
    later = AppHostsConfig(lifetime_hours=1)
    longer = _launch(state, ttl_hours=2)  # flake-ok: a host lifetime, not a wait
    assert _refused(longer) == hosts.LIFETIME_TOO_LONG
    assert _jobs(state) == []


def test_a_teardown_the_os_refuses_is_a_recorded_failure(
    granted, rows, limits, state, deletes, monkeypatch
) -> None:
    host = _run(_launch(state))

    def _spawn_refused(*_a: Any, **_k: Any) -> dict:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(hc.ec2, "destroy", _spawn_refused)
    with pytest.raises(hosts.AppHostFailed):
        _run(_sdk(state).remove(host["job_id"]))
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.removal_failures == 1 and job.removal_retry_at > time.time()


def test_a_launch_runs_the_apps_due_removal_check_before_it_counts(
    granted, rows, limits, state, deletes
) -> None:
    limits["cfg"] = AppHostsConfig(max_live_per_app=1)
    first = _run(_launch(state))
    assert _run(_sdk(state).remove(first["job_id"]))["removing"] is True
    _due_now(state, first["job_id"])
    second = _run(_launch(state, label="second"))
    assert second["job_id"] != first["job_id"]
    assert state.cloud_launch_store.get(first["job_id"]).removed_at > 0


def test_both_gateway_entrypoints_start_the_lifetime_sweep():
    """The dashboard starts the sweep with the jobs of its start, the API-only server itself."""
    import ast
    import inspect

    from kiro_crew.dashboard.server_runtime import api_entrypoint, start_around_tabs

    starters = set()
    source = inspect.getsource(start_around_tabs) + "\n" + inspect.getsource(api_entrypoint)
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for call in ast.walk(fn):
            func = getattr(call, "func", None)
            if (
                isinstance(call, ast.Call)
                and isinstance(func, ast.Attribute)
                and func.attr == "start"
                and getattr(func.value, "id", None) == "cloud_app_hosts_sweep"
            ):
                starters.add(fn.name)
    assert starters == {"_start_beside_tabs", "start_api_server"}


def test_a_removal_that_finds_the_launch_finished_removes_the_host(
    granted, rows, limits, state, deletes, monkeypatch
) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    job.status = lj.RUNNING
    state.cloud_launch_store.save(job)

    async def _finished_first(_state: Any, j: Any) -> Any:
        # The worker saved DONE (with no removal_requested_at) before the cancel landed.
        done = state.cloud_launch_store.get(j.id)
        done.status, done.instance_id, done.removal_requested_at = lj.DONE, INSTANCE, 0.0
        done.tag, done.stack_id = "kc-finished", stack_id_for("kc-finished")
        for step in done.steps:
            step.state = lj.STEP_DONE
        state.cloud_launch_store.save(done)
        return done

    monkeypatch.setattr("kiro_crew.dashboard.cloud_launch_start.cancel_launch", _finished_first)
    removed = _run(_sdk(state).remove(job.id))
    assert [d[0] for d in deletes] == ["kc-finished"]
    assert removed["removing"] is True and removed["removal_requested_at"] > 0


def test_a_finished_launch_whose_sign_in_retry_was_cancelled_is_not_swept(state) -> None:
    job = state.cloud_launch_store.create(
        profile=PROFILE, region=REGION, size_key="light", launched_by=APP
    )
    job.status, job.instance_id, job.cancel_requested = lj.DONE, INSTANCE, True
    job.expires_at = time.time() + 3600
    state.cloud_launch_store.save(job)
    assert hosts._sweep_due(job, time.time()) is False


def test_another_unreadable_record_does_not_stop_a_removal(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    (state.cloud_launch_store.root / "0123456789ab.json").write_text("{not json")
    removed = _run(_sdk(state).remove(host["job_id"]))
    assert removed["removing"] is True and len(deletes) == 1


def test_the_owners_profile_name_stays_out_of_the_apps_error_text(
    granted, rows, limits, state
) -> None:
    host = _run(_launch(state, profile=""))
    job = state.cloud_launch_store.get(host["job_id"])
    job.status = lj.FAILED
    job.error = f"The AWS profile {PROFILE} was not found on this computer."
    job.error_detail = f"profile {PROFILE!r} missing; devices stay"
    state.cloud_launch_store.save(job)
    view = _run(_sdk(state).status(host["job_id"]))
    assert view["profile"] == ""
    assert view["error"] == "The AWS profile <profile> was not found on this computer."
    assert PROFILE not in view["error_detail"].replace("devices", "")


def test_a_removal_mark_never_writes_back_a_copy_older_than_the_workers_save(state) -> None:
    import threading

    store = state.cloud_launch_store
    job = store.create(profile=PROFILE, region=REGION, size_key="light", launched_by=APP)
    job.status = lj.RUNNING
    store.save(job)
    done = store.get(job.id)
    done.status, done.instance_id = lj.DONE, INSTANCE
    real_read = store._read
    worker: list[threading.Thread] = []

    def _read_then_worker_saves(path: Any) -> Any:
        read = real_read(path)
        if not worker:
            # The launch worker saves DONE right after this read.
            worker.append(threading.Thread(target=store.save, args=(done,)))
            worker[0].start()
            worker[0].join(0.5)  # flake-ok: lets an unguarded save land; the guarded one waits
        return read

    store._read = _read_then_worker_saves  # type: ignore[method-assign]
    try:
        _run(hosts._mark_requested(state, job))
    finally:
        store._read = real_read  # type: ignore[method-assign]
        worker[0].join()
    assert store.get(job.id).status == lj.DONE


def test_a_failed_removal_keeps_the_owners_profile_name_out_of_the_apps_error(
    granted, rows, limits, state, deletes, monkeypatch
) -> None:
    host = _run(_launch(state, profile=""))

    def _refused(*_a: Any, **_k: Any) -> dict:
        raise aws.AWSError(f"The config profile ({PROFILE}) could not be found")

    monkeypatch.setattr(hc.ec2, "destroy", _refused)
    with pytest.raises(hosts.AppHostFailed) as caught:
        _run(_sdk(state).remove(host["job_id"]))
    assert f"({PROFILE})" not in str(caught.value) and "<profile>" in str(caught.value)


def test_a_failed_launch_keeps_the_owners_default_profile_out_of_the_apps_error(
    granted, rows, limits, state, monkeypatch
) -> None:
    async def _broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(f"profile {PROFILE} has no credentials")

    monkeypatch.setattr(hosts.AppHostsSDK, "_start", _broken)
    with pytest.raises(hosts.AppHostFailed) as caught:
        _run(_launch(state, profile=""))
    assert str(caught.value).endswith("profile <profile> has no credentials")


def test_an_unreadable_config_layer_stops_a_new_launch_and_not_a_removal(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    limits["cfg"] = None
    assert _refused(_launch(state, label="second")) == hosts.LIMITS_UNREADABLE
    assert len(_jobs(state)) == 1
    view = _run(_sdk(state).limits())
    assert (view["max_live_per_app"], view["sizes"], view["live"]) == (0, [], 1)
    assert _run(_sdk(state).remove(host["job_id"]))["removing"] is True


def test_limits_unknown_inside_the_launch_lock_refuse_there(
    granted, rows, limits, state, monkeypatch
) -> None:
    reads = iter([AppHostsConfig(), None])
    monkeypatch.setattr(hosts, "_limits", lambda: next(reads))
    assert _refused(_launch(state)) == hosts.LIMITS_UNREADABLE
    assert _jobs(state) == []


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(
            lambda home: (home / "config.local.json").write_text(
                '{"app_hosts": {"max_live_per_app": 0', "utf-8"
            ),
            id="overlay-not-json",
        ),
        pytest.param(
            lambda home: (home / "config.local.json").symlink_to(home / "gone.json"),
            id="overlay-link-to-nothing",
            marks=pytest.mark.skipif(
                sys.platform.startswith("win"), reason="a symlink needs a privilege on Windows"
            ),
        ),
    ],
)
def test_a_config_layer_this_read_lost_leaves_the_limits_unknown(tmp_path, write) -> None:
    write(tmp_path / "home")
    assert hosts._limits() is None


def test_a_whole_config_leaves_the_limits_known(tmp_path) -> None:
    (tmp_path / "home" / "config.json").write_text(
        json.dumps({"app_hosts": {"max_live_per_app": 1}}), "utf-8"
    )
    cfg = hosts._limits()
    assert cfg is not None and cfg.max_live_per_app == 1


@pytest.mark.parametrize(
    ("section", "expected"),
    [
        pytest.param("lots", (0, 4, list(DEFAULT_SIZES)), id="section-not-an-object"),
        pytest.param(None, (0, 4, list(DEFAULT_SIZES)), id="section-null"),
        pytest.param({"max_live_per_app": "0"}, (0, 4, list(DEFAULT_SIZES)), id="quoted-zero"),
        pytest.param({"max_live_per_app": "lots"}, (0, 4, list(DEFAULT_SIZES)), id="bad-count"),
        pytest.param({"max_live_per_app": 0.5}, (0, 4, list(DEFAULT_SIZES)), id="part-count"),
        pytest.param({"lifetime_hours": "long"}, (2, 1, list(DEFAULT_SIZES)), id="bad-lifetime"),
        pytest.param({"sizes": "power"}, (2, 4, []), id="sizes-not-a-list"),
        pytest.param({"max_live_per_app": "3"}, (3, 4, list(DEFAULT_SIZES)), id="quoted-three"),
    ],
)
def test_a_malformed_limit_loads_as_its_tightest_value(tmp_path, section, expected) -> None:
    (tmp_path / "home" / "config.local.json").write_text(
        json.dumps({"app_hosts": section}), "utf-8"
    )
    cfg = hosts._limits()
    assert cfg is not None
    assert (cfg.max_live_per_app, cfg.lifetime_hours, cfg.sizes) == expected


def test_an_unreadable_launch_record_is_refused_without_naming_it(
    granted, rows, limits, state
) -> None:
    (state.cloud_launch_store.root).mkdir(parents=True, exist_ok=True)
    (state.cloud_launch_store.root / "0123456789ab.json").write_text("{not json")
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(_launch(state))
    assert caught.value.code == hosts.LAUNCH_RECORD_UNREADABLE
    assert "0123456789ab" not in str(caught.value) and _jobs(state) == []


def test_a_forgotten_record_is_not_deleted_by_a_pass_that_read_it_before(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    state.cloud_launch_store.delete(job.id)
    out = _run(hosts.remove_host(state, job, hosts._Row("hosts.expire")))
    assert deletes == [] and out.removed_at == 0


def test_any_teardown_error_is_kept_and_backs_off(
    granted, rows, limits, state, monkeypatch
) -> None:
    def _boom(*a: Any, **k: Any) -> dict:
        raise RuntimeError("the sandbox ceiling could not be sealed")

    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", _boom)
    host = _run(_launch(state))
    with pytest.raises(hosts.AppHostFailed):
        _run(_sdk(state).remove(host["job_id"]))
    job = state.cloud_launch_store.get(host["job_id"])
    assert job.removal_failures == 1 and job.removal_retry_at > 0 and job.removal_error


def test_an_accepted_removal_wakes_the_sleeping_sweep(
    granted, rows, limits, state, deletes
) -> None:
    state.app_hosts_sweep_wake = asyncio.Event()
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))
    assert state.app_hosts_sweep_wake.is_set()


def test_a_sweep_asleep_for_its_interval_wakes_when_set_and_only_then() -> None:
    async def _go() -> tuple[bool, bool]:
        wake = asyncio.Event()
        resting = asyncio.ensure_future(sweep._rest(wake, sweep.SWEEP_INTERVAL_SECS))
        await asyncio.sleep(0)
        still_asleep = not resting.done()
        wake.set()
        await asyncio.wait_for(resting, FALLBACK_TIMEOUT_SECS)
        return still_asleep, resting.done()

    assert _run(_go()) == (True, True)


def test_a_forget_and_a_removal_ask_never_write_the_record_back(state) -> None:
    store = state.cloud_launch_store
    job = store.create(profile=PROFILE, region=REGION, size_key="light", launched_by=APP)
    assert store.delete(job.id) is True
    assert store.keep_removal_request(job.id, 1000.0) is None
    assert store.get(job.id) is None and job.id not in store._removals


def test_a_default_profile_ec2_refuses_is_refused_before_a_launch(
    granted, rows, limits, state
) -> None:
    bad = "owner@default"
    profiles.save_registry({"profiles": [profiles.make_entry(bad, REGION)], "default": bad})
    assert _refused(_launch(state, profile="")) == hosts.UNKNOWN_PROFILE
    assert _jobs(state) == []


def test_the_owners_delete_from_remote_crew_frees_the_apps_slot(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    store = state.cloud_launch_store
    # A delete aimed at another region asks nothing of the app's host.
    hosts.note_owner_removal(store, _jobs(state), job.tag, job.profile, "eu-west-1")
    assert store.get(job.id).removal_requested_at == 0
    hosts.note_owner_removal(store, _jobs(state), job.tag, job.profile, job.region)
    assert store.get(job.id).removal_requested_at > 0
    _run(hosts.expire_hosts(state))
    _due_now(state, job.id)
    assert _run(hosts.expire_hosts(state)) == [job.id]


def test_a_removal_ask_whose_write_failed_is_not_written_later(state, monkeypatch) -> None:
    store = state.cloud_launch_store
    job = store.create(profile=PROFILE, region=REGION, size_key="light", launched_by=APP)
    real_save = store.save

    def _full(_job: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", _full)
    with pytest.raises(OSError):
        store.keep_removal_request(job.id, 1000.0)
    monkeypatch.setattr(store, "save", real_save)
    store.save(store.get(job.id))
    assert store.get(job.id).removal_requested_at == 0


def test_a_remove_whose_due_check_fails_makes_no_second_attempt(
    granted, rows, limits, state, monkeypatch
) -> None:
    calls: list[str] = []

    def _destroy(tag: str, *a: Any, **k: Any) -> dict:
        calls.append(tag)
        if len(calls) == 1:
            return {"destroyed": True, "waited": False}
        raise aws.AWSError("aws: [ERROR]: An error occurred (AccessDenied) when deleting")

    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", _destroy)
    # The stack is gone when the check runs, so the check runs the destroy's cleanup.
    monkeypatch.setattr(hc.ec2, "find_stack", lambda *a, **k: None)
    monkeypatch.setattr(hc, "_start_teardown_watch", lambda *a, **k: None)
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))
    _due_now(state, host["job_id"])
    with pytest.raises(hosts.AppHostFailed):
        _run(_sdk(state).remove(host["job_id"]))
    job = state.cloud_launch_store.get(host["job_id"])
    assert len(calls) == 2 and job.removal_failures == 1


def test_a_removed_hosts_record_goes_a_day_after_it_was_confirmed(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    _run(_sdk(state).remove(host["job_id"]))
    _due_now(state, host["job_id"])
    removed_at = _run(_sdk(state).status(host["job_id"]))["removed_at"]
    assert removed_at > 0
    _run(hosts.expire_hosts(state, now=removed_at + 60))
    assert state.cloud_launch_store.get(host["job_id"]) is not None
    _run(hosts.expire_hosts(state, now=removed_at + hosts.FAILED_HOST_RETENTION_SECS))
    assert state.cloud_launch_store.get(host["job_id"]) is None


def test_a_malformed_section_keeps_a_key_it_does_not_define() -> None:
    from kiro_crew.config.sections_app_hosts import fail_closed_app_hosts

    data = {"app_hosts": {"max_live_per_ap": 0, "lifetime_hours": "long"}}
    fail_closed_app_hosts(data)
    assert data["app_hosts"]["max_live_per_ap"] == 0
    assert data["app_hosts"]["lifetime_hours"] == 1


@pytest.mark.parametrize("section", [{"max_attached_per_app": "zero"}, "x"])
def test_a_malformed_attach_limit_reads_as_no_attachments(section) -> None:
    from kiro_crew.config.sections_app_hosts import fail_closed_app_hosts

    data = {"app_hosts": section}
    fail_closed_app_hosts(data)
    assert data["app_hosts"]["max_attached_per_app"] == 0


def test_one_record_that_cannot_be_retired_does_not_stop_the_sweep(
    granted, rows, limits, state, deletes, monkeypatch
) -> None:
    old = _run(_launch(state, label="old"))
    _run(_sdk(state).remove(old["job_id"]))
    _due_now(state, old["job_id"])
    removed_at = _run(_sdk(state).status(old["job_id"]))["removed_at"]
    expiring = _run(_launch(state, ttl_hours=1))  # flake-ok: a host lifetime, not a wait
    real_delete = state.cloud_launch_store.delete

    def _locked(job_id: str) -> bool:
        if job_id == old["job_id"]:
            raise OSError("the file is held open")
        return real_delete(job_id)

    monkeypatch.setattr(state.cloud_launch_store, "delete", _locked)
    later = max(removed_at + hosts.FAILED_HOST_RETENTION_SECS, time.time() + 7200)
    _run(hosts.expire_hosts(state, now=later))
    assert state.cloud_launch_store.get(expiring["job_id"]).removal_requested_at > 0
    assert state.cloud_launch_store.get(old["job_id"]) is not None


def test_a_removal_ask_on_a_record_that_cannot_be_read_raises(state) -> None:
    store = state.cloud_launch_store
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / "0123456789ab.json").write_text("{not json")
    with pytest.raises(OSError):
        store.keep_removal_request("0123456789ab", 1000.0)
    assert "0123456789ab" not in store._removals


def test_a_registry_region_ec2_refuses_is_refused_before_a_launch(
    granted, rows, limits, state
) -> None:
    profiles.save_registry(
        # A multi-segment Region the registry admits and the EC2 lane refuses.
        {"profiles": [profiles.make_entry(PROFILE, "ap-south-east-1")], "default": PROFILE}
    )
    assert _refused(_launch(state, profile="")) == hosts.UNKNOWN_PROFILE
    assert _jobs(state) == []


def test_a_lifetime_too_large_for_a_float_is_refused_as_too_long(
    granted, rows, limits, state
) -> None:
    huge = _launch(state, ttl_hours=10**309)  # flake-ok: a host lifetime, not a wait
    assert _refused(huge) == hosts.LIFETIME_TOO_LONG
    assert _jobs(state) == []


def test_two_callers_removing_one_host_ask_the_lane_once(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])

    async def _both() -> None:
        await asyncio.gather(
            hosts.remove_host(state, job, hosts._Row("hosts.remove")),
            hosts.remove_host(state, job, hosts._Row("hosts.expire")),
        )

    _run(_both())
    after = state.cloud_launch_store.get(host["job_id"])
    assert len(deletes) == 1 and after.removal_checks == 1


def test_a_change_to_a_record_that_cannot_be_read_raises(state) -> None:
    store = state.cloud_launch_store
    store.root.mkdir(parents=True, exist_ok=True)
    (store.root / "0123456789ab.json").write_text("{not json")
    with pytest.raises(OSError):
        store.update("0123456789ab", lambda j: None)
    assert store.update("ba9876543210", lambda j: None) is None


def test_the_second_of_two_callers_gets_the_record_the_first_wrote(
    granted, rows, limits, state, deletes
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])

    async def _both() -> list[Any]:
        return list(
            await asyncio.gather(
                hosts.remove_host(state, job, hosts._Row("hosts.remove")),
                hosts.remove_host(state, job, hosts._Row("hosts.expire")),
            )
        )

    first, second = _run(_both())
    assert first.removal_requested_at > 0 and second.removal_requested_at > 0


def test_the_checked_region_is_the_one_launched_in(granted, rows, limits, state) -> None:
    from kiro_crew.cloud import ec2

    checked = ec2.validate_region("us-east-1\u200b")
    host = _run(_launch(state, region="us-east-1\u200b"))
    assert host["region"] == checked == "us-east-1"


def test_a_caller_waiting_on_a_teardown_that_failed_fails_too(
    granted, rows, limits, state, monkeypatch
) -> None:
    def _refused(*_a: Any, **_k: Any) -> dict:
        raise aws.AWSError("aws: [ERROR]: An error occurred (AccessDenied) when deleting")

    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", _refused)
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])

    async def _both() -> list[Any]:
        return list(
            await asyncio.gather(
                hosts.remove_host(state, job, hosts._Row("hosts.expire")),
                hosts.remove_host(state, job, hosts._Row("hosts.remove")),
                return_exceptions=True,
            )
        )

    first, second = _run(_both())
    assert isinstance(first, hosts.AppHostFailed) and isinstance(second, hosts.AppHostFailed)
    assert state.cloud_launch_store.get(host["job_id"]).removal_failures == 1


def test_a_caller_waiting_on_a_teardown_whose_record_write_failed_fails_too(
    granted, rows, limits, state, deletes, monkeypatch
) -> None:
    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])

    def _full(*_a: Any, **_k: Any) -> Any:
        raise OSError("no space left on device")

    monkeypatch.setattr(state.cloud_launch_store, "keep_removal_request", _full)

    async def _both() -> list[Any]:
        return list(
            await asyncio.gather(
                hosts.remove_host(state, job, hosts._Row("hosts.expire")),
                hosts.remove_host(state, job, hosts._Row("hosts.remove")),
                return_exceptions=True,
            )
        )

    first, second = _run(_both())
    # Neither caller is told of a removal: each fails, whether it waited or ran its own.
    assert isinstance(first, (OSError, hosts.AppHostFailed))
    assert isinstance(second, (OSError, hosts.AppHostFailed))
    assert deletes == []


def test_a_stale_read_of_a_host_whose_removal_just_failed_waits_for_the_backoff(
    granted, rows, limits, state, monkeypatch
) -> None:
    calls: list[str] = []

    def _refused(*_a: Any, **_k: Any) -> dict:
        calls.append("destroy")
        raise aws.AWSError("aws: [ERROR]: An error occurred (AccessDenied) when deleting")

    monkeypatch.setattr(hc.ec2, "describe", lambda *a, **k: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", _refused)
    host = _run(_launch(state))
    stale = state.cloud_launch_store.get(host["job_id"])
    with pytest.raises(hosts.AppHostFailed):
        _run(hosts.remove_host(state, stale, hosts._Row("hosts.remove")))
    # The stale caller asks the lane nothing and is told the failure.
    with pytest.raises(hosts.AppHostFailed):
        _run(hosts.remove_host(state, stale, hosts._Row("hosts.expire")))
    assert len(calls) == 1
    assert state.cloud_launch_store.get(host["job_id"]).removal_failures == 1


def test_a_launch_whose_worker_still_runs_is_left_to_its_rollback(
    granted, rows, limits, state, deletes, monkeypatch
) -> None:
    from kiro_crew.dashboard.cloud_launch_controls import _cancels

    host = _run(_launch(state))
    job = state.cloud_launch_store.get(host["job_id"])
    _cancels(state)[job.id] = threading.Event()
    try:
        out = _run(hosts.remove_host(state, job, hosts._Row("hosts.expire")))
    finally:
        _cancels(state).pop(job.id, None)
    assert deletes == [] and out.removed_at == 0
    # The ask is kept for a later pass, should that rollback not confirm.
    assert state.cloud_launch_store.get(job.id).removal_requested_at > 0
    assert hosts.host_view(out)["removing"] is True


def test_providers_offer_no_size_while_the_limits_cannot_be_read(
    granted, rows, limits, state
) -> None:
    limits["cfg"] = None
    answer = _run(_sdk(state).providers())
    assert answer and all(r["sizes"] == [] for r in answer)
    # overview() reads the lanes through the same helper, and still answers.
    view = _run(_sdk(state).overview())
    assert view["providers"] == answer and view["limits"]["sizes"] == []
