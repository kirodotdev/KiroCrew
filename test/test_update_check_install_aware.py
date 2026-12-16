"""The gateway update check must work — and fail honestly — on BOTH install layouts.

Before this, ``_do_update_check`` was git-only: a wheel install (the ``cli.sh``
managed venv, a cloud tarball) hit an early ``return``, the module cache stayed at
its initial ``available: False``, and the dashboard rendered "you're on the latest
version" for a check that had never run. Independently, the old ``_version_tuple``
coerced any prerelease to ``(0,)``, so ``0.1.2rc3`` and ``0.1.3rc2`` compared
EQUAL and no rc-to-rc step was ever detected.

These tests pin both halves plus the contract that makes the UI safe: a check that
could not complete sets ``error`` and leaves ``checked`` False.

This module pins the version ordering, channel resolution and a pending lane move, the
wheel and git checks with their honest failures, the feed's ``min_version`` floor,
externally managed installs and the check's rate limit. The unattended apply (the wheel
guard and ``auto_update_effect``) and the command-managed check live in
``test_update_check_install_aware_auto_apply.py``, and the recurring check loop with the
restart boundary's background-work contract in
``test_update_check_install_aware_background_work.py``; the shared autouse fixture in
``update_check_install_aware_helpers.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from unittest.mock import MagicMock

import aiohttp
import pytest
from update_check_install_aware_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _wheel_install,
)

from kiro_crew.dashboard.handlers import updates
from kiro_crew.platform import update_capability, update_layout
from kiro_crew.testing.wait import await_until

# A well-formed manifest, shaped like the real feed document.
_FEED_TEMPLATE = {
    "algorithm": "RSASSA_PKCS1_V1_5_SHA_256",
    "channel": "insider",
    "key_id": "sha256:d3a83f0c",
    "pub_date": "2026-08-05T07:49:33Z",
    "python_requires": ">=3.10",
    "schema": "kirocrew-cli-artifact-manifest-v1",
    "sha256": "ea681adb",
    "signature": "V9MGrlYt",
    "version": "0.1.3rc2",
    "wheel_url": "https://download.crew.kiro.dev/cli/insider/0.1.3rc2/x.whl",
}


def _init_repo(path) -> None:
    """Make *path* the top level of a real git working tree.

    Detection asks git and anchors the answer to this exact directory, so a
    fabricated ``.git`` entry does not stand in for a repository.
    """
    subprocess.run(
        ["git", "init", "-q"], cwd=str(path), check=True, capture_output=True, timeout=30
    )


def _pin_probe_git(monkeypatch, tmp_path):
    """Resolve the worktree probe's git to a fake under ``tmp_path``.

    ``update_capability._git_toplevel`` finds git through ``trusted_git_bin``
    (fixed install directories, never PATH) and asks ``rev-parse --show-toplevel``
    about the install root. Left alone, that is the HOST's git running from the
    test process -- and on a host that keeps git outside those directories the
    probe silently degrades to the on-disk fallback, so which branch a test
    exercised depended on the machine. The fake answers the one question the
    probe asks the way git does: the ``-C`` root itself when it carries ``.git``,
    exit 128 otherwise. Every argv it sees is appended to ``git-calls.log``
    beside it. The probe's own reading of real repositories is covered in
    ``test_update_capability.py``; here the install shape is a precondition.
    """
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    log = bin_dir / "git-calls.log"
    if os.name == "nt":
        fake = bin_dir / "git.cmd"
        fake.write_text(
            "@echo off\r\n"
            f'echo %* >> "{log}"\r\n'
            ":loop\r\n"
            'if "%~1"=="" goto miss\r\n'
            'if "%~1"=="-C" (\r\n'
            '  if exist "%~2\\.git" (echo %~2& exit /b 0)\r\n'
            "  goto miss\r\n"
            ")\r\n"
            "shift\r\n"
            "goto loop\r\n"
            ":miss\r\n"
            "echo fatal: not a git repository 1>&2\r\n"
            "exit /b 128\r\n",
            encoding="utf-8",
        )
    else:
        fake = bin_dir / "git"
        fake.write_text(
            "#!/bin/sh\n"
            f'printf \'%s\\n\' "$*" >> "{log}"\n'
            "root=\n"
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = "-C" ]; then root=$2; shift; fi\n'
            "  shift\n"
            "done\n"
            'if [ -n "$root" ] && [ -e "$root/.git" ]; then printf \'%s\\n\' "$root"; exit 0; fi\n'
            "echo 'fatal: not a git repository' >&2\n"
            "exit 128\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
    monkeypatch.setattr("kiro_crew.platform.update_capability.trusted_git_bin", lambda: str(fake))
    return fake


def _manifest(**overrides: object) -> bytes:
    body = dict(_FEED_TEMPLATE)
    body.update(overrides)
    return json.dumps(body).encode()


def _request() -> MagicMock:
    """A request stub for ``api_update_check``: only ``.app["state"]`` is read."""
    req = MagicMock()
    state = MagicMock()
    state._background_tasks = set()
    req.app = {"state": state}
    return req


def _stub_feed(monkeypatch, *, status: int = 200, body: bytes | None = None, exc=None):
    """Replace the single network seam. Records the URL that was requested."""
    seen: dict[str, str] = {}

    async def _fake(url: str) -> tuple[int, bytes]:
        # The first request is the manifest; the optional announcement follows it.
        seen.setdefault("url", url)
        if exc is not None:
            raise exc
        return status, _manifest() if body is None else body

    monkeypatch.setattr(updates, "_fetch_feed_bytes", _fake)
    return seen


def _stub_lanes(monkeypatch, **bodies: bytes) -> list[str]:
    """Answer each lane's CLI manifest by lane name; records the lanes requested, in order."""
    seen: list[str] = []

    async def _fake(url: str) -> tuple[int, bytes]:
        lane = url.split("/feed/")[1].split("/")[0]
        seen.append(lane)
        return 200, bodies[lane]

    monkeypatch.setattr(updates, "_fetch_feed_bytes", _fake)
    return seen


class TestVersionOrdering:
    """PEP 440 ordering, which the old ``_version_tuple`` could not express."""

    def test_full_prerelease_chain_is_strictly_increasing(self):
        chain = [
            "0.1.2.dev20260805085917",
            "0.1.2a1",
            "0.1.2b2",
            "0.1.2rc1.dev3",
            "0.1.2rc1",
            "0.1.2rc3",
            "0.1.2",
            "0.1.2.post1",
            "0.1.3rc2",
            "0.1.3",
        ]
        for lower, higher in zip(chain, chain[1:]):
            assert updates._is_newer(higher, lower) is True, f"{higher} !> {lower}"
            assert updates._is_newer(lower, higher) is False, f"{lower} > {higher}"

    def test_the_exact_regression_rc_to_rc(self):
        # The reported case: gateway on 0.1.2rc3, insider feed at 0.1.3rc2. The old
        # comparator read both as (0,) and answered "up to date".
        assert updates._is_newer("0.1.3rc2", "0.1.2rc3") is True

    def test_identical_versions_are_not_newer(self):
        assert updates._is_newer("0.1.2rc3", "0.1.2rc3") is False

    def test_release_cores_are_zero_padded(self):
        assert updates._is_newer("0.1", "0.1.0") is False
        assert updates._is_newer("0.1.0", "0.1") is False
        assert updates._is_newer("0.1.0.1", "0.1") is True

    def test_semver_style_suffix_sorts_below_its_release(self):
        # The desktop lane stamps 0.3.0-insider.2 / 0.3.0-nightly.<stamp>.
        assert updates._is_newer("0.3.0", "0.3.0-insider.2") is True
        assert updates._is_newer("0.3.0-insider.3", "0.3.0-insider.2") is True
        assert updates._is_newer("0.3.0-insider.2", "0.3.0") is False

    def test_leading_v_is_tolerated(self):
        assert updates._is_newer("v0.1.3", "0.1.2") is True

    @pytest.mark.parametrize("junk", ["", "   ", "latest", "abc.def", None])
    def test_unparseable_returns_none_not_a_verdict(self, junk):
        assert updates._version_key(junk) is None
        assert updates._is_newer("0.1.3", junk) is None
        assert updates._is_newer(junk, "0.1.3") is None


