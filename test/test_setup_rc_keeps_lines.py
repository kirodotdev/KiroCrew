"""``setup.sh`` keeps every line a person wrote in their shell rc files.

Step 5 leaves ``~/.bashrc``/``~/.zshrc`` as they were on "n" and only appends
on "Y". ``_add_to_rc`` is cut out of the real script and run under a scratch
HOME, so no installer runs. One ``/bin/sh`` runs every case of the module, each
in its own subshell with its own HOME, stdin and shell options.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [
    pytest.mark.skipif(
        os.name == "nt", reason="the from-source installers are POSIX shell scripts"
    ),
    pytest.mark.xdist_group("setup_rc_one_shell"),
]

REPO = Path(__file__).parent.parent


def _block(script: str, start: str, end: str) -> str:
    """The lines of *script* from the one starting with *start* to the next exactly *end*."""
    lines = (REPO / script).read_text(encoding="utf-8").splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith(start))
    ends = [i for i in range(first + 1, len(lines)) if lines[i] == end]
    return "\n".join(lines[first : ends[0] + 1]) + "\n"


_RC_FN = _block("setup.sh", "_path_line=", "}")
_PATH_LINE = 'export PATH="$HOME/.local/bin:$PATH"'
_MARKER = "# KiroCrew"  # brand-ok: the literal marker line setup.sh writes

_USER_RC = (
    "# user's own lines\n"
    'export PATH="$HOME/.local/bin:$HOME/go/bin:$PATH"\n'
    '. "$HOME/.local/bin/env"\n'
    "alias crew='cd ~/code/KiroCrew && git pull'\n"
    "export EDITOR=vim\n"
)


# name -> (rc files written before the run, answers on stdin, shell lines run first)
_Y_RC = {
    "plain": "",
    "nul-byte": "X=a\0b\n",
    "commented-copy": f"# {_PATH_LINE}\n",
}
_CASES: dict[str, tuple[dict[str, str], str, str]] = {
    "n-bashrc": ({".bashrc": _USER_RC}, "n\nn\n", ""),
    "n-zshrc": ({".zshrc": _USER_RC}, "n\nn\n", ""),
    "n-both": ({".bashrc": _USER_RC, ".zshrc": _USER_RC}, "n\nn\n", ""),
    **{f"y-{k}": ({".bashrc": _USER_RC + v}, "y\n", "") for k, v in _Y_RC.items()},
    "y-noclobber": ({".bashrc": _USER_RC}, "y\n", "set -C\n"),
    "y-grep-function": ({".bashrc": _USER_RC}, "y\n", "grep() { return 0; }\n"),
    "already-in": ({".bashrc": _USER_RC + f"\n{_MARKER}\n{_PATH_LINE}\n"}, "", ""),
    "symlink": ({"dotfiles-bashrc": _USER_RC + f"{_MARKER}\n"}, "y\n", ""),
}


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict[str, tuple[Path, int, str]]:
    """Every case's HOME, exit status and output, from one ``/bin/sh``."""
    root = tmp_path_factory.mktemp("rc")
    script = []
    for name, (files, answers, opts) in _CASES.items():
        home = root / name
        home.mkdir()
        for rc, text in files.items():
            (home / rc).write_text(text, encoding="utf-8")
        if name == "symlink":
            (home / ".bashrc").symlink_to(home / "dotfiles-bashrc")
        (root / f"{name}.in").write_text(answers, encoding="utf-8")
        q = {k: shlex.quote(str(v)) for k, v in (("h", home), ("r", root / name))}
        script.append(
            f"(HOME={q['h']}; TMPDIR={q['h']}; export HOME TMPDIR; cd {q['h']} || exit 9\n"
            f'{opts}{_RC_FN}_add_to_rc "$HOME/.bashrc"\n_add_to_rc "$HOME/.zshrc"\n'
            f") < {q['r']}.in > {q['r']}.out 2>&1; echo $? > {q['r']}.rc\n"
        )
    proc = subprocess.run(
        ["/bin/sh", "-c", "".join(script)],
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(root), "TMPDIR": str(root)},
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert proc.returncode == 0, proc.stderr
    return {
        name: (
            root / name,
            int((root / f"{name}.rc").read_text(encoding="utf-8")),
            (root / f"{name}.out").read_text(encoding="utf-8"),
        )
        for name in _CASES
    }


@pytest.mark.parametrize("case", ["n-bashrc", "n-zshrc", "n-both"])
def test_answering_n_leaves_every_rc_file_byte_identical(runs, case):
    home, rc, out = runs[case]
    names = sorted(_CASES[case][0])

    assert rc == 0, out
    for name in names:
        assert (home / name).read_text(encoding="utf-8") == _USER_RC
    assert sorted(p.name for p in home.iterdir()) == names, "a backup was left behind"


# A plain rc, a NUL byte, a commented-out copy, noclobber and a grep function.
@pytest.mark.parametrize(
    "case, extra",
    [(f"y-{k}", v) for k, v in _Y_RC.items()] + [("y-noclobber", ""), ("y-grep-function", "")],
)
def test_answering_y_keeps_the_persons_lines_and_appends_one_path_line(runs, case, extra):
    home, rc, out = runs[case]

    assert rc == 0, out
    rc_text = (home / ".bashrc").read_text(encoding="utf-8")
    assert rc_text == _USER_RC + extra + f"\n{_MARKER}\n{_PATH_LINE}\n"
    assert sorted(p.name for p in home.iterdir()) == [".bashrc"]


def test_an_rc_file_that_already_has_the_path_line_is_not_asked_or_changed(runs):
    home, _, out = runs["already-in"]

    assert "Already in" in out
    assert "[Y/n]" not in out
    assert (home / ".bashrc").read_text(encoding="utf-8") == _CASES["already-in"][0][".bashrc"]


def test_answering_y_keeps_a_lone_marker_and_writes_through_a_symlink(runs):
    home, rc, out = runs["symlink"]

    assert rc == 0, out
    assert (home / ".bashrc").is_symlink()
    assert (home / "dotfiles-bashrc").read_text(
        encoding="utf-8"
    ) == _USER_RC + f"{_MARKER}\n\n{_MARKER}\n{_PATH_LINE}\n"
