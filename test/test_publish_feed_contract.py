"""Contract tests for the desktop update feeds (electron-updater metadata).

The mac and Linux publish lanes write electron-updater channel files
(``feed/<channel>/latest-mac.yml`` / ``latest-linux.yml``) that
``website/electron/auto-update.js`` consumes via the generic provider. Four
properties are load-bearing and easy to break with a plausible-looking edit,
and none of them fails at PR time -- they strand installed clients in the
field days later:

* **sha512 is BASE64, never hex.** electron-updater string-compares the
  feed's sha512 against a base64 digest of the downloaded bytes
  (``DownloadedUpdateHelper.hashFile``). Swapping ``openssl -binary |
  base64`` for ``sha512sum`` (hex) keeps the feed parsing fine while every
  download fails checksum verification.
* **files[].url is ABSOLUTE and points at the byte host.** The yml lives on
  the POINTER host (updates.crew.kiro.dev/feed/<channel>/); the artifact
  bytes live on the BYTE host (download.crew.kiro.dev/desktop/...).
  electron-updater's ``newUrlFromBase`` does ``new URL(fileUrl, base)``,
  which ignores the base for absolute urls -- that behaviour is what makes
  the pointer/bytes host split work. A bare filename would resolve against
  ``feed/<channel>/`` and 404.
* **Go-live order: bytes -> feed -> latest alias.** A feed written before
  its bytes hands clients a 403/404 mid-update; a latest alias written
  before the feed points ahead of the go-live switch. Asserted on PARSED
  step indices (never substring presence) so the assertion cannot go
  vacuous when steps are renamed or reordered.
* **Missing artifacts fail loudly.** A silent skip would leave a green run
  serving a stale feed -- the operator believes the channel moved while
  every client still sees the old version.

Cache discipline rides along: immutable versioned keys (max-age=31536000 +
conditional write), short-TTL mutable aliases (max-age=300), no-cache feeds.
And every publishing job declares ``environment: prod`` because the publish
role's OIDC trust accepts exactly ref:refs/heads/main and environment:prod.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
MAC_WORKFLOW = WORKFLOWS / "sign-and-notarize.yml"
LINUX_WORKFLOW = WORKFLOWS / "publish-linux.yml"
WINDOWS_WORKFLOW = WORKFLOWS / "publish-windows.yml"

# Dummy values that render the feed heredocs into parseable YAML. The
# sha512 stand-ins are the names of the shell variables the step MUST
# populate from `openssl dgst -sha512 -binary | base64`; if the heredoc
# references anything else the substitution misses and the residual `$`
# fails the render (same discipline as test_nightly_version_contract.py:
# extract the literal format from the workflow instead of duplicating it).
_SUBS = {
    "VERSION": "1.2.3",
    "CHANNEL": "nightly",
    "DESKTOP_KEY": "desktop/nightly/1.2.3/KiroCrew.zip",
    "DMG_KEY": "desktop/nightly/1.2.3/KiroCrew.dmg",
    "ARTIFACT_KEY": "desktop/nightly/1.2.3/KiroCrew-x86_64.AppImage",
    "ZIP_SHA512": "ZIPSHA512BASE64==",
    "DMG_SHA512": "DMGSHA512BASE64==",
    "ARTIFACT_SHA512": "APPIMAGESHA512BASE64==",
    "ZIP_SIZE": "111",
    "DMG_SIZE": "222",
    "ARTIFACT_SIZE": "333",
    "FEED_PREFIX": "feed/nightly",
    "MIN_OS": "22.0.0",
    "INSTALLER_KEY": "desktop/nightly/1.2.3/KiroCrew-Setup.exe",
    "INSTALLER_SHA512": "INSTALLERSHA512BASE64==",
    "INSTALLER_SIZE": "444",
    # What scripts/feed_release_notes.py prints: one ASCII YAML quoted string.
    "RELEASE_NOTES": '"### Fixed\\n- version: 9.9.9 \\U0001f9f5"',
}
_CDN_BASE = "https://download.crew.kiro.dev"


def _jobs(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]


def _steps(path: Path, job: str) -> list[dict]:
    return _jobs(path)[job]["steps"]


def _step_index(steps: list[dict], name: str) -> int:
    names = [s.get("name", "") for s in steps]
    assert name in names, f"step {name!r} not found; steps are {names}"
    return names.index(name)


def _step(steps: list[dict], name: str) -> dict:
    return steps[_step_index(steps, name)]


def _feed_step(path: Path, job: str) -> dict:
    return _step(_steps(path, job), "Write update feed")


def _heredoc(run_text: str) -> str:
    """The feed document between ``<<EOF`` and its terminator."""
    lines = run_text.splitlines()
    start = next(i for i, line in enumerate(lines) if "<<EOF" in line)
    end = next(i for i, line in enumerate(lines[start + 1 :], start + 1) if line.strip() == "EOF")
    return "\n".join(lines[start + 1 : end])


def _rendered_feed(run_text: str) -> dict:
    """Render the heredoc with dummy values and parse it as YAML."""
    doc = _heredoc(run_text)
    doc = re.sub(r"\$\{\{\s*vars\.CLI_CDN_BASE\s*\}\}", _CDN_BASE, doc)
    doc = re.sub(r"\$\(date[^)]*\)", "2026-07-28T18:00:00Z", doc)
    doc = re.sub(r"\$\{(\w+)\}", lambda m: _SUBS.get(m.group(1), m.group(0)), doc)
    assert "$" not in doc, f"unresolved shell reference in rendered feed:\n{doc}"
    return yaml.safe_load(doc)


# ---------------------------------------------------------------------------
# Key layout: exactly what electron-updater's generic provider parses.
# ---------------------------------------------------------------------------


def _assert_updater_layout(feed: dict, extra: frozenset[str] = frozenset()) -> None:
    expected = {"version", "files", "path", "sha512", "releaseDate", "releaseNotes"} | extra
    assert set(feed.keys()) == expected, (
        f"feed keys {sorted(feed)} diverge from the electron-updater contract "
        f"({', '.join(sorted(expected))})"
    )
    assert feed["version"] == _SUBS["VERSION"], "version must be the raw ${VERSION}, no v-prefix"
    assert isinstance(feed["files"], list) and feed["files"], "files must be a non-empty list"
    for entry in feed["files"]:
        assert set(entry.keys()) == {
            "url",
            "sha512",
            "size",
        }, f"files[] entry keys {sorted(entry)} diverge from url+sha512+size"
        assert isinstance(entry["size"], int), "size must be an unquoted integer"
    # releaseDate must be QUOTED in the heredoc: unquoted ISO timestamps are
    # YAML-typed as datetime by some parsers, and electron-updater expects a
    # string it can hand to `new Date(...)`.
    assert isinstance(feed["releaseDate"], str)


def test_mac_feed_layout_is_electron_updater_metadata() -> None:
    feed = _rendered_feed(_feed_step(MAC_WORKFLOW, "publish")["run"])
    _assert_updater_layout(feed, frozenset({"minimumSystemVersion"}))
    urls = [f["url"] for f in feed["files"]]
    # MacUpdater requires a zip entry (findFile(files, "zip", ["pkg","dmg"]))
    # -- the ZIP is what Squirrel.Mac consumes; the DMG stays the human
    # first-install download.
    assert any(u.endswith(".zip") for u in urls), "latest-mac.yml must list the update ZIP"
    assert feed["path"].endswith(".zip"), "legacy top-level path must be the ZIP, not the DMG"
    assert feed["sha512"] == _SUBS["ZIP_SHA512"], "top-level sha512 must be the ZIP digest"


def test_linux_feed_layout_is_electron_updater_metadata() -> None:
    feed = _rendered_feed(_feed_step(LINUX_WORKFLOW, "publish-linux")["run"])
    _assert_updater_layout(feed)
    urls = [f["url"] for f in feed["files"]]
    # AppImageUpdater requires an AppImage entry
    # (findFile(files, "AppImage", ["rpm","deb","pacman"])).
    assert any(u.endswith(".AppImage") for u in urls), "latest-linux.yml must list the AppImage"
    assert feed["path"].endswith(".AppImage")
    assert feed["sha512"] == _SUBS["ARTIFACT_SHA512"]


# ---------------------------------------------------------------------------
# sha512 encoding: base64 of the raw digest, never hex.
# ---------------------------------------------------------------------------


def test_feed_sha512_is_base64_not_hex() -> None:
    for path, job in ((MAC_WORKFLOW, "publish"), (LINUX_WORKFLOW, "publish-linux")):
        run = _feed_step(path, job)["run"]
        assert re.search(r"openssl dgst -sha512 -binary[^\n|]*\|\s*base64", run), (
            f"{path.name}: feed sha512 must be computed as "
            "`openssl dgst -sha512 -binary | base64` (raw digest, base64-encoded)"
        )
        assert "sha512sum" not in run, (
            f"{path.name}: sha512sum emits HEX; electron-updater compares "
            "BASE64 and every download would fail checksum verification"
        )


# ---------------------------------------------------------------------------
# Absolute byte-host urls inside a pointer-host feed.
# ---------------------------------------------------------------------------


def test_feed_urls_are_absolute_byte_host_urls() -> None:
    for path, job in ((MAC_WORKFLOW, "publish"), (LINUX_WORKFLOW, "publish-linux")):
        doc = _heredoc(_feed_step(path, job)["run"])
        url_lines = [line.strip() for line in doc.splitlines() if re.match(r"\s*(-\s+)?url:", line)]
        assert url_lines, f"{path.name}: feed heredoc has no files[].url lines"
        for line in url_lines:
            assert "${{ vars.CLI_CDN_BASE }}/" in line, (
                f"{path.name}: {line!r} must be an ABSOLUTE ${{{{ vars.CLI_CDN_BASE }}}} url. "
                "The yml lives on the pointer host (updates.crew.kiro.dev/feed/...); a "
                "relative filename would resolve against feed/<channel>/ and 404. "
                "electron-updater ignores the feed base only for absolute urls."
            )
        # And the rendered urls point at the byte prefix, not the feed prefix.
        feed = _rendered_feed(_feed_step(path, job)["run"])
        for entry in feed["files"]:
            assert entry["url"].startswith(
                f"{_CDN_BASE}/desktop/"
            ), f"{path.name}: {entry['url']!r} must reference the desktop/ byte prefix"


def test_feed_destination_is_pointer_prefix_yaml() -> None:
    """The yml is uploaded under feed/ (pointer host behavior), not desktop/.

    The mac lane names its channel file literally; Linux resolves it per arch
    into ``FEED_FILE`` (see the arch-mapping test below), so the assertion is on
    the destination SHAPE rather than one filename.
    """
    # Linux resolves BOTH halves: the channel file per arch (``FEED_FILE``) and the
    # directory per format (``FEED_PREFIX``), because two formats sharing one
    # directory would overwrite each other's channel file. The mac lane has one
    # format and so names the FILE literally, but the directory is per BUILD
    # (``FEED_PREFIX``): the universal DMG at the channel root, a single-arch DMG
    # one level down -- electron-updater appends no arch suffix on darwin, so
    # the directory is the only seam (see the test_mac_single_arch_legs_* tests below).
    for path, job, destination in (
        (MAC_WORKFLOW, "publish", "${FEED_PREFIX}/latest-mac.yml"),
        (LINUX_WORKFLOW, "publish-linux", "${FEED_PREFIX}/${FEED_FILE}"),
    ):
        run = _feed_step(path, job)["run"]
        assert destination in run, (
            f"{path.name}: feed must upload to {destination} -- the exact "
            "path website/electron/auto-update.js's provider resolves from the feed base"
        )
        assert "--content-type text/yaml" in run


def test_linux_arch_resolution_matches_electron_updater_channel_file_rule() -> None:
    """Each Linux arch resolves the channel file electron-updater actually asks for.

    ``getChannelFilePrefix()`` appends no arch suffix for x64 and ``-<arch>``
    otherwise, so x64 must resolve ``latest-linux.yml`` and arm64
    ``latest-linux-arm64.yml``. A mismatch is invisible at publish time and
    strands that arch's installs on an updater that 404s forever.

    The basenames are pinned alongside because the versioned S3 key is
    immutable: publishing one arch under the other's basename cannot be undone.
    """
    run = _step(_steps(LINUX_WORKFLOW, "publish-linux"), "Resolve arch-dependent names")["run"]
    # The stem is the job's PUBLISHED_STEM: `KiroCrew` on every oss channel,  # brand-ok
    # `KiroCrew-LTS` on lts (release-lts.yml).  # brand-ok
    env = yaml.safe_load(LINUX_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["publish-linux"]["env"]
    assert (
        env["PUBLISHED_STEM"]
        == "${{ inputs.channel == 'lts' && 'KiroCrew-LTS' || 'KiroCrew' }}"  # brand-ok
    )  # brand-ok
    for arch, basename, feed_file, elf_machine in (
        ("x64", "${PUBLISHED_STEM}-x86_64", "latest-linux.yml", "x86-64"),
        ("arm64", "${PUBLISHED_STEM}-aarch64", "latest-linux-arm64.yml", "aarch64"),
    ):
        assert f"{arch})" in run, f"arch {arch} has no branch in the resolution step"
        assert f"LINUX_BASENAME={basename}" in run
        assert f"FEED_FILE={feed_file}" in run
        assert f"EXPECT_ELF_MACHINE={elf_machine}" in run
    # Fail closed: an unrecognised arch must abort rather than inherit x86_64's
    # key, because that key is immutable once written.
    assert "exit 1" in run, "unknown arch must abort the publish"


def test_linux_lane_verifies_artifact_architecture_before_publishing() -> None:
    """The arch check runs BEFORE the immutable versioned key is written.

    The artifact name is caller-supplied, so nothing upstream proves the bytes
    are the arch this invocation publishes them as. A wrong-arch publish passes
    every checksum the updater applies and only fails on the user's machine.
    """
    steps = _steps(LINUX_WORKFLOW, "publish-linux")
    verify = _step_index(steps, "Verify artifact architecture")
    publish = _step_index(steps, "Publish artifact to distribution bucket")
    assert verify < publish, (
        "publish-linux.yml must verify the AppImage architecture before writing the "
        f"immutable versioned key (verify={verify} publish={publish})"
    )


def test_pr_desktop_matrix_gates_macos_but_never_linux() -> None:
    """Re-derived stronger: pin every branch's exact platforms and selecting
    event, with the push branch split on the repository variable
    ``MERGE_QUEUE_ENABLED``.

    Linux (both arches) builds on EVERY PR and merge group -- it is
    comparatively cheap and cannot be cross-compiled, so a broken arch must be
    caught before merge, not only at nightly. The macos-15 leg bills at ~10x
    and its unique coverage is macOS packaging, so on a PR it builds only when
    a macOS-packaging input changed (the ``desktop-matrix`` job's paths
    filter), never on a merge group. On a push to main it builds ALONE only
    while ``MERGE_QUEUE_ENABLED`` is ``'true'`` -- the merge group already
    built both Linux legs on that exact tree, and the push is where main pays
    for the one leg the queue cannot afford to wait for; with the variable
    unset a push builds all three, because no merge group vouched for the
    tree. The release lane (``build-desktop.yml``) still ships every platform
    unconditionally, so nothing macOS ever reaches users unbuilt.
    """
    pr = yaml.safe_load((WORKFLOWS / "build.yml").read_text(encoding="utf-8"))
    release = yaml.safe_load((WORKFLOWS / "build-desktop.yml").read_text(encoding="utf-8"))

    # The release lane still ships every platform, macOS included.
    release_os = {
        entry["os"] for entry in release["jobs"]["build-desktop"]["strategy"]["matrix"]["include"]
    }
    for required in ("macos-15", "ubuntu-22.04", "ubuntu-22.04-arm"):
        assert required in release_os, f"{required} must stay in the release desktop matrix"

    # The PR desktop matrix is resolved dynamically by the desktop-matrix job.
    jobs = pr["jobs"]
    assert "desktop-matrix" in jobs, (
        "build.yml must resolve the desktop matrix via a desktop-matrix job so "
        "macos-15 can be gated"
    )
    compute = next((s for s in jobs["desktop-matrix"]["steps"] if s.get("id") == "compute"), None)
    assert compute is not None, "desktop-matrix must have a `compute` step emitting os="
    # The queue variable reaches the script as a fixed 'true'/'false' string, so
    # the shell comparison below never sees an unset name; it is 'true' only on a
    # push the merge queue made.
    assert compute["env"]["QUEUE_ON"] == (
        "${{ vars.MERGE_QUEUE_ENABLED == 'true' && github.actor == 'github-merge-queue[bot]' }}"
    )
    assert compute["env"]["EVENT"] == "${{ github.event_name }}"
    script_lines = compute["run"].splitlines()
    os_lines = [line for line in script_lines if "os=[" in line]
    assert os_lines, "the compute step must emit at least one os= matrix list"

    def platforms(line: str) -> tuple[str, ...]:
        payload = line.split("os=", 1)[1].split("'", 1)[0]
        parsed = yaml.safe_load(payload)
        assert isinstance(parsed, list) and all(isinstance(item, str) for item in parsed)
        return tuple(parsed)

    by_platforms = {platforms(line): line for line in os_lines}
    assert (
        len(os_lines) == len(by_platforms) == 3
    ), f"expected exactly three unique desktop-matrix branches, got: {os_lines}"
    assert set(by_platforms) == {
        ("macos-15",),
        ("macos-15", "ubuntu-22.04", "ubuntu-22.04-arm"),
        ("ubuntu-22.04", "ubuntu-22.04-arm"),
    }, f"desktop-matrix branches drifted from their exact platform sets: {set(by_platforms)}"

    def nearest_guard(line: str) -> str:
        line_at = script_lines.index(line)
        return next(
            candidate.strip()
            for candidate in reversed(script_lines[:line_at])
            if candidate.lstrip().startswith(("if ", "elif ", "else"))
        )

    mac_only_guard = nearest_guard(by_platforms[("macos-15",)])
    assert mac_only_guard.startswith("if "), (
        "the mac-only branch must be tested FIRST, or the all-three push branch "
        f"below would shadow it, got: {mac_only_guard}"
    )
    assert '"$EVENT" = "push"' in mac_only_guard and '"$QUEUE_ON" = "true"' in mac_only_guard, (
        "the mac-only branch must be selected by a push WITH the queue variable "
        f"set, got: {mac_only_guard}"
    )

    all_platforms_guard = nearest_guard(
        by_platforms[("macos-15", "ubuntu-22.04", "ubuntu-22.04-arm")]
    )
    assert '"$EVENT" = "push"' in all_platforms_guard, (
        "a push with the queue variable unset must build all three, got: " f"{all_platforms_guard}"
    )
    assert '"$EVENT" = "pull_request"' in all_platforms_guard
    assert '"$DESKTOP_CHANGED" = "true"' in all_platforms_guard
    assert (
        "$QUEUE_ON" not in all_platforms_guard
    ), "the all-three push arm is the queue-unset fallback; it must not re-test the variable"

    linux_only_guard = nearest_guard(by_platforms[("ubuntu-22.04", "ubuntu-22.04-arm")])
    assert linux_only_guard == "else", (
        "the Linux-only matrix must be the fallback for merge groups and "
        f"non-packaging PRs, got: {linux_only_guard}"
    )


def test_desktop_matrix_does_not_request_pull_request_api_permission() -> None:
    """Local diffing removes the job's pull-request REST permission."""
    workflow = yaml.safe_load((WORKFLOWS / "build.yml").read_text(encoding="utf-8"))
    permissions = workflow["jobs"]["desktop-matrix"]["permissions"]

    assert permissions == {"contents": "read"}


