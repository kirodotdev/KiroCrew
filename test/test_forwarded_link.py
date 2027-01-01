"""A sign-in link opened through a port forward, and the ``ssh`` line printed for it."""

from __future__ import annotations

import shlex

import pytest

from kiro_crew.dashboard import urls as urls_mod
from kiro_crew.pod.link import print_forward_hint


class TestForwardedLink:
    """A forwarded link reaches only the forward: both families, or ssh exits."""

    _MOD = "kiro_crew.dashboard.urls"

    @pytest.mark.parametrize(
        ("host", "target"),
        [("localhost", "127.0.0.1"), ("127.0.0.1", "127.0.0.1"), ("[::1]", "[::1]")],
    )
    def test_ssh_holds_both_families_or_exits(self, monkeypatch, host, target) -> None:
        monkeypatch.setattr(f"{self._MOD}.login_link_host", lambda _h, _p: host)
        words = shlex.split(urls_mod.ssh_forward_args(5476))
        assert words == [
            "-o",
            "ExitOnForwardFailure=yes",
            "-L",
            f"127.0.0.1:5476:{target}:5476",
            "-L",
            f"[::1]:5476:{target}:5476",
        ]

    @pytest.mark.parametrize(
        ("image", "found"), [("ssm-session-worker.exe", True), ("cmd.exe", False)]
    )
    def test_a_windows_session_manager_shell_is_detected(self, monkeypatch, image, found) -> None:
        from kiro_crew import platform_compat

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(urls_mod.os, "getpid", lambda: 100)
        monkeypatch.setattr(platform_compat, "_windows_process_parent_map", lambda: {100: 50})
        monkeypatch.setattr(
            platform_compat, "process_image_name", lambda pid: image if pid == 50 else "kc.exe"
        )
        assert urls_mod.is_ssm_session() is found

    @pytest.mark.parametrize(
        ("ssm", "ssh", "expected"),
        [
            (True, False, "127.0.0.1"),
            (True, True, "localhost"),
            (False, True, "localhost"),
            (False, False, "localhost"),
        ],
    )
    def test_a_link_for_a_session_manager_forward_names_ipv4(
        self, monkeypatch, ssm, ssh, expected
    ) -> None:
        monkeypatch.setattr(f"{self._MOD}.is_ssm_session", lambda: ssm)
        monkeypatch.setattr(f"{self._MOD}.is_ssh_session", lambda: ssh)
        monkeypatch.setattr(f"{self._MOD}.login_link_host", lambda h, _p: h)
        assert urls_mod.printed_link_host("localhost", 5476) == expected

    def test_a_configured_localhost_url_still_names_ipv4_over_session_manager(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(f"{self._MOD}.is_ssm_session", lambda: True)
        monkeypatch.setattr(f"{self._MOD}.is_ssh_session", lambda: False)
        monkeypatch.setattr(f"{self._MOD}.machine_hostname", lambda: "localhost")
        monkeypatch.setattr(f"{self._MOD}.devspaces_proxy_url", lambda _port: None)
        monkeypatch.setattr(f"{self._MOD}.login_link_host", lambda h, _p: h)
        text = "\n".join(
            urls_mod.format_dashboard_urls(
                "http://localhost:5476/crew?token=t", port=5476, has_custom_host=True
            )
        )
        assert "http://127.0.0.1:5476/crew?token=t" in text
        assert "localhost" not in text

    @pytest.mark.parametrize(
        "url", ["https://localhost:5476/crew?token=t", "http://localhost:8443/crew?token=t"]
    )
    def test_a_url_the_printed_forward_does_not_carry_is_kept(self, monkeypatch, url) -> None:
        monkeypatch.setattr(f"{self._MOD}.is_ssm_session", lambda: True)
        monkeypatch.setattr(f"{self._MOD}.is_ssh_session", lambda: False)
        monkeypatch.setattr(f"{self._MOD}.devspaces_proxy_url", lambda _port: None)
        monkeypatch.setattr(f"{self._MOD}.login_link_host", lambda h, _p: h)
        text = "\n".join(urls_mod.format_dashboard_urls(url, port=5476, has_custom_host=True))
        assert url in text

    @pytest.mark.parametrize(
        ("url", "port", "custom", "expected"),
        [
            ("http://localhost/crew?token=t", 80, True, "http://127.0.0.1:80/crew?token=t"),
            ("http://localhost:notaport?token=t", 5476, False, "http://127.0.0.1:5476?token=t"),
        ],
    )
    def test_the_configured_port_is_read_safely(
        self, monkeypatch, url, port, custom, expected
    ) -> None:
        monkeypatch.setattr(f"{self._MOD}.is_ssm_session", lambda: True)
        monkeypatch.setattr(f"{self._MOD}.is_ssh_session", lambda: False)
        monkeypatch.setattr(f"{self._MOD}.devspaces_proxy_url", lambda _port: None)
        monkeypatch.setattr(f"{self._MOD}.machine_hostname", lambda: "localhost")
        monkeypatch.setattr(f"{self._MOD}.login_link_host", lambda h, _p: h)
        lines = urls_mod.format_dashboard_urls(url, port=port, has_custom_host=custom)
        assert f"           {expected}" in lines

    @pytest.mark.parametrize("remote", [True, False])
    def test_pod_up_prints_the_forward_only_on_a_remote_shell(
        self, monkeypatch, capsys, remote
    ) -> None:
        monkeypatch.setattr(f"{self._MOD}.is_ssh_session", lambda: remote)
        monkeypatch.setattr(f"{self._MOD}.ssh_server_address", lambda: None)
        monkeypatch.setattr(f"{self._MOD}.login_link_host", lambda h, _p: h)
        print_forward_hint(7462)
        out = capsys.readouterr().out
        assert ("ExitOnForwardFailure=yes" in out) is remote
        assert ('"[::1]:7462:127.0.0.1:7462"' in out) is remote
