"""Shared version parsing and compatibility checks for app management."""

from __future__ import annotations

import re

# Leading numeric release segment: "0.4.0rc3" -> "0.4.0", "1.2.0-rc.1" -> "1.2.0",
# "1.0+build.42" -> "1.0". An optional leading "v" is tolerated ("v1.2.3").
_RELEASE_RE = re.compile(r"^\s*v?(\d+(?:\.\d+)*)")


def parse_version(v: str) -> tuple[int, ...]:
    """Parse a semver- or PEP 440-like string into a comparable 3-element tuple.

    Only the leading numeric release segment is compared: semver pre-release
    (``1.2.0-rc.1``) and build metadata (``+build.42``) are stripped, and PEP 440
    suffixes that attach WITHOUT a separator (``0.4.0rc3``, as stamped into every
    insider wheel) are stripped too -- the old ``split("-")`` approach raised
    ``ValueError`` on those, which silently disabled ``check_min_version`` on
    insider installs. Always pads to 3 elements so
    ``parse_version("1.0") == parse_version("1.0.0")``.
    """
    m = _RELEASE_RE.match(v)
    if not m:
        raise ValueError(f"unparseable version: {v!r}")
    parts = [int(x) for x in m.group(1).split(".")[:3]]
    return tuple(parts + [0] * (3 - len(parts)))


def known_version(v: str) -> str:
    """*v*, or "" when it names no build: an all-zero release such as ``0``."""
    try:
        return "" if parse_version(v) == (0, 0, 0) else v
    except ValueError:
        return v


def versions_compatible(local: str, peer: str) -> bool:
    """Whether two crews can exchange remote-session frames.

    A patch skew is safe within the same major.minor series. Non-version build
    IDs can only be matched by exact equality.
    """
    if not peer:
        return False
    try:
        return parse_version(local)[:2] == parse_version(peer)[:2]
    except ValueError:
        return peer == local


# A release base as the release workflow accepts it: exactly x.y.z, ASCII digits.
_RELEASE_BASE_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_ASCII_DIGITS_RE = re.compile(r"[0-9]+")


def _wheel_spelling(version: str) -> str | None:
    """The CLI wheel's version for a prerelease *version* ``X.Y.Z-<label>.N``.

    ``None`` when the part before the first ``-`` is not exactly ``x.y.z``, or
    when the part after the label's last ``.`` (the whole label when it has none)
    is not all ASCII digits.
    """
    base, _, label = version.partition("-")
    number = label.rpartition(".")[2]
    if not _RELEASE_BASE_RE.fullmatch(base) or not _ASCII_DIGITS_RE.fullmatch(number):
        return None
    return f"{base}rc{number}"


def same_release(local: object, peer: object) -> bool:
    """Whether two reported versions name one release, in either build's spelling.

    A prerelease is stamped twice: the desktop build reports the tag's semver
    spelling (``0.16.0-rc.1``) and the CLI wheel reports the PEP 440 spelling the
    release workflow derives from it (``0.16.0rc1``). This mirrors the ``version``
    job of ``.github/workflows/release.yml`` for a numbered label: the wheel is the
    ``x.y.z`` base, then ``rc``, then the label's trailing number, so
    ``1.2.3-insider.4`` is ``1.2.3rc4``. A label without a trailing number, which
    the workflow would stamp ``rc0``, maps to nothing and matches only an equal
    string, and so does a nightly build's stamp.

    True when both are equal strings, or when exactly one carries a ``-`` and its
    wheel spelling equals the other. Everything else is a different release: a
    missing or non-string version, another prerelease number, base or patch, a
    prerelease against its stable, and two different desktop spellings.
    """
    if not isinstance(local, str) or not isinstance(peer, str) or not local or not peer:
        return False
    if local == peer:
        return True
    if ("-" in local) == ("-" in peer):
        return False
    tagged, wheel = (local, peer) if "-" in local else (peer, local)
    return _wheel_spelling(tagged) == wheel


#: The ``code`` the install route's refusal carries when the app's
#: ``minKiroCrewVersion`` is newer than the Kiro Crew that checked it.
MIN_VERSION_REFUSAL_CODE = "kirocrew_version_too_old"


def check_min_version(min_version: str) -> str | None:
    """Return an error string if the current KiroCrew version is too old.

    Returns ``None`` if the version is sufficient or if parsing fails. A bare
    number (``"minKiroCrewVersion": 2``) is read as its string, the way
    ``AppManifest.from_dict`` reads it, so the install preflight and the install
    itself agree; any other non-string value is no minimum.
    """
    if isinstance(min_version, (int, float)) and not isinstance(min_version, bool):
        min_version = str(min_version)
    if not min_version or not isinstance(min_version, str):
        return None
    try:
        from kiro_crew import __version__ as current

        if parse_version(current) < parse_version(min_version):
            # "this Kiro Crew": on a forwarded install it is the serving gateway,
            # which can be older than the CLI until it restarts.
            return (
                f"App requires Kiro Crew >= {min_version}, "
                f"but this Kiro Crew is version {current}. "
                f"Update Kiro Crew, then restart its gateway."
            )
    except (ValueError, AttributeError, ImportError):
        pass
    return None
