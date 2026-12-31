"""``kirocrew doctor``'s owner row where there is no uid to compare (Windows).

Not under the POSIX-only skip of ``test_data_home_owner.py``, so it runs on the
Windows CI too, where ``IS_POSIX`` is already false.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import data_home_owner


def test_doctor_without_uids_fails_an_entry_it_cannot_open(monkeypatch, capsys, tmp_path):
    from kiro_crew import cli_doctor, platform_compat
    from kiro_crew.doctor_checks import install

    home = (tmp_path / "crew").resolve()
    members = home / "members"
    members.mkdir(parents=True)
    (home / "config.json").write_text("{}", encoding="utf-8")
    real_scandir = data_home_owner.os.scandir

    def _denied(path):
        # os.scandir is process-wide: tmp_path teardown rmtree passes it an fd.
        if not isinstance(path, int) and Path(path) == members:
            raise PermissionError(13, "Access is denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(cli_doctor, "config_dir", lambda: home)
    issues: list[str] = []
    install._doctor_data_home_owner(issues)
    assert capsys.readouterr().out == "  owner:       ✅ this account can open its files\n"
    assert issues == []

    monkeypatch.setattr(data_home_owner.os, "scandir", _denied)
    install._doctor_data_home_owner(issues)
    out = capsys.readouterr().out
    assert "❌ this account can't open some Kiro Crew files:" in out
    assert f"               {members}\n" in out
    assert "started as root" not in out and "owns its files" not in out
    assert issues == [f"data home files this account can't open: {members}"]