class TestChannelResolution:
    def test_reads_the_channel_file_the_installer_wrote(self, tmp_path, monkeypatch):
        (tmp_path / "channel").write_text("  Insider \n")
        monkeypatch.setattr(update_layout, "data_home", lambda: tmp_path)
        assert updates._release_channel() == "insider"

    def test_missing_file_falls_back_to_stable(self, tmp_path, monkeypatch):
        monkeypatch.setattr(update_layout, "data_home", lambda: tmp_path / "nope")
        assert updates._release_channel() == "stable"

    def test_junk_falls_back_to_stable(self, tmp_path, monkeypatch):
        (tmp_path / "channel").write_text("../../etc/passwd")
        monkeypatch.setattr(update_layout, "data_home", lambda: tmp_path)
        assert updates._release_channel() == "stable"

    def test_remediation_command_always_names_the_channel(self, monkeypatch):
        # cli.sh defaults to stable and never reads the channel file, so a bare
        # re-run would silently move an insider install onto the stable lane.
        capability = update_capability.derive_capability(install_root="", dist="wheel")
        assert capability.remediation is not None
        cmd = capability.remediation["command"]
        assert "--channel insider" in cmd
        assert "curl -fsSL --proto '=https'" in cmd
        assert "/cli.sh" in cmd
        # The invariant is that the DOWNLOAD's failure fails the command. The
        # shared builder fetches to a temp file before running it (a pipe reported
        # only sh's status, hiding a failed download), so a pipe fed from an
        # already-checked variable preserves that; only a bare `curl … | sh`
        # would report just sh's status.
        assert '_kc_body="$(curl' in cmd, "curl must not feed sh directly"

    def test_remediation_command_pins_https(self, monkeypatch):
        # The string is copied into a shell and runs an installer, and the base is
        # overridable via KIROCREW_CDN_BASE. Without --proto '=https' an http://
        # override yields a command that fetches a script in plaintext and
        # executes it — an on-path attacker could swap the installer. curl
        # refuses the scheme even when the override is plaintext.
        monkeypatch.setenv("KIROCREW_CDN_BASE", "http://evil.example")
        capability = update_capability.derive_capability(install_root="", dist="wheel")
        assert capability.remediation is not None
        assert "--proto '=https'" in capability.remediation["command"]

    def test_cdn_override_moves_check_and_command_together(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_CDN_BASE", "https://cdn.example/")
        feed, artifact = updates._cdn_bases()
        assert feed == artifact == "https://cdn.example"


class TestWheelInstallCheck:
    def test_reports_available_against_the_channel_feed(self, monkeypatch):
        seen = _stub_feed(monkeypatch, body=_manifest(version="0.1.3rc2"))
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert seen["url"] == "https://updates.crew.kiro.dev/feed/insider/latest-cli.json"
        assert info["update_available"] is True
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None
        assert info["latest_version"] == "0.1.3rc2"
        assert info["managed_by"] == "kirocrew"
        assert info["can_apply"] is False
        assert info["channel"] == "insider"
        assert "--channel insider" in updates.remediation_command(info)

    def test_a_switch_mid_check_cannot_pair_one_lane_with_the_other_s_command(self, monkeypatch):
        """The capability's command and the reported channel are read separately.

        `derive_capability` composes the installer command from the channel at
        DERIVATION time; the feed check reads the channel again to build the URL. A
        switch (the endpoint, or `cli.sh` writing the file directly) landing between
        the two can publish the new lane's name beside the OLD lane's command —
        and the command is the half the user acts on, so copy-pasting it would move
        the install straight back.
        """
        # Only the DERIVATION-time read is redirected: `updates` binds
        # `release_channel` at import, while `derive_capability` imports it inside the
        # call, so patching the module attribute reaches one and not the other. That
        # asymmetry is precisely the production race — two reads, two moments.
        monkeypatch.setattr("kiro_crew.platform.update_layout.release_channel", lambda: "stable")
        _stub_feed(monkeypatch, body=_manifest(version="0.1.3rc2"))
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        command = updates.remediation_command(info)
        # The invariant is the PAIR, not any particular lane: whatever channel the
        # check reports, the command it offers must name that same channel.
        assert (
            f"--channel {info['channel']}" in command
        ), f"reported channel {info['channel']!r} paired with command {command!r}"
        assert "stable" not in command

    def test_reports_up_to_date_only_after_a_real_comparison(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(version="0.1.2rc3"))
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is False
        assert info["check_status"] == "succeeded"  # THIS is what licenses the UI success line
        assert info["error_code"] is None

    def test_never_surfaces_installable_artifact_metadata(self, monkeypatch):
        _stub_feed(monkeypatch)
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        # The manifest signature is NOT verified here, so nothing that could
        # redirect an install may leave this function.
        blob = json.dumps(info)
        assert "wheel_url" not in info
        assert "sha256" not in info
        assert "signature" not in info
        assert _FEED_TEMPLATE["wheel_url"] not in blob
        assert str(_FEED_TEMPLATE["sha256"]) not in blob

    def test_keeps_the_publication_date_when_well_formed(self, monkeypatch):
        _stub_feed(monkeypatch)
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        asyncio.run(updates._do_update_check())
        assert updates.get_update_info()["latest_pub_date"] == "2026-08-05T07:49:33Z"

    def test_drops_a_malformed_publication_date_without_failing(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(pub_date="<script>x</script>"))
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert "latest_pub_date" not in info
        assert info["check_status"] == "succeeded"  # optional field, not a hard failure


class TestChannelMovePending:
    """The running build is ahead of everything the FOLLOWED lane publishes.

    That is the state a channel switcher leaves behind on an install whose bytes
    it cannot replace: the feed answers honestly ("nothing newer for you"), and
    the panel must still say the install is not on the chosen lane yet. It is
    derived from the feed comparison rather than from the version's prerelease
    stamp because promotion never re-stamps -- see ``_channel_move_pending``.
    """

    def _run(self, monkeypatch, tmp_path, *, channel: str, local: str, remote: str) -> dict:
        (tmp_path / "channel").write_text(f"{channel}\n")
        _stub_feed(monkeypatch, body=_manifest(channel=channel, version=remote))
        monkeypatch.setattr(updates, "_local_version", local)
        asyncio.run(updates._do_update_check())
        return updates.get_update_info()

    def test_insider_bytes_following_stable_report_a_pending_move(self, monkeypatch, tmp_path):
        info = self._run(
            monkeypatch, tmp_path, channel="stable", local="0.5.0rc3", remote="0.4.1rc1"
        )
        assert info["channel_move_pending"] is True
        # No update is available, and that is not a contradiction: the lane has
        # nothing NEWER. Both facts ride the status frame so the panel can show
        # "not on stable yet" instead of a green "up to date".
        assert info["update_available"] is False
        fields = updates.status_update_fields()
        assert fields["update_channel_move_pending"] is True
        assert fields["update_channel"] == "stable"
        # The move's target, folded for display, so the note can name it.
        assert fields["update_latest_version_display"] == "0.4.1"
        # ...and the running build keeps its own stamp rather than being renamed
        # to a stable release that was never published.
        assert fields["version_display"] == "0.5.0rc3"

    def test_a_promoted_stable_install_is_not_mid_switch(self, monkeypatch, tmp_path):
        # The regression this predicate exists for: comparing the followed channel
        # against the version-derived lane reported `insider != stable` here, so
        # the whole promoted-stable population saw the switch note permanently.
        info = self._run(
            monkeypatch, tmp_path, channel="stable", local="0.4.1rc1", remote="0.4.1rc1"
        )
        assert info["channel_move_pending"] is False
        assert updates.status_update_fields()["version_display"] == "0.4.1"

    def test_running_behind_is_an_update_not_a_move(self, monkeypatch, tmp_path):
        info = self._run(
            monkeypatch, tmp_path, channel="stable", local="0.4.0rc14", remote="0.4.1rc1"
        )
        assert info["update_available"] is True
        assert info["channel_move_pending"] is False

    def test_nightly_bytes_following_stable_report_a_pending_move(self, monkeypatch, tmp_path):
        info = self._run(
            monkeypatch,
            tmp_path,
            channel="stable",
            local="0.6.0.dev20260829060906",
            remote="0.4.1rc1",
        )
        assert info["channel_move_pending"] is True

    def test_a_failed_check_reports_no_move(self, monkeypatch, tmp_path):
        (tmp_path / "channel").write_text("stable\n")
        _stub_feed(monkeypatch, status=503)
        monkeypatch.setattr(updates, "_local_version", "0.5.0rc3")
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["check_status"] == "failed"
        # A verdict the check never reached must not be inferred from the stamp.
        assert info["channel_move_pending"] is False
        assert updates.status_update_fields()["version_display"] == "0.5.0"


class TestFeedMinVersion:
    """The feed's optional ``min_version`` floor drives the mandatory-update verdict.

    The floor coerces the UI, so unlike the rest of the manifest it is honored
    only when the manifest signature verifies (``platform/feed_trust.py``,
    stubbed here — its own crypto behaviour is pinned by ``test_feed_trust``).
    Every failure — malformed, inconsistent, unverified — DROPS the floor
    (never a failed check) and degrades to the ordinary dismissible prompt.
    """

    @pytest.fixture(autouse=True)
    def _verified_signature(self, monkeypatch):
        """Default the signature to VERIFIED so each test exercises one axis;
        the unverified case overrides this explicitly."""
        from kiro_crew.platform import feed_trust

        monkeypatch.setattr(feed_trust, "verify_manifest_signature", lambda _m: True)

    def test_install_below_the_floor_is_required(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(version="0.6.0", min_version="0.6.0"))
        monkeypatch.setattr(updates, "_local_version", "0.5.2")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["feed_min_version"] == "0.6.0"
        fields = updates.status_update_fields()
        assert fields["update_required"] is True
        assert fields["update_min_version"] == "0.6.0"

    def test_prerelease_of_the_floor_is_still_below_it(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(version="0.6.0", min_version="0.6.0"))
        monkeypatch.setattr(updates, "_local_version", "0.6.0rc3")
        asyncio.run(updates._do_update_check())
        assert updates.status_update_fields()["update_required"] is True

    def test_install_at_the_floor_is_not_required(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(version="0.7.0", min_version="0.6.0"))
        monkeypatch.setattr(updates, "_local_version", "0.6.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["feed_min_version"] == "0.6.0"  # kept: display may still want it
        fields = updates.status_update_fields()
        assert fields["update_required"] is False
        assert fields["update_min_version"] == ""

    def test_absent_floor_is_never_required(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(version="0.7.0"))
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        asyncio.run(updates._do_update_check())

        assert "feed_min_version" not in updates.get_update_info()
        assert updates.status_update_fields()["update_required"] is False

    @pytest.mark.parametrize("bad", ["0.6.0rc1", "v0.6.0", "abc", "", 7, None])
    def test_malformed_floor_is_dropped_not_fatal(self, monkeypatch, bad):
        _stub_feed(monkeypatch, body=_manifest(version="0.7.0", min_version=bad))
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert "feed_min_version" not in info
        assert info["check_status"] == "succeeded"  # optional field, not a hard failure
        assert updates.status_update_fields()["update_required"] is False

    def test_floor_above_the_offered_version_is_dropped(self, monkeypatch):
        """A floor the feed itself cannot satisfy is inconsistent, so it must
        not force an update loop that never terminates."""
        _stub_feed(monkeypatch, body=_manifest(version="0.6.0", min_version="0.7.0"))
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        asyncio.run(updates._do_update_check())

        assert "feed_min_version" not in updates.get_update_info()
        assert updates.status_update_fields()["update_required"] is False

    def test_unverified_signature_drops_the_floor_not_the_check(self, monkeypatch):
        """The floor coerces the UI, so a manifest whose signature does not
        verify contributes NO floor — while the ordinary (non-coercive) update
        verdict still succeeds, exactly the pre-floor posture."""
        from kiro_crew.platform import feed_trust

        monkeypatch.setattr(feed_trust, "verify_manifest_signature", lambda _m: False)
        _stub_feed(monkeypatch, body=_manifest(version="0.6.0", min_version="0.6.0"))
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert "feed_min_version" not in info
        assert info["update_available"] is True
        assert info["check_status"] == "succeeded"
        assert updates.status_update_fields()["update_required"] is False

    def test_promoted_stable_stamp_satisfies_its_own_floor(self, monkeypatch, tmp_path):
        """Promotion never re-stamps: the stable feed offers ``0.3.0rc13``
        meaning the ``0.3.0`` release. A floor of ``0.3.0`` must neither be
        dropped as above-the-offered-version nor force the very build it
        names."""
        (tmp_path / "channel").write_text("stable\n")
        _stub_feed(
            monkeypatch,
            body=_manifest(
                channel="stable",
                version="0.3.0rc13",
                min_version="0.3.0",
            ),
        )
        # An install already running the promoted stable build.
        monkeypatch.setattr(updates, "_local_version", "0.3.0rc13")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["feed_min_version"] == "0.3.0"  # floor kept, not dropped
        assert updates.status_update_fields()["update_required"] is False

        # An older stable install IS forced.
        monkeypatch.setattr(updates, "_local_version", "0.2.0rc7")
        asyncio.run(updates._do_update_check())
        assert updates.status_update_fields()["update_required"] is True

    def test_available_update_on_stable_stays_raw_for_arm_but_folds_for_display(
        self, monkeypatch, tmp_path
    ):
        """The feed check's `_update_info["latest_version"]` MUST stay the raw
        stamp (``0.4.0rc14``): `api_update_arm` arms against it verbatim, and
        the shadow-venv apply step compares it byte-for-byte against the
        installed build's own `__version__`, which is never folded either
        (promotion never re-stamps the bytes). A folded value there would make
        every stable in-app apply fail with a version mismatch.

        The clean release version for the About panel comes from a SEPARATE
        display-only field on the `/api/update/check` response,
        `latest_version_display`, folded the same way `_display_local_version`
        folds the running build."""
        (tmp_path / "channel").write_text("stable\n")
        _stub_feed(
            monkeypatch,
            body=_manifest(channel="stable", version="0.4.0rc14"),
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["channel"] == "stable"
        assert info["check_status"] == "succeeded"
        assert info["latest_version"] == "0.4.0rc14"  # RAW -- what arm/apply use

        resp = asyncio.run(updates.api_update_check(_request()))
        payload = json.loads(resp.body.decode())
        assert payload["latest_version"] == "0.4.0rc14"  # still raw on the wire
        assert payload["latest_version_display"] == "0.4.0"  # folded for display

        # Same fold applies on the unparseable-local-version failure branch,
        # and `latest_version` there stays raw too.
        monkeypatch.setattr(updates, "_local_version", "not-a-version")
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["check_status"] == "failed"
        assert info["latest_version"] == "0.4.0rc14"
        resp = asyncio.run(updates.api_update_check(_request()))
        payload = json.loads(resp.body.decode())
        assert payload["latest_version_display"] == "0.4.0"

        # An insider feed keeps its full stamp everywhere -- the fold is
        # stable-only, both raw and display agree.
        (tmp_path / "channel").write_text("insider\n")
        _stub_feed(
            monkeypatch,
            body=_manifest(channel="insider", version="0.4.0-insider.14"),
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["channel"] == "insider"
        assert info["latest_version"] == "0.4.0-insider.14"
        resp = asyncio.run(updates.api_update_check(_request()))
        payload = json.loads(resp.body.decode())
        assert payload["latest_version_display"] == "0.4.0-insider.14"

    def test_governance_pin_alone_also_reads_required(self, monkeypatch):
        """The two authorities are OR'd: the enterprise pin needs no feed floor."""
        _stub_feed(monkeypatch, body=_manifest(version="0.7.0"))
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        monkeypatch.setattr(updates, "update_required", lambda _v: True)
        monkeypatch.setattr(updates, "min_version", lambda: "0.5.0")
        asyncio.run(updates._do_update_check())

        fields = updates.status_update_fields()
        assert fields["update_required"] is True
        assert fields["update_min_version"] == "0.5.0"

    @pytest.mark.parametrize(
        ("governance", "feed", "shown"),
        [
            ("0.5.0", "0.6.0", "0.6.0"),  # feed floor is higher — it binds
            ("0.6.0", "0.5.0", "0.6.0"),  # governance floor is higher
        ],
    )
    def test_both_floors_show_the_higher_one(self, monkeypatch, governance, feed, shown):
        """Naming the lower floor would send the user to a version that still
        sits below the other authority's floor."""
        _stub_feed(monkeypatch, body=_manifest(version="0.7.0", min_version=feed))
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        monkeypatch.setattr(updates, "update_required", lambda _v: True)
        monkeypatch.setattr(updates, "min_version", lambda: governance)
        asyncio.run(updates._do_update_check())

        fields = updates.status_update_fields()
        assert fields["update_required"] is True
        assert fields["update_min_version"] == shown


class TestWheelInstallFailuresAreHonest:
    """Every failure must set ``error`` and leave ``checked`` False."""

    def _assert_failed(self, code: str) -> None:
        info = updates.get_update_info()
        assert info["error_code"] == code
        assert info["check_status"] == "failed"
        # No verdict, not a negative one: a failed check must never be
        # readable as "up to date".
        assert info["update_available"] is None
        # The install is still identified, so the UI can still tell the user HOW
        # to update even when it could not learn WHETHER to.
        assert info["managed_by"] == "kirocrew"
        assert "--channel insider" in updates.remediation_command(info)

    def test_network_error(self, monkeypatch):
        _stub_feed(monkeypatch, exc=aiohttp.ClientConnectionError("boom"))
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_unreachable")

    def test_timeout(self, monkeypatch):
        _stub_feed(monkeypatch, exc=asyncio.TimeoutError())
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_unreachable")

    def test_http_error_status(self, monkeypatch):
        _stub_feed(monkeypatch, status=403, body=b"<html>denied</html>")
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_unreachable")

    def test_not_json(self, monkeypatch):
        _stub_feed(monkeypatch, body=b"not json at all")
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_malformed")

    def test_json_but_not_an_object(self, monkeypatch):
        _stub_feed(monkeypatch, body=b'["a", "list"]')
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_malformed")

    def test_wrong_schema(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(schema="something-else-v9"))
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_malformed")

    def test_channel_mismatch_is_refused(self, monkeypatch):
        # A mis-wired or swapped feed must not advertise another lane's build.
        _stub_feed(monkeypatch, body=_manifest(channel="stable"))
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_malformed")

    @pytest.mark.parametrize(
        "bad",
        ["", "0.1.3 rc2", "<b>0.1.3</b>", "0.1.3/../..", "x" * 65],
    )
    def test_version_charset_is_validated(self, monkeypatch, bad):
        _stub_feed(monkeypatch, body=_manifest(version=bad))
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_malformed")

    def test_missing_version(self, monkeypatch):
        body = dict(_FEED_TEMPLATE)
        body.pop("version")
        _stub_feed(monkeypatch, body=json.dumps(body).encode())
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_malformed")

    def test_oversized_body_is_detected_not_truncated(self, monkeypatch):
        padded = dict(_FEED_TEMPLATE)
        padded["signature"] = "A" * (updates._FEED_MAX_BYTES + 100)
        _stub_feed(monkeypatch, body=json.dumps(padded).encode())
        asyncio.run(updates._do_update_check())
        self._assert_failed("feed_malformed")

    def test_unparseable_local_version_is_not_up_to_date(self, monkeypatch):
        _stub_feed(monkeypatch)
        monkeypatch.setattr(updates, "_local_version", "not-a-version")
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["error_code"] == "version_unparseable"
        assert info["check_status"] == "failed"
        # No verdict, not a negative one: a failed check must never be
        # readable as "up to date".
        assert info["update_available"] is None

    def test_stale_state_never_survives_a_later_failure(self, monkeypatch):
        _stub_feed(monkeypatch, body=_manifest(version="0.1.3rc2"))
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        asyncio.run(updates._do_update_check())
        assert updates.get_update_info()["latest_version"] == "0.1.3rc2"

        _stub_feed(monkeypatch, exc=aiohttp.ClientConnectionError("boom"))
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["latest_version"] == ""  # no half-truth beside a fresh error
        # No verdict, not a negative one: a failed check must never be
        # readable as "up to date".
        assert info["update_available"] is None
        assert info["error_code"] == "feed_unreachable"


class TestGitCheckoutStillWorks:
    @pytest.fixture
    def _git_install(self, monkeypatch, tmp_path):
        _init_repo(tmp_path)
        _pin_probe_git(monkeypatch, tmp_path)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        # These tests exercise the CHECK against a scripted git; the process
        # running them does not load kiro_crew from tmp_path, so the provenance
        # half of the git-lane gate is declared rather than derived.
        monkeypatch.setattr(
            "kiro_crew.platform.update_capability.running_from_checkout",
            lambda root, **kw: True,
        )
        return tmp_path

    @staticmethod
    def _git_script(monkeypatch, outputs: list[tuple[int, bytes]]):
        """Adapt a positional git sequence to the isolated-fetch flow.

        Tests pass a six-entry positional sequence (``git fetch``, ``rev-parse
        HEAD``, ``rev-parse @{u}``, ``rev-list``, ``git show``, ``git diff``).
        Two of those are not ``create_subprocess_exec`` calls: the fetch runs
        through the shared isolated helper, and the upstream is resolved from
        config. So the fetch entry drives the stubbed helper (a non-zero rc is a
        failed fetch), the ``rev-parse @{u}`` entry supplies the fetched OID the
        helper returns, and the remaining entries feed the checkout's own read
        spawns (``rev-parse HEAD``, the divergence ``rev-list``, ``show``,
        ``diff``) in order.
        """
        remaining = list(outputs)
        fetch_entry = remaining.pop(0)
        fetch_ok = fetch_entry[0] == 0
        remote_sha = ""
        if fetch_ok and len(remaining) >= 2:
            # The old `rev-parse @{u}` output is the fetched tip the helper pins.
            remote_sha = remaining.pop(1)[1].decode().strip()

        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(updates, "repo_exec_config_reason", lambda _proj: "")
        monkeypatch.setattr(updates, "upstream_remote_and_branch", lambda _proj: ("origin", "main"))

        async def _fetch(*_args, **_kwargs):
            calls.append(("fetch",))
            return remote_sha if fetch_ok else None

        monkeypatch.setattr(updates, "fetch_and_pin_upstream", _fetch)

        queue = list(remaining)  # [rev-parse HEAD, rev-list, show, diff]

        async def _exec(*args, **kwargs):
            calls.append(tuple(args))
            rc, out = queue.pop(0) if queue else (0, b"")

            class _Proc:
                returncode = rc

                async def communicate(self):
                    return (out, b"")

            return _Proc()

        monkeypatch.setattr(updates.asyncio, "create_subprocess_exec", _exec)
        return calls

    def test_detects_a_prerelease_bump_the_old_comparator_missed(self, _git_install, monkeypatch):
        calls = self._git_script(
            monkeypatch,
            [
                (0, b""),  # git fetch
                (0, b"aaaa\n"),  # rev-parse HEAD
                (0, b"bbbb\n"),  # rev-parse @{u}
                (0, b"0\t1\n"),  # rev-list --count --left-right HEAD...@{u}
                (0, b'__version__ = "0.1.3rc2"\n'),  # git show
                (0, b"+### 0.1.3rc2\n+- thing\n"),  # git diff CHANGELOG.md
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["managed_by"] == "git"
        assert info["can_apply"] is True
        assert info["update_available"] is True
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None
        assert info["latest_version"] == "0.1.3rc2"
        assert "### 0.1.3rc2" in str(info["changes"])
        assert info["channel"] == ""
        # A checkout's remediation is the CLI command, not an installer re-run.
        assert updates.remediation_command(info) == "kirocrew update"
        assert any("fetch" in c for c in calls)

    def test_commits_behind_with_an_unchanged_version_is_an_update(self, _git_install, monkeypatch):
        """The reported bug: 219 commits behind, both sides still ``0.3.0``.

        ``__version__`` is bumped only at a release, so comparing version
        strings reported "you're on the latest version" to a checkout days of
        merges behind ``origin/main`` — for as long as the next bump took.
        """
        self._git_script(
            monkeypatch,
            [
                (0, b""),  # git fetch
                (0, b"aaaa\n"),  # rev-parse HEAD
                (0, b"bbbb\n"),  # rev-parse @{u}
                (0, b"0\t219\n"),  # rev-list: 0 ahead, 219 behind
                (0, b'__version__ = "0.3.0"\n'),  # git show — SAME version
                (0, b""),  # git diff CHANGELOG.md
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is True
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None

    def test_ahead_after_a_version_bump_pull_is_not_an_update(self, _git_install, monkeypatch):
        """A checkout that pulled a bump and committed on top must not be reset.

        Its upstream still reads NEWER than the version this process imported,
        so an ungated version signal marks it available and the unattended
        ``_auto_apply_update`` resets hard onto the upstream, dropping the local
        commits. The version signal only ever meant "pull landed, restart
        pending", which is ``local_sha == remote_sha``.
        """
        self._git_script(
            monkeypatch,
            [
                (0, b""),  # git fetch
                (0, b"dddd\n"),  # rev-parse HEAD — local commits on top
                (0, b"bbbb\n"),  # rev-parse @{u}
                (0, b"2\t0\n"),  # rev-list: 2 ahead, 0 behind
                (0, b'__version__ = "0.4.0"\n'),  # git show — upstream bumped
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is False
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None

    def test_a_pull_awaiting_a_restart_is_still_reported(self, _git_install, monkeypatch):
        """The version signal's real case survives the gate: shas agree.

        The pull landed, so HEAD == upstream and there is no commit distance;
        only the imported ``__version__`` is stale. Applying here is a restart,
        not a reset, so this must still light up.
        """
        self._git_script(
            monkeypatch,
            [
                (0, b""),  # git fetch
                (0, b"eeee\n"),  # rev-parse HEAD
                (0, b"eeee\n"),  # rev-parse @{u} — SAME sha
                (0, b"0\t0\n"),  # rev-list: level with upstream
                (0, b'__version__ = "0.4.0"\n'),  # git show — on-disk is newer
                (0, b""),  # git diff CHANGELOG.md
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is True
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None

    def test_a_diverged_checkout_is_not_offered_a_destructive_update(
        self, _git_install, monkeypatch
    ):
        """Behind AND ahead: an update here would discard the local commits.

        ``GatewayOrchestrator._auto_apply_update`` applies ``git fetch`` +
        ``git reset --hard`` unattended under ``auto_update``, so a diverged
        branch offered an update loses its own commits with no prompt. Only a
        fast-forwardable checkout is offered one.
        """
        self._git_script(
            monkeypatch,
            [
                (0, b""),  # git fetch
                (0, b"cccc\n"),  # rev-parse HEAD
                (0, b"bbbb\n"),  # rev-parse @{u}
                (0, b"3\t219\n"),  # rev-list: 3 ahead, 219 behind — DIVERGED
                (0, b'__version__ = "0.3.0"\n'),  # git show
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is False
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None

    def test_a_diverged_checkout_reports_its_commit_distance(self, _git_install, monkeypatch):
        """Diverged is its own wire state, not a quieter "up to date".

        ``update_available: False`` alone is what BOTH a current checkout and a
        diverged one report, so the counts are the only signal the panel has to
        say "rebase or merge" instead of "you're on the latest version". The
        availability assertion rides along on purpose: populating the counts
        must not loosen the no-auto-apply property the diverged case exists to
        protect.
        """
        self._git_script(
            monkeypatch,
            [
                (0, b""),  # git fetch
                (0, b"cccc\n"),  # rev-parse HEAD
                (0, b"bbbb\n"),  # rev-parse @{u}
                (0, b"3\t219\n"),  # rev-list: 3 ahead, 219 behind — DIVERGED
                (0, b'__version__ = "0.3.0"\n'),  # git show
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["commits_ahead"] == 3
        assert info["commits_behind"] == 219
        assert info["update_available"] is False
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None

    def test_a_checkout_only_ahead_is_up_to_date(self, _git_install, monkeypatch):
        """Unpushed local commits are not an update to offer.

        ``HEAD != @{u}`` is also true for a checkout that is merely AHEAD, and
        the unattended apply path resets hard to the remote, so treating that as
        an update would recommend discarding the user's own commits.
        """
        self._git_script(
            monkeypatch,
            [
                (0, b""),  # git fetch
                (0, b"cccc\n"),  # rev-parse HEAD — ahead of upstream
                (0, b"aaaa\n"),  # rev-parse @{u}
                (0, b"2\t0\n"),  # rev-list: 2 ahead, 0 behind
                (0, b'__version__ = "0.3.0"\n'),  # git show
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is False
        assert info["check_status"] == "succeeded"
        assert info["error_code"] is None

    def test_an_unparseable_version_does_not_discard_a_commit_distance_verdict(
        self, _git_install, monkeypatch
    ):
        """``behind > 0`` answers on its own, so a junk version is not fatal."""
        self._git_script(
            monkeypatch,
            [
                (0, b""),
                (0, b"aaaa\n"),
                (0, b"bbbb\n"),
                (0, b"0\t4\n"),
                (0, b'__version__ = "not-a-version"\n'),
                (0, b""),
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.3.0")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is True
        assert info["error_code"] is None

    def test_git_fetch_failure_is_reported_not_swallowed(self, _git_install, monkeypatch):
        self._git_script(monkeypatch, [(128, b"")])
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["error_code"] == "git_fetch_failed"
        assert info["check_status"] == "failed"
        assert info["managed_by"] == "git"

    @pytest.mark.parametrize(
        "rev_list_result",
        [
            (128, b""),  # rev-list itself failed
            (0, b"garbage\n"),  # output that is not two integer counts
        ],
        ids=["git_failed", "unparseable"],
    )
    def test_an_unreadable_commit_distance_fails_the_check(
        self, _git_install, monkeypatch, rev_list_result
    ):
        """A check that could not count must not answer "up to date".

        The unattended auto-apply reads this verdict, so an unreadable
        distance surfacing as ``update_available: False`` with a clean status
        would be a silently wrong answer, and one surfacing as available
        would offer a pull the guard never validated.
        """
        self._git_script(
            monkeypatch,
            [(0, b""), (0, b"aaaa\n"), (0, b"bbbb\n"), rev_list_result],
        )
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["check_status"] == "failed"
        assert info["error_code"] == "git_read_failed"
        assert not info["update_available"]

    def test_missing_upstream_is_reported_not_up_to_date(self, _git_install, monkeypatch):
        self._git_script(
            monkeypatch,
            [(0, b""), (0, b"aaaa\n"), (0, b"")],  # no @{u}
        )
        asyncio.run(updates._do_update_check())
        info = updates.get_update_info()
        assert info["error_code"] == "git_read_failed"
        assert info["check_status"] == "failed"

    def test_unreadable_remote_version_is_reported(self, _git_install, monkeypatch):
        self._git_script(
            monkeypatch,
            [
                (0, b""),
                (0, b"aaaa\n"),
                (0, b"bbbb\n"),
                (0, b"0\t1\n"),
                (0, b"# no version here\n"),
            ],
        )
        asyncio.run(updates._do_update_check())
        assert updates.get_update_info()["error_code"] == "git_read_failed"

    def test_a_git_checkout_never_touches_the_feed(self, _git_install, monkeypatch):
        # The autouse conftest guard would blow up on any real fetch; this asserts
        # the branch choice explicitly rather than relying on that.
        async def _boom(url: str):  # pragma: no cover - must not be called
            raise AssertionError("git checkout must not read the release feed")

        monkeypatch.setattr(updates, "_fetch_feed_bytes", _boom)
        self._git_script(
            monkeypatch,
            [
                (0, b""),
                (0, b"aaaa\n"),
                (0, b"aaaa\n"),
                (0, b"0\t0\n"),
                (0, b'__version__ = "0.1.2rc3"\n'),
            ],
        )
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        asyncio.run(updates._do_update_check())
        assert updates.get_update_info()["check_status"] == "succeeded"


class TestExternallyManagedInstalls:
    """Desktop bundles and containers must not answer with the CLI feed.

    The desktop bundles EMBED this backend (``packaging/build-desktop.sh`` ships a
    PBS interpreter tree inside the .app / AppImage), so they run this code and
    would otherwise compare against the wrong release stream and then recommend an
    installer that does not apply. It is user-visible: the Settings nav dot is
    ``status.update_available || desktopUpdateAvailable``, so a false positive
    lights a badge whose destination reports "up to date".

    Both read the CLI manifest for one field only, the signed ``min_version``
    floor (``TestFeedFloorOnADesktopInstall``,
    ``test_update_check_container_image.py``). The feed below offers a newer
    build so that a verdict taken from it would show.
    """

    @pytest.mark.parametrize(
        ("dist", "managed_by", "reason"),
        [
            ("dmg", "electron", "managed_by_app"),
            ("appimage", "electron", "managed_by_app"),
            ("docker", "container", "managed_by_image"),
        ],
    )
    def test_defers_instead_of_guessing(self, monkeypatch, dist, managed_by, reason):
        if dist == "docker":
            # A container reads the feed to NAME a newer pullable image
            # (test_update_check_container_image.py); its verdict still defers.
            _stub_feed(monkeypatch, body=_manifest(version="0.0.1"))
        else:
            monkeypatch.setattr(updates, "_local_version", "0.5.2")
            _stub_feed(monkeypatch, body=_manifest(channel="stable", version="99.0.0"))
        monkeypatch.setattr(update_capability, "distribution", lambda: dist)
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["managed_by"] == managed_by
        # A deferral is not a failure: the app has not malfunctioned, and rendering
        # it as an error is its own lie. The reason gets its own slot.
        assert info["check_status"] == "deferred"
        assert info["unavailable_reason"] == reason
        assert info["error_code"] is None
        assert info["can_apply"] is False
        # No verdict at all, which is what keeps the nav badge quiet — and null
        # rather than False, so nothing may render "up to date" either.
        assert info["update_available"] is None
        assert info["latest_version"] == ""

    def test_a_desktop_stamp_wins_over_a_git_checkout(self, monkeypatch, tmp_path):
        # A desktop bundle ships this backend inside itself, so being pointed at a
        # checkout does not make the checkout its update surface: its own updater
        # owns the bytes, and a verdict from the CLI feed here would compare
        # against the wrong release stream.
        _init_repo(tmp_path)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        monkeypatch.setattr(update_capability, "distribution", lambda: "dmg")
        monkeypatch.setattr(updates, "_local_version", "0.5.2")
        _stub_feed(monkeypatch, body=_manifest(channel="stable", version="99.0.0"))
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["managed_by"] == "electron"
        assert info["check_status"] == "deferred"
        assert info["update_available"] is None

    @pytest.mark.parametrize("dist", ["wheel", "source"])
    def test_feed_checkable_kinds_are_matched_by_exclusion(self, monkeypatch, dist):
        # `source` is the value an UNSTAMPED wheel reports: `_build_info.py` only
        # exists in artifacts built after the stamp landed, and every CLI wheel
        # released before it carries none. An `== "wheel"` allowlist would exclude
        # exactly the already-released installs this check exists to fix.
        _stub_feed(monkeypatch, body=_manifest(version="0.1.3rc2"))
        monkeypatch.setattr(update_capability, "distribution", lambda: dist)
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        # One capability for both stamps: what a consumer acts on is who manages
        # the install, not which packaging label it happens to carry.
        assert info["managed_by"] == "kirocrew"
        assert info["update_available"] is True
        assert info["check_status"] == "succeeded"
        assert "--channel insider" in updates.remediation_command(info)


class TestFeedFloorOnADesktopInstall:
    """A desktop bundle below the feed's ``min_version`` reads as a required update.

    The bundled gateway is built from the same release as the CLI wheel, so it
    reads the floor from the CLI manifest of the lane its own build was cut
    from, and reads nothing else from it: its check still defers to the app's
    updater. The signature is stubbed as verified, as in ``TestFeedMinVersion``.
    """

    @pytest.fixture(autouse=True)
    def _desktop_bundle(self, _floor_monkeypatch):
        from kiro_crew.platform import feed_trust

        _floor_monkeypatch.setattr(feed_trust, "verify_manifest_signature", lambda _m: True)
        _floor_monkeypatch.setattr(update_capability, "distribution", lambda: "dmg")
        _floor_monkeypatch.setattr(updates, "_local_version", "0.5.2")

    @staticmethod
    def _floored(version: str = "0.7.0", floor: object = "0.6.0") -> bytes:
        return _manifest(channel="stable", version=version, min_version=floor)

    def test_desktop_below_feed_floor_is_required(self, monkeypatch):
        seen = _stub_feed(monkeypatch, body=self._floored())
        asyncio.run(updates._do_update_check())

        assert seen["url"].endswith("/feed/stable/latest-cli.json")
        info = updates.get_update_info()
        assert info["feed_min_version"] == "0.6.0"
        fields = updates.status_update_fields()
        assert fields["update_required"] is True
        assert fields["update_min_version"] == "0.6.0"
        # The floor is all the manifest contributes: no verdict, no offer.
        assert info["check_status"] == "deferred"
        assert info["unavailable_reason"] == "managed_by_app"
        assert info["update_available"] is None
        assert info["latest_version"] == ""

    @pytest.mark.parametrize(
        ("policy", "feed", "binds", "shown"),
        [
            ("0.5.5", None, True, "0.5.5"),
            (None, "0.6.0", False, "0.6.0"),
            ("0.5.5", "0.6.0", True, "0.6.0"),
        ],
        ids=["policy only", "feed only", "both floors"],
    )
    def test_the_frame_says_when_the_policy_floor_binds(
        self, monkeypatch, policy, feed, binds, shown
    ):
        # The prompt may be closed only under the feed floor alone, so the frame
        # says whether the policy floor binds, not which floor it shows.
        _stub_feed(monkeypatch, body=_manifest(channel="stable", version="0.7.0", min_version=feed))
        if policy:
            monkeypatch.setattr(updates, "update_required", lambda _v: True)
            monkeypatch.setattr(updates, "min_version", lambda: policy)
        asyncio.run(updates._do_update_check())

        fields = updates.status_update_fields()
        assert fields["update_required"] is True
        assert fields["update_min_version"] == shown
        assert fields["update_required_by_policy"] is binds

    def test_lts_desktop_reads_only_the_lts_floor(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        monkeypatch.setattr(updates, "_local_version", "0.1.0")
        seen = _stub_lanes(
            monkeypatch,
            stable=_manifest(channel="stable", version="0.1.2"),
            lts=_manifest(channel="lts", version="0.1.2", min_version="0.1.1"),
        )
        asyncio.run(updates._do_update_check())

        assert seen == ["lts"]
        assert updates.get_update_info()["feed_min_version"] == "0.1.1"
        assert updates.status_update_fields()["update_required"] is True

    def test_a_desktop_install_at_the_floor_is_not_required(self, monkeypatch):
        monkeypatch.setattr(updates, "_local_version", "0.6.0")
        _stub_feed(monkeypatch, body=self._floored())
        asyncio.run(updates._do_update_check())

        assert "feed_min_version" not in updates.get_update_info()
        assert updates.status_update_fields()["update_required"] is False

    def test_a_promoted_stable_bundle_is_not_held_below_its_own_release(self, monkeypatch):
        # Promotion never re-stamps: a stable bundle running 0.6.0rc13 IS 0.6.0.
        monkeypatch.setattr(updates, "_local_version", "0.6.0rc13")
        _stub_feed(monkeypatch, body=self._floored())
        asyncio.run(updates._do_update_check())

        assert "feed_min_version" not in updates.get_update_info()
        assert updates.status_update_fields()["update_required"] is False

    def test_desktop_floor_with_bad_signature_is_dropped(self, monkeypatch):
        from kiro_crew.platform import feed_trust

        monkeypatch.setattr(feed_trust, "verify_manifest_signature", lambda _m: False)
        _stub_feed(monkeypatch, body=self._floored())
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert "feed_min_version" not in info
        assert info["check_status"] == "deferred"
        assert updates.status_update_fields()["update_required"] is False

    @pytest.mark.parametrize("bad", ["0.6.0rc1", "v0.6.0", "", 7])
    def test_a_malformed_desktop_floor_is_dropped(self, monkeypatch, bad):
        _stub_feed(monkeypatch, body=self._floored(floor=bad))
        asyncio.run(updates._do_update_check())

        assert "feed_min_version" not in updates.get_update_info()
        assert updates.status_update_fields()["update_required"] is False

    @pytest.mark.parametrize(
        "failure",
        [{"exc": aiohttp.ClientConnectionError("down")}, {"status": 503}, {"body": b"not json"}],
        ids=["unreachable", "http-error", "malformed"],
    )
    def test_an_unreadable_feed_stays_a_deferral_with_no_floor(self, monkeypatch, failure):
        _stub_feed(monkeypatch, **failure)
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["check_status"] == "deferred"
        assert info["error_code"] is None
        assert "feed_min_version" not in info
        assert updates.status_update_fields()["update_required"] is False

    def test_an_insider_build_ahead_of_stable_reads_the_insider_floor(self, monkeypatch):
        # The lane comes from the running build on every OS, never from the
        # app's settings file: a candidate for a release stable has not reached.
        monkeypatch.setattr(updates, "_local_version", "0.8.0rc1")
        seen = _stub_lanes(
            monkeypatch,
            stable=_manifest(channel="stable", version="0.7.0"),
            insider=_manifest(channel="insider", version="0.9.0rc2", min_version="0.8.0"),
        )
        asyncio.run(updates._do_update_check())

        assert seen == ["stable", "insider"]
        assert updates.get_update_info()["feed_min_version"] == "0.8.0"
        assert updates.status_update_fields()["update_required"] is True

    def test_a_stable_build_never_reads_the_insider_floor(self, monkeypatch):
        seen = _stub_lanes(
            monkeypatch,
            stable=_manifest(channel="stable", version="0.7.0"),
            insider=_manifest(channel="insider", version="0.9.0rc2", min_version="0.8.0"),
        )
        asyncio.run(updates._do_update_check())

        assert seen == ["stable"]
        assert "feed_min_version" not in updates.get_update_info()
        assert updates.status_update_fields()["update_required"] is False

    @pytest.fixture
    def headless(self, monkeypatch):
        """The Windows bundle with no app hosting it: this gateway checks the app's
        own feed for the offer, and the CLI manifest for the floor."""
        from types import SimpleNamespace

        from kiro_crew.platform import desktop_installer_update as desktop

        monkeypatch.setattr(update_capability, "distribution", lambda: "nsis")
        monkeypatch.setattr(desktop, "headless_desktop_install", lambda dist=None: True)
        monkeypatch.setattr(desktop, "source_refusal", lambda: None)
        monkeypatch.setattr(desktop, "desktop_channel", lambda _running: "stable")
        offer = SimpleNamespace(version="0.7.0")

        async def _app_feed(_channel: str) -> SimpleNamespace:
            return offer

        monkeypatch.setattr(desktop, "fetch_feed", _app_feed)
        _stub_feed(monkeypatch, body=self._floored())
        return offer

    def test_a_headless_desktop_install_below_the_floor_is_required(self, headless):
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["check_status"] == "succeeded"
        assert info["update_available"] is True
        assert info["latest_version"] == "0.7.0"
        assert info["feed_min_version"] == "0.6.0"
        assert updates.status_update_fields()["update_required"] is True

    def test_a_headless_offer_still_below_the_floor_drops_the_floor(self, headless):
        # The app's feed is published apart from the CLI's and can lag it: an
        # offer of 0.5.3 cannot satisfy a floor of 0.6.0, so nothing is forced.
        headless.version = "0.5.3"
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["update_available"] is True
        assert info["latest_version"] == "0.5.3"
        assert "feed_min_version" not in info
        assert updates.status_update_fields()["update_required"] is False

    def test_a_promoted_headless_offer_reaches_its_own_floor(self, headless):
        # Promotion never re-stamps: a stable desktop offer of 0.6.0-insider.13 IS
        # 0.6.0, so it is not read as below a floor of 0.6.0.
        headless.version = "0.6.0-insider.13"
        asyncio.run(updates._do_update_check())

        info = updates.get_update_info()
        assert info["latest_version"] == "0.6.0-insider.13"
        assert info["feed_min_version"] == "0.6.0"
        assert updates.status_update_fields()["update_required"] is True


class TestCheckIsRateLimitedEvenOnFailure:
    def test_failure_stamps_the_poll_clock(self, monkeypatch):
        # Otherwise an offline host turns the 12-hourly background poll into a hot
        # retry loop against the CDN.
        monkeypatch.setattr(updates, "_last_update_check", 0.0)
        _stub_feed(monkeypatch, exc=aiohttp.ClientConnectionError("boom"))
        asyncio.run(updates._do_update_check())
        assert updates._last_update_check > 0.0

    def test_overlapping_checks_share_and_await_one_verdict(self, monkeypatch):
        # Concurrent manual checks and the automatic coordinator must consume
        # the same completed verdict. Returning early can silently skip apply.
        calls = {"n": 0}
        started = asyncio.Event()
        release = asyncio.Event()

        async def _blocked(url: str) -> tuple[int, bytes]:
            # Only the manifest counts: the announcement read is a second request.
            if url.endswith("/latest-cli.json"):
                calls["n"] += 1
            started.set()
            await release.wait()
            return 200, _manifest(version="0.1.3rc2")

        monkeypatch.setattr(updates, "_fetch_feed_bytes", _blocked)
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")

        async def _drive() -> None:
            leader = asyncio.create_task(updates._do_update_check())
            await await_until(started)
            follower = asyncio.create_task(updates._do_update_check())
            await asyncio.sleep(0)
            assert not follower.done(), "a follower returned before the shared verdict existed"
            release.set()
            await asyncio.gather(leader, follower)

        asyncio.run(_drive())
        assert calls["n"] == 1
        assert updates.get_update_info()["update_available"] is True

    def test_cancelled_manual_creator_does_not_stop_coordinator_follower(self, monkeypatch):
        started = asyncio.Event()
        release = asyncio.Event()

        async def _blocked() -> None:
            started.set()
            await release.wait()

        monkeypatch.setattr(updates, "_run_update_check", _blocked)

        async def _drive() -> None:
            creator = asyncio.create_task(updates._do_update_check())
            await await_until(started)
            worker = updates._check_task
            assert worker is not None

            creator.cancel()
            with pytest.raises(asyncio.CancelledError):
                await creator
            assert not worker.cancelled()
            assert not worker.done()

            coordinator = asyncio.create_task(updates._do_update_check())
            release.set()
            await coordinator
            assert worker.done()
            assert updates._check_task is None
            assert updates._check_task_generation is None

        asyncio.run(_drive())

    def test_cancelled_only_caller_does_not_cache_completed_worker(self, monkeypatch):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def _blocked_once() -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await release.wait()

        monkeypatch.setattr(updates, "_run_update_check", _blocked_once)

        async def _drive() -> None:
            creator = asyncio.create_task(updates._do_update_check())
            await await_until(started)
            worker = updates._check_task
            assert worker is not None

            creator.cancel()
            with pytest.raises(asyncio.CancelledError):
                await creator
            release.set()
            await worker
            await asyncio.sleep(0)
            assert updates._check_task is None

            await updates._do_update_check()
            assert calls == 2

        asyncio.run(_drive())

    def test_gateway_shutdown_cancels_the_shared_check(self, monkeypatch):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def _blocked() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        monkeypatch.setattr(updates, "_run_update_check", _blocked)

        async def _drive() -> None:
            coordinator = asyncio.create_task(updates._do_update_check())
            await await_until(started)
            await updates._cancel_update_check()
            with pytest.raises(asyncio.CancelledError):
                await coordinator
            assert cancelled.is_set()
            assert updates._check_task is None
            assert updates._check_task_generation is None

        asyncio.run(_drive())

    def test_task_ownership_is_released_even_when_check_raises(self, monkeypatch):
        # A finished task reference would wedge checks for the process's lifetime.
        async def _boom(url: str) -> tuple[int, bytes]:
            raise RuntimeError("unexpected")

        monkeypatch.setattr(updates, "_fetch_feed_bytes", _boom)
        asyncio.run(updates._do_update_check())
        assert updates._check_task is None
        assert updates.get_update_info()["error_code"] == "unknown"

    def test_task_ownership_is_released_when_derivation_raises(self, monkeypatch):
        # The derivation runs before any branch is chosen, so a raise there is the
        # one that can escape ordinary result containment. A leaked task owner
        # makes later callers join a dead worker instead of checking again.
        def _boom(**_kw: object) -> object:
            raise RuntimeError("git exploded")

        monkeypatch.setattr(updates, "derive_capability", _boom)
        asyncio.run(updates._do_update_check())
        assert updates._check_task is None
        assert updates.get_update_info()["error_code"] == "unknown"
        assert updates.get_update_info()["check_status"] == "failed"

        # And the next check must actually run rather than hit the leaked flag.
        monkeypatch.setattr(updates, "derive_capability", update_capability.derive_capability)
        _stub_feed(monkeypatch, body=_manifest(version="0.1.3rc2"))
        monkeypatch.setattr(updates, "_local_version", "0.1.2rc3")
        monkeypatch.setattr(updates, "_last_update_check", 0.0)
        asyncio.run(updates._do_update_check())
        assert updates.get_update_info()["update_available"] is True
