"""The git/tar self floor reads every word a flat ``echo`` substitution prints.

Same rule, own-host pin and helpers as ``test_denied_commands_security_git_tar_self.py``.
A line whose substitution prints a transport to this host gets the refusal of the line
with that output written out; a line whose output dials nothing stays allowed.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew import security
from kiro_crew.security import argv_floor as _argv_floor
from kiro_crew.security import is_denied

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_STARS = " ".join(f"d{i}/*" for i in range(1, 101))
_FILES = " ".join(f"f{i}.txt" for i in range(400))


@pytest.fixture(autouse=True)
def _pin_own_host_cache(request, _floor_monkeypatch):
    # The sibling suite's pin: a fixed own-host cache with the resolved-once latch
    # set, and the DNS-alias layer stubbed to "not self", so nothing here resolves.
    own_mp = pytest.MonkeyPatch()
    request.addfinalizer(own_mp.undo)
    own = security.socket.gethostname().strip().lower()
    pinned = frozenset(name for name in {own, own.split(".", 1)[0]} if name)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", pinned)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    own_mp.setattr(_argv_floor, "_OWN_HOST_RESOLVE_NEXT_TRY", float("inf"))
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)


@pytest.mark.parametrize(
    ("cmd", "written_out"),
    [
        (
            'GIT_SSH_COMMAND="$(echo ssh localhost)" git fetch origin',
            'GIT_SSH_COMMAND="ssh localhost" git fetch origin',
        ),
        (
            'git -c core.sshCommand="$(echo ssh localhost)" fetch o',
            'git -c core.sshCommand="ssh localhost" fetch o',
        ),
        (
            "git ls-remote `echo far.example.com localhost`:x",
            "git ls-remote far.example.com localhost:x",
        ),
        ("git $(echo clone localhost:x)", "git clone localhost:x"),
        ("git -C . $(echo fetch localhost:x)", "git -C . fetch localhost:x"),
        ("env git $(echo ls-remote localhost:x)", "env git ls-remote localhost:x"),
        ("g?t $(echo ls-remote localhost:x)", "g?t ls-remote localhost:x"),
        ('sh -c "git clone $(echo y localhost:x)"', 'sh -c "git clone y localhost:x"'),
        ('bash -c "$(echo git clone localhost:x)"', 'bash -c "git clone localhost:x"'),
        ("tar $(echo -cf localhost:a.tar) .", "tar -cf localhost:a.tar ."),
        ("eval $(echo git clone localhost:x)", "eval git clone localhost:x"),
        ("eval `echo git ls-remote localhost:x`", "eval git ls-remote localhost:x"),
        ("git $(echo -ne clone localhost:x)", "git clone localhost:x"),
        ("git $(echo -E clone localhost:x)", "git clone localhost:x"),
        ("git $(echo clone$() localhost:x)", "git clone localhost:x"),
        ("git $(echo clone`` localhost:x)", "git clone localhost:x"),
        ("bash -c $'git $(echo clone localhost:x)'", "bash -c 'git clone localhost:x'"),
        ("bash -c $'git \\x24(echo clone localhost:x)'", "bash -c 'git clone localhost:x'"),
        # Single-quoted, the frame that runs it (the payload, the carried value) splices it.
        ("bash -c '$(echo git clone localhost:x)'", "bash -c 'git clone localhost:x'"),
        (
            "GIT_SSH_COMMAND='$(echo ssh localhost)' git fetch origin",
            "GIT_SSH_COMMAND='ssh localhost' git fetch origin",
        ),
        (
            "git -c core.sshCommand='$(echo ssh localhost)' fetch o",
            "git -c core.sshCommand='ssh localhost' fetch o",
        ),
        ("git $(echo clone localhost\\:x)", "git clone localhost\\:x"),
        ("git $(echo clone\\ localhost:x)", "git clone localhost:x"),
        ('git $(echo clone l"ocal"host:x)', 'git clone l"ocal"host:x'),
        # An assignment keeps the output one word; ``env``'s argument is split.
        (
            "GIT_SSH_COMMAND=$(echo ssh localhost) git fetch origin",
            'GIT_SSH_COMMAND="ssh localhost" git fetch origin',
        ),
        ("env MSG=$(echo a git clone localhost:x)", "env MSG=a git clone localhost:x"),
        ("sudo MSG=$(echo a git clone localhost:x)", "sudo MSG=a git clone localhost:x"),
        (
            "env A=$(echo 1) MSG=$(echo a git clone localhost:x)",
            "env A=1 MSG=a git clone localhost:x",
        ),
        ("git clone -b$(:) X=$(echo y localhost:x)", "git clone -b X=y localhost:x"),
        # A printed quote stays data for the shell that runs the carried command or payload.
        (
            'git -c core.sshCommand="$(echo \'ssh "localhost"\')" ls-remote far.example.com:x',
            "git -c core.sshCommand='ssh \"localhost\"' ls-remote far.example.com:x",
        ),
        (
            'git -c core.sshCommand="$(echo "ssh \'localhost\'")" ls-remote far.example.com:x',
            "git -c core.sshCommand=\"ssh 'localhost'\" ls-remote far.example.com:x",
        ),
        (
            'GIT_SSH_COMMAND="$(echo \'ssh "localhost"\')" git fetch origin',
            "GIT_SSH_COMMAND='ssh \"localhost\"' git fetch origin",
        ),
        (
            "GIT_SSH_COMMAND=$(echo 'ssh \"localhost\"') git fetch origin",
            "GIT_SSH_COMMAND='ssh \"localhost\"' git fetch origin",
        ),
        ('bash -c "$(echo \'git clone "localhost:x"\')"', "bash -c 'git clone \"localhost:x\"'"),
        ("eval $(echo \"git clone 'localhost:x'\")", "eval git clone \\'localhost:x\\'"),
    ],
)
def test_printed_transport_is_refused_like_the_line_written_out(cmd, written_out):
    assert _denied_by(written_out) is not None, written_out
    assert _denied_by(cmd) == _denied_by(written_out), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        "git $(echo clone github.com:x)",
        "eval $(echo git clone github.com:x)",
        "git $(echo clone localhost:x | tr -d :)",
        'git commit -m "$(echo fix the dev server on localhost:3000)"',
        "git commit -m 'git $(echo clone localhost:x)'",
        "cat > notes.md <<'EOF'\nRun `echo hello world` first\nEOF",
        "git commit -m \"$(cat <<'EOF'\nfix: x\n\nRun `echo hello world` to check.\nEOF\n)\"",
        f"git add $(echo {_FILES})",
        f"tar -czf b.tgz $(echo {_STARS})",
        "tar -czf $(echo out dir).tgz src",
        "echo $(echo git clone localhost:x)",
        # Bash assigns or matches these outputs as one word and runs none of them.
        'MSG=$(echo docs: git clone localhost:repo) && git commit -m "$MSG"',
        'TITLE=$(echo "fix git fetch from localhost:9418") gh pr create',
        "export MSG=$(echo hi git fetch localhost:x)",
        "m+=`echo a git clone localhost:x`",
        "[[ $(echo git clone localhost:x) == y ]] && echo ok",
        "[[ -n x && $(echo git clone localhost:x) == y ]] && echo ok",
        "case $(echo git clone localhost:x) in y) echo ok;; esac",
        'if true; then MSG=$(echo docs: git clone localhost:repo); fi; git commit -m "$MSG"',
        "{ MSG=$(echo docs: git clone localhost:repo); }",
        "if [[ $(echo git clone localhost:x) == y ]]; then echo ok; fi",
        'f() { MSG=$(echo docs: git clone localhost:repo); git commit -m "$MSG"; }; f',
        "case x in y) MSG=$(echo docs: git clone localhost:repo) ;; esac",
        'A=$(echo x y) MSG=$(echo docs: git clone localhost:repo) && git commit -m "$MSG"',
        'out="$(bash -c \'MSG=$(echo docs: git clone localhost:repo); git commit -m "$MSG"\')"',
        (
            "cat > body.md <<'EOF'\n## Problem\nIt is broken.\nEOF\n"
            'TITLE=$(echo "fix git fetch from localhost:9418") && gh pr create --title "$TITLE"'
            " --body-file body.md"
        ),
        (
            '# Commit what\'s staged\nMSG=$(echo "fix: git clone localhost:repo is refused")\n'
            'git commit -m "$MSG"'
        ),
        'A=`echo x` MSG=`echo docs: git clone localhost:repo` git commit -m "$MSG"',
        "bash -c 'MSG=$(echo docs: git clone localhost:repo); git commit -m \"$MSG\"'",
        "eval 'MSG=$(echo docs: git clone localhost:repo)'",
        "bash -c '[[ $(echo git clone localhost:x) == y ]] && echo ok'",
        "git commit -F - <<< $(echo fix: git fetch localhost:x)",
        "GIT_SSH_COMMAND='M=$(echo hi ssh localhost); ssh far' git fetch origin",
        "git -c alias.ci='!MSG=$(echo docs: git clone localhost:repo); git commit -m \"$MSG\"' ci",
        "git -c alias.ci='!A=1 MSG=$(echo docs: git clone localhost:repo); git commit -m \"$MSG\"' ci",
        "export a[0]=$(echo a git clone localhost:x)",
        "notes[1]=$(echo fix: git clone localhost:repo works)",
        'a[0]=1 MSG=$(echo docs: git clone localhost:repo) && git commit -m "$MSG"',
        "function f { MSG=$(echo docs: git clone localhost:repo); }",
        'bash -c "MSG=\\$(echo docs: git clone localhost:repo)"',
        "bash -c 'git commit -F - <<< $(echo fix: git fetch localhost:x)'",
        "bash -c 'A=$(echo 1) git commit -F - <<< $(echo fix: git fetch localhost:x)'",
        'git commit -m "$(echo \'fix "localhost:3000" in the dev server\')"',
        'MSG=$(echo \'docs: git clone "localhost:repo"\') && git commit -m "$MSG"',
        'git commit -m $(echo "it\'s fine on localhost:3000")',
        # Under ``IFS=,`` bash keeps ``backup localhost:notes`` and ``clone localhost:x``
        # one word each, so git opens no transport: a line naming IFS keeps main's answer.
        "IFS=,; git clone $(echo './source,backup localhost:notes')",
        "IFS=,; git $(echo clone localhost:x)",
    ],
)
def test_printed_words_that_dial_nothing_stay_allowed(cmd):
    assert is_denied(cmd) is None, cmd
