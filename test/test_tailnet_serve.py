"""Publishing the dashboard on a tailnet: a write path, so failures must survive.

The sibling suite (``test_tailnet_origin.py``) pins the opposite property — that
the READ path swallows everything and degrades to "contributes nothing". Here the
weighting is inverted, because a publish that fails silently is the bug:

* :class:`TestFailureReporting` pins that the daemon's own output reaches the
  caller **verbatim** — stderr first, stdout when the reason lives there, and a
  timeout's captured streams too — and that the two refusals with different
  remedies (permission vs. daemon down) are told apart. The classifier matches on
  upstream wording we do not own, so the tests assert the raw text is present
  regardless of whether the classification lands.
* :class:`TestGovernance` pins the ASYMMETRY that makes the ceiling coherent:
  publishing is refused when pinned and does not spawn the CLI at all, while
  *withdrawing* is never gated — a fail-closed control that could not un-expose a
  host would fail open in effect.
* :class:`TestArgv` pins the exact argv, because the HTTPS port is what makes the
  derived origin (which carries no port) match, and the upstream target is
  loopback so publishing never widens the gateway's bind.
* :class:`TestPublishedDetection` pins that an unreadable status document reports
  ``None`` rather than ``False``. This code has seen exactly one real
  ``tailscale serve status --json`` (embedded in
  ``test_other_ports_only_reads_our_port_as_free``), so "we could not tell" has
  to stay representable — reporting "not published" for a published node is the
  checked-but-never-ran defect in a new costume — while the one determination
  the real document licenses (port-shaped keys, none of them ours, means our
  port is free) reads as free rather than unknown.
"""

from __future__ import annotations

import json
import subprocess
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard import tailnet, tailnet_serve
from kiro_crew.dashboard.tailnet_serve import ServeState

_PORT = 5476
_CLI = "/usr/bin/tailscale"
#: Tailscale's 403 wording upstream, ``Access denied: <body>``.
_DENIED = "Access denied: serve config denied"


def _doc(target: str) -> str:
    """A minimal status document with *target* at the mount we would withdraw.

    Detection is scoped to the HTTPS port AND the mount, because that pair is
    exactly what withdrawal removes — so a document that omits either is
    (correctly) `unknown` rather than a negative.
    """
    port = tailnet_serve.SERVE_HTTPS_PORT
    mount = tailnet_serve.SERVE_MOUNT
    return json.dumps(
        {"Web": {f"desk.tail1a2b3c.ts.net:{port}": {"Handlers": {mount: {"Proxy": target}}}}}
    )


def _proc(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(
        args=["tailscale"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _patch_cli(**run_kwargs):
    """Patch the CLI as installed and ``subprocess.run`` in the module."""
    return (
        patch.object(tailnet_serve, "_cli_path", return_value=_CLI),
        patch.object(tailnet_serve.subprocess, "run", **run_kwargs),
    )


def _patch_cli_write_fails(
    returncode: int = 1,
    stderr: str = "",
    stdout: str = "",
    exc: BaseException | None = None,
):
    """CLI installed; `serve status` SUCCEEDS with a free mount, the WRITE fails.

    A single mock answering every invocation identically is not how a daemon behaves —
    one that replies to a status read can still refuse a write — and that unrealistic
    harness is what let a permissive occupancy guard look correct: the guard swallowed
    the write failure instead of the write reporting it. So the status call returns an
    empty serve config (mount provably free) and only the write carries the failure.
    """

    def _dispatch(argv, *_a, **_k):
        if argv[1:4] == ["serve", "status", "--json"]:
            return _proc("{}")
        if exc is not None:
            raise exc
        return _proc(stdout=stdout, returncode=returncode, stderr=stderr)

    return (
        patch.object(tailnet_serve, "_cli_path", return_value=_CLI),
        patch.object(tailnet_serve.subprocess, "run", side_effect=_dispatch),
    )


class TestArgv:
    def test_publish_argv_is_exact(self) -> None:
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            assert tailnet_serve.publish(_PORT).ok
        argv = m.call_args[0][0]
        assert argv == [
            _CLI,
            "serve",
            "--bg",
            "--https=443",
            f"http://127.0.0.1:{_PORT}",
        ]

    def test_upstream_target_is_loopback(self) -> None:
        """Publishing must not require the gateway to listen off-loopback.

        Serve runs on this same host, so the target is 127.0.0.1 — the exposure is
        added by the tailnet-facing TLS terminator, not by widening our bind.
        """
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            tailnet_serve.publish(_PORT)
        target = m.call_args[0][0][-1]
        assert target.startswith("http://127.0.0.1:")
        assert "0.0.0.0" not in target

    def test_https_port_matches_the_derived_origin(self) -> None:
        """443 is the default ``dashboard.tailscale.https_port``.

        A browser omits ``:443`` from ``Origin``, which is why the derived origin
        at the default is a bare ``https://<name>``; any other port is carried in it.
        """
        assert tailnet_serve.SERVE_HTTPS_PORT == 443

    def test_unpublish_argv_names_its_mount(self) -> None:
        """`off` must name the mount, or upstream deletes every handler on 443.

        `unsetServe` treats an absent `--set-path` as "every mount under this port"
        and prompts interactively when there is more than one — a prompt this
        command has no TTY to answer.
        """
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "serve_state", return_value=ServeState(True, True, "ours")
        ):
            assert tailnet_serve.unpublish(_PORT).ok
        argv = m.call_args[0][0]
        assert argv == [_CLI, "serve", "--https", "443", "--set-path=/", "off"]
        assert "reset" not in argv


class TestGovernance:
    def test_publish_is_refused_when_pinned(self) -> None:
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=True
        ):
            result = tailnet_serve.publish(_PORT)
        assert not result.ok
        assert result.code == "governance_pinned"
        # Not merely refused AFTER the fact: the CLI must not run at all, or the
        # pin would only be cosmetic on the half an administrator cares about.
        m.assert_not_called()

    def test_publish_routes_the_decision_through_the_audited_seam(self) -> None:
        cli, run = _patch_cli(return_value=_proc())
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ) as probe:
            tailnet_serve.publish(_PORT)
        assert probe.call_args.kwargs["audit_tool"] == "tailnet_publish"

    def test_unpublish_is_never_gated(self) -> None:
        """Withdrawal survives a pin — including an unevaluable one.

        ``is_governance_pinned_off`` returns True both for a real policy deny and
        for a ceiling it could not evaluate. Gating withdrawal on it would mean a
        transient policy-read failure could leave a dashboard published on a
        tailnet with no supported way to take it down.
        """
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=True
        ), patch.object(
            tailnet_serve, "serve_state", return_value=ServeState(True, True, "ours")
        ):
            assert tailnet_serve.unpublish(_PORT).ok
        m.assert_called_once()


