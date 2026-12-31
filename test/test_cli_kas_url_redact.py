"""``kirocrew kas install`` and ``kas status`` print the mirror url as scheme and host.

A private mirror can carry a credential in its userinfo, its path or its query.
The installer's error paths already print the url through
``asset_downloader.redact_url``; the "Fetching manifest" line and the
``manifest base:`` status line do the same, so none of the three slots reaches
the terminal. What stays visible: the scheme and host (a plain mirror and the
default one read as before), the installed version and paths, and the full url
the installer is handed and the config keeps.
"""

from __future__ import annotations

import argparse
import secrets
from types import SimpleNamespace

import pytest

from kiro_crew import cli_kas
from kiro_crew.acp import kas_bundle as acp_kas_bundle
from kiro_crew.agent_sdk import kas_bundle
from kiro_crew.config.sections_agent_fields import (
    KAS_BUNDLE_DEFAULT_URL,
    coerce_kas_bundle_url,
)

_PIN = cli_kas.KAS_PIN_VERSION


def _marker(slot: str) -> str:
    return f"{slot}{secrets.token_hex(12)}"


@pytest.fixture
def slots():
    """One distinct dummy value per url slot, so each assertion names its slot."""
    return SimpleNamespace(
        user=_marker("usr"), password=_marker("pw"), path=_marker("pth"), query=_marker("sig")
    )


@pytest.fixture
def secret_url(slots):
    return (
        f"https://{slots.user}:{slots.password}@mirror.example.invalid:8443"
        f"/{slots.path}/base?sig={slots.query}"
    )


@pytest.fixture(autouse=True)
def _normal_host_pin(_floor_monkeypatch):
    from kiro_crew.acp import kas_pin

    _floor_monkeypatch.setattr(cli_kas, "host_pin_version", lambda: _PIN)
    _floor_monkeypatch.setattr(kas_pin, "host_pin_version", lambda *a, **k: _PIN)


@pytest.fixture
def cfg(monkeypatch):
    agent = SimpleNamespace(kas_bundle=False, kas_bundle_url=KAS_BUNDLE_DEFAULT_URL)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: SimpleNamespace(agent=agent)),
    )
    return agent


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(kas_bundle, "host_platform_key", lambda *a: "linux-x64")
    monkeypatch.setattr(kas_bundle, "host_node_key", lambda *a: "linux-x64")
    monkeypatch.setattr(kas_bundle, "require_loadable_host", lambda: None)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)


def _installed(root, version: str = _PIN) -> kas_bundle.InstalledKasBundle:
    return kas_bundle.InstalledKasBundle(
        version=version,
        node_version="22.23.3",
        root=root / version,
        node_bin=root / version / "node" / "bin" / "node",
        acp_server=root / version / "bundle" / "acp-server.js",
    )


def _manifest_doc(version: str = _PIN) -> dict:
    return {
        "version": version,
        "package": "@kiro/agent",
        "platforms": {"linux-x64": {"file": "kas-linux-x64.tar.xz", "sha256": "0" * 64, "size": 1}},
        "node": {
            "version": "22.23.3",
            "builds": {
                "linux-x64": {
                    "file": "node-v22.23.3-linux-x64.tar.xz",
                    "sha256": "1" * 64,
                    "size": 1,
                }
            },
        },
    }


def _install_args(**over) -> argparse.Namespace:
    base = {
        "kas_action": "install",
        "from_dir": None,
        "version": None,
        "url": None,
        "unpinned": False,
        "force": True,
    }
    base.update(over)
    return argparse.Namespace(**base)


def _assert_no_slot(text: str, slots) -> None:
    for name, value in vars(slots).items():
        assert value not in text, f"the {name} slot of the mirror url was printed"


def _stub_install(monkeypatch, seen: dict) -> None:
    def fake_fetch(base, *, version, sha256):
        seen["base"] = base
        raise kas_bundle.KasBundleError("stop after the fetching line")

    monkeypatch.setattr(kas_bundle, "fetch_manifest", fake_fetch)


