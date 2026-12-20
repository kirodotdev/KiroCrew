"""The Docker image installs the kiro-cli release its own pin names.

``packaging/kiro-cli-version`` names the release and ``packaging/kiro-cli-sha256``
holds each artifact's sha256 keyed ``<version>/<file>``. The image reads both, so a
rebuild of a tag is reproducible, and never the mutable upstream manifest. The
``BUNDLE_KIRO_CLI=1`` desktop build pins its own release in
``packaging/kiro-cli-desktop-version`` (no 3.x release publishes the macOS DMG it
stages) and reads the same sha file.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[1]
_DOCKERFILE = _ROOT / "docker" / "Dockerfile"
_DOCKERIGNORE = _ROOT / ".dockerignore"
_PUBLISH = _ROOT / ".github" / "workflows" / "publish-docker.yml"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_dockerfile_never_reads_the_upstream_manifest() -> None:
    assert _text(_DOCKERFILE).count("manifest.json") == 0


def test_the_install_step_bind_mounts_the_pin_files() -> None:
    text = _text(_DOCKERFILE)
    assert "--mount=type=bind,source=packaging,target=/tmp/kiro-cli-pin" in text
    assert "/tmp/kiro-cli-pin/kiro-cli-version" in text
    assert "/tmp/kiro-cli-pin/kiro-cli-sha256" in text
    assert "sha256sum -c -" in text
    # Never copied into a layer.
    assert not re.search(r"^\s*(COPY|ADD)\b.*packaging", text, re.M)


def test_the_build_context_admits_exactly_the_two_pin_files() -> None:
    lines = [ln.strip() for ln in _text(_DOCKERIGNORE).splitlines()]
    assert "!packaging/kiro-cli-version" in lines
    assert "!packaging/kiro-cli-sha256" in lines
    assert "packaging/*" in lines, "the rest of packaging/ stays out of the context"


#: The zip the image installs per buildx arch. arm64 takes the statically linked
#: musl build: the gnu aarch64 build's install.sh requires glibc 2.39, and the
#: AL2023 base ships 2.34.
_IMAGE_ZIPS = {"amd64": "kirocli-x86_64-linux.zip", "arm64": "kirocli-aarch64-linux-musl.zip"}


def test_the_pin_has_a_linux_zip_line_for_every_image_arch() -> None:
    version = _text(_ROOT / "packaging" / "kiro-cli-version").strip()
    shas = _text(_ROOT / "packaging" / "kiro-cli-sha256").splitlines()
    for zip_name in _IMAGE_ZIPS.values():
        want = f"{version}/{zip_name}"
        hits = [ln for ln in shas if ln.split("  ", 1)[-1] == want]
        assert len(hits) == 1, f"no single sha line for {want}"
        assert re.fullmatch(r"[0-9a-f]{64}", hits[0].split()[0])


def test_the_publish_lane_labels_the_image_with_the_pin() -> None:
    doc = yaml.safe_load(_text(_PUBLISH))
    steps = [s for job in doc["jobs"].values() for s in job.get("steps", [])]
    (resolve,) = [s for s in steps if s.get("id") == "kirocli"]
    assert "packaging/kiro-cli-version" in resolve["run"]
    assert "manifest.json" not in resolve["run"]


def test_the_install_step_lands_kiro_cli_in_usr_local_bin_for_both_installer_layouts() -> None:
    text = _text(_DOCKERFILE)
    # Older installers read Q_INSTALL_GLOBAL, newer ones KIRO_CLI_INSTALL_GLOBAL.
    assert "Q_INSTALL_GLOBAL=1" in text
    assert "KIRO_CLI_INSTALL_GLOBAL=1" in text
    # A per-user install is moved out of the home volume, never linked into it.
    assert '"${HOME}"/.local/bin/kiro-cli*' in text
    assert 'mv -f "${bin}" /usr/local/bin/' in text
    assert not re.search(r"ln\s+-s\S*\s+\S*\.local/bin", text)
    assert "test -x /usr/local/bin/kiro-cli; \\\n" in text


def test_each_arch_installs_the_build_its_base_can_run() -> None:
    text = _text(_DOCKERFILE)
    for target_arch, zip_name in _IMAGE_ZIPS.items():
        assert f'{target_arch}) KIRO_ZIP="{zip_name}" ;;' in text
    assert 'ARTIFACT="${RESOLVED}/${KIRO_ZIP}"' in text


def test_the_installed_kiro_cli_must_report_the_pinned_release() -> None:
    """From 3.0.0 the release ships one binary, which is also the one ``acp`` runs in.

    The build asks it for its version and fails unless it names the pin, and no
    longer requires the ``kiro-cli-chat`` sibling a 2.x release shipped.
    """
    text = _text(_DOCKERFILE)
    assert 'KIRO_SAYS="$(kiro-cli --version | head -n 1)"' in text
    assert 'if [ "${KIRO_SAYS}" != "kiro-cli ${RESOLVED}" ]; then' in text
    assert "/usr/local/bin/kiro-cli-chat" not in text
    assert "kiro-cli-chat --version" not in text


def test_the_pin_clears_the_kas_agent_prompt_floor() -> None:
    """The image must not ship a kiro-cli whose KAS drops the agent's own prompt."""
    from kiro_crew.acp.harness.kas import KAS_AGENT_PROMPT_MIN_KIRO_CLI

    version = _text(_ROOT / "packaging" / "kiro-cli-version").strip()
    pinned = tuple(int(part) for part in version.split("."))
    assert pinned >= KAS_AGENT_PROMPT_MIN_KIRO_CLI, version