class TestFailureReporting:
    @pytest.mark.parametrize(
        "stderr,expected_code",
        [
            ("access denied: serve config", "no_permission"),
            ("must be run as root", "no_permission"),
            ("tailscaled is not running", "daemon_unavailable"),
            ("cannot connect to local tailscaled", "daemon_unavailable"),
            # The exact wording a stopped daemon fails with; without this entry
            # it falls through to generic "failed" and no hint fires.
            ("Tailscale is stopped.", "daemon_unavailable"),
            ("something nobody predicted", "failed"),
        ],
    )
    def test_classification(self, stderr: str, expected_code: str) -> None:
        cli, run = _patch_cli_write_fails(stderr=stderr)
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert not result.ok
        assert result.code == expected_code

    @pytest.mark.parametrize(
        "stderr",
        ["access denied: serve config", "something nobody predicted"],
    )
    def test_daemon_wording_is_never_swallowed(self, stderr: str) -> None:
        """The classifier is a hint; the daemon's own words are the answer.

        Upstream owns this phrasing and can change it, so a wrong classification
        must still leave the operator with the real reason.
        """
        cli, run = _patch_cli_write_fails(stderr=stderr)
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert stderr in result.detail

    def test_permission_failure_names_the_remedy(self, monkeypatch) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        cli, run = _patch_cli_write_fails(stderr="access denied")
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert "--operator" in result.detail

    def test_permission_failure_on_windows_names_an_administrator_terminal(
        self, monkeypatch
    ) -> None:
        """Windows has no ``sudo`` and PowerShell leaves ``$USER`` unset, so the
        Linux remedy cannot be followed there. The daemon's words still lead."""
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        cli, run = _patch_cli_write_fails(stderr=_DENIED)
        with cli, run, patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False):
            result = tailnet_serve.publish(_PORT)
        assert result.code == "no_permission"
        assert result.detail.startswith(_DENIED)
        assert "Administrator terminal" in result.detail
        assert "sudo" not in result.detail
        assert "$USER" not in result.detail

    def test_timeout_does_not_claim_nothing_happened(self) -> None:
        """A timeout is ambiguous and must be reported as ambiguous.

        ``tailscale serve`` may well have applied the config before we gave up, so
        telling the operator it failed would invite a confusing retry.
        """
        cli, run = _patch_cli_write_fails(exc=subprocess.TimeoutExpired("tailscale", 15))
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert result.code == "timeout"
        assert "may still have applied" in result.detail

    def test_missing_cli_is_its_own_code(self) -> None:
        with patch.object(tailnet_serve, "_cli_path", return_value=None), patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert result.code == "no_cli"
        assert not result.ok

    def test_refused_cli_names_the_binary_instead_of_asking_for_an_install(
        self, monkeypatch, tmp_path
    ) -> None:
        """A user-owned install (Homebrew) is present but never run. Telling its
        owner to install Tailscale sends them to download what is already
        running, so the refusal names the binary and the dashboard.url remedy."""
        # A non-root euid keeps the writability branch under test on every
        # runner; a root pytest would otherwise take the root-owner branch.
        monkeypatch.setattr(tailnet.os, "geteuid", lambda: 1000, raising=False)
        fake = tmp_path / "tailscale"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)  # user-writable by construction (tmp_path is ours)
        monkeypatch.setattr(tailnet, "_CLI_CANDIDATE_PATHS", (str(fake),))
        monkeypatch.setattr(tailnet, "IS_POSIX", True)
        with patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False):
            result = tailnet_serve.publish(_PORT)
            state = tailnet_serve.serve_state(_PORT)
        assert result.code == "no_cli"
        assert str(fake) in result.detail
        assert "dashboard.url" in result.detail
        assert tailnet_serve.manual_publish_command(_PORT) in result.detail
        assert "Install Tailscale" not in result.detail
        assert state.published is None
        assert str(fake) in state.detail
        assert "not found" not in state.detail


