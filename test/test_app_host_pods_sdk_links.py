"""``pod_open``'s link, on the fake host of ``test_app_host_pods_sdk``.

What is pinned: each host's link has a name of its own, so the same pod name, and so the
same port, on two hosts never shares a browser cookie jar; and the browser forward refuses
to open when ``[::1]`` cannot be held for any reason other than a host with no IPv6.
"""

from __future__ import annotations

import errno
import socket
from typing import Any

import pytest
import test_app_host_pods_sdk as base
from test_app_host_pods_sdk import POD, _host_job, _LoopbackLane, _owner, _run, _sdk

from kiro_crew.apps import pods_sdk
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.cloud import ssm
from kiro_crew.dashboard import urls

# The fixtures of the module these tests share a fake host with, by name.
_home = base._home
checkout, forwards, granted = base.checkout, base.forwards, base.granted
host, rows, state, unsandboxed_git = base.host, base.rows, base.state, base.unsandboxed_git


def test_the_same_pod_on_two_hosts_opens_at_two_link_names(
    granted, rows, host, forwards, state, monkeypatch
) -> None:
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    first, second = _host_job(state, pods=(POD,)), _host_job(state, pods=(POD,))
    sdk = _sdk(state)

    async def flow() -> list[str]:
        links = []
        for job in (first, second):
            links.append((await sdk.pod_open(job.id, POD, request={"owner": True}))["url"])
            await sdk.pod_close(job.id, POD)
        return links

    links = _run(flow())
    assert links[0].startswith(urls.pod_link_origin(6123, first.id) + "/")
    assert links[1].startswith(urls.pod_link_origin(6123, second.id) + "/")
    assert links[0].split("/")[2] != links[1].split("/")[2]


def test_a_browser_forward_whose_ipv6_hold_fails_opens_nothing(monkeypatch) -> None:
    real = socket.socket

    def _no_descriptor(family: int = socket.AF_INET, *a: Any, **k: Any) -> Any:
        if family == socket.AF_INET6:
            raise OSError(errno.EMFILE, "Too many open files")
        return real(family, *a, **k)

    monkeypatch.setattr(ssm.socket, "socket", _no_descriptor)
    lane = _LoopbackLane()
    # Port 0: the IPv4 hold binds whatever port is free, so no picked number can be taken.
    with pytest.raises(tr.TransportFailed, match=r"\[::1\] could not be held"):
        tr.open_browser_forward(lane, 0, "kc-pod-1.localhost:1")
    assert lane.calls == []
