"""``ctx.hosts.pod*`` (seam level 109): a pod of an app's checkout on the app's own host.

What is pinned: every call is refused without the grant, for a host the app did not
launch and for a pod it did not start there, with nothing sent; the verb list is closed
and an unknown verb or a pod name with shell characters is refused before anything
runs; the host runs a fixed script whose only variable parts match fixed patterns; no
Run Command parameter carries a token, a bundle byte or any other secret; the bundle is
only the commits public ``main`` lacks and travels over the forward to a receiver that
keeps exactly the stream it was started for; reads are GET or HEAD only, refuse the
routes ``ctx.pods`` refuses and come back redacted; the owner's forward binds
``127.0.0.1``, opens only for the machine owner, and closes on ``pod_close``, on
``down`` and when the host is removed; and every call writes one Security Event Log row.

No AWS call is made: ``cloud.aws.run_aws`` is replaced by a fake host that answers the
Run Command verbs, and the forward is replaced where a test does not run it on loopback.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import gzip
import hashlib
import json
import os
import random
import re
import shlex
import socket
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from host_pod_git_helpers import git as _git
from host_pod_port_helpers import PortTaken, on_a_free_port

from kiro_crew.apps import host_pods_sdk as hp
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.apps import pods_sdk
from kiro_crew.cloud import aws
from kiro_crew.cloud import host_pod_bundle as hb
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import ssm
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.dashboard import urls
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    default_timeout,
    wait_until,
)

APP = "host-app"
OTHER_APP = "other-app"
INSTANCE = "i-0abc123456789def0"
POD = "fix-login"
#: The token the fake host's ``token`` verb mints; it must never be in a parameter.
POD_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwb2QifQ.c2lnbmF0dXJlLXRlc3Qtb25seQ"
#: A line committed in the checkout under test; it must travel only as bundle bytes.
MARKER = "only-in-the-bundle-7f3c"
PUBLIC_URL = "https://github.com/kirodotdev/KiroCrew.git"

#: The real check, kept before the autouse fixture replaces it for the other tests.
_REAL_BROWSER_HERE = hp.browser_here


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


class _Host:
    """A fake launched host: answers the job's verbs from the scripts Run Command sends."""

    def __init__(self) -> None:
        self.parameters: list[str] = []
        self.outputs: list[str] = []
        self.scripts: list[str] = []
        self.verbs: list[list[str]] = []
        self.answers: dict[str, dict[str, Any]] = {
            "start": {"ok": True, "phase": "receiving"},
            "status": {
                "ok": True,
                "phase": "up",
                "commit": "",
                "job_running": False,
                "error": "",
                "log_tail": "",
                "pod": {"status": "up", "port": 6123, "health": 200},
            },
            "restart": {"ok": True, "pod": {"status": "up", "port": 6123, "health": 200}},
            "down": {"ok": True, "outcome": "reclaimed"},
            "logs": {"ok": True, "pod_log": "boot " + github_classic(), "job_log": "ok"},
            "api": {"ok": True, "status": 200, "body": '{"sessions": []}'},
            "url": {"ok": True, "port": 6123, "status": "up"},
            "handout": {"ok": True, "phase": "listening"},
        }
        self._pending = ""
        #: The answers an ``answer`` verb holds, taken over the (stubbed) forward.
        self.handed: list[dict[str, Any]] = []
        #: Each ``answer`` verb as sent: the read itself is in :attr:`verbs`.
        self.answer_verbs: list[list[str]] = []
        #: What each read sent over the forward after its secret.
        self.requests: list[dict[str, Any]] = []

    def _answer(self, verb: str) -> dict[str, Any]:
        answer = self.answers[verb]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        return answer

    def take_handed(self, *args: Any) -> dict[str, Any]:
        """``fetch_answer(transport, port, secret, request)``: the read as a direct verb."""
        held = self.handed.pop(0)
        request = args[3] if len(args) > 3 else {}
        self.requests.append(request)
        arg, path = request.get("arg", "-"), request.get("path", "-")
        read = {"status": [], "logs": [arg], "api": [arg, path]}[held["asked"]]
        self.verbs.append([held["asked"], held["name"], *read])
        return self._answer(held["asked"])

    def run_aws(self, args: list[str], profile: str = "", region: str = "", **_: Any) -> Any:
        if args[:2] == ["ssm", "send-command"]:
            param = args[args.index("--parameters") + 1]
            self.parameters.append(param)
            wrapped = json.loads(param[len("commands=") :])[0]
            inner = re.match(r"echo (\S+) \| base64 -d( \| gunzip)?", wrapped)
            assert inner is not None
            data = base64.b64decode(inner.group(1))
            text = (gzip.decompress(data) if inner.group(2) else data).decode()
            self.scripts.append(text)
            argv = shlex.split(text.strip().splitlines()[-1])
            assert argv[:3] == ["exec", "$KCHO_PY", "$J"]
            verb_argv = argv[3:]
            if verb_argv[0] == "answer":
                # The script names the read only; its arguments come with the forward.
                self.answer_verbs.append(verb_argv)
                self.handed.append({"name": verb_argv[1], "asked": verb_argv[4]})
                self._pending = "answer"
            else:
                self.verbs.append(verb_argv)
                self._pending = verb_argv[0]
            return 0, json.dumps({"Command": {"CommandId": "c-1"}}), ""
        if args[:2] == ["ssm", "get-command-invocation"]:
            if self._pending == "answer":
                answer: Any = {"ok": True, "phase": "listening"}
            else:
                answer = self._answer(self._pending)
            out = hps.RESULT_MARK + json.dumps(answer) + "\n"
            self.outputs.append(out)
            body = {"Status": "Success", "ResponseCode": 0, "StandardOutputContent": out}
            return 0, json.dumps(body), ""
        raise AssertionError(f"unexpected aws call {args[:2]}")


class _Proc:
    """A forward child stand-in, and the open forward it stands for."""

    def __init__(self, local_port: int = 50123, host: str = "") -> None:
        self.killed = False
        self.local_port = local_port
        self.host = host

    def poll(self) -> Any:
        return None

    def alive(self) -> bool:
        return True

    def close(self) -> None:
        self.killed = True

    def link_url(self, token: str) -> str:
        return f"http://{self.host}/?token={token}"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    _floor_monkeypatch.setattr(ssm, "_sleep", lambda _s: None)
    # The owner's browser is on the gateway machine unless a test says otherwise.
    _floor_monkeypatch.setattr(hp, "browser_here", lambda _r: True)


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"refusal": "", "reads": 0}

    def _refusal(_app: str) -> str:
        state["reads"] += 1
        return str(state["refusal"])

    monkeypatch.setattr(hosts, "grant_refusal", _refusal)
    return state


@pytest.fixture()
def host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    fake = _Host()
    monkeypatch.setattr(aws, "run_aws", fake.run_aws)
    # A read's answer crosses a forward (``hp._answer``); here it comes straight back.
    monkeypatch.setattr(tr, "fetch_answer", fake.take_handed)
    return fake


@pytest.fixture()
def forwards(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Every forward opened, closed, bundle sent and token taken; no SSM session starts."""
    seen: dict[str, list[Any]] = {"open": [], "close": [], "send": [], "token": []}

    def _open(transport: Any, port: int) -> tuple[_Proc, int]:
        seen["open"].append((transport.instance_id, port))
        return _Proc(), 50123

    def _close(forward: Any) -> None:
        seen["close"].append(forward)

    def _send(transport: Any, port: int, data: bytes) -> None:
        seen["send"].append((transport.instance_id, port, data))

    def _fetch(transport: Any, port: int, secret: str) -> str:
        seen["token"].append((transport.instance_id, port, secret))
        return POD_TOKEN

    def _open_browser(transport: Any, port: int, link_host: str) -> tuple[_Proc, int]:
        seen["open"].append((transport.instance_id, port))
        return _Proc(port, link_host), port

    monkeypatch.setattr(tr, "open_forward", _open)
    monkeypatch.setattr(tr, "open_browser_forward", _open_browser)
    monkeypatch.setattr(tr, "close_forward", _close)
    monkeypatch.setattr(tr, "send_bundle", _send)
    monkeypatch.setattr(tr, "fetch_token", _fetch)
    return seen


@pytest.fixture()
def state(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        owner_id="owner-1",
        cloud_launch_sync=True,
        cloud_launch_store=lj.LaunchJobStore(root=tmp_path / "launch-jobs"),
    )


@pytest.fixture()
def unsandboxed_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bundle's git runs unwrapped: the chokepoint is pinned by its own tests."""
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(
        sandbox, "sandboxed_spawn_argv", lambda argv, mode, env=None: (argv, dict(env or {}), None)
    )


@pytest.fixture()
def checkout(tmp_path: Path, unsandboxed_git: None) -> tuple[Path, str]:
    """A clone of a stand-in public repository with one commit main lacks."""
    public = tmp_path / "public.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "README.md").write_text("public\n", encoding="utf-8")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-q", "-m", "public")
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(public))
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", str(public), str(work))
    _git(work, "remote", "set-url", "origin", PUBLIC_URL)
    (work / "change.txt").write_text(MARKER + "\n", encoding="utf-8")
    _git(work, "add", "change.txt")
    _git(work, "commit", "-q", "-m", "change")
    return work, _git(work, "rev-parse", "HEAD")


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _sdk(state: Any, app: str = APP) -> hosts.AppHostsSDK:
    return hosts.AppHostsSDK(app, http_app={"state": state})


def _refused(coro: Any) -> str:
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(coro)
    return caught.value.code


