"""Unit tests for kiro-cli login over SSM (cloud/login.py)."""

from __future__ import annotations

import shlex
from pathlib import Path

from kiro_crew.cloud import login, ssm


class _DummyProcess:
    def __init__(self) -> None:
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self):
        return 0 if self.terminated or self.killed else None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True
        return 0


class TestParseLoginOutput:
    def test_device_code_url_and_code(self):
        text = (
            "To sign in, open the following URL:\n"
            "  https://device.sso.us-east-1.amazonaws.com/?user_code=WXYZ-1234\n"
            "and enter the code: WXYZ-1234\n"
        )
        p = login.parse_login_output(text)
        assert p.url == "https://device.sso.us-east-1.amazonaws.com/?user_code=WXYZ-1234"
        assert p.code == "WXYZ-1234"
        assert p.actionable is True
        assert p.already_logged_in is False

    def test_prefers_complete_url_over_bare_verification_uri(self):
        # kiro-cli prints the bare verification_uri FIRST and the code-embedded
        # verification_uri_complete second. We must surface the complete one so the
        # user deep-links to the approve screen instead of a generic sign-in page.
        text = (
            "To sign in, open:\n"
            "  https://device.sso.us-east-1.amazonaws.com/\n"
            "and enter code ABCD-1234, or open:\n"
            "  https://device.sso.us-east-1.amazonaws.com/?user_code=ABCD-1234\n"
        )
        p = login.parse_login_output(text)
        assert p.url == "https://device.sso.us-east-1.amazonaws.com/?user_code=ABCD-1234"
        assert p.code == "ABCD-1234"

    def test_already_logged_in(self):
        p = login.parse_login_output("You are already logged in as user@example.com")
        assert p.already_logged_in is True
        assert p.actionable is True

    def test_social_login_ports(self):
        text = "Waiting for authentication on http://localhost:49153/callback ..."
        p = login.parse_login_output(text)
        assert 49153 in p.ports

    def test_social_login_ports_from_127_and_port_text(self):
        text = "Forward 127.0.0.1:49153 and callback port 49154"
        p = login.parse_login_output(text)
        assert p.ports == [49153, 49154]

    def test_url_trailing_punctuation_stripped(self):
        p = login.parse_login_output("Open https://example.com/verify).")
        assert p.url == "https://example.com/verify"


class TestLoginLogPermissions:
    """The remote login log/FIFO under /tmp capture the device-code URL+code /
    OAuth callback details; they must be created owner-only (umask 077) so a
    second local user on the box can't read them from world-readable /tmp."""

    def test_device_login_command_sets_restrictive_umask(self):
        cmd = login._device_login_command(replace_existing=False)
        # umask 077 must precede the log-creating nohup redirect.
        assert "umask 077" in cmd
        assert cmd.index("umask 077") < cmd.index("login --use-device-flow")

    def test_callback_login_command_hardens_log_and_fifo(self):
        cmd = login._callback_login_command()
        assert "umask 077" in cmd
        # umask must precede both the mkfifo and the log redirect.
        assert cmd.index("umask 077") < cmd.index("mkfifo")
        assert "chmod 600" in cmd  # belt-and-suspenders on the FIFO


class TestIsLoggedIn:
    def test_true(self, monkeypatch):
        monkeypatch.setattr(
            ssm,
            "run_command",
            lambda *a, **k: ssm.CommandResult("Success", "user@example.com", "", 0),
        )
        assert login.is_logged_in("i-0abc", "dev") is True

    def test_false_when_noauth(self, monkeypatch):
        monkeypatch.setattr(
            ssm,
            "run_command",
            lambda *a, **k: ssm.CommandResult("Success", "__NOAUTH__", "", 0),
        )
        assert login.is_logged_in("i-0abc", "dev") is False

    def test_true_when_kiro_auth_token_present(self, monkeypatch):
        monkeypatch.setattr(
            ssm,
            "run_command",
            lambda *a, **k: ssm.CommandResult("Success", login._TOKEN_PRESENT_SENTINEL, "", 0),
        )
        assert login.is_logged_in("i-0abc", "dev") is True

    def test_false_when_not_logged_in_message_and_nonzero_exit(self, monkeypatch):
        # `kiro-cli whoami` prints "Not logged in" and exits non-zero. The check
        # captures stderr (2>&1) and propagates the exit code, so a non-zero
        # result must be logged-out even though stdout has no sentinel.
        monkeypatch.setattr(
            ssm,
            "run_command",
            lambda *a, **k: ssm.CommandResult("Failed", "Not logged in", "", 1),
        )
        assert login.is_logged_in("i-0abc", "dev") is False

    def test_false_when_nonzero_exit_even_without_marker(self, monkeypatch):
        # Exit status is authoritative: any non-zero result is logged-out, even
        # if stdout happens to lack a known failure marker (prevents a stale SSO
        # token file from being mistaken for a valid session).
        monkeypatch.setattr(
            ssm,
            "run_command",
            lambda *a, **k: ssm.CommandResult("Failed", "some unexpected text", "", 1),
        )
        assert login.is_logged_in("i-0abc", "dev") is False


