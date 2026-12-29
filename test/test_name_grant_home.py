"""A program named ``~/...`` is judged as the path the shell's HOME expands it to.

Split from ``test_name_grant.py`` to keep that file under the line target; the
resolution fixtures are shared from there.
"""

from __future__ import annotations

import os
import shlex
from types import SimpleNamespace

import pytest
from test_name_grant import _clear_pins, _program, world  # noqa: F401

from kiro_crew import name_grant, platform_compat
from kiro_crew.platform.guest_paths import session_shell_home

pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="resolution fixtures rely on the POSIX execute bit and a ':'-joined PATH",
)


@pytest.mark.usefixtures("_clear_pins", "world")
class TestHomeRelativePrograms:
    """A program named ``~/...`` is judged as the path the shell expands it to.

    ``~/`` never depends on the working directory: the shell replaces it with
    its ``HOME`` before it runs anything. So it is not a relative path, and an
    app whose packaged agent spec can only spell its tool as ``~/...`` gets the
    same answer as the absolute spelling, every absolute-path rule included,
    when the shell's HOME is known and the line is that one plain command.
    """

    @pytest.fixture
    def home(self, tmp_path):
        home = tmp_path / "userhome"
        home.mkdir()
        return home

    @staticmethod
    def refusal(command: str, home) -> name_grant.Refusal | None:
        return name_grant.name_grant_refusal(command, shell_home=str(home))

    @staticmethod
    def pin(command: str, home) -> None:
        name_grant.pin_human_approval(command, shell_home=str(home))

    def test_a_home_program_outside_the_agent_trees_is_judged_like_its_absolute_path(self, home):
        tool = _program(home / ".local" / "share" / "app" / "bin", "tool")
        refusal = self.refusal("~/.local/share/app/bin/tool --version", home)
        # Not the relative-path refusal: the same witness rule as `tool`'s
        # absolute spelling, which no human has approved yet.
        assert refusal is not None
        assert refusal.code == name_grant.UNWITNESSED
        absolute = shlex.quote(str(tool))
        assert self.refusal(f"{absolute} --version", home).code == name_grant.UNWITNESSED

        self.pin("~/.local/share/app/bin/tool --version", home)
        assert self.refusal("~/.local/share/app/bin/tool --help", home) is None
        # One file, one pin, whichever spelling the human approved.
        assert self.refusal(f"{absolute} --help", home) is None

    def test_an_unknown_shell_home_is_refused(self, home):
        _program(home / "bin", "tool")
        self.pin("~/bin/tool", home)
        for shell_home in (None, "", "relative/home"):
            refusal = name_grant.name_grant_refusal("~/bin/tool --help", shell_home=shell_home)
            assert refusal is not None
            assert refusal.code == name_grant.EXPANDED

    def test_the_shell_home_decides_which_file_is_judged(self, home, tmp_path):
        # A cron job's own HOME: the pin for the gateway user's copy does not
        # vouch for the copy under the job's HOME, which is the file that runs.
        _program(home / "bin", "tool")
        other = tmp_path / "jobhome"
        _program(other / "bin", "tool")
        self.pin("~/bin/tool", home)
        assert self.refusal("~/bin/tool", home) is None
        refusal = self.refusal("~/bin/tool", other)
        assert refusal is not None
        assert refusal.code == name_grant.UNWITNESSED

    def test_a_home_symlink_out_of_the_home_is_refused(self, home, tmp_path):
        outside = _program(tmp_path / "elsewhere" / "bin", "tool")
        (home / "bin").mkdir()
        (home / "bin" / "tool").symlink_to(outside)
        refusal = self.refusal("~/bin/tool --help", home)
        assert refusal is not None
        assert refusal.code == name_grant.EXPANDED

    def test_a_doubled_slash_stays_under_the_home(self, home):
        # Bash makes `~//bin/tool` into `$HOME//bin/tool`, never `/bin/tool`, so
        # the pin for the home file holds and a system file is never consulted.
        _program(home / "bin", "tool")
        self.pin("~/bin/tool", home)
        assert self.refusal("~//bin/tool --help", home) is None
        assert name_grant._home_expansion("~//bin/tool", str(home)) == f"{home}/bin/tool"

    def test_a_dotdot_out_of_the_home_is_refused(self, home, tmp_path):
        _program(tmp_path / "bin", "tool")
        refusal = self.refusal("~/../bin/tool", home)
        assert refusal is not None
        assert refusal.code == name_grant.EXPANDED

    def test_a_home_program_inside_an_agent_tree_is_still_refused(self, home, monkeypatch):
        _program(home / "proj" / "bin", "payload")
        monkeypatch.setattr(
            name_grant, "_agent_writable_roots", lambda: (os.path.normcase(str(home / "proj")),)
        )
        refusal = self.refusal("~/proj/bin/payload --help", home)
        assert refusal is not None
        assert refusal.code == name_grant.AGENT_TREE

    @pytest.mark.parametrize(
        "spelling",
        [
            # `~+` is the working directory and `~-` the previous one, which is
            # exactly what the relative-path rule exists to refuse.
            "~+/bin/tool",
            "~-/bin/tool",
            # Another user's home is not this check's to resolve.
            "~root/bin/tool",
        ],
    )
    def test_other_tilde_prefixes_stay_relative(self, home, spelling):
        refusal = self.refusal(f"{spelling} --help", home)
        assert refusal is not None
        assert refusal.code == name_grant.RELATIVE_PATH

    @pytest.mark.parametrize(
        "command",
        [
            # Quoted or escaped: bash runs `<cwd>/~/bin/tool`, though `shlex`
            # hands each back as the token `~/bin/tool`.
            "'~/bin/tool' --help",
            "\\~/bin/tool --help",
            '"~/bin/tool" --help',
            '~"/bin/tool" --help',
            "\\ ~/bin/tool --help",
            # Anything that runs or expands before the word, or after it.
            "HOME=/x; ~/bin/tool",
            "HOME=/x ~/bin/tool",
            "echo $[HOME=0]; ~/bin/tool",
            "A=$[HOME=0]; ~/bin/tool",
            "~/bin/tool $[HOME=0]",
            'test -v "a[HOME=0]"; ~/bin/tool',
            "cd /tmp && ~/bin/tool",
            "~/bin/tool | head",
            "~/bin/tool > out",
            "~/bin/tool {HOME}>/dev/null",
            "~/bin/tool 'a b' c",
            "~/bin/tool '>' ; rm -rf x",
            "~/bin/tool a\r\nrm x",
            "~/bin/tool\rrm x",
            "~/bin/{tool,other}",
            "~/bin/to*l",
            "~/bin/tool # note",
            "echo $[HOME=0]\n~/bin/tool",
        ],
    )
    def test_a_line_that_is_not_one_plain_command_does_not_vouch(self, home, command):
        _program(home / "bin", "tool")
        self.pin("~/bin/tool", home)
        assert self.refusal("~/bin/tool --help", home) is None
        refusal = self.refusal(command, home)
        assert refusal is not None
        assert "=0" not in refusal.detail

    def test_approving_a_line_that_is_not_one_plain_command_pins_nothing(self, home):
        _program(home / "bin", "tool")
        self.pin("A=$[HOME=0]; ~/bin/tool", home)
        refusal = self.refusal("~/bin/tool", home)
        assert refusal is not None
        assert refusal.code == name_grant.UNWITNESSED

    def test_a_home_spelled_shebang_interpreter_stays_relative(self, home, request):
        # The kernel and `env` do not expand `~`: `#!/usr/bin/env ~/bin/python`
        # runs `<cwd>/~/bin/python`, a file the agent can plant, so judging the
        # HOME file instead would vouch for a program that never runs.
        system_dir, user_dir = request.getfixturevalue("world")
        _program(home / "bin", "python")
        system_env = _program(system_dir, "env")
        script = user_dir / "tool"
        script.write_text(f"#!{system_env} ~/bin/python\n")
        script.chmod(0o700)
        self.pin("tool run", home)
        refusal = self.refusal("tool run", home)
        assert refusal is not None
        assert refusal.code == name_grant.RELATIVE_PATH

    @pytest.mark.parametrize(
        "command",
        [
            "~/bin/tool",
            "~/bin/tool --help",
            "~/bin/tool a b",
            "  ~/bin/tool\t--since=2026-01-01 ~/notes.txt  ",
        ],
    )
    def test_one_plain_home_command_is_honoured(self, home, command):
        _program(home / "bin", "tool")
        self.pin("~/bin/tool", home)
        assert self.refusal(command, home) is None

    def test_an_event_carries_its_shell_home_to_the_check(self, home):
        _program(home / "bin", "tool")
        self.pin("~/bin/tool", home)
        known = SimpleNamespace(shell_home=str(home))
        assert name_grant.shell_home_for_event(known) == str(home)
        assert name_grant.shell_home_for_event(SimpleNamespace()) is None
        assert name_grant.shell_home_for_event(SimpleNamespace(shell_home="")) is None

    def test_a_card_offers_no_home_grant_that_can_never_hold(self, home):
        # With no shell HOME (a channel card, a pod) the later check refuses the
        # grant every time, so the card must not offer it.
        assert name_grant.grants_never_hold("~/bin/tool --help", "~/bin/tool") == (True, True)
        assert name_grant.grants_never_hold(
            "~/bin/tool --help", "~/bin/tool", shell_home=str(home)
        ) == (False, False)
        # A line the plain-command rule refuses never holds as it is, whatever
        # the HOME; each program's own grant still can.
        assert name_grant.grants_never_hold(
            "~/bin/tool | head", "~/bin/tool,head", shell_home=str(home)
        ) == (True, False)

    @pytest.mark.parametrize(
        ("command", "names"),
        [
            ("echo $HOME", ["echo"]),
            ("echo $[HOME=0]; head x", ["echo", "head"]),
            ("A=$[HOME=0]; head x", ["head"]),
            ("head ~/notes.txt", ["head"]),
            ("HOME=/x git log", ["git"]),
        ],
    )
    def test_a_line_with_no_home_program_is_unaffected(self, home, command, names):
        # No `~/` program, so the walk answers exactly as it does on main.
        assert name_grant.program_names(command) == names


class TestSessionShellHome:
    """The HOME a session's own launched process starts with."""

    def test_the_runtime_overlay_wins(self, monkeypatch, tmp_path):
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "gateway"))
        assert session_shell_home(None) == str(tmp_path / "gateway")
        assert session_shell_home({"HOME": str(tmp_path / "job")}) == str(tmp_path / "job")

    def test_an_empty_overlay_home_is_unknown(self, monkeypatch, tmp_path):
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "gateway"))
        assert session_shell_home({"HOME": ""}) is None

    def test_the_provider_event_keeps_the_shell_home(self):
        from kiro_crew.acp.types import AcpEvent
        from kiro_crew.providers.acp_turns import _to_llm_event

        event = _to_llm_event(AcpEvent(kind="permission_request", shell_home="/home/u"))
        assert event.shell_home == "/home/u"

    def test_a_pod_or_a_relative_home_is_unknown(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        assert session_shell_home({"HOME": "relative"}) is None
        monkeypatch.setenv("KIROCREW_POD", "1")
        assert session_shell_home(None) is None
