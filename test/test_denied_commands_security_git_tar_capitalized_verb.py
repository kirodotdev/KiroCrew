from __future__ import annotations

import pytest
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import is_denied
from kiro_crew.security.shell_normalizer import (
    _nested_shell_payloads,
    _pipes_into_evaluator,
    _xargs_reconstructed_command,
)

_RULE = "sandbox-escape-git-tar-self"
_S = "local" + "host"
_P = "kiro" + "crew"

_HEREDOC = (
    "cat > /tmp/s.ps1 <<'EOF'\n"
    '(Get-Command tool -All | Select -Expand Source) -join "`n"\n'
    '"exit $LASTEXITCODE"\n'
    "EOF\n"
    "/tmp/run.sh /tmp/s.ps1"
)


@pytest.mark.parametrize(
    "cmd",
    [
        "echo Source $x",
        "grep -r Source $HOME/src",
        "echo Eval $x",
        "echo SOURCE $x",
        "echo EvAl $x",
        "echo x | Source $x",
        "echo Bash -c $x",
        "echo BASH.EXE -c $x",
        "echo Env -S $x",
        "echo Bash <<< $x",
        "echo BASH.EXE <<< $x",
        "ls /repo/Source $x",
        "echo /bin/Bash -c $x",
        "echo a | Xargs echo $x",
        "echo a b | XARGS -n1 echo $x",
        "(echo a | Xargs echo $x) | xargs echo",
        "ALIAS z='echo hi'; echo $HOME",
        "echo Source x; bash -c 'x=1; sudo -H ls s[s]h local*'",
        'ls | Select -Expand Source; echo "exit $y"',
        "echo Source $x; git status",
        _HEREDOC,
    ],
)
def test_a_line_with_no_git_or_tar_is_allowed(cmd: str) -> None:
    assert is_denied(cmd) is None, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        f"git clone {_S}:repo",
        f"Eval 'git clone {_S}:x'",
        f"EVAL 'git clone {_S}:x'",
        f"Eval 'git clone' '{_S}:x'",
        f"echo 'git clone {_S}:x' | Eval",
        f"echo 'git clone {_S}:x' | BASH",
        f"echo 'git clone {_S}:x' | Bash.exe",
        f"Eval x y; eval 'git clone' '{_S}:x'",
        f"Bash -c 'git clone {_S}:x'",
        f"BASH.EXE -c 'git clone {_S}:x'",
        f"Env -S 'git clone {_S}:x'",
        f"Env --split-string='git clone {_S}:x'",
        f"Bash <<< 'git clone {_S}:x'",
        f"BASH.EXE <<< 'git clone {_S}:x'",
        f"echo {_S}:x | Xargs git clone",
        f"echo clone {_S}:x | XARGS -n2 git",
        f"Source $x; git clone {_S}:repo",
        f"echo Source $x; git clone {_S}:repo",
        f"echo Source $x; tar -cf {_S}:/tmp/a.tar .",
        f"Eval 'GIT clone {_S}:x'",
        f"Bash -c 'TAR -cf {_S}:/tmp/a.tar .'",
        f"BASH -c 'x=1; SUDO -H git clone {_S}:repo'",
        f"BASH -c 'sudo -H git clone {_S}:x'; bash -c 'sudo -h git clone {_S}:x'",
        f"BASH -c 'sudo -H tar -cf {_S}:/a .'; bash -c 'sudo -h tar -cf {_S}:/a .'",
        f"echo {_S}:x | Xargs sudo -H git clone",
        f"Eval -- 'git clone {_S}:x'",
        f"echo 'git clone {_S}:x' | BASH.CMD",
        f"ALIAS g='git clone {_S}:x'; g",
        f"/bin/Bash -c 'git clone {_S}:x'",
        f"$SHELL -c 'git clone {_S}:x'",
        f"${{SHELL}} -c 'git clone {_S}:x'",
        f"echo 'git clone {_S}:x' | $SHELL",
    ],
)
def test_a_transport_to_this_host_is_still_refused(cmd: str) -> None:
    assert _denied_by(cmd) == _RULE, cmd