def test_pr_linux_desktop_artifacts_are_arch_qualified() -> None:
    """Two Linux legs both match ``runner.os == 'Linux'``.

    A shared artifact name makes the x64 and arm64 uploads collide, so one arch's
    AppImage silently replaces the other's.
    """
    text = (WORKFLOWS / "build.yml").read_text(encoding="utf-8")
    assert "desktop-linux-${{ runner.arch }}" in text, (
        "the Linux desktop artifact name must carry the arch, or the two Linux "
        "matrix legs overwrite each other's upload"
    )


def test_mac_lane_keeps_the_legacy_json_feed_as_a_transition_bridge() -> None:
    """The retired hand-rolled JSON feed MUST keep being written for now.

    Builds fielded before the electron-updater migration poll
    feed/<channel>/latest-mac.json and know nothing about latest-mac.yml.
    Dropping the JSON write would leave those installs tracking a file that
    never updates again -- permanently unable to discover ANY future version,
    with a manual DMG re-download as the only escape. Shipped clients cannot
    be recalled, so the server keeps speaking the old dialect until the old
    clients are gone.

    This test exists so the bridge cannot be deleted as apparent dead code.
    Removal condition is documented on the workflow step itself: no installs
    older than the first electron-updater release remain (or a deliberate
    decision to abandon stragglers).
    """
    text = MAC_WORKFLOW.read_text(encoding="utf-8")
    assert "latest-mac.json" in text, (
        "the legacy JSON feed write was removed -- this strands every install "
        "fielded before the electron-updater migration"
    )
    steps = _steps(MAC_WORKFLOW, "publish")
    legacy = _step_index(steps, "Write legacy update feed (pre-electron-updater clients)")
    modern = _step_index(steps, "Write update feed")
    print(f"sign-and-notarize.yml feed step indices: yml={modern} legacy-json={legacy}")
    assert modern < legacy, (
        "the canonical yml feed must be written before the legacy bridge so a "
        "partial failure can never leave the legacy feed ahead of the modern one"
    )
    # Linux had no updater before this migration, so it has no old clients and
    # must NOT grow a legacy feed.
    assert "latest-linux.json" not in LINUX_WORKFLOW.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Go-live ordering: bytes -> feed -> latest alias, on parsed step indices.
