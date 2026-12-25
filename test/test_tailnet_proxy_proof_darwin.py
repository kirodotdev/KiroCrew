"""The macOS sources of the loopback proxy proof.

The netstat table and the process lookups are faked so every case runs on any
host.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import tailnet_proxy_proof as proof
from kiro_crew.dashboard import tailnet_proxy_proof_darwin as darwin

GW = ("127.0.0.1", 5476)
PEER = ("127.0.0.1", 56827)

_HEAD = (
    "Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)"
    "          rxbytes      txbytes  rhiwat  shiwat          process:pid    state"
)
_TAIL = "00102 0000000c 00000000036eaa1f 00000080 01000800      2      0 000000"


def _row(local: str, remote: str, owner: str, proto: str = "tcp4") -> str:
    return (
        f"{proto}       0      0  {local:<22} {remote:<22} ESTABLISHED"
        f"         5630         8559  405632  146988 {owner:<20} {_TAIL}"
    )


@pytest.fixture()
def netstat(monkeypatch):
    """Serve a canned ``netstat -anv`` table; ``table.rows`` is what it prints."""

    class _Table:
        banner: str = "Active Internet connections (including servers)"
        head: str = _HEAD
        rows: list[str] = []
        returncode = 0

    def _run(argv, *, check=False, **_kwargs):
        assert argv[:2] == ["netstat-bin", "-anv"]
        text = "\n".join([_Table.banner, _Table.head, *_Table.rows])
        result = subprocess.CompletedProcess(argv, _Table.returncode, stdout=text.encode("utf-8"))
        if check:
            result.check_returncode()
        return result

    monkeypatch.setattr(
        darwin.platform_compat, "trusted_system_bin", {"netstat": "netstat-bin"}.__getitem__
    )
    monkeypatch.setattr(darwin.subprocess, "run", _run)
    return _Table


def test_the_client_end_names_its_holder(netstat):
    netstat.rows = [
        _row("127.0.0.1.5476", "127.0.0.1.56827", "python3.12:19898"),
        _row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027"),
    ]
    assert darwin._socket_owner_pid(PEER, GW) == 23027


def test_a_holder_name_with_a_space_still_parses(netstat):
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "KiroCrew Nightly:19888")]
    assert darwin._socket_owner_pid(PEER, GW) == 19888


def test_ipv6_loopback_and_a_mapped_peer_match(netstat):
    netstat.rows = [_row("::1.56865", "::1.5476", "io.tailscale.ipn:23027", proto="tcp6")]
    assert darwin._socket_owner_pid(("::1", 56865), ("::1", 5476)) == 23027
    netstat.rows = [_row("127.0.0.1.56865", "127.0.0.1.5476", "io.tailscale.ipn:23027")]
    assert (
        darwin._socket_owner_pid(("::ffff:127.0.0.1", 56865), ("::ffff:127.0.0.1", 5476)) == 23027
    )


@pytest.mark.parametrize(
    "peer, local",
    [
        (("127.0.0.1", 56828), GW),
        (PEER, ("127.0.0.1", 5477)),
        (("127.0.0.2", 56827), GW),
        (("not-an-ip", 56827), GW),
    ],
)
def test_no_matching_socket_has_no_holder(netstat, peer, local):
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027")]
    assert darwin._socket_owner_pid(peer, local) is None


def test_only_established_sockets_count(netstat):
    netstat.rows = [
        _row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027").replace(
            "ESTABLISHED", "TIME_WAIT  "
        )
    ]
    assert darwin._socket_owner_pid(PEER, GW) is None


@pytest.mark.parametrize("error", [OSError("no netstat"), subprocess.TimeoutExpired("netstat", 5)])
def test_a_netstat_that_cannot_run_names_nobody(netstat, monkeypatch, error):
    def _boom(*_a, **_k):
        raise error

    monkeypatch.setattr(darwin.subprocess, "run", _boom)
    assert darwin._socket_owner_pid(PEER, GW) is None


def test_an_unsuccessful_netstat_names_nobody(netstat):
    netstat.returncode = 1
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027")]
    assert darwin._socket_owner_pid(PEER, GW) is None
    assert darwin.layout_supported() is False


def test_a_holder_row_is_read_from_its_fixed_columns(netstat):
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "x:1 a b:19898")]
    assert darwin._socket_owner_pid(PEER, GW) == 19898


def test_a_holder_name_cannot_fake_the_pid(netstat):
    # A process picks its own name: this one reads like a pid and the columns after it.
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "x:1 00102 0000000c:19898")]
    assert darwin._socket_owner_pid(PEER, GW) == 19898


FORGED = 23027
ATTACKER = 41000


def _cut_row(name_break: str) -> list[str]:
    """The attacker's row, its name forging a pid and the columns after it."""
    name = f"x:{FORGED} 0 0 0 0 0 0 0 0{name_break}y:{ATTACKER}"
    return [_row("127.0.0.1.56827", "127.0.0.1.5476", name)]


