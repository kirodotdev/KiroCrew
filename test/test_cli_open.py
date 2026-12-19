"""Tests for ``kirocrew open`` (``cli_open.py``), the CLI face of the desktop
app's ``kirocrew://`` URL scheme.

The slot-key grammar lives twice -- here in Python and in
``website/electron/deep-link.js`` for the Electron shell -- because neither side
can import the other. The pin test at the bottom reads the JavaScript source and
asserts the two regexes are byte-identical, so a change to one without the other
goes red here. The same class pins the resolver's other copies of a Python rule:
the app-name grammar, the SSH host and crew-name rules its
``kirocrew://remote-crew/add`` shape checks, and the Bot name cap and samples
its ``kirocrew://members`` shape checks.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from kiro_crew import cli_open, members
from kiro_crew.apps import manifest_names
from kiro_crew.cli_open import DeepLinkError, build_deep_link, open_url
from kiro_crew.computer_use import windows_desktop
from kiro_crew.instances import registry as instances_registry
from kiro_crew.instances import validation as instances_validation
from kiro_crew.instances.registry import _ID_RE

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEEP_LINK_JS = _REPO_ROOT / "website" / "electron" / "deep-link.js"
_APP_NAME_SAMPLES = (
    _REPO_ROOT / "website" / "electron" / "test" / "fixtures" / "app-name-samples.json"
)
_SSH_HOST_SAMPLES = (
    _REPO_ROOT / "website" / "electron" / "test" / "fixtures" / "ssh-host-samples.json"
)
_MEMBER_NAME_SAMPLES = (
    _REPO_ROOT / "website" / "electron" / "test" / "fixtures" / "member-name-samples.json"
)


class TestBuildDeepLink:
    def test_bare_scheme_when_no_session(self):
        assert build_deep_link() == "kirocrew://"
        # An empty session is "no target", not an error: it opens the app.
        assert build_deep_link(session="") == "kirocrew://"

    def test_session_is_percent_encoded_like_the_dashboard_link(self):
        assert build_deep_link(session="cos-quick-chat") == "kirocrew://chat?sid=cos-quick-chat"
        assert (
            build_deep_link(session="hook:cos:menubar-chat")
            == "kirocrew://chat?sid=hook%3Acos%3Amenubar-chat"
        )

    def test_accepts_the_percent_encoded_sid_from_the_dashboard_url(self):
        # The help says to paste the dashboard URL's ?sid= value, which is encoded.
        try:
            url = build_deep_link(session="hook%3Acos%3Amenubar-chat")
        except DeepLinkError as exc:
            pytest.fail(f"the dashboard's encoded sid was refused: {exc}")
        assert url == "kirocrew://chat?sid=hook%3Acos%3Amenubar-chat"
        with pytest.raises(DeepLinkError):
            build_deep_link(session="x%2Fy")
        # Decoded once only: a twice-encoded key still carries '%' and is refused.
        with pytest.raises(DeepLinkError):
            build_deep_link(session="hook%253Acos%253Amenubar-chat")

    @pytest.mark.parametrize(
        "session", ["a b", "-leading", "a" * 201, "x/y", "../x", "cos-quick-chat\n"]
    )
    def test_refuses_what_the_desktop_resolver_refuses(self, session):
        with pytest.raises(DeepLinkError):
            build_deep_link(session=session)

    def test_crew_link_names_the_crew_and_the_session(self):
        assert (
            build_deep_link(session="chat-3-1785870239", crew="devbox-1")
            == "kirocrew://chat?crew=devbox-1&sid=chat-3-1785870239"
        )
        assert (
            build_deep_link(session="hook%3Acos%3Amenubar-chat", crew="devbox-1")
            == "kirocrew://chat?crew=devbox-1&sid=hook%3Acos%3Amenubar-chat"
        )

    # "" is a supplied --crew (e.g. an unset "$CREW"), not an omitted one: it must
    # not fall through to a hub link for the same session.
    @pytest.mark.parametrize("crew", ["", "Dev Box", "UPPER", "-lead", "a" * 64, "a/b"])
    def test_crew_that_is_not_a_crew_id_is_refused(self, crew):
        with pytest.raises(DeepLinkError, match="crew id"):
            build_deep_link(session="cos-quick-chat", crew=crew)

    def test_crew_session_key_is_capped_at_the_hint_store_limit(self):
        assert build_deep_link(session="a" * 128, crew="devbox-1").endswith("sid=" + "a" * 128)
        with pytest.raises(DeepLinkError, match="128"):
            build_deep_link(session="a" * 129, crew="devbox-1")

    def test_crew_without_a_session_is_refused(self):
        with pytest.raises(DeepLinkError, match="session"):
            build_deep_link(crew="devbox-1")
        with pytest.raises(DeepLinkError, match="session"):
            build_deep_link(crew="")


class TestOpenUrl:
    def test_macos_and_linux_use_the_shared_launcher_and_wait_for_its_exit(self, monkeypatch):
        launched = []

        def launch(url, *, wait_for_exit=None):
            launched.append((url, wait_for_exit))
            return True

        monkeypatch.setattr(cli_open, "desktop_launcher_available", lambda: True, raising=False)
        monkeypatch.setattr(cli_open, "open_with_default_app", launch)
        for platform in ("darwin", "linux"):
            assert open_url("kirocrew://chat?sid=k", platform=platform) == (
                True,
                "open_with_default_app",
            )
        assert launched == [("kirocrew://chat?sid=k", 2.0), ("kirocrew://chat?sid=k", 2.0)]

    def test_no_registered_handler_is_a_failure(self, monkeypatch):
        # The launcher exiting non-zero ("No application knows how to open URL",
        # xdg-open's exit 3/4) is what the shared helper reports as False here.
        monkeypatch.setattr(cli_open, "desktop_launcher_available", lambda: True, raising=False)
        monkeypatch.setattr(
            cli_open, "open_with_default_app", lambda url, *, wait_for_exit=None: False
        )
        assert open_url("kirocrew://", platform="linux") == (
            False,
            "no application is registered for kirocrew://",
        )

    def test_no_desktop_session_is_named_not_reported_as_no_handler(self, monkeypatch):
        def refuse(url, **_kwargs):
            raise AssertionError("with no desktop session nothing is launched")

        monkeypatch.setattr(cli_open, "desktop_launcher_available", lambda: False, raising=False)
        monkeypatch.setattr(cli_open, "open_with_default_app", refuse)
        assert open_url("kirocrew://", platform="linux") == (
            False,
            "no desktop session or URL opener on this host",
        )

    def test_windows_uses_startfile_not_the_shared_launcher(self, monkeypatch):
        # A user's own lookup value keeps the faked opener in process on Windows too.
        monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
        monkeypatch.setattr(windows_desktop, "session_id", lambda: 1)
        opened = []
        monkeypatch.setattr(cli_open.os, "startfile", opened.append, raising=False)

        def refuse(url, **_kwargs):
            raise AssertionError("the shared launcher refuses Windows; it must not be called there")

        monkeypatch.setattr(cli_open, "open_with_default_app", refuse)
        assert open_url("kirocrew://", platform="win32") == (True, "os.startfile")
        assert opened == ["kirocrew://"]

    def test_windows_startfile_error_is_a_failure(self, monkeypatch):
        def boom(url):
            raise OSError("no application is associated")

        # A user's own lookup value keeps the faked opener in process on Windows too.
        monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
        monkeypatch.setattr(windows_desktop, "session_id", lambda: 1)
        monkeypatch.setattr(cli_open.os, "startfile", boom, raising=False)
        assert open_url("kirocrew://", platform="win32") == (False, "no application is associated")

    @pytest.mark.parametrize(
        ("session", "reason"),
        [(0, windows_desktop.SESSION0_REASON), (None, windows_desktop.UNREADABLE_REASON)],
        ids=["session-0", "unreadable"],
    )
    def test_windows_without_a_desktop_session_names_it_and_starts_nothing(
        self, monkeypatch, session, reason
    ):
        def refuse(url):
            raise AssertionError("in Session 0 os.startfile opens nothing anyone sees")

        monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
        monkeypatch.setattr(windows_desktop, "session_id", lambda: session)
        monkeypatch.setattr(cli_open.os, "startfile", refuse, raising=False)
        assert open_url("kirocrew://", platform="win32") == (False, reason)


class TestCli:
    def _run(self, monkeypatch, tmp_path, capsys, *argv):
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
        monkeypatch.setattr(sys, "argv", ["kirocrew", *argv])
        from kiro_crew.cli import main

        with pytest.raises(SystemExit) as exc:
            main()
        out, err = capsys.readouterr()
        return exc.value.code, out, err

    def test_print_writes_the_url_and_opens_nothing(self, monkeypatch, tmp_path, capsys):
        opened = []
        monkeypatch.setattr(cli_open, "open_url", lambda url: opened.append(url) or (True, "stub"))
        code, out, _ = self._run(
            monkeypatch, tmp_path, capsys, "open", "cos-quick-chat-high", "--print"
        )
        assert code == 0
        assert out.strip() == "kirocrew://chat?sid=cos-quick-chat-high"
        assert opened == []

    def test_no_session_prints_the_bare_scheme(self, monkeypatch, tmp_path, capsys):
        code, out, _ = self._run(monkeypatch, tmp_path, capsys, "open", "--print")
        assert code == 0
        assert out.strip() == "kirocrew://"

    def test_invalid_session_exits_2_with_a_reason(self, monkeypatch, tmp_path, capsys):
        code, out, err = self._run(monkeypatch, tmp_path, capsys, "open", "bad key", "--print")
        assert code == 2
        assert out == ""
        assert "session key" in err

    def test_crew_option_prints_the_crew_link(self, monkeypatch, tmp_path, capsys):
        code, out, _ = self._run(
            monkeypatch,
            tmp_path,
            capsys,
            "open",
            "chat-3-1785870239",
            "--crew",
            "devbox-1",
            "--print",
        )
        assert code == 0
        assert out.strip() == "kirocrew://chat?crew=devbox-1&sid=chat-3-1785870239"

    def test_invalid_crew_exits_2_with_a_reason(self, monkeypatch, tmp_path, capsys):
        code, out, err = self._run(
            monkeypatch, tmp_path, capsys, "open", "cos-quick-chat", "--crew", "Dev Box", "--print"
        )
        assert code == 2
        assert out == ""
        assert "crew id" in err

    def test_open_hands_the_url_to_the_os_opener(self, monkeypatch, tmp_path, capsys):
        opened = []
        monkeypatch.setattr(cli_open, "open_url", lambda url: opened.append(url) or (True, "stub"))
        code, _, _ = self._run(monkeypatch, tmp_path, capsys, "open", "cos-quick-chat")
        assert code == 0
        assert opened == ["kirocrew://chat?sid=cos-quick-chat"]

    def test_failed_open_exits_1_and_names_the_fallback(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli_open, "open_url", lambda url: (False, "no handler"))
        code, _, err = self._run(monkeypatch, tmp_path, capsys, "open")
        assert code == 1
        assert "no handler" in err
        assert "kirocrew token" in err


def _js_regex(name: str) -> str:
    source = _DEEP_LINK_JS.read_text(encoding="utf-8")
    match = re.search(rf"const {name} = /(.+?)/;", source)
    assert match, f"{name} not found in deep-link.js"
    return match.group(1)


def _js_int(name: str) -> int:
    source = _DEEP_LINK_JS.read_text(encoding="utf-8")
    match = re.search(rf"const {name} = (\d+);", source)
    assert match, f"{name} not found in deep-link.js"
    return int(match.group(1))


class TestGrammarAgreesWithTheElectronResolver:
    """The Python and JavaScript sides accept exactly the same values."""

    def test_slot_key_regex_is_identical(self):
        assert cli_open._SLOT_KEY_RE.pattern == _js_regex("SLOT_KEY_RE")

    def test_crew_slot_key_regex_is_identical(self):
        assert cli_open._CREW_SLOT_KEY_RE.pattern == _js_regex("CREW_SLOT_KEY_RE")

    def test_app_name_samples_agree_with_the_manifest_grammar(self):
        # deep-link.js checks ``kirocrew://apps/detail/<name>`` with plain logic
        # rather than a copy of ``KEBAB_RE``; deep-link.test.js runs the same
        # samples through it, so the two grammars cannot drift apart.
        samples = json.loads(_APP_NAME_SAMPLES.read_text(encoding="utf-8"))
        assert samples["valid"] and samples["invalid"]
        for name in samples["valid"]:
            assert manifest_names.KEBAB_RE.fullmatch(name), name
        for name in samples["invalid"]:
            assert not manifest_names.KEBAB_RE.fullmatch(name), name

    def test_app_name_length_cap_is_the_manifest_cap(self):
        source = _DEEP_LINK_JS.read_text(encoding="utf-8")
        match = re.search(r"const APP_NAME_MAX_LENGTH = (\d+);", source)
        assert match, "APP_NAME_MAX_LENGTH not found in deep-link.js"
        assert int(match.group(1)) == manifest_names.APP_NAME_MAX_LENGTH

    def test_scheme_is_identical(self):
        source = _DEEP_LINK_JS.read_text(encoding="utf-8")
        assert f'const SCHEME = "{cli_open.SCHEME}";' in source

    def test_ssh_host_samples_agree_with_validate_ssh_host(self):
        # deep-link.js checks a remote-crew link's host with its own copy of
        # this rule (``isSshHost``); deep-link.test.js runs the same samples
        # through it, so the copy cannot admit a host the gateway refuses.
        samples = json.loads(_SSH_HOST_SAMPLES.read_text(encoding="utf-8"))
        assert samples["valid"] and samples["invalid"]
        for host in samples["valid"]:
            assert instances_validation.validate_ssh_host(host) == host, host
        for host in samples["invalid"]:
            with pytest.raises(instances_validation.SshValidationError):
                instances_validation.validate_ssh_host(host)

    def test_ssh_host_length_cap_is_the_gateway_cap(self):
        assert _js_int("SSH_HOST_MAX_LENGTH") == instances_validation._MAX_HOST_LEN

    def test_crew_name_length_cap_is_the_registry_cap(self):
        assert _js_int("CREW_NAME_MAX_LENGTH") == instances_registry.INSTANCE_NAME_MAX

    def test_crew_id_regex_is_the_registry_id_rule(self):
        # A crew link names a crew by its registry id; a drifted copy would turn a
        # valid crew into an "unknown crew" error. JS `$` stands for Python `\Z`.
        assert _js_regex("CREW_ID_RE") == _ID_RE.pattern.replace("\\Z", "$")

    def test_member_name_samples_agree_with_the_readable_member_rule(self):
        # deep-link.js checks a members link's name with ``isMemberName``, which
        # must admit every name the gateway can hold; deep-link.test.js runs the
        # same samples through it.
        samples = json.loads(_MEMBER_NAME_SAMPLES.read_text(encoding="utf-8"))
        assert samples["readable"] and samples["refused"]
        for name in samples["readable"]:
            assert members.is_readable_member_name(name), repr(name)
        for name in samples["refused"]:
            assert not members.is_readable_member_name(name), repr(name)

    def test_member_name_length_cap_is_the_gateway_cap(self):
        assert _js_int("MEMBER_NAME_MAX_LENGTH") == members.MEMBER_NAME_MAX_CHARS
