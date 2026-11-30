"""The suite temp base is moved out of a managed data home.

Split out of ``test_host_isolation_floor.py`` to keep that file under the line cap.
This is the one behaviour ``member_essential_context``'s managed-source guard needs
from the temp-directory floor, so it sits beside the host-mutation floor tests.
"""

from __future__ import annotations

import pathlib

import pytest


class TestTheTempBaseLeavesAManagedRoot:
    """An agent runs this suite with ``TMPDIR`` set to its session scratch under
    ``~/.kiro/crew``, so pytest's ``tmp_path`` -- the project ``cwd`` a member test hands
    a crew member -- lands inside a managed data home, which ``member_essential_context``
    refuses as a project workspace. The floor moves the base out of every managed root so
    that ``cwd`` is accepted, the way it already is in CI under ``/tmp``.
    """

    def test_a_scratch_tmpdir_under_a_managed_root_is_relocated_and_the_guard_accepts_it(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import tempfile

        import conftest_floor_home
        import conftest_floor_tmp

        from kiro_crew import member_essential_context as mec

        fake_home = (tmp_path / "home").resolve()
        managed = fake_home / ".kiro" / "crew"
        scratch = managed / "scratch" / "sess-0"
        scratch.mkdir(parents=True)
        # A neutral base outside the fake managed roots. Pinning it instead of the real
        # /tmp keeps the assertion platform-independent: a Windows runner has no /tmp,
        # where the production shortcut would leave the base in place and this test would
        # otherwise fail on that lane alone.
        neutral = tmp_path / "neutral-tmp"
        neutral.mkdir()
        monkeypatch.setattr(
            conftest_floor_home, "_REAL_DATA_HOMES", (managed, fake_home / ".kirocrew")
        )
        monkeypatch.setattr(conftest_floor_tmp, "_SHORT_TMP_BASE", str(neutral))
        monkeypatch.setattr(tempfile, "tempdir", str(scratch))
        for name in conftest_floor_tmp._TMP_ENV_VARS:
            monkeypatch.setenv(name, str(scratch))

        conftest_floor_tmp._prefer_short_tmp_base()

        relocated = pathlib.Path(tempfile.gettempdir()).resolve()
        assert relocated == neutral.resolve()
        assert not relocated.is_relative_to(managed)
        assert not relocated.is_relative_to(fake_home / ".kirocrew")

        # The product guard, pointed at the same fake roots, is what refused the member's
        # cwd. It accepts one under the relocated base and still refuses one under the
        # managed root -- so the relocation, not a weakened guard, is what fixes the test.
        monkeypatch.setattr(
            mec, "_managed_root_table", lambda **_: ([managed], [], {managed: managed})
        )
        mec._refuse_managed_source(relocated / "member-cwd")
        with pytest.raises(mec._ManagedEssentialSourceError):
            mec._refuse_managed_source(scratch / "member-cwd")
