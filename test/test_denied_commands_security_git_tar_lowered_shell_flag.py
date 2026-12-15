"""The git/tar-to-self floor pairs its lowered and written walks of a line without
counting payload frames that hold no git or tar word, when the frames it pairs
agree once lowered.

Lowering a line can add such a frame. In ``bash probe.sh sha; ... git -C $C ...``
the lowered ``-c`` reads as ``bash``'s own command flag, so only the lowered walk
finds a payload there, and a ``cut -c1-90`` gives both walks one more. Those frames
are never read, yet they made the frame counts differ, and a line whose walks do
not pair is refused when it carries a ``$``. The line below runs only local git
reads and was refused that way. The controls keep the same shape and add a real
transport to this host, which is still refused.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import (  # noqa: F401
    _denied_by,
    _own_address_probe_stays_local,
)

from kiro_crew import security
from kiro_crew.security import is_denied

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
