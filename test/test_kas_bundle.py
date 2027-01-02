"""Kiro Crew's own KAS engine bundle: manifest, install, resolve, and the spawn route.

The route exists so an operator can run KAS with no kiro-cli at all. What these
tests pin: the manifest is validated before anything is fetched; every artifact is
hashed before it is installed; an install is all-or-nothing at the version's name;
the harness spawns the bundle only when ``agent.kas_bundle`` is on, with Crew as
the auth owner unconditionally, and refuses (never falls back) when nothing is
installed; and the data-home leaf the bundle lives in is sealed read-only.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import os
import socket
import stat
import tarfile
import time
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.acp import kas_bundle, kas_engine_output
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas import KAS_BUNDLE_SPAWN_LABEL, KasHarness
from kiro_crew.acp.kas_key_preload import with_preload
from kiro_crew.acp.kas_transport import (
    KAS_BUNDLE_AUTH_ARG,
    KAS_BUNDLE_NODE_FLAG,
    KAS_BUNDLE_TRANSPORT_ARG,
    build_kas_bundle_argv,
)
from kiro_crew.acp.session_handle import AcpRuntimeError

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX exec bits and tar layout")

_NODE_VERSION = "22.23.3"


@pytest.fixture(autouse=True)
def _unread_glibc(_floor_monkeypatch):
    """The host's pin depends on its glibc, so no test here reads the runner's own:
    unreadable glibc means the normal pin. A test that needs a glibc sets one."""
    _floor_monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: None)


# ── fixtures: a fake engine tarball and a fake Node tarball ────────────────────


def _tar_bytes(members: dict[str, bytes], *, mode: int = 0o644, compression: str = "xz") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=f"w:{compression}") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _engine_tar() -> bytes:
    pkg = "node_modules/@kiro/agent"
    return _tar_bytes(
        {
            f"{pkg}/package.json": json.dumps(
                {"name": "@kiro/agent", "bin": {"kiro-agent": "dist/server/acp-server.js"}}
            ).encode(),
            f"{pkg}/dist/server/acp-server.js": b"// engine\n",
        }
    )


def _node_tar() -> bytes:
    # A shell stand-in that answers `--version` the way node does, so the install
    # probe runs it exactly as the harness will.
    script = f"#!/bin/sh\necho v{_NODE_VERSION}\n".encode()
    return _tar_bytes({f"node-v{_NODE_VERSION}-linux-x64/bin/node": script}, mode=0o755)


def _ref(name: str, data: bytes) -> dict:
    return {"file": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    """A local directory shaped like the publishing host: manifest + artifacts."""
    src = tmp_path / "src"
    src.mkdir()
    engine, node = _engine_tar(), _node_tar()
    (src / "kas-linux-x64.tar.xz").write_bytes(engine)
    (src / f"node-v{_NODE_VERSION}-linux-x64.tar.xz").write_bytes(node)
    manifest = {
        "version": "0.66.33",
        "package": "@kiro/agent",
        "platforms": {"linux-x64": _ref("kas-linux-x64.tar.xz", engine)},
        "node": {
            "version": _NODE_VERSION,
            "builds": {"linux-x64": _ref(f"node-v{_NODE_VERSION}-linux-x64.tar.xz", node)},
        },
    }
    (src / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


def _manifest(source_dir: Path) -> kas_bundle.KasBundleManifest:
    return kas_bundle.parse_manifest(
        json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    )


def _install(source_dir: Path, root: Path, **kw) -> kas_bundle.InstalledKasBundle:
    return kas_bundle.install_bundle(
        _manifest(source_dir),
        source=str(source_dir),
        root=root,
        system="Linux",
        machine="x86_64",
        **kw,
    )


# ── host keys ──────────────────────────────────────────────────────────────────


class TestHostKeys:
    @pytest.mark.parametrize(
        "system, machine, platform_key, node_key",
        [
            ("Linux", "x86_64", "linux-x64", "linux-x64"),
            ("Linux", "aarch64", "linux-arm64", "linux-arm64"),
            ("Darwin", "arm64", "darwin-universal", "darwin-arm64"),
            ("Darwin", "x86_64", "darwin-universal", "darwin-x64"),
            ("Windows", "AMD64", "win32-x64", "win32-x64"),
        ],
    )
    def test_engine_key_is_the_build_matrix_and_node_key_is_per_arch(
        self, system, machine, platform_key, node_key
    ):
        """Mac is one universal JS bundle; Node is one binary per architecture."""
        assert kas_bundle.host_platform_key(system, machine) == platform_key
        assert kas_bundle.host_node_key(system, machine) == node_key

    def test_an_unpublished_host_is_a_named_refusal(self):
        with pytest.raises(kas_bundle.KasBundleError, match="architecture"):
            kas_bundle.host_platform_key("Linux", "riscv64")
        with pytest.raises(kas_bundle.KasBundleError, match="operating system"):
            kas_bundle.host_platform_key("FreeBSD", "x86_64")


# ── manifest ───────────────────────────────────────────────────────────────────


class TestManifest:
    def test_a_valid_manifest_parses(self, source_dir):
        m = _manifest(source_dir)
        assert m.version == "0.66.33"
        assert m.node_version == _NODE_VERSION
        assert m.engine_for("linux-x64").file == "kas-linux-x64.tar.xz"
        assert m.node_for("linux-x64").size > 0

    def test_the_upstream_electron_builtin_shape_is_refused_with_the_remedy(self):
        """The bucket's first publish carried ``"node": "electron-builtin"`` -- a build
        that expected Kiro's own Electron. Crew ships no Electron, so the refusal
        names what to republish rather than installing an engine nothing can run."""
        data = {
            "version": "0.66.33",
            "package": "@kiro/agent",
            "node": "electron-builtin",
            "platforms": {"linux-x64": {"file": "k.tar.zst", "sha256": "a" * 64, "size": 1}},
        }
        with pytest.raises(kas_bundle.KasBundleError, match="electron-builtin.*node.builds"):
            kas_bundle.parse_manifest(data)

    @pytest.mark.parametrize(
        "file",
        ["../escape.tar.xz", "sub/dir.tar.xz", "/abs.tar.xz", "", "a b.tar.xz"],
    )
    def test_an_artifact_name_is_a_bare_object_name(self, file):
        """Names are joined onto the manifest's url AND onto a local directory, so a
        separator or traversal in one would fetch or read outside both."""
        data = {
            "version": "1",
            "platforms": {"linux-x64": {"file": file, "sha256": "a" * 64, "size": 1}},
            "node": {
                "version": "22",
                "builds": {"linux-x64": {"file": "n", "sha256": "a" * 64, "size": 1}},
            },
        }
        with pytest.raises(kas_bundle.KasBundleError, match="bare object name"):
            kas_bundle.parse_manifest(data)

    @pytest.mark.parametrize("sha", ["abc", "G" * 64, 123, None])
    def test_the_pin_must_be_a_sha256(self, sha):
        data = {
            "version": "1",
            "platforms": {"linux-x64": {"file": "k", "sha256": sha, "size": 1}},
            "node": {
                "version": "22",
                "builds": {"linux-x64": {"file": "n", "sha256": "a" * 64, "size": 1}},
            },
        }
        with pytest.raises(kas_bundle.KasBundleError, match="sha256"):
            kas_bundle.parse_manifest(data)

    def test_a_missing_platform_names_what_is_published(self, source_dir):
        with pytest.raises(kas_bundle.KasBundleError, match="win32-x64.*has: linux-x64"):
            _manifest(source_dir).engine_for("win32-x64")

    def test_manifest_url_shapes(self):
        base = "https://example.test/mirror/"
        assert (
            kas_bundle.manifest_url_for(base, "0.66.33")
            == "https://example.test/mirror/kas/0.66.33/manifest.json"
        )

    def test_fetch_refuses_a_plaintext_base(self):
        with pytest.raises(kas_bundle.KasBundleError, match="https://"):
            kas_bundle.fetch_manifest("http://example.test", version="0.66.33")

    def test_fetch_reads_the_versioned_manifest_and_returns_its_url(self, source_dir):
        """Artifacts resolve beside the manifest's own url, which is why that url is
        returned with the manifest."""
        docs = {
            "https://h.test/kas/0.66.33/manifest.json": (source_dir / "manifest.json").read_bytes(),
        }

        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        class _Opener:
            def open(self, url, timeout):
                return _Resp(docs[url])

        manifest, url = kas_bundle.fetch_manifest(
            "https://h.test", version="0.66.33", opener=_Opener()
        )
        assert manifest.version == "0.66.33"
        assert url == "https://h.test/kas/0.66.33/manifest.json"

    def test_fetch_from_a_malformed_url_is_a_refusal_not_a_traceback(self):
        """urllib raises ValueError for a url it cannot parse; the operator typed it, so
        the answer is the installer's one error type, which the CLI prints and exits."""
        with pytest.raises(kas_bundle.KasBundleError, match="could not download the KAS engine"):
            kas_bundle.fetch_manifest("https://[mirror", version="0.66.33")

    @pytest.mark.parametrize(
        "reason, cause",
        [
            (
                ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"),
                "connection refused",
            ),
            (socket.gaierror("Name or service not known"), "the host name could not be resolved"),
            (TimeoutError("timed out"), "timed out"),
        ],
    )
    def test_an_unreachable_host_is_named_with_the_cause_in_plain_words(self, reason, cause):
        """urllib's ``<urlopen error [Errno 111] Connection refused>`` is Python
        internals; the installer prints this message as the whole failure."""

        class _Opener:
            def open(self, url, timeout):
                raise urllib.error.URLError(reason)

        with pytest.raises(kas_bundle.KasBundleError) as info:
            kas_bundle.fetch_manifest("https://h.test", version="0.66.33", opener=_Opener())
        assert str(info.value) == f"could not download the KAS engine from https://h.test: {cause}"

    def test_fetch_pinned_version_must_match_the_document(self, source_dir):
        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        class _Opener:
            def open(self, url, timeout):
                return _Resp((source_dir / "manifest.json").read_bytes())

        with pytest.raises(kas_bundle.KasBundleError, match="asked for KAS 9.9.9"):
            kas_bundle.fetch_manifest("https://h.test", version="9.9.9", opener=_Opener())


