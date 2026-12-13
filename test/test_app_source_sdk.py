"""``ctx.source`` (seam level 97): a pull request, and its checks, read through core's cache.

What is pinned: the capability exists only for a manifest that declares
``permissions.pullRequests`` as the literal ``true``, a staged flag grant an install
approves and an update that adds it holds for the owner, and every call reads that
grant again before anything is read; the read is the dashboard's own
``cache.fetch_pull_request`` or ``fetch_pull_request_checks``, so a URL the parser
refuses (an issue URL, plain HTTP, userinfo, a host it does not know) is refused with no
provider asked; the answer passes the app credential pass whatever the owner's
redaction setting and comes back as a new structure; a failure carries its code and its
redacted, bounded message and none of the provider's remedy fields; every call writes
exactly one Security Event Log row under ``app:<name>`` with no URL, and an invalid URL
writes the outcome and error the route writes for it; and nothing of the seam is in the
backend SDK, the sandboxed backend's surface.
"""

from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_mcp_slim_entry import _child_env
from test_source_providers_refactor_handlers import _Request

import kiro_crew.platform as crew_platform
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import flag_grant, host_exec_grants, manager, point_grants
from kiro_crew.apps import pull_requests_grant as grant
from kiro_crew.apps import source_sdk
from kiro_crew.apps.app_redaction import redacted_for_app, redacted_value_for_app
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import ADOPTION_CARRIED_FAMILIES, widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.apps.source_sdk import AppSourceFailed, AppSourceRefused, AppSourceSDK
from kiro_crew.apps.update_consent import widened_permissions
from kiro_crew.dashboard.handlers import source_providers as source_routes
from kiro_crew.dashboard.source_providers import cache, chip_status, contract, plugins
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.security import redaction_switch
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "pr-app"
PR_URL = "https://github.com/octo-org/octo-repo/pull/42"
#: A change the registered test provider answers, through the real cache.
CR_URL = "https://review.acme.example/cr/123"
#: Keys a provider's sign-in travels under; none may reach the app.
_SIGN_IN_KEYS = {"token", "authorization", "header", "headers", "loginCommand", "secretName"}


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's data home is its own."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The grant holds unless a test sets ``refusal``; ``reads`` counts each reading."""
    state: dict[str, Any] = {"refusal": "", "reads": 0}

    def _refusal(_app: str) -> str:
        state["reads"] += 1
        return str(state["refusal"])

    monkeypatch.setattr(source_sdk, "grant_refusal", _refusal)
    return state


def _payload(text: str = "Widen the seam") -> dict[str, Any]:
    return {
        "provider": "github",
        "url": PR_URL,
        "number": 42,
        "title": text,
        "state": "open",
        "draft": False,
        "mergeable": "mergeable",
        "checks": [{"name": "build", "bucket": "passed"}],
        "comments": [{"author": "octocat", "body": "Looks good"}],
    }


class _FakeCache:
    """``cache.fetch_pull_request`` and ``fetch_pull_request_checks``, recording each call."""

    def __init__(self) -> None:
        self.payload = _payload()
        self.checks: list[dict[str, Any]] = [{"name": "build", "bucket": "passed"}]
        self.calls: list[tuple[Any, ...]] = []
        self.error: BaseException | None = None

    async def fetch_pull_request(self, url: str, *, refresh: bool = False) -> dict[str, Any]:
        self.calls.append(("read", url, refresh))
        if self.error is not None:
            raise self.error
        return self.payload

    async def fetch_pull_request_checks(self, url: str) -> list[dict[str, Any]]:
        self.calls.append(("checks", url))
        if self.error is not None:
            raise self.error
        return self.checks


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    stand_in = _FakeCache()
    monkeypatch.setattr(cache, "fetch_pull_request", stand_in.fetch_pull_request)
    monkeypatch.setattr(cache, "fetch_pull_request_checks", stand_in.fetch_pull_request_checks)
    return stand_in


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def _refused(coro: Any) -> str:
    with pytest.raises(AppSourceRefused) as caught:
        _run(coro)
    return caught.value.code


def _failed(coro: Any) -> AppSourceFailed:
    with pytest.raises(AppSourceFailed) as caught:
        _run(coro)
    return caught.value