# ---------------------------------------------------------------------------


def test_mac_publish_order_bytes_then_feed_then_alias() -> None:
    steps = _steps(MAC_WORKFLOW, "publish")
    verify = _step_index(steps, "Verify gated artifact contents")
    zip_pub = _step_index(steps, "Publish notarized artifact to distribution bucket")
    dmg_pub = _step_index(steps, "Publish DMG to distribution bucket")
    feed = _step_index(steps, "Write update feed")
    alias = _step_index(steps, "Update latest DMG alias")
    print(
        f"sign-and-notarize.yml publish step indices: verify={verify} "
        f"zip={zip_pub} dmg={dmg_pub} feed={feed} alias={alias}"
    )
    assert verify < zip_pub < dmg_pub < feed < alias, (
        f"go-live order violated (verify={verify}, zip={zip_pub}, dmg={dmg_pub}, "
        f"feed={feed}, alias={alias}): the feed references BOTH versioned keys so it "
        "must trail them, and the latest alias must never point ahead of the go-live switch"
    )
    # The feed must reference the keys the byte steps exported -- pinning that
    # the ordering above is a data dependency, not a coincidence.
    run = steps[feed]["run"]
    assert "${DESKTOP_KEY}" in run and "${DMG_KEY}" in run


def test_linux_publish_order_bytes_then_feed_then_alias() -> None:
    steps = _steps(LINUX_WORKFLOW, "publish-linux")
    locate = _step_index(steps, "Locate Linux artifact")
    attest = _step_index(steps, "Attest artifact provenance")
    bytes_pub = _step_index(steps, "Publish artifact to distribution bucket")
    feed = _step_index(steps, "Write update feed")
    alias = _step_index(steps, "Update latest artifact alias")
    print(
        f"publish-linux.yml step indices: locate={locate} attest={attest} "
        f"bytes={bytes_pub} feed={feed} alias={alias}"
    )
    assert locate < attest < bytes_pub < feed < alias, (
        f"go-live order violated (locate={locate}, attest={attest}, bytes={bytes_pub}, "
        f"feed={feed}, alias={alias}): attestation precedes publish so un-attested bytes "
        "never go live; the feed trails the versioned key it references; the alias trails "
        "the go-live switch"
    )
    assert "${ARTIFACT_KEY}" in steps[feed]["run"]