class TestAuthProbe:
    """The probe is tri-state: a failed probe is NOT evidence of being signed out."""

    def test_none_when_command_times_out(self, monkeypatch):
        monkeypatch.setattr(
            ssm, "run_command", lambda *a, **k: ssm.CommandResult("TimedOut", "", "", -1)
        )
        assert login._auth_probe("i-0abc", "dev") is None

    def test_none_when_output_has_no_sentinel(self, monkeypatch):
        monkeypatch.setattr(
            ssm, "run_command", lambda *a, **k: ssm.CommandResult("Failed", "", "boom", 255)
        )
        assert login._auth_probe("i-0abc", "dev") is None

    def test_false_on_positive_noauth_sentinel(self, monkeypatch):
        # The remote script echoes __NOAUTH__ and exits 1 — a non-ok result that
        # is nonetheless a definitive "signed out".
        monkeypatch.setattr(
            ssm,
            "run_command",
            lambda *a, **k: ssm.CommandResult("Failed", login._NOAUTH_SENTINEL, "", 1),
        )
        assert login._auth_probe("i-0abc", "dev") is False


class TestSigninState:
    """``signin_state`` keeps "could not tell" apart from "signed out".

    The dashboard's crew row shows this answer, so a box it could not ask must
    never read as "Needs sign-in". ``is_logged_in`` folds the two together
    because it only gates whether to START a sign-in.
    """

    @staticmethod
    def _box(monkeypatch, check: ssm.CommandResult, whoami: ssm.CommandResult | None = None):
        def fake(_iid, command, *_a, **_k):
            if "--format json" in command and whoami is not None:
                return whoami
            return check

        monkeypatch.setattr(ssm, "run_command", fake)

    def test_kas_bundle_box_signed_in(self, monkeypatch):
        # On the bundle route the box runs `kirocrew kas whoami` (Crew's vault)
        # instead of kiro-cli, and echoes the same sentinel.
        self._box(
            monkeypatch,
            ssm.CommandResult("Success", "Builder ID\n" + login._TOKEN_PRESENT_SENTINEL, "", 0),
        )
        assert login.signin_state("i-1", "p", "r") is True

    def test_kas_bundle_box_signed_out(self, monkeypatch):
        self._box(
            monkeypatch,
            ssm.CommandResult("Failed", "Not signed in\n" + login._NOAUTH_SENTINEL, "", 1),
        )
        assert login.signin_state("i-1", "p", "r") is False

    def test_kiro_cli_box_signed_in_as_the_target(self, monkeypatch):
        self._box(
            monkeypatch,
            ssm.CommandResult(
                "Success", "user@example.com\n" + login._TOKEN_PRESENT_SENTINEL, "", 0
            ),
            ssm.CommandResult(
                "Success", '{"email": "user@example.com", "accountType": "BuilderId"}', "", 0
            ),
        )
        assert login.signin_state("i-1", "p", "r", target=login.KiroLoginTarget()) is True

    def test_unreachable_box_is_unknown(self, monkeypatch):
        self._box(monkeypatch, ssm.CommandResult("TimedOut", "", "", -1))
        assert login.signin_state("i-1", "p", "r") is None
        assert login.is_logged_in("i-1", "p", "r") is False  # the start-a-sign-in gate is unchanged

    def test_box_with_no_kiro_sign_in_program_is_unknown(self, monkeypatch):
        # A crew on another harness (no kiro-cli, not the KAS bundle route): the
        # box refuses before asking anything. Not "signed out".
        self._box(
            monkeypatch,
            ssm.CommandResult(
                "Failed", login.vault.NO_SIGNIN_PROGRAM_SENTINEL + "\nno kiro-cli", "", 1
            ),
        )
        assert login.signin_state("i-1", "p", "r") is None

    def test_identity_that_does_not_read_is_unknown(self, monkeypatch):
        self._box(
            monkeypatch,
            ssm.CommandResult("Success", login._TOKEN_PRESENT_SENTINEL, "", 0),
            ssm.CommandResult("TimedOut", "", "", -1),
        )
        assert login.signin_state("i-1", "p", "r", target=login.KiroLoginTarget()) is None