def _seen(rows: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [(r["operation"], r["outcome"], r["error"]) for r in rows]


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for item in value.values() for k in _keys(item)}
    if isinstance(value, list):
        return {k for item in value for k in _keys(item)}
    return set()


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_the_literal_true_declares_it(tmp_path: Path) -> None:
    for loose in ("true", 1, [], None):
        assert Permissions.from_dict({"pullRequests": loose}).pullRequests is False
        assert build_app_context(APP, tmp_path, permissions={"pullRequests": loose}).source is None
    declared = Permissions.from_dict({"pullRequests": True})
    assert declared.pullRequests is True and declared.to_dict() == {"pullRequests": True}
    assert build_app_context(APP, tmp_path, permissions={}).source is None


def test_the_context_carries_the_seam_only_for_a_declaring_app(tmp_path: Path) -> None:
    declared = build_app_context(APP, tmp_path, permissions={"pullRequests": True})
    assert isinstance(declared.source, AppSourceSDK)
    assert declared.source.app_name == APP
    assert declared.source.Refused is AppSourceRefused
    assert declared.source.Failed is AppSourceFailed
    assert issubclass(AppSourceRefused, PermissionError)
    assert issubclass(AppSourceFailed, RuntimeError)


def test_the_grant_is_an_explicit_only_staged_family() -> None:
    family = grant.GRANT_FAMILY
    assert family == source_sdk.PERMISSION == "pullRequests"
    assert family in point_grants.point_grant_families()
    assert family in point_grants.explicit_only_grant_families()
    assert family in ADOPTION_CARRIED_FAMILIES
    assert grant.pull_requests_grant_entries({"pullRequests": True}) == {family: ["read"]}
    for loose in ({"pullRequests": "true"}, {"pullRequests": 1}, {}):
        assert grant.pull_requests_grant_entries(loose) == {family: []}
    assert grant.pull_requests_grant_row(APP, {"permissions": {}}) == {}


def test_the_reading_refuses_in_order_and_when_it_cannot_read(monkeypatch) -> None:
    state: dict[str, Any] = {"declares": True, "approved": True, "enabled": True}

    def _live(_name: str) -> AppManifest | None:
        return _manifest(pullRequests=True) if state["declares"] else _manifest()

    monkeypatch.setattr(manager, "get_app_manifest", _live)
    monkeypatch.setattr(
        manager,
        "staged_app_grants",
        lambda _n, _f, read: list(read()) if state["approved"] else [],
    )
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: state["enabled"])
    assert source_sdk.grant_refusal(APP) == ""
    state["enabled"] = False
    assert source_sdk.grant_refusal(APP) == flag_grant.NOT_ENABLED
    state["approved"] = False
    assert source_sdk.grant_refusal(APP) == flag_grant.NOT_APPROVED
    state["declares"] = False
    assert source_sdk.grant_refusal(APP) == flag_grant.NOT_DECLARED

    def _unreadable(_name: str) -> None:
        raise OSError("record unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _unreadable)
    assert source_sdk.grant_refusal(APP) == flag_grant.NOT_ENABLED


def test_the_trust_prompt_the_install_summary_and_an_update_show_it() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"pullRequests": True}})
    assert disclosed is not None and disclosed["permissions"]["pullRequests"] is True
    for value in ("true", False):
        disclosed = _disclosed_permissions_manifest({"permissions": {"pullRequests": value}})
        assert "pullRequests" not in ((disclosed or {}).get("permissions") or {})
    summary = format_permissions_summary(_manifest(pullRequests=True))
    assert "Pull requests:" in summary and "never changes one" in summary
    assert "Pull requests:" not in format_permissions_summary(_manifest())
    assert "pullRequests" in widened_permissions({}, {"pullRequests": True})
    assert "pullRequests" not in widened_permissions({"pullRequests": True}, {"pullRequests": True})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    adopted = _manifest(pullRequests=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(pullRequests=True)) is None
    assert widening_refusal(_manifest(), _baseline(pullRequests=True)) is None


def test_the_backend_sdk_names_nothing_of_it() -> None:
    """Gateway-only: the sandboxed backend has no context, and its SDK no pull request name."""
    published = {name.lower() for name in sdk.__all__} | {n.lower() for n in sdk._EXPORT_LEVELS}
    for word in ("pull_request", "pullrequest", "source_sdk", "appsource"):
        assert not any(word in name for name in published), sorted(published)
    for name in ("source", "AppSourceSDK", "AppSourceRefused", "AppSourceFailed"):
        assert not hasattr(sdk, name), name