def test_a_line_break_in_a_holder_name_refuses_its_row(netstat):
    netstat.rows = _cut_row("\n")
    assert darwin._socket_owner_pid(PEER, GW) is None


@pytest.mark.parametrize("name_break", ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028"])
def test_other_line_breaks_in_a_holder_name_do_not_forge_the_pid(netstat, name_break):
    netstat.rows = _cut_row(name_break)
    assert darwin._socket_owner_pid(PEER, GW) == ATTACKER


def test_a_stray_line_after_an_unrelated_row_preserves_the_holder(netstat):
    netstat.rows = [
        _row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027"),
        _row("127.0.0.1.5476", "127.0.0.1.56827", "python3.12:19898"),
        f"cd:19898  {_TAIL}",
    ]
    assert darwin._socket_owner_pid(PEER, GW) == 23027
    assert darwin.layout_supported() is True


def test_a_stray_line_after_the_matching_row_refuses_its_holder(netstat):
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "tailscaled:23027"), "stray"]
    assert darwin._socket_owner_pid(PEER, GW) is None
    assert darwin.layout_supported() is True


def test_a_stray_line_before_any_row_refuses_the_table(netstat):
    netstat.rows = ["stray", _row("127.0.0.1.56827", "127.0.0.1.5476", "tailscaled:23027")]
    assert darwin._socket_owner_pid(PEER, GW) is None
    assert darwin.layout_supported() is False


def test_an_unrelated_cut_row_preserves_the_matching_holder(netstat):
    netstat.rows = [*_cut_row("\n"), _row("127.0.0.1.56828", "127.0.0.1.5476", "tailscaled:23027")]
    assert darwin._socket_owner_pid(("127.0.0.1", 56828), GW) == 23027


def test_an_unrelated_cut_row_right_after_the_holder_does_not_clear_it(netstat):
    # The cut row's first line opens a row of its own, so its continuation belongs to it.
    netstat.rows = [
        _row("127.0.0.1.56828", "127.0.0.1.5476", "tailscaled:23027"),
        _row("127.0.0.1.56900", "127.0.0.1.5476", "abc\ndef:5555"),
    ]
    assert darwin._socket_owner_pid(("127.0.0.1", 56828), GW) == 23027


def test_a_cut_row_for_the_requested_sockets_names_nobody(netstat):
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "abc\ndef:5555")]
    assert darwin._socket_owner_pid(PEER, GW) is None


def test_a_continuation_that_imitates_a_row_start_still_clears_the_forged_pid(netstat):
    netstat.rows = _cut_row("\ntcp4 ")
    assert darwin._socket_owner_pid(PEER, GW) is None


def test_a_header_after_the_first_row_is_not_the_header(netstat):
    netstat.head = _HEAD.replace("process:pid", "pid epid")
    netstat.rows = [
        _row("127.0.0.1.5476", "127.0.0.1.56827", "python3.12:19898"),
        _HEAD,
        _row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027"),
    ]
    assert darwin.layout_supported() is False
    assert darwin._socket_owner_pid(PEER, GW) is None


def test_two_rows_for_the_same_socket_name_nobody(netstat):
    netstat.rows = [
        _row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027"),
        _row("127.0.0.1.56827", "127.0.0.1.5476", "x:41000"),
    ]
    assert darwin._socket_owner_pid(PEER, GW) is None


def test_rows_in_other_states_are_part_of_the_table(netstat):
    netstat.rows = [
        _row("*.5476", "*.*", "python3.12:19898").replace("ESTABLISHED", "LISTEN     "),
        _row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027"),
    ]
    assert darwin._socket_owner_pid(PEER, GW) == 23027