class TestLogout:
    def test_reports_signed_out_when_session_gone(self, monkeypatch):
        commands: list[str] = []
        monkeypatch.setattr(
            ssm,
            "run_command",
            lambda _i, command, *a, **k: commands.append(command)
            or ssm.CommandResult("Success", "", "", 0),
        )
        monkeypatch.setattr(login, "_auth_probe", lambda *a, **k: False)
        assert login.logout("i-0abc", "dev") is True
        cmd = commands[0]
        # A background `kiro-cli login` still polling would re-authenticate the
        # old account, so it must be killed BEFORE the logout runs.
        assert cmd.index("pkill") < cmd.index("logout")
        # Live `kiro-cli acp` runtimes hold the old account's credential in
        # memory and must not survive the sign-out either.
        assert "kiro-cli acp" in cmd
        assert cmd.index("kiro-cli acp") < cmd.index('"$KIRO" logout')
        # The stale device-code URL+code must not survive the sign-out.
        assert login._LOGIN_LOG_PATH in cmd

    def test_false_when_session_survives(self, monkeypatch):
        monkeypatch.setattr(
            ssm, "run_command", lambda *a, **k: ssm.CommandResult("Success", "", "", 0)
        )
        monkeypatch.setattr(login, "_auth_probe", lambda *a, **k: True)
        assert login.logout("i-0abc", "dev") is False

    def test_false_when_cleanup_command_never_completes(self, monkeypatch):
        # If the cleanup SSM command times out / fails to deliver, the kills it
        # was meant to do (background login, ACP runtimes) may not have landed —
        # the follow-up probe then can't be trusted, so fail closed. The script
        # ends in `exit 0`, so a "Success" status here means the script ran, not
        # that the kills worked; a non-"Success" status is the untrusted case.
        monkeypatch.setattr(
            ssm, "run_command", lambda *a, **k: ssm.CommandResult("TimedOut", "", "", -1)
        )
        probe_called = []
        monkeypatch.setattr(login, "_auth_probe", lambda *a, **k: probe_called.append(1) or False)
        assert login.logout("i-0abc", "dev") is False
        assert probe_called == []  # must not trust a probe after a failed cleanup

    def test_false_when_verification_is_inconclusive(self, monkeypatch):
        # An SSM timeout on the verify probe leaves the session possibly still
        # active. Reporting success would tell the user their account was
        # dropped when it may not have been, so logout must fail CLOSED.
        monkeypatch.setattr(
            ssm, "run_command", lambda *a, **k: ssm.CommandResult("Success", "", "", 0)
        )
        monkeypatch.setattr(login, "_auth_probe", lambda *a, **k: None)
        assert login.logout("i-0abc", "dev") is False

    def test_no_session_to_drop_still_signed_out(self, monkeypatch):
        # `kiro-cli logout` exits non-zero when there was no session to drop, but
        # the cleanup script swallows that and `exit 0`s, so SSM reports Success;
        # the probe then positively confirms signed-out, and logout is a success.
        monkeypatch.setattr(
            ssm, "run_command", lambda *a, **k: ssm.CommandResult("Success", "", "", 0)
        )
        monkeypatch.setattr(login, "_auth_probe", lambda *a, **k: False)
        assert login.logout("i-0abc", "dev") is True


