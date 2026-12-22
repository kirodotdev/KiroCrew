"""The rootdir floor keeps the ssh self-target floor's own-host set off the network.

``_pin_own_host_names`` in ``test/conftest_floor_seams.py`` pins the set for every
test, so a test that vets a shell command or boots the gateway never runs the
seed's route probe or the DNS enrichment worker for this machine's names.
``_pin_host_verdicts_not_self`` beside it keeps the DNS-alias verdict for other
host names off the resolver the same way.
"""

from __future__ import annotations

import socket
import threading

import pytest

from kiro_crew.security import argv_floor, is_denied, paths


@pytest.fixture
def no_own_host_network(monkeypatch):
    """Fail the test on any seed probe, worker start or lookup of this host's names."""

    def _refused(*_args, **_kwargs):
        raise AssertionError("the own-host set reached the network")

    started: list[str] = []
    real_start = threading.Thread.start

    def _recording_start(self):
        started.append(self.name)
        return real_start(self)

    monkeypatch.setattr(argv_floor, "_own_interface_addresses", _refused)
    monkeypatch.setattr(socket, "getfqdn", _refused)
    monkeypatch.setattr(threading.Thread, "start", _recording_start)
    return started


def test_the_own_host_set_is_the_pinned_seed(no_own_host_network):
    names = argv_floor._own_host_names()
    short = socket.gethostname().strip().lower()
    assert names == frozenset({"127.0.0.1", "::1", short, short.split(".", 1)[0]} - {""})
    assert "kirocrew-own-host-resolve" not in no_own_host_network


def test_the_gateway_warm_starts_no_resolver(no_own_host_network, monkeypatch):
    # The warm also fills the path checks' share-host set, which reads the real seed on
    # Windows; this test is about the ssh floor's resolver.
    monkeypatch.setattr(paths, "_own_share_hosts", frozenset, raising=False)
    argv_floor.warm_own_host_names()
    assert "kirocrew-own-host-resolve" not in no_own_host_network


def test_ssh_to_this_host_is_still_refused(no_own_host_network):
    host = socket.gethostname().strip().lower().split(".", 1)[0]
    assert is_denied(f"ssh {host} uptime")
    assert "kirocrew-own-host-resolve" not in no_own_host_network


def test_a_test_that_resets_the_cache_reseeds_through_its_own_stub(monkeypatch):
    monkeypatch.setattr(argv_floor, "_OWN_HOST_NAMES_CACHE", None)
    monkeypatch.setattr(argv_floor, "_own_interface_addresses", lambda: {"203.0.113.7"})
    assert "203.0.113.7" in argv_floor._own_host_names()


@pytest.mark.parametrize(
    "command",
    [
        "ssh dev-dsk 'cd /workplace && git status'",
        "ssh -o ConnectTimeout=10 backup@host uptime",
        "aws s3 cp --recursive --exclude '*' --include \"*.txt\" s3://b/p ./d",
    ],
)
def test_a_host_verdict_asks_no_dns(no_own_host_network, monkeypatch, tmp_path, command):
    looked_up: list[object] = []
    real_getaddrinfo = socket.getaddrinfo

    def _spy(host, *args, **kwargs):
        looked_up.append(host)
        return real_getaddrinfo(host, *args, **kwargs)

    # A machine named like one of these destinations, or a hosts file mapping one to a
    # loopback address, would make it this host.
    monkeypatch.setattr(argv_floor, "_OWN_HOST_NAMES_CACHE", frozenset({"127.0.0.1", "::1"}))
    hosts = tmp_path / "hosts"
    hosts.write_text("", encoding="utf-8")
    monkeypatch.setattr(argv_floor, "_hosts_file_paths", lambda: (str(hosts),))
    # The s3 download reader reads POSIX shell only, so on Windows the s3 upload
    # rows deny this download whatever the host verdict says.
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
    monkeypatch.setattr(socket, "getaddrinfo", _spy)
    assert not is_denied(command)
    assert "kirocrew-host-verdict" not in no_own_host_network
    assert looked_up == []
