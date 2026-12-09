"""An inherited ``ENV`` does not decline a name grant; ``BASH_ENV`` still does.

``name_grant.environment_refusal()`` declines every name grant while the
inherited environment can redefine a program name as a shell function before
the command runs. ``ENV`` names a start-up file that only an INTERACTIVE POSIX
shell reads, and the shell that runs an agent command is started with ``-c``
and no ``-i``. A container image that exports ``ENV`` for its interactive logins
must therefore not cost every name grant on that host its auto-approve.

The first class pins the decision. The second is the premise it rests on,
measured on the real shells: ``bash -c`` and ``sh -c`` never source ``ENV``,
while ``bash -c`` does source ``BASH_ENV``, which is why that one stays refused.
"""

from __future__ import annotations

import os
import shlex
import shutil

import pytest
from installer_test_helpers import run_bounded

from kiro_crew import name_grant, platform_compat

pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="the inherited-preload refusal and the shells it models are POSIX-only",
)

#: A start-up file path of the shape a container image exports for its
#: interactive logins. Its content never matters to the decision under test.
_CONTAINER_ENV_VALUE = "/etc/container-interactive-rc"


@pytest.fixture(autouse=True)
def _clear_pins():
    """Each test starts and ends with no pinned program identities."""

    name_grant._PINS.clear()
    yield
    name_grant._PINS.clear()


@pytest.fixture
def system_dir(tmp_path, monkeypatch):
    """A hermetic search path whose only directory stands in for the system bins."""

    system = tmp_path / "usr" / "bin"
    system.mkdir(parents=True)
    head = system / "head"
    head.write_bytes(b"\x7fELF\x02\x01\x01\x00 not a real binary\n")
    head.chmod(0o700)

    monkeypatch.setattr(name_grant, "_agent_search_path", lambda: str(system))

    def fake_system_bin(name: str) -> str | None:
        candidate = system / name
        return str(candidate) if candidate.is_file() else None

    monkeypatch.setattr(platform_compat, "trusted_system_bin", fake_system_bin)
    monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: ())
    monkeypatch.setattr(name_grant, "_path_is_ambiguous", lambda: False)
    return system


class TestInheritedEnvDecision:
    """What ``environment_refusal`` answers for an inherited ``ENV``."""

    def test_an_inherited_env_does_not_decline_a_name_grant(self, system_dir, monkeypatch):
        assert name_grant.name_grant_refusal("head file") is None
        monkeypatch.setenv("ENV", _CONTAINER_ENV_VALUE)
        assert name_grant.environment_refusal() is None
        assert name_grant.name_grant_refusal("head file") is None

    def test_an_inherited_bash_env_still_declines(self, system_dir, monkeypatch):
        # The variable a NON-interactive bash does source stays refused, so the
        # decision above is about which shell reads the file, not a looser gate.
        monkeypatch.setenv("BASH_ENV", _CONTAINER_ENV_VALUE)
        refusal = name_grant.environment_refusal()
        assert refusal is not None
        assert refusal.code == name_grant.AMBIGUOUS_ENV

    def test_env_written_in_the_command_line_still_refuses(self, system_dir):
        # A command-position prefix is a different subject: the command itself
        # chooses the start-up file, so it is refused rather than reasoned about.
        assert name_grant.program_names(f"ENV={_CONTAINER_ENV_VALUE} head file") is None


def _child_env(**overrides: str) -> dict[str, str]:
    """The test process's environment with no shell preload, plus *overrides*."""

    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS")
        and not key.startswith(name_grant._BASH_FUNC_KEY_PREFIX)
        and not value.startswith(name_grant._BASH_FUNC_VALUE_PREFIX)
    }
    env.update(overrides)
    return env