class TestTimeoutOutputIsNotDiscarded:
    """The timeout's captured streams ARE the diagnosis, so they must survive it.

    On a tailnet where Serve is not enabled (the default), ``tailscale serve``
    prints the enablement URL to stdout and then blocks waiting for the
    capability — a timeout is the only reachable outcome, and dropping the
    exception's ``.stdout``/``.stderr`` rendered the one actionable line as a
    bare "did not respond in time".
    """

    _URL = "https://login.tailscale.com/f/serve?node=nTEST"

    @staticmethod
    def _timeout_exc(
        stdout: str | bytes | None = None, stderr: str | bytes | None = None
    ) -> subprocess.TimeoutExpired:
        return subprocess.TimeoutExpired("tailscale", 15, output=stdout, stderr=stderr)

    def test_run_returns_the_captured_streams(self) -> None:
        cli, run = _patch_cli(side_effect=self._timeout_exc(stdout="from out", stderr="from err"))
        with cli, run:
            rc, out, err = tailnet_serve._run(["serve"], 1.0)
        assert (rc, out, err) == (-2, "from out", "from err")

    def test_none_streams_become_empty_strings(self) -> None:
        """A timeout that captured nothing must not grow a dangling suffix."""
        cli, run = _patch_cli(side_effect=self._timeout_exc())
        with cli, run:
            rc, out, err = tailnet_serve._run(["serve"], 1.0)
        assert (rc, out, err) == (-2, "", "")

    def test_bytes_streams_are_decoded(self) -> None:
        """POSIX raises the exception below the text layer, so streams arrive as bytes.

        An invalid sequence (a multibyte character split by the deadline) must
        degrade to a replacement character, never to a decode error that eats the
        rest of the reason.
        """
        cli, run = _patch_cli(
            side_effect=self._timeout_exc(stdout=self._URL.encode() + b"\xff", stderr=b"warn")
        )
        with cli, run:
            rc, out, err = tailnet_serve._run(["serve"], 1.0)
        assert rc == -2
        assert self._URL in out
        assert "\ufffd" in out
        assert err == "warn"

    def test_publish_timeout_surfaces_the_enablement_url(self) -> None:
        cli, run = _patch_cli_write_fails(exc=self._timeout_exc(stdout=self._URL))
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert result.code == "timeout"
        # The ambiguity warning is kept — the config may still have applied.
        assert "may still have applied" in result.detail
        assert self._URL in result.detail

    def test_publish_timeout_without_output_has_no_dangling_suffix(self) -> None:
        cli, run = _patch_cli_write_fails(exc=self._timeout_exc())
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert result.code == "timeout"
        assert "it printed" not in result.detail

    def test_unpublish_timeout_surfaces_output(self) -> None:
        cli, run = _patch_cli(side_effect=self._timeout_exc(stderr="context deadline exceeded"))
        with cli, run, patch.object(
            tailnet_serve, "serve_state", return_value=ServeState(True, True, "ours")
        ):
            result = tailnet_serve.unpublish(_PORT)
        assert result.code == "timeout"
        assert "did not respond in time" in result.detail
        assert "context deadline exceeded" in result.detail

    def test_serve_state_timeout_surfaces_output(self) -> None:
        cli, run = _patch_cli(side_effect=self._timeout_exc(stdout="partial status text"))
        with cli, run:
            state = tailnet_serve.serve_state(_PORT)
        assert state.published is None
        assert "did not respond in time" in state.detail
        assert "partial status text" in state.detail


class TestStdoutCarriedReasons:
    """A fast non-zero exit whose reason went to stdout must not report blank.

    Upstream does not reserve stderr for its refusals, and ``detail`` built from
    stderr alone rendered a stdout-only message as the bare fallback string.
    """

    def test_a_stdout_only_reason_reaches_the_detail(self) -> None:
        cli, run = _patch_cli_write_fails(stdout="Serve is not enabled; visit https://x")
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert not result.ok
        assert "Serve is not enabled; visit https://x" in result.detail

    def test_a_stdout_only_reason_feeds_classification(self) -> None:
        cli, run = _patch_cli_write_fails(stdout="access denied: serve config")
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert result.code == "no_permission"

    def test_stderr_leads_when_both_streams_carry_text(self) -> None:
        cli, run = _patch_cli_write_fails(stderr="the refusal", stdout="the context")
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert "the refusal" in result.detail
        assert "the context" in result.detail
        assert result.detail.index("the refusal") < result.detail.index("the context")

    def test_stdout_never_flips_a_correct_stderr_classification(self) -> None:
        """Classification reads the leading stream, never the concatenation.

        Incidental stdout text containing "operator" beside a daemon-down stderr
        would otherwise flip the code to ``no_permission`` and attach a sudo /
        --operator remedy to a stopped daemon — a confidently wrong hint, which is
        the defect class this module exists to avoid. The verbatim detail still
        carries both streams.
        """
        cli, run = _patch_cli_write_fails(
            stderr="tailscaled is not running",
            stdout="run `tailscale set --operator=$USER` to allow serve",
        )
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert result.code == "daemon_unavailable"
        assert "tailscaled is not running" in result.detail

    def test_recovered_output_is_capped_not_dumped(self) -> None:
        """A status read that dies mid-document must not paste multi-KB JSON.

        The leading slice survives (the actionable line comes first), the tail is
        elided — a raw serve-config dump in a refusal string is worse for the
        operator than no detail at all.
        """
        blob = "x" * 5000
        cli, run = _patch_cli(return_value=_proc(blob, returncode=1))
        with cli, run:
            state = tailnet_serve.serve_state(_PORT)
        assert len(state.detail) < 1200
        assert state.detail.endswith("…")

    def test_unpublish_keeps_a_stdout_only_reason(self) -> None:
        def _dispatch(argv, *_a, **_k):
            if argv[1:4] == ["serve", "status", "--json"]:
                return _proc(_doc(f"http://127.0.0.1:{_PORT}"))
            return _proc(stdout="cannot remove: reason on stdout", returncode=1)

        cli, run = _patch_cli(side_effect=_dispatch)
        with cli, run:
            result = tailnet_serve.unpublish(_PORT)
        assert not result.ok
        assert "cannot remove: reason on stdout" in result.detail

    def test_serve_state_keeps_a_stdout_only_reason(self) -> None:
        cli, run = _patch_cli(return_value=_proc("health warning on stdout", returncode=1))
        with cli, run:
            state = tailnet_serve.serve_state(_PORT)
        assert state.published is None
        assert "health warning on stdout" in state.detail


