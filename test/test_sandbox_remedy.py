"""The sandbox probe must report WHICH host mechanism denied the namespace.

On Ubuntu the gate screen can show only ``unshare(CLONE_NEWNS) failed with
errno 1 (EPERM)`` and a retry button. The probe already knows the mechanism —
it deliberately performs the two unshare steps separately so a NEWNS denial can
be told apart from a NEWUSER denial — but that knowledge must not die inside a
prose reason string. These tests pin the machine-readable token that carries it
out, and the invariant that it never outlives its failure.
"""

from __future__ import annotations

import errno
import logging
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import kiro_crew.sandbox as sb

# What wrap_argv and the probe write for a host whose user-namespace cap is involved,
# copied verbatim from the code rather than read from it: a check that the text is
# unchanged, or exactly what it should be, has to hold its expected value apart from
# the code under test, or it compares the code with itself and passes any edit.

#: The refusal prefix for an opt-in nobody declared, everything before "Probe detail: ".
_UNDECLARED_PREFIX = (
    "Sandbox backend unavailable and allow_unsandboxed_exec is not set. No OS-level "
    "sandbox backend is available on this host, and the agent subprocess cannot be "
    "safely isolated. "
)
#: The retry lead-in of an ambiguous transient verdict.
_LEAD_IN = (
    "This probe failure looks TRANSIENT (momentary resource pressure) — it is not "
    "cached and the next spawn re-probes automatically. Do NOT disable the sandbox "
    "for this; retry instead. "
)
#: The guidance of the ambiguous cap token, REMEDY_MAX_USER_NAMESPACES.
_CAP_GUIDANCE = (
    "User namespace creation hit the per-user cap, which usually means "
    "user.max_user_namespaces=0 (a CIS-hardened default). Raise that sysctl. "
)
#: The guidance of REMEDY_USERNS_CAP_ZERO.
_CAP_ZERO_GUIDANCE = (
    "User namespaces are disabled on this host: user.max_user_namespaces is 0, so the "
    "kernel refuses every unprivileged user namespace and Kiro Crew cannot build its "
    "sandbox. A value of 0 is a deliberate hardening setting (CIS benchmarks and many "
    "IT-managed images apply it), so check with whoever manages this host before "
    "changing it. To allow user namespaces, raise it with `sudo sysctl -w "
    "user.max_user_namespaces=15000` and make it persistent with `echo "
    "'user.max_user_namespaces=15000' | sudo tee /etc/sysctl.d/99-userns.conf`. "
)
#: remedy_recovery(REMEDY_USERNS_CAP_ZERO, True): the uncached ENOSPC verdict.
_NOT_CACHED_RECOVERY = (
    "This result is not cached: the next spawn checks the host again, so no restart "
    "is needed once the value is raised. "
)
#: remedy_recovery(REMEDY_USERNS_CAP_ZERO, False): the cached EUSERS verdict.
_CACHED_RECOVERY = (
    "This result is cached for the life of the gateway, so restart the gateway after "
    "raising the value. "
)
_NEWUSER_ENOSPC = f"unshare(CLONE_NEWUSER) failed with errno {errno.ENOSPC} (ENOSPC)"
_NEWUSER_EUSERS = f"unshare(CLONE_NEWUSER) failed with errno {errno.EUSERS} (EUSERS)"


@pytest.fixture(autouse=True)
def _clean_probe_state(monkeypatch) -> Any:
    """Each test starts and ends with no cached backend or probe verdict.

    Joining the background warm thread is part of that isolation, not politeness:
    it writes the same `_last_unshare_failure` record these tests plant, so a thread still in flight from an earlier test lands mid-test
    and replaces a planted verdict with the real host's one. Joining (rather than
    sleeping) makes that deterministic.

    Clears ``KIROCREW_SANDBOX_ACTIVE`` to prevent the "already inside sandbox"
    passthrough from short-circuiting tests on sandboxed hosts. Pins the classifier to
    a host that is not a container, so a run in Docker reads the same tokens.
    """
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setattr(sb, "is_docker_container", lambda: False)
    monkeypatch.setattr(
        sb, "_KIRO_INTERNAL_SETTINGS_PATH",
        "/nonexistent/kirocrew-test/amazon-internal.json",
    )
    _join_warm_thread()
    sb.reset_backend()
    yield
    _join_warm_thread()
    sb.reset_backend()


def _join_warm_thread() -> None:
    thread = sb._warm_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=10)
        assert not thread.is_alive(), "sandbox warm thread did not finish"


