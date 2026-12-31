"""The git/tar-to-self floor pairs its lowered and written walks of a line without
counting payload frames that hold no git or tar word, when the frames it pairs
agree once lowered.

Lowering a line can add such a frame. In ``bash probe.sh sha; ... git -C $C ...``
the lowered ``-c`` reads as ``bash``'s own command flag, so only the lowered walk
finds a payload there, and a ``cut -c1-90`` gives both walks one more. Those frames
are never read, yet they made the frame counts differ, and a line whose walks do
not pair is refused when it carries a ``$``. The line below runs only local git
reads and was refused that way. The controls keep the same shape and add a real
transport to this host, which is still refused. The pairing compares a written word
with its lowered one without building the word's resolved text.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from denied_commands_security_helpers import (  # noqa: F401
    _denied_by,
    _own_address_probe_stays_local,
)

from kiro_crew import security
from kiro_crew.security import is_denied
from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

_RULE = "sandbox-escape-git-tar-self"
_S = "local" + "host"

_SHA = "d861df89ec17e708b244d0f52ef4801bda92bbe3"
_LEAD = (
    "date -u +%FT%TZ; timeout 1200 /home/u/.kiro/crew/bin/with-run-slot bash "
    f"/home/u/work/followup/merge_probe.sh {_SHA}; echo x; C=/work/KiroCrew; "
)
_MINIMAL = _LEAD + "M=$(git -C $C rev-parse refs/remotes/origin/main)"
_REPORTED = (
    _MINIMAL + '; echo "since (${M}): n=$(git -C $C rev-list --count '
    f'{_SHA}..$M -- pyproject.toml)"; P=/home/u/work/poll; '
    "tail -n 1 $P/probe-main.lint | cut -c1-120; "
    "git -C $C status --porcelain | cut -c1-80; ls $C/.git/MERGE_HEAD 2>&1 | cut -c1-90"
)


@pytest.mark.parametrize(
    "cmd",
    [
        _MINIMAL,
        _REPORTED,
        _LEAD.replace("C=", "c=") + "m=$(git -C $c rev-parse HEAD)",
        _LEAD + "git -C $C log -1 --format=%H",
    ],
    ids=["minimal", "reported", "lower-case-name", "plain-git-C"],
)
def test_a_local_git_read_after_a_shell_script_is_allowed(cmd):
    assert is_denied(cmd) is None, cmd
    assert not security._is_git_tar_to_self(cmd.lower(), raw_text=cmd), cmd


@pytest.mark.parametrize(
    "tail",
    [
        f"M=$(git -C $C fetch {_S}:repo main)",
        f"git -C $C push ssh://{_S}/repo main",
        f"H={_S}; git -C $C push $H:repo main",
        f"M=$(sudo -H git -C $C clone {_S}:/srv/repo)",
        f"GIT_SSH_COMMAND='ssh {_S}' git -C $C fetch origin",
        f"bash -c 'git push {_S}:r main'",
        f"tar -cf {_S}:/tmp/x.tar $C",
        "tar -C $C -xf 127.0.0.1:/tmp/x.tar | cut -c1-90",
    ],
    ids=[
        "fetch",
        "push-url",
        "push-var",
        "sudo-H-clone",
        "git-ssh",
        "bash-c",
        "tar-to",
        "tar-from",
    ],
)
def test_a_self_transport_on_the_same_shape_is_still_refused(tail):
    # An earlier rule can name some of these first; this floor refuses each too.
    cmd = _LEAD + tail
    assert is_denied(cmd) is not None, cmd
    assert security._is_git_tar_to_self(cmd.lower(), raw_text=cmd), cmd


def test_the_minimal_line_is_refused_with_a_self_fetch_in_place_of_its_read():
    cmd = _MINIMAL.replace("rev-parse refs/remotes/origin/main", f"fetch {_S}:repo main")
    assert _denied_by(cmd) == _RULE, cmd


_MIXED = (
    f"bash -c 'sudo -h git push {_S}:r m'; bash -c 'sudo -H git push {_S}:r m'; "
    "bash -C 'git status'"
)


@pytest.mark.parametrize(
    "cmd",
    [
        "bash x.sh; git -C /w log; " + _MIXED,
        _MIXED + "; bash y.sh; git -C /w log",
        _LEAD + "M=$(git -C $C rev-parse HEAD); " + _MIXED,
        f"H={_S}:r; bash -c 'sudo -h git push {_S}:r m'; bash -c \"sudo -H git push ${{H}} m\"; "
        "bash -C 'sudo -h git push zzz m'; bash -C y.sh",
        "H=127.0.0.1:r; bash -C 'sudo -h git push zzz m'; bash -c \"sudo -H git push ${H} m\"; "
        "bash -c 'sudo -h git push 127.0.0.1:r m'; C=/w; M=$(git -C $C rev-parse HEAD)",
        f"H={_S}:/x; bash -c 'sudo -h tar -cf {_S}:/x d'; bash -c \"sudo -H tar -cf ${{H}} d\"; "
        "bash -C 'sudo -h tar -cf zzz d'; bash -C y.sh",
    ],
    ids=["lead", "tail", "shape", "var-push", "var-push-ip", "var-tar"],
)
def test_mixed_case_frames_are_refused(cmd):
    assert is_denied(cmd) is not None, cmd
    assert security._is_git_tar_to_self(cmd.lower(), raw_text=cmd), cmd


# Reported by a user: the lowered walk reads ``$r`` after ``git -C`` as ``bash``'s
# script, a frame that can run anything, so these local reads were refused.
@pytest.mark.parametrize(
    "cmd",
    [
        'bash build.sh && git -C "$R" status --short',
        'bash build.sh; git -C "$R" status',
        'sh build.sh && git -C "$R" log',
    ],
    ids=["reported", "semicolon", "sh"],
)
def test_a_local_git_read_at_a_variable_dir_after_a_shell_script_is_allowed(cmd):
    assert is_denied(cmd) is None, cmd
    assert not security._is_git_tar_to_self(cmd.lower(), raw_text=cmd), cmd


@pytest.mark.parametrize(
    "tail",
    [
        'git -C "$R" archive "--remote=." HEAD',
        "git -C \"$R\" archive '--remote=.' HEAD",
        'git -C "$R" archive --rem\\ote=. HEAD',
        'git -C "$R" archive --rem=. HEAD',
        'git -C "$R" status; git archive --remot=. HEAD',
        'git -C "$R" branch',
        'git -C "$R" status;git branch',
        'git -C "$R" status; git branch',
        'git -C "$R" status&&git branch',
        '(git -C "$R" status);(git branch)',
        'git -C "$R" status; Git branch --list',
        'git -C "$R" status; GIT.EXE branch --list',
        'git -C "$R" status; g?t branch --list',
        'git -C "$R" status; gi[t] branch --list',
        'git -C "$R" status; env git branch --list',
        "git -C $R log",
        "git -C ${R} diff --stat",
        'git -C "$@" log',
        'fish -C "$R"',
        'make -C "$R"',
        "git -C $R fetch",
        "git -C $R pull",
        "git -C $R clone $U",
        "git -C $R $V",
        "git -C $R -c $X status",
        "git -C $R -c core.sshCommand=x status",
        "git -C $R -c protocol.ext.allow=always status",
        "GIT_SSH_COMMAND=x git -C $R status",
        "export GIT_SSH_COMMAND=x && git -C $R status",
        "git -C $R status | xargs git clone",
        "git -C $R status; bash -c $S",
        "x -C $R | sh",
        "echo -C $R | bash",
        "$G -C $R status",
        "bash -C $R",
        "eval git -C $R status",
        "git -C $R status > /dev/tcp/127.0.0.1/22",
        'git -C "$(hostname)" status',
        'git -C "${R:-' + _S + '}" status',
        f"git -C $R status && ssh {_S}",
        f"git -C $R clone {_S}:y",
        f"tar -C $R -cf {_S}:/x .",
    ],
)
def test_an_unread_part_after_a_variable_dir_is_still_refused(tail):
    # Each line ran no git or tar that dials this host only when every part is read:
    # a verb, remote, config, environment or script left to run time stays refused.
    cmd = "bash build.sh && " + tail
    assert is_denied(cmd) is not None, cmd
    assert security._is_git_tar_to_self(cmd.lower(), raw_text=cmd), cmd


def test_a_powershell_command_flag_reads_the_same_in_any_case():
    # PowerShell reads ``-C`` as ``-c`` (``-Command``), so both walks find the same
    # ``$R`` payload and the line is judged as ``pwsh -c "$R"`` and ``bash -c "$R"``
    # are. Before the wrapper reader, only the lowered walk paired, and the mismatch
    # refused it.
    for cmd in ('bash build.sh && pwsh -C "$R"', 'bash build.sh && pwsh -c "$R"'):
        assert security._is_git_tar_to_self(cmd.lower(), raw_text=cmd) == (
            security._is_git_tar_to_self(
                'bash build.sh && bash -c "$r"', raw_text='bash build.sh && bash -c "$R"'
            )
        ), cmd


def _repeated_use_line(uses: int, length: int) -> str:
    head = _LEAD + "git -C $C log " + "$a" * uses + "; a="
    return head + "v" * (length - len(head))


# A fresh ``-I -S`` interpreter (no ``PYTHON*`` settings, and no site hook such as a
# coverage ``.pth``) traces only the measured call: never this process's earlier
# allocations, and never a coverage tracer.
_PEAK_PROBE = (
    "import json, sys, tracemalloc\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from kiro_crew import security\n"
    "warm, cmd = json.load(sys.stdin)\n"
    "security._is_git_tar_to_self(warm.lower(), raw_text=warm)\n"
    "tracemalloc.start()\n"
    "verdict = security._is_git_tar_to_self(cmd.lower(), raw_text=cmd)\n"
    "print(json.dumps([tracemalloc.get_traced_memory()[1], verdict]))\n"
)
# The folder this process imports kiro_crew from, so the child runs the same code.
_IMPORT_ROOT = Path(security.__file__).resolve().parents[2]


# On a dev host the child's work took 11.5-12.1 s, with or without a coverage hook in the
# environment, and ``is_denied`` below took at most 5.1 s under a coverage C tracer. 250 s
# gives the child ``default_timeout()``, 125 s, over 10x its work, and leaves the other half
# for the rest of the test.
@pytest.mark.timeout(250)
def test_a_use_repeated_before_its_assignment_is_compared_without_its_expansion(tmp_path):
    # The lowered walk keeps each ``$a`` written before ``a=`` as written. Resolved,
    # the written word would be 5,000 copies of a 10 KiB value.
    cmd = _repeated_use_line(5000, MAX_SCANNABLE_COMMAND_CHARS)
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", _PEAK_PROBE, str(_IMPORT_ROOT)],
        input=json.dumps([_repeated_use_line(10, 400), cmd]),
        cwd=tmp_path,
        capture_output=True,
        timeout=default_timeout(),
        check=False,
        **UTF8_TEXT,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    peak, verdict = json.loads(done.stdout)
    assert peak < 16 * 1024 * 1024
    assert verdict is False
    assert is_denied(cmd) is None