def _host_job(state: Any, app: str = APP, pods: tuple[str, ...] = ()) -> lj.LaunchJob:
    job = state.cloud_launch_store.create(
        profile="dev", region="us-west-2", size_key="light", launched_by=app
    )
    job.status, job.tag, job.instance_id = lj.DONE, "kc-apphost", INSTANCE
    # The id of the stack the launch made: an app's built-in host is deleted only by it.
    job.stack_id = "arn:aws:cloudformation:us-west-2:123456789012:stack/kirocrew-kc-apphost/00000001-aaaa-bbbb-cccc-0123456789ab"
    job.app_pods = list(pods)
    state.cloud_launch_store.save(job)
    return job


def _parameters_text(host: _Host) -> str:
    """Every Run Command parameter, with each script layer decoded, as one text."""
    layers = list(host.parameters) + list(host.scripts)
    for script in host.scripts:
        for packed in re.findall(r"echo ([A-Za-z0-9+/=]{40,}) \| base64 -d \| gunzip", script):
            layers.append(gzip.decompress(base64.b64decode(packed)).decode())
    return "\n".join(layers)


# ── the grant, the host and the pod ──


def test_every_call_is_refused_without_the_grant_with_nothing_sent(
    granted, rows, host, forwards, state
) -> None:
    job = _host_job(state, pods=(POD,))
    granted["refusal"] = hosts.NOT_APPROVED
    sdk = _sdk(state)
    calls = [
        sdk.pod(job.id, "status", POD),
        sdk.pod(job.id, "up", POD, checkout="/tmp/x", commit="a" * 40),
        sdk.pod(job.id, "logs", POD),
        sdk.pod_api(job.id, POD, "GET", "/api/health"),
        sdk.pod_open(job.id, POD, request=None),
        sdk.pod_close(job.id, POD),
    ]
    for call in calls:
        assert _refused(call) == hosts.NOT_APPROVED
    assert host.parameters == [] and forwards["open"] == []
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", hosts.NOT_APPROVED)] * 6


def test_a_host_the_app_did_not_launch_is_unknown(granted, rows, host, state) -> None:
    owners = state.cloud_launch_store.create(profile="dev", region="us-west-2", size_key="light")
    owners.status, owners.instance_id, owners.app_pods = lj.DONE, "i-0owner000000000001", [POD]
    state.cloud_launch_store.save(owners)
    others = _host_job(state, app=OTHER_APP, pods=(POD,))
    for job_id in (owners.id, others.id, "0" * 12):
        assert _refused(_sdk(state).pod(job_id, "status", POD)) == hosts.UNKNOWN_HOST
        assert _refused(_sdk(state).pod_api(job_id, POD, "GET", "/api/x")) == hosts.UNKNOWN_HOST
    assert host.parameters == []


def test_a_pod_the_app_did_not_start_there_is_unknown(granted, rows, host, state) -> None:
    job = _host_job(state, pods=("other-pod",))
    for verb in ("status", "restart", "down", "logs"):
        assert _refused(_sdk(state).pod(job.id, verb, POD)) == hp.UNKNOWN_POD
    assert _refused(_sdk(state).pod_api(job.id, POD, "GET", "/api/health")) == hp.UNKNOWN_POD
    assert host.parameters == []


def test_a_host_that_is_not_up_or_not_ec2_is_refused(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    job.status = lj.RUNNING
    state.cloud_launch_store.save(job)
    assert _refused(_sdk(state).pod(job.id, "status", POD)) == hp.HOST_NOT_READY
    job.status, job.provider_id = lj.DONE, "aws_fargate"
    state.cloud_launch_store.save(job)
    assert _refused(_sdk(state).pod(job.id, "status", POD)) == hp.PODS_UNSUPPORTED
    assert host.parameters == []


def test_a_host_being_removed_takes_no_new_pod_call(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state, pods=(POD,))
    job.removal_requested_at = 1.0
    state.cloud_launch_store.save(job)
    sdk = _sdk(state)
    calls = [
        sdk.pod(job.id, "status", POD),
        sdk.pod(job.id, "up", "fresh-pod", checkout=str(work), commit=head),
        sdk.pod_api(job.id, POD, "GET", "/api/health"),
        sdk.pod_open(job.id, POD, request={"owner": True}),
    ]
    for call in calls:
        assert _refused(call) == hp.HOST_NOT_READY
    assert _run(sdk.pod_close(job.id, POD)) == {"closed": False}
    assert host.parameters == [] and forwards["open"] == [] and forwards["send"] == []
    assert state.cloud_launch_store.get(job.id).app_pods == [POD]


def test_a_removal_that_starts_after_the_ready_check_stops_up(granted, rows, state) -> None:
    job = _host_job(state)
    fresh = state.cloud_launch_store.get(job.id)
    fresh.removal_requested_at = 1.0
    state.cloud_launch_store.save(fresh)
    row = hosts._Row("hosts.pod.up")
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(hp._reserve(state, job.id, POD, row))
    assert caught.value.code == hp.HOST_NOT_READY
    assert state.cloud_launch_store.get(job.id).app_pods == []


def test_a_failed_host_takes_no_pod_call_counts_for_nothing_and_goes_without_a_teardown(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = state.cloud_launch_store.create(
        profile="dev", region="us-west-2", size_key="light", launched_by=APP
    )
    # A launch that failed before it made anything: no instance, provisioning never ran.
    job.status, job.error = lj.FAILED, "preflight refused"
    state.cloud_launch_store.save(job)
    sdk = _sdk(state)
    for call in (
        sdk.pod(job.id, "status", POD),
        sdk.pod(job.id, "up", POD, checkout=str(work), commit=head),
        sdk.pod_api(job.id, POD, "GET", "/api/health"),
        sdk.pod_open(job.id, POD, request={"owner": True}),
    ):
        assert _refused(call) == hp.HOST_NOT_READY
    assert _run(sdk.limits())["live"] == 0
    assert [h["live"] for h in _run(sdk.list())] == [False]
    closed: list[str] = []

    async def _close(_state: Any, jid: str) -> None:
        closed.append(jid)

    monkeypatch.setattr(hp, "close_job_forwards", _close)
    monkeypatch.setattr(hc.ec2, "destroy", lambda *a, **k: pytest.fail("teardown of nothing"))
    removed = _run(sdk.remove(job.id))
    assert removed["removed_at"] and removed["live"] is False
    assert closed == [] and host.parameters == [] and forwards["open"] == []


def test_a_confirmed_removal_forgets_the_pods(granted, rows, state) -> None:
    job = _host_job(state, pods=(POD,))
    removed = _run(hosts._mark_removed(state, job))
    assert removed.removed_at and removed.app_pods == []
    assert state.cloud_launch_store.get(job.id).app_pods == []


# ── the closed verb list and the fixed argv ──


@pytest.mark.parametrize("verb", ["exec", "UP", "up ", "", None, "token", "api"])
def test_an_unknown_verb_is_refused_before_anything_runs(granted, rows, host, state, verb) -> None:
    job = _host_job(state, pods=(POD,))
    assert _refused(_sdk(state).pod(job.id, verb, POD)) == hp.UNKNOWN_VERB
    assert granted["reads"] == 0 and host.parameters == []
    assert rows[0]["operation"] == "hosts.pod.<invalid>"


@pytest.mark.parametrize(
    "name", ["a;rm -rf ~", "$(id)", "a b", "../x", "A", "-x", "x" * 41, "con", "", 7]
)
def test_a_pod_name_with_shell_characters_is_refused_before_anything_runs(
    granted, rows, host, state, name
) -> None:
    job = _host_job(state, pods=(POD,))
    assert _refused(_sdk(state).pod(job.id, "status", name)) == hosts.INVALID_ARGUMENT
    assert _refused(_sdk(state).pod_api(job.id, name, "GET", "/api/x")) == hosts.INVALID_ARGUMENT
    assert granted["reads"] == 0 and host.parameters == []


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        ("exec", ("x",)),
        ("status", ("x;id",)),
        ("logs", ("x", "1; id")),
        ("api", ("x", "POST", "/api/x")),
        ("api", ("x", "GET", "/api/x y")),
        ("api", ("x", "GET", "/api/$(id)")),
        ("start", ("x", "a" * 40, "bundle", "1", "1", "z" * 64, PUBLIC_URL, "-")),
        ("start", ("x", "a" * 40, "bundle", "1", "1", "-", "http://evil/x.git", "-", "main")),
        ("start", ("x", "a" * 40, "bundle", "1", "1", "-", PUBLIC_URL, "-", "-main")),
        ("status", ()),
    ],
)
def test_the_script_builder_refuses_anything_off_its_patterns(verb, args) -> None:
    with pytest.raises(hps.ScriptRefused):
        hps.script(verb, *args)


def test_the_script_runs_the_fixed_job_with_quoted_arguments() -> None:
    text = hps.script("api", POD, "GET", "/api/sessions?limit=5&x=1")
    last = text.strip().splitlines()[-1]
    assert shlex.split(last)[3:] == ["api", POD, "GET", "/api/sessions?limit=5&x=1"]
    assert "'/api/sessions?limit=5&x=1'" in last
    packed = dict(
        (name, data)
        for data, name in re.findall(r'echo (\S+) \| \$B64D \| gunzip > "\$T/([a-z_]+\.py)"', text)
    )
    assert sorted(packed) == sorted(hps.JOB_FILES)
    for name, data in packed.items():
        source = gzip.decompress(base64.b64decode(data))
        assert source == Path(job_mod.__file__).with_name(name).read_bytes()
        # No import of the product in the job itself; a probe string it hands to the pod
        # driver's own Python may name it.
        nodes = list(ast.walk(ast.parse(source)))
        imported = [a.name for n in nodes if isinstance(n, ast.Import) for a in n.names]
        imported += [n.module or "" for n in nodes if isinstance(n, ast.ImportFrom)]
        assert not [m for m in imported if m.split(".")[0] == "kiro_crew"], name