def _plant_failure(transient: bool, reason: str, remedy: str = "") -> None:
    """Record a probe verdict and confirm it survived to be read.

    The confirmation is what turns a lost race into a clear failure: the warm
    thread writes the same globals, so a stray one replaces this verdict with the
    real host's and the test then fails on a downstream value that looks like a
    product bug rather than on the state it actually lost.
    """
    sb._record_probe_failure(transient, reason, remedy)
    assert sb._last_unshare_failure == (transient, reason, remedy), (
        "planted probe verdict was overwritten before the test could use it "
        "(a background warm thread is in flight)"
    )


class TestRemedyForStep:
    """The (step, errno) -> mechanism mapping, on a host and in a container."""

    def test_newns_eperm_is_the_apparmor_restriction(self) -> None:
        # NEWNS is only reached after NEWUSER SUCCEEDED, so this host does have
        # user namespaces — it is the restricted profile that lacks CAP_SYS_ADMIN.
        assert (
            sb._remedy_for_step(sb._PROBE_STEP_NEWNS, errno.EPERM) == sb.REMEDY_APPARMOR_USERNS
        )

    def test_newns_eperm_in_a_container_names_the_host_profile(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # `service install` writes the profile of the machine it runs on, so in a
        # container it cannot lift the restriction of the host.
        monkeypatch.setattr(sb, "is_docker_container", lambda: True)
        remedy = sb._remedy_for_step(sb._PROBE_STEP_NEWNS, errno.EPERM)
        assert remedy == sb.REMEDY_CONTAINER_APPARMOR_USERNS
        guidance = sb.remedy_guidance(remedy)
        assert "service install" not in guidance
        assert "`--security-opt apparmor=kirocrew-docker`" in guidance
        assert sb.CONTAINER_APPARMOR_GUIDE_URL in guidance

    def test_the_container_guide_link_lands_on_the_profile_section(self) -> None:
        path, _, anchor = sb.CONTAINER_APPARMOR_GUIDE_URL.partition("#")
        guide = Path(__file__).resolve().parents[1] / path.split("/blob/main/")[1]
        text = guide.read_text(encoding="utf-8")
        heading = next(
            line
            for line in text.splitlines()
            if line.startswith("#") and line.lstrip("# ").lower().replace(" ", "-") == anchor
        )
        section = text.split(heading, 1)[1].split("\n#### ", 1)[0]
        assert "/etc/apparmor.d/kirocrew-docker" in section
        assert "--security-opt apparmor=kirocrew-docker" in section

    def test_newuser_eperm_is_a_different_mechanism_from_newns_eperm(self) -> None:
        # Same errno, different step, different fix: telling these apart is the
        # entire reason the probe splits the two unshare calls.
        assert sb._remedy_for_step(sb._PROBE_STEP_NEWUSER, errno.EPERM) == sb.REMEDY_USERNS_DENIED

    @pytest.mark.parametrize("err", [errno.ENOSPC, errno.EUSERS])
    def test_newuser_exhaustion_is_the_max_user_namespaces_cap(self, err: int) -> None:
        assert sb._remedy_for_step(sb._PROBE_STEP_NEWUSER, err) == sb.REMEDY_MAX_USER_NAMESPACES

    @pytest.mark.parametrize("err", [errno.EINVAL, errno.ENOSYS])
    def test_newuser_rejection_means_no_config_user_ns(
        self, err: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.sandbox_probe.is_wsl", lambda: False)
        assert sb._remedy_for_step(sb._PROBE_STEP_NEWUSER, err) == sb.REMEDY_NO_USER_NS

    @pytest.mark.parametrize("err", [errno.EINVAL, errno.ENOSYS])
    def test_newuser_rejection_on_wsl_names_wsl_and_the_switch(
        self, err: int, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.sandbox_probe.is_wsl", lambda: True)
        monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
        remedy = sb._remedy_for_step(sb._PROBE_STEP_NEWUSER, err)
        assert remedy == sb.REMEDY_WSL_NO_USER_NS
        guidance = sb._linux_remedy_guidance(remedy)
        assert "WSL 1" in guidance
        assert "wsl --set-version <distribution name> 2" in guidance
        # The placeholder must be filled in: name the command that lists it.
        assert "`wsl -l -v`" in guidance
        assert "different kernel" not in guidance

    def test_a_known_wsl_distribution_fills_in_the_switch_command(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # PowerShell reserves `<`: the placeholder would not run as pasted.
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-22.04")
        guidance = sb._linux_remedy_guidance(sb.REMEDY_WSL_NO_USER_NS)
        assert "`wsl --set-version Ubuntu-22.04 2`" in guidance
        assert "<distribution name>" not in guidance
        assert "wsl -l -v" not in guidance

    @pytest.mark.parametrize("name", ["", "My Distro", "x;rm -rf ~", "a" * 65])
    def test_an_unusable_wsl_distribution_name_keeps_the_placeholder(
        self, name: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("WSL_DISTRO_NAME", name)
        from kiro_crew.sandbox_probe import wsl_distro_name

        assert wsl_distro_name() == ""
        guidance = sb._linux_remedy_guidance(sb.REMEDY_WSL_NO_USER_NS)
        assert "`wsl --set-version <distribution name> 2`" in guidance
        assert "`wsl -l -v`" in guidance

    @pytest.mark.parametrize("label", ["fork", "probe pipe", "probe handshake write"])
    def test_harness_failures_name_no_mechanism(self, label: str) -> None:
        # A fork or pipe failure is momentary pressure on OUR side. Presenting it
        # as a host misconfiguration would send the operator to change a sysctl
        # that was never the problem.
        assert sb._remedy_for_step(label, errno.EAGAIN) == ""

    def test_unmapped_errno_on_a_real_step_is_left_unclassified(self) -> None:
        # Better to fall back to the doctor pointer than to guess a remedy.
        assert sb._remedy_for_step(sb._PROBE_STEP_NEWNS, errno.EIO) == ""

    @pytest.mark.parametrize("err", [errno.EACCES, errno.EPERM])
    def test_a_refused_propagation_mount_is_the_container_policy(self, err: int) -> None:
        # Reached only after BOTH unshares succeeded, so the process owns every
        # capability in its namespace and the kernel itself never refuses this:
        # EACCES is the runtime's default AppArmor profile (`deny mount`), EPERM a
        # seccomp filter. One remedy — relax the container policy or accept the
        # container as the boundary — so one token.
        assert sb._remedy_for_step(sb._PROBE_STEP_MOUNT_PRIVATE, err) == sb.REMEDY_MOUNT_DENIED

    def test_a_mount_denial_is_not_the_userns_remedy(self) -> None:
        # Same errno as the Ubuntu NEWNS case, different step: the AppArmor
        # userns profile would be the WRONG fix for a container that already
        # grants both namespaces.
        assert sb._remedy_for_step(sb._PROBE_STEP_MOUNT_PRIVATE, errno.EPERM) != (
            sb.REMEDY_APPARMOR_USERNS
        )

    def test_an_unmapped_mount_errno_is_left_unclassified(self) -> None:
        assert sb._remedy_for_step(sb._PROBE_STEP_MOUNT_PRIVATE, errno.EIO) == ""


class TestRemedyRecording:
    """The remedy travels INSIDE the recorded failure, never beside it."""

    def test_probe_failure_returns_the_token_in_band(self) -> None:
        _ok, _transient, _reason, remedy = sb._probe_failure(
            sb._PROBE_STEP_NEWNS, errno.EPERM
        )
        assert remedy == sb.REMEDY_APPARMOR_USERNS

    def test_a_harness_failure_returns_no_token(self) -> None:
        # A vanished child is not a kernel verdict, so it names no mechanism —
        # and because the token is in-band, an earlier probe's cannot leak in.
        _ok, _transient, _reason, remedy = sb._probe_harness_failure(
            "probe handshake write", errno.EPIPE
        )
        assert remedy == ""

    def test_no_module_state_carries_the_token(self) -> None:
        """The token is never module state, so concurrent probes cannot mix.

        Two probes running at once (the background warm thread and a synchronous
        off-loop probe) would otherwise interleave a stage and a read, recording
        one probe's reason with the other's mechanism.
        """
        assert not hasattr(sb, "_pending_probe_remedy")
        assert not hasattr(sb, "_take_pending_remedy")
        first = sb._probe_failure(sb._PROBE_STEP_NEWNS, errno.EPERM)
        second = sb._probe_failure("fork", errno.EAGAIN)
        # Interleaving cannot change what an already-returned verdict carries.
        assert first[3] == sb.REMEDY_APPARMOR_USERNS
        assert second[3] == ""

    def test_the_remedy_is_read_from_the_same_value_as_the_failure(self) -> None:
        """One tuple, so a concurrent re-probe cannot pair failure A with remedy B.

        A reader that took the failure and the remedy from two globals could be
        interrupted between them by the background warm thread and report the
        wrong host mechanism. Swapping the whole tuple moves both at once.
        """
        sb._record_probe_failure(False, "reason A", sb.REMEDY_APPARMOR_USERNS)
        assert sb.unavailable_remedy() == sb.REMEDY_APPARMOR_USERNS

        sb._record_probe_failure(True, "reason B")
        assert sb.unavailable_remedy() == ""
        transient, reason, remedy = sb._last_unshare_failure or (False, "", "x")
        assert (transient, reason, remedy) == (True, "reason B", "")

    def test_unavailable_remedy_is_empty_when_the_last_probe_succeeded(self) -> None:
        sb._probe_failure(sb._PROBE_STEP_NEWNS, errno.EPERM)
        sb._last_unshare_failure = None
        # The token is only meaningful alongside a recorded failure; reporting a
        # remedy for a host whose probe just passed would be nonsense advice.
        assert sb.unavailable_remedy() == ""

    def test_unavailable_remedy_reports_the_recorded_token(self) -> None:
        sb._record_probe_failure(
            False,
            "unshare(CLONE_NEWNS) failed with errno 1 (EPERM)",
            sb.REMEDY_APPARMOR_USERNS,
        )
        assert sb.unavailable_remedy() == sb.REMEDY_APPARMOR_USERNS

    def test_reset_backend_clears_the_token(self) -> None:
        sb._record_probe_failure(False, "x", sb.REMEDY_APPARMOR_USERNS)
        sb.reset_backend()
        assert sb.unavailable_remedy() == ""

    def test_unavailable_reason_reads_the_same_recorded_failure(self) -> None:
        # Sibling accessor: reason and remedy come from ONE recorded tuple, so a
        # diagnostic surface can never pair failure A's text with failure B's fix.
        sb._record_probe_failure(
            False,
            "unshare(CLONE_NEWNS) failed with errno 1 (EPERM)",
            sb.REMEDY_APPARMOR_USERNS,
        )
        assert sb.unavailable_reason() == "unshare(CLONE_NEWNS) failed with errno 1 (EPERM)"

    def test_unavailable_reason_is_empty_when_the_last_probe_succeeded(self) -> None:
        sb._record_probe_failure(False, "x", sb.REMEDY_APPARMOR_USERNS)
        sb._last_unshare_failure = None
        assert sb.unavailable_reason() == ""

    def test_remedy_guidance_is_the_shared_guidance_text(self) -> None:
        # The public accessor must serve the one shared prose table, so doctor
        # and the dashboard can never drift from the mechanism's own guidance.
        assert sb.remedy_guidance(sb.REMEDY_APPARMOR_USERNS) == sb._linux_remedy_guidance(
            sb.REMEDY_APPARMOR_USERNS
        )
        assert sb.remedy_guidance("not-a-token") == ""

    def test_a_deferred_on_loop_probe_reports_no_remedy(self) -> None:
        """The synthetic on-loop transient describes no host mechanism.

        It is emitted WITHOUT probing, so any token on record belongs to an
        earlier failure. Carrying it forward would attach a permanent-looking
        remedy to a condition that clears by itself in milliseconds.
        """
        import asyncio

        sb._record_probe_failure(False, "older", sb.REMEDY_APPARMOR_USERNS)

        async def probe_on_loop() -> None:
            sb._probe_unshare()

        # The deferral branch is Linux-only; elsewhere the platform guard runs
        # first and also leaves no remedy, which this same assertion covers.
        asyncio.run(probe_on_loop())
        assert sb.unavailable_remedy() == ""

    def test_a_deferred_on_loop_probe_never_reads_the_cap(self, monkeypatch) -> None:
        """No probe runs on the loop, so there is no NEWUSER errno to explain.

        The platform is pinned only while the probe runs, so the deferral branch
        behind the Linux guard is reached on every runner while asyncio itself
        starts and stops under the real platform.
        """
        import asyncio

        calls: list[int] = []
        monkeypatch.setattr(sb, "_kick_background_warm", lambda: None)
        monkeypatch.setattr(sb, "_read_max_user_namespaces", lambda: calls.append(1) or 0)

        async def probe_on_loop() -> bool:
            with patch.object(sys, "platform", "linux"):
                return sb._probe_unshare()

        assert asyncio.run(probe_on_loop()) is False
        assert calls == []
        assert sb.unavailable_remedy() == ""
        assert sb.unavailable_reason().startswith("probe deferred")


class TestGuidanceProse:
    """Log/doctor/Slack read the message text, so the prose must move too."""

    def test_apparmor_guidance_names_the_command_that_fixes_it(self) -> None:
        guidance = sb._linux_remedy_guidance(sb.REMEDY_APPARMOR_USERNS)
        assert "kirocrew service install" in guidance
        # Naming the sysctl WITHOUT warning against setting it to 0 would invite
        # disabling a kernel-wide protection to satisfy one application.
        assert "Do NOT set the sysctl to 0" in guidance

    def test_apparmor_guidance_does_not_recommend_aa_exec(self) -> None:
        """`aa-exec -p` must never be offered as the remedy.

        Entering a named profile is not permitted for an unconfined user, and
        aa-exec execs the command unconfined instead of failing — so it reads as
        applied while leaving NEWNS denied. The guidance may mention aa-exec only
        to say it does not work, never as an instruction to run.
        """
        guidance = sb._linux_remedy_guidance(sb.REMEDY_APPARMOR_USERNS)
        assert "cannot fix that" in guidance
        assert "aa-exec -p kirocrew-userns -- kirocrew gateway" not in guidance

    def test_every_token_has_guidance(self) -> None:
        for token in (
            sb.REMEDY_APPARMOR_USERNS,
            sb.REMEDY_MAX_USER_NAMESPACES,
            sb.REMEDY_NO_USER_NS,
            sb.REMEDY_WSL_NO_USER_NS,
            sb.REMEDY_USERNS_DENIED,
            sb.REMEDY_MOUNT_DENIED,
            sb.REMEDY_USERNS_CAP_ZERO,
        ):
            assert sb._linux_remedy_guidance(token), token

    def test_mount_guidance_names_the_container_fix_and_the_opt_out(self) -> None:
        """A denied mount is fixed at the container, without root.

        The guidance must name AppArmor (the mechanism behind EACCES), the
        unconfined switch for both Docker and Kubernetes, say that no privilege
        is needed, and still name the documented opt-out — an operator who
        cannot change the pod policy has exactly one other way forward.
        """
        guidance = sb._linux_remedy_guidance(sb.REMEDY_MOUNT_DENIED)
        assert "AppArmor" in guidance
        assert "apparmor=unconfined" in guidance
        assert "appArmorProfile" in guidance
        assert "no root or CAP_SYS_ADMIN" in guidance
        assert "sandbox_allow_unsandboxed_exec=true" in guidance

    def test_unknown_token_yields_no_guidance(self) -> None:
        assert sb._linux_remedy_guidance("") == ""
        assert sb._linux_remedy_guidance("something_else") == ""


class TestErrorCarriesRemedy:
    """``SandboxUnavailableError`` is the typed channel to the presentation layer."""

    def test_remedy_defaults_to_empty(self) -> None:
        exc = sb.SandboxUnavailableError("m", kind="no_backend", detail="d")
        assert exc.remedy == ""

    def test_remedy_is_carried_verbatim(self) -> None:
        exc = sb.SandboxUnavailableError(
            "m", kind="no_backend", detail="d", remedy=sb.REMEDY_APPARMOR_USERNS
        )
        assert exc.remedy == sb.REMEDY_APPARMOR_USERNS


class TestCapExhaustionReachability:
    """The `max_user_namespaces` remedy must reach the gate WITHOUT caching a verdict.

    `user.max_user_namespaces` exhaustion surfaces as ENOSPC, which is also what
    momentary fd/disk pressure looks like, so it stays in `_TRANSIENT_PROBE_ERRNOS`
    and the probe never caches it — a host that recovers must not be stuck with
    "no sandbox" until restart. That leaves a configured cap of 0 permanently
    reported as transient, so the remedy has to travel on the transient path or the
    one host this token exists for never sees its own fix.
    """

    @staticmethod
    def _cap_reason() -> str:
        return f"{sb._PROBE_STEP_NEWUSER} failed with errno {errno.ENOSPC} (ENOSPC)"

    def test_repeated_cap_failure_is_never_cached(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A cap failure on both attempts must leave the backend cache cold.

        The retry gap is milliseconds, so a brief burst of namespace pressure
        reproduces identically; promoting that to a permanent verdict would cache
        "none" for a host that is fine a moment later.
        """

        def probe() -> tuple[bool, bool, str]:
            return sb._probe_failure(sb._PROBE_STEP_NEWUSER, errno.ENOSPC)

        monkeypatch.setattr(sb, "_probe_unshare_once", probe)
        monkeypatch.setattr(sb, "_PROBE_TRANSIENT_RETRY_DELAY_SECS", 0)
        sb._backend = None

        sb._background_warm()

        assert sb._backend is None, "a transient cap failure must not be cached"
        transient, _reason, _remedy = sb._last_unshare_failure or (False, "", "")
        assert transient is True

    def test_transient_cap_failure_still_delivers_the_remedy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The remedy rides the transient verdict — that is the only path it has."""
        monkeypatch.setattr(sb, "detect_backend", lambda *_a, **_k: "none")
        monkeypatch.setattr(sb, "_allow_unsandboxed_exec", lambda: False)
        monkeypatch.setattr(sb, "_inside_macos_sandbox", lambda: False)
        _plant_failure(True, self._cap_reason(), sb.REMEDY_MAX_USER_NAMESPACES)
        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(["/bin/true"])

        assert caught.value.kind == "transient"
        assert caught.value.remedy == sb.REMEDY_MAX_USER_NAMESPACES
        assert "user.max_user_namespaces" in str(caught.value)

    def test_transient_failure_without_a_mechanism_carries_no_remedy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Delivering the token on the transient path must not invent one.

        A `fork` EAGAIN names no host mechanism, so the gate must get nothing to
        show rather than generic advice to reconfigure a merely busy host.
        """
        monkeypatch.setattr(sb, "detect_backend", lambda *_a, **_k: "none")
        monkeypatch.setattr(sb, "_allow_unsandboxed_exec", lambda: False)
        monkeypatch.setattr(sb, "_inside_macos_sandbox", lambda: False)
        sb._probe_failure("fork", errno.EAGAIN)
        _plant_failure(True, "fork failed with errno 11 (EAGAIN)")

        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(["/bin/true"])

        assert caught.value.kind == "transient"
        assert caught.value.remedy == ""


@pytest.mark.parametrize("floor", ["", "strict"], ids=["ungoverned", "governed"])
def test_wsl_no_backend_refusal_keeps_conversion_guidance(
    monkeypatch: pytest.MonkeyPatch, floor: str
) -> None:
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(sb.sys, "platform", "linux")
    monkeypatch.setattr(sb, "detect_backend", lambda *_a, **_k: "none")
    monkeypatch.setattr(sb, "_allow_unsandboxed_exec", lambda: False)
    monkeypatch.setattr(sb, "_inside_macos_sandbox", lambda: False)
    monkeypatch.setattr(sb, "is_docker_container", lambda: False)
    monkeypatch.setattr(sb, "_apparmor_userns_restricted", lambda: False)
    monkeypatch.setattr(sb, "_governance_sandbox_floor", lambda: floor)
    _plant_failure(
        False,
        "unshare(CLONE_NEWUSER) failed with errno 22 (EINVAL)",
        sb.REMEDY_WSL_NO_USER_NS,
    )

    with pytest.raises(sb.SandboxUnavailableError) as caught:
        sb.wrap_argv(["/bin/true"])

    message = str(caught.value)
    assert caught.value.kind == "no_backend"
    assert caught.value.remedy == sb.REMEDY_WSL_NO_USER_NS
    assert "wsl --set-version <distribution name> 2" in message
    assert (
        sb._linux_remedy_guidance(sb.REMEDY_WSL_NO_USER_NS)
        + sb._no_backend_guidance(include_optout=not floor)
    ) in message
    assert ("agent.sandbox_allow_unsandboxed_exec=true" in message) == (not floor)
    if floor:
        assert "This host is GOVERNED" in message


class TestUsernsCapZeroWording:
    """A cap that read as 0 is named as disabled user namespaces, never as momentary.

    The refusal is unchanged: the same spawns are refused, the ENOSPC verdict stays
    transient and uncached, the EUSERS verdict stays permanent, and the carve-out and
    the governance floor behave as before. What changes is the text after the probe
    detail, which each case pins whole, as a literal, so a sentence added beside the
    guidance (an opt-out, a retry hint) fails the equality.
    """

    @staticmethod
    def _no_backend(monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sb, "detect_backend", lambda *_a, **_k: "none")
        monkeypatch.setattr(sb, "_allow_unsandboxed_exec", lambda: False)
        monkeypatch.setattr(sb, "_inside_macos_sandbox", lambda: False)
        # The undeclared refusal prefix, so the text before the marker is pinned too.
        monkeypatch.setattr(sb, "_unsandboxed_exec_key_declared", lambda: False)
        # A config that was read: on a Windows runner the test home has no
        # config.json, which would select the missing-config prefix instead.
        monkeypatch.setattr(sb, "_config_not_read", lambda: "")

    @staticmethod
    def _refusal(argv: list[str] | None = None, **kwargs: Any) -> sb.SandboxUnavailableError:
        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(argv or ["/bin/true"], **kwargs)
        return caught.value

    def test_a_transient_cap_zero_refusal_names_the_disabled_cap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._no_backend(monkeypatch)
        _plant_failure(True, _NEWUSER_ENOSPC, sb.REMEDY_USERNS_CAP_ZERO)

        exc = self._refusal()
        message = str(exc)

        assert exc.kind == "transient"
        assert exc.remedy == "userns_cap_zero"
        for phrase in (
            "user.max_user_namespaces is 0",
            "disabled on this host",
            "sudo sysctl -w user.max_user_namespaces=",
            "/etc/sysctl.d/",
            "hardening",
            "This result is not cached",
            "no restart is needed",
        ):
            assert phrase in message, phrase
        assert "transient" not in message.lower()
        assert "retry" not in message.lower()
        assert message.count("Probe detail: ") == 1
        head, tail = message.split("Probe detail: ", 1)
        assert head == _UNDECLARED_PREFIX
        assert tail == _NEWUSER_ENOSPC + ". " + _CAP_ZERO_GUIDANCE + _NOT_CACHED_RECOVERY
        # A transient verdict never buys the first-party carve-out.
        assert self._refusal(first_party_fixed_argv=True).kind == "transient"

    @pytest.mark.parametrize("in_container", [True, False], ids=["container", "host"])
    def test_a_permanent_cap_zero_refusal_names_the_restart(
        self, monkeypatch: pytest.MonkeyPatch, in_container: bool
    ) -> None:
        """Chosen before the container and no-backend branches, so neither text follows."""
        self._no_backend(monkeypatch)
        monkeypatch.setattr(sb, "is_docker_container", lambda: in_container)
        _plant_failure(False, _NEWUSER_EUSERS, sb.REMEDY_USERNS_CAP_ZERO)

        exc = self._refusal()
        message = str(exc)

        assert exc.kind == "no_backend"
        assert exc.remedy == "userns_cap_zero"
        assert "restart the gateway" in message
        assert "transient" not in message.lower()
        assert "retry" not in message.lower()
        assert "seccomp" not in message
        assert "allow_unsandboxed_exec=true" not in message
        assert message.count("Probe detail: ") == 1
        tail = message.split("Probe detail: ", 1)[1]
        assert tail == _NEWUSER_EUSERS + ". " + _CAP_ZERO_GUIDANCE + _CACHED_RECOVERY

    def test_a_permanent_cap_zero_keeps_the_first_party_carve_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._no_backend(monkeypatch)
        # No trusted `env` binary, so the passthrough returns the argv itself on
        # every platform rather than behind an `env -u` scrub prefix.
        monkeypatch.setattr(sb, "_ENV_BINARY_CANDIDATES", ())
        _plant_failure(False, _NEWUSER_EUSERS, sb.REMEDY_USERNS_CAP_ZERO)
        audit = MagicMock()

        with patch("kiro_crew.sel.sel", return_value=audit):
            wrapped, cleanup = sb.wrap_argv(["/bin/true"], first_party_fixed_argv=True)

        assert (wrapped, cleanup) == (["/bin/true"], None)
        assert audit.log_tool_invocation.call_args.kwargs["outcome"] == "unconfined"

    def test_the_governance_floor_keeps_the_cap_zero_guidance_and_names_the_floor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Raising the cap gives a working sandbox, so the floor keeps it and adds its note."""
        self._no_backend(monkeypatch)
        monkeypatch.setattr(sb, "_governance_sandbox_floor", lambda: "strict")
        monkeypatch.setattr(sb, "_allow_unsandboxed_exec", lambda: True)
        _plant_failure(False, _NEWUSER_EUSERS, sb.REMEDY_USERNS_CAP_ZERO)

        message = str(self._refusal())

        assert "User namespaces are disabled on this host" in message
        assert "This host is GOVERNED" in message
        assert message.index("User namespaces are disabled") < message.index("GOVERNED")
        assert "As a last resort" not in message

    def test_the_cap_zero_guidance_offers_no_opt_out(self) -> None:
        guidance = sb.remedy_guidance(sb.REMEDY_USERNS_CAP_ZERO)

        assert guidance == _CAP_ZERO_GUIDANCE
        assert "allow_unsandboxed_exec" not in guidance
        assert "disable the sandbox" not in guidance.lower()

    def test_the_ambiguous_cap_message_is_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A cap that did not read as 0 keeps today's lead-in and guidance, byte for byte."""
        self._no_backend(monkeypatch)
        reason = TestCapExhaustionReachability._cap_reason()
        _plant_failure(True, reason, sb.REMEDY_MAX_USER_NAMESPACES)

        message = str(self._refusal())

        assert message.count("Probe detail: ") == 1
        assert message.split("Probe detail: ", 1)[1] == reason + ". " + _LEAD_IN + _CAP_GUIDANCE

    def test_a_cap_zero_host_recovers_on_the_next_spawn(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Uncached, so raising the cap needs no restart; and the log never says "transiently"."""
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(sb, "_PROBE_TRANSIENT_RETRY_DELAY_SECS", 0)
        monkeypatch.setattr(sb, "_backend", None)
        monkeypatch.setattr(sb, "_probe_sandbox_exec", lambda: False)
        monkeypatch.setattr(
            sb,
            "_probe_unshare_once",
            lambda: (False, True, _NEWUSER_ENOSPC, sb.REMEDY_USERNS_CAP_ZERO),
        )
        caplog.set_level(logging.WARNING, logger="kiro_crew.sandbox")

        assert sb.detect_backend() == "none"
        assert sb._backend is None

        messages = [record.getMessage() for record in caplog.records]
        cap_lines = [m for m in messages if "user.max_user_namespaces=0" in m]
        assert len(cap_lines) == 1, messages
        assert "NOT cached" in cap_lines[0]
        assert not any("transiently" in m for m in messages), messages

        monkeypatch.setattr(sb, "_probe_unshare_once", lambda: (True, False, "ok", ""))
        assert sb.detect_backend() == "namespace"

    def test_remedy_recovery_states_each_verdict_s_cache_rule(self) -> None:
        assert sb.remedy_recovery(sb.REMEDY_USERNS_CAP_ZERO, True) == _NOT_CACHED_RECOVERY
        assert sb.remedy_recovery(sb.REMEDY_USERNS_CAP_ZERO, False) == _CACHED_RECOVERY
        for token, transient in (
            (sb.REMEDY_MAX_USER_NAMESPACES, True),
            (sb.REMEDY_MAX_USER_NAMESPACES, False),
            ("", True),
        ):
            assert sb.remedy_recovery(token, transient) == "", (token, transient)


class TestWrapArgvWiring:
    """End-to-end: a recorded probe verdict must reach the raised refusal.

    This is the wiring the gate depends on. Asserting the classifier in isolation
    would not catch the token being dropped between ``_probe_failure`` and the
    exception, which is where every earlier attempt at this diagnosis was lost.
    """

    @staticmethod
    def _force_no_backend(monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sb, "detect_backend", lambda *_a, **_k: "none")
        monkeypatch.setattr(sb, "_allow_unsandboxed_exec", lambda: False)
        # Off the macOS nesting path, so the verdict is a real host verdict.
        monkeypatch.setattr(sb, "_inside_macos_sandbox", lambda: False)

    def test_apparmor_verdict_reaches_the_refusal(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._force_no_backend(monkeypatch)
        _plant_failure(
            False,
            f"{sb._PROBE_STEP_NEWNS} failed with errno 1 (EPERM)",
            sb.REMEDY_APPARMOR_USERNS,
        )

        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(["/bin/true"])

        assert caught.value.remedy == sb.REMEDY_APPARMOR_USERNS
        # The token is what the dashboard reads. The message prose for a
        # no-backend host is owned by _no_backend_guidance(), which picks the
        # command from how the gateway was launched, so this does not assert a
        # specific command here — the probe step must still survive for doctor,
        # the gateway logs and Slack, which read the message rather than the token.
        assert sb._PROBE_STEP_NEWNS in str(caught.value)

    def test_recording_a_failure_without_probing_clears_a_stale_remedy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The token is surfaced even for a transient verdict, so one left over from
        # an earlier probe would name the wrong host mechanism. Recording through
        # the single writer without a remedy is what drops it.
        self._force_no_backend(monkeypatch)
        # An older recorded failure must not lend its mechanism to this one.
        sb._record_probe_failure(False, "older", sb.REMEDY_APPARMOR_USERNS)
        _plant_failure(True, "fork failed with errno 11 (EAGAIN)")

        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(["/bin/true"])

        assert caught.value.kind == "transient"
        assert caught.value.remedy == ""
        assert "kirocrew service install" not in str(caught.value)

    def test_a_container_mount_denial_is_told_about_apparmor_not_seccomp(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The container branch must follow the STEP that failed.

        Its seccomp-profile advice fixes a refused unshare. A refused propagation
        mount after both unshares succeeded is the runtime's default AppArmor
        profile, which no seccomp profile changes — an operator sent through that
        change would come back with the identical failure.
        """
        self._force_no_backend(monkeypatch)
        monkeypatch.setattr(sb, "is_docker_container", lambda: True)
        _plant_failure(
            False,
            f"{sb._PROBE_STEP_MOUNT_PRIVATE} failed with errno 13 (EACCES)",
            sb.REMEDY_MOUNT_DENIED,
        )

        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(["/bin/true"])

        message = str(caught.value)
        assert caught.value.remedy == sb.REMEDY_MOUNT_DENIED
        assert "apparmor=unconfined" in message
        assert "appArmorProfile" in message
        assert "blocks user namespace creation" not in message
        # The documented escape hatches stay named: an operator who cannot change
        # the pod policy still has a way forward.
        assert "KIROCREW_ALLOW_UNSANDBOXED=1" in message
        assert "sandbox_allow_unsandboxed_exec=true" in message

    def test_a_container_unshare_denial_keeps_the_seccomp_advice(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._force_no_backend(monkeypatch)
        monkeypatch.setattr(sb, "is_docker_container", lambda: True)
        _plant_failure(
            False,
            f"{sb._PROBE_STEP_NEWUSER} failed with errno 1 (EPERM)",
            sb.REMEDY_USERNS_DENIED,
        )

        with pytest.raises(sb.SandboxUnavailableError) as caught:
            sb.wrap_argv(["/bin/true"])

        message = str(caught.value)
        assert "blocks user namespace creation" in message
        assert "kirocrew-seccomp.json" in message
        assert "apparmor=unconfined" not in message