@pytest.mark.parametrize(
    "mangle",
    [
        lambda r: r.replace("00102 0000000c", "zz102 0000000c"),
        lambda r: r.rsplit(None, 1)[0],
        lambda r: r.replace("ESTABLISHED         5630", "ESTABLISHED         56x0"),
    ],
)
def test_a_row_with_an_unexpected_layout_names_nobody(netstat, mangle):
    netstat.rows = [mangle(_row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027"))]
    assert darwin._socket_owner_pid(PEER, GW) is None


def test_a_holder_without_a_pid_names_nobody(netstat):
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn")]
    assert darwin._socket_owner_pid(PEER, GW) is None


def test_a_table_without_the_holder_column_is_not_read(netstat, monkeypatch):
    netstat.rows = [_row("127.0.0.1.56827", "127.0.0.1.5476", "io.tailscale.ipn:23027")]
    netstat.head = _HEAD.replace("process:pid", "pid epid")
    assert darwin._socket_owner_pid(PEER, GW) is None
    assert darwin.layout_supported() is False


def test_the_known_table_is_supported(netstat):
    assert darwin.layout_supported() is True


def test_an_unrunnable_netstat_is_not_supported(netstat, monkeypatch):
    def _boom(*_a, **_k):
        raise OSError("no netstat")

    monkeypatch.setattr(darwin.subprocess, "run", _boom)
    assert darwin.layout_supported() is False


def test_missing_netstat_binary_skips_subprocess(monkeypatch):
    def unexpected_run(*args, **kwargs):
        pytest.fail("subprocess.run called without a trusted netstat binary")

    monkeypatch.setattr(darwin.platform_compat, "trusted_system_bin", lambda name: None)
    monkeypatch.setattr(darwin.subprocess, "run", unexpected_run)
    assert darwin._socket_owner_pid(PEER, GW) is None
    assert darwin.layout_supported() is False


@pytest.fixture()
def holder(monkeypatch):
    class _Holder:
        pid: int | None = 23027
        path = "/Library/SystemExtensions/x/io.tailscale.ipn.macsys.network-extension"
        uid: int | None = 0

    monkeypatch.setattr(darwin, "_socket_owner_pid", lambda peer, local: _Holder.pid)
    monkeypatch.setattr(darwin.platform_compat, "darwin_process_path", lambda pid: _Holder.path)
    monkeypatch.setattr(darwin.platform_compat, "darwin_uid_for_pid", lambda pid: _Holder.uid)
    return _Holder


def test_the_daemon_holder_names_its_uid(holder):
    assert darwin.daemon_socket_uid(PEER, GW) == 0


@pytest.mark.parametrize("new_path", ["/usr/bin/other", "/other/tailscaled", None])
def test_holder_path_changed_during_uid_lookup_is_not_proven(holder, monkeypatch, new_path):
    holder.path = "/opt/bin/tailscaled"

    def read_uid(pid):
        holder.path = new_path
        return holder.uid

    monkeypatch.setattr(darwin.platform_compat, "darwin_uid_for_pid", read_uid)
    assert darwin.daemon_socket_uid(PEER, GW) is None


def test_an_unreadable_initial_holder_path_is_not_proven(holder):
    holder.path = None
    assert darwin.daemon_socket_uid(PEER, GW) is None


def test_another_root_process_holding_the_socket_is_not_the_daemon(holder):
    holder.path = "/usr/local/bin/some-root-proxy"
    assert darwin.daemon_socket_uid(PEER, GW) is None


def test_a_socket_with_no_holder_has_no_daemon_uid(holder):
    holder.pid = None
    assert darwin.daemon_socket_uid(PEER, GW) is None


def test_an_unreadable_holder_uid_is_none(holder):
    holder.uid = None
    assert darwin.daemon_socket_uid(PEER, GW) is None


def test_daemon_uids_keep_only_trusted_uids_of_daemon_processes(monkeypatch):
    procs = {
        10: (0, "/Library/SystemExtensions/x/io.tailscale.ipn.macsys.network-extension"),
        11: (0, "/usr/libexec/other"),
        12: (777, "/Users/x/tailscaled"),
        13: (501, "/opt/homebrew/bin/tailscaled"),
    }
    members = [SimpleNamespace(pid=pid) for pid in procs]
    monkeypatch.setattr(darwin.platform_compat, "_darwin_kinfo_members", lambda sel, arg: members)
    monkeypatch.setattr(darwin.platform_compat, "darwin_uid_for_pid", lambda pid: procs[pid][0])
    monkeypatch.setattr(darwin.platform_compat, "darwin_process_path", lambda pid: procs[pid][1])
    assert darwin.daemon_uids({0, 501}) == frozenset({0, 501})
    assert darwin.daemon_uids({0}) == frozenset({0})
    assert darwin.daemon_uids({501}) == frozenset({501})


@pytest.mark.parametrize(
    "path",
    [
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        "/usr/local/bin/tailscale",
        "/Applications/Tailscale.app/Contents/MacOS/some-helper",
        "/opt/tailscale/bin/proxy",
        "/usr/bin/tailscaled-fake",
        "/Applications/Tailscale.app/Contents/PlugIns/x.appex/Contents/MacOS/io.tailscale.ipn.macos.network-extension",
        "",
    ],
)
def test_the_app_the_cli_and_lookalike_paths_are_not_the_daemon(path):
    assert darwin._names_daemon(path) is False


@pytest.mark.parametrize(
    "path",
    [
        "/usr/local/bin/tailscaled",
        "/Library/SystemExtensions/D3CB/io.tailscale.ipn.macsys.network-extension",
    ],
)
def test_the_daemon_executables_are_recognised(path):
    assert darwin._names_daemon(path) is True


# -- The proof on macOS ------------------------------------------------------ #


@pytest.fixture()
def mac(monkeypatch):
    monkeypatch.setattr(proof.sys, "platform", "darwin")
    monkeypatch.setattr(proof, "_effective_uid", lambda: 501)
    monkeypatch.setattr(proof, "_daemon_uid_cache", None)

    class _Host:
        owner: int | None = 0
        daemons: frozenset[int] = frozenset({0, 501})
        layout: bool = True
        tailscale: bool = False

    monkeypatch.setattr(darwin, "daemon_socket_uid", lambda peer, local: _Host.owner)
    monkeypatch.setattr(darwin, "layout_supported", lambda: _Host.layout)
    monkeypatch.setattr(darwin, "daemon_uids", lambda trusted: _Host.daemons & trusted)
    monkeypatch.setattr(darwin, "unsupported_daemon_running", lambda: _Host.tailscale)
    return _Host


def test_a_root_daemon_socket_is_proven(mac):
    assert proof.loopback_client_is_daemon(PEER, GW) is True


def test_a_gateway_user_socket_is_not_proven(mac):
    mac.owner = 501
    assert proof.loopback_client_is_daemon(PEER, GW) is False


def test_another_users_socket_is_not_proven(mac):
    mac.owner = 502
    assert proof.loopback_client_is_daemon(PEER, GW) is False


def test_a_socket_with_no_holder_is_not_proven(mac):
    mac.owner = None
    assert proof.loopback_client_is_daemon(PEER, GW) is False


def test_a_root_socket_without_a_running_daemon_is_not_proven(mac):
    mac.daemons = frozenset()
    assert proof.loopback_client_is_daemon(PEER, GW) is False


def test_a_failing_source_is_not_proven(mac, monkeypatch):
    def _boom(peer, local):
        raise RuntimeError("syscall failed")

    monkeypatch.setattr(darwin, "daemon_socket_uid", _boom)
    assert proof.loopback_client_is_daemon(PEER, GW) is False


def test_proof_support_with_a_root_daemon_is_provable(mac):
    assert proof.proof_support() == ""


def test_proof_support_with_only_a_same_user_process_is_not(mac):
    mac.daemons = frozenset({501})
    assert proof.proof_support() == "daemon_same_user"


def test_proof_support_with_an_unknown_netstat_layout_is_unprovable(mac):
    mac.layout = False
    assert proof.proof_support() == "platform_unprovable"


def test_proof_support_without_a_daemon(mac):
    mac.daemons = frozenset()
    assert proof.proof_support() == "daemon_not_found"


def test_proof_support_with_only_an_unprovable_tailscale_is_unprovable(mac):
    mac.daemons = frozenset()
    mac.tailscale = True
    assert proof.proof_support() == "platform_unprovable"


def test_proof_support_with_a_failing_tailscale_scan_is_not_found(mac, monkeypatch):
    def _boom():
        raise RuntimeError("syscall failed")

    mac.daemons = frozenset()
    monkeypatch.setattr(darwin, "unsupported_daemon_running", _boom)
    assert proof.proof_support() == "daemon_not_found"


@pytest.mark.parametrize(
    ("path", "running"),
    [
        (
            "/Applications/Tailscale.app/Contents/PlugIns/x.appex/Contents/MacOS/"
            "io.tailscale.ipn.macos.network-extension",
            True,
        ),
        ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", False),
        ("/usr/local/bin/tailscale", False),
        ("/Applications/Tailscale.app/Contents/MacOS/some-helper", False),
        ("/usr/libexec/other", False),
        (None, False),
    ],
)
def test_unsupported_daemon_running_reads_executable_names(monkeypatch, path, running):
    procs = {10: "/usr/libexec/launchd", 11: path}
    members = [SimpleNamespace(pid=pid) for pid in procs]
    monkeypatch.setattr(darwin.platform_compat, "_darwin_kinfo_members", lambda sel, arg: members)
    monkeypatch.setattr(darwin.platform_compat, "darwin_process_path", lambda pid: procs[pid])
    assert darwin.unsupported_daemon_running() is running


def test_unsupported_daemon_running_without_a_process_table_is_false(monkeypatch):
    monkeypatch.setattr(darwin.platform_compat, "_darwin_kinfo_members", lambda sel, arg: None)
    assert darwin.unsupported_daemon_running() is False
