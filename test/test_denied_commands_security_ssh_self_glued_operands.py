"""Tests for a program glued behind a separator in the ssh-to-self floor.

Bash splits ``cd /tmp;ls s* l*`` at the ``;`` and runs ``ls``, so ``s*`` and ``l*``
are file names, as in the spaced ``cd /tmp ; ls s* l*``. This reading applies only to
a line of plain words whose every command lists files. A glob that bash runs after
a glued separator keeps its host check. The rest of the floor is pinned by
``TestSandboxEscapeSshSelf`` in ``test_denied_commands_security_ssh_self.py``.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import argv_floor as _argv_floor

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"


@pytest.fixture
def every_host_is_self(monkeypatch):
    """Every DNS lookup answers "this host", so only the floor's reading decides."""
    monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: True)


@pytest.mark.usefixtures("every_host_is_self")
class TestGluedProgramOperands:
    @pytest.mark.parametrize(
        "text",
        [
            "cd /tmp;ls s* l*",
            "true|ls s* l*",
            "cd tmp&&ls s* l*",
            "cd tmp||ls s?h local*",
            "cd -- tmp;ls -l s* *.*",
            "cd /tmp;ls s* l* | wc -l",
            "cd tmp;ls a|ls s*h l*",
        ],
    )
    def test_a_glob_operand_of_a_glued_program_is_a_file_name(self, text):
        assert _denied_by(text) is None, text

    @pytest.mark.parametrize(
        "text",
        [
            # The glob is the program bash runs after the separator.
            "cd /tmp;s?h local*",
            "true|s?h local*",
            "cd tmp&&s?h local* id",
            "cd tmp;ls a;s?h local*",
            "cd tmp;ls s* l*;s?h local*",
            # A wrapper glued behind a separator runs the glob.
            "cd tmp;env s?h local*",
            "cd tmp;sudo s?h local*",
            "true|xargs s?h local*",
            # A program that runs its operands, or a word bash steps over.
            "cd tmp;watch s?h local*",
            "cd tmp;strace s?h local*",
            "cd tmp;x+=1 s?h local*",
            # Text a later command can run, a binding of the program name, a path
            # that picks another program, or a word that is not plain.
            "cd /tmp;echo s?h 127* id | bash",
            "cd tmp;echo s?h 127* id >x.sh;bash x.sh",
            "ls(){ ssh $@; };cd /tmp;ls s?h local*",
            "alias ls=ssh;cd /tmp;ls s?h local*",
            "cd tmp;./ls s?h local*",
            # ``LS`` is another program than ``ls`` on a case-sensitive file system.
            "cd /tmp;LS s?h local*",
            "CD /tmp;ls s?h local*",
            "(cd tmp;ls s?h local*)",
            # A literal self host stays refused whatever the program word.
            "cd tmp;ssh localhost",
            "cd tmp;ls s?h localhost",
            # Shapes the split keeps out: ``|&``, ``;&`` and ``!`` before the program.
            "cd tmp|&s?h local*",
            "cd tmp;&s?h local*",
            "cd tmp;! s?h local*",
        ],
    )
    def test_a_glob_bash_runs_after_a_glued_separator_is_refused(self, text):
        assert _denied_by(text) == _RULE, text

    @pytest.mark.parametrize(
        "glued",
        ["cd /tmp;ls s* l*", "true|ls s* l*", "cd tmp&&ls s?h local*", "cd tmp;ls a|ls s*h l*"],
    )
    def test_a_glued_line_reads_as_its_spaced_twin(self, glued):
        spaced = glued.replace(";", " ; ").replace("&&", " && ").replace("|", " | ")
        assert _denied_by(glued) == _denied_by(spaced), (glued, spaced)