def test_feed_chain_steps_share_one_skip_gate() -> None:
    """The go-live chain is all-or-nothing in the direction that matters: a
    feed step gated differently from its byte steps could run while the bytes
    were skipped -- advertising artifacts that were never uploaded.

    The BYTE steps and the "Write update feed" step share one base gate. The
    downstream POINTER steps (latest aliases, the mac legacy feed) carry the
    same base gate AND the feed step's monotonicity verdict
    (``steps.feed.outputs.advance``): when a fix on an old release line
    HOLDS the feed pointer, the aliases must hold with it -- an alias is a
    channel pointer too, and moving it alone would leave the downgrade
    reachable through the alias URL. An alias that skips while the bytes
    published is safe (it keeps pointing at the previous, still-live
    release); an alias that moves while the feed held is the rollback this
    guard exists to prevent."""
    base = "env.HAS_SIGNING_SECRETS"
    guarded = "env.HAS_SIGNING_SECRETS && steps.feed.outputs.advance == 'true'"
    for path, job, base_names, guarded_names in (
        (
            MAC_WORKFLOW,
            "publish",
            (
                "Publish notarized artifact to distribution bucket",
                "Publish DMG to distribution bucket",
                "Write update feed",
            ),
            (
                "Write legacy update feed (pre-electron-updater clients)",
                "Update latest DMG alias",
            ),
        ),
        (
            LINUX_WORKFLOW,
            "publish-linux",
            (
                "Publish artifact to distribution bucket",
                "Write update feed",
            ),
            ("Update latest artifact alias",),
        ),
    ):
        steps = _steps(path, job)
        for name in base_names:
            assert (
                _step(steps, name).get("if") == base
            ), f"{path.name}: {name!r} must carry the base go-live gate"
        for name in guarded_names:
            assert (
                _step(steps, name).get("if") == guarded
            ), f"{path.name}: {name!r} must be gated on the feed guard verdict too"
        for name in (*base_names, *guarded_names):
            assert "continue-on-error" not in _step(
                steps, name
            ), f"{path.name}: {name!r} must fail the job, never continue past a failure"


# ---------------------------------------------------------------------------
# Cache TTL discipline per key class.
# ---------------------------------------------------------------------------


def test_versioned_keys_are_immutable_and_conditionally_written() -> None:
    for path, job, name in (
        (MAC_WORKFLOW, "publish", "Publish notarized artifact to distribution bucket"),
        (MAC_WORKFLOW, "publish", "Publish DMG to distribution bucket"),
        (LINUX_WORKFLOW, "publish-linux", "Publish artifact to distribution bucket"),
    ):
        run = _step(_steps(path, job), name)["run"]
        assert (
            "public, max-age=31536000, immutable" in run
        ), f"{path.name}/{name}: versioned keys are immutable-cached for a year"
        assert "--if-none-match" in run, (
            f"{path.name}/{name}: the conditional write is the never-republish "
            "guarantee -- a republished immutable key diverges across CloudFront edges"
        )


def test_latest_aliases_use_short_ttl_and_plain_overwrite() -> None:
    for path, job, name in (
        (MAC_WORKFLOW, "publish", "Update latest DMG alias"),
        (LINUX_WORKFLOW, "publish-linux", "Update latest artifact alias"),
    ):
        run = _step(_steps(path, job), name)["run"]
        assert (
            "public, max-age=300" in run
        ), f"{path.name}/{name}: mutable latest aliases roll over within minutes"
        assert "--if-none-match" not in run, (
            f"{path.name}/{name}: aliases are mutable by design; a conditional write "
            "would freeze them at the first publish"
        )


def test_feeds_carry_an_explicit_cache_control() -> None:
    """Every feed write must set an EXPLICIT Cache-Control with a short TTL.

    This encodes the #709 incident rather than a preference. A feed served with
    NO Cache-Control is subject to heuristic freshness (RFC 9111: caches may
    guess a lifetime from Last-Modified age), and macOS clients read it through
    NSURLCache -- which resolved a 22h-stale body and offered the version the
    user was already running, in a loop. An explicit short TTL removes the
    guess. `no-cache` would also work, but max-age=300 is what shipped and what
    fielded clients now receive; keeping the two identical means the legacy
    bridge behaves exactly as it does today.

    The client-side belt (electron-updater's own noCache query param) is NOT a
    substitute: a build already in the field cannot be given a header fix
    retroactively, so the origin header is what lets a poisoned client recover.
    """
    for path, job in ((MAC_WORKFLOW, "publish"), (LINUX_WORKFLOW, "publish-linux")):
        run = _feed_step(path, job)["run"]
        assert "--cache-control" in run, (
            f"{path.name}: feed written without an explicit Cache-Control -- "
            "heuristic freshness caused the #709 stale-feed incident"
        )
        assert re.search(
            r"max-age=(\d+)", run
        ), f"{path.name}: feed Cache-Control must pin an explicit max-age"
        ttl = int(re.search(r"max-age=(\d+)", run).group(1))
        assert 0 < ttl <= 600, (
            f"{path.name}: feed TTL is {ttl}s -- the feed is the go-live switch, so a "
            "long TTL delays every client's discovery of a release"
        )


