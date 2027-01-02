"""Per-platform wheels that carry the pinned KAS engine, and the engine guarantee.

What these pin: the engine inside the installed package is asked first and wins over
the data home only for the pinned version; ``install_pinned`` downloads nothing when
the package has it; the builder writes a platform wheel whose RECORD, tag and exec
bits pip accepts and the gate refuses a wheel without the engine; the gateway start
installs a missing engine and never raises; and the platform tag lists in the
builder, the update, ``cli.sh`` and the two workflows stay one list. The Rust Slack
channel server ships in the wheel only with its crate notices, and a crate with no
license file fails the notices build.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import time
import zipfile
from email.parser import Parser
from pathlib import Path

import pytest
import yaml

from kiro_crew.acp import kas_bundle, kas_engine_install, kas_engine_startup
from kiro_crew.acp.kas_pin import KAS_PIN_AL2_VERSION, KAS_PIN_VERSION
from kiro_crew.platform import wheel_engine_platform

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX exec bits")

_REPO = Path(__file__).resolve().parents[1]


def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "kas_platform_wheel", _REPO / "scripts" / "kas_platform_wheel.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("kas_platform_wheel", module)
    spec.loader.exec_module(module)
    return module


def _engine_tree(
    root: Path, version: str = KAS_PIN_VERSION, *, node_key: str = "linux-x64"
) -> Path:
    """A minimal engine tree at *root*/<version>/ that ``_read_installed`` accepts."""
    home = root / version
    server = home / "bundle" / "node_modules" / "@kiro" / "agent" / "dist" / "server"
    server.mkdir(parents=True)
    (server / "acp-server.js").write_text("// engine\n", encoding="utf-8")
    node = home / "node" / f"node-v22.23.4-{node_key}" / "bin" / "node"
    node.parent.mkdir(parents=True)
    node.write_text("#!/bin/sh\necho v22.23.4\n", encoding="utf-8")
    node.chmod(0o755)
    record = {
        "version": version,
        "package": "@kiro/agent",
        "platform": node_key,
        "node_key": node_key,
        "node_version": "22.23.4",
        "engine_sha256": "e" * 64,
        "node_sha256": "f" * 64,
        "acp_server": server.joinpath("acp-server.js").relative_to(home).as_posix(),
        "node_bin": node.relative_to(home).as_posix(),
    }
    (home / kas_bundle.KAS_BUNDLE_INSTALL_RECORD_NAME).write_text(json.dumps(record), "utf-8")
    return home


@pytest.fixture
def roots(tmp_path, monkeypatch):
    packaged = tmp_path / "pkg"
    home = tmp_path / "home"
    monkeypatch.setattr(kas_bundle, "packaged_kas_root", lambda: packaged)
    monkeypatch.setattr(kas_bundle, "kas_engines_root", lambda home_=None: home)
    monkeypatch.setattr(kas_bundle, "bundled_kas_root", lambda: None)
    return packaged, home


class TestLookupOrder:
    def test_the_engine_inside_the_package_is_asked_first(self, roots):
        packaged, home = roots
        _engine_tree(packaged)
        _engine_tree(home)
        found = kas_bundle.installed_bundle()
        assert found is not None and found.packaged and found.root == packaged / KAS_PIN_VERSION

    def test_without_one_the_data_home_answers(self, roots):
        _packaged, home = roots
        _engine_tree(home)
        found = kas_bundle.installed_bundle()
        assert found is not None and not found.packaged and found.root == home / KAS_PIN_VERSION

    def test_a_version_override_is_never_the_packaged_pin(self, roots):
        packaged, home = roots
        _engine_tree(packaged)
        _engine_tree(home, "0.0.1-test")
        found = kas_bundle.installed_bundle(version="0.0.1-test")
        assert found is not None and found.root == home / "0.0.1-test"

    def test_install_pinned_downloads_nothing_when_the_package_has_it(self, roots, monkeypatch):
        packaged, _home = roots
        _engine_tree(packaged)
        monkeypatch.setattr(
            kas_bundle, "fetch_manifest", lambda *a, **k: pytest.fail("fetched a packaged engine")
        )
        assert kas_bundle.install_pinned("https://kas.test").packaged

    def test_the_harness_knows_the_packaged_node_is_crews_engine(self, roots):
        """The spawn env (system CA, owned endpoint, deferred MCPs) is the bundle's
        for a packaged engine too: one root list feeds the lookup and the check."""
        from kiro_crew.acp.harness.kas import _runs_crew_engine_bundle

        packaged, _home = roots
        _engine_tree(packaged)
        found = kas_bundle.installed_bundle()
        assert found is not None and found.packaged
        assert _runs_crew_engine_bundle(str(found.node_bin))
        assert not _runs_crew_engine_bundle(str(packaged.parent / "kiro-cli"))

    def test_the_package_root_is_inside_the_sealed_install_tree(self):
        """``sandbox_tiers`` seals the ``kiro_crew`` package directory read-only; the
        packaged engine is under it, so no new seal is needed."""
        import kiro_crew

        root = kas_bundle.packaged_kas_root()
        assert root.parent == Path(kiro_crew.__file__).resolve().parent


class TestStartupInstall:
    def test_a_missing_engine_is_installed_at_start(self, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **_k: None)
        monkeypatch.setattr(
            kas_engine_install,
            "install_pinned_engine",
            lambda base, *, caller: calls.append(caller),
        )
        kas_engine_startup.ensure_engine_at_startup()
        assert calls == ["startup"]

    def test_an_installed_engine_starts_nothing(self, monkeypatch):
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **_k: object())
        monkeypatch.setattr(
            kas_engine_install, "install_pinned_engine", lambda *a, **k: pytest.fail("installed")
        )
        kas_engine_startup.ensure_engine_at_startup()

    def test_a_start_with_only_the_packaged_engine_warns_of_nothing(self, roots, caplog):
        packaged, home = roots
        _engine_tree(packaged)
        assert not home.exists()
        kas_engine_startup.ensure_engine_at_startup()
        assert not [r for r in caplog.records if r.name == kas_bundle.logger.name]

    def test_a_start_with_an_engine_removes_downloads_that_were_cut_off(self, roots, monkeypatch):
        """A home whose engine now comes in the package never installs again, so the start
        is the only place left that can remove them."""
        packaged, home = roots
        _engine_tree(packaged)
        old = time.time() - 2 * 3600
        for name in (".staging-1.2.3-orphan", ".staging-1.2.3-live"):
            (home / name / "downloads").mkdir(parents=True)
        for entry in (".staging-1.2.3-orphan/downloads", ".staging-1.2.3-orphan"):
            os.utime(home / entry, (old, old))
        earlier = _engine_tree(home, version="0.1.0")
        monkeypatch.setattr(
            kas_engine_install, "install_pinned_engine", lambda *a, **k: pytest.fail("installed")
        )
        kas_engine_startup.ensure_engine_at_startup()
        assert not (home / ".staging-1.2.3-orphan").exists()
        assert (home / ".staging-1.2.3-live").is_dir()
        assert earlier.is_dir(), "an earlier engine can still be in use, or needed by a rollback"

    def test_a_failed_install_is_logged_loud_and_never_raises(self, monkeypatch, caplog):
        def fail(*_a, **_k):
            raise kas_bundle.KasBundleError("offline")

        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **_k: None)
        monkeypatch.setattr(kas_engine_install, "install_pinned_engine", fail)
        with caplog.at_level("ERROR", logger=kas_engine_startup.__name__):
            kas_engine_startup.ensure_engine_at_startup()
        assert "started without its KAS engine: offline" in caplog.text

    def test_a_build_that_skipped_the_engine_gets_it_at_start_or_a_loud_error(
        self, monkeypatch, caplog
    ):
        """What `kas install --if-in-use` leaves to the gateway inside an agent sandbox.

        The gateway's start installs the engine through the one installer; a failed
        download is an ERROR line plus the install state's error with the retry
        command, which the dashboard and the next KAS chat show. No quiet
        "engine not installed".
        """
        from kiro_crew import sandbox_launch_mark

        monkeypatch.delenv(sandbox_launch_mark.SANDBOX_MARKER, raising=False)
        monkeypatch.delenv(kas_engine_startup.SKIP_ENGINE_INSTALL_ENV, raising=False)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **_k: None)
        asked: list[str] = []

        def offline(base_url, *, on_progress=None):
            asked.append(base_url)
            raise kas_bundle.KasBundleError("connection refused")

        monkeypatch.setattr(kas_bundle, "install_pinned", offline)
        with caplog.at_level("ERROR", logger=kas_engine_startup.__name__):
            kas_engine_startup.ensure_engine_at_startup()
        assert len(asked) == 1
        assert "started without its KAS engine" in caplog.text
        error = kas_engine_install.install_snapshot()["error"]
        assert "connection refused" in error and "kirocrew kas install" in error

    def test_the_skip_knob_makes_the_startup_install_a_no_op(self, monkeypatch):
        monkeypatch.setenv(kas_engine_startup.SKIP_ENGINE_INSTALL_ENV, "1")
        monkeypatch.setattr(
            kas_bundle, "installed_bundle", lambda **_k: pytest.fail("looked up the engine")
        )
        kas_engine_startup.ensure_engine_at_startup()

    def test_a_version_override_is_not_installed_unattended(self, monkeypatch):
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **_k: None)
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "0.0.1-test")
        monkeypatch.setattr(
            kas_engine_install, "install_pinned_engine", lambda *a, **k: pytest.fail("installed")
        )
        kas_engine_startup.ensure_engine_at_startup()


#: The pure wheel's WHEEL as setuptools writes it: the headers, then a blank line.
_SETUPTOOLS_WHEEL = (
    "Wheel-Version: 1.0\nGenerator: setuptools (84.2.1)\nRoot-Is-Purelib: true\n"
    "Tag: py3-none-any\n\n"
)


def _pure_wheel(tmp_path: Path, version: str = "9.9.9") -> Path:
    wheel = tmp_path / f"kirocrew-{version}-py3-none-any.whl"
    dist = f"kirocrew-{version}.dist-info"
    with zipfile.ZipFile(wheel, "w") as zf:
        zf.writestr("kiro_crew/__init__.py", "")
        zf.writestr(f"{dist}/WHEEL", _SETUPTOOLS_WHEEL)
        zf.writestr(f"{dist}/RECORD", "")
    return wheel


def _pip_tags(wheel_meta: str) -> list[str]:
    """The tags `pip check` reads: a blank line ends the header block."""
    return Parser().parsestr(wheel_meta).get_all("Tag", [])


class TestBuilder:
    @pytest.fixture
    def builder(self, tmp_path, monkeypatch):
        module = _load_builder()

        def stage(dest, tag, base_url):
            home = _engine_tree(dest, module.tag_pin(tag), node_key="linux-x64")
            return kas_bundle.installed_bundle(root=dest, version=home.name)

        monkeypatch.setattr(module, "stage_engine", stage)
        monkeypatch.setattr(
            module,
            "_pinned_digests",
            lambda base, system, machine, pin: ("e" * 64, "f" * 64, "linux-x64"),
        )
        return module

    def test_the_platform_wheel_carries_the_engine_pip_can_install(self, builder, tmp_path):
        out = builder.build(_pure_wheel(tmp_path), "manylinux_2_28_x86_64", tmp_path, "https://k")
        assert out.name == "kirocrew-9.9.9-py3-none-manylinux_2_28_x86_64.whl"
        with zipfile.ZipFile(out) as zf:
            wheel_meta = zf.read("kirocrew-9.9.9.dist-info/WHEEL").decode()
            assert _pip_tags(wheel_meta) == ["py3-none-manylinux_2_28_x86_64"]
            assert wheel_meta == (
                "Wheel-Version: 1.0\nGenerator: setuptools (84.2.1)\nRoot-Is-Purelib: true\n"
                "Tag: py3-none-manylinux_2_28_x86_64\n"
            )
            record = zf.read("kirocrew-9.9.9.dist-info/RECORD").decode().splitlines()
            for line in record:
                name, digest, size = line.rsplit(",", 2)
                if not digest:
                    continue
                data = zf.read(name)
                want = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
                assert digest == "sha256=" + want.decode() and int(size) == len(data)
            node = next(n for n in zf.namelist() if n.endswith("/bin/node"))
            assert node.startswith(f"kiro_crew/_kas_engine/{KAS_PIN_VERSION}/")
            assert (zf.getinfo(node).external_attr >> 16) & stat.S_IXUSR
        assert "KAS" in builder.verify_wheel(out, "https://k")

    def test_the_al2_wheel_carries_the_al2_pin_and_is_checked_against_it(
        self, builder, tmp_path, monkeypatch
    ):
        asked = []

        def digests(base, system, machine, pin):
            asked.append(pin)
            return ("e" * 64, "f" * 64, "linux-x64")

        monkeypatch.setattr(builder, "_pinned_digests", digests)
        out = builder.build(_pure_wheel(tmp_path), "manylinux_2_26_x86_64", tmp_path, "https://k")
        assert out.name == "kirocrew-9.9.9-py3-none-manylinux_2_26_x86_64.whl"
        with zipfile.ZipFile(out) as zf:
            node = next(n for n in zf.namelist() if n.endswith("/bin/node"))
            assert node.startswith(f"kiro_crew/_kas_engine/{KAS_PIN_AL2_VERSION}/")
        assert KAS_PIN_AL2_VERSION in builder.verify_wheel(out, "https://k")
        assert asked == [KAS_PIN_AL2_VERSION]
        # A normal-pin engine under the AL2 wheel's name is refused: the pin is the tag's.
        normal = tmp_path / "normal"
        normal.mkdir()
        wrong = builder.build(_pure_wheel(normal), "manylinux_2_28_x86_64", normal, "https://k")
        renamed = normal / out.name
        with zipfile.ZipFile(wrong) as src, zipfile.ZipFile(renamed, "w") as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename.endswith(".dist-info/WHEEL"):
                    data = data.replace(b"manylinux_2_28", b"manylinux_2_26")
                dst.writestr(info, data)
        with pytest.raises(builder.GateError, match="carries no KAS"):
            builder.verify_wheel(renamed, "https://k")

    def test_the_gate_checks_every_other_file_against_the_pure_wheel(self, builder, tmp_path):
        pure = _pure_wheel(tmp_path)
        out = builder.build(pure, "manylinux_2_28_x86_64", tmp_path, "https://k")
        assert "KAS" in builder.verify_wheel(out, "https://k", pure=pure)
        changed = tmp_path / "changed"
        changed.mkdir()
        other = changed / pure.name
        with zipfile.ZipFile(pure) as src, zipfile.ZipFile(other, "w") as dst:
            for info in src.infolist():
                data = src.read(info)
                dst.writestr(
                    info, b"# changed\n" if info.filename.endswith("__init__.py") else data
                )
        with pytest.raises(builder.GateError, match="differs from the pure wheel"):
            builder.verify_wheel(out, "https://k", pure=other)

    def test_the_gate_refuses_a_tag_pip_does_not_read(self, builder, tmp_path):
        """A Tag after the blank line is body text: pip reads no tag and calls the
        wheel unsupported, so the gate must refuse it too."""
        out = builder.build(_pure_wheel(tmp_path), "manylinux_2_28_x86_64", tmp_path, "https://k")
        broken = tmp_path / "broken" / out.name
        broken.parent.mkdir()
        wheel_name = "kirocrew-9.9.9.dist-info/WHEEL"
        with zipfile.ZipFile(out) as src, zipfile.ZipFile(broken, "w") as dst:
            for info in src.infolist():
                data = src.read(info)
                if info.filename == wheel_name:
                    data = (
                        b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\n\n"
                        b"Tag: py3-none-manylinux_2_28_x86_64\n"
                    )
                dst.writestr(info, data)
        with pytest.raises(builder.GateError, match="WHEEL metadata tags are"):
            builder.verify_wheel(broken, "https://k")

    def test_the_gate_refuses_a_wheel_without_the_engine(self, builder, tmp_path):
        bare = tmp_path / "kirocrew-9.9.9-py3-none-manylinux_2_28_x86_64.whl"
        _pure_wheel(tmp_path).rename(bare)
        with pytest.raises(builder.GateError, match="carries no KAS"):
            builder.verify_wheel(bare, "https://k")

    def test_the_gate_refuses_another_node_than_the_tag_needs(self, builder, tmp_path, monkeypatch):
        out = builder.build(_pure_wheel(tmp_path), "manylinux_2_28_x86_64", tmp_path, "https://k")
        monkeypatch.setattr(
            builder, "_pinned_digests", lambda *a: ("e" * 64, "f" * 64, "linux-arm64")
        )
        with pytest.raises(builder.GateError, match="Node is"):
            builder.verify_wheel(out, "https://k")

    def test_the_slack_server_binary_ships_with_its_notices(self, builder, tmp_path):
        binary = tmp_path / "kirocrew-channel-slack"
        binary.write_bytes(b"\x7fELF binary")
        notices = tmp_path / "THIRD-PARTY-NOTICES.txt"
        notices.write_text("crate notices\n", encoding="utf-8")
        pure = _pure_wheel(tmp_path)
        (tmp_path / "out").mkdir()
        (tmp_path / "plain").mkdir()
        out = builder.build(
            pure, "manylinux_2_28_x86_64", tmp_path / "out", "https://k", binary, notices
        )
        with zipfile.ZipFile(out) as zf:
            info = zf.getinfo(builder.CHANNEL_SLACK_BIN)
            assert zf.read(info) == b"\x7fELF binary"
            assert (info.external_attr >> 16) & stat.S_IXUSR
            assert zf.read(builder.CHANNEL_SLACK_NOTICES) == b"crate notices\n"
            record = zf.read("kirocrew-9.9.9.dist-info/RECORD").decode()
            assert builder.CHANNEL_SLACK_BIN in record and builder.CHANNEL_SLACK_NOTICES in record
        # The pure-wheel comparison skips the two added files; the gate needs both.
        assert "KAS" in builder.verify_wheel(out, "https://k", pure=pure, channel_slack_bin=True)
        plain = builder.build(pure, "manylinux_2_28_x86_64", tmp_path / "plain", "https://k")
        with pytest.raises(builder.GateError, match="carries no kirocrew_channel_slack/bin"):
            builder.verify_wheel(plain, "https://k", channel_slack_bin=True)

    def test_the_slack_server_binary_needs_its_notices(self, builder, tmp_path):
        binary = tmp_path / "kirocrew-channel-slack"
        binary.write_bytes(b"x")
        with pytest.raises(builder.GateError, match="go together"):
            builder.build(
                _pure_wheel(tmp_path), "manylinux_2_28_x86_64", tmp_path, "https://k", binary
            )

    def test_a_link_out_of_the_engine_tree_is_refused(self, builder, tmp_path):
        tree = tmp_path / "tree"
        tree.mkdir()
        (tmp_path / "outside").write_text("x", encoding="utf-8")
        (tree / "link").symlink_to(tmp_path / "outside")
        with pytest.raises(builder.GateError, match="links outside"):
            builder._flatten_links(tree)


class TestHostTag:
    @pytest.mark.parametrize(
        ("system", "machine", "glibc", "mac", "tag"),
        [
            ("Linux", "x86_64", (2, 35), "", "manylinux_2_28_x86_64"),
            ("Linux", "aarch64", (2, 28), "", "manylinux_2_28_aarch64"),
            ("Linux", "x86_64", (2, 28), "", "manylinux_2_28_x86_64"),
            ("Linux", "x86_64", (2, 27), "", "manylinux_2_26_x86_64"),
            ("Linux", "x86_64", (2, 26), "", "manylinux_2_26_x86_64"),
            ("Linux", "x86_64", (2, 25), "", None),
            ("Linux", "aarch64", (2, 26), "", None),
            ("Linux", "x86_64", None, "", None),
            ("Darwin", "arm64", None, "14.5", "macosx_11_0_arm64"),
            ("Darwin", "x86_64", None, "11.0", "macosx_11_0_x86_64"),
            ("Darwin", "x86_64", None, "10.15.7", None),
            ("Darwin", "x86_64", None, "", None),
            ("Windows", "AMD64", None, "", None),
            ("Linux", "riscv64", (2, 39), "", None),
        ],
    )
    def test_the_host_tag(self, monkeypatch, system, machine, glibc, mac, tag):
        from kiro_crew import constants

        monkeypatch.setattr(constants, "_host_glibc_version", lambda: glibc)
        assert wheel_engine_platform.host_wheel_tag(system, machine, mac) == tag


def test_every_list_of_platform_tags_is_the_same_list():
    """The builder, the update, cli.sh and both workflows name the same wheels."""
    builder = set(_load_builder().PLATFORM_TAGS)
    assert builder == set(wheel_engine_platform.PLATFORM_WHEEL_TAGS)
    build_yml = (_REPO / ".github/workflows/build-platform-wheels.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"- tag: (\S+)", build_yml)) == builder
    publish_yml = (_REPO / ".github/workflows/publish-cli.yml").read_text(encoding="utf-8")
    want = re.search(r'WANT="([^"]+)"', publish_yml)
    assert want is not None and set(want.group(1).split()) == builder
    cli_sh = (_REPO / "cli.sh").read_text(encoding="utf-8")
    assert set(re.findall(r'"((?:manylinux|macosx)_[a-z0-9_]+)"', cli_sh)) == builder
    assert set(_load_signer().PLATFORM_WHEEL_TAGS) == builder


def test_every_platform_wheel_leg_runs_the_pip_check_the_update_runs():
    """The update refuses a venv `pip check` rejects, and pip install alone cannot
    see a misplaced WHEEL Tag, so each leg runs the same check on its installed
    wheel, in the venv it installed into, and a failure stops the leg."""
    build_yml = _REPO / ".github/workflows/build-platform-wheels.yml"
    steps = yaml.safe_load(build_yml.read_text(encoding="utf-8"))["jobs"]["build-platform-wheels"][
        "steps"
    ]
    runs = [step.get("run", "") for step in steps]
    install = next(
        i for i, run in enumerate(runs) if "--force-reinstall platform-dist/*.whl" in run
    )
    check = next(i for i, run in enumerate(runs) if "-m pip check" in run)
    assert check > install
    assert '"$RUNNER_TEMP/kc/bin/python" -I -m pip check' in runs[check]
    assert "set -euo pipefail" in runs[check]
    assert "if" not in steps[check] and "continue-on-error" not in steps[check]
    updater = (_REPO / "src/kiro_crew/platform/wheel_engine.py").read_text(encoding="utf-8")
    assert '"-I", "-m", "pip", "check"' in updater


def test_the_boot_path_calls_the_facade_the_test_floor_stubs():
    """``conftest_floor_services._no_engine_install_at_gateway_start`` stubs the facade
    attribute; a boot path that called the owner directly would download in tests."""
    for rel in (
        "src/kiro_crew/dashboard/server_runtime/start_around_tabs.py",
        "src/kiro_crew/dashboard/server_runtime/api_entrypoint.py",
    ):
        source = (_REPO / rel).read_text(encoding="utf-8")
        assert "_kas_bundle.ensure_engine_at_startup" in source, rel
        assert "kas_engine_startup" not in source, rel


def _load_signer():
    spec = importlib.util.spec_from_file_location(
        "cli_manifest_signer", _REPO / "packaging" / "signing" / "cli-manifest.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("kirocrew-9.9.9-py3-none-any.whl", True),
        ("kirocrew-9.9.9-py3-none-manylinux_2_28_x86_64.whl", True),
        ("kirocrew-9.9.9-py3-none-win_amd64.whl", False),
        ("kirocrew_lts-9.9.9-py3-none-any.whl", False),
    ],
)
def test_the_signer_accepts_exactly_the_published_wheel_names(name, ok):
    signer = _load_signer()
    payload = {
        "algorithm": signer.ALGORITHM,
        "channel": "stable",
        "key_id": "sha256:" + "a" * 64,
        "pub_date": "2026-01-01T00:00:00Z",
        "python_requires": ">=3.12",
        "schema": signer.SCHEMA,
        "sha256": "b" * 64,
        "version": "9.9.9",
        "wheel_url": f"https://download.test/cli/stable/9.9.9/{name}",
    }
    if ok:
        assert signer._validate_signed_payload(payload)["wheel_url"].endswith(name)
    else:
        with pytest.raises(signer.ManifestError):
            signer._validate_signed_payload(payload)


def _load_slack_notices():
    spec = importlib.util.spec_from_file_location(
        "slack_rs_notices", _REPO / "packaging" / "slack_rs_notices.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _crate(tmp_path: Path, name: str, files: dict[str, str]) -> dict:
    root = tmp_path / f"{name}-1.0.0"
    root.mkdir()
    (root / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    for file_name, text in files.items():
        (root / file_name).write_text(text, encoding="utf-8")
    return {
        "id": name,
        "name": name,
        "version": "1.0.0",
        "license": "MIT",
        "manifest_path": str(root / "Cargo.toml"),
    }


def _metadata(*crates: dict) -> dict:
    root = {"id": "self", "name": "self", "version": "0.1.0", "manifest_path": "/x/Cargo.toml"}
    return {
        "packages": [root, *crates],
        "resolve": {"root": "self", "nodes": [{"id": c["id"]} for c in (root, *crates)]},
    }


class TestSlackServerNotices:
    def test_each_crate_is_listed_and_a_shared_text_is_written_once(self, tmp_path):
        notices = _load_slack_notices()
        mit = "MIT License\n\nPermission is hereby granted..."
        text = notices.render(
            _metadata(
                _crate(tmp_path, "alpha", {"LICENSE-MIT": mit, "NOTICE": "alpha notice"}),
                _crate(tmp_path, "beta", {"LICENSE": mit}),
            )
        )
        assert "- alpha 1.0.0 -- MIT" in text and "- beta 1.0.0 -- MIT" in text
        assert "self 0.1.0" not in text, "the server's own crate is not a third party"
        assert text.count("Permission is hereby granted") == 1
        assert "alpha 1.0.0 (LICENSE-MIT); beta 1.0.0 (LICENSE)" in text
        assert "alpha notice" in text

    def test_a_crate_with_no_license_file_fails_the_build(self, tmp_path):
        notices = _load_slack_notices()
        meta = _metadata(
            _crate(tmp_path, "alpha", {"LICENSE": "MIT"}),
            _crate(tmp_path, "gamma", {"NOTICE": "a notice is not a license"}),
        )
        with pytest.raises(SystemExit, match="crates with no license file: gamma 1.0.0"):
            notices.render(meta)