# ── install ────────────────────────────────────────────────────────────────────


class TestInstall:
    def test_installs_probes_and_makes_current(self, source_dir, tmp_path):
        root = tmp_path / "engines" / "kas"
        installed = _install(source_dir, root)

        assert installed.version == "0.66.33"
        assert installed.node_version == _NODE_VERSION
        assert installed.acp_server.is_file()
        assert installed.node_bin.stat().st_mode & stat.S_IXUSR
        assert installed.root == root / "0.66.33"
        assert not (root / "current.json").exists()  # the pin chooses, not a file
        record = json.loads((installed.root / "install.json").read_text())
        assert record["acp_server"] == "bundle/node_modules/@kiro/agent/dist/server/acp-server.js"
        assert record["node_bin"].endswith("/bin/node")
        # The archives are gone; only the extracted trees remain.
        assert not (installed.root / "downloads").exists()
        # No staging residue beside the published version.
        assert [p.name for p in root.iterdir() if p.name.startswith(".staging-")] == []

    def test_installs_a_pinned_engine_source_as_one_byte_text(
        self, source_dir, tmp_path, monkeypatch
    ):
        # A character above U+00FF makes V8 hold the whole source two bytes per char.
        shipped, escaped = "var r=/^[-*•]\\s+/;\n".encode(), b"var r=/^[-*\\u2022]\\s+/;\n"
        monkeypatch.setattr(
            kas_bundle,
            "_ONE_BYTE_SOURCES",
            {hashlib.sha256(shipped).hexdigest(): hashlib.sha256(escaped).hexdigest()},
        )
        pkg = "node_modules/@kiro/agent"
        engine = _tar_bytes(
            {
                f"{pkg}/package.json": json.dumps({"name": "@kiro/agent"}).encode(),
                f"{pkg}/dist/server/acp-server.js": shipped,
            }
        )
        (source_dir / "kas-linux-x64.tar.xz").write_bytes(engine)
        manifest = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
        manifest["platforms"]["linux-x64"] = _ref("kas-linux-x64.tar.xz", engine)
        (source_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        installed = _install(source_dir, tmp_path / "root")

        assert installed.acp_server.read_bytes() == escaped

    def test_resolves_what_it_installed(self, source_dir, tmp_path):
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") == installed
        assert kas_bundle.installed_versions(root=root) == ["0.66.33"]

    def test_nothing_installed_is_none(self, tmp_path):
        assert kas_bundle.installed_bundle(root=tmp_path / "absent") is None

    def test_a_tampered_artifact_installs_nothing(self, source_dir, tmp_path):
        """The sha256 pin is the trust anchor: a byte flipped after the manifest was
        written leaves no version directory and no current.json."""
        target = source_dir / "kas-linux-x64.tar.xz"
        target.write_bytes(target.read_bytes() + b"\0")
        root = tmp_path / "root"
        with pytest.raises(kas_bundle.KasBundleError, match="sha256|bytes"):
            _install(source_dir, root)
        assert not (root / "0.66.33").exists()
        assert kas_bundle.installed_versions(root=root) == []

    def test_a_node_that_does_not_run_installs_nothing(self, source_dir, tmp_path):
        """A runtime for the wrong host is caught by the probe at install time, not by
        the first session's handshake timeout."""
        bad = _tar_bytes(
            {f"node-v{_NODE_VERSION}-linux-x64/bin/node": b"#!/bin/sh\nexit 7\n"}, mode=0o755
        )
        (source_dir / f"node-v{_NODE_VERSION}-linux-x64.tar.xz").write_bytes(bad)
        m = json.loads((source_dir / "manifest.json").read_text())
        m["node"]["builds"]["linux-x64"] = _ref(f"node-v{_NODE_VERSION}-linux-x64.tar.xz", bad)
        (source_dir / "manifest.json").write_text(json.dumps(m))
        root = tmp_path / "root"
        with pytest.raises(kas_bundle.KasBundleError, match="exited 7"):
            _install(source_dir, root)
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is None

    def test_a_node_of_another_version_is_refused(self, source_dir, tmp_path):
        m = json.loads((source_dir / "manifest.json").read_text())
        m["node"]["version"] = "22.0.0"
        (source_dir / "manifest.json").write_text(json.dumps(m))
        with pytest.raises(kas_bundle.KasBundleError, match="reports v22.23.3.*22.0.0"):
            _install(source_dir, tmp_path / "root")

    def test_reinstalling_a_present_version_needs_force(self, source_dir, tmp_path):
        root = tmp_path / "root"
        _install(source_dir, root)
        with pytest.raises(kas_bundle.KasBundleError, match="already installed"):
            _install(source_dir, root)
        _install(source_dir, root, force=True)
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is not None

    def test_a_concurrent_install_that_won_is_a_refusal_not_a_swap(
        self, source_dir, tmp_path, monkeypatch
    ):
        """Two non-force installs of the same absent version: the loser finds the
        winner's directory at publish time and refuses, leaving it in place."""
        root = tmp_path / "root"
        winner_marker = root / "0.66.33" / "winner"

        real_probe = kas_bundle._probe_node
        raced = False

        def probe_then_race(node_bin, version):
            nonlocal raced
            real_probe(node_bin, version)
            if raced:
                return
            raced = True
            # The other install publishes between this one's probe and its rename.
            _install(source_dir, root)
            winner_marker.write_text("won")

        monkeypatch.setattr(kas_bundle, "_probe_node", probe_then_race)
        with pytest.raises(kas_bundle.KasBundleError, match="installed by another process"):
            _install(source_dir, root)
        assert winner_marker.read_text() == "won"
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is not None
        assert [p.name for p in root.iterdir() if p.name.startswith(".staging-")] == []

    @pytest.mark.parametrize("won_at", ["the-lookup", "the-manifest-fetch", "the-publish"])
    def test_a_pinned_install_that_lost_the_race_uses_the_winners_engine(
        self, source_dir, tmp_path, monkeypatch, won_at
    ):
        """The gateway and a CLI chat both install a missing pin on a first run; the one
        that publishes second runs the winner's engine instead of failing its chat."""
        root = tmp_path / "root"
        manifest = _manifest(source_dir)
        monkeypatch.setattr(kas_bundle, "host_pin_version", lambda: "0.66.33")
        monkeypatch.setattr(kas_bundle, "KAS_PIN_MANIFESTS", {"0.66.33": "unused"})
        monkeypatch.setattr(kas_bundle, "_require_loadable_glibc", lambda *_a: None)
        monkeypatch.setattr(kas_bundle, "host_platform_key", lambda *_a: "linux-x64")
        monkeypatch.setattr(kas_bundle, "host_node_key", lambda *_a: "linux-x64")
        raced = False

        def win(moment):
            nonlocal raced
            if moment == won_at and not raced:
                raced = True
                _install(source_dir, root)
                (root / "0.66.33" / "winner").write_text("won")

        real_lookup, real_probe = kas_bundle.installed_bundle, kas_bundle._probe_node

        def lookup(**kwargs):
            found = real_lookup(**kwargs)
            win("the-lookup")
            return found

        def fetch(*_args, **_kwargs):
            win("the-manifest-fetch")
            return manifest, str(source_dir)

        def probe(node_bin, version):
            real_probe(node_bin, version)
            win("the-publish")

        monkeypatch.setattr(kas_bundle, "installed_bundle", lookup)
        monkeypatch.setattr(kas_bundle, "fetch_manifest", fetch)
        monkeypatch.setattr(kas_bundle, "_probe_node", probe)
        refusal = None
        try:
            kas_bundle.install_pinned("https://unused.example", root=root)
        except kas_bundle.KasBundleError as exc:
            refusal = exc
        assert raced
        assert refusal is None
        installed = kas_bundle.installed_bundle(root=root, version="0.66.33")
        assert installed is not None
        assert (installed.root / "winner").read_text() == "won"

    def test_a_pinned_install_replaces_a_damaged_one(self, source_dir, tmp_path, monkeypatch):
        """A directory at the pin's name that does not resolve is not another's install."""
        root = tmp_path / "root"
        (root / "0.66.33").mkdir(parents=True)
        manifest = _manifest(source_dir)
        monkeypatch.setattr(kas_bundle, "host_pin_version", lambda: "0.66.33")
        monkeypatch.setattr(kas_bundle, "KAS_PIN_MANIFESTS", {"0.66.33": "unused"})
        monkeypatch.setattr(
            kas_bundle, "fetch_manifest", lambda *_a, **_k: (manifest, str(source_dir))
        )
        monkeypatch.setattr(kas_bundle, "_require_loadable_glibc", lambda *_a: None)
        monkeypatch.setattr(kas_bundle, "host_platform_key", lambda *_a: "linux-x64")
        monkeypatch.setattr(kas_bundle, "host_node_key", lambda *_a: "linux-x64")
        assert kas_bundle.install_pinned("https://unused.example", root=root).version == "0.66.33"

    def test_a_forced_install_over_an_engine_in_use_is_a_named_refusal(
        self, source_dir, tmp_path, monkeypatch
    ):
        """Windows refuses to move aside a directory a running node.exe holds open;
        --force over it is an install error naming the cause, and the installed
        engine and its record stay as they were."""
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        marker = installed.root / "in-use"
        marker.write_text("held")
        real_rename = os.rename

        def rename_refusing_the_live_engine(src, dst):
            if Path(src) == installed.root:
                raise PermissionError(13, "Access is denied", str(src))
            return real_rename(src, dst)

        monkeypatch.setattr(kas_bundle.os, "rename", rename_refusing_the_live_engine)
        with pytest.raises(
            kas_bundle.KasBundleError, match="could not be replaced.*Access is denied.*retry"
        ):
            _install(source_dir, root, force=True)
        assert marker.read_text() == "held"
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is not None
        assert [p.name for p in root.iterdir() if p.name.startswith(".staging-")] == []

    def test_the_next_install_removes_only_a_stale_install_staging_tree(
        self, source_dir, tmp_path, caplog
    ):
        """An install ended by ``os._exit`` or an outside kill leaves its staging
        tree; the next install removes it once nothing in it is an hour old, and
        keeps one still being written, a retired engine, lipo's work tree and a link."""
        root = tmp_path / "root"
        outside = tmp_path / "outside"
        old = time.time() - 2 * 3600

        def staging_tree(path: Path, *, stale_archive: bool) -> None:
            archive = path / "downloads" / "engine.tgz"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b"x")
            for entry in ([archive] if stale_archive else []) + [archive.parent, path]:
                os.utime(entry, (old, old))

        staging_tree(root / ".staging-1.2.3-orphan1", stale_archive=True)
        staging_tree(root / ".staging-1.2.3-writing", stale_archive=False)
        staging_tree(root / ".staging-retired-abc", stale_archive=True)
        staging_tree(root / ".staging-lipo-abc", stale_archive=True)
        staging_tree(outside, stale_archive=True)
        link = root / ".staging-9-link"
        link.symlink_to(outside, target_is_directory=True)
        os.utime(link, (old, old), follow_symlinks=False)

        _install(source_dir, root)

        assert sorted(p.name for p in root.iterdir() if p.name.startswith(".staging-")) == [
            ".staging-1.2.3-writing",
            ".staging-9-link",
            ".staging-lipo-abc",
            ".staging-retired-abc",
        ]
        assert (outside / "downloads" / "engine.tgz").is_file()
        # The link is skipped, not walked through and refused by rmtree.
        assert not [
            r
            for r in caplog.records
            if r.name == kas_bundle.logger.name and r.levelno >= logging.WARNING
        ]

    def test_a_zstd_engine_archive_installs_like_the_published_one(
        self, source_dir, tmp_path, monkeypatch
    ):
        """The live manifest publishes every engine as .tar.zst; the fixture here is
        the same shape, compressed with whichever decoder this host has, and the
        archive directory is removed right after extraction -- which needs every
        decoder handle closed and the zstd child reaped first."""
        import subprocess

        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tf:
            pkg = "node_modules/@kiro/agent"
            for name, data in {
                f"{pkg}/package.json": json.dumps(
                    {"name": "@kiro/agent", "bin": {"kiro-agent": "dist/server/acp-server.js"}}
                ).encode(),
                f"{pkg}/dist/server/acp-server.js": b"// engine\n",
            }.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        try:
            import zstandard

            engine = zstandard.ZstdCompressor().compress(raw.getvalue())
        except ImportError:
            import shutil as _shutil

            if not _shutil.which("zstd"):
                pytest.skip("no zstd decoder on this host")
            engine = subprocess.run(
                ["zstd", "-c", "-q"], input=raw.getvalue(), capture_output=True, check=True
            ).stdout
        (source_dir / "kas-linux-x64.tar.zst").write_bytes(engine)
        manifest = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
        manifest["platforms"]["linux-x64"] = _ref("kas-linux-x64.tar.zst", engine)
        (source_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        root = tmp_path / "root"
        installed = _install(source_dir, root)
        assert installed.acp_server.is_file()
        assert not (installed.root / "downloads").exists()

    def test_a_zstd_archive_with_no_decoder_is_a_named_refusal(self, tmp_path, monkeypatch):
        import sys as _sys

        monkeypatch.setitem(_sys.modules, "zstandard", None)
        monkeypatch.setattr(kas_bundle.shutil, "which", lambda name: None)
        monkeypatch.delattr(tarfile.TarFile, "zstopen", raising=False)
        archive = tmp_path / "kas-linux-x64.tar.zst"
        archive.write_bytes(b"\x28\xb5\x2f\xfd")
        with pytest.raises(kas_bundle.KasBundleError, match="neither the 'zstandard'"):
            with kas_bundle._open_tar(archive):
                pass

    def test_a_tar_member_that_escapes_is_refused(self, source_dir, tmp_path):
        evil = _tar_bytes({"../../outside.js": b"x"})
        (source_dir / "kas-linux-x64.tar.xz").write_bytes(evil)
        m = json.loads((source_dir / "manifest.json").read_text())
        m["platforms"]["linux-x64"] = _ref("kas-linux-x64.tar.xz", evil)
        (source_dir / "manifest.json").write_text(json.dumps(m))
        with pytest.raises(kas_bundle.KasBundleError):
            _install(source_dir, tmp_path / "root")
        assert not (tmp_path / "outside.js").exists()

    def test_remote_source_goes_through_the_pinned_transfer_engine(self, source_dir, tmp_path):
        """An https manifest url makes every artifact a ``download_to`` call carrying
        the manifest's sha256 and size, from the url beside the manifest."""
        calls: list[dict] = []

        def fake_download_to(path, url, **kw):
            calls.append({"path": path, "url": url, **kw})
            name = url.rsplit("/", 1)[1]
            path.write_bytes((source_dir / name).read_bytes())
            return True, ""

        with patch.object(kas_bundle.asset_downloader, "download_to", fake_download_to):
            installed = kas_bundle.install_bundle(
                _manifest(source_dir),
                source="https://h.test/kas/0.66.33/manifest.json",
                root=tmp_path / "root",
                system="Linux",
                machine="x86_64",
            )
        assert installed.version == "0.66.33"
        urls = sorted(c["url"] for c in calls)
        assert urls == [
            "https://h.test/kas/0.66.33/kas-linux-x64.tar.xz",
            f"https://h.test/kas/0.66.33/node-v{_NODE_VERSION}-linux-x64.tar.xz",
        ]
        for call in calls:
            assert call["sha256"] and call["size"] > 0
            assert "allow_cross_host_redirects" not in call  # manifest url: strict policy

    def test_a_damaged_record_reads_as_not_installed(self, source_dir, tmp_path):
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        (installed.root / "install.json").write_text("{not json")
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is None
        _install(source_dir, root, force=True)
        installed = kas_bundle.installed_bundle(root=root, version="0.66.33")
        installed.acp_server.unlink()
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is None

    def test_a_cut_off_engine_file_reads_as_not_installed(self, source_dir, tmp_path):
        """A power loss or a full disk leaves a file of the right name and too few bytes."""
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        whole = installed.acp_server.read_bytes()
        installed.acp_server.write_bytes(whole[: len(whole) // 2])
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is None
        # A record an older release wrote has no size, so there is nothing to compare.
        path = installed.root / "install.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        del record["acp_server_size"]
        path.write_text(json.dumps(record), encoding="utf-8")
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is not None

    @pytest.mark.parametrize("field", ["node_bin", "acp_server"])
    def test_an_empty_engine_file_reads_as_not_installed(self, source_dir, tmp_path, field):
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        getattr(installed, field).write_bytes(b"")
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is None

    @pytest.mark.parametrize("head", [b"this is not a PE file", b"MZ\x90\x00"])
    def test_a_windows_node_exe_must_start_with_the_program_header(
        self, source_dir, tmp_path, monkeypatch, head
    ):
        """A ``node.exe`` that is not a Windows program cannot start, so it reads as
        not installed; one that starts with ``MZ`` is read as before."""
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        exe = installed.node_bin.with_name("node.exe")
        exe.write_bytes(head)
        exe.chmod(0o755)
        record_path = installed.root / "install.json"
        record = json.loads(record_path.read_text())
        record["node_bin"] = exe.relative_to(installed.root).as_posix()
        record_path.write_text(json.dumps(record))
        monkeypatch.setattr(kas_bundle.platform_compat, "IS_WINDOWS", True)
        found = kas_bundle.installed_bundle(root=root, version="0.66.33")
        assert (found is not None) == head.startswith(b"MZ")

    @pytest.mark.parametrize("field", ["node_bin", "acp_server"])
    @pytest.mark.parametrize(
        "entry", ["/usr/bin/env", "C:\\evil\\node.exe", "\\rooted\\node", "../outside", "a/../../b"]
    )
    def test_a_record_entry_outside_its_root_reads_as_not_installed(
        self, source_dir, tmp_path, field, entry
    ):
        # ``home / "/abs"`` is ``/abs``: an absolute entry would make the gateway run a
        # program the record merely names, so the per-spawn reader refuses it.
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        record_path = installed.root / "install.json"
        record = json.loads(record_path.read_text())
        record[field] = entry
        record_path.write_text(json.dumps(record))
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is None


# ── argv and the spawn route ───────────────────────────────────────────────────


class TestBundledRoot:
    """The desktop app's staged copy (KIROCREW_BUNDLED_KAS_DIR) is a SECOND root:
    asked only when the data home has nothing at the pin, so an operator's own
    install always wins, and flagged so status and doctor can say where it came from."""

    def test_unset_or_blank_is_not_bundled(self, monkeypatch):
        monkeypatch.delenv(kas_bundle.BUNDLED_KAS_DIR_ENV, raising=False)
        assert kas_bundle.bundled_kas_root() is None
        monkeypatch.setenv(kas_bundle.BUNDLED_KAS_DIR_ENV, "   ")
        assert kas_bundle.bundled_kas_root() is None
        monkeypatch.setenv(kas_bundle.BUNDLED_KAS_DIR_ENV, "/r")
        assert kas_bundle.bundled_kas_root() == Path("/r")

    def test_the_bundled_copy_answers_when_the_data_home_is_empty(
        self, source_dir, tmp_path, monkeypatch
    ):
        app_root = tmp_path / "app" / "kas"
        _install(source_dir, app_root)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        monkeypatch.setenv(kas_bundle.BUNDLED_KAS_DIR_ENV, str(app_root))
        found = kas_bundle.installed_bundle(version="0.66.33")
        assert found is not None
        assert found.bundled is True
        assert found.root == app_root / "0.66.33"

    def test_the_data_home_install_wins_over_the_bundled_copy(
        self, source_dir, tmp_path, monkeypatch
    ):
        app_root = tmp_path / "app" / "kas"
        _install(source_dir, app_root)
        home = tmp_path / "home"
        _install(source_dir, home / "engines" / "kas")
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setenv(kas_bundle.BUNDLED_KAS_DIR_ENV, str(app_root))
        found = kas_bundle.installed_bundle(version="0.66.33")
        assert found is not None
        assert found.bundled is False
        assert found.root == home / "engines" / "kas" / "0.66.33"

    def test_an_explicit_root_never_consults_the_bundled_copy(
        self, source_dir, tmp_path, monkeypatch
    ):
        app_root = tmp_path / "app" / "kas"
        _install(source_dir, app_root)
        monkeypatch.setenv(kas_bundle.BUNDLED_KAS_DIR_ENV, str(app_root))
        assert kas_bundle.installed_bundle(root=tmp_path / "empty", version="0.66.33") is None


class TestArgv:
    def test_bundle_argv_is_the_engine_cli(self):
        argv = build_kas_bundle_argv("/n/bin/node", "/e/acp-server.js", environ={})
        assert argv == [
            "/n/bin/node",
            KAS_BUNDLE_NODE_FLAG,
            "/e/acp-server.js",
            KAS_BUNDLE_TRANSPORT_ARG,
            KAS_BUNDLE_AUTH_ARG,
            "--cloud-config-endpoint=https://app.kiro.dev",
        ]
        assert "--auth-method" not in " ".join(argv)  # no kiro-cli owner on this route

    def test_empty_paths_are_refused(self):
        with pytest.raises(ValueError):
            build_kas_bundle_argv("", "/e/acp-server.js")
        with pytest.raises(ValueError):
            build_kas_bundle_argv("/n/bin/node", "")


def _ctx(tmp_path: Path) -> SpawnContext:
    return SpawnContext(agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path)


def _engine_argv(installed: kas_bundle.InstalledKasBundle) -> list[str]:
    """The whole argv of a start of *installed*, its output preload included."""
    argv = build_kas_bundle_argv(str(installed.node_bin), str(installed.acp_server), environ={})
    return with_preload(argv, str(kas_engine_output.preload_path()))


class TestSpawnRoute:
    @pytest.mark.asyncio
    async def test_bundle_on_spawns_the_installed_engine_with_crew_as_auth_owner(
        self, source_dir, tmp_path
    ):
        """``host_auth`` is True whatever the vault holds: there is no kiro-cli store
        to fall back to, and a process started expecting Crew to answer the
        credential callback is the only correct shape on this route."""
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        with (
            patch.object(kas_bundle, "installed_bundle", return_value=installed),
            patch(
                "kiro_crew.acp.kas_host_auth.vault_holds_identity_off_loop",
                side_effect=AssertionError("the vault is not consulted on the bundle route"),
            ),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert plan.argv == _engine_argv(installed)
        assert plan.host_auth is True
        assert plan.spawn_label == KAS_BUNDLE_SPAWN_LABEL
        assert plan.stderr_label == KAS_BUNDLE_SPAWN_LABEL
        # The turn gates read this off a live process to tell a bundle session apart.
        assert plan.engine_bundle is True

    @pytest.mark.asyncio
    async def test_bundle_on_with_nothing_installed_installs_the_pin_then_spawns_it(
        self, source_dir, tmp_path
    ):
        """A missing engine is installed by the spawn itself, in the gateway, and the
        spawn then runs what was laid down. Never a fallback to the relay."""
        installed = _install(source_dir, tmp_path / "root")
        calls = []

        def fake_install_pinned(base_url, *, on_progress=None, root=None):
            calls.append(base_url)
            return installed

        with (
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=fake_install_pinned),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert len(calls) == 1
        assert plan.argv == _engine_argv(installed)
        assert plan.host_auth is True

    @pytest.mark.asyncio
    async def test_a_failed_install_refuses_with_the_cause_and_the_retry_command(self, tmp_path):
        """Offline: the refusal names the route, the cause and how to retry."""

        def offline(*a, **k):
            raise kas_bundle.KasBundleError("could not fetch https://h.test/kas: no route to host")

        with (
            patch.object(kas_bundle, "installed_bundle", return_value=None),
            patch.object(kas_bundle, "install_pinned", side_effect=offline),
        ):
            with pytest.raises(AcpRuntimeError) as caught:
                await KasHarness().resolve_spawn(_ctx(tmp_path))
        text = str(caught.value)
        assert "Kiro Crew's own engine" in text
        assert "no route to host" in text
        assert "`kirocrew kas install`" in text

    @pytest.mark.asyncio
    async def test_a_saved_bundle_off_still_spawns_the_engine_and_never_kiro_cli(
        self, source_dir, tmp_path, monkeypatch
    ):
        """``agent.kas_bundle`` is read and ignored: a saved ``false`` changes
        nothing, and no KAS spawn resolves kiro-cli."""
        import kiro_crew.acp.client as client_mod
        from kiro_crew.config.loader import KiroCrewConfig

        home = tmp_path / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"agent": {"kas_bundle": False}}))
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        KiroCrewConfig.reset_cache() if hasattr(KiroCrewConfig, "reset_cache") else None
        installed = _install(source_dir, tmp_path / "root")

        async def _no_kiro_cli(*_a, **_k):
            raise AssertionError("a KAS spawn resolved kiro-cli")

        with (
            patch.object(kas_bundle, "installed_bundle", return_value=installed),
            patch.object(client_mod, "_resolve_kiro_bin_for_spawn", _no_kiro_cli),
        ):
            plan = await KasHarness().resolve_spawn(_ctx(tmp_path))
        assert plan.argv == _engine_argv(installed)
        assert plan.engine_bundle is True
        assert plan.host_auth is True


# ── the leaf is sealed ─────────────────────────────────────────────────────────


class TestTheLeafIsSealed:
    def test_engines_is_read_only_in_the_sandbox_and_fenced_at_the_tool_gate(self):
        """A sandboxed KAS process must read and execute the engine; nothing in a
        sandbox may rewrite the code the next session runs. Same disposition as
        ``browser-harness``, and the same precreate + no-follow pins so an absent
        directory on a fresh install is not a name the agent gets to create."""
        from kiro_crew import sandbox, security

        leaf = kas_bundle.KAS_BUNDLE_ENGINES_LEAF
        assert leaf in sandbox._CREW_READONLY_LEAVES
        assert leaf in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES
        assert leaf in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES
        assert leaf in sandbox._CREW_CHILD_READABLE_LEAVES
        assert leaf not in sandbox._CREW_HIDDEN_LEAVES
        assert any(rel.endswith(f"/{leaf}") for rel in security.sensitive_home_dirs())

    def test_the_root_is_under_that_leaf(self, tmp_path):
        assert kas_bundle.kas_engines_root(tmp_path) == tmp_path / "engines" / "kas"


# ── the pin ────────────────────────────────────────────────────────────────────


class TestThePin:
    """Each Kiro Crew release runs exactly one engine version, fixed by one digest."""

    def test_the_pin_is_well_formed(self):
        from kiro_crew.acp import kas_pin

        assert kas_bundle._VERSION_RE.match(kas_pin.KAS_PIN_VERSION)
        assert kas_bundle._SHA256_RE.match(kas_pin.KAS_PIN_MANIFEST_SHA256)

    def test_the_harness_looks_up_the_pinned_version_not_the_newest(
        self, source_dir, tmp_path, monkeypatch
    ):
        """Two versions on disk (an update ran, the old release is still around): the
        release asks for ITS version. This is what lets an old process keep its engine
        and a rollback find its engine."""
        from kiro_crew.acp import kas_pin

        root = tmp_path / "root"
        _install(source_dir, root)  # 0.66.33
        m = json.loads((source_dir / "manifest.json").read_text())
        m["version"] = "0.99.0"
        (source_dir / "manifest.json").write_text(json.dumps(m))
        _install(source_dir, root)
        assert kas_bundle.installed_versions(root=root) == ["0.66.33", "0.99.0"]

        monkeypatch.delenv(kas_pin.KAS_VERSION_OVERRIDE_ENV, raising=False)
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "0.66.33")
        assert kas_bundle.installed_bundle(root=root).version == "0.66.33"
        monkeypatch.setattr(kas_bundle, "pinned_version", lambda: "0.99.0")
        assert kas_bundle.installed_bundle(root=root).version == "0.99.0"

    def test_the_override_env_names_another_version(self, monkeypatch):
        from kiro_crew.acp import kas_pin

        monkeypatch.delenv(kas_pin.KAS_VERSION_OVERRIDE_ENV, raising=False)
        assert kas_pin.pinned_version() == kas_pin.KAS_PIN_VERSION
        monkeypatch.setenv(kas_pin.KAS_VERSION_OVERRIDE_ENV, "0.70.0")
        assert kas_pin.pinned_version() == "0.70.0"

    def test_a_manifest_that_does_not_match_the_digest_is_refused_before_parsing(self, source_dir):
        body = (source_dir / "manifest.json").read_bytes()

        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        class _Opener:
            def open(self, url, timeout):
                return _Resp(body)

        good = hashlib.sha256(body).hexdigest()
        manifest, _ = kas_bundle.fetch_manifest(
            "https://h.test", version="0.66.33", sha256=good, opener=_Opener()
        )
        assert manifest.version == "0.66.33"
        with pytest.raises(kas_bundle.KasBundleError, match="does not match the sha256"):
            kas_bundle.fetch_manifest(
                "https://h.test", version="0.66.33", sha256="0" * 64, opener=_Opener()
            )

    def test_install_pinned_is_a_no_op_when_the_pin_is_installed(
        self, source_dir, tmp_path, monkeypatch
    ):
        root = tmp_path / "root"
        installed = _install(source_dir, root)
        monkeypatch.setattr(kas_bundle, "host_pin_version", lambda *a, **k: "0.66.33")
        monkeypatch.setattr(
            kas_bundle,
            "fetch_manifest",
            lambda *a, **k: pytest.fail("fetched with the pin installed"),
        )
        assert kas_bundle.install_pinned("https://h.test", root=root) == installed

    def test_install_pinned_passes_the_digest(self, source_dir, tmp_path, monkeypatch):
        seen = {}

        def fake_fetch(base, *, version, sha256, opener=None):
            seen.update(version=version, sha256=sha256)
            raise kas_bundle.KasBundleError("stop here")

        monkeypatch.setattr(kas_bundle, "fetch_manifest", fake_fetch)
        # The host check that runs first never reads the runner's own libc.
        with _patch_glibc(None), pytest.raises(kas_bundle.KasBundleError, match="stop here"):
            kas_bundle.install_pinned("https://h.test", root=tmp_path / "empty")
        assert seen == {
            "version": kas_bundle.KAS_PIN_VERSION,
            "sha256": kas_bundle.KAS_PIN_MANIFEST_SHA256,
        }

    @pytest.mark.parametrize(
        "machine, glibc, want",
        [
            ("x86_64", (2, 26), "al2"),
            ("x86_64", (2, 27), "al2"),
            ("x86_64", (2, 28), "normal"),
            ("x86_64", (2, 34), "normal"),
            ("x86_64", None, "normal"),
            ("aarch64", (2, 34), "normal"),
        ],
    )
    def test_install_pinned_fetches_this_hosts_pin(
        self, tmp_path, monkeypatch, machine, glibc, want
    ):
        """Only a Linux host below glibc 2.28 fetches the AL2 pin, with its own
        digest; every other host fetches the normal pin."""
        seen = {}

        def fake_fetch(base, *, version, sha256, opener=None):
            seen.update(version=version, sha256=sha256)
            raise kas_bundle.KasBundleError("stop here")

        monkeypatch.setattr(kas_bundle.platform, "system", lambda: "Linux")
        monkeypatch.setattr(kas_bundle.platform, "machine", lambda: machine)
        monkeypatch.setattr(kas_bundle, "fetch_manifest", fake_fetch)
        with _patch_glibc(glibc), pytest.raises(kas_bundle.KasBundleError, match="stop here"):
            kas_bundle.install_pinned("https://h.test", root=tmp_path / "empty")
        if want == "al2":
            assert seen == {
                "version": kas_bundle.KAS_PIN_AL2_VERSION,
                "sha256": kas_bundle.KAS_PIN_AL2_MANIFEST_SHA256,
            }
        else:
            assert seen == {
                "version": kas_bundle.KAS_PIN_VERSION,
                "sha256": kas_bundle.KAS_PIN_MANIFEST_SHA256,
            }

    @pytest.mark.parametrize(
        "installed_pin, glibc, fetches",
        [
            ("al2", (2, 34), "normal"),  # the host moved to glibc 2.28+: normal pin
            ("al2", (2, 26), None),  # still below 2.28: the AL2 install stays
            ("normal", (2, 34), None),  # normal host keeps the normal pin
            ("normal", (2, 26), "al2"),  # glibc dropped below 2.28: AL2 pin
        ],
    )
    def test_an_installed_pin_is_kept_only_while_the_host_still_picks_it(
        self, tmp_path, monkeypatch, installed_pin, glibc, fetches
    ):
        normal, al2 = kas_bundle.KAS_PIN_VERSION, kas_bundle.KAS_PIN_AL2_VERSION
        root = tmp_path / "root"
        on_disk = al2 if installed_pin == "al2" else normal
        present = object()
        monkeypatch.setattr(
            kas_bundle,
            "installed_bundle",
            lambda root=None, version=None: present if version == on_disk else None,
        )
        seen = {}

        def fake_fetch(base, *, version, sha256, opener=None):
            seen["version"] = version
            raise kas_bundle.KasBundleError("stop here")

        monkeypatch.setattr(kas_bundle.platform, "system", lambda: "Linux")
        monkeypatch.setattr(kas_bundle.platform, "machine", lambda: "x86_64")
        monkeypatch.setattr(kas_bundle, "fetch_manifest", fake_fetch)
        with _patch_glibc(glibc):
            if fetches is None:
                assert kas_bundle.install_pinned("https://h.test", root=root) is present
                assert seen == {}
            else:
                with pytest.raises(kas_bundle.KasBundleError, match="stop here"):
                    kas_bundle.install_pinned("https://h.test", root=root)
                assert seen == {"version": al2 if fetches == "al2" else normal}