def test_the_import_is_deferred_until_an_app_declares_it(tmp_path: Path) -> None:
    """A fresh interpreter: the context loads the seam only for a declaring app, and the
    seam loads the provider layer only when a call runs."""
    probe = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "seen = {}\n"
        "import kiro_crew.apps.source_sdk\n"
        "seen['seam'] = sorted(m for m in sys.modules if m.startswith('kiro_crew.dashboard'))\n"
        "del sys.modules['kiro_crew.apps.source_sdk']\n"
        "from kiro_crew.apps.context import build_app_context\n"
        "data = Path(sys.argv[1])\n"
        "build_app_context('pr-app', data, permissions={})\n"
        "seen['undeclared'] = 'kiro_crew.apps.source_sdk' in sys.modules\n"
        "build_app_context('pr-app', data, permissions={'pullRequests': True})\n"
        "seen['declared'] = 'kiro_crew.apps.source_sdk' in sys.modules\n"
        "print('SEEN ' + json.dumps(seen))\n"
    )
    (tmp_path / "home").mkdir(exist_ok=True)
    data = tmp_path / "data"
    data.mkdir()
    done = subprocess.run(
        [sys.executable, "-c", probe, str(data)],
        env=_child_env(tmp_path),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stdout.splitlines() if line.startswith("SEEN ")]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    seen = json.loads(marked[-1][len("SEEN ") :])
    assert seen == {"seam": [], "undeclared": False, "declared": True}


# ── an installed app ────────────────────────────────────────────────────────


def _app_source(tmp_path: Path, sub: str, *, version: str, declares: bool) -> Path:
    """An installable copy of the test app, declaring ``permissions.pullRequests`` or not."""
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    permissions: dict[str, Any] = {"storage": True}
    if declares:
        permissions["pullRequests"] = True
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "PR app",
        "description": "tracks its pull requests",
        "author": "tester",
        "permissions": permissions,
    }
    (src / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def installs(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Third-party installs allowed; the owner's enable stands unless a test drops it."""
    from kiro_crew.apps import execution

    state = {"enabled": True}
    monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: state["enabled"])
    return state


def test_an_install_approves_it_and_a_call_reads_through_the_cache(
    tmp_path, installs, rows, fake
) -> None:
    installed = manager.install_app(_app_source(tmp_path, "v1", version="1.0.0", declares=True))
    assert installed.ok, installed.error
    assert manager.enable_app(APP).ok
    row = manager.get_app(APP)
    assert row is not None and row["pullRequestsGrant"] == {"approved": True, "staged": False}
    permissions = manager.approved_manifest_permissions(row)
    assert permissions["pullRequests"] is True
    seam = build_app_context(APP, tmp_path, permissions=permissions).source
    assert seam is not None
    assert _run(seam.pull_request(PR_URL)) == fake.payload
    assert _run(seam.pull_request_checks(PR_URL)) == fake.checks
    assert fake.calls == [("read", PR_URL, False), ("checks", PR_URL)]
    assert _seen(rows) == [
        (source_sdk.OP_READ, "completed", ""),
        (source_sdk.OP_CHECKS, "completed", ""),
    ]


def test_an_update_that_adds_it_waits_for_the_owner(tmp_path, installs, rows, fake) -> None:
    installed = manager.install_app(_app_source(tmp_path, "v1", version="1.0.0", declares=False))
    assert installed.ok, installed.error
    assert manager.enable_app(APP).ok
    assert source_sdk.grant_refusal(APP) == flag_grant.NOT_DECLARED
    assert "pullRequestsGrant" not in (manager.get_app(APP) or {})
    updated = manager.update_app(_app_source(tmp_path, "v2", version="2.0.0", declares=True))
    assert updated.ok, updated.error
    row = manager.get_app(APP)
    assert row is not None and row["pullRequestsGrant"] == {"approved": False, "staged": True}
    # The context still carries the declared flag; each call is refused, nothing read.
    seam = AppSourceSDK(APP)
    assert _refused(seam.pull_request(PR_URL)) == source_sdk.NOT_APPROVED
    assert _refused(seam.pull_request_checks(PR_URL)) == source_sdk.NOT_APPROVED
    assert fake.calls == []
    assert _seen(rows) == [
        (source_sdk.OP_READ, "denied", source_sdk.NOT_APPROVED),
        (source_sdk.OP_CHECKS, "denied", source_sdk.NOT_APPROVED),
    ]
    consent = {grant.GRANT_FAMILY: [grant.GRANT_ENTRY]}
    approved = manager.enable_app(APP, grants_consent=consent)
    assert approved.ok, approved.error
    assert manager.get_app(APP)["pullRequestsGrant"] == {"approved": True, "staged": False}
    assert _run(seam.pull_request(PR_URL)) == fake.payload


def test_an_app_the_owner_has_not_enabled_reads_nothing(tmp_path, installs, rows, fake) -> None:
    installed = manager.install_app(_app_source(tmp_path, "v1", version="1.0.0", declares=True))
    assert installed.ok, installed.error
    assert manager.enable_app(APP).ok
    installs["enabled"] = False
    assert _refused(AppSourceSDK(APP).pull_request(PR_URL)) == source_sdk.NOT_ENABLED
    assert fake.calls == []
    assert _seen(rows) == [(source_sdk.OP_READ, "denied", source_sdk.NOT_ENABLED)]


def test_a_manifest_that_drops_it_is_refused_on_the_next_call(rows, fake, monkeypatch) -> None:
    """The live manifest is read on every call, not the one the context was built from."""
    monkeypatch.setattr(manager, "get_app_manifest", lambda _n: _manifest(pullRequests=True))
    monkeypatch.setattr(manager, "staged_app_grants", lambda _n, _f, read: list(read()))
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: True)
    seam = AppSourceSDK(APP)
    assert _run(seam.pull_request(PR_URL)) == fake.payload
    monkeypatch.setattr(manager, "get_app_manifest", lambda _n: _manifest())
    assert _refused(seam.pull_request(PR_URL)) == source_sdk.NOT_DECLARED
    assert len(fake.calls) == 1


