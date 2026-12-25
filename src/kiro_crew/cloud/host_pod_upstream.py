"""Which repository a host clones for ``ctx.hosts.pod``: the checkout's own upstream.

The host fetches what a bundle does not carry (its base, and every commit when nothing is
sent) from the repository the checkout itself tracks, never from a constant. The gateway
reads that remote's URL and its default branch from the checkout's own git config
(``host_pod_bundle.upstream``) and hands both to the host job as data; an app passes no URL.

A URL is accepted only in three shapes, each matched whole by :data:`UPSTREAM_RE`:

* ``https://host[:port]/path``, with no userinfo at all (a token in it is a credential);
* ``ssh://[user@]host[:port]/path``, the user with no password;
* ``user@host:path``, the scp-like form.

Nothing else: no ``http``, ``git``, ``file`` or ``ext::`` transport, no password, no query,
no whitespace or shell character, no value that starts with ``-``. The host job
(``host_pod_job.py``, which cannot import this) checks the same pattern again, and a test
pins the two equal. An app sees the URL as host and path only (:func:`shown`).

For a checkout of the public repository the upstream is exactly what it always was: the
canonical :data:`kiro_crew.cloud.ec2.PUBLIC_REPO_URL` and ``main``.
"""

from __future__ import annotations

import re
from typing import NamedTuple

#: A host name: letters, digits, dots and hyphens, not starting or ending with either.
_HOST = r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
#: A user name with no password.
_USER = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}"
#: A path: no leading ``/`` or ``-``, then the characters git paths use.
_PATH = r"[A-Za-z0-9._~+][A-Za-z0-9._~/+-]{0,250}"
_PORT = r"(?::[0-9]{1,5})?"
#: The URL shapes an upstream may have.
UPSTREAM_PATTERN = (
    r"(?=.{1,300}\Z)"
    rf"(?:https://{_HOST}{_PORT}/{_PATH}"
    rf"|ssh://(?:{_USER}@)?{_HOST}{_PORT}/{_PATH}"
    rf"|{_USER}@{_HOST}:/?{_PATH})\Z"
)
UPSTREAM_RE = re.compile(UPSTREAM_PATTERN)
#: The most characters an upstream URL may have (the lookahead at the pattern's start).
MAX_UPSTREAM_CHARS = 300
#: A default branch name.
BRANCH_PATTERN = r"(?!.*\.\.)(?!.*//)(?!.*\.lock\Z)[A-Za-z0-9][A-Za-z0-9._/-]{0,99}(?<![./])\Z"
BRANCH_RE = re.compile(BRANCH_PATTERN)

#: Refused: the checkout's upstream has a URL off :data:`UPSTREAM_RE`.
UPSTREAM_NOT_ALLOWED = "upstream_not_allowed"


class Upstream(NamedTuple):
    """The remote a checkout tracks: its name there, its URL, its default branch."""

    remote: str
    url: str
    branch: str

    @property
    def ref(self) -> str:
        return f"refs/remotes/{self.remote}/{self.branch}"


def allowed(url: str) -> bool:
    """Whether *url* is an upstream URL a host may be told to fetch from."""
    return isinstance(url, str) and UPSTREAM_RE.match(url) is not None


def branch_allowed(branch: str) -> bool:
    return isinstance(branch, str) and BRANCH_RE.match(branch) is not None


def shown(url: str) -> str:
    """*url* as an app sees it: host and path, no user and no port; ``""`` when not allowed."""
    if not allowed(url):
        return ""
    if url.startswith(("https://", "ssh://")):
        rest = url.split("://", 1)[1]
        authority, _, path = rest.partition("/")
        host = authority.rsplit("@", 1)[-1].split(":", 1)[0]
        return f"{host}/{path}"
    host, _, path = url.split("@", 1)[1].partition(":")
    return f"{host}/{path.lstrip('/')}"


__all__ = [
    "BRANCH_PATTERN",
    "BRANCH_RE",
    "MAX_UPSTREAM_CHARS",
    "UPSTREAM_NOT_ALLOWED",
    "UPSTREAM_PATTERN",
    "UPSTREAM_RE",
    "Upstream",
    "allowed",
    "branch_allowed",
    "shown",
]