class TestNonInteractiveShellPremise:
    """The shells an agent command runs under, started the way the harness starts them."""

    @pytest.fixture
    def shadowing_rc(self, tmp_path):
        """A start-up file that shadows ``head``, and a file ``head`` would read."""

        rc = tmp_path / "rc"
        rc.write_text("head() { echo SHADOWED; }\n", encoding="utf-8")
        data = tmp_path / "data.txt"
        data.write_text("real line\nsecond line\n", encoding="utf-8")
        return rc, data

    @staticmethod
    def _run_head(shell: str, data, tmp_path, env: dict[str, str]) -> str:
        # run_bounded's default bound sits under pytest-timeout's ceiling, so a
        # wedged shell is reaped by the helper rather than the test runner.
        proc = run_bounded(
            [shell, "-c", f"head -n 1 {shlex.quote(str(data))}"],
            env,
            cwd=str(tmp_path),
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stdout.strip()

    @pytest.mark.parametrize("shell_name", ["bash", "sh"])
    def test_a_dash_c_shell_does_not_source_env(self, shell_name, shadowing_rc, tmp_path):
        shell = shutil.which(shell_name)
        if shell is None:
            pytest.skip(f"{shell_name} is not installed on this host")
        rc, data = shadowing_rc
        out = self._run_head(shell, data, tmp_path, _child_env(ENV=str(rc)))
        assert out == "real line"

    def test_the_probe_sees_a_shadow_when_bash_sources_bash_env(self, shadowing_rc, tmp_path):
        # Positive control: the same start-up file DOES shadow `head` once a
        # non-interactive shell reads it, so the negative case above is a real
        # observation and not a probe that cannot see a function.
        shell = shutil.which("bash")
        if shell is None:
            pytest.skip("bash is not installed on this host")
        rc, data = shadowing_rc
        out = self._run_head(shell, data, tmp_path, _child_env(BASH_ENV=str(rc)))
        assert out == "SHADOWED"


#: The function and export lines of a stock RHEL-family ``/etc/profile.d/which2.sh``.
_WHICH2_SH = """\
which_declare="declare -f"
which ()
{
(alias; eval ${which_declare}) | /usr/bin/which --tty-only --read-alias --read-functions --show-tilde --show-dot "$@"
}
export which_declare
export -f which
"""

#: That function as bash 5 exports it, spelled out for hosts with no bash.
_STOCK_WHICH_EXPORT = (
    "() {  ( alias;\n eval ${which_declare} ) | /usr/bin/which --tty-only --read-alias"
    ' --read-functions --show-tilde --show-dot "$@"\n}'
)


class TestStockWhichExport:
    """The ``which`` function a stock RHEL-family login exports does not decline."""

    @pytest.mark.parametrize("key", ["BASH_FUNC_which%%", "BASH_FUNC_which()"])
    def test_the_stock_which_export_does_not_decline(self, system_dir, monkeypatch, key):
        monkeypatch.setenv(key, _STOCK_WHICH_EXPORT)
        monkeypatch.setenv("which_declare", "declare -f")
        assert name_grant.environment_refusal() is None
        assert name_grant.name_grant_refusal("head file") is None

    def test_the_unquoted_spelling_does_not_decline(self, system_dir, monkeypatch):
        monkeypatch.setenv("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT.replace('"$@"', "$@"))
        monkeypatch.delenv("which_declare", raising=False)
        assert name_grant.environment_refusal() is None

    @pytest.mark.parametrize(
        ("key", "value", "declare"),
        [
            ("BASH_FUNC_which%%", "() {  payload\n}", "declare -f"),
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT + "; payload", "declare -f"),
            # A newline in place of the space before "$@" runs the argument.
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT.replace(' "$@"', '\n"$@"'), ""),
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT.replace("eval ", "eval\n"), ""),
            # `eval $ {which_declare}` runs a program named `$` from PATH.
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT.replace("${", "$ {"), ""),
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT.replace("| ", "|\n"), ""),
            # Bash reads a vertical tab or a carriage return as part of a word.
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT.replace("alias;\n ", "alias;\x0b"), ""),
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT.replace("( alias", "(\ralias"), ""),
            ("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT, "declare -f; payload"),
            ("BASH_FUNC_head%%", _STOCK_WHICH_EXPORT, "declare -f"),
        ],
    )
    def test_anything_else_still_declines(self, system_dir, monkeypatch, key, value, declare):
        monkeypatch.setenv(key, value)
        monkeypatch.setenv("which_declare", declare)
        refusal = name_grant.environment_refusal()
        assert refusal is not None
        assert refusal.code == name_grant.AMBIGUOUS_ENV

    def test_another_function_beside_the_stock_which_still_declines(self, system_dir, monkeypatch):
        monkeypatch.setenv("BASH_FUNC_which%%", _STOCK_WHICH_EXPORT)
        monkeypatch.setenv("BASH_FUNC_head%%", "() {  payload\n}")
        refusal = name_grant.environment_refusal()
        assert refusal is not None
        assert refusal.code == name_grant.AMBIGUOUS_ENV

    def test_the_export_real_bash_writes_does_not_decline(self, system_dir, monkeypatch, tmp_path):
        # The premise: the body is matched as this host's bash actually prints it,
        # not only as the constant above spells it.
        shell = shutil.which("bash")
        if shell is None:
            pytest.skip("bash is not installed on this host")
        rc = tmp_path / "which2.sh"
        rc.write_text(_WHICH2_SH, encoding="utf-8")
        script = f". {shlex.quote(str(rc))}; env -0"
        proc = run_bounded([shell, "-c", script], _child_env(), cwd=str(tmp_path))
        assert proc.returncode == 0, proc.stderr
        exported = dict(
            entry.split("=", 1)
            for entry in proc.stdout.split("\0")
            if entry.startswith(("BASH_FUNC_which", "which_declare="))
        )
        keys = [key for key in exported if key in ("BASH_FUNC_which%%", "BASH_FUNC_which()")]
        if len(keys) != 1:
            # Apple's bash 3.2 and other builds export under another key shape.
            pytest.skip("this host's bash does not write the BASH_FUNC_<name>%% / () export")
        monkeypatch.setenv(keys[0], exported[keys[0]])
        monkeypatch.setenv("which_declare", exported["which_declare"])
        assert name_grant.environment_refusal() is None
