"""A ``file://`` policy source decodes its path once and never opens a Windows share.

The netloc screen refuses ``file://host/...``; these tests pin that the path half
cannot reach a share either: a percent-encoded separator decoded a second time, or
a converted path with two leading separators. Windows is simulated by swapping in
``nturl2path.url2pathname`` and clearing ``IS_POSIX``; the open itself is recorded
rather than performed, because a Windows path cannot be opened on this host.
"""

from __future__ import annotations

import json
import nturl2path
import os
import sys
import types
import urllib.error
import urllib.parse
import urllib.request

import pytest

from kiro_crew import platform_compat
from kiro_crew.platform import policy_distribution as distribution
from kiro_crew.platform import policy_distribution_source as src
from kiro_crew.platform.context import PlatformCompositionError


class _Opened(Exception):
    """Raised in place of the real open so the test can read the path it was given."""


def _record_open(monkeypatch):
    """Replace the module's ``os`` with one whose ``open`` records and stops."""
    opened: list = []

    def fake_open(path, flags, *args, **kwargs):
        opened.append(str(path))
        raise _Opened(str(path))

    fake_os = types.SimpleNamespace(
        **{k: getattr(os, k) for k in dir(os) if not k.startswith("__")}
    )
    fake_os.open = fake_open
    monkeypatch.setattr(distribution, "os", fake_os)
    return opened


@pytest.fixture
def windows(monkeypatch):
    # The module's own ``urllib`` binding decodes the Windows way; the stdlib is untouched.
    request = types.SimpleNamespace(url2pathname=nturl2path.url2pathname)
    monkeypatch.setattr(
        distribution,
        "urllib",
        types.SimpleNamespace(parse=urllib.parse, error=urllib.error, request=request),
    )
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    return _record_open(monkeypatch)


@pytest.fixture
def posix(monkeypatch):
    if sys.platform == "win32":
        pytest.skip("a POSIX path reading needs the host's POSIX decoder and path class")
    monkeypatch.setattr(platform_compat, "IS_POSIX", True)
    return _record_open(monkeypatch)


def _fetch(url):
    return src._fetch_file(src.FetchRequest(url=url))


def _opened_path(url, opened):
    with pytest.raises(_Opened):
        _fetch(url)
    return opened[-1]


def _is_unc(path):
    return len(path) >= 2 and path[0] in "\\/" and path[1] in "\\/"


# ── The bad cases: a share reached through the path half of the URL ──


def test_double_encoded_separators_never_open_a_share(windows):
    url = "file:///%255C%255Chost%255Cshare%255Cp.json"
    try:
        _fetch(url)
    except PlatformCompositionError as exc:
        assert "remote host" in str(exc)
    except _Opened:
        pass
    for path in windows:
        assert not _is_unc(path), f"opened a share: {path!r}"
    # Decoded once, the name keeps its literal ``%5C``: a local file, not a host.
    if windows:
        assert windows[-1] == "\\%5C%5Chost%5Cshare%5Cp.json"


def test_single_encoded_separators_are_refused(windows):
    with pytest.raises(PlatformCompositionError, match="remote host"):
        _fetch("file:///%5C%5Chost%5Cshare%5Cp.json")
    assert windows == []


def test_empty_authority_unc_path_is_refused(windows):
    with pytest.raises(PlatformCompositionError, match="remote host"):
        _fetch("file:////host/share/p.json")
    assert windows == []


def test_a_percent_escape_is_decoded_once(windows):
    # ``%2541`` is a literal ``%41`` in the file name, not an ``A``.
    assert _opened_path("file:///C:/p/100%2541.json", windows) == "C:\\p\\100%41.json"


def test_the_share_refusal_names_no_host_share_or_file(windows):
    # The configured URL is redacted from the detail; a path quoted beside it would not be.
    with pytest.raises(PlatformCompositionError, match="remote host") as refused:
        _fetch("file:////fileserver9/policyshare/secret-ceiling.json")
    detail = str(refused.value).replace("file:////fileserver9/policyshare/secret-ceiling.json", "")
    for part in ("fileserver9", "policyshare", "secret-ceiling"):
        assert part not in detail
    assert windows == []


def test_an_unconvertible_path_is_a_configuration_refusal(windows, monkeypatch):
    # The converter raising is the source's fault. Which inputs raise differs by Python
    # version (3.14 converts ``/C:/a:b``), so the converter is made to raise here.
    def unconvertible(path):
        raise OSError(f"Bad URL: {path}")

    monkeypatch.setattr(distribution.urllib.request, "url2pathname", unconvertible)
    with pytest.raises(PlatformCompositionError, match="not a local file path"):
        _fetch("file:///C:/policies/ceiling.json")
    assert windows == []


def test_netloc_host_is_still_refused(windows):
    with pytest.raises(PlatformCompositionError, match="remote host"):
        _fetch("file://fileserver/share/p.json")
    assert windows == []


# ── Legit uses: these keep the verdict they have on main ──


def test_drive_path_resolves(windows):
    assert _opened_path("file:///C:/policies/ceiling.json", windows) == "C:\\policies\\ceiling.json"


@pytest.mark.parametrize("colon", ["%3A", "%3a"])
def test_an_encoded_drive_colon_resolves_to_the_drive(windows, colon):
    url = f"file:///C{colon}/policies/ceiling.json"
    assert _opened_path(url, windows) == "C:\\policies\\ceiling.json"


@pytest.mark.parametrize("prefix", ["%43:", "%63:", "%43%3A", "C%7C", "C%7c", "C|", "%43%7C"])
def test_an_encoded_drive_letter_or_separator_resolves_to_the_drive(windows, prefix):
    # Opened at the drive path, as on main, so the Windows ACL refusal the plain
    # spelling gets is reached instead of a conversion error read as an outage.
    url = f"file:///{prefix}/policies/ceiling.json"
    assert _opened_path(url, windows).lower() == "c:\\policies\\ceiling.json"


def test_mapped_drive_letter_resolves(windows):
    assert _opened_path("file:///Z:/policy.json", windows) == "Z:\\policy.json"


def test_encoded_space_decodes_to_a_space(windows):
    assert (
        _opened_path("file:///C:/My%20Policies/ceiling.json", windows)
        == "C:\\My Policies\\ceiling.json"
    )


def test_literal_percent_in_file_name_decodes_once(windows):
    assert _opened_path("file:///C:/p/100%25.json", windows) == "C:\\p\\100%.json"


def test_posix_localhost_path_resolves(posix):
    assert (
        _opened_path("file://localhost/etc/kirocrew/ceiling.json", posix)
        == "/etc/kirocrew/ceiling.json"
    )


def test_posix_double_slash_path_stays_local(posix):
    # On POSIX a doubled leading slash is an ordinary local path, not a share.
    assert _opened_path("file:////srv/policy.json", posix) == "//srv/policy.json"


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="reads a real POSIX file")
def test_posix_localhost_source_still_loads(monkeypatch, tmp_path):
    monkeypatch.setattr(distribution, "stat_writable_by_current_user", lambda st: False)
    monkeypatch.setattr(distribution, "path_writable_by_current_user", lambda p: False)
    doc = tmp_path / "ceiling.json"
    doc.write_text(json.dumps({"version": 1}), encoding="utf-8")
    fetched = _fetch(f"file://localhost{doc}")
    assert fetched.body == doc.read_bytes()