class TestInstall:
    def test_url_flag_prints_scheme_and_host_only(
        self, cfg, host, slots, secret_url, tmp_path, monkeypatch, capsys
    ):
        seen: dict = {}
        _stub_install(monkeypatch, seen)
        assert cli_kas.kas_cmd(_install_args(url=secret_url)) == 1
        out = capsys.readouterr()
        _assert_no_slot(out.out + out.err, slots)
        assert f"Fetching manifest for KAS {_PIN} from https://mirror.example.invalid:8443 ..." in (
            out.out
        )
        # The installer itself still gets the whole url.
        assert seen["base"] == secret_url

    def test_configured_mirror_prints_scheme_and_host_only(
        self, cfg, host, slots, secret_url, tmp_path, monkeypatch, capsys
    ):
        cfg.kas_bundle_url = secret_url
        seen: dict = {}
        _stub_install(monkeypatch, seen)
        assert cli_kas.kas_cmd(_install_args()) == 1
        out = capsys.readouterr()
        _assert_no_slot(out.out + out.err, slots)
        assert "from https://mirror.example.invalid:8443 ..." in out.out
        assert seen["base"] == secret_url
        assert cfg.kas_bundle_url == secret_url

    def test_default_mirror_still_prints_its_scheme_and_host(
        self, cfg, host, tmp_path, monkeypatch, capsys
    ):
        _stub_install(monkeypatch, {})
        cli_kas.kas_cmd(_install_args())
        assert f"Fetching manifest for KAS {_PIN} from {KAS_BUNDLE_DEFAULT_URL} ..." in (
            capsys.readouterr().out
        )

    def test_a_download_error_names_the_host_and_no_slot(
        self, cfg, host, slots, secret_url, monkeypatch, capsys
    ):
        """The real fetch runs; only the socket is refused."""

        class _Refusing:
            def open(self, url, timeout=None):
                raise ConnectionRefusedError(111, "Connection refused")

        monkeypatch.setattr(acp_kas_bundle.asset_downloader, "build_opener", lambda: _Refusing())
        assert cli_kas.kas_cmd(_install_args(url=secret_url)) == 1
        out = capsys.readouterr()
        _assert_no_slot(out.out + out.err, slots)
        assert "could not download the KAS engine from https://mirror.example.invalid:8443" in (
            out.err
        )

    def test_a_successful_install_still_reports_version_and_paths(
        self, cfg, host, slots, secret_url, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr(
            kas_bundle,
            "fetch_manifest",
            lambda base, **k: (kas_bundle.parse_manifest(_manifest_doc()), f"{base}/m.json"),
        )
        monkeypatch.setattr(kas_bundle, "install_bundle", lambda m, **k: _installed(tmp_path))
        assert cli_kas.kas_cmd(_install_args(url=secret_url, force=False)) == 0
        out = capsys.readouterr().out
        _assert_no_slot(out, slots)
        assert f"✅ KAS {_PIN} installed at {tmp_path / _PIN}" in out
        assert f"   engine: {tmp_path / _PIN / 'bundle' / 'acp-server.js'}" in out


class TestStatus:
    def _run(self, capsys) -> str:
        cli_kas.kas_cmd(argparse.Namespace(kas_action="status"))
        return capsys.readouterr().out

    @pytest.fixture
    def on_disk(self, tmp_path, monkeypatch):
        monkeypatch.setattr(kas_bundle, "kas_engines_root", lambda: tmp_path)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: _installed(tmp_path))
        monkeypatch.setattr(kas_bundle, "installed_versions", lambda *, root: [_PIN])
        return tmp_path

    def test_manifest_base_is_scheme_and_host_only(self, cfg, on_disk, slots, secret_url, capsys):
        cfg.kas_bundle_url = secret_url
        out = self._run(capsys)
        _assert_no_slot(out, slots)
        assert "manifest base: https://mirror.example.invalid:8443\n" in out
        assert cfg.kas_bundle_url == secret_url

    @pytest.mark.parametrize(
        ("mirror", "expected"),
        [
            ("https://[2001:db8::1]:8443/x?sig=s", "https://[2001:db8::1]:8443"),
            ("https://u:p@[2001:db8::1]/x", "https://[2001:db8::1]"),
            ("https://mirror.example.com:8443/base?sig=s", "https://mirror.example.com:8443"),
            ("https://10.0.0.5/base", "https://10.0.0.5"),
        ],
    )
    def test_manifest_base_preserves_host_syntax(self, cfg, on_disk, capsys, mirror, expected):
        cfg.kas_bundle_url = mirror
        assert f"manifest base: {expected}" in self._run(capsys).splitlines()

    def test_status_still_names_the_default_mirror_version_and_paths(
        self, cfg, on_disk, monkeypatch, capsys
    ):
        monkeypatch.delenv(cli_kas.KAS_VERSION_OVERRIDE_ENV, raising=False)
        out = self._run(capsys)
        assert f"manifest base: {KAS_BUNDLE_DEFAULT_URL}\n" in out
        assert f"pinned:        KAS {_PIN}; runs {_PIN}" in out
        assert f"engines root:  {on_disk}" in out
        assert f"installed:     KAS {_PIN}, Node 22.23.3" in out
        assert f"  engine: {on_disk / _PIN / 'bundle' / 'acp-server.js'}" in out


def test_the_config_keeps_the_full_mirror_url(secret_url):
    assert coerce_kas_bundle_url(secret_url) == secret_url
