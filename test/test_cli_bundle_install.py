"""``cli.sh --bundle`` and the updates of an install it made.

The whole install and update, with only the download host reachable, runs in
``scripts/cli_bundle_e2e/run.sh`` (build-cli-bundle.yml, both CPU types). These pin
what needs no real bundle: a default run downloads what it always did, a bundle run
asks no other host and changes nothing when it refuses, and the update engine takes
only the signed bundle.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_cli_manifest_signature as signing
from test_cli_manifest_signature import test_key  # noqa: F401 - the signing fixture
from test_cli_manifest_signature import _openssl_bin, _openssl_on_path  # noqa: F401 - its fixtures
from wheel_engine_helpers import _ARTIFACT_BASE, _manifest, _raw, _stub_children

from kiro_crew.platform import update_layout, wheel_engine
from kiro_crew.platform import wheel_engine_bundle as bundle
from kiro_crew.platform import wheel_engine_platform

pytestmark = pytest.mark.xdist_group(name="cli_bundle_install")

TAG = "manylinux_2_28_x86_64"
linux_glibc = pytest.mark.skipif(
    platform.system() != "Linux" or platform.libc_ver()[0] != "glibc",
    reason="--bundle runs on glibc Linux only",
)
posix = pytest.mark.skipif(os.name == "nt", reason="installer and shadow venv require POSIX")


# ── cli.sh ───────────────────────────────────────────────────────────────────


def _run(tmp_path: Path, key, *args: str, marker: str = "", feed: dict[str, bytes] | None = None):
    """Run cli.sh against a staged CDN; return ``(result, requested paths, installed)``."""
    wheel = tmp_path / signing.WHEEL_NAME
    wheel.write_bytes(b"verified wheel")
    cdn = signing._stage_cdn(tmp_path, signing._build_manifest(tmp_path, key, wheel), wheel)
    for name, content in (feed or {}).items():
        (cdn / "feed" / signing.CHANNEL / name).write_bytes(content)
    root = tmp_path / "run"
    if marker:
        (root / "data-home").mkdir(parents=True)
        (root / "data-home" / "python-mode").write_text(f"{marker}\n", encoding="utf-8")
    script = signing._patched_installer(tmp_path, key)
    # The harness's curl records only that it ran; log each URL it is given.
    text = script.read_text(encoding="utf-8")
    log = tmp_path / "urls"
    log.touch()
    shim = f'curl() {{ for _u in "$@"; do case "$_u" in http*) echo "$_u" >> "{log}" ;; esac; done; command curl "$@"; }}\n'
    shim += "df() { printf '%s\\n' 'Filesystem 1024-blocks Used Available Capacity Mounted on' 'disk 8388608 0 8388608 0% /'; }\n"
    text = text.replace("set -eu\n", "set -eu\n" + shim, 1)
    # A run that picks the managed venv ends there: pip would ask a real index.
    chosen = '  echo "Installing into managed venv at $VENV ..."\n'
    assert text.count(chosen) == 1
    script.write_text(text.replace(chosen, chosen + "  exit 0\n"), encoding="utf-8")
    result, _curl, installed = signing._run_installer(script, root, cdn, *args)
    urls = [u.removeprefix(signing.CDN_BASE) for u in log.read_text(encoding="utf-8").splitlines()]
    return result, urls, installed.exists()


@posix
@pytest.mark.parametrize("marker", ["", "system-pinned"])
def test_a_run_without_the_option_downloads_what_it_always_did(
    tmp_path: Path, test_key, marker: str  # noqa: F811
) -> None:
    args = () if marker else ("--system-python",)
    result, urls, installed = _run(tmp_path, test_key, *args, marker=marker)
    assert result.returncode == 0, result.stderr
    assert installed
    channel, version = signing.CHANNEL, signing.VERSION
    platform_feed = [u for u in urls if u.startswith(f"/feed/{channel}/latest-cli-")]
    assert len(platform_feed) <= 1 and not any("bundle" in u for u in urls)
    assert [u for u in urls if u not in platform_feed] == [
        f"/feed/{channel}/latest-cli.json",
        f"/cli/{channel}/{version}/{signing.WHEEL_NAME}",
    ]


@posix
@pytest.mark.parametrize("left", ["venv and record", "record only", "venv only"])
def test_a_bundle_install_stays_in_its_venv_after_a_switch(
    tmp_path: Path, test_key, left: str  # noqa: F811
) -> None:
    """pipx would add a second install, and a service would keep running the first."""
    venv = tmp_path / "run" / "data-home-venv"
    venv.parent.mkdir()
    if left != "record only":
        venv.mkdir()
    if left != "venv only":
        venv.with_name("data-home-venv.bundle").touch()
    result, _urls, with_pipx = _run(tmp_path, test_key, "--system-python", marker="system-pinned")
    assert result.returncode == 0, result.stderr
    assert ("Installing into managed venv" in result.stdout) == (left == "venv and record")
    assert with_pipx == (left != "venv and record")


@linux_glibc
@pytest.mark.parametrize("how", ["flag", "marker"])
@pytest.mark.parametrize(
    ("served", "words"),
    [
        (None, "no signed bundle found"),
        (b'{\n  "schema": "kirocrew-cli-bundle-manifest-v1"\n}\n', "signature verification failed"),
    ],
)
def test_a_bundle_run_that_cannot_finish_asks_no_other_host(
    tmp_path: Path, test_key, how: str, served: bytes | None, words: str  # noqa: F811
) -> None:
    tag = wheel_engine_platform.host_wheel_tag()
    if tag is None:
        pytest.skip("this host has no platform wheel")
    name = f"latest-cli-bundle-{tag}.json"
    result, urls, installed = _run(
        *(tmp_path, test_key, *(("--bundle",) if how == "flag" else ())),
        marker="bundle" if how == "marker" else "",
        feed={} if served is None else {name: served},
    )
    assert result.returncode != 0
    assert words in result.stderr
    assert urls == [f"/feed/{signing.CHANNEL}/{name}"]
    assert not installed
    assert not (tmp_path / "run" / "data-home-python").exists()


@linux_glibc
@pytest.mark.parametrize("how", ["flag", "marker"])
@pytest.mark.parametrize(
    ("saved", "named", "asked"),
    [("nightly", "", "nightly"), ("nightly", "insider", "insider"), ("../x", "", "stable")],
)
def test_a_bundle_run_that_names_no_channel_stays_on_the_saved_one(
    tmp_path: Path, test_key, how: str, saved: str, named: str, asked: str  # noqa: F811
) -> None:
    tag = wheel_engine_platform.host_wheel_tag()
    if tag is None:
        pytest.skip("this host has no platform wheel")
    data_home = tmp_path / "run" / "data-home"
    data_home.mkdir(parents=True)
    (data_home / "channel").write_text(f"{saved}\n", encoding="utf-8")
    if how == "marker":
        (data_home / "python-mode").write_text("bundle\n", encoding="utf-8")
    args = [*(["--bundle"] if how == "flag" else []), *(["--channel", named] if named else [])]
    cdn = "https://user:hunter2@fixtures.invalid"
    result, urls, _installed = _run(tmp_path, test_key, *args, "--cdn", cdn)
    assert urls == [f"{cdn}/feed/{asked}/latest-cli-bundle-{tag}.json"]
    assert "no signed bundle found" in result.stderr
    # The fake curl prints a URL it does not serve; the installer's own lines never do.
    ours = [li for li in result.stderr.splitlines() if li.startswith("kirocrew-install:")]
    assert ours and "hunter2" not in "".join([*ours, result.stdout])


@posix
def test_an_explicit_python_choice_overrides_a_saved_bundle_choice(
    tmp_path: Path, test_key  # noqa: F811
) -> None:
    result, urls, installed = _run(tmp_path, test_key, "--system-python", marker="bundle")
    assert result.returncode == 0, result.stderr
    assert installed and not any("bundle" in u for u in urls)


# ── The update ───────────────────────────────────────────────────────────────


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(update_layout, "data_home", lambda: tmp_path)
    monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
    monkeypatch.setattr(wheel_engine_platform, "host_wheel_tag", lambda *a: TAG)
    return tmp_path


@pytest.mark.parametrize("marker", [None, "managed\n", "system-pinned\n", "bundled\n"])
def test_any_other_install_keeps_its_feed_and_hosts(home: Path, marker: str | None) -> None:
    if marker is not None:
        (home / "python-mode").write_text(marker, encoding="utf-8")
    assert update_layout.cdn_bases() == (
        "https://updates.crew.kiro.dev",
        "https://download.crew.kiro.dev",
    )
    assert update_layout.cli_feed("https://h", "nightly") == (
        "https://h/feed/nightly/latest-cli.json",
        "kirocrew-cli-artifact-manifest-v1",
    )


def test_a_bundle_install_follows_only_the_download_host(home: Path) -> None:
    (home / "python-mode").write_text("bundle\n", encoding="utf-8")
    assert set(update_layout.cdn_bases()) == {"https://download.crew.kiro.dev"}
    assert update_layout.cli_feed("https://h", "nightly") == (
        f"https://h/feed/nightly/latest-cli-bundle-{TAG}.json",
        bundle.BUNDLE_SCHEMA,
    )


@posix
def test_a_planted_marker_link_is_not_read(home: Path) -> None:
    (home / "real").write_text("bundle\n", encoding="utf-8")
    (home / "python-mode").symlink_to(home / "real")
    assert not update_layout.bundle_install()


@posix
def test_a_marker_swapped_for_a_fifo_never_blocks_the_reader(home: Path, monkeypatch) -> None:
    os.mkfifo(home / "python-mode")
    monkeypatch.setattr(Path, "is_file", lambda _self: True)  # swapped after a check passed
    assert not update_layout.bundle_install()


def _bundle_manifest(**over: object) -> dict[str, object]:
    base = f"{_ARTIFACT_BASE}/cli/nightly/9.9.9"
    fields: dict[str, object] = {
        "schema": bundle.BUNDLE_SCHEMA,
        "wheel_url": f"{base}/kirocrew-9.9.9-py3-none-{TAG}.whl",
        "wheel_size": "5",
        "bundle_url": f"{base}/kirocrew-bundle-9.9.9-{TAG}.tar.gz",
        "bundle_sha256": "b" * 64,
        "bundle_size": "123",
    }
    return _manifest("nightly", **{**fields, **over})


def _parse(manifest: dict[str, object], *, is_bundle: bool = True) -> dict[str, str]:
    return wheel_engine.parse_and_validate_manifest(
        *(_raw(manifest),),
        channel="nightly",
        artifact_base=_ARTIFACT_BASE,
        platform_tag=TAG,
        bundle=is_bundle,
    )[0]


def test_the_engine_never_takes_one_kind_of_manifest_for_the_other() -> None:
    assert _parse(_bundle_manifest())["bundle_size"] == "123"
    wheel_only = _manifest(
        "nightly", wheel_url=f"{_ARTIFACT_BASE}/cli/nightly/9.9.9/kirocrew-9.9.9-py3-none-{TAG}.whl"
    )
    assert _parse(wheel_only, is_bundle=False)
    for manifest, is_bundle in (
        (_bundle_manifest(), False),
        (wheel_only, True),
        (_bundle_manifest(schema="kirocrew-cli-artifact-manifest-v1"), True),
        (_bundle_manifest(bundle_url="https://elsewhere.invalid/x.tar.gz"), True),
        (_bundle_manifest(bundle_sha256="nope"), True),
        (_bundle_manifest(bundle_size="0"), True),
        (_bundle_manifest(bundle_size="9999999999"), True),
    ):
        with pytest.raises(wheel_engine.WheelUpdateError):
            _parse(manifest, is_bundle=is_bundle)


def _archive(path: Path, *members: tuple[str, bytes | str]) -> Path:
    """A tar.gz of *members*: bytes are a file, a string is a link to that target."""
    with tarfile.open(path, "w:gz") as tar:
        for name, content in members:
            info = tarfile.TarInfo(name)
            if isinstance(content, str):
                info.type, info.linkname = tarfile.SYMTYPE, content
                tar.addfile(info)
            else:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    return path


LOCK = ("requirements.txt", b"aiohttp==1 --hash=sha256:aa\nusearch==2 --hash=sha256:bb\n")


def test_unpacking_writes_only_wheels_and_the_lock(tmp_path: Path) -> None:
    archive = _archive(
        tmp_path / "b.tar.gz",
        LOCK,
        ("wheels/a-1-py3-none-any.whl", b"wheel"),
        ("../escape.whl", b"x"),
        ("wheels/../../escape.whl", b"x"),
        ("/abs.whl", b"x"),
        ("python/bin/python3", "/etc/passwd"),
    )
    dest = tmp_path / "in" / "dest"
    bundle._unpack(archive, dest)
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert written == [
        "b.tar.gz",
        "in/dest/requirements.txt",
        "in/dest/wheels/a-1-py3-none-any.whl",
    ]


@pytest.mark.parametrize(
    "members",
    [
        [LOCK, ("wheels/a-1-py3-none-any.whl", "/etc/passwd")],
        [("requirements.txt", "/etc/passwd")],
        [("wheels/a-1-py3-none-any.whl", b"wheel")],
    ],
)
def test_a_link_in_place_of_a_wheel_or_a_missing_lock_is_refused(tmp_path: Path, members) -> None:
    with pytest.raises(wheel_engine.WheelUpdateError):
        bundle._unpack(_archive(tmp_path / "b.tar.gz", *members), tmp_path / "dest")


def _pip_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extras: tuple[str, ...] = (),
    short: str | None = None,
    **over: str,
) -> list[str]:
    archive = _archive(tmp_path / "served", LOCK, ("wheels/a-1-py3-none-any.whl", b"wheel"))

    def download(url: str, dest: Path, cap: int, timeout: float, sha: str, **_kw: object) -> None:
        assert sha == hashlib.sha256(archive.read_bytes()).hexdigest()
        dest.write_bytes(archive.read_bytes())

    monkeypatch.setattr(bundle, "_download_to_file", download)
    room = {tmp_path: 1300 << 20, tmp_path / "work": 2 * archive.stat().st_size}
    if short is not None:
        room[tmp_path / short] -= 1
    monkeypatch.setattr(bundle.shutil, "disk_usage", lambda p: SimpleNamespace(free=room[Path(p)]))
    payload = {
        "version": "9.9.9",
        "sha256": "c" * 64,
        "bundle_url": "https://h/b",
        "bundle_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "bundle_size": str(archive.stat().st_size),
        **over,
    }
    work = tmp_path / "work"
    work.mkdir()
    return bundle.pip_arguments(
        payload, work / "k.whl", work, "kirocrew", extras, venv_parent=tmp_path
    )


def test_pip_gets_no_index_and_a_hash_for_every_package(tmp_path: Path, monkeypatch) -> None:
    args = _pip_arguments(tmp_path, monkeypatch, ("memory-index",))
    assert args[:2] == ["--isolated", "install"]
    assert {"--no-index", "--require-hashes", "--only-binary=:all:"} <= set(args)
    lock = Path(args[args.index("-r") + 1]).read_text(encoding="utf-8").splitlines()
    assert lock[-1] == f"kirocrew[memory-index]==9.9.9 --hash=sha256:{'c' * 64}"
    assert all("--hash=sha256:" in line for line in lock)


@pytest.mark.parametrize("short", ["", "work"])
def test_each_disk_is_asked_only_for_what_it_will_hold(
    tmp_path: Path, monkeypatch, short: str
) -> None:
    with pytest.raises(wheel_engine.WheelUpdateError, match="disk space") as refused:
        _pip_arguments(tmp_path, monkeypatch, short=short)
    assert f"in {tmp_path / short} " in str(refused.value)


def test_a_bundle_of_another_size_is_refused(tmp_path: Path, monkeypatch) -> None:
    with pytest.raises(wheel_engine.WheelUpdateError, match="size"):
        _pip_arguments(tmp_path, monkeypatch, bundle_size="999999")


def test_an_extra_the_bundle_does_not_hold_is_named(tmp_path: Path, monkeypatch) -> None:
    with pytest.raises(wheel_engine.WheelUpdateError, match="optional extra feishu"):
        _pip_arguments(tmp_path, monkeypatch, ("feishu",))


@posix
def test_an_offline_build_runs_one_pip_command_and_no_other(tmp_path: Path, monkeypatch) -> None:
    seen = _stub_children(monkeypatch)
    monkeypatch.setattr(wheel_engine, "_require_free_space", lambda _parent: None)
    offline = ["--isolated", "install", "--no-index", "-r", "lock"]
    wheel_engine.build_shadow_venv(
        tmp_path / "k.whl", tmp_path / "crew-venv-9.9.9", offline=offline
    )
    pip = [argv[argv.index("pip") + 1 :] for argv, _kw in seen if "pip" in argv]
    assert pip == [offline]


def test_bundle_requires_a_trusted_env_binary(monkeypatch) -> None:
    monkeypatch.setattr(bundle, "trusted_system_bin", lambda name: None)
    with pytest.raises(wheel_engine.WheelUpdateError, match="trusted system directory"):
        bundle.pip_env_prefix()


@posix
def test_only_the_bundle_pip_child_disables_config_files(tmp_path: Path, monkeypatch) -> None:
    seen = _stub_children(monkeypatch)
    monkeypatch.setattr(wheel_engine, "_require_free_space", lambda _parent: None)
    shadow = tmp_path / "crew-venv-9.9.9"
    offline = _pip_arguments(tmp_path, monkeypatch)
    wheel_engine.build_shadow_venv(tmp_path / "k.whl", shadow, offline=offline)
    venv, pip = (argv for argv, _kw in seen)
    assert f"PIP_CONFIG_FILE={os.devnull}" not in venv
    assert pip == [
        bundle.trusted_system_bin("env"),
        f"PIP_CONFIG_FILE={os.devnull}",
        str(shadow / "bin/python3"),
        "-I",
        "-m",
        "pip",
        *offline,
    ]