class TestStartDeviceLogin:
    def test_short_circuits_when_logged_in(self, monkeypatch):
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: True)
        p = login.start_device_login("i-0abc", "dev", open_browser=False)
        assert p.already_logged_in is True

    def test_scrapes_and_returns_prompt(self, monkeypatch):
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
        url = "https://device.sso.example.com/verify?user_code=ABCD-9999"
        out = f"Open {url} code: ABCD-9999"
        monkeypatch.setattr(
            ssm, "run_command", lambda *a, **k: ssm.CommandResult("Success", out, "", 0)
        )
        opened = {}
        monkeypatch.setattr(login, "_browser_open_supported", lambda: True)
        # A user's own lookup value keeps the faked opener in process on Windows too.
        monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
        monkeypatch.setattr(login.webbrowser, "open", lambda u, **_k: opened.update(url=u))
        p = login.start_device_login("i-0abc", "dev", open_browser=True)
        assert p.code == "ABCD-9999"
        assert opened["url"] == url

    def test_starts_background_login_without_timeout_killing_prompt(self, monkeypatch):
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
        captured = {}

        def fake_run_command(_instance_id, command, *_args, **_kwargs):
            captured["command"] = command
            return ssm.CommandResult("Success", "Open https://example.com code: ABCD-9999", "", 0)

        monkeypatch.setattr(ssm, "run_command", fake_run_command)
        login.start_device_login("i-0abc", "dev", open_browser=False)
        assert "nohup" in captured["command"]
        assert "login --use-device-flow" in captured["command"]
        assert login._LOGIN_PROCESS_PATTERN in captured["command"]  # the replace pkill
        assert "timeout 20" not in captured["command"]

    def test_headless_browser_open_returns_false(self, monkeypatch):
        called = {"opened": False}
        monkeypatch.setattr(login, "_browser_open_supported", lambda: False)
        monkeypatch.setattr(login.webbrowser, "open", lambda *_a, **_k: called.update(opened=True))
        assert login._open_browser("https://example.com") is False
        assert called["opened"] is False

    def test_falls_back_to_automated_callback_port_login(self, monkeypatch):
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
        commands: list[str] = []
        opened: list[str] = []
        proc = _DummyProcess()
        forwards: list[tuple[str, int, int, str, str]] = []

        def fake_run_command(instance_id, command, profile="", region="", **_kwargs):
            commands.append(command)
            if login._LOGIN_PROCESS_PATTERN in command and "nohup" in command:
                return ssm.CommandResult("Success", "device flow unavailable", "", 0)
            if "mkfifo" in command:
                return ssm.CommandResult(
                    "Success",
                    "Forward http://localhost:49153/callback, then press Enter",
                    "",
                    0,
                )
            if "exec 4<>" in command:
                return ssm.CommandResult(
                    "Success",
                    "Open https://auth.example.com/start?session=abc",
                    "",
                    0,
                )
            raise AssertionError(command)

        def fake_open_port_forward(instance_id, remote_port, local_port, profile, region):
            forwards.append((instance_id, remote_port, local_port, profile, region))
            return proc

        monkeypatch.setattr(ssm, "run_command", fake_run_command)
        monkeypatch.setattr(ssm, "port_is_free", lambda *_a, **_k: True)
        monkeypatch.setattr(ssm, "open_port_forward", fake_open_port_forward)
        monkeypatch.setattr(ssm, "wait_for_local_port", lambda port, **_k: port == 49153)
        monkeypatch.setattr(login, "_open_browser", lambda url: opened.append(url) or True)

        p = login.start_device_login("i-0abc", "dev", "us-west-2", open_browser=True)

        assert p.url == "https://auth.example.com/start?session=abc"
        assert p.ports == [49153]
        assert p.browser_opened is True
        assert p.port_forward is proc
        assert forwards == [("i-0abc", 49153, 49153, "dev", "us-west-2")]
        assert opened == ["https://auth.example.com/start?session=abc"]
        assert any(login._LOGIN_PROCESS_PATTERN in cmd and "nohup" in cmd for cmd in commands)
        # kiro-cli is invoked via the resolved "$KIRO" absolute path now.
        assert any('"$KIRO" login <&3' in cmd for cmd in commands)
        assert any("printf '\\n' >&4" in cmd for cmd in commands)

        p.close()
        assert proc.terminated is True
        assert proc.waited is True

    def test_callback_no_url_reaps_tunnel_and_leaves_no_port_forward(self, monkeypatch):
        # The social-login callback tunnel comes up, but the continued step yields
        # NO usable URL. start_device_login must reap the SSM child itself and
        # return a url-less prompt with port_forward UNSET — otherwise it hands
        # back a live tunnel attached to a url-less prompt that no-url callers
        # (e.g. wizard._verify_operational) may drop without close(), orphaning
        # the child + loopback port.
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
        proc = _DummyProcess()
        reaped: list[object] = []

        def fake_run_command(_instance_id, command, *_args, **_kwargs):
            if login._LOGIN_PROCESS_PATTERN in command and "nohup" in command:
                return ssm.CommandResult("Success", "device flow unavailable", "", 0)
            if "mkfifo" in command:
                return ssm.CommandResult(
                    "Success", "Forward http://localhost:49153/callback, then press Enter", "", 0
                )
            if "exec 4<>" in command:
                # continued step: NO URL in the output
                return ssm.CommandResult("Success", "still waiting, no url yet", "", 0)
            raise AssertionError(command)

        monkeypatch.setattr(ssm, "run_command", fake_run_command)
        monkeypatch.setattr(ssm, "port_is_free", lambda *_a, **_k: True)
        monkeypatch.setattr(ssm, "open_port_forward", lambda *_a, **_k: proc)
        monkeypatch.setattr(ssm, "wait_for_local_port", lambda port, **_k: port == 49153)
        # _close_process delegates here; record the reap.
        monkeypatch.setattr(ssm, "kill_port_forward", lambda p: reaped.append(p))

        p = login.start_device_login("i-0abc", "dev", "us-west-2", open_browser=True)

        assert not p.url  # no usable URL
        assert p.port_forward is None  # NOT handed back a live tunnel
        assert reaped == [proc]  # the tunnel child was reaped in-function
        assert p.error  # a retry hint is surfaced

    def test_callback_port_forward_failure_reports_error(self, monkeypatch):
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
        proc = _DummyProcess()

        def fake_run_command(_instance_id, command, *_args, **_kwargs):
            if login._LOGIN_PROCESS_PATTERN in command and "nohup" in command:
                return ssm.CommandResult("Success", "", "", 0)
            if "mkfifo" in command:
                return ssm.CommandResult("Success", "Use localhost:49153", "", 0)
            raise AssertionError(command)

        monkeypatch.setattr(ssm, "run_command", fake_run_command)
        monkeypatch.setattr(ssm, "port_is_free", lambda *_a, **_k: True)
        monkeypatch.setattr(ssm, "open_port_forward", lambda *_a, **_k: proc)
        monkeypatch.setattr(ssm, "wait_for_local_port", lambda *_a, **_k: False)

        p = login.start_device_login("i-0abc", "dev", "us-west-2", open_browser=False)

        assert p.url == ""
        assert p.ports == [49153]
        assert "SSM callback port-forward did not become ready" in p.error
        assert "49153" in login.social_login_hint(p)
        assert proc.terminated is True

    def test_callback_refuses_when_port_occupied(self, monkeypatch):
        # If the callback port is already taken, refuse before spawning — the
        # OAuth code must never be routed to a foreign local listener.
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)

        def fake_run_command(_instance_id, command, *_args, **_kwargs):
            if login._LOGIN_PROCESS_PATTERN in command and "nohup" in command:
                return ssm.CommandResult("Success", "", "", 0)
            if "mkfifo" in command:
                return ssm.CommandResult("Success", "Use localhost:49153", "", 0)
            raise AssertionError(command)

        monkeypatch.setattr(ssm, "run_command", fake_run_command)
        monkeypatch.setattr(ssm, "port_is_free", lambda *_a, **_k: False)

        def _boom(*_a, **_k):  # pragma: no cover - must not spawn on occupied port
            raise AssertionError("must not open a port-forward on an occupied port")

        monkeypatch.setattr(ssm, "open_port_forward", _boom)
        p = login.start_device_login("i-0abc", "dev", "us-west-2", open_browser=False)
        assert p.ports == [49153]
        assert "already in use" in p.error