def test_the_pin_clears_the_kas_client_origin_floor() -> None:
    """Below this floor every new chat in the image shows the upgrade notice.

    A container user cannot clear it: the binary lives in the image, outside the
    volume, so an update inside the container is lost when it is recreated.
    """
    from kiro_crew.acp.harness.kas_version_floors import KAS_CLIENT_ORIGIN_MIN_KIRO_CLI

    version = _text(_ROOT / "packaging" / "kiro-cli-version").strip()
    pinned = tuple(int(part) for part in version.split("."))
    assert pinned >= KAS_CLIENT_ORIGIN_MIN_KIRO_CLI, version


def _sha_names() -> list[str]:
    return [
        ln.split("  ", 1)[1]
        for ln in _text(_ROOT / "packaging" / "kiro-cli-sha256").splitlines()
        if ln.strip()
    ]


#: What a ``BUNDLE_KIRO_CLI=1`` desktop build stages, per host: the universal DMG on
#: macOS, the per-arch gnu zip on Linux and the x64 MSI on Windows.
_DESKTOP_FILES = (
    "Kiro CLI.dmg",
    "kirocli-x86_64-linux.zip",
    "kirocli-aarch64-linux.zip",
    "kiro-cli-x86_64-pc-windows-msvc.msi",
)


def test_the_desktop_build_reads_its_own_pin() -> None:
    script = _text(_ROOT / "packaging" / "build-desktop.sh")
    assert 'KIRO_CLI_PIN_FILE="$ROOT/packaging/kiro-cli-desktop-version"' in script
    assert 'KIRO_CLI_SHA_FILE="$ROOT/packaging/kiro-cli-sha256"' in script
    # The smoke checks of an installed bundle compare it with the same pin.
    for smoke in ("smoke-macos-install.sh", "smoke-windows-install.ps1"):
        text = _text(_ROOT / "scripts" / smoke)
        assert "kiro-cli-desktop-version" in text, smoke
        assert not re.search(r"packaging[/\\]kiro-cli-version", text), smoke


def test_the_desktop_pin_has_a_sha_line_for_every_artifact_it_stages() -> None:
    version = _text(_ROOT / "packaging" / "kiro-cli-desktop-version").strip()
    names = _sha_names()
    for file in _DESKTOP_FILES:
        assert names.count(f"{version}/{file}") == 1, f"no single sha line for {version}/{file}"


def test_every_sha_line_belongs_to_one_of_the_two_pins() -> None:
    """A bump replaces its pin's lines; no line is left for a release nothing installs."""
    pins = {
        _text(_ROOT / "packaging" / "kiro-cli-version").strip(),
        _text(_ROOT / "packaging" / "kiro-cli-desktop-version").strip(),
    }
    stale = [name for name in _sha_names() if name.split("/", 1)[0] not in pins]
    assert not stale, stale