def test_mac_legacy_bridge_matches_the_modern_feed_cache_control() -> None:
    """The bridge must not be cached differently from the feed it mirrors.

    Both advertise the same version and the same bytes. Divergent TTLs would
    let an old client and a new client disagree about what the latest version
    is for up to the difference between them.
    """
    steps = _steps(MAC_WORKFLOW, "publish")
    modern = _step_index(steps, "Write update feed")
    legacy = _step_index(steps, "Write legacy update feed (pre-electron-updater clients)")
    modern_cc = re.search(r'--cache-control "([^"]+)"', steps[modern]["run"]).group(1)
    legacy_cc = re.search(r'--cache-control "([^"]+)"', steps[legacy]["run"]).group(1)
    print(f"feed Cache-Control: modern={modern_cc!r} legacy={legacy_cc!r}")
    assert (
        modern_cc == legacy_cc
    ), f"feed and legacy bridge disagree on Cache-Control ({modern_cc!r} vs {legacy_cc!r})"


def test_mac_feed_verifies_the_header_clients_receive() -> None:
    """The publish step must read the header back through the public CDN.

    From #709: `s3api head-object` cannot be used here because the publish role
    is Put-only on feed/* (GetObject is granted on cli/* alone), so a read-back
    would AccessDenied and abort the step AFTER the feed was already published
    -- a guard that fails on permissions instead of on the condition it guards.
    """
    run = _feed_step(MAC_WORKFLOW, "publish")["run"]
    assert (
        "curl" in run and "-I" in run
    ), "feed step must verify the served Cache-Control through the CDN"
    # Strip comment lines before checking for the forbidden call: the step
    # DOCUMENTS why head-object is wrong, so a naive substring match would
    # trip on its own rationale.
    code = "\n".join(line for line in run.splitlines() if not line.strip().startswith("#"))
    assert "head-object" not in code, (
        "must not verify via s3api head-object -- the publish role lacks GetObject "
        "on feed/*, so the guard would fail on permissions after publishing"
    )


# ---------------------------------------------------------------------------
# environment: prod on every publishing job (OIDC trust subject).
# ---------------------------------------------------------------------------


def test_publishing_jobs_declare_prod_environment() -> None:
    assert _jobs(MAC_WORKFLOW)["publish"].get("environment") == "prod", (
        "sign-and-notarize publish job must declare environment: prod -- the publish "
        "role's OIDC trust accepts exactly ref:refs/heads/main and environment:prod"
    )
    assert _jobs(LINUX_WORKFLOW)["publish-linux"].get("environment") == "prod"


# ---------------------------------------------------------------------------
# Missing artifacts fail loudly (never a silent skip serving a stale feed).
# ---------------------------------------------------------------------------


def test_mac_gated_artifact_contents_fail_loudly_when_missing() -> None:
    steps = _steps(MAC_WORKFLOW, "publish")
    run = _step(steps, "Verify gated artifact contents")["run"]
    for probe in ('[ -f "work/${NOTARIZED_ZIP}" ]', '[ -f "work/${ARTIFACT_BASENAME}.dmg" ]'):
        assert probe in run, f"gated-artifact verify lost its {probe} check"
    assert "exit 1" in run, "a missing gated artifact must fail the job before any publish"


def test_linux_missing_artifact_fails_loudly() -> None:
    run = _step(_steps(LINUX_WORKFLOW, "publish-linux"), "Locate Linux artifact")["run"]
    # The message names the resolved format (${LINUX_EXT}) rather than one
    # extension, so the same guard covers the AppImage, deb and rpm lanes.
    assert "No ${LINUX_EXT} found" in run and "exit 1" in run, (
        "a missing artifact must fail the job -- a silent skip would leave a green "
        "run serving a stale feed"
    )
    assert (
        "Expected exactly one ${LINUX_EXT}" in run
    ), "ambiguous artifacts must also fail loudly rather than feeding an arbitrary file"


def test_mac_notarize_attaches_gated_artifact_fail_closed() -> None:
    step = _step(_steps(MAC_WORKFLOW, "notarize"), "Attach notarized artifact to workflow run")
    assert (
        step["with"]["if-no-files-found"] == "error"
    ), "the gated artifact upload must error when empty -- it is the publish job's sole input"


# ---------------------------------------------------------------------------
# Single-arch macOS legs: same reusable workflow, called once per arch, every
# shared name suffixed by the variant so three legs of one channel+version
# never share a bucket key, an artifact name or a feed file -- and with the
# variant empty, the universal leg's names are the literal strings they were.
# ---------------------------------------------------------------------------

NIGHTLY_WORKFLOW = WORKFLOWS / "nightly.yml"
RELEASE_WORKFLOW = WORKFLOWS / "release.yml"
BUILD_DESKTOP_WORKFLOW = WORKFLOWS / "build-desktop.yml"
_MAC_VARIANTS = ("arm64", "x64")


def _mac_callers(path: Path, *, stage: str = "") -> dict[str, dict]:
    """The sign-and-notarize.yml callers that SIGN (empty or ``prepare``
    stage) by default; ``stage="publish"`` returns the publish halves."""
    return {
        name: job
        for name, job in _jobs(path).items()
        if str(job.get("uses", "")).endswith("/sign-and-notarize.yml")
        and (job.get("with", {}).get("stage", "") == "publish") == (stage == "publish")
    }


@pytest.mark.parametrize("workflow", (NIGHTLY_WORKFLOW, RELEASE_WORKFLOW), ids=lambda p: p.name)
def test_mac_single_arch_legs_are_separate_callers_with_disjoint_artifacts(workflow: Path) -> None:
    """nightly.yml and release.yml each call sign-and-notarize.yml once per
    single-arch DMG, each naming its own build artifact, and the universal
    caller passes neither input -- so the universal leg still downloads the
    whole run (it attests the wheel/sdist/AppImage) while a single-arch leg
    downloads its one artifact."""
    callers = _mac_callers(workflow)
    universal = callers.pop("sign-and-notarize")
    assert "mac_variant" not in universal["with"] and "mac_artifact" not in universal["with"], (
        "the universal caller must not name a variant: its keys, artifact name and "
        "feed path are a public contract that must stay byte-identical"
    )
    # The artifact names a single-arch leg downloads are the ones
    # build-desktop-mac-single-arch uploads -- read from build-desktop.yml, not
    # retyped, so a rename there fails here.
    rows = _jobs(BUILD_DESKTOP_WORKFLOW)["build-desktop-mac-single-arch"]["strategy"]["matrix"][
        "include"
    ]
    built = {row["artifact-name"] for row in rows}
    seen = {}
    for name, job in callers.items():
        with_ = job["with"]
        variant = with_["mac_variant"]
        assert variant in _MAC_VARIANTS, f"{name}: mac_variant must be one of {_MAC_VARIANTS}"
        assert with_["mac_artifact"] in built, (
            f"{name}: mac_artifact {with_['mac_artifact']!r} is not an artifact "
            f"build-desktop.yml's single-arch job uploads ({sorted(built)})"
        )
        assert with_["mac_artifact"].endswith(f"-{variant}"), f"{name}: artifact/variant mismatch"
        assert with_["channel"] == universal["with"]["channel"]
        assert with_["version"] == universal["with"]["version"]
        # Both callers of build-desktop.yml turn the single-arch build on; a
        # leg whose artifact was never built fails at download-artifact.
        assert _jobs(workflow)["build-desktop"]["with"]["mac_single_arch"] is True
        seen[variant] = with_["mac_artifact"]
    assert sorted(seen) == sorted(_MAC_VARIANTS), f"one caller per arch, got {sorted(seen)}"
    assert len(set(seen.values())) == len(seen), "two legs must never download the same artifact"