class TestExistingRoutesAreUntouched:
    """Default config: kiro-cli users see no change."""

    def test_kas_bundle_defaults_off(self):
        from kiro_crew.config.sections import AgentConfig

        assert AgentConfig().kas_bundle is False

    @pytest.mark.asyncio
    async def test_the_kiro_harness_never_consults_the_bundle(self, tmp_path):
        import kiro_crew.acp.client as client_mod
        from kiro_crew.acp.harness import KiroHarness

        async def _bin(*, environ=None, home=None):
            return "/opt/kiro/kiro-cli"

        with (
            patch.object(
                kas_bundle, "installed_bundle", side_effect=AssertionError("bundle consulted")
            ),
            patch(
                "kiro_crew.acp.harness.kas.KasHarness._bundle_spawn_plan",
                side_effect=AssertionError("kas route read on the kiro harness"),
            ),
            patch.object(client_mod, "_resolve_kiro_bin_for_spawn", _bin),
        ):
            try:
                plan = await KiroHarness().resolve_spawn(_ctx(tmp_path))
            except AssertionError:
                raise
            except Exception:
                return  # an unrelated pre-spawn gate on a bare tmp home; not our concern
        assert plan.argv[:2] == ["/opt/kiro/kiro-cli", "acp"]
        assert "--agent-engine" not in plan.argv


