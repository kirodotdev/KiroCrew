"""Tests for kiro_crew.apps.version — parsing and the min-version install gate.

Regression anchor: every insider wheel is stamped with a PEP 440 version like
``0.4.0rc3`` (no separator before ``rc``). The old ``parse_version`` raised
``ValueError`` on that shape, and ``check_min_version`` swallows exceptions, so
the min-version install gate was silently DISABLED on every insider install --
caught by the v0.4.0-insider.3 release-candidate gate
(test_min_version_gate_rejects_before_copying: 201 instead of 400).
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.version import check_min_version, parse_version


class TestParseVersion:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("1.2.3", (1, 2, 3)),
            ("1.0", (1, 0, 0)),  # pads to 3 elements
            ("1", (1, 0, 0)),
            ("v1.2.3", (1, 2, 3)),  # tolerates leading v
            ("1.2.0-rc.1", (1, 2, 0)),  # semver pre-release
            ("1.2.3+build.42", (1, 2, 3)),  # build metadata
            ("0.4.0-insider.3", (0, 4, 0)),  # desktop stamp
            ("0.4.0rc3", (0, 4, 0)),  # PEP 440 wheel stamp -- the regression
            ("0.4.0a1", (0, 4, 0)),
            ("0.4.0.dev5", (0, 4, 0)),  # extra numeric parts beyond 3 are ignored
            ("1.2.3.4", (1, 2, 3)),
        ],
    )
    def test_parses_release_segment(self, raw: str, expected: tuple[int, ...]) -> None:
        assert parse_version(raw) == expected

    @pytest.mark.parametrize("raw", ["", "garbage", "rc3", "-1.2.3"])
    def test_unparseable_raises(self, raw: str) -> None:
        with pytest.raises(ValueError):
            parse_version(raw)


class TestCheckMinVersion:
    def test_gate_rejects_on_insider_rc_stamp(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The exact RC-gate scenario: running version is a PEP 440 rc stamp.
        monkeypatch.setattr("kiro_crew.__version__", "0.4.0rc3")
        err = check_min_version("999.0.0")
        assert err is not None
        assert "999.0.0" in err

    def test_gate_accepts_on_insider_rc_stamp(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("kiro_crew.__version__", "0.4.0rc3")
        assert check_min_version("0.4.0") is None

    def test_gate_rejects_on_bare_stamp(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("kiro_crew.__version__", "0.4.0")
        assert check_min_version("999.0.0") is not None

    def test_empty_min_version_passes(self) -> None:
        assert check_min_version("") is None

    @pytest.mark.parametrize("raw", [["1.0.0"], {"min": "1.0.0"}, True])
    def test_a_non_string_min_version_passes_instead_of_raising(self, raw) -> None:
        assert check_min_version(raw) is None  # type: ignore[arg-type]

    @pytest.mark.parametrize(("raw", "refused"), [(999, True), (1.5, False), (0, False)])
    def test_a_bare_number_is_read_as_its_string(
        self, monkeypatch: pytest.MonkeyPatch, raw, refused
    ) -> None:
        # The install itself reads the manifest value through str(), so the
        # preflight must refuse the same apps instead of raising or passing them.
        monkeypatch.setattr("kiro_crew.__version__", "1.6.0")
        assert (check_min_version(raw) is not None) is refused  # type: ignore[arg-type]


class TestSameRelease:
    """One release, two spellings: the desktop's ``X.Y.Z-<label>.N`` and the CLI
    wheel's ``X.Y.ZrcN``, as the release workflow's ``version`` job stamps them."""

    # Each test imports same_release itself: prove.py runs this file against the
    # base's module too, which has no such name.

    @pytest.mark.parametrize(
        ("local", "peer"),
        [
            ("0.16.0", "0.16.0"),  # equal strings, any shape
            ("0.16.0rc1", "0.16.0rc1"),
            ("0.16.0-rc.1", "0.16.0-rc.1"),
            ("0.13.0.11", "0.13.0.11"),  # an edition build only matches itself
            ("0.16.0-rc.1", "0.16.0rc1"),  # desktop hub, wheel peer
            ("0.16.0rc1", "0.16.0-rc.1"),  # wheel hub, desktop peer
            ("0.4.0-insider.4", "0.4.0rc4"),  # any label maps to rcN
            ("0.4.0rc12", "0.4.0-insider.12"),
            ("0.16.0-rc.0", "0.16.0rc0"),  # 0 is a number like any other
            ("0.16.0-rc.1.2", "0.16.0rc2"),  # the number after the label's LAST dot
        ],
    )
    def test_the_same_release_in_either_spelling(self, local: str, peer: str) -> None:
        from kiro_crew.apps.version import same_release

        assert same_release(local, peer) is True

    @pytest.mark.parametrize(
        ("local", "peer"),
        [
            ("0.16.0-rc.1", "0.16.0rc2"),  # another prerelease number
            ("0.16.0rc2", "0.16.0-rc.1"),
            ("0.16.0-rc.1", "0.16.1rc1"),  # another patch
            ("0.16.0-rc.1", "0.17.0rc1"),  # another base
            ("0.16.0-rc.1", "0.16.0"),  # a prerelease against its stable
            ("0.16.0", "0.16.0rc1"),
            ("0.16.0-rc.1", "0.16.0-insider.1"),  # two desktop spellings must be equal
            # Only a numbered label maps. The workflow would stamp these rc0, a
            # wheel no release has, so each matches nothing but itself.
            ("0.16.0-beta", "0.16.0rc0"),
            ("0.16.0-rc.x", "0.16.0rc0"),
            ("0.16.0-", "0.16.0rc0"),
            ("0.2.0-nightly.20260708t061155", "0.2.0rc0"),  # a nightly desktop stamp
            ("0.16.0-rc.1", "0.16.0a1"),  # not the spelling the workflow stamps
            ("0.16.0-rc.1", "v0.16.0rc1"),
            ("0.16.0-rc.1", "0.16.0rc1 "),
            ("0.16-rc.1", "0.16rc1"),  # the base is not x.y.z
            ("0.16.0.1-rc.1", "0.16.0.1rc1"),
            ("v0.16.0-rc.1", "v0.16.0rc1"),
            ("0.16.0-rc.\u0661", "0.16.0rc\u0661"),  # digits, but not ASCII ones
            ("0.13.0.11", "0.13.0"),  # an edition build against its base
            ("0.16.0-rc.1", ""),
            ("", "0.16.0rc1"),
            ("", ""),  # no version names no release
            ("0.16.0rc1", None),
            (None, "0.16.0rc1"),
            (None, None),
            ("0.16.0rc1", 1),
            (b"0.16.0rc1", "0.16.0rc1"),
        ],
    )
    def test_anything_else_is_another_release(self, local: object, peer: object) -> None:
        from kiro_crew.apps.version import same_release

        assert same_release(local, peer) is False