class TestSpawnHardening:
    def test_path_is_never_consulted(self) -> None:
        """Binary resolution is shared with the read path, which forbids PATH.

        A ``PATH`` lookup would make the executable itself agent-selectable
        (``~/.local/bin`` is both on ``PATH`` and agent-writable), which is the
        defect the read path was hardened against. Asserted here too so the two
        cannot drift apart unnoticed.
        """
        with patch("shutil.which") as which, patch.object(
            tailnet_serve.subprocess, "run", return_value=_proc()
        ), patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False):
            tailnet_serve.publish(_PORT)
        which.assert_not_called()

    def test_credentials_are_not_inherited(self) -> None:
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.dict(
            "os.environ", {"AWS_SECRET_ACCESS_KEY": "leaked"}, clear=False
        ), patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False):
            tailnet_serve.publish(_PORT)
        env = m.call_args.kwargs["env"]
        assert "AWS_SECRET_ACCESS_KEY" not in env
        # A non-empty env is part of the contract: emptying it would break the
        # CLI's own daemon lookup on macOS and Windows.
        assert env

    def test_the_macos_app_executable_is_pinned_to_cli_mode(self) -> None:
        """The serve spawn shares the read path's environment, so it too never
        lets the macOS Tailscale executable launch the app."""
        cli, run = _patch_cli(return_value=_proc())
        governance = patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False)
        inherited = patch.dict("os.environ", {"TAILSCALE_BE_CLI": "0"}, clear=False)
        with cli, run as m, governance, inherited:
            tailnet_serve.publish(_PORT)
        assert m.call_args.kwargs["env"]["TAILSCALE_BE_CLI"] == "1"

    def test_no_shell_and_no_cwd(self) -> None:
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            tailnet_serve.publish(_PORT)
        assert m.call_args.kwargs.get("shell") in (None, False)
        assert m.call_args.kwargs.get("cwd") is None


class TestPublishDoesNotOverwrite:
    """`serve --bg --https=443 <target>` REPLACES the handler at that mount.

    Guarding only the withdrawal side was an asymmetry, not a decision: publishing
    over an operator's own service loses their configuration exactly as a port-wide
    `off` would have deleted it.
    """

    def _publish_with_state(self, state: ServeState):
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "serve_state", return_value=state
        ), patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False):
            return tailnet_serve.publish(_PORT), m

    def test_a_free_mount_is_published(self) -> None:
        result, run = self._publish_with_state(
            ServeState(False, False, "nothing configured", port_free=True)
        )
        assert result.ok
        run.assert_called_once()

    def test_other_ports_only_is_published(self) -> None:
        """Serve config that sits entirely on other ports does not block ours.

        The dev-machine case: another project published on port 80, and the old
        ``configured is False`` guard read that as "443 might be taken" and
        refused a publish that would have replaced nothing.
        """
        result, run = self._publish_with_state(
            ServeState(False, True, "other ports only", port_free=True)
        )
        assert result.ok
        run.assert_called_once()

    def test_an_inconsistent_state_without_the_free_reading_refuses(self) -> None:
        """``configured=False`` alone is not the deciding read — ``port_free`` is.

        A state object that claims nothing is configured but carries no explicit
        port-free determination is one this module's own reader never produces,
        and the guard takes the refusing direction for it.
        """
        result, run = self._publish_with_state(ServeState(False, False, "no determination"))
        assert not result.ok
        assert result.code == "not_ours"
        run.assert_not_called()

    def test_republishing_our_own_mount_is_allowed(self) -> None:
        """Idempotent: `up` twice must not be a refusal."""
        result, run = self._publish_with_state(ServeState(True, True, "ours"))
        assert result.ok
        run.assert_called_once()

    def test_someone_elses_mount_is_not_overwritten(self) -> None:
        result, run = self._publish_with_state(ServeState(False, True, "not this dashboard"))
        assert not result.ok
        assert result.code == "not_ours"
        run.assert_not_called()

    def test_an_unattributable_mount_is_not_overwritten(self) -> None:
        """The daemon answered, but this build cannot say what is there → refuse."""
        result, run = self._publish_with_state(ServeState(None, True, "unreadable shape"))
        assert not result.ok
        assert result.code == "not_ours"
        run.assert_not_called()

    def test_an_undetermined_daemon_state_also_refuses(self) -> None:
        """"Could not tell" must not become "go ahead" — a timeout is not a dead daemon.

        This assertion is the INVERSE of what it originally claimed. The earlier
        version let an undetermined state through, reasoning that a daemon which
        cannot answer a status read will fail the write too and report the real
        error. That is false for a timeout: the status read has a 5s ceiling and the
        write 15s, so a slow daemon times out the read, accepts the write, and
        replaces an existing handler. The permissive branch survived mainly because it
        made this file's own failure-mode tests simpler to write.
        """
        result, run = self._publish_with_state(ServeState(None, None, "daemon down"))
        assert not result.ok
        assert result.code == "not_ours"
        run.assert_not_called()

    def test_the_write_still_reports_its_own_failure_when_the_mount_is_free(self) -> None:
        """Refusing on undetermined state must not swallow real write failures.

        With the mount provably free the guard steps aside, so a refusing daemon's own
        words still reach the operator — the property the permissive branch was
        (wrongly) protecting.
        """
        cli, run = _patch_cli_write_fails(stderr="tailscaled is not running")
        with cli, run as m, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            result = tailnet_serve.publish(_PORT)
        assert m.call_count == 2, "status read, then the write"
        assert result.code == "daemon_unavailable"
        assert "tailscaled is not running" in result.detail