def test_a_grant_that_cannot_be_read_is_refused(rows, fake, monkeypatch) -> None:
    def _unreadable(_name: str) -> None:
        raise OSError("record unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _unreadable)
    assert _refused(AppSourceSDK(APP).pull_request_checks(PR_URL)) == source_sdk.NOT_ENABLED
    assert fake.calls == []
    assert _seen(rows) == [(source_sdk.OP_CHECKS, "denied", source_sdk.NOT_ENABLED)]


# ── one read, the dashboard's ───────────────────────────────────────────────


def test_a_read_is_the_caches_own_call(granted, rows, fake) -> None:
    seam = AppSourceSDK(APP)
    assert _run(seam.pull_request(PR_URL)) == fake.payload
    assert _run(seam.pull_request(PR_URL, refresh=True)) == fake.payload
    assert _run(seam.pull_request_checks(PR_URL)) == fake.checks
    assert fake.calls == [("read", PR_URL, False), ("read", PR_URL, True), ("checks", PR_URL)]
    assert granted["reads"] == 3


@pytest.fixture()
def no_provider(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The provider layer below the real parser, recording any call that reaches it."""
    reached: list[str] = []

    def _reach(name: str) -> Any:
        async def _provider(*_a: Any, **_kw: Any) -> Any:
            reached.append(name)
            raise AssertionError(f"{name} was reached")

        return _provider

    for name in (
        "_fetch_pull_request_uncached",
        "_revalidate_pull_request",
        "_fetch_pull_request_checks_uncached",
    ):
        monkeypatch.setattr(cache, name, _reach(name))
    return reached


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/octo-org/octo-repo/issues/42",
        "http://github.com/octo-org/octo-repo/pull/42",
        "https://someone@github.com/octo-org/octo-repo/pull/42",
        "https://code.example.test/octo-org/octo-repo/pull/42",
        "",
    ],
    ids=["issue", "http", "userinfo", "unknown-host", "empty"],
)
def test_a_url_the_parser_refuses_is_refused_with_no_provider_asked(
    granted, rows, no_provider, url: str
) -> None:
    seam = AppSourceSDK(APP)
    assert _refused(seam.pull_request(url)) == source_sdk.INVALID_REQUEST
    assert _refused(seam.pull_request_checks(url)) == source_sdk.INVALID_REQUEST
    assert no_provider == []
    assert _seen(rows) == [
        (source_sdk.OP_READ, "failed", source_sdk.INVALID_REQUEST),
        (source_sdk.OP_CHECKS, "failed", source_sdk.INVALID_REQUEST),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/octo-org/octo-repo/issues/42",
        "http://github.com/octo-org/octo-repo/pull/42",
    ],
    ids=["issue", "http"],
)
def test_an_invalid_url_writes_the_outcome_and_error_the_route_writes(
    granted, no_provider, monkeypatch, url: str
) -> None:
    """One filter on operation, outcome and error finds the owner's row and the app's."""
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(source_routes, "_sel", lambda: sink)
    seam = AppSourceSDK(APP)
    assert _refused(seam.pull_request(url)) == source_sdk.INVALID_REQUEST
    assert _refused(seam.pull_request_checks(url)) == source_sdk.INVALID_REQUEST
    app_rows = list(sink.rows)
    sink.rows.clear()

    async def _owner_reads() -> list[int]:
        read = await source_routes.api_pull_request_source(_Request({"url": url}))
        checks = await source_routes.api_pull_request_checks(_Request({"url": url}))
        return [read.status, checks.status]

    assert _run(_owner_reads()) == [400, 400]
    assert no_provider == []
    assert [(r["caller"], r["source"]) for r in app_rows] == [(f"app:{APP}", "app_context")] * 2
    assert [(r["caller"], r["source"]) for r in sink.rows] == [("U_OWNER", "dashboard")] * 2
    assert (
        _seen(app_rows)
        == _seen(sink.rows)
        == [
            (source_sdk.OP_READ, "failed", source_sdk.INVALID_REQUEST),
            (source_sdk.OP_CHECKS, "failed", source_sdk.INVALID_REQUEST),
        ]
    )


@pytest.mark.parametrize(
    ("url", "refresh"),
    [(None, False), (42, False), (b"https://github.com/o/r/pull/1", False)]
    + [(PR_URL, value) for value in ("true", 1, None)],
)
def test_a_malformed_argument_is_refused_before_the_grant_is_read(
    granted, rows, fake, url: Any, refresh: Any
) -> None:
    assert _refused(AppSourceSDK(APP).pull_request(url, refresh=refresh)) == "invalid_request"
    assert granted["reads"] == 0 and fake.calls == []
    assert _seen(rows) == [(source_sdk.OP_READ, "failed", source_sdk.INVALID_REQUEST)]


@pytest.mark.parametrize("refusal", [source_sdk.NOT_DECLARED, source_sdk.NOT_APPROVED])
def test_every_grant_refusal_refuses_both_calls_with_nothing_read(
    granted, rows, fake, refusal: str
) -> None:
    granted["refusal"] = refusal
    assert _refused(AppSourceSDK(APP).pull_request(PR_URL)) == refusal
    assert _refused(AppSourceSDK(APP).pull_request_checks(PR_URL)) == refusal
    assert fake.calls == []
    assert _seen(rows) == [
        (source_sdk.OP_READ, "denied", refusal),
        (source_sdk.OP_CHECKS, "denied", refusal),
    ]


# ── failures ────────────────────────────────────────────────────────────────


def test_a_provider_failure_reaches_the_app_redacted_bounded_and_bare(granted, rows, fake) -> None:
    token = github_classic(seed=96)
    message = f"gh said: token={token} aws_secret_access_key={SAMPLE_AWS_SECRET} " + "x" * 900
    fake.error = contract.SourceProviderError(
        message,
        reason="auth",
        login_command="glab auth login --hostname gitlab.example.test",
        secret_name=contract.BITBUCKET_SERVER_TOKEN_NAME,
    )
    failed = _failed(AppSourceSDK(APP).pull_request(PR_URL))
    assert failed.code == source_sdk.PROVIDER_ERROR
    text = str(failed)
    assert text.startswith("provider_error: gh said: ")
    assert len(text) <= len("provider_error: ") + source_sdk.MAX_MESSAGE_CHARS
    assert text == "provider_error: " + redacted_for_app(message)[: source_sdk.MAX_MESSAGE_CHARS]
    assert token not in text and SAMPLE_AWS_SECRET not in text
    assert "glab auth login" not in text and contract.BITBUCKET_SERVER_TOKEN_NAME not in text
    for remedy in ("login_command", "secret_name", "reason"):
        assert not hasattr(failed, remedy), remedy
    # Raised once its handler ended: the provider's error is not carried along.
    assert failed.__context__ is None and failed.__cause__ is None
    assert _seen(rows) == [(source_sdk.OP_READ, "failed", source_sdk.PROVIDER_ERROR)]
    assert token not in repr(rows)


def test_the_fetch_ceiling_is_source_busy(granted, rows, fake) -> None:
    fake.error = contract.SourceCapacityError("the gateway is busy reading other changes")
    failed = _failed(AppSourceSDK(APP).pull_request_checks(PR_URL))
    assert failed.code == source_sdk.SOURCE_BUSY
    assert _seen(rows) == [(source_sdk.OP_CHECKS, "failed", "capacity_exhausted")]


def test_an_unforeseen_failure_names_only_its_type(granted, rows, fake) -> None:
    fake.error = KeyError(f"token={github_classic(seed=97)}")
    failed = _failed(AppSourceSDK(APP).pull_request(PR_URL))
    assert (failed.code, str(failed)) == (source_sdk.PROVIDER_ERROR, "provider_error: KeyError")
    assert failed.__context__ is None


def test_a_cancelled_read_writes_its_row_and_stays_cancelled(granted, rows, monkeypatch) -> None:
    async def _scenario() -> None:
        entered = asyncio.Event()

        async def _waits(_url: str, *, refresh: bool = False) -> dict[str, Any]:
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("never answered")

        monkeypatch.setattr(cache, "fetch_pull_request", _waits)
        task = asyncio.ensure_future(AppSourceSDK(APP).pull_request(PR_URL))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(_scenario())
    assert _seen(rows) == [(source_sdk.OP_READ, "failed", "request_cancelled")]


def test_a_host_that_cannot_redact_hands_back_nothing(granted, rows, fake, monkeypatch) -> None:
    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    failed = _failed(AppSourceSDK(APP).pull_request(PR_URL))
    assert (failed.code, str(failed)) == ("redaction_unavailable", "redaction_unavailable")
    assert "Widen the seam" not in str(failed) and failed.__context__ is None
    assert _seen(rows) == [(source_sdk.OP_READ, "failed", source_sdk.REDACTION_UNAVAILABLE)]
    # A failure whose message cannot be redacted is not handed over either.
    fake.error = contract.SourceProviderError("gh said: the sign-in expired")
    failed = _failed(AppSourceSDK(APP).pull_request_checks(PR_URL))
    assert (failed.code, str(failed)) == ("redaction_unavailable", "redaction_unavailable")


# ── what the app gets ───────────────────────────────────────────────────────


def test_the_answer_is_a_new_structure_the_app_may_change(granted, rows, fake) -> None:
    kept_payload, kept_checks = copy.deepcopy(fake.payload), copy.deepcopy(fake.checks)
    pr = _run(AppSourceSDK(APP).pull_request(PR_URL))
    checks = _run(AppSourceSDK(APP).pull_request_checks(PR_URL))
    assert pr is not fake.payload and checks is not fake.checks
    pr["title"] = "changed"
    pr["checks"].append({"name": "added"})
    pr["comments"][0]["body"] = "changed"
    checks[0]["bucket"] = "failed"
    assert fake.payload == kept_payload and fake.checks == kept_checks


def test_a_credential_in_the_answer_reaches_the_app_masked(granted, rows, fake) -> None:
    token = github_classic(seed=98)
    fake.payload = _payload(f"Rotate GITHUB_TOKEN={token}")
    fake.payload["comments"][0]["body"] = f"aws_secret_access_key={SAMPLE_AWS_SECRET}"
    fake.checks = [{"name": f"deploy token={token}", "bucket": "failed"}]
    pr = _run(AppSourceSDK(APP).pull_request(PR_URL))
    checks = _run(AppSourceSDK(APP).pull_request_checks(PR_URL))
    assert pr == redacted_value_for_app(fake.payload)
    assert checks == redacted_value_for_app(fake.checks)
    shown = json.dumps([pr, checks])
    assert token not in shown and SAMPLE_AWS_SECRET not in shown
    assert pr["number"] == 42 and pr["draft"] is False and set(pr) == set(fake.payload)


def test_every_call_writes_one_row_with_no_url(granted, rows, fake) -> None:
    seam = AppSourceSDK(APP)
    _run(seam.pull_request(PR_URL))
    granted["refusal"] = source_sdk.NOT_APPROVED
    _refused(seam.pull_request_checks(PR_URL))
    granted["refusal"] = ""
    fake.error = contract.SourceProviderError("gh said: not found")
    _failed(seam.pull_request(PR_URL))
    base = {"caller": f"app:{APP}", "source": "app_context"}
    assert rows == [
        {**base, "operation": source_sdk.OP_READ, "outcome": "completed", "error": ""},
        {**base, "operation": source_sdk.OP_CHECKS, "outcome": "denied", "error": "not_approved"},
        {**base, "operation": source_sdk.OP_READ, "outcome": "failed", "error": "provider_error"},
    ]
    written = repr(rows)
    for part in (PR_URL, "github.com", "octo-org", "octo-repo", "/pull/"):
        assert part not in written, part


# ── through the real cache, with a registered test provider ─────────────────


class _TestProvider:
    """A registered source provider; no network, no sign-in, no CLI."""

    id = "acme"

    def __init__(self, secret: str) -> None:
        self.secret = secret
        self.full_calls = 0
        self.checks_calls = 0

    def parse(self, raw_url: str) -> contract.SourceRef | None:
        prefix = "https://review.acme.example/cr/"
        if not raw_url.startswith(prefix) or not raw_url[len(prefix) :].isdigit():
            return None
        number = int(raw_url[len(prefix) :])
        return contract.SourceRef(
            "acme", f"{prefix}{number}", "review.acme.example", "", "acme", number, kind="change"
        )

    async def fetch_full(self, ref: contract.SourceRef, *, refresh: bool = False) -> Any:
        self.full_calls += 1
        return {
            "provider": "acme",
            "url": ref.url,
            "number": ref.number,
            "title": f"Rotate token={self.secret}",
            "description": "",
            "state": "open",
            "checks": [{"name": f"deploy token={self.secret}", "bucket": "passed"}],
            "commits": [],
            "comments": [{"author": "reviewer", "body": f"use token={self.secret}"}],
            "files": [],
        }

    async def fetch_checks(self, ref: contract.SourceRef) -> list[dict[str, Any]]:
        self.checks_calls += 1
        return [{"name": f"deploy token={self.secret}", "bucket": "passed"}]

    def setup_message(self) -> str:
        return "Set ACME_TOKEN to load Acme reviews."


@pytest.fixture()
def acme(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The test provider registered, and the shared caches empty for this test alone."""
    plugins.reset_source_providers_for_tests()
    for name in (
        "_CACHE",
        "_FULL_FETCH_INFLIGHT",
        "_FULL_FETCH_TASKS",
        "_FULL_FETCH_GENERATIONS",
        "_CHECKS_FETCH_INFLIGHT",
        "_DIRECT_FETCH_RESERVATIONS",
    ):
        monkeypatch.setattr(cache, name, {})
    monkeypatch.setattr(cache, "_DIRECT_FETCH_WAITERS", [])
    for name in ("_check_cache", "_check_flap", "_visibility_cache", "_visibility_force_gen"):
        monkeypatch.setattr(chip_status, name, {})
    provider = _TestProvider(github_classic(seed=99))
    plugins.register_source_provider(provider)
    yield provider
    plugins.reset_source_providers_for_tests()


def test_the_seam_reads_through_the_real_cache_once(granted, rows, acme) -> None:
    seam = AppSourceSDK(APP)

    async def _twice() -> tuple[Any, Any]:
        return await seam.pull_request(CR_URL), await seam.pull_request(CR_URL)

    first, second = _run(_twice())
    assert first == second and first["number"] == 123 and first["state"] == "open"
    assert acme.full_calls == 1
    checks = _run(seam.pull_request_checks(CR_URL))
    assert [c["bucket"] for c in checks] == ["passed"] and acme.checks_calls == 1
    assert not (_keys(first) | _keys(checks)) & _SIGN_IN_KEYS
    assert [r["outcome"] for r in rows] == ["completed"] * 3


def test_masking_holds_with_the_owners_redaction_off(granted, rows, acme) -> None:
    """An entry the owner's own view filled keeps what the owner chose to see; the app's
    copy of it is masked all the same."""
    seam = AppSourceSDK(APP)

    async def _in_the_owners_view() -> tuple[Any, Any, Any]:
        pr = await seam.pull_request(CR_URL)
        checks = await seam.pull_request_checks(CR_URL)
        return pr, checks, await cache.fetch_pull_request(CR_URL)

    with redaction_switch.owner_view():
        pr, checks, owners = _run(_in_the_owners_view())
    assert acme.secret in owners["title"]
    shown = json.dumps([pr, checks])
    assert acme.secret not in shown
    assert pr["title"].startswith("Rotate ") and pr["comments"][0]["author"] == "reviewer"
    assert acme.secret not in repr(rows)
