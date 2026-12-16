"""A line that is one simple ``gh search`` command is not an ssh call in ``sandbox-escape-ssh-self``.

gh sends a search's words to GitHub and runs none of them, so ``ssh`` there is a
search term. Read as the ssh verb, it turned gh's ``-R owner/name`` repo flag into
ssh's remote forward and the search was refused. Any other line keeps the old
reading. These tests judge every host as one this machine cannot classify, the
worst case a host meets.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew import security
from kiro_crew.security import argv_floor as _argv_floor

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_RULE = "sandbox-escape-ssh-self"


@pytest.fixture(autouse=True)
def _every_host_unclassified(request, _floor_monkeypatch):
    own_mp = pytest.MonkeyPatch()
    request.addfinalizer(own_mp.undo)
    own = security.socket.gethostname().strip().lower()
    pinned = frozenset(name for name in {own, own.split(".", 1)[0]} if name)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_NAMES_CACHE", pinned)
    _floor_monkeypatch.setattr(_argv_floor, "_OWN_HOST_RESOLVE_DONE", True)
    _floor_monkeypatch.setattr(_argv_floor, "_NETLINK_ADDRS_PUBLISHED", True)
    own_mp.setattr(_argv_floor, "_OWN_HOST_RESOLVE_NEXT_TRY", float("inf"))
    # No DNS: every name the floor asks about reads as one that did not resolve.
    _floor_monkeypatch.setattr(_argv_floor, "_resolved_host_verdict", lambda host, **_kw: True)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param('gh search issues "ssh" -R kirodotdev/KiroCrew', id="double-quoted-term"),
        pytest.param("gh search issues ssh -R kirodotdev/KiroCrew", id="bare-term"),
        pytest.param(
            "gh search prs 'ssh' -R kirodotdev/KiroCrew --state open", id="prs-single-quoted"
        ),
        pytest.param("gh search issues ssh localhost", id="term-then-host-word"),
    ],
)
def test_one_plain_gh_search_line_is_not_an_ssh_call(text):
    assert _denied_by(text) is None, text


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("ssh -R 1080 localhost", id="reverse-socks"),
        pytest.param("gh search issues x; ssh -R 1080 localhost", id="after-separator"),
        pytest.param("gh search issues x\nssh -R 1080 localhost", id="second-line"),
        pytest.param("gh search issues $(ssh localhost)", id="substitution"),
        pytest.param("gh search issues ssh -R 1080 localhost | sh", id="piped-to-shell"),
        pytest.param("gh(){ ssh -R 1080 localhost; }; gh search issues x", id="gh-function"),
        pytest.param("GH_PAGER=x gh search issues ssh -R 1080 localhost", id="assignment-first"),
        pytest.param("/tmp/gh search issues ssh -R 1080 localhost", id="gh-at-a-path"),
        pytest.param("sudo gh search issues ssh -R 1080 localhost", id="behind-a-wrapper"),
        pytest.param("gh search ssh -R 1080 localhost", id="not-a-search-kind"),
    ],
)
def test_any_other_line_keeps_the_ssh_reading(text):
    assert _denied_by(text) == _RULE, text