def test_mac_single_arch_legs_carry_the_shipper_gates_and_permissions() -> None:
    """A single-arch leg publishes, so its publish half is gated like every
    other shipper, and both halves grant exactly what the universal caller's
    halves grant (a workflow_call callee cannot exceed its caller's
    permissions; test_workflow_permissions.py pins the universal block, this
    pins the variants to it)."""
    callers = _mac_callers(NIGHTLY_WORKFLOW)
    universal = callers.pop("sign-and-notarize")
    for name, job in callers.items():
        assert job["permissions"] == universal["permissions"], f"{name}: permissions drift"
        assert job["secrets"] == universal["secrets"], f"{name}: secrets drift"
        for gate in ("build-desktop", "version"):
            assert gate in job["needs"], f"{name}: must `needs: {gate}` like the universal caller"
        assert (
            "build-wheel" not in job["needs"]
        ), f"{name}: a single-arch leg attests no wheel, so it must not wait on build-wheel"
    publishers = _mac_callers(NIGHTLY_WORKFLOW, stage="publish")
    universal_publish = publishers.pop("publish-macos")
    for name, job in publishers.items():
        assert job["permissions"] == universal_publish["permissions"], f"{name}: permissions drift"
        assert job["secrets"] == universal_publish["secrets"], f"{name}: secrets drift"
        for gate in ("dependency-vulnerability-gate", "platform-tests", "version"):
            assert gate in job["needs"], f"{name}: must `needs: {gate}` like the universal caller"


def test_nightly_mac_legs_sign_ungated_and_publish_behind_the_gates() -> None:
    """nightly.yml splits each macOS leg into a ``prepare`` call (sign +
    notarize, nothing public) and a ``publish`` call (bucket + feed). The
    split is what lets the ~80 minutes of signing and Apple notarization run
    beside the macOS test suite instead of after it, and it is safe only
    while three things hold: every leg has exactly one publish half, that
    half waits on its OWN prepare call and on both shipper gates, and no
    prepare call can publish. release.yml keeps the single unsplit call."""
    prepare = _mac_callers(NIGHTLY_WORKFLOW)
    publish = _mac_callers(NIGHTLY_WORKFLOW, stage="publish")
    assert {job["with"].get("stage") for job in prepare.values()} == {"prepare"}
    by_variant = {job["with"].get("mac_variant", ""): name for name, job in prepare.items()}
    assert sorted(by_variant) == sorted(["", *_MAC_VARIANTS])
    assert len(publish) == len(prepare), "one publish half per signed leg"
    for name, job in publish.items():
        with_ = job["with"]
        variant = with_.get("mac_variant", "")
        signer = by_variant[variant]
        needs = job["needs"]
        assert signer in needs, f"{name}: must wait on its own prepare call {signer}"
        for gate in ("dependency-vulnerability-gate", "platform-tests"):
            assert gate in needs, f"{name}: a publish half must `needs: {gate}`"
        assert with_["channel"] == prepare[signer]["with"]["channel"]
        assert with_["version"] == prepare[signer]["with"]["version"]
        assert with_["write_feed"] is True
        # An unconfigured signer notarizes nothing; the publish half must then
        # skip, as the single call's publish job does, not fail at a download.
        assert job["if"] == f"needs.{signer}.outputs.notarized == 'true'", name
        # The publish half never signs, so it gets the publish role alone.
        assert set(job["secrets"]) == {"AWS_SIGNING_ROLE_ARN"}, name
    for name in prepare:
        assert "platform-tests" not in _jobs(NIGHTLY_WORKFLOW)[name]["needs"], name
    # A prepare call publishes nothing and a publish call signs nothing.
    jobs = _jobs(MAC_WORKFLOW)
    assert "inputs.stage != 'prepare'" in jobs["publish"]["if"]
    assert "inputs.stage != 'publish'" in jobs["sign"]["if"]
    assert all(
        "stage" not in job.get("with", {}) for job in _mac_callers(RELEASE_WORKFLOW).values()
    )
    triggers = yaml.safe_load(MAC_WORKFLOW.read_text(encoding="utf-8"))[True]["workflow_call"]
    assert triggers["outputs"]["notarized"]["value"] == "${{ jobs.notarize.result == 'success' }}"


def test_single_arch_build_soft_fails_on_nightly_only() -> None:
    """The single-arch macOS build job is ``continue-on-error`` only when the
    caller asks for it. nightly.yml asks (it records no cross-arch
    completeness claim, so the other lanes may publish around a failed arch);
    release.yml must NOT: both single-arch DMGs are required promotion-bundle
    roles, and every publisher writes immutable versioned keys, so a
    soft-failed build there would let the other lanes burn the version on a
    release that can never complete."""
    knob = "soft_fail_mac_single_arch"
    job = _jobs(BUILD_DESKTOP_WORKFLOW)["build-desktop-mac-single-arch"]
    coe = job["continue-on-error"]
    assert coe is not True, "an unconditional soft-fail would apply to release.yml too"
    assert f"inputs.{knob} == true" in str(coe), coe
    # PyYAML 1.1 reads the bare `on:` key as boolean True.
    triggers = yaml.safe_load(BUILD_DESKTOP_WORKFLOW.read_text(encoding="utf-8"))[True]
    for trigger in ("workflow_call", "workflow_dispatch"):
        declared = triggers[trigger]["inputs"]
        assert knob in declared and declared[knob]["default"] is False, (trigger, knob)
    assert _jobs(NIGHTLY_WORKFLOW)["build-desktop"]["with"][knob] is True
    release_with = _jobs(RELEASE_WORKFLOW)["build-desktop"]["with"]
    assert release_with.get(knob, False) is False, (
        "release.yml must not soft-fail the single-arch build: mac_zip_<arch> / "
        "dmg_<arch> are REQUIRED roles in scripts/release_promotion.py"
    )