class TestWaitUntilLoggedIn:
    def test_returns_true_when_becomes_logged_in(self, monkeypatch):
        monkeypatch.setattr(ssm, "_sleep", lambda *_a: None)
        seq = iter([False, False, True])
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: next(seq))
        assert login.wait_until_logged_in("i-0abc", "dev", attempts=5) is True

    def test_returns_false_when_never(self, monkeypatch):
        monkeypatch.setattr(ssm, "_sleep", lambda *_a: None)
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
        assert login.wait_until_logged_in("i-0abc", "dev", attempts=3) is False

    def test_stops_at_the_wall_clock_budget_however_slow_each_check(self, monkeypatch):
        clock = [0.0]
        checks: list[float] = []
        pauses: list[float] = []

        def slow_check(*_a, **_k):
            checks.append(clock[0])
            clock[0] += 8.0  # one remote check takes seconds of its own
            return False

        def sleep(secs):
            pauses.append(secs)
            clock[0] += secs

        monkeypatch.setattr(login, "_now", lambda: clock[0])
        monkeypatch.setattr(ssm, "_sleep", sleep)
        monkeypatch.setattr(login, "is_logged_in", slow_check)
        lefts: list[float] = []
        assert login.wait_until_logged_in("i-0abc", "dev", on_wait=lefts.append) is False
        assert clock[0] <= login.SIGNIN_WAIT_SECONDS + 8.0
        assert len(checks) < login.SIGNIN_WAIT_ATTEMPTS
        assert lefts == sorted(lefts, reverse=True) and lefts[0] == 142.0
        assert all(p <= login.SIGNIN_POLL_SECONDS for p in pauses)

    def test_no_check_starts_once_a_clipped_pause_reaches_the_deadline(self, monkeypatch):
        clock = [0.0]
        checks: list[float] = []

        def check(*_a, **_k):
            checks.append(clock[0])
            clock[0] += 3.0
            return False

        def sleep(secs):
            clock[0] += secs

        monkeypatch.setattr(login, "_now", lambda: clock[0])
        monkeypatch.setattr(ssm, "_sleep", sleep)
        monkeypatch.setattr(login, "is_logged_in", check)
        # 0 s: check, 3 s: pause clipped to 1 s, 4 s: the deadline -- nothing starts there.
        assert login.wait_until_logged_in("i-0abc", "dev", seconds=4.0) is False
        assert checks == [0.0]
        checks.clear()
        clock[0] = 0.0
        assert login.wait_until_logged_in("i-0abc", "dev", seconds=0) is False
        assert checks == [0.0]  # the first check always runs

    def test_the_spec_and_the_wait_lines_state_the_wall_clock_budget(self):
        root = Path(__file__).resolve().parents[1]
        spec = (root / "docs/system-specs/modules/cloud.md").read_text(encoding="utf-8")
        assert login.signin_wait_limit() == f"about {login.SIGNIN_WAIT_SECONDS / 60:g} min"
        assert "`login.SIGNIN_WAIT_SECONDS`" in spec
        assert f'"{login.signin_wait_limit()}"' in spec
        for path in ("src/kiro_crew/cloud/wizard.py", "src/kiro_crew/cli_cloud.py"):
            assert "plus check time" not in (root / path).read_text(encoding="utf-8")
        assert "plus check time" not in spec + login.signin_wait_limit()

    def test_limit_and_status_wording(self):
        assert login.signin_wait_limit() == "about 2.5 min"
        assert login.signin_wait_status(125.7) == "Waiting for sign-in approval… about 2:05 left"
        assert login.signin_wait_status(-3) == "Waiting for sign-in approval… about 0:00 left"