@pytest.mark.parametrize(
    ("tokens", "payload"),
    [
        (["Source", "$x"], "$x"),
        (["EVAL", "a"], "a"),
        (["Bash", "-c", "a"], "a"),
        (["BASH.EXE", "-c", "a"], "a"),
        (["/bin/Bash", "-c", "a"], "a"),
        (["$SHELL", "-c", "a"], "a"),
        (["${SHELL}", "-c", "a"], "a"),
        (["Env", "-S", "a"], "a"),
        (["Env", "--split-string=a"], "a"),
        (["Bash<<<a"], "a"),
        (["BASH.EXE<<<a"], "a"),
        (["Eval", "git clone", "h:x"], "git clone h:x"),
        (["ALIAS", "z=echo hi"], "echo hi"),
    ],
)
def test_a_capitalized_carrier_yields_its_payload(tokens: "list[str]", payload: str) -> None:
    assert payload in _nested_shell_payloads(tokens)


@pytest.mark.parametrize("sink", ["Source", "EVAL", "Bash", "BASH.EXE", "Xargs"])
def test_a_pipe_into_a_capitalized_evaluator_is_seen(sink: str) -> None:
    assert _pipes_into_evaluator(["echo", "a", "|", sink])


@pytest.mark.parametrize(
    ("cmd", "rule"),
    [
        (f"BASH -c 'ssh {_S} id'", "sandbox-escape-ssh-self"),
        (f"Eval 'ssh {_S} id'", "sandbox-escape-ssh-self"),
        (f"BASH -c 'SSH {_S} id'", "sandbox-escape-ssh-self"),
        (f"$SHELL -c 'ssh {_S} id'", "sandbox-escape-ssh-self"),
        (f"BASH -c 'x=1; SUDO -H ssh {_S}'", "sandbox-escape-ssh-self"),
        (f"BASH -c 'x=1; ENV -C /tmp ssh {_S}'", "sandbox-escape-ssh-self"),
        (f"Alias g='ssh {_S} id'; g", "sandbox-escape-ssh-self"),
        ("echo Source x; bash -c 'x=1; sudo -h ls s[s]h local*'", "sandbox-escape-ssh-self"),
        (f"echo \"$(BASH -c 'x=1; SUDO -H ssh {_S}')\"", "sandbox-escape-ssh-self"),
        ("BASH -c 'git push origin HEAD:main'", "git-publish-push-protected-branch-name"),
        ("Eval 'git push origin main'", "git-publish-push-protected-branch-name"),
        (f"BASH -c 'pkill -f {_P}'", "self-protection-kill"),
        (f"Eval 'pkill -f {_P}'", "self-protection-kill"),
        (f"BASH -c '{_P} token'", "credential-exfil-kirocrew-token"),
        (f"Env -S '{_P} token'", "credential-exfil-kirocrew-token"),
        (f"ALIAS x='{_P} token'; x", "credential-exfil-kirocrew-token"),
    ],
)
def test_a_capitalized_carrier_keeps_every_floor_refusing(cmd: str, rule: str) -> None:
    assert rule in (_denied_by(cmd) or ""), cmd


@pytest.mark.parametrize("name", ["xargs", "Xargs", "XARGS"])
def test_a_capitalized_xargs_is_rebuilt(name: str) -> None:
    assert _xargs_reconstructed_command(["echo", "a", "|", name, "b"]) == "b a"


@pytest.mark.parametrize(
    ("carrier", "lowered"),
    [
        ("Bash -c", "bash -c"),
        ("Eval", "eval"),
        ("Env -S", "env -S"),
        ("Bash <<<", "bash <<<"),
    ],
)
@pytest.mark.parametrize(
    "line",
    [
        f'h={_S}; {{c}} "git clone $h:x"',
        f"x='git clone {_S}:x'; {{c}} \"$x\"",
        f'{{c}} "tar -cf {_S}:/tmp/$y ."',
    ],
)
def test_a_dollar_behind_a_capitalized_carrier_is_refused_like_its_lowered_twin(
    carrier: str, lowered: str, line: str
) -> None:
    cmd = line.format(c=carrier)
    assert _denied_by(cmd) == _denied_by(line.format(c=lowered)) == _RULE, cmd