# ── up: the bundle, and no secret in a parameter ──


def test_the_bundle_is_only_what_public_main_lacks(checkout) -> None:
    work, head = checkout
    bundle = hb.build(str(work), head)
    assert bundle.mode == "bundle" and bundle.sha256 == hashlib.sha256(bundle.data).hexdigest()
    header = bundle.data.split(b"\n\n", 1)[0].decode()
    base = _git(work, "rev-parse", "origin/main")
    assert f"-{base}" in header and f"{head} HEAD" in header
    _git(work, "reset", "-q", "--hard", "origin/main")
    plain = hb.build(str(work), base)
    assert (plain.mode, plain.data, plain.upstream_url, plain.branch) == (
        "github",
        b"",
        PUBLIC_URL,
        "main",
    )


def test_a_checkout_that_cannot_be_shipped_is_refused(checkout, tmp_path) -> None:
    work, head = checkout
    with pytest.raises(hb.BundleRefused) as wrong:
        hb.build(str(work), "b" * 40)
    assert wrong.value.code == "commit_mismatch"
    with pytest.raises(hb.BundleRefused) as sub:
        hb.build(str(work / "sub"), head)
    assert sub.value.code == "checkout_not_git"
    _git(work, "remote", "set-url", "origin", "https://someone:hunter2@git.example.test/x.git")
    with pytest.raises(hb.BundleRefused) as secret:
        hb.build(str(work), head)
    assert secret.value.code == "upstream_not_allowed" and "hunter2" not in str(secret.value)
    _git(work, "remote", "remove", "origin")
    with pytest.raises(hb.BundleRefused) as none:
        hb.build(str(work), head)
    assert none.value.code == "no_public_base"


@pytest.mark.parametrize(
    "url",
    [
        PUBLIC_URL,
        "https://github.com/kirodotdev/KiroCrew",
        "git@github.com:kirodotdev/KiroCrew.git",
        "ssh://git@github.com/kirodotdev/kirocrew.git",
    ],
)
def test_the_public_remote_is_recognized_in_its_spellings(url) -> None:
    assert hb.is_public_remote(url)
    assert not hb.is_public_remote(url.replace("kirodotdev", "kirodotdev-fork"))