def test_mac_variant_suffixes_every_shared_name() -> None:
    """Every name the three legs would otherwise share is derived from
    ``inputs.mac_variant``: the signing-bucket key suffix, the published
    basename (both jobs), the gated artifact name (attached and consumed), and
    the feed directory. Missing one means two legs overwrite each other's
    bytes on the same channel+version -- silently, because every versioned key
    is a conditional write that KEEPS the first writer's bytes."""
    jobs = _jobs(MAC_WORKFLOW)
    variant_ref = "inputs.mac_variant"
    assert variant_ref in jobs["sign"]["env"]["SIGN_KEY_SUFFIX"]
    for job in ("notarize", "publish"):
        stem = jobs[job]["env"]["ARTIFACT_BASENAME"]
        assert variant_ref in stem, f"{job}: ARTIFACT_BASENAME must carry the variant"
        pinned_stem = "KiroCrew{0}"  # brand-ok
        assert pinned_stem in stem, f"{job}: ARTIFACT_BASENAME stem must be the pinned basename"
    attach = _step(jobs["notarize"]["steps"], "Attach notarized artifact to workflow run")["with"][
        "name"
    ]
    consume = _step(jobs["publish"]["steps"], "Download gated artifact")["with"]["name"]
    for expr in (attach, consume):
        assert (
            "KiroCrew-notarized-" in expr and variant_ref in expr
        ), "the gated artifact name must carry the variant on both ends"
    prefix = jobs["publish"]["env"]["FEED_PREFIX"]
    assert (
        variant_ref in prefix
        and "format('feed/{0}/{1}', inputs.channel, inputs.mac_variant)" in prefix
    )
    assert (
        "format('feed/{0}', inputs.channel)" in prefix
    ), "empty variant must collapse to feed/<channel>"
    # The suffix must reach the script that names the signing-bucket keys, and
    # the workflow's own copy of that key must be built from the same suffix.
    sign_sh = (ROOT / "packaging" / "signing" / "sign.sh").read_text(encoding="utf-8")
    assert 'APP_SLUG="${APP_NAME// /-}${SIGN_KEY_SUFFIX:-}"' in sign_sh
    sign_run = _step(jobs["sign"]["steps"], "Sign with signing service")["run"]
    assert "${APP_SLUG}${SIGN_KEY_SUFFIX}.zip" in sign_run


def test_mac_universal_leg_flattens_only_its_own_mac_bytes() -> None:
    """The universal leg downloads every artifact on the run. Beside the two
    single-arch build artifacts, a single-arch leg running in parallel may
    already have ATTACHED its gated artifact (a notarized.zip and a second
    DMG) to the same run; either would trip the exactly-one-DMG assertion or
    hand the wrong zip to the signer. All three are excluded by artifact name."""
    run = _step(_steps(MAC_WORKFLOW, "sign"), "Flatten artifacts")["run"]
    assert '-not -path "artifacts/KiroCrew-notarized-*/*"' in run, "flatten must exclude gated zips"
    # The single-arch build artifacts excluded here are exactly the ones
    # build-desktop-mac-single-arch uploads -- read from build-desktop.yml, not
    # retyped, so a rename in either file fails here instead of on the nightly
    # signing lane.
    rows = _jobs(BUILD_DESKTOP_WORKFLOW)["build-desktop-mac-single-arch"]["strategy"]["matrix"][
        "include"
    ]
    built = {row["artifact-name"] for row in rows}
    assert len(built) == len(rows) == len(_MAC_VARIANTS), f"one artifact per arch, got {rows}"
    excluded = set(re.findall(r'-not -path "artifacts/(unsigned-build-[^"/*]+)/\*"', run))
    assert excluded == built, (
        f"flatten excludes {sorted(excluded)} but build-desktop-mac-single-arch "
        f"uploads {sorted(built)}"
    )
    attest = _step(_steps(MAC_WORKFLOW, "sign"), "Attest build provenance")
    assert (
        attest.get("if") == "${{ inputs.mac_variant == '' }}"
    ), "provenance is the universal leg's: a single-arch leg holds no wheel/sdist/AppImage"


def test_release_single_arch_legs_share_the_universal_gate_and_promotion_switch() -> None:
    """On release.yml a single-arch leg is gated by the same stable gate, flips
    to byte-promotion by the same switch and reads the same resolved bundle as
    the universal caller -- it differs by ``mac_variant`` + ``mac_artifact``
    alone, and by not waiting on build-wheel (it attests no wheel).
    test_release_promotion_contract.py pins the lane set those legs join."""
    callers = _mac_callers(RELEASE_WORKFLOW)
    universal = callers.pop("sign-and-notarize")
    assert sorted(callers) == ["sign-and-notarize-arm64", "sign-and-notarize-x64"]
    for name, job in callers.items():
        assert job["permissions"] == universal["permissions"], f"{name}: permissions drift"
        assert job["secrets"] == universal["secrets"], f"{name}: secrets drift"
        for gate in ("version", "stable-gate", "build-desktop", "resolve-promotion"):
            assert gate in job["needs"], f"{name}: must `needs: {gate}` like the universal caller"
        assert "build-wheel" not in job["needs"], f"{name}: attests no wheel"
        assert "needs.stable-gate.result == 'success'" in job["if"], name
        assert "needs.build-wheel.result" not in job["if"], name
        with_ = dict(job["with"])
        assert with_.pop("mac_variant") in _MAC_VARIANTS
        assert with_.pop("mac_artifact").startswith("unsigned-build-darwin-")
        assert with_ == universal["with"], f"{name}: inputs drift from the universal caller"


# ---------------------------------------------------------------------------
# Installer <-> publisher channel-name agreement
# ---------------------------------------------------------------------------

CLI_INSTALLER = ROOT / "cli.sh"
CLI_WORKFLOW = WORKFLOWS / "publish-cli.yml"

# The channels the publisher accepts, as documented on its workflow_call input.
# Kept as the single source both assertions read, so a channel added to the
# pipeline without teaching the installer about it fails here.
_PUBLISHED_CHANNELS = ("nightly", "insider", "stable", "lts")


def _installer_source() -> str:
    return CLI_INSTALLER.read_text(encoding="utf-8")


def _installer_code() -> str:
    """Installer source with comment lines stripped, for code-only assertions."""
    lines = _installer_source().splitlines()
    return "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))