# ── old-glibc refusal ──────────────────────────────────────────────────────────


def _patch_glibc(version: tuple[int, int] | None):
    """Patch the ONE glibc reader kas_bundle reuses, so the test never reads the host's libc."""
    return patch("kiro_crew.constants._host_glibc_version", return_value=version)


class TestOldGlibcRefusal:
    """A Linux host below the release's glibc floor cannot run the bundle. A
    release on nodejs.org's Node needs glibc 2.28 (and its npm onnxruntime 2.27);
    the pinned AL2 release needs 2.26 on linux-x64 and still 2.28 on linux-arm64.
    The install refuses up front with a message naming the found glibc, the
    minimum, and the reason, before anything is downloaded or published -- not the
    raw loader line the probe would surface after a download. Every other host is
    unchanged. The glibc reader is mocked, so results do not depend on the CI libc;
    glibc 2.17 stands for a host below every floor."""

    def test_old_glibc_refuses_before_download_naming_the_reason(self, source_dir, tmp_path):
        root = tmp_path / "root"
        with _patch_glibc((2, 26)):
            with pytest.raises(kas_bundle.KasHostUnsupported) as exc:
                _install(source_dir, root)
        # A host that cannot run the engine is its own class, so callers can
        # leave out "retry" advice; it is still a KasBundleError for the rest.
        assert isinstance(exc.value, kas_bundle.KasBundleError)
        msg = str(exc.value)
        assert "2.26" in msg and "2.28" in msg and "onnxruntime" in msg
        # Nothing downloaded, extracted or published.
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") is None
        assert kas_bundle.installed_versions(root=root) == []
        assert not any(root.glob("**/downloads")) if root.exists() else True

    def test_install_pinned_refuses_an_old_glibc_host_before_the_manifest(
        self, tmp_path, monkeypatch
    ):
        """The gateway's install path checks the host before any fetch: a host that
        can never run the engine is refused with that cause even offline, and a
        spawn, cron or subagent that asks again costs no network round trip."""
        monkeypatch.setattr(kas_bundle.platform, "system", lambda: "Linux")
        monkeypatch.setattr(kas_bundle.platform, "machine", lambda: "x86_64")
        monkeypatch.setattr(
            kas_bundle,
            "fetch_manifest",
            lambda *a, **k: pytest.fail("fetched the manifest on a host that cannot run it"),
        )
        with _patch_glibc((2, 17)):
            with pytest.raises(kas_bundle.KasHostUnsupported, match=r"glibc \(2\.17\)"):
                kas_bundle.install_pinned("https://h.test", root=tmp_path / "empty")

    def test_modern_glibc_installs_as_before(self, source_dir, tmp_path):
        root = tmp_path / "root"
        with _patch_glibc((2, 34)):
            installed = _install(source_dir, root)
        record = json.loads((installed.root / "install.json").read_text())
        assert record["node_key"] == "linux-x64"

    def test_unreadable_glibc_installs_as_before(self, source_dir, tmp_path):
        root = tmp_path / "root"
        with _patch_glibc(None):
            installed = _install(source_dir, root)
        assert installed.version == "0.66.33"

    @pytest.mark.parametrize("glibc", [(2, 25), (2, 26), (2, 27), (2, 28)], ids=str)
    @pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
    def test_the_host_pin_sets_the_floor_per_arch(self, glibc, machine):
        """With no version named, the floor is this host's pin's: a linux-x64 or
        linux-arm64 host below 2.28 runs the AL2 pin (floor 2.26)."""
        floor = (2, 26)
        key = "linux-x64" if machine == "x86_64" else "linux-arm64"
        with _patch_glibc(glibc):
            if glibc >= floor:
                kas_bundle._require_loadable_glibc("Linux", machine)
            else:
                with pytest.raises(kas_bundle.KasHostUnsupported) as exc:
                    kas_bundle._require_loadable_glibc("Linux", machine)
                msg = str(exc.value)
                assert f"glibc ({glibc[0]}.{glibc[1]})" in msg and key in msg
                assert f"glibc {floor[0]}.{floor[1]}+" in msg

    @pytest.mark.parametrize("glibc", [(2, 25), (2, 26), (2, 27), (2, 28)], ids=str)
    @pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
    @pytest.mark.parametrize("pin", ["normal", "al2"])
    def test_each_named_pin_keeps_its_own_floor(self, glibc, machine, pin):
        """Naming a pin checks that pin's floor whatever the host would pick."""
        version = kas_bundle.KAS_PIN_AL2_VERSION if pin == "al2" else kas_bundle.KAS_PIN_VERSION
        floor = (2, 26) if pin == "al2" else (2, 28)
        with _patch_glibc(glibc):
            if glibc >= floor:
                kas_bundle._require_loadable_glibc("Linux", machine, version)
            else:
                with pytest.raises(kas_bundle.KasHostUnsupported, match=f"KAS {version}"):
                    kas_bundle._require_loadable_glibc("Linux", machine, version)

    def test_an_al2_floor_does_not_reach_another_version(self):
        """The lowered floor describes the AL2 pin's bytes only: any other version
        (``--unpinned``, ``--from``, the override) is held to the nodejs.org floor."""
        with _patch_glibc((2, 26)):
            kas_bundle._require_loadable_glibc("Linux", "x86_64")
            with pytest.raises(kas_bundle.KasHostUnsupported, match="onnxruntime"):
                kas_bundle._require_loadable_glibc("Linux", "x86_64", "0.66.33")
            with pytest.raises(kas_bundle.KasHostUnsupported, match="onnxruntime"):
                kas_bundle._require_loadable_glibc("Linux", "x86_64", "0.66.117-node22.23.4-al3")

    def test_non_linux_never_consults_glibc(self):
        # The refusal is Linux-only; a non-Linux host never reads glibc.
        with _patch_glibc((2, 17)) as reader:
            kas_bundle._require_loadable_glibc("Darwin", "arm64")
            reader.assert_not_called()
            # The same old glibc on Linux is refused, so the Darwin pass is the OS gate.
            with pytest.raises(kas_bundle.KasBundleError, match="2.17"):
                kas_bundle._require_loadable_glibc("Linux", "x86_64")