class TestLaunchFailureIsNotReportedAsMissing:
    """A binary that exists but cannot be launched is NOT "tailscale not found".

    The two must not collapse to the same synthetic return code, or an `OSError` from
    the spawn is reported as "not installed" about a binary sitting right there.
    """

    def test_publish_says_it_could_not_launch(self) -> None:
        cli, run = _patch_cli(side_effect=OSError("Exec format error"))
        with cli, run, patch.object(
            tailnet_serve,
            "serve_state",
            return_value=ServeState(False, False, "free", port_free=True),
        ), patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False):
            result = tailnet_serve.publish(_PORT)
        assert result.code != "no_cli"
        assert "could not be launched" in result.detail
        assert "Exec format error" in result.detail

    def test_serve_state_says_it_could_not_launch(self) -> None:
        cli, run = _patch_cli(side_effect=OSError("Exec format error"))
        with cli, run:
            state = tailnet_serve.serve_state(_PORT)
        assert state.published is None
        assert "could not be launched" in state.detail
        assert "Exec format error" in state.detail

    def test_a_genuinely_missing_binary_still_says_not_found(self) -> None:
        with patch.object(tailnet_serve, "_cli_path", return_value=None), patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=False
        ):
            assert tailnet_serve.publish(_PORT).code == "no_cli"