def test_up_sends_the_bundle_over_the_forward_and_records_the_pod(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert view["phase"] == "fetching" and view["mode"] == "bundle" and view["commit"] == head
    start = host.verbs[0]
    assert start[:4] == ["start", POD, head, "bundle"]
    ((instance, port, data),) = forwards["send"]
    assert instance == INSTANCE and str(port) == start[4] and str(len(data)) == start[5]
    assert start[6] == hashlib.sha256(data).hexdigest() and start[7] == PUBLIC_URL
    assert start[9] == "main" and view["upstream"] == "github.com/kirodotdev/KiroCrew.git"
    assert state.cloud_launch_store.get(job.id).app_pods == [POD]
    assert rows[-1]["operation"] == "hosts.pod.up" and rows[-1]["outcome"] == "allowed"
    assert f"commit={head[:12]}" in rows[-1]["resources"]


@pytest.mark.parametrize(
    "remote, headers, here",
    [
        ("127.0.0.1", {"Host": "localhost:5476"}, True),
        ("::1", {"Host": "[::1]:5476"}, True),
        ("127.0.0.1", {"Host": "localhost:5476", "X-Forwarded-For": "203.0.113.7"}, False),
        ("127.0.0.1", {"Host": "localhost:5476", "Forwarded": "for=203.0.113.7"}, False),
        ("192.0.2.10", {"Host": "localhost:5476"}, False),
        # A relay from another computer (``cloud connect``'s 5599, an ``ssh -L`` from
        # another port) delivers the browser's own port, not the one the gateway serves.
        ("127.0.0.1", {"Host": "localhost:5599"}, False),
        ("127.0.0.1", {"Host": "localhost"}, False),
        ("127.0.0.1", {}, False),
    ],
)
def test_a_browser_is_here_only_on_a_direct_loopback_request(remote, headers, here) -> None:
    from unittest import mock

    from aiohttp.test_utils import make_mocked_request

    transport = mock.Mock()
    transport.get_extra_info.side_effect = lambda key, default=None: (
        ("127.0.0.1", 5476) if key == "sockname" else default
    )
    request = make_mocked_request("POST", "/api/apps/x/pod", headers=headers, transport=transport)
    with mock.patch.object(type(request), "remote", new=mock.PropertyMock(return_value=remote)):
        assert _REAL_BROWSER_HERE(request) is here
    assert _REAL_BROWSER_HERE({"owner": True}) is False


@pytest.mark.parametrize("headers, here", [({}, True), ({"X-Forwarded-For": "203.0.113.7"}, False)])
def test_a_request_on_the_dashboards_unix_socket_is_this_machines(
    monkeypatch, headers, here
) -> None:
    """The local clients' transport: no peer address, but this machine by a stronger proof."""
    from unittest import mock

    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import origin

    monkeypatch.setattr(origin, "request_is_unix_socket", lambda _r: True)
    request = make_mocked_request("POST", "/api/apps/x/pod", headers=headers)
    with mock.patch.object(type(request), "remote", new=mock.PropertyMock(return_value="")):
        assert _REAL_BROWSER_HERE(request) is here


def test_an_open_from_another_computer_is_refused_before_any_token(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    """The link leads to the gateway's loopback: from elsewhere it would hand the token on."""
    work, head = checkout
    job = _host_job(state)
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    sdk = _sdk(state)
    _run(sdk.pod(job.id, "up", POD, checkout=str(work), commit=head))
    monkeypatch.setattr(hp, "browser_here", lambda _r: False)
    before = list(host.verbs)
    assert _refused(sdk.pod_open(job.id, POD, request={"owner": True})) == hp.POD_OPEN_NOT_LOCAL
    assert host.verbs == before and forwards.get("open", []) == []


def test_no_run_command_parameter_carries_a_secret_or_a_bundle_byte(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = _host_job(state)
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    sdk = _sdk(state)
    _run(sdk.pod(job.id, "up", POD, checkout=str(work), commit=head))
    _run(sdk.pod(job.id, "status", POD))
    _run(sdk.pod(job.id, "logs", POD, lines=20))
    _run(sdk.pod_api(job.id, POD, "GET", "/api/sessions"))
    opened = _run(sdk.pod_open(job.id, POD, request={"owner": True}))
    assert POD_TOKEN in opened["url"]
    text = _parameters_text(host)
    assert POD_TOKEN not in text
    assert POD_TOKEN not in "".join(host.outputs)
    assert MARKER not in text
    ((_i, _p, data),) = forwards["send"]
    assert base64.b64encode(data[:300]).decode()[:200] not in text
    assert POD_TOKEN not in json.dumps(rows)
    assert _run(sdk.pod_close(job.id, POD)) == {"closed": True}
    assert {v[0] for v in host.verbs} == {"start", "status", "logs", "api", "url", "handout"}


def test_the_pod_limit_per_host_holds(granted, rows, host, forwards, state, checkout) -> None:
    work, head = checkout
    job = _host_job(state, pods=("a1", "a2", "a3"))
    code = _refused(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert code == hp.POD_LIMIT_REACHED and host.parameters == []


@pytest.mark.parametrize(
    "reason, expected",
    [(hp.POD_BUSY, [POD]), (hosts.INVALID_ARGUMENT, [])],
)
def test_a_refused_up_keeps_the_name_only_if_the_host_is_busy(
    granted, rows, host, forwards, state, checkout, reason, expected
) -> None:
    work, head = checkout
    job = _host_job(state)
    host.answers["start"] = {"ok": False, "code": reason}
    sdk = _sdk(state)
    assert _refused(sdk.pod(job.id, "up", POD, checkout=str(work), commit=head)) == reason
    assert forwards["send"] == []
    assert state.cloud_launch_store.get(job.id).app_pods == expected
    if expected:
        assert _run(sdk.pod(job.id, "status", POD))["status"] == "up"


def test_a_new_name_cannot_be_taken_over_while_its_start_may_roll_back(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = _host_job(state)
    sdk = _sdk(state)
    verb = hp._verb

    def up():
        return sdk.pod(job.id, "up", POD, checkout=str(work), commit=head)

    async def overlap(lane, action, *args, row, **kwargs):
        # Run the second up after the first reserved the name but before its start returns.
        with monkeypatch.context() as m:
            m.setattr(hp, "_verb", verb)
            with pytest.raises(hosts.AppHostRefused) as busy:
                await up()
        assert busy.value.code == hp.POD_BUSY
        raise hosts._refuse(row, hosts.INVALID_ARGUMENT)

    with monkeypatch.context() as m:
        m.setattr(hp, "_verb", overlap)
        assert _refused(up()) == hosts.INVALID_ARGUMENT
    assert state.cloud_launch_store.get(job.id).app_pods == []
    assert _run(up())["name"] == POD


def test_a_down_before_the_first_ups_start_keeps_the_name_for_that_up(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    """A down sent between an up's reservation and the host job's start is refused."""
    work, head = checkout
    job = _host_job(state)
    sdk = _sdk(state)
    verb = hp._verb

    async def down_first(lane, action, *args, **kwargs):
        if action == "start":
            with monkeypatch.context() as m:
                m.setattr(hp, "_verb", verb)
                with pytest.raises(hosts.AppHostRefused) as busy:
                    await sdk.pod(job.id, "down", POD)
            assert busy.value.code == hp.POD_BUSY
        return await verb(lane, action, *args, **kwargs)

    monkeypatch.setattr(hp, "_verb", down_first)
    assert _run(sdk.pod(job.id, "up", POD, checkout=str(work), commit=head))["name"] == POD
    assert "down" not in [v[0] for v in host.verbs]
    assert state.cloud_launch_store.get(job.id).app_pods == [POD]


def test_a_down_while_a_rebuild_runs_waits_for_that_up(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    """A down sent while an up rebuilds a pod the job already holds is refused."""
    work, head = checkout
    job = _host_job(state, pods=(POD,))
    sdk = _sdk(state)
    verb = hp._verb

    async def down_first(lane, action, *args, **kwargs):
        if action == "start":
            with monkeypatch.context() as m:
                m.setattr(hp, "_verb", verb)
                with pytest.raises(hosts.AppHostRefused) as busy:
                    await sdk.pod(job.id, "down", POD)
            assert busy.value.code == hp.POD_BUSY
        return await verb(lane, action, *args, **kwargs)

    monkeypatch.setattr(hp, "_verb", down_first)
    assert _run(sdk.pod(job.id, "up", POD, checkout=str(work), commit=head))["name"] == POD
    assert "down" not in [v[0] for v in host.verbs]
    assert state.cloud_launch_store.get(job.id).app_pods == [POD]
    assert (job.id, POD) not in hp._pending_names(state)


def test_an_up_sent_while_a_down_runs_is_refused_and_the_down_ends_clean(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    """An up of a pod whose down is still on the host is refused, so no replacement
    starts that the down's release would forget."""
    work, head = checkout
    job = _host_job(state, pods=(POD,))
    sdk = _sdk(state)
    verb = hp._verb

    async def up_during_down(lane, action, *args, **kwargs):
        if action == "down":
            with monkeypatch.context() as m:
                m.setattr(hp, "_verb", verb)
                with pytest.raises(hosts.AppHostRefused) as busy:
                    await sdk.pod(job.id, "up", POD, checkout=str(work), commit=head)
            assert busy.value.code == hp.POD_BUSY
        return await verb(lane, action, *args, **kwargs)

    monkeypatch.setattr(hp, "_verb", up_during_down)
    assert _run(sdk.pod(job.id, "down", POD))["name"] == POD
    assert "start" not in [v[0] for v in host.verbs]
    assert state.cloud_launch_store.get(job.id).app_pods == []
    assert (job.id, POD) not in hp._pending_names(state)


# ── reads ──


def test_status_logs_and_restart_come_back_shaped_and_redacted(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    sdk = _sdk(state)
    seen = _run(sdk.pod(job.id, "status", POD))
    assert seen == {
        "job_id": job.id,
        "name": POD,
        "phase": "up",
        "commit": "",
        "job_running": False,
        "error": "",
        "log_tail": "",
        "phase_since": 0.0,
        "updated_at": 0.0,
        "status": "up",
        "port": 6123,
        "health": 200,
    }
    logs = _run(sdk.pod(job.id, "logs", POD, lines=7))
    assert github_classic() not in logs["pod_log"] and host.verbs[-1] == ["logs", POD, "7"]
    assert _run(sdk.pod(job.id, "restart", POD))["status"] == "up"
    for bad in (0, 501, True, "5"):
        assert _refused(sdk.pod(job.id, "logs", POD, lines=bad)) == hosts.INVALID_ARGUMENT


def test_api_reads_only_and_refuses_what_ctx_pods_refuses(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    sdk = _sdk(state)
    answer = _run(sdk.pod_api(job.id, POD, "GET", "sessions"))
    assert answer == {"status": 200, "body": '{"sessions": []}'}
    assert host.verbs[-1] == ["api", POD, "GET", "/api/sessions"]
    assert _run(sdk.pod_api(job.id, POD, "HEAD", "/api/health")) == {"status": 200, "body": ""}
    assert host.verbs[-1] == ["api", POD, "HEAD", "/api/health"]
    sent = len(host.parameters)
    for method in ("POST", "get", "DELETE", None):
        assert _refused(sdk.pod_api(job.id, POD, method, "/api/x")) == pods_sdk.WRITE_NOT_ALLOWED
    for path in ("/connections/mint", "/agent/config", "/file-download?path=a"):
        assert _refused(sdk.pod_api(job.id, POD, "GET", path)) == pods_sdk.CREDENTIAL_ROUTE
    assert _refused(sdk.pod_api(job.id, POD, "GET", "/api/x?token=abc")) == hosts.INVALID_ARGUMENT
    assert _refused(sdk.pod_api(job.id, POD, "GET", "/api/x", "{}")) == hosts.INVALID_ARGUMENT
    assert len(host.parameters) == sent


def test_no_script_output_carries_the_pods_own_text(granted, rows, host, state) -> None:
    """An API body, a log and a failure's reason cross a forward, never a script's output,
    which the built-in lane keeps in the account's command history."""
    job = _host_job(state, pods=(POD,))
    host.answers["api"] = {"ok": True, "status": 200, "body": '{"prompt": "pasted-secret-1"}'}
    host.answers["logs"] = {"ok": True, "pod_log": "pasted-secret-2", "job_log": ""}
    host.answers["status"] = {**host.answers["status"], "error": "x: pasted-secret-3"}
    sdk = _sdk(state)
    assert "pasted-secret-1" in _run(sdk.pod_api(job.id, POD, "GET", "/api/sessions"))["body"]
    _run(sdk.pod(job.id, "logs", POD))
    _run(sdk.pod(job.id, "status", POD))
    assert [v[0] for v in host.answer_verbs] == ["answer"] * 3
    _run(sdk.pod_api(job.id, POD, "GET", "/api/sessions/search/messages?q=pasted-secret-4"))
    assert host.requests[-1]["path"].endswith("q=pasted-secret-4")
    assert not any("pasted-secret" in out for out in host.outputs)
    assert not any("pasted-secret" in param for param in host.parameters)


def test_an_answer_with_a_credential_is_redacted(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["api"] = {"ok": True, "status": 200, "body": "token " + github_classic()}
    body = _run(_sdk(state).pod_api(job.id, POD, "GET", "/api/x"))["body"]
    assert github_classic() not in body


# ── the owner's browser ──


async def _owner(request: Any, operation: str) -> str:
    return "" if request == {"owner": True} else pods_sdk.NOT_OWNER


def test_open_is_for_the_machine_owner_alone(granted, rows, host, forwards, state) -> None:
    job = _host_job(state, pods=(POD,))
    sdk = _sdk(state)
    assert _refused(sdk.pod_open(job.id, POD, request=None)) == pods_sdk.NO_REQUEST
    assert _refused(sdk.pod_open(job.id, POD, request={"app": APP})) == pods_sdk.APP_TOKEN
    assert forwards["open"] == [] and forwards["token"] == []
    assert "handout" not in [v[0] for v in host.verbs]


def test_open_forwards_loopback_then_mints_and_closes(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    job = _host_job(state, pods=(POD,))
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    sdk = _sdk(state)

    async def flow() -> tuple[dict, dict, dict]:
        opened = await sdk.pod_open(job.id, POD, request={"owner": True})
        closed = await sdk.pod_close(job.id, POD)
        again = await sdk.pod_close(job.id, POD)
        return opened, closed, again

    opened, closed, again = _run(flow())
    # The pod's own browser origin on its own port, never the dashboard's cookie host, and
    # tagged with the host's job id.
    assert opened["url"] == f"http://kc-pod-6123-{job.id}.localhost:6123/?token={POD_TOKEN}"
    assert opened["url"].startswith(urls.pod_link_origin(6123, job.id) + "/")
    assert forwards["open"] == [(INSTANCE, 6123)]
    assert [v[0] for v in host.verbs] == ["url", "handout"]
    # The handout got only the SHA-256 of the secret; the secret went over the forward.
    ((instance, port, secret),) = forwards["token"]
    handout = host.verbs[1]
    assert instance == INSTANCE and handout[1:3] == [POD, str(port)]
    assert handout[3] == hashlib.sha256(secret.encode()).hexdigest() and secret not in str(
        host.verbs
    )
    low, high = tr.HANDOUT_PORTS
    assert low <= port <= high
    assert closed == {"closed": True} and again == {"closed": False}
    assert len(forwards["close"]) == 1
    assert all(POD_TOKEN not in json.dumps(r) for r in rows)


def test_down_and_host_removal_close_the_forward(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    job = _host_job(state, pods=(POD,))
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    monkeypatch.setattr(hc.ec2, "describe", lambda *a: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(hc.ec2, "wait_for_delete", lambda *a, **k: True)
    monkeypatch.setattr(hc.connect_mod, "unregister_instance", lambda *a: True)
    monkeypatch.setattr(hc.source_mod, "delete_source", lambda *a: None)
    sdk = _sdk(state)

    async def flow() -> None:
        await sdk.pod_open(job.id, POD, request={"owner": True})
        assert (await sdk.pod(job.id, "down", POD))["outcome"] == "reclaimed"
        assert state.cloud_launch_store.get(job.id).app_pods == []
        fresh = state.cloud_launch_store.get(job.id)
        fresh.app_pods = [POD]
        state.cloud_launch_store.save(fresh)
        await sdk.pod_open(job.id, POD, request={"owner": True})
        await sdk.remove(job.id)

    _run(flow())
    assert len(forwards["close"]) == 2
    assert state.app_host_pod_forwards == {}


def test_a_removal_while_an_open_runs_leaves_no_forward_open(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    """The removal closes the host's forwards while an open still takes its token."""
    job = _host_job(state, pods=(POD,))
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    monkeypatch.setattr(hc.ec2, "describe", lambda *a: {"instance_id": INSTANCE})
    monkeypatch.setattr(hc.ec2, "destroy", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(hc.ec2, "wait_for_delete", lambda *a, **k: True)
    monkeypatch.setattr(hc.connect_mod, "unregister_instance", lambda *a: True)
    monkeypatch.setattr(hc.source_mod, "delete_source", lambda *a: None)
    sdk = _sdk(state)
    take = hp._take_token

    async def removed_meanwhile(lane: Any, name: str, row: Any) -> str:
        token = await take(lane, name, row)
        await sdk.remove(job.id)
        return token

    monkeypatch.setattr(hp, "_take_token", removed_meanwhile)
    code = _refused(sdk.pod_open(job.id, POD, request={"owner": True}))
    assert code == hp.HOST_NOT_READY
    assert len(forwards["open"]) == 1 and len(forwards["close"]) == 1
    assert hp._forwards(state) == {}


def test_an_open_after_a_removal_that_left_the_host_live_works(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    """A removal that closed the forwards and then failed keeps the host live: a later
    open of its pod is not refused for that removal."""
    job = _host_job(state, pods=(POD,))
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    sdk = _sdk(state)

    async def flow() -> None:
        await hp.close_job_forwards(state, job.id)
        await sdk.pod_open(job.id, POD, request={"owner": True})

    _run(flow())
    assert len(forwards["open"]) == 1 and len(hp._forwards(state)) == 1


@pytest.mark.parametrize("same_pod", [False, True])
def test_overlapping_opens_reserve_the_slot_and_pod_before_io(
    granted, rows, host, forwards, state, monkeypatch, same_pod
) -> None:
    job = _host_job(state, pods=("one", "two", "three"))
    other = _host_job(state, pods=("four", "five"))
    sdk = _sdk(state)
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    verb = hp._verb

    async def flow():
        async def open_pod(jid, name):
            return await sdk.pod_open(jid, name, request={"owner": True})

        async def overlap(lane, action, *args, **kwargs):
            if action == "url":
                other_name = "four" if same_pod else "five"
                with monkeypatch.context() as local:
                    local.setattr(hp, "_verb", verb)
                    with pytest.raises(hosts.AppHostRefused) as caught:
                        await open_pod(other.id, other_name)
                assert caught.value.code == (hp.POD_BUSY if same_pod else hp.FORWARD_LIMIT_REACHED)
            return await verb(lane, action, *args, **kwargs)

        try:
            for name in job.app_pods:
                await open_pod(job.id, name)
            # A refusal must return both the fourth slot and its pod name.
            with monkeypatch.context() as local:
                local.setitem(host.answers, "url", {"ok": True, "status": "down"})
                with pytest.raises(hosts.AppHostRefused) as down:
                    await open_pod(other.id, "four")
                assert down.value.code == hp.POD_NOT_UP
            monkeypatch.setattr(hp, "_verb", overlap)
            await open_pod(other.id, "four")
            assert len(forwards["open"]) == len(hp._forwards(state)) == hp.MAX_FORWARDS_PER_APP
        finally:
            await hp.close_job_forwards(state, job.id)
            await hp.close_job_forwards(state, other.id)

    _run(flow())


def test_an_expiry_queued_before_reopen_cannot_close_the_new_forward(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    job = _host_job(state, pods=(POD,))
    sdk = _sdk(state)
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)

    async def flow():
        loop = asyncio.get_running_loop()
        schedule = loop.call_later
        expiries = []

        def capture(delay, callback, *args, **kwargs):
            if delay == hp.FORWARD_SECS:
                expiries.append(callback)
            return schedule(delay, callback, *args, **kwargs)

        monkeypatch.setattr(loop, "call_later", capture)
        try:
            for _ in range(2):
                await sdk.pod_open(job.id, POD, request={"owner": True})
            assert len(expiries) == 2
            await expiries[0]()
            assert (await sdk.pod_close(job.id, POD))["closed"]
        finally:
            await hp.close_job_forwards(state, job.id)

    _run(flow())


def test_an_expired_link_closes_while_every_pod_worker_is_busy(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    """A forward's time limit does not wait for a free worker of the pod pool."""
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(
        max_workers=hp.MAX_HOST_POD_WORKERS, thread_name_prefix="kc-host-pods"
    )
    monkeypatch.setattr(hp, "_lane_pool", pool)
    monkeypatch.setattr(hp, "FORWARD_SECS", 0.2)  # flake-ok: the link expires in the test
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    job = _host_job(state, pods=(POD,))
    release, running = threading.Event(), threading.Semaphore(0)

    def busy() -> None:
        running.release()
        release.wait(FALLBACK_TIMEOUT_SECS)

    async def flow() -> None:
        await _sdk(state).pod_open(job.id, POD, request={"owner": True})
        for _ in range(hp.MAX_HOST_POD_WORKERS):
            pool.submit(busy)
        for _ in range(hp.MAX_HOST_POD_WORKERS):
            assert await asyncio.to_thread(running.acquire, True, FALLBACK_TIMEOUT_SECS)
        try:
            # Inside ``_run``'s own bound, so a miss fails as this wait's assertion.
            await async_wait_until(
                lambda: forwards["close"],
                timeout=default_timeout() / 2,  # flake-ok: half of _run's bound, from kc_testing
            )
        finally:
            release.set()

    try:
        _run(flow())
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert len(forwards["close"]) == 1 and hp._forwards(state) == {}


def test_the_forward_binds_loopback_only(monkeypatch) -> None:
    from kiro_crew.cloud.ec2_pod_transport import Ec2PodTransport

    seen: dict[str, Any] = {}

    def _open(target, remote, local, profile, region, *, capture_stdout=False):
        seen["argv"] = ssm.build_port_forward_argv(target, remote, local, profile, region)
        return _Proc()

    def _wait(port, host="127.0.0.1", timeout=30.0, proc=None, *, opened=None):
        seen["wait"] = host
        return True

    monkeypatch.setattr(ssm, "open_port_forward", _open)
    monkeypatch.setattr(ssm, "wait_for_local_port", _wait)
    monkeypatch.setattr(ssm, "kill_port_forward", lambda _p: None)
    forward, local = tr.open_forward(Ec2PodTransport(INSTANCE, "dev", "us-west-2"), 6123)
    assert forward.local_port == local and forward.alive()
    params = seen["argv"][seen["argv"].index("--parameters") + 1]
    assert params == f"portNumber=6123,localPortNumber={local}"
    assert "AWS-StartPortForwardingSession" in seen["argv"] and seen["wait"] == "127.0.0.1"
    assert tr.LOOPBACK == "127.0.0.1"


# ── the receiver and the sender, on loopback ──


def _receiver(tmp_path: Path, monkeypatch, data: bytes) -> tuple[int, threading.Thread, dict]:
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    monkeypatch.setattr(job_mod, "RECEIVE_SECS", default_timeout())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    out: dict[str, Any] = {}

    def _take() -> None:
        try:
            out["path"] = job_mod.receive(POD, port, len(data), hashlib.sha256(data).hexdigest())
        except job_mod.JobError as exc:
            out["error"] = exc.code

    thread = threading.Thread(target=_take, daemon=True)
    thread.start()
    wait_until(lambda: job_mod.read_state(POD).get("phase") == "receiving")
    return port, thread, out


def test_the_receiver_keeps_only_the_stream_it_was_started_for(tmp_path, monkeypatch) -> None:
    data = _RNG.randbytes(200_000)
    port, thread, out = _receiver(tmp_path, monkeypatch, data)
    with socket.create_connection(("127.0.0.1", port)) as probe:
        probe.close()  # a readiness probe: nothing sent, dropped
    with socket.create_connection(("127.0.0.1", port)) as wrong:
        wrong.sendall(_RNG.randbytes(len(data)))
        wrong.settimeout(2)
        try:
            assert wrong.recv(3) != b"ok\n"
        except socket.timeout:
            pass
    with socket.create_connection(("127.0.0.1", port)) as right:
        right.sendall(data)
        right.settimeout(10)
        assert right.recv(3) == b"ok\n"
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert Path(out["path"]).read_bytes() == data
    assert sorted(p.name for p in Path(out["path"]).parent.iterdir()) == ["in.bundle", "state.json"]


def test_send_bundle_hands_the_bytes_to_the_receiver(tmp_path, monkeypatch) -> None:
    data = _RNG.randbytes(50_000)
    port, thread, out = _receiver(tmp_path, monkeypatch, data)
    closed: list[Any] = []
    monkeypatch.setattr(tr, "open_forward", lambda *a: (_Proc(port), port))
    monkeypatch.setattr(tr, "close_forward", closed.append)
    tr.send_bundle(None, port, data)
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert Path(out["path"]).read_bytes() == data and len(closed) == 1


def test_a_bundle_write_may_take_the_rest_of_the_send_budget(monkeypatch) -> None:
    """The 30 s is for the connect: a slow forward still taking bytes is not cut off."""
    seen: list[Any] = []

    class _Sock:
        def __enter__(self) -> "_Sock":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def settimeout(self, value: float) -> None:
            seen.append(("timeout", value))

        def sendall(self, data: bytes) -> None:
            seen.append(("sendall", len(data)))

        def recv(self, size: int) -> bytes:
            return b"ok\n"[:size]

    monkeypatch.setattr(tr, "open_forward", lambda *a: (_Proc(1), 1))
    monkeypatch.setattr(tr, "close_forward", lambda *_a: None)
    monkeypatch.setattr(tr.socket, "create_connection", lambda *_a, **_k: _Sock())
    # Pin the clock where now + SEND_SECS is exact: on a coarse real clock the
    # two reads can be equal and the sum can round one step over SEND_SECS
    # (#62138, the same rounding as #61837).
    monkeypatch.setattr(tr.time, "monotonic", lambda: 100.0)
    tr.send_bundle(None, 1, b"x" * 10)
    write = seen.index(("sendall", 10))
    budget = [v for kind, v in seen[:write] if kind == "timeout"]
    assert budget and budget[-1] > 30 and budget[-1] == tr.SEND_SECS


def test_the_bundle_header_names_its_prerequisites(tmp_path, checkout) -> None:
    work, head = checkout
    bundle = hb.build(str(work), head)
    path = tmp_path / "b.bundle"
    path.write_bytes(bundle.data)
    assert job_mod.prerequisites(str(path)) == [_git(work, "rev-parse", "origin/main")]


# ── records ──


def test_the_pod_list_round_trips_and_an_old_job_file_has_none() -> None:
    job = lj.LaunchJob(id="a" * 12, profile="p", region="r", size_key="light", app_pods=[POD])
    assert lj.LaunchJob.from_dict(job.to_dict()).app_pods == [POD]
    legacy = job.to_dict()
    legacy.pop("app_pods")
    assert lj.LaunchJob.from_dict(legacy).app_pods == []
    legacy["app_pods"] = [POD, 3, "", None]
    assert lj.LaunchJob.from_dict(legacy).app_pods == [POD]


def test_the_host_view_and_limits_name_the_pods(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    assert _run(_sdk(state).status(job.id))["pods"] == [POD]
    assert hosts.host_view(job)["pods"] == [POD]
    assert hosts.host_view(job)["pods_offered"] == {"send": True, "open": True}
    lane, lightsail_lane, attach = _run(_sdk(state).providers())
    assert attach["id"] == "ssh_attach" and attach["bills"] is False
    sizes = _run(_sdk(state).limits())["sizes"]
    assert sizes == ["light", "light-x86"]
    ec2_shapes = {
        "light": {"machine": "t4g.xlarge", "vcpu": 4, "memory_gb": 16},
        "light-x86": {"machine": "t3.xlarge", "vcpu": 4, "memory_gb": 16},
    }
    assert lane == {
        "id": "aws_ec2",
        "kind": "aws_ec2",
        "label": "AWS EC2 in your own account",
        "short_label": "EC2",
        "pods": {"send": True, "open": True},
        "bills": True,
        "sizes": sizes,
        "attach": False,
        "removal": "delete",
        "profile": {"kind": "aws_profile"},
        "api_key_sign_in": True,
        "billing": ["instance"],
        "shapes": ec2_shapes,
    }
    # Two size keys launch one Lightsail bundle: the app is offered it once, with its shape.
    assert lightsail_lane == {
        **lane,
        "id": "aws_lightsail",
        "kind": "aws_lightsail",
        "label": "Amazon Lightsail in your own account",
        "short_label": "Lightsail",
        "sizes": ["light"],
        "billing": ["instance", "run_command", "session"],
        "shapes": {"light": {"machine": "xlarge_3_0", "vcpu": 4, "memory_gb": 16}},
        "status_cache_secs": 600.0,
    }
    assert attach["attach"] and attach["removal"] == "detach" and attach["sizes"] == []
    job.provider_id = "aws_lightsail"
    assert hosts.host_view(job)["pods_offered"] == {"send": True, "open": True}
    job.provider_id = "aws_fargate"
    assert hosts.host_view(job)["pods_offered"] is False


# ── what a remote pod reports ──


def test_status_passes_the_pods_sign_in_keys_on_redacted(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["status"]["pod"].update(
        sign_in="api_key", sign_in_problem=None, process={"note": "key " + github_classic()}
    )
    host.answers["status"]["log_tail"] = "boot " + github_classic()
    seen = _run(_sdk(state).pod(job.id, "status", POD))
    assert seen["sign_in"] == "api_key" and seen["sign_in_problem"] is None
    assert "backend" not in seen and "not_enforced" not in seen
    assert github_classic() not in json.dumps(seen)
    assert seen["log_tail"].startswith("boot ")


def test_a_failed_job_reads_failed_with_its_reason(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["status"].update(
        phase="failed",
        job_running=False,
        error="job_gone: the host job ended during fetching without finishing (result signal)",
        log_tail="Stopping kchp-fix-login.service",
        pod={},
    )
    seen = _run(_sdk(state).pod(job.id, "status", POD))
    assert seen["phase"] == "failed" and seen["error"].startswith("job_gone:")
    assert seen["status"] == "down" and "Stopping" in seen["log_tail"]


def test_restart_reads_starting_until_the_pod_is_healthy(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["restart"] = {"ok": True, "pod": {"status": "up", "port": 6123, "health": 0}}
    seen = _run(_sdk(state).pod(job.id, "restart", POD))
    assert seen["status"] == "starting" and seen["health"] == 0
    host.answers["restart"]["pod"]["health"] = 200
    seen = _run(_sdk(state).pod(job.id, "restart", POD))
    assert seen["status"] == "up" and seen["health"] == 200


def test_a_partial_clone_refusal_comes_back_at_once(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = _host_job(state)

    def _refuse(_checkout: str, _commit: str, **_k: Any) -> hb.Bundle:
        raise hb.BundleRefused("partial_clone_missing", "fetch them once: git -C x fetch")

    monkeypatch.setattr(hb, "build", _refuse)
    code = _refused(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert code == "partial_clone_missing" and host.parameters == []
    assert state.cloud_launch_store.get(job.id).app_pods == []


def test_a_launched_hosts_view_carries_its_tag(granted, rows, host, state) -> None:
    job = _host_job(state)
    assert hosts.host_view(job)["tag"] == "kc-apphost"
    assert _run(_sdk(state).status(job.id))["tag"] == "kc-apphost"


def test_status_says_when_the_phase_began(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["status"].update(
        phase="provisioning", phase_since=1700000000.5, updated_at=1700000100.0
    )
    seen = _run(_sdk(state).pod(job.id, "status", POD))
    assert seen["phase_since"] == 1700000000.5 and seen["updated_at"] == 1700000100.0
    for bad in (None, "1700000000", True, -1, float("nan")):
        host.answers["status"]["phase_since"] = bad
        assert _run(_sdk(state).pod(job.id, "status", POD))["phase_since"] == 0.0


def test_the_phase_limit_is_the_host_jobs_longest_phase(granted, rows, host, state) -> None:
    assert hp.MAX_POD_PHASE_SECS == max(job_mod.PHASE_SECS.values())
    assert _run(_sdk(state).limits())["max_pod_phase_secs"] == hp.MAX_POD_PHASE_SECS


def test_a_second_up_names_its_bases_to_the_host_in_the_start_call(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = _host_job(state)
    seen: list[tuple] = []
    real = hb.build

    def _build(path: str, commit: str, **kwargs: Any) -> hb.Bundle:
        seen.append(kwargs["sent"])
        return real(path, commit, **kwargs)

    monkeypatch.setattr(hb, "build", _build)
    sdk = _sdk(state)
    first = _run(sdk.pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert first["pack"] in ("thin", "whole") and set(first["timings"]) == {
        "build",
        "start",
        "send",
    }
    assert host.verbs[-1][8] == "-" and seen[-1] == ()
    assert state.cloud_launch_store.get(job.id).app_pod_tips == [head]
    again = _run(sdk.pod(job.id, "up", "second-pod", checkout=str(work), commit=head))
    assert seen[-1] == (head,) and again["mode"] == "present" and again["sent_bytes"] == 0
    assert host.verbs[-1][:4] == ["start", "second-pod", head, "github"]
    assert host.verbs[-1][8] == head and len(forwards["send"]) == 1
    assert [v[0] for v in host.verbs] == ["start", "start"]


def test_bases_the_host_lost_are_dropped_and_the_up_retried_once(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    job.app_pod_tips = [head]
    state.cloud_launch_store.save(job)
    host.answers["start"] = [
        {"ok": False, "code": "bases_gone", "detail": head},
        {"ok": True, "phase": "receiving"},
    ]
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert view["mode"] == "bundle" and view["cut_against"] == []
    assert [v[8] for v in host.verbs] == [head, "-"] and len(forwards["send"]) == 1
    assert state.cloud_launch_store.get(job.id).app_pod_tips == [head]
    assert rows[-1]["outcome"] == "allowed"
    host.answers["start"] = [{"ok": False, "code": "bases_gone", "detail": head}]
    code = _run_failed(_sdk(state).pod(job.id, "up", "pod-two", checkout=str(work), commit=head))
    assert "bases_gone" in code and rows[-1]["outcome"] == "failure"


def _run_failed(coro: Any) -> str:
    with pytest.raises(hosts.AppHostFailed) as caught:
        _run(coro)
    return str(caught.value)


def test_fetch_bases_is_off_by_default_and_must_be_a_bool(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = _host_job(state)
    seen: list[bool] = []
    real = hb.build

    def _build(path: str, commit: str, **kwargs: Any) -> hb.Bundle:
        seen.append(kwargs["fetch_bases"])
        return real(path, commit, **kwargs)

    monkeypatch.setattr(hb, "build", _build)
    sdk = _sdk(state)
    _run(sdk.pod(job.id, "up", POD, checkout=str(work), commit=head))
    _run(sdk.pod(job.id, "up", "pod-two", checkout=str(work), commit=head, fetch_bases=True))
    assert seen == [False, True]
    bad = sdk.pod(job.id, "up", "pod-three", checkout=str(work), commit=head, fetch_bases="yes")
    assert _refused(bad) == hosts.INVALID_ARGUMENT


def test_the_sent_commits_round_trip_and_keep_only_commit_ids() -> None:
    job = lj.LaunchJob(id="a" * 12, profile="p", region="r", size_key="light")
    job.app_pod_tips = ["a" * 40]
    assert lj.LaunchJob.from_dict(job.to_dict()).app_pod_tips == ["a" * 40]
    raw = job.to_dict()
    raw["app_pod_tips"] = ["a" * 40, "A" * 40, "x", 3, None]
    assert lj.LaunchJob.from_dict(raw).app_pod_tips == ["a" * 40]
    raw.pop("app_pod_tips")
    assert lj.LaunchJob.from_dict(raw).app_pod_tips == []


# ── a base on its way, a base the host names, and a pod already up ──


def _second_commit(work: Path) -> str:
    (work / "more.txt").write_text("more\n", encoding="utf-8")
    _git(work, "add", "more.txt")
    _git(work, "commit", "-q", "-m", "more")
    return _git(work, "rev-parse", "HEAD")


def test_a_base_still_on_its_way_is_cut_around_and_never_dropped(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, first = checkout
    second = _second_commit(work)
    job = _host_job(state)
    job.app_pod_tips = [first]
    state.cloud_launch_store.save(job)
    host.answers["start"] = [
        {"ok": False, "code": "bases_pending", "detail": first},
        {"ok": True, "phase": "receiving"},
    ]
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=second))
    assert [v[8] for v in host.verbs] == [first, "-"] and len(forwards["send"]) == 1
    assert view["mode"] == "bundle" and view["cut_against"] == []
    assert state.cloud_launch_store.get(job.id).app_pod_tips == [first, second]


def test_a_kept_commit_the_host_names_is_added_and_cut_against(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, first = checkout
    second = _second_commit(work)
    job = _host_job(state)
    host.answers["start"] = [
        {"ok": False, "code": "bases_better", "detail": first},
        {"ok": True, "phase": "receiving"},
    ]
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=second))
    assert host.verbs[0][8] == "-" and host.verbs[0][10] == first
    assert host.verbs[1][8] == first and view["cut_against"] == [first]
    assert state.cloud_launch_store.get(job.id).app_pod_tips == [first, second]


def test_a_commit_the_host_keeps_is_not_sent(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    host.answers["start"] = {"ok": True, "phase": "fetching", "mode": "present"}
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert forwards["send"] == [] and view["mode"] == "present" and view["sent_bytes"] == 0
    assert state.cloud_launch_store.get(job.id).app_pod_tips == [head]


def test_an_up_of_the_commit_a_pod_runs_answers_already_running(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    host.answers["start"] = {
        "ok": True,
        "phase": "up",
        "outcome": "already_running",
        "commit": head,
        "pod": {"status": "up", "port": 6123, "health": 200},
    }
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert view["outcome"] == "already_running" and view["phase"] == "up"
    assert view["health"] == 200 and forwards["send"] == [] and view["sent_bytes"] == 0


def test_an_up_of_another_commit_says_it_rebuilds(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    host.answers["start"] = {
        "ok": True,
        "phase": "receiving",
        "outcome": "rebuilding",
        "previous_commit": "c" * 40,
    }
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert view["outcome"] == "rebuilding" and view["previous_commit"] == "c" * 40
    assert len(forwards["send"]) == 1


@pytest.mark.parametrize(
    ("outcome", "kept"), [("already_running", True), ("rebuilding", False), ("lost", False)]
)
def test_an_up_that_leaves_the_pod_running_keeps_the_owners_open_link(
    granted, rows, host, forwards, state, checkout, monkeypatch, outcome, kept
) -> None:
    work, head = checkout
    job = _host_job(state, pods=(POD,))
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    sdk = _sdk(state)
    answer: dict[str, Any] = {"ok": True, "outcome": outcome, "commit": head}
    if outcome == "already_running":
        answer.update(phase="up", pod={"status": "up", "port": 6123, "health": 200})
    else:
        answer.update(phase="receiving", previous_commit="c" * 40)

    async def flow() -> dict:
        await sdk.pod_open(job.id, POD, request={"owner": True})
        host.answers["start"] = answer
        if outcome != "lost":
            return await sdk.pod(job.id, "up", POD, checkout=str(work), commit=head)
        # The start's answer is lost on the way back: the pod may have been rebuilt.
        run = tr.run_verb

        def lose(lane: Any, verb: str, *args: Any, **kwargs: Any) -> Any:
            if verb == "start":
                raise tr.TransportFailed("the answer was lost")
            return run(lane, verb, *args, **kwargs)

        monkeypatch.setattr(tr, "run_verb", lose)
        with pytest.raises(hosts.AppHostFailed):
            await sdk.pod(job.id, "up", POD, checkout=str(work), commit=head)
        return {"outcome": outcome}

    view = _run(flow())
    assert view["outcome"] == outcome
    assert (forwards["close"] == []) is kept
    assert bool(state.app_host_pod_forwards) is kept


def test_a_taken_receiver_port_is_tried_again_on_another(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    host.answers["start"] = [
        {"ok": False, "code": "port_busy", "detail": "47123"},
        {"ok": True, "phase": "receiving"},
    ]
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    starts = [v for v in host.verbs if v[0] == "start"]
    assert view["mode"] == "bundle" and len(starts) == 2
    assert len(forwards["send"]) == 1 and forwards["send"][0][1] == int(starts[1][4])


def test_an_already_running_answer_carries_status_port_and_health_whatever_the_host_printed(
    granted, rows, host, forwards, state, checkout
) -> None:
    """A host build whose ``pod status`` prints no health still gives the app plain values."""
    work, head = checkout
    job = _host_job(state)
    host.answers["start"] = {
        "ok": True,
        "phase": "up",
        "outcome": "already_running",
        "commit": head,
        "pod": {"status": "up", "port": 6123},
    }
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert (view["status"], view["port"], view["health"]) == ("up", 6123, 0)


# ── the whole-pack note's command, as data ──

#: One seeded generator for the bytes the bundle tests send, so a red replays.
_RNG = random.Random(20261222)
_HEAD40 = hashlib.sha1(b"head").hexdigest()  # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1  # noqa: E501  # fmt: skip
_BASE40 = hashlib.sha1(b"boundary").hexdigest()  # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1  # noqa: E501  # fmt: skip


def _whole(checkout: str, *, fill: Any = None, note: str = "") -> Any:
    def build(_checkout: str, commit: str, **_k: Any) -> hb.Bundle:
        data = b"# v2 git bundle\n\nPACK"
        return hb.Bundle(
            "bundle",
            data,
            hashlib.sha256(data).hexdigest(),
            pack="whole",
            missing_bases=1,
            note=note or f"sent whole: run this in that same clone: git -C {checkout} {_BASE40}",
            upstream_url=PUBLIC_URL,
            branch="main",
            fill=fill,
        )

    return build


def _fill(checkout: str, **over: Any) -> dict:
    return {"checkout": checkout, "head": _HEAD40, "boundary": [_BASE40], "remote": "origin"} | over


def test_a_whole_packs_command_reaches_the_app_as_data_with_real_ids(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    job = _host_job(state)
    monkeypatch.setattr(hb, "build", _whole("/w", fill=_fill("/w")))
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout="/w", commit=_HEAD40))
    assert view["fill"] == {
        "checkout": "/w",
        "head": _HEAD40,
        "boundary": [_BASE40],
        "remote": "origin",
        "remotes": ["origin"],
    }
    # The free text still goes through the redactor alone, whatever it masks there.
    note = f"sent whole: run this in that same clone: git -C /w {_BASE40}"
    assert view["pack_note"] == hosts._redacted(note)


def test_fill_keeps_the_ids_the_app_mask_takes_out_of_the_note(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    """The mask an app's text passes (``launch_failure_log.masked_for_app``) reads a bare
    40-hex id as a secret-key shape, so the note's ids reach the app masked; ``fill`` is
    outside that mask and carries the real ids the command needs."""
    job = _host_job(state)
    monkeypatch.setattr(hb, "build", _whole("/w", fill=_fill("/w")))
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout="/w", commit=_HEAD40))
    assert _BASE40 not in view["pack_note"] and "<secret>" in view["pack_note"]
    assert view["fill"]["boundary"] == [_BASE40] and view["fill"]["head"] == _HEAD40


def test_a_secret_in_the_notes_free_text_is_still_masked(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    job = _host_job(state)
    secret = github_classic()
    note = f"sent whole: token {secret} then git -C /w {_BASE40}"
    monkeypatch.setattr(hb, "build", _whole("/w", fill=_fill("/w"), note=note))
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout="/w", commit=_HEAD40))
    assert secret not in view["pack_note"] and secret not in json.dumps(view["fill"])


@pytest.mark.parametrize(
    "fill",
    [None, {"checkout": "/w", "head": _HEAD40, "boundary": ["zz"], "remote": "origin"}],
)
def test_no_command_or_a_bad_part_means_no_fill_key(
    granted, rows, host, forwards, state, monkeypatch, fill
) -> None:
    job = _host_job(state)
    monkeypatch.setattr(hb, "build", _whole("/w", fill=fill))
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout="/w", commit=_HEAD40))
    assert "fill" not in view


def test_a_thin_or_present_up_carries_no_fill_key(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert view["pack"] == "thin" and "fill" not in view
    host.answers["start"] = {"ok": True, "phase": "receiving", "mode": "present"}
    again = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert again["mode"] == "present" and "fill" not in again


def test_an_up_the_host_refuses_bases_gone_carries_no_fill(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    job = _host_job(state)
    monkeypatch.setattr(hb, "build", _whole("/w", fill=_fill("/w")))
    host.answers["start"] = {"ok": False, "code": "bases_gone", "detail": _BASE40}
    with pytest.raises(hosts.AppHostFailed) as caught:
        _run(_sdk(state).pod(job.id, "up", POD, checkout="/w", commit=_HEAD40))
    assert "bases_gone" in str(caught.value) and "fill" not in str(caught.value)


@pytest.mark.parametrize("method", list(pods_sdk.READ_METHODS))
def test_both_paths_send_the_pod_a_get_for_either_read(
    granted, rows, host, state, monkeypatch, method
) -> None:
    """Parity with ``ctx.pods.api``: the gateway tells the host job the method, the host job
    asks the pod for GET either way, and a HEAD's answer keeps its status and drops its body."""
    # The local path asks the pod runtime for GET whatever the read; its own test runs it
    # (``test_app_pods_sdk.test_both_reads_reach_the_pod_as_get``).
    # The remote path: what the gateway sends the host, and what the host job sends the pod.
    job = _host_job(state, pods=(POD,))
    answer = _run(_sdk(state).pod_api(job.id, POD, method, "/api/health"))
    assert host.verbs[-1] == ["api", POD, method, "/api/health"]
    assert answer["status"] == 200 and (answer["body"] == "" if method == "HEAD" else True)
    pod_argv: list[list[str]] = []

    def _run_pod(argv: list, **_k: Any) -> subprocess.CompletedProcess:
        pod_argv.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, json.dumps({"status": 200, "body": "{}"}), "")

    monkeypatch.setattr(job_mod, "run", _run_pod)
    monkeypatch.setattr(job_mod, "pod_bin", lambda _name: "/opt/kirocrew")
    assert job_mod.api(POD, method, "/api/health")["status"] == 200
    tree = os.path.join(job_mod.ROOT, "wt", POD)
    assert pod_argv == [
        ["/opt/kirocrew", "pod", "api", POD, "GET", "/api/health", "--expect-checkout", tree]
    ]
    assert hp.POD_READ_METHOD == "GET"


def test_a_lane_failure_never_names_the_owners_profile(
    granted, rows, host, state, monkeypatch
) -> None:
    """An AWS CLI error carries the profile name; the app reads ``<profile>`` instead."""
    from kiro_crew.cloud import aws

    job = _host_job(state, pods=(POD,))

    def _fail(*_a: Any, **_k: Any) -> Any:
        raise aws.AWSError(
            "ssm:SendCommand failed: The config profile (dev) could not be found",
            action="ssm:SendCommand",
        )

    monkeypatch.setattr(aws, "run_aws", _fail)
    with pytest.raises(hosts.AppHostFailed) as caught:
        _run(_sdk(state).pod(job.id, "status", POD))
    assert "(dev)" not in str(caught.value) and "<profile>" in str(caught.value)


# ── what the Captain's review of 13d81552 asked for ──


def test_a_restart_or_exit_closes_every_open_forward(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    """``atexit`` does not run on ``os._exit`` or an in-place exec: one pre-exec stop does."""
    from kiro_crew import pre_exec_stops

    # Only this test's forward and stop: other tests' leftovers are not this one's.
    monkeypatch.setattr(hp, "_OPEN", set())
    monkeypatch.setattr(pre_exec_stops, "_stops", {})
    job = _host_job(state, pods=(POD,))
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    _run(_sdk(state).pod_open(job.id, POD, request={"owner": True}))
    assert len(hp._forwards(state)) == 1 and hp.PRE_EXEC_NAME in pre_exec_stops._stops
    closed_before = len(forwards["close"])
    _run(pre_exec_stops.run_pre_exec_stops(occasion="exit"))
    assert len(forwards["close"]) == closed_before + 1 and not hp._OPEN
    _run(hp.close_every_forward())  # safe to repeat
    assert len(forwards["close"]) == closed_before + 1


def test_lane_calls_wait_on_their_own_pool(granted, rows, host, state, monkeypatch) -> None:
    """A host that stops answering holds the pod pool's threads, not the shared pool's."""
    seen: list[str] = []
    real = tr.run_verb

    def _run_verb(*args: Any, **kwargs: Any) -> Any:
        seen.append(threading.current_thread().name)
        return real(*args, **kwargs)

    monkeypatch.setattr(tr, "run_verb", _run_verb)
    job = _host_job(state, pods=(POD,))
    _run(_sdk(state).pod(job.id, "status", POD))
    assert seen and all(name.startswith("kc-host-pods") for name in seen), seen
    assert hp.MAX_HOST_POD_WORKERS <= 4


def test_an_ups_bundle_build_runs_on_the_pod_pool(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    """A slow local build holds the pod pool's threads, not the shared pool's."""
    work, head = checkout
    seen: list[str] = []
    real = hb.build

    def _build(path: str, commit: str, **kwargs: Any) -> hb.Bundle:
        seen.append(threading.current_thread().name)
        return real(path, commit, **kwargs)

    monkeypatch.setattr(hb, "build", _build)
    job = _host_job(state)
    _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert seen and all(name.startswith("kc-host-pods") for name in seen), seen


def test_a_read_collects_its_answer_on_the_worker_that_started_its_listener(
    granted, rows, host, state, monkeypatch
) -> None:
    """The host's listener lives 90 seconds: a full pool never puts its collection behind."""
    from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

    pool = EnqueueOnlyThreadPoolExecutor(
        max_workers=hp.MAX_HOST_POD_WORKERS, thread_name_prefix="kc-host-pods"
    )
    monkeypatch.setattr(hp, "_lane_pool", pool)
    release = threading.Event()
    held = [pool.submit(release.wait) for _ in range(hp.MAX_HOST_POD_WORKERS - 1)]
    real = host.run_aws

    def _run_aws(args: list[str], *a: Any, **k: Any) -> Any:
        listening = args[:2] == ["ssm", "get-command-invocation"] and host._pending == "answer"
        out = real(args, *a, **k)
        if listening and len(held) < hp.MAX_HOST_POD_WORKERS:
            # Another app's slow call, queued the moment the listener is up.
            held.append(pool.submit(release.wait))
        return out

    monkeypatch.setattr(aws, "run_aws", _run_aws)
    job = _host_job(state, pods=(POD,))
    seen: dict[str, Any] = {}
    reader = threading.Thread(
        target=lambda: seen.update(view=_run(_sdk(state).pod(job.id, "status", POD))),
        daemon=True,
    )
    reader.start()
    try:
        reader.join(timeout=default_timeout())
        assert not reader.is_alive() and seen["view"]["phase"] == "up"
        assert len(held) == hp.MAX_HOST_POD_WORKERS and not any(f.done() for f in held)
    finally:
        release.set()
        reader.join(timeout=default_timeout())
        pool.shutdown(wait=True)


class _LoopbackLane:
    """A lane whose forward listens on ``127.0.0.1:<local_port>``, as the real lanes do."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def forward(self, remote_port: int, *, local_port: int, ready_secs: float) -> Any:
        self.calls.append(local_port)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind((tr.LOOPBACK, local_port))
        sock.listen(1)
        return SimpleNamespace(local_port=local_port, alive=lambda: True, close=sock.close)


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


def _bindable(family: int, host: str, port: int) -> bool:
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        if family == socket.AF_INET6:
            probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def test_a_browser_forward_is_on_the_pods_port_and_holds_its_ipv6_loopback(monkeypatch) -> None:
    """The link's name reaches both families, so no other program may take ``[::1]``."""
    from kiro_crew.cloud import host_pod_link_relay as relay

    listeners: list[socket.socket] = []
    real_listen = relay.listen

    def _listen(family: int, host: str, port: int) -> socket.socket:
        listeners.append(real_listen(family, host, port))
        return listeners[-1]

    monkeypatch.setattr(relay, "listen", _listen)
    lane = _LoopbackLane()

    def _open(port: int) -> tuple[Any, int, int]:
        listeners.clear()
        return (*tr.open_browser_forward(lane, port, f"kc-pod-{port}-a1.localhost:{port}"), port)

    forward, local, port = on_a_free_port(_open)
    try:
        # The relay is on the pod's port; the lane's forward behind it on another one.
        assert local == port and len(lane.calls) == 1 and lane.calls[0] != port
        assert not _bindable(socket.AF_INET, tr.LOOPBACK, port)
        if _ipv6_loopback():
            assert not _bindable(socket.AF_INET6, "::1", port)
        assert len(listeners) == (2 if _ipv6_loopback() else 1)
    finally:
        tr.close_forward(forward)
    # The relay's own listeners are closed. Re-binding the port instead would also fail when
    # another program takes the freed port first, which says nothing about the forward.
    assert all(sock.fileno() == -1 for sock in listeners)


def _held_by_another_program(family: int, host: str, port: int) -> socket.socket:
    """A listener at *host*:*port*, as another program's; ``PortTaken`` when one is there."""
    other = socket.socket(family, socket.SOCK_STREAM)
    try:
        if family == socket.AF_INET6:
            other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        other.bind((host, port))
        other.listen(1)
    except OSError as exc:
        other.close()
        raise PortTaken(str(exc)) from None
    return other


def test_a_browser_forward_whose_port_another_program_holds_opens_nothing() -> None:
    lane = _LoopbackLane()

    def _case(port: int) -> None:
        with _held_by_another_program(socket.AF_INET, tr.LOOPBACK, port):
            with pytest.raises(tr.TransportFailed, match="in use on this computer"):
                tr.open_browser_forward(lane, port, f"kc-pod-{port}.localhost:{port}")
        if _ipv6_loopback():
            with _held_by_another_program(socket.AF_INET6, "::1", port):
                with pytest.raises(tr.TransportFailed, match=r"\[::1\] could not be held"):
                    tr.open_browser_forward(lane, port, f"kc-pod-{port}.localhost:{port}")

    on_a_free_port(_case)
    assert lane.calls == []


def test_every_phase_the_host_job_times_reaches_the_app_by_its_name() -> None:
    from kiro_crew.cloud import host_pod_job

    for phase in host_pod_job.PHASE_SECS:
        assert hp._status_view("j", "p", {"phase": phase})["phase"] == phase
    assert hp._status_view("j", "p", {"phase": "key_wait"})["phase"] == "key_wait"