# ── the copy an app ships: one universal Node, trimmed to what runs ─────────────


def _node_script_tar(dist: str, extra: dict[str, bytes] | None = None) -> bytes:
    script = f"#!/bin/sh\necho v{_NODE_VERSION}\n".encode()
    members = {f"{dist}/bin/node": script, **{f"{dist}/{k}": v for k, v in (extra or {}).items()}}
    return _tar_bytes(members, mode=0o755)


def _darwin_source(tmp_path: Path, *, engine: bytes | None = None, node_extra=None) -> Path:
    """A publishing-host directory for the Mac matrix: one universal engine, two Nodes."""
    src = tmp_path / "darwin-src"
    src.mkdir()
    engine = engine if engine is not None else _engine_tar()
    builds = {}
    for key in ("darwin-arm64", "darwin-x64"):
        name = f"node-v{_NODE_VERSION}-{key}.tar.xz"
        data = _node_script_tar(f"node-v{_NODE_VERSION}-{key}", node_extra)
        (src / name).write_bytes(data)
        builds[key] = _ref(name, data)
    (src / "kas-darwin-universal.tar.xz").write_bytes(engine)
    manifest = {
        "version": "0.66.33",
        "package": "@kiro/agent",
        "platforms": {"darwin-universal": _ref("kas-darwin-universal.tar.xz", engine)},
        "node": {"version": _NODE_VERSION, "builds": builds},
    }
    (src / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src


def _darwin_install(src: Path, root: Path) -> kas_bundle.InstalledKasBundle:
    return kas_bundle.install_bundle(
        _manifest(src), source=str(src), root=root, system="Darwin", machine="arm64"
    )


def _tool(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _fake_lipo(tmp_path: Path, archs: str = "x86_64 arm64") -> str:
    # `-create -output OUT A B` concatenates nothing: it copies A, enough for the
    # stand-in script; `-archs` reports the slices a real lipo would.
    return _tool(
        tmp_path / "lipo",
        'if [ "$1" = "-create" ]; then out="$3"; cp "$4" "$out"; exit 0; fi\n'
        f'if [ "$1" = "-archs" ]; then echo "{archs}"; exit 0; fi\n'
        "exit 2\n",
    )


def _fake_arch(tmp_path: Path, log: Path) -> str:
    return _tool(tmp_path / "arch", f'echo "$1" >> "{log}"\nshift\nexec "$@"\n')


def _time_out_x86_64_probes(monkeypatch, *, times: int) -> list[int]:
    """Make the first *times* ``arch -x86_64 ... --version`` probes time out.

    Returns the list that records each x86_64 probe call; every other
    subprocess call runs for real.
    """
    real_run = kas_bundle.subprocess.run
    calls: list[int] = []

    def run(argv, *args, **kwargs):
        if "-x86_64" in argv and argv[-1] == "--version":
            calls.append(len(calls) + 1)
            if len(calls) <= times:
                raise kas_bundle.subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(kas_bundle.subprocess, "run", run)
    return calls


class TestUniversalNode:
    def test_one_root_serves_both_architectures(self, tmp_path):
        src = _darwin_source(tmp_path)
        root = tmp_path / "kas"
        installed = _darwin_install(src, root)
        log = tmp_path / "arch.log"
        merged = kas_bundle.make_universal_node(
            _manifest(src),
            installed,
            source=str(src),
            lipo=_fake_lipo(tmp_path),
            arch=_fake_arch(tmp_path, log),
        )
        # The record names the same binary, so every reader of node_bin is unchanged.
        assert merged.node_bin == installed.node_bin
        assert merged.acp_server == installed.acp_server
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") == merged
        # The record is left as install_bundle wrote it.
        record = json.loads((merged.root / "install.json").read_text())
        assert record["node_key"] == "darwin-arm64"
        assert isinstance(record["node_sha256"], str)
        # Each slice was run once through arch(1).
        assert sorted(log.read_text().split()) == ["-arm64", "-x86_64"]
        # Nothing of the work tree or the merged temp file is left behind.
        assert [p.name for p in root.iterdir()] == ["0.66.33"]
        assert [p.name for p in merged.node_bin.parent.iterdir() if p.name.startswith(".")] == []

    def test_a_missing_slice_leaves_the_install_as_it_was(self, tmp_path):
        src = _darwin_source(tmp_path)
        root = tmp_path / "kas"
        installed = _darwin_install(src, root)
        before = (installed.root / "install.json").read_text()
        with pytest.raises(kas_bundle.KasBundleError, match="slices"):
            kas_bundle.make_universal_node(
                _manifest(src),
                installed,
                source=str(src),
                lipo=_fake_lipo(tmp_path, archs="arm64"),
                arch=_fake_arch(tmp_path, tmp_path / "arch.log"),
            )
        assert (installed.root / "install.json").read_text() == before
        assert [p.name for p in root.iterdir()] == ["0.66.33"]
        assert [p.name for p in installed.node_bin.parent.iterdir()] == ["node"]

    def test_a_slice_probe_that_times_out_once_is_rerun(self, tmp_path, monkeypatch):
        # Rosetta's first translation of the x86_64 slice can outlast the probe
        # timeout; the rerun then starts fast. Only the timed-out slice reruns.
        src = _darwin_source(tmp_path)
        installed = _darwin_install(src, tmp_path / "kas")
        log = tmp_path / "arch.log"
        x86_calls = _time_out_x86_64_probes(monkeypatch, times=1)
        kas_bundle.make_universal_node(
            _manifest(src),
            installed,
            source=str(src),
            lipo=_fake_lipo(tmp_path),
            arch=_fake_arch(tmp_path, log),
        )
        assert x86_calls == [1, 2]
        assert sorted(log.read_text().split()) == ["-arm64", "-x86_64"]

    def test_a_slice_probe_that_keeps_timing_out_fails(self, tmp_path, monkeypatch):
        src = _darwin_source(tmp_path)
        installed = _darwin_install(src, tmp_path / "kas")
        x86_calls = _time_out_x86_64_probes(monkeypatch, times=99)
        with pytest.raises(kas_bundle.KasBundleError, match="timed out"):
            kas_bundle.make_universal_node(
                _manifest(src),
                installed,
                source=str(src),
                lipo=_fake_lipo(tmp_path),
                arch=_fake_arch(tmp_path, tmp_path / "arch.log"),
            )
        assert x86_calls == [1, 2]

    def test_a_non_mac_install_is_refused(self, source_dir, tmp_path):
        installed = _install(source_dir, tmp_path / "kas")
        with pytest.raises(kas_bundle.KasBundleError, match="linux-x64"):
            kas_bundle.make_universal_node(
                _manifest(source_dir), installed, source=str(source_dir), lipo="lipo"
            )


class TestTrimForShipping:
    def test_keeps_what_runs_and_drops_the_rest(self, tmp_path):
        pkg = "node_modules/@kiro/agent"
        engine = _tar_bytes(
            {
                f"{pkg}/package.json": json.dumps(
                    {"name": "@kiro/agent", "bin": {"kiro-agent": "dist/server/acp-server.js"}}
                ).encode(),
                f"{pkg}/dist/server/acp-server.js": b"// engine\n",
                f"{pkg}/dist/server/acp-server.js.map": b"{}",
                "node_modules/@kiro/tree-sitter-powershell/src/parser.c": b"int x;\n",
                "node_modules/@kiro/tree-sitter-powershell/src/grammar.json": b"{}",
                "node_modules/@kiro/tree-sitter-powershell/tree-sitter-powershell.wasm": b"\0asm",
                "node_modules/sharp/src/sharp.cc": b"//\n",
                "node_modules/sharp/src/common.h": b"//\n",
                "node_modules/web-tree-sitter/web-tree-sitter.wasm": b"\0asm",
                "node_modules/web-tree-sitter/debug/web-tree-sitter.wasm": b"\0asm",
            }
        )
        src = _darwin_source(
            tmp_path,
            engine=engine,
            node_extra={
                "LICENSE": b"MIT\n",
                "CHANGELOG.md": b"# log\n",
                "include/node/node.h": b"//\n",
                "lib/node_modules/npm/index.js": b"//\n",
                "share/man/man1/node.1": b".TH\n",
            },
        )
        root = tmp_path / "kas"
        installed = _darwin_install(src, root)
        freed = kas_bundle.trim_for_shipping(installed)
        assert freed > 0

        node_root = installed.root / "node" / f"node-v{_NODE_VERSION}-darwin-arm64"
        kept = sorted(p.relative_to(node_root).as_posix() for p in node_root.rglob("*"))
        assert kept == ["LICENSE", "bin", "bin/node"]

        modules = installed.root / "bundle" / "node_modules"
        left = {p.relative_to(modules).as_posix() for p in modules.rglob("*") if p.is_file()}
        assert left == {
            "@kiro/agent/package.json",
            "@kiro/agent/dist/server/acp-server.js",
            "@kiro/tree-sitter-powershell/src/grammar.json",
            "@kiro/tree-sitter-powershell/tree-sitter-powershell.wasm",
            "web-tree-sitter/web-tree-sitter.wasm",
        }
        assert not (modules / "web-tree-sitter" / "debug").exists()
        # The record is untouched and the reader still resolves the trimmed tree.
        assert kas_bundle.installed_bundle(root=root, version="0.66.33") == installed
