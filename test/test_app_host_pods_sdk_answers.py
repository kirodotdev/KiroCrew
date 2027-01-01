"""What a host's answer may put in front of an app, and how long the gateway waits for it.

What is pinned: ``phase``, ``commit``, ``outcome``, the pod's ``status`` and the error
code reach the app only as one of a fixed set (anything else as ``unknown``, a commit as
``""``, a code as ``host_failed``); a token mint the host refused fails the open by its own
code at once; and the gateway waits for ``url`` and for the token longer than the host's
own bound on each. A read the seam refuses for an app says what it reads.

Uses the fake host of ``test_app_host_pods_sdk``.
"""

from __future__ import annotations

import re
import sys
from typing import Any

import pytest
import test_app_host_pods_sdk as base
from test_app_host_pods_sdk import POD, _host_job, _run, _sdk

from kiro_crew.apps import host_pods_sdk as hp
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.apps import pods_sdk
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.dashboard.instance_pane_route_class import APP_REFUSED_READS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="app host pods need a POSIX gateway"
)

# The fixtures of the module these tests share a fake host with, by name.
_home = base._home
checkout, forwards, granted = base.checkout, base.forwards, base.granted
host, rows, state, unsandboxed_git = base.host, base.rows, base.state, base.unsandboxed_git

MADE_UP = "<b>owned</b>"


def test_the_phases_an_app_may_read_are_the_host_jobs_own() -> None:
    assert hp._PHASES == {"", "up", "failed", *job_mod.LIVE_PHASES}


def test_a_made_up_status_answer_never_reaches_the_app(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["status"] = {
        **host.answers["status"],
        "phase": MADE_UP,
        "commit": MADE_UP,
        "pod": {"status": MADE_UP, "port": 6123, "health": 200},
    }
    seen = _run(_sdk(state).pod(job.id, "status", POD))
    assert (seen["phase"], seen["commit"], seen["status"]) == ("unknown", "", "unknown")


def test_the_known_values_pass_and_a_missing_pod_status_reads_down() -> None:
    commit = "a" * 40
    view = hp._status_view("j", "p", {"phase": "fetching", "commit": commit, "pod": {}})
    assert (view["phase"], view["commit"], view["status"]) == ("fetching", commit, "down")
    assert hp._pod_fields({"status": "unknown"})["status"] == "unknown"


def test_a_made_up_down_outcome_reaches_the_app_as_unknown(granted, rows, host, state) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["down"] = {"ok": True, "outcome": MADE_UP}
    assert _run(_sdk(state).pod(job.id, "down", POD))["outcome"] == "unknown"


def test_a_made_up_up_outcome_and_phase_reach_the_app_as_unknown(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    job = _host_job(state)
    host.answers["start"] = {"ok": True, "phase": MADE_UP, "outcome": MADE_UP, "mode": "present"}
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert (view["outcome"], view["phase"]) == ("unknown", "unknown")


def test_a_made_up_error_code_reaches_the_app_and_the_row_as_host_failed(
    granted, rows, host, state
) -> None:
    job = _host_job(state, pods=(POD,))
    host.answers["restart"] = {"ok": False, "code": MADE_UP, "detail": "x"}
    with pytest.raises(hosts.AppHostFailed) as caught:
        _run(_sdk(state).pod(job.id, "restart", POD))
    assert MADE_UP not in str(caught.value)
    assert rows[-1]["error"] == "host_failed"


def test_a_mint_the_host_refused_fails_the_take_by_its_own_code(monkeypatch) -> None:
    monkeypatch.setattr(tr, "run_verb", lambda *_a, **_k: {"ok": True})

    def take(_port: int) -> Any:
        raise tr.HostPodError("token_failed")

    row = hosts._Row("hosts.pod.open")
    with pytest.raises(hosts.AppHostFailed) as caught:
        hp._listen_then_take(object(), lambda port: ("handout", POD, port, "0" * 64), take, row)
    assert (row.outcome, row.error) == ("failure", "token_failed"), str(caught.value)


def test_the_gateway_waits_past_the_hosts_own_bound_on_url_and_the_token() -> None:
    assert hp.URL_WAIT_SECS > job_mod.URL_SECS
    assert tr.TOKEN_REPLY_SECS > job_mod.TOKEN_MINT_SECS


def test_a_read_refused_for_an_app_is_not_sent_and_says_what_it_reads(
    granted, rows, host, state
) -> None:
    """The reads ``ctx.pods.api`` refuses beside the owner-only ones are refused here too,
    with nothing sent to the host. The refusal names the read, and not ``kirocrew pod
    api``, which reaches only the pods of the owner's own computer."""
    job = _host_job(state, pods=(POD,))
    sdk = _sdk(state)
    sent = len(host.parameters)
    for (_method, canonical), kind in sorted(APP_REFUSED_READS.items()):
        path = re.sub(r"\{[^{}]*\}", "x", canonical)
        short = path.removeprefix("/api")
        for read in pods_sdk.READ_METHODS:
            for spelled in (path, short, "/api" + short.upper() + "/", path + "?path=/etc/x"):
                with pytest.raises(hosts.AppHostRefused) as caught:
                    _run(sdk.pod_api(job.id, POD, read, spelled))
                refusal = (caught.value.code, caught.value.detail)
                assert refusal == (pods_sdk.CREDENTIAL_ROUTE, f"{kind} is the owner's to read")
    assert len(host.parameters) == sent
    assert {(row["outcome"], row["error"]) for row in rows} == {
        ("denied", pods_sdk.CREDENTIAL_ROUTE)
    }
    # A token the pod's router reads as a dot segment is one segment of the route.
    for path, detail in (
        ("/api/chat/slots/../export", "a chat's export is the owner's to read"),
        ("/api/c%68at/slots/%2e%2e/export", "a chat's export is the owner's to read"),
        ("/api/skills/../-/file", ""),
    ):
        with pytest.raises(hosts.AppHostRefused) as caught:
            _run(sdk.pod_api(job.id, POD, "GET", path))
        assert (caught.value.code, caught.value.detail) == (pods_sdk.CREDENTIAL_ROUTE, detail)
    assert len(host.parameters) == sent
    assert _run(sdk.pod_api(job.id, POD, "HEAD", "/api/health")) == {"status": 200, "body": ""}
    assert host.verbs[-1] == ["api", POD, "HEAD", "/api/health"]