class TestWithdrawalSafety:
    """`--https 443 off` removes whatever is on 443, not "the mapping we made".

    An earlier revision of `unpublish` documented the narrow behaviour it did not
    have, so an operator who had published something else on 443 by hand would
    have had it deleted by a command that claimed to leave it alone. Withdrawal
    now requires positive confirmation that 443 is fronting THIS dashboard.
    """

    def _unpublish_with_state(self, state: ServeState):
        cli, run = _patch_cli(return_value=_proc())
        with cli, run as m, patch.object(
            tailnet_serve, "serve_state", return_value=state
        ):
            return tailnet_serve.unpublish(_PORT), m

    def test_confirmed_ours_is_withdrawn(self) -> None:
        result, run = self._unpublish_with_state(ServeState(True, True, "ours"))
        assert result.ok
        run.assert_called_once()

    def test_someone_elses_mapping_is_never_touched(self) -> None:
        result, run = self._unpublish_with_state(
            ServeState(False, True, "Serve is configured, but not for this dashboard's port.")
        )
        assert not result.ok
        assert result.code == "not_ours"
        run.assert_not_called()

    def test_an_undetermined_state_also_refuses(self) -> None:
        """"Could not tell" must not be read as "go ahead".

        The costs are not symmetric: wrongly proceeding destroys configuration the
        operator has to rebuild from memory, while wrongly refusing costs one
        copy-pasted command — which the refusal prints.
        """
        result, run = self._unpublish_with_state(ServeState(None, None, "daemon down"))
        assert not result.ok
        assert result.code == "not_ours"
        run.assert_not_called()

    def test_a_refusal_hands_over_the_manual_command(self) -> None:
        result, _run = self._unpublish_with_state(ServeState(None, None, "daemon down"))
        assert "tailscale serve --https 443 --set-path=/ off" in result.detail

    def test_nothing_configured_is_an_idempotent_success(self) -> None:
        """The caller's goal ("not published") already holds, so do nothing."""
        result, run = self._unpublish_with_state(ServeState(False, False, "no config"))
        assert result.ok
        run.assert_not_called()

    def _unpublish_write_fails(self, stderr: str):
        cli, run = _patch_cli(return_value=_proc(returncode=1, stderr=stderr))
        with cli, run, patch.object(
            tailnet_serve, "serve_state", return_value=ServeState(True, True, "ours")
        ):
            return tailnet_serve.unpublish(_PORT)

    def test_failed_withdrawal_against_stopped_daemon_names_failure_and_remedy(self) -> None:
        """The silent-failure case: the daemon's whole answer is
        "Tailscale is stopped.", which reads like a status line, so without an
        appended hint the operator cannot tell that nothing was withdrawn. The
        verbatim daemon words must survive alongside the hint, never be
        replaced by it."""
        result = self._unpublish_write_fails("Tailscale is stopped.")
        assert not result.ok
        assert result.code == "daemon_unavailable"
        assert "Tailscale is stopped." in result.detail
        assert "Nothing was withdrawn" in result.detail
        assert "tailscale status" in result.detail

    def test_failed_withdrawal_permission_refusal_names_the_remedy(self, monkeypatch) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        result = self._unpublish_write_fails("access denied: serve config")
        assert not result.ok
        assert result.code == "no_permission"
        assert "access denied: serve config" in result.detail
        assert "--operator" in result.detail

    def test_failed_withdrawal_on_windows_names_an_administrator_terminal(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        result = self._unpublish_write_fails(_DENIED)
        assert result.code == "no_permission"
        assert result.detail.startswith(f"{_DENIED} Nothing was withdrawn.")
        assert "Administrator terminal" in result.detail
        assert "sudo" not in result.detail
        assert "$USER" not in result.detail

    def test_failed_withdrawal_with_unclassified_output_stays_verbatim(self) -> None:
        """No hint branch fires for an unrecognized failure — the daemon's own
        words remain the whole answer, unchanged from before the hints."""
        result = self._unpublish_write_fails("something nobody predicted")
        assert not result.ok
        assert result.code == "failed"
        assert result.detail == "something nobody predicted"

    def test_other_ports_only_is_an_idempotent_success(self) -> None:
        """Nothing on our port to withdraw; the other ports' config is not touched."""
        result, run = self._unpublish_with_state(
            ServeState(False, True, "other ports only", port_free=True)
        )
        assert result.ok
        run.assert_not_called()


class TestPublishedDetection:
    def _state(self, stdout: str = "", returncode: int = 0, stderr: str = ""):
        cli, run = _patch_cli(return_value=_proc(stdout, returncode, stderr))
        with cli, run:
            return tailnet_serve.serve_state(_PORT)

    def test_finds_our_port_at_any_depth(self) -> None:
        """Shape-agnostic on purpose — the real schema is unverified here."""
        doc = {
            "Web": {
                "desk.tail1a2b3c.ts.net:443": {
                    "Handlers": {"/": {"Proxy": f"http://127.0.0.1:{_PORT}"}}
                }
            }
        }
        assert self._state(json.dumps(doc)).published is True

    def test_the_dashboard_on_another_https_port_is_not_ours_on_443(self) -> None:
        """The defect a document-wide search produced.

        Dashboard served on HTTPS 8443, something unrelated on 443. Answering "is
        the dashboard served anywhere" said "ours", and the withdrawal then removed
        the unrelated 443 mapping. The question has to be scoped to 443.
        """
        doc = {
            "Web": {
                "desk.tail1a2b3c.ts.net:8443": {
                    "Handlers": {"/": {"Proxy": f"http://127.0.0.1:{_PORT}"}}
                },
                "desk.tail1a2b3c.ts.net:443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}
                },
            }
        }
        assert self._state(json.dumps(doc)).published is False

    def test_accepts_localhost_spelling(self) -> None:
        assert self._state(_doc(f"http://localhost:{_PORT}")).published is True

    def test_tolerates_a_trailing_slash(self) -> None:
        assert self._state(_doc(f"http://127.0.0.1:{_PORT}/")).published is True

    def test_another_port_is_not_ours(self) -> None:
        assert self._state(_doc("http://127.0.0.1:9999")).published is False

    def test_a_port_prefix_is_not_a_match(self) -> None:
        """``54760`` must not satisfy a query for ``5476``."""
        assert self._state(_doc(f"http://127.0.0.1:{_PORT}0")).published is False

    def test_a_bare_numeric_443_key_also_scopes(self) -> None:
        """The TCP-style ``"443"`` key shape, not just ``"host:443"``."""
        doc = {"TCP": {"443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{_PORT}"}}}}}
        assert self._state(json.dumps(doc)).published is True

    def test_empty_output_is_a_real_negative(self) -> None:
        assert self._state("").published is False

    def test_empty_document_is_a_real_negative(self) -> None:
        st = self._state("{}")
        assert st.published is False
        # `configured` is what separates "nothing is served" from "something is
        # served and it is not ours" — the distinction unpublish() relies on.
        assert st.configured is False

    def test_configured_but_not_ours_is_distinguishable(self) -> None:
        st = self._state(_doc("http://127.0.0.1:9999"))
        assert st.published is False
        assert st.configured is True
        # 443 carries a stranger's handler, so the port is NOT free.
        assert st.port_free is False

    def test_other_ports_only_reads_our_port_as_free(self) -> None:
        """A real status document from a Windows tailscale 1.x daemon (hostname
        anonymized).

        One mapping on HTTP 80, nothing anywhere naming 443. The document keys
        its mappings by port in both maps (``TCP`` by bare number, ``Web`` by
        ``host:port``), which is the evidence that lets the absent 443 key be a
        determination — the port is free — rather than an unknown.
        """
        doc = {
            "TCP": {"80": {"HTTP": True}},
            "Web": {
                "desk.tail1a2b3c.ts.net:80": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:9980"}}
                }
            },
        }
        st = self._state(json.dumps(doc))
        assert st.published is False
        assert st.configured is True
        assert st.port_free is True

    def test_a_foreground_serve_on_another_port_reads_as_free(self) -> None:
        """``Foreground`` nests whole ServeConfigs under session ids; the port
        keys inside them are recursed into like any others."""
        doc = {
            "Foreground": {
                "session-abc123def": {
                    "TCP": {"8080": {"HTTP": True}},
                    "Web": {"desk.tail1a2b3c.ts.net:8080": {"Handlers": {"/": {"Proxy": "x"}}}},
                }
            }
        }
        st = self._state(json.dumps(doc))
        assert st.published is False
        assert st.port_free is True

    def test_a_services_only_document_reads_as_free(self) -> None:
        """The tailscale/tailscale#18289 shape: ``Services`` (virtual-IP
        services) is the only content, with a bare TCP port key, while plain
        ``serve status`` says "No serve config" and the node's own 443 is free.
        """
        doc = {"Services": {"svc:mything": {"TCP": {"27224": {"HTTP": True}}}}}
        st = self._state(json.dumps(doc))
        assert st.published is False
        assert st.port_free is True

    def test_the_free_reading_requires_port_shaped_evidence(self) -> None:
        """Six digits is not a port, so it is not evidence of a port-keyed schema."""
        st = self._state(json.dumps({"Sessions": {"123456": {"proxy": "somewhere"}}}))
        assert st.published is None
        assert st.port_free is None

    def test_an_out_of_range_number_is_not_port_evidence(self) -> None:
        st = self._state(json.dumps({"Things": {"host:99999": {"x": 1}}}))
        assert st.published is None
        assert st.port_free is None

    def test_a_key_that_is_evidence_of_our_port_is_never_invisible_to_it(self) -> None:
        """The invariant the free determination stands on, pinned as a property.

        Any key the evidence read parses to OUR port must also be found by the
        port detector — otherwise one key could simultaneously be the hidden
        443 and the port-shaped evidence could declare 443 free. The
        adversarial shapes here (leading zeros, a trailing newline that ``$``
        would match before, Unicode decimal digits that ``\\d`` and ``int()``
        both accept) are exactly the classes where the two predicates can
        disagree.
        """
        adversarial = [
            "443",
            "host:443",
            "host:0443",
            "0443",
            "443\n",
            "host:443\n",
            "host:٤٤٣",  # Arabic-Indic digits: int("٤٤٣") == 443
            "[::1]:443",
            ":443",
            "svc:00443",
        ]
        port = tailnet_serve.SERVE_HTTPS_PORT
        for key in adversarial:
            evidence_port = tailnet_serve._key_port(key)
            if evidence_port == port:
                assert tailnet_serve._port_scoped_subtrees({key: {}}, port), (
                    f"key {key!r} parses as port {port} for the evidence read "
                    f"but the port detector does not find it"
                )

    def test_a_leading_zero_443_key_is_detected_not_free(self) -> None:
        """``host:0443`` names 443; it must land on the refusing path, never on
        the free one."""
        doc = {"Web": {"host:0443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
        st = self._state(json.dumps(doc))
        assert st.port_free is not True

    def test_a_trailing_newline_key_is_not_port_evidence(self) -> None:
        st = self._state(json.dumps({"TCP": {"443\n": {"HTTPS": True}}}))
        assert st.port_free is not True

    def test_unicode_digit_keys_are_not_port_evidence(self) -> None:
        st = self._state(json.dumps({"Web": {"host:٤٤٣": {"x": 1}}}))
        assert st.port_free is not True

    def test_our_handler_beside_a_strangers_at_the_mount_is_not_ours(self) -> None:
        """Ours at `/api`, a stranger's at `/` — the mount we would remove.

        Scoping to the port alone said "ours" here, and the withdrawal would then
        have deleted the stranger's handler at `/`.
        """
        doc = {
            "Web": {
                f"desk.tail1a2b3c.ts.net:{tailnet_serve.SERVE_HTTPS_PORT}": {
                    "Handlers": {
                        "/api": {"Proxy": f"http://127.0.0.1:{_PORT}"},
                        "/": {"Proxy": "http://127.0.0.1:3000"},
                    }
                }
            }
        }
        assert self._state(json.dumps(doc)).published is False

    def test_a_443_subtree_without_our_mount_is_unknown(self) -> None:
        """Something is on 443 but the handler map is unrecognisable → refuse."""
        doc = {"Web": {f"h:{tailnet_serve.SERVE_HTTPS_PORT}": {"Opaque": "shape"}}}
        assert self._state(json.dumps(doc)).published is None

    def test_no_443_key_at_all_is_unknown_not_negative(self) -> None:
        """Serve has config, but nothing this build can attribute to 443.

        Reported as unknown so withdrawal refuses. The assumption being made — a
        mapping on 443 names 443 in some key — holds for anything `publish` created,
        and when it does not hold the cost is a refusal, not a deleted mapping.
        """
        st = self._state(json.dumps({"Foreign": {"proxy": f"http://127.0.0.1:{_PORT}"}}))
        assert st.published is None
        assert st.configured is True
        # Only dict KEYS carry the document's indexing shape; the ``:5476`` in
        # the proxy VALUE above must not count as port-keyed evidence.
        assert st.port_free is None

    @pytest.mark.parametrize("stdout", ["not json at all", "<html>nope</html>"])
    def test_unreadable_output_is_unknown_not_negative(self, stdout: str) -> None:
        assert self._state(stdout).published is None

    def test_missing_cli_is_unknown(self) -> None:
        with patch.object(tailnet_serve, "_cli_path", return_value=None):
            assert tailnet_serve.serve_state(_PORT).published is None

    def test_nonzero_exit_is_unknown_and_keeps_the_reason(self) -> None:
        state = self._state(returncode=1, stderr="daemon busy")
        assert state.published is None
        assert "daemon busy" in state.detail

    def test_status_read_is_not_governance_gated(self) -> None:
        """Inspection is never refused — only the action is.

        Gating the read would make a pinned host unable to see that it is pinned,
        which is the opposite of what the ceiling's own reporting needs.
        """
        cli, run = _patch_cli(return_value=_proc("{}"))
        with cli, run, patch.object(
            tailnet_serve, "is_governance_pinned_off", return_value=True
        ) as probe:
            assert tailnet_serve.serve_state(_PORT).published is False
        probe.assert_not_called()


class TestAConfiguredHttpsPort:
    """``https_port`` (``dashboard.tailscale.https_port``) is the port every read and
    write names, and it is never confused with the gateway port the handler proxies to."""

    _NAME = "desk.tail1a2b3c.ts.net"

    def _two_port_doc(self, *, on_443: str, on_5479: str) -> str:
        return json.dumps(
            {
                "TCP": {"443": {"HTTPS": True}, "5479": {"HTTPS": True}},
                "Web": {
                    f"{self._NAME}:443": {"Handlers": {"/": {"Proxy": on_443}}},
                    f"{self._NAME}:5479": {"Handlers": {"/": {"Proxy": on_5479}}},
                },
            }
        )

    def _run_with_status(self, status: str):
        """The CLI answers ``serve status`` with *status*; every write succeeds."""
        writes: list[list[str]] = []

        def _dispatch(argv, *_a, **_k):
            if argv[1:3] == ["serve", "status"]:
                return _proc(stdout=status)
            writes.append(argv[1:])
            return _proc()

        return (
            patch.object(tailnet_serve, "_cli_path", return_value=_CLI),
            patch.object(tailnet_serve.subprocess, "run", side_effect=_dispatch),
            patch.object(tailnet_serve, "is_governance_pinned_off", return_value=False),
            writes,
        )

    def test_ours_on_the_configured_port_is_published_beside_a_foreign_443(self) -> None:
        doc = self._two_port_doc(
            on_443="http://127.0.0.1:8080", on_5479=f"http://127.0.0.1:{_PORT}"
        )
        cli, run, gov, _writes = self._run_with_status(doc)
        with cli, run, gov:
            state = tailnet_serve.serve_state(_PORT, https_port=5479)
        assert state.published is True
        assert "5479/" in state.detail

    def test_publish_names_the_https_port_and_proxies_to_the_gateway(self) -> None:
        cli, run, gov, writes = self._run_with_status("")
        with cli, run, gov:
            result = tailnet_serve.publish(_PORT, https_port=5479)
        assert result.ok
        assert writes == [["serve", "--bg", "--https=5479", f"http://127.0.0.1:{_PORT}"]]

    @pytest.mark.parametrize("action", ["publish", "unpublish"])
    def test_a_foreign_handler_on_the_configured_port_refuses(self, action: str) -> None:
        doc = self._two_port_doc(
            on_443=f"http://127.0.0.1:{_PORT}", on_5479="http://127.0.0.1:8080"
        )
        cli, run, gov, writes = self._run_with_status(doc)
        with cli, run, gov:
            result = getattr(tailnet_serve, action)(_PORT, https_port=5479)
        assert (result.ok, result.code) == (False, "not_ours")
        assert "5479/" in result.detail
        assert writes == []

    def test_unpublish_names_the_https_port(self) -> None:
        doc = self._two_port_doc(
            on_443="http://127.0.0.1:8080", on_5479=f"http://127.0.0.1:{_PORT}"
        )
        cli, run, gov, writes = self._run_with_status(doc)
        with cli, run, gov:
            assert tailnet_serve.unpublish(_PORT, https_port=5479).ok
        assert writes == [["serve", "--https", "5479", "--set-path=/", "off"]]

    def test_the_gateway_port_and_the_https_port_are_not_confused(self) -> None:
        """Gateway on 5479, serve on 8443: ownership is read on ``8443/`` and the
        write fronts 8443 with the gateway's loopback port."""
        doc = json.dumps(
            {
                "TCP": {"5479": {"HTTPS": True}},
                "Web": {
                    f"{self._NAME}:5479": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:5479"}}}
                },
            }
        )
        cli, run, gov, writes = self._run_with_status(doc)
        with cli, run, gov:
            state = tailnet_serve.serve_state(5479, https_port=8443)
            result = tailnet_serve.publish(5479, https_port=8443)
        assert (state.published, state.port_free) == (False, True)
        assert result.ok
        assert writes == [["serve", "--bg", "--https=8443", "http://127.0.0.1:5479"]]
        assert tailnet_serve.manual_publish_command(5479, https_port=8443) == (
            "tailscale serve --bg --https=8443 http://127.0.0.1:5479"
        )


class TestFunnelIsReported:
    """#59727: a mount also on Funnel is reported as public, and nothing else changes."""

    _HOST = "desk.tail1a2b3c.ts.net"

    def _state(self, allow: object, *, target: str = f"http://127.0.0.1:{_PORT}") -> ServeState:
        port = tailnet_serve.SERVE_HTTPS_PORT
        doc: dict = {"Web": {f"{self._HOST}:{port}": {"Handlers": {"/": {"Proxy": target}}}}}
        if allow is not None:
            doc["AllowFunnel"] = allow
        cli, run = _patch_cli(return_value=_proc(json.dumps(doc)))
        with cli, run:
            return tailnet_serve.serve_state(_PORT)

    def test_funnel_on_our_port_keeps_published_and_says_so(self) -> None:
        state = self._state({f"{self._HOST}:443": True})
        assert (state.published, state.configured, state.port_free) == (True, True, False)
        assert state.funnel is True
        assert state.detail.endswith(tailnet_serve.FUNNEL_DETAIL)

    def test_no_funnel_map_reads_as_tailnet_only(self) -> None:
        state = self._state(None)
        assert (state.published, state.funnel) == (True, False)
        assert state.detail == "Serve is proxying 443/ to the dashboard on port 5476."

    def test_funnel_on_another_port_is_not_ours(self) -> None:
        state = self._state({f"{self._HOST}:8443": True, f"{self._HOST}:443": False})
        assert (state.published, state.funnel) == (True, False)

    def test_an_unreadable_funnel_map_is_unknown(self) -> None:
        state = self._state(["not", "a", "map"])
        assert (state.published, state.funnel) == (True, None)
        assert tailnet_serve.FUNNEL_DETAIL not in state.detail

    def test_funnel_is_not_read_for_a_foreign_handler(self) -> None:
        state = self._state({f"{self._HOST}:443": True}, target="http://127.0.0.1:8080")
        assert (state.published, state.funnel) == (False, None)