class TestIdentityProviderFlags:
    """The --identity-provider, --license, and --region flags must be forwarded
    to the kiro-cli login command on the remote instance."""

    def test_device_login_command_appends_all_flags(self):
        cmd = login._device_login_command(
            replace_existing=False,
            identity_provider="https://d-1234567890.awsapps.com/start",
            license_="pro",
            idp_region="us-east-1",
        )
        assert "--identity-provider https://d-1234567890.awsapps.com/start" in cmd
        assert "--license pro" in cmd
        assert "--region us-east-1" in cmd
        # Flags appear on BOTH the stdbuf and the non-stdbuf branches.
        lines_with_login = [ln for ln in cmd.splitlines() if "login --use-device-flow" in ln]
        for line in lines_with_login:
            assert "--identity-provider" in line

    def test_device_login_command_omits_flags_when_empty(self):
        cmd = login._device_login_command(replace_existing=False)
        assert "--identity-provider" not in cmd
        assert "--license" not in cmd
        # --region should NOT appear (avoid confusion with the cloud/EC2 region)
        assert "--region" not in cmd

    def test_device_login_command_partial_flags(self):
        cmd = login._device_login_command(
            replace_existing=False,
            identity_provider="https://d-abc.awsapps.com/start",
        )
        assert "--identity-provider https://d-abc.awsapps.com/start" in cmd
        assert "--license" not in cmd
        assert "--region" not in cmd

    def test_device_login_command_shell_quotes_flag_values(self):
        """Flag values reach a bash script run on the remote instance via SSM,
        so a value carrying a command substitution, spaces, or quotes must land
        as a single quoted token — never as executable shell syntax."""
        evil = "$(touch /tmp/pwned)"
        spaced = "https://idp.example.com/start page"
        quoted = "pro'; touch /tmp/pwned; echo '"
        cmd = login._device_login_command(
            replace_existing=False,
            identity_provider=evil,
            license_=quoted,
            idp_region=spaced,
        )
        # The raw (unquoted) interpolations must NOT appear.
        assert f"--identity-provider {evil}" not in cmd
        assert f"--license {quoted}" not in cmd
        assert f"--region {spaced}" not in cmd
        # The shell-quoted forms must appear instead.
        assert f"--identity-provider {shlex.quote(evil)}" in cmd
        assert f"--license {shlex.quote(quoted)}" in cmd
        assert f"--region {shlex.quote(spaced)}" in cmd
        # Each value round-trips through shell tokenization as ONE token equal
        # to the original string, on every launch branch.
        login_lines = [ln for ln in cmd.splitlines() if "login --use-device-flow" in ln]
        assert login_lines
        for line in login_lines:
            tokens = shlex.split(line.strip().rstrip("&").strip())
            for flag, value in (
                ("--identity-provider", evil),
                ("--license", quoted),
                ("--region", spaced),
            ):
                idx = tokens.index(flag)
                assert tokens[idx + 1] == value

    def test_resume_login_command_shell_quotes_flag_values(self):
        """_resume_login_command delegates to _device_login_command; the
        quoting must survive that path too."""
        evil = "$(id)"
        cmd = login._resume_login_command(identity_provider=evil)
        assert f"--identity-provider {evil}" not in cmd
        assert f"--identity-provider {shlex.quote(evil)}" in cmd

    def test_resume_login_command_forwards_flags(self):
        cmd = login._resume_login_command(
            identity_provider="https://d-1234567890.awsapps.com/start",
            license_="free",
            idp_region="eu-west-1",
        )
        assert "--identity-provider https://d-1234567890.awsapps.com/start" in cmd
        assert "--license free" in cmd
        assert "--region eu-west-1" in cmd

    def test_start_device_login_passes_flags_to_command(self, monkeypatch):
        monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
        captured: dict[str, str] = {}

        def fake_run_command(_instance_id, command, *_args, **_kwargs):
            captured["command"] = command
            return ssm.CommandResult(
                "Success",
                "Open https://device.sso.example.com/?user_code=TEST-1234 code: TEST-1234",
                "",
                0,
            )

        monkeypatch.setattr(ssm, "run_command", fake_run_command)
        from kiro_crew.cloud.login_target import KiroLoginTarget

        login.start_device_login(
            "i-0abc",
            "dev",
            open_browser=False,
            target=KiroLoginTarget.from_fields(
                license="pro", start_url="https://d-test.awsapps.com/start", region="us-east-1"
            ),
        )
        assert "--identity-provider https://d-test.awsapps.com/start" in captured["command"]
        assert "--license pro" in captured["command"]
        assert "--region us-east-1" in captured["command"]

    def test_callback_login_command_does_not_get_identity_flags(self):
        """The social/callback login path uses plain `kiro-cli login` (no
        --use-device-flow), so it should NOT receive the identity flags."""
        cmd = login._callback_login_command()
        assert "--identity-provider" not in cmd
        assert "--license" not in cmd
