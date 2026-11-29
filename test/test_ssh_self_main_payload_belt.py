"""main's multi-line payload reading stays in the belt, read on the uncut text.

``_reaches_self_over_ssh`` runs main's own loop over ``_shell_payload_sources`` on the
line as written: a heredoc or here-string body a shell payload carries is judged as main
judges it, before any data-body cut this floor's scanner leg makes. Each row below is
refused on main; cutting the body before that loop read it let every one through.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

import kiro_crew.security.argv_floor as _argv_floor


@pytest.fixture(autouse=True)
def _remote_hosts_resolve_not_self(_floor_monkeypatch):
    """Judge with the address list published and every remote name resolving elsewhere, as
    the ssh-self suites do, so a refusal here comes from the line's own reading."""
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: False)
    # No hosts file: ``localhost`` is self by the floor's own literal reading, not a lookup.
    _floor_monkeypatch.setattr(_argv_floor, "_hosts_file_paths", lambda: ())


_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"
_G = "s?h"

_MAIN_PAYLOAD_REFUSE = {
    "cat-file-then-cat": "bash -c 'cat > /tmp/notes.md <<EOF\nrepro: %s -p 2222 dev@%s\nEOF\n"
    "cat /tmp/notes.md'" % (_G, _L),
    "echo-here-string": "echo bash<<<'true\n%s %s id'" % (_G, _L),
    "cat-pipe-crontab": "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "cat-pipe-tee": "bash -c 'cat <<EOF | tee docs/d.md\nconnect with:\n\n    %s -p 2222 dev@%s\n"
    "EOF'" % (_V, _L),
    "cat-file-then-echo": "bash -c 'cat > docs/notes.md <<E\n%s %s id\nE\necho done'" % (_G, _L),
    "git-commit-F": "git commit -F - <<'EOF'\nbash -c 'x\n%s -p 22 %s id'\nEOF" % (_V, _L),
    "gh-pr-comment": "bash -lc 'gh pr comment 5 --body-file - <<EOF\n%s %s id\nEOF'" % (_V, _L),
    "gh-pr-create": "bash -c 'gh --repo o/r pr create --body-file - <<EOF\n%s %s id\nEOF'"
    % (_V, _L),
    "cat-heredoc-to-file": "bash -c 'cat <<EOF > notes.txt\n%s %s id\nEOF\necho done'" % (_V, _L),
}


#: The refusal the argv floor itself makes. Three rows also match the static deny pattern for
#: a literal ``ssh localhost``, which carries the same rule id, so the rule id alone cannot
#: tell whether main's payload reading still refuses them; the floor's diagnostic can.
_FLOOR_REFUSAL = "rule=%s component=argv-floor" % _RULE


@pytest.mark.parametrize("key", sorted(_MAIN_PAYLOAD_REFUSE))
def test_a_row_mains_payload_reading_refuses_stays_refused(key):
    from kiro_crew.security import is_denied

    verdict = is_denied(_MAIN_PAYLOAD_REFUSE[key]) or ""
    assert _FLOOR_REFUSAL in verdict, (key, verdict[-200:])


# main's existing over-refusal, unchanged by this PR: a heredoc or here-string body that
# only a printing or writing command consumes (``cat`` / ``tee`` / ``crontab -`` /
# ``git commit -F -`` / ``gh ... --body-file -``), inside a shell payload or at the top
# level. main's payload reading judges such a body as a script and refuses it; this head
# keeps main's reading, so each row is refused here exactly as on main. Clearing these is a
# behaviour change to main's reading, not part of this floor.
_MAIN_OVER_REFUSED_DATA_BODIES = [
    "env FOO=bar bash -c 'cat <<EOF\nnice ssh localhost id\nEOF\n:'",
    "cat <<'EOF'\nbash -c 'true\ns?h localhost id'\nEOF\necho done",
    "git commit -F - <<'EOF'\nbash -c 'x\ns?h localhost id'\nEOF",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -c 'cat <<EOF | tee /tmp/x\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF' > /tmp/x",
    "bash -c 'git commit -F - <<EOF\ns?h localhost id\nEOF'",
    "bash -ec 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -o pipefail -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash --noprofile -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -euo pipefail -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF' extra",
    "bash --rcfile /tmp/x -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash --login -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -l -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -i -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -lc 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "zsh -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "zsh -fc 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "ksh -Ec 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "ksh -ec 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "ksh -E -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "ksh -o rc -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "ksh -o errexit -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "sh -ec 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -o rc -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -O extdebug -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "ksh -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "sh -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "dash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF\nexit 0'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF\nexit'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF\n:'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF\ntrue'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF\nexit 137'",
    "cat >~/.bash_logout <<'EOF'\nbash -c 'true\nbash -c \"true\n/usr/bin/s?h localhost id\"'\nEOF\n:",
    "cat >~/.bash_logout <<'EOF'\nbash -c 'true\nbash -c \"true\n/usr/bin/s?h localhost id\"'\nEOF\ntrue",
    "bash -c 'tee /tmp/x <<'\\''EOF'\\''\ns?h localhost id\nEOF'",
    "bash -c 'git commit -F - <<'\\''EOF'\\''\ns?h localhost id\nEOF'",
    "gh pr comment 9332 --body-file - <<'EOF'\nbash -c 'true\ns?h localhost id'\nEOF",
    "gh issue create -t x --body-file=- <<'EOF'\nbash -c 'true\ns?h localhost id'\nEOF",
    "gh pr create -F - <<'EOF'\nbash -c 'true\ns?h localhost id'\nEOF",
    "gh --repo owner/repo pr comment 1 --body-file - <<'EOF'\nbash -c 'true\ns?h localhost id'\nEOF",
    "gh -R owner/repo issue comment 1 --body-file - <<'EOF'\nbash -c 'true\ns?h localhost id'\nEOF",
    "gh --repo=owner/repo pr comment 1 --body-file - <<'EOF'\nbash -c 'true\ns?h localhost id'\nEOF",
    "command bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF'; false",
    "bash -c 'cat <<EOF | crontab -\n0 3 * * 0 /usr/local/bin/backup.sh\nEOF' > /tmp/out",
    'bash -lc "cat <<EOF\nssh -p 22 localhost id\nEOF\nexit"',
    'bash -lc "cat <<EOF\nssh -p 22 localhost id\nEOF\nexit 0"',
]


@pytest.mark.parametrize("cmd", _MAIN_OVER_REFUSED_DATA_BODIES)
def test_a_data_body_main_refuses_is_refused_here_too(cmd):
    """Parity pin: main refuses this printed or written body; this head does the same."""
    assert _denied_by(cmd) == _RULE, cmd