def test_publisher_documents_the_expected_channel_set() -> None:
    """Anchor _PUBLISHED_CHANNELS to the workflow instead of duplicating it."""
    doc = yaml.safe_load(CLI_WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML resolves the bare `on:` key to the boolean True (YAML 1.1).
    described = doc[True]["workflow_call"]["inputs"]["channel"]["description"]
    declared = tuple(part.strip() for part in described.split(":", 1)[1].split("|"))
    assert declared == _PUBLISHED_CHANNELS, (
        "publish-cli.yml's channel set changed; cli.sh's accepted channels and "
        f"_PUBLISHED_CHANNELS must move with it (workflow says {declared})"
    )


def test_installer_channel_name_is_the_literal_path_segment() -> None:
    """The installer must not remap a channel name to a different prefix.

    ``publish-cli.yml`` writes ``feed/${CHANNEL}/latest-cli.json`` and
    ``cli/${CHANNEL}/${VERSION}/`` using the literal channel, and "beta" was
    renamed to "insider" everywhere *including* the path segment. A remap here
    (``insider`` -> ``beta``) makes the installer request a prefix that was
    never published: the CDN answers 403 and the user sees "channel has no
    feed", with no hint that the channel itself is fine.
    """
    code = _installer_code()
    assert re.search(
        r'^CHANNEL_PATH="\$CHANNEL"$', code, re.M
    ), "cli.sh must use the channel verbatim as the storage prefix"
    assert "beta" not in code, (
        "cli.sh has executable code referencing a `beta` prefix; the published "
        "path segment is `insider` (docs/build/release.md)"
    )


def test_installer_rejects_an_unknown_channel_before_hitting_the_cdn() -> None:
    """A typo'd channel must fail with the valid set, not an opaque CDN 403."""
    src = _installer_source()
    guard = re.search(r"^case \"\$CHANNEL\" in\n\s*([a-z|]+)\) ;;", src, re.M)
    assert guard, "cli.sh must validate --channel against a known set"
    assert (
        tuple(guard.group(1).split("|")) == _PUBLISHED_CHANNELS
    ), "cli.sh's accepted channels must match what publish-cli.yml publishes"
    # The rejection has to name the alternatives; that message is the whole
    # point of validating locally instead of letting the fetch 403.
    for channel in _PUBLISHED_CHANNELS:
        assert (
            channel in src.split("unknown channel", 1)[1][:200]
        ), f"the unknown-channel error must list '{channel}'"


def test_mac_feed_declares_the_os_floor_read_from_the_artifact() -> None:
    """electron-updater declines an update whose feed names a higher OS floor.

    The floor is a STRING Darwin kernel version (semver-compared with
    ``os.release()``), and it must come from the artifact, computed in the same
    step before the heredoc, so a build that moves the real floor moves it too.
    """
    run = _feed_step(MAC_WORKFLOW, "publish")["run"]
    feed = _rendered_feed(run)
    assert feed["minimumSystemVersion"] == _SUBS["MIN_OS"]
    assert isinstance(feed["minimumSystemVersion"], str)
    derive = run.index(
        'MIN_OS=$(python3 scripts/feed_min_system_version.py "work/${NOTARIZED_ZIP}")'
    )
    assert derive < run.index("<<EOF"), "the floor must be derived before the feed is written"


@pytest.mark.parametrize(
    ("path", "job"),
    [
        (MAC_WORKFLOW, "publish"),
        (LINUX_WORKFLOW, "publish-linux"),
        (WINDOWS_WORKFLOW, "publish-windows"),
    ],
)
def test_every_channel_file_carries_the_version_release_notes(path: Path, job: str) -> None:
    """The app shows a pending update's notes only from the feed's ``releaseNotes``.

    They come from the version's CHANGELOG.md section, printed in the same step
    before the heredoc.
    """
    run = _feed_step(path, job)["run"]
    feed = _rendered_feed(run)
    assert feed.get("releaseNotes") == "### Fixed\n- version: 9.9.9 \U0001f9f5"
    derive = 'RELEASE_NOTES=$(python3 scripts/feed_release_notes.py "${VERSION}")'
    assert derive in run, f"{path.name}: the notes must come from feed_release_notes.py"
    assert run.index(derive) < run.index(
        "<<EOF"
    ), "the notes must be read before the feed is written"


# ---------------------------------------------------------------------------
# The macOS differential-update blockmap: optional, credential-free, and only
# ever paired with the bytes the CDN serves.
# ---------------------------------------------------------------------------


def test_mac_blockmap_job_holds_no_credentials_and_runs_when_publish_does() -> None:
    """The blockmap job installs npm packages and runs them, so it must never
    share a job with the publish role: no environment (the OIDC subject the
    role trusts) and no permission beyond reading the repository. Its `if` is
    publish's own, so a blockmap exists for every publish and for no other run."""
    jobs = _jobs(MAC_WORKFLOW)
    blockmap = jobs["blockmap"]
    assert blockmap.get("permissions") == {"contents": "read"}
    assert "environment" not in blockmap
    assert blockmap["if"] == jobs["publish"]["if"]
    assert "blockmap" in jobs["publish"]["needs"]


def test_a_failed_blockmap_job_never_holds_the_release() -> None:
    """A missing blockmap makes that version's updates full downloads, which is
    what every mac update was before it existed. It must not stop the feed."""
    jobs = _jobs(MAC_WORKFLOW)
    assert "needs.blockmap" not in jobs["publish"]["if"]
    # A failed job would still fail the workflow its callers gate the GitHub
    # release and the promotion record on.
    assert jobs["blockmap"].get("continue-on-error") is True
    steps = _steps(MAC_WORKFLOW, "publish")
    for name in ("Download update blockmap", "Publish update blockmap"):
        assert _step(steps, name).get("continue-on-error") is True, name


def test_mac_blockmap_is_published_beside_the_zip_before_the_feed() -> None:
    steps = _steps(MAC_WORKFLOW, "publish")
    zip_pub = _step_index(steps, "Publish notarized artifact to distribution bucket")
    blockmap_pub = _step_index(steps, "Publish update blockmap")
    feed = _step_index(steps, "Write update feed")
    assert zip_pub < blockmap_pub < feed
    run = steps[blockmap_pub]["run"]
    # MacUpdater fetches `<zip url>.blockmap`; any other key is never read.
    assert '--key "${DESKTOP_KEY}.blockmap"' in run
    assert "public, max-age=31536000, immutable" in run
    assert "--if-none-match" in run


def test_mac_blockmap_is_published_only_for_the_bytes_it_describes() -> None:
    """A blockmap for other bytes makes the client rebuild a zip whose sha512
    fails, so the update is refused. Both pairings are checked before the
    write: the blockmap's record against the local zip, and, on a re-run that
    kept an earlier zip, the served bytes against the local zip."""
    run = _step(_steps(MAC_WORKFLOW, "publish"), "Publish update blockmap")["run"]
    assert "openssl dgst -sha512 -binary" in run and "base64 -w 0" in run
    assert '"$BUILT_FROM" != "$LOCAL_SHA512"' in run
    assert 'if [ "$ZIP_PUT" = "kept" ]' in run
    assert '"$SERVED_SHA512" != "$LOCAL_SHA512"' in run
    zip_run = _step(
        _steps(MAC_WORKFLOW, "publish"), "Publish notarized artifact to distribution bucket"
    )["run"]
    assert "ZIP_PUT=kept" in zip_run and 'echo "ZIP_PUT=${ZIP_PUT}" >> "$GITHUB_ENV"' in zip_run


def test_mac_blockmap_comes_from_the_pinned_electron_builder() -> None:
    """The client compares old and new blockmaps block by block, so every
    version's must come from the same chunker: electron-builder's own, at the
    exact version the build pins. A separate .blockmap file is gzip, which is
    what electron-updater gunzips."""
    import json

    electron = ROOT / "website" / "electron"
    script = (electron / "scripts" / "build-zip-blockmap.js").read_text(encoding="utf-8")
    assert "require('app-builder-lib/out/targets/blockmap/blockmap')" in script
    assert "buildBlockMap(zip, 'gzip', outBlockmap)" in script
    pinned = json.loads((electron / "package.json").read_text(encoding="utf-8"))
    builder = pinned["devDependencies"]["electron-builder"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", builder), "electron-builder must stay pinned exact"
    lock = json.loads((electron / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"]["node_modules/app-builder-lib"]["version"] == builder
    steps = _steps(MAC_WORKFLOW, "blockmap")
    install = _step(steps, "Install the pinned electron-builder")
    assert install["working-directory"] == "website/electron"
    assert install["run"].startswith("npm ci --ignore-scripts")
