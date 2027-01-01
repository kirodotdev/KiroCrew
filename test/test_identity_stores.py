"""The single canonical identity-store table and its projections.

These tests pin two things: the table's structural invariants (every projection
stays a subset of the table; TRUSTED implies FENCED), and GOLDEN freezes of the
pre-refactor outputs so a future edit that changes an order or drops a location
fails here rather than shipping. The six former readers are now thin wrappers
over these projections; their own behaviour is pinned in their own suites.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import identity_stores as ids
from kiro_crew.identity_stores import (
    IDENTITY_STORE_ROOTS,
    Platform,
    Product,
    Trust,
    fenced_home_dirs,
    selected_store,
    sqlite_dbs,
    state_db_candidates,
    store_mappings,
)
from kiro_crew.testing.links import make_dir_link

#: The moment the store recency cases count their stamps from: a whole even second after 1980,
#: so every offset from it is a stamp that a volume keeping two-second stamps stores as set.
_PAST = 946_684_800


class TestTableInvariants:
    def test_every_row_dir_is_in_fenced_home_dirs(self) -> None:
        fenced = fenced_home_dirs()
        for root in IDENTITY_STORE_ROOTS:
            assert root.home_relative_dir in fenced

    def test_trusted_implies_kiro_cli_and_every_row_is_fenced(self) -> None:
        # TRUSTED-implies-FENCED holds by construction: every row is a fenced
        # store dir, and only kiro-cli rows are TRUSTED.
        fenced = set(fenced_home_dirs())
        for root in IDENTITY_STORE_ROOTS:
            assert root.home_relative_dir in fenced
            if root.trust is Trust.TRUSTED:
                assert root.product is Product.KIRO_CLI

    def test_fenced_dirs_are_unique(self) -> None:
        dirs = fenced_home_dirs()
        assert len(dirs) == len(set(dirs))


class TestProjectionsAreSubsetsOfTable:
    def _table_dirs(self) -> set[str]:
        return {root.home_relative_dir for root in IDENTITY_STORE_ROOTS}

    def test_sqlite_dbs_dirs_subset(self) -> None:
        home = Path("/home/u")
        for trust in (Trust.TRUSTED, Trust.OTHER):
            dbs = sqlite_dbs(trust, home)
            # Non-vacuous: each trust class must project real rows. (A prior
            # revision passed Product members here, matched nothing, and this
            # loop asserted over an empty tuple.)
            assert len(dbs) == 4
            for db in dbs:
                rel = db.parent.relative_to(home).as_posix()
                assert rel in self._table_dirs()

    def test_sqlite_dbs_rejects_a_product_member(self) -> None:
        with pytest.raises(TypeError):
            sqlite_dbs(Product.KIRO_CLI)  # type: ignore[arg-type]

    def test_store_mappings_staged_dirs_subset(self) -> None:
        for platform in ("darwin", "win32", "posix"):
            for mapping in store_mappings(platform, Path("/home/u"), {}):
                assert mapping.staged_relative.as_posix() in self._table_dirs()

    def test_state_db_candidates_dirs_subset(self) -> None:
        home = Path("/home/u")
        for platform in ("darwin", "win32", "posix"):
            for db in state_db_candidates(platform, home, {}):
                rel = db.parent.relative_to(home).as_posix()
                assert rel in self._table_dirs()

    def test_selected_store_dir_subset(self) -> None:
        """Live-store selection is table-derived like every other projection.

        This is the projection logout detection fingerprints from -- if it ever
        re-hardcodes a path, a relocated table row would update the fence,
        tuples, staging, and state-db candidates while selection silently kept
        the old path."""
        home = Path("/home/u")
        for platform in ("darwin", "win32", "posix"):
            store = selected_store(platform, home)
            rel = store.parent.relative_to(home).as_posix()
            assert rel in self._table_dirs()


class TestGoldenFencedDirs:
    def test_exactly_eight_dirs_in_frozen_order(self) -> None:
        assert fenced_home_dirs() == (
            ".local/share/kiro-cli",
            ".local/share/amazon-q",
            "Library/Application Support/kiro-cli",
            "Library/Application Support/amazon-q",
            "AppData/Local/kiro-cli",
            "AppData/Local/amazon-q",
            "AppData/Roaming/kiro-cli",
            "AppData/Roaming/amazon-q",
        )


class TestFloorFollowsXdgDataHome:
    def test_relocated_store_is_refused_and_never_trusted(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """kiro-cli keeps its store under ``$XDG_DATA_HOME`` when that is set; the
        floor refuses it there as at the default, and no trusted list names it."""
        from kiro_crew import security
        from kiro_crew.security import paths

        home = tmp_path / "home"
        data = tmp_path / "data"
        home.mkdir()
        data.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.setenv("XDG_DATA_HOME", str(data))
        security._home_targets_cache.clear()
        try:
            for product in ("kiro-cli", "amazon-q"):
                for suffix in ("", "-wal", "-shm", "-journal"):
                    target = str(data / product / f"data.sqlite3{suffix}")
                    assert paths.sensitive_path_refusal(target), target
                    assert paths.sensitive_write_path_refusal(target), target
            masked = paths.sandbox_credential_targets()
            assert os.path.join(os.path.realpath(data), "kiro-cli") in masked
            trusted = sqlite_dbs(Trust.TRUSTED) + sqlite_dbs(Trust.OTHER)
            assert trusted and all(home in db.parents for db in trusted)
        finally:
            security._home_targets_cache.clear()


class TestFloorFollowsWindowsProfileFolders:
    """``%APPDATA%`` and ``%LOCALAPPDATA%`` can sit outside the home (folder redirection, a
    roaming profile). The stores Windows keeps there are refused there as at the default."""

    #: Each re-anchored folder, by the variable that moves it.
    _FOLDERS = {
        "APPDATA": (
            "kiro-cli",
            "amazon-q",
            "gnupg",
            "kirocrew-desktop/Network",
            "kirocrew-desktop-nightly/Network",
            "kirocrew-desktop-lts/Network",
        ),
        "LOCALAPPDATA": ("kiro-cli", "amazon-q"),
    }

    @staticmethod
    def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **folders: str) -> Path:
        from kiro_crew import security

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        # A folder a test does not name sits at its default under this home, never the host's.
        appdata = home / "AppData"
        default = {"APPDATA": str(appdata / "Roaming"), "LOCALAPPDATA": str(appdata / "Local")}
        for name, value in {**default, **folders}.items():
            monkeypatch.setenv(name, value)
        security._home_targets_cache.clear()
        return home

    def _spellings(self, roots: dict[str, str], *leaf: str) -> list[str]:
        return [
            os.path.join(roots[env], *folder.split("/"), *leaf)
            for env, folders in self._FOLDERS.items()
            for folder in folders
        ]

    @staticmethod
    def _resolve_only_under_tmp(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, resolves_to: dict[str, str] | None = None
    ) -> list[str]:
        r"""Resolve only what is under *tmp_path* for real, a root in *resolves_to* to where that
        maps it, and return every root the resolver is asked: the host may map another letter to
        a dead share, and ``\??\UNC\`` is not UNC-shaped to the resolver."""
        from kiro_crew.security import paths

        asked: list[str] = []
        resolve, forms = paths._realpaths_or_none, paths._resolved_forms_bounded
        spelt = (str(tmp_path), os.path.realpath(tmp_path))
        local = tuple(os.path.normcase(os.path.join(path, "")) for path in spelt)
        given = {os.path.normcase(root): to for root, to in (resolves_to or {}).items()}

        def under_tmp(path: str) -> bool:
            return os.path.normcase(os.path.join(path, "")).startswith(local)

        def spy(batch: list[str]) -> list[str | None]:
            asked.extend(batch)
            answers = iter(resolve([path for path in batch if under_tmp(path)]))
            found = [next(answers) if under_tmp(path) else None for path in batch]
            return [given.get(os.path.normcase(path), real) for path, real in zip(batch, found)]

        def lexical_off_tmp(expanded: str, **kwargs: bool) -> set[str]:
            return forms(expanded, **kwargs) if under_tmp(expanded) else set()

        monkeypatch.setattr(paths, "_realpaths_or_none", spy)
        monkeypatch.setattr(paths, "_resolved_forms_bounded", lexical_off_tmp)
        return asked

    @pytest.mark.skipif(sys.platform != "win32", reason="the profile-folder rows are Windows rows")
    def test_redirected_folders_are_refused_masked_and_never_trusted(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from kiro_crew import security
        from kiro_crew.security import paths

        roots = {env: str(tmp_path / "redirected" / env) for env in self._FOLDERS}
        home = self._home(monkeypatch, tmp_path, **roots)
        try:
            for target in self._spellings(roots, "data.sqlite3-wal"):
                assert paths.sensitive_path_refusal(target), target
                assert paths.sensitive_write_path_refusal(target), target
            logs = os.path.join(roots["APPDATA"], "kirocrew-desktop", "logs", "main.log")
            assert not paths.sensitive_path_refusal(logs)
            real = {env: os.path.realpath(root) for env, root in roots.items()}
            assert set(self._spellings(real)) <= set(paths.sandbox_credential_targets())
            trusted = sqlite_dbs(Trust.TRUSTED) + sqlite_dbs(Trust.OTHER)
            assert trusted and all(home in db.parents for db in trusted)
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform != "win32", reason="the profile-folder rows are Windows rows")
    def test_folders_at_their_default_add_no_target(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from kiro_crew import security
        from kiro_crew.acp import client_claude_session as claude_session
        from kiro_crew.security import paths, paths_lists

        home = tmp_path / "home"
        defaults = {"APPDATA": str(home / "AppData" / "Roaming")}
        defaults["LOCALAPPDATA"] = str(home / "AppData" / "Local")
        self._home(monkeypatch, tmp_path, **defaults)
        # Claude's credential rules name the mask's targets alone: nothing is added at the default.
        masked = {
            claude_session._claude_root_pattern(t) for t in paths.sandbox_credential_targets()
        }
        rules = set(claude_session._claude_credential_rule_patterns())
        assert rules == {pattern + tail for pattern in masked for tail in ("", "/**")}

        def built() -> tuple[set[str], set[str]]:
            security._home_targets_cache.clear()
            read = paths._home_dir_targets(list(paths_lists._SENSITIVE_HOME_DIRS))
            return set(read), set(paths.sandbox_credential_targets())

        try:
            with_rows = built()
            rows = paths._OVERRIDE_ANCHORED_LEAVES
            under = {"APPDATA": "AppData/Roaming/", "LOCALAPPDATA": "AppData/Local/"}
            moved = {
                under[env] + folder for env, folders in self._FOLDERS.items() for folder in folders
            }
            kept = tuple(row for row in rows if row[0] not in moved)
            assert len(kept) == len(rows) - len(moved)
            monkeypatch.setattr(paths, "_OVERRIDE_ANCHORED_LEAVES", kept)
            assert built() == with_rows
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    def test_a_folder_off_the_home_drive_is_refused_but_never_resolved_or_masked(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Another drive or a share may be one nobody can reach: its spelling is refused,
        and no store folder on it is resolved or handed to the OS mask."""
        from kiro_crew import security
        from kiro_crew.security import paths

        drive = "R:" if tmp_path.drive.upper() == "Q:" else "Q:"
        roots = {
            "APPDATA": drive + "\\profiles\\u\\AppData\\Roaming",
            "LOCALAPPDATA": "\\\\kc.invalid\\profiles\\u\\AppData\\Local",
        }
        self._home(monkeypatch, tmp_path, **roots)
        asked = self._resolve_only_under_tmp(monkeypatch, tmp_path)
        try:
            for target in self._spellings(roots, "data.sqlite3"):
                assert paths.sensitive_path_refusal(target), target
                assert paths.sensitive_write_path_refusal(target), target
            masked = {target.casefold() for target in paths.sandbox_credential_targets()}
            folders = {folder.casefold() for folder in self._spellings(roots)}
            assert not folders & masked
            assert not folders & {path.casefold() for path in asked}
            assert roots["LOCALAPPDATA"].casefold() not in {path.casefold() for path in asked}
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    def test_a_folder_off_the_home_drive_is_still_asked_about_and_denied_by_its_written_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A store on another drive or a share is never masked, but Claude's file tools still
        ask about it and a Side Chat still denies it, by the path the environment names,
        without a lookup."""
        from kiro_crew import security
        from kiro_crew.acp import client_claude_session as claude_session
        from kiro_crew.dashboard import side_readonly_spec
        from kiro_crew.security import paths

        drive = "R:" if tmp_path.drive.upper() == "Q:" else "Q:"
        roots = {
            "APPDATA": drive + "\\profiles\\u\\AppData\\Roaming",
            "LOCALAPPDATA": "\\\\kc.invalid\\profiles\\u\\AppData\\Local",
        }
        self._home(monkeypatch, tmp_path, **roots)
        asked = self._resolve_only_under_tmp(monkeypatch, tmp_path)
        try:
            ask = set(claude_session._claude_credential_ask_rules())
            side_denies = set(claude_session._claude_side_read_deny_rules())
            denied_paths = set(side_readonly_spec.credential_denied_paths())
            masked = {target.casefold() for target in paths.sandbox_credential_targets()}
            for folder in self._spellings(roots):
                pattern = claude_session._claude_root_pattern(folder)
                rules = {f"Read({pattern})", f"Edit({pattern})", f"Read({pattern}/**)"}
                assert rules <= ask, folder
                assert f"Read({pattern})" in side_denies, folder
                assert folder in denied_paths, folder
                assert folder.casefold() not in masked, folder
            looked_up = {path.casefold() for path in asked}
            assert not {folder.casefold() for folder in self._spellings(roots)} & looked_up
            assert roots["LOCALAPPDATA"].casefold() not in looked_up
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    @pytest.mark.parametrize("place", ["moved", "default"], ids=["moved", "default"])
    def test_a_folder_that_resolves_off_the_home_drive_is_asked_about_where_it_resolves(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, place: str
    ) -> None:
        """A folder, moved or at its default, can be a junction to another drive or a share:
        Claude's file tools still ask about the stores where it resolves and a Side Chat still
        denies them there, though the mask holds none of them, no store is looked up and each
        build looks each root up once."""
        from kiro_crew import security
        from kiro_crew.acp import client_claude_session as claude_session
        from kiro_crew.dashboard import side_readonly_spec
        from kiro_crew.security import paths

        drive = "R:" if tmp_path.drive.upper() == "Q:" else "Q:"
        parent = tmp_path / "redirected" if place == "moved" else tmp_path / "home" / "AppData"
        roots = {"APPDATA": str(parent / "Roaming"), "LOCALAPPDATA": str(parent / "Local")}
        dest = {"APPDATA": drive + r"\moved\Roaming", "LOCALAPPDATA": r"\\kc.invalid\moved\Local"}
        self._home(monkeypatch, tmp_path, **roots)
        for root in roots.values():
            Path(root).mkdir(parents=True)
        asked = self._resolve_only_under_tmp(
            monkeypatch, tmp_path, {roots[env]: to for env, to in dest.items()}
        )
        try:
            ask = set(claude_session._claude_credential_ask_rules())
            side_denies = set(claude_session._claude_side_read_deny_rules())
            denied_paths = set(side_readonly_spec.credential_denied_paths())
            masked = {target.casefold() for target in paths.sandbox_credential_targets()}
            for folder in self._spellings(dest):
                pattern = claude_session._claude_root_pattern(folder)
                rules = {f"Read({pattern})", f"Edit({pattern})", f"Read({pattern}/**)"}
                assert rules <= ask, folder
                assert f"Read({pattern})" in side_denies, folder
                assert folder in denied_paths, folder
                assert folder.casefold() not in masked, folder
            for folder in self._spellings(roots) if place == "moved" else []:
                pattern = claude_session._claude_root_pattern(folder)
                assert {f"Read({pattern})", f"Edit({pattern})", f"Read({pattern}/**)"} <= ask
            stores = self._spellings(roots) + self._spellings(dest)
            assert not {folder.casefold() for folder in stores} & {p.casefold() for p in asked}
            before = len(asked)  # one build asks each root once: the mask and the stores share it
            side_readonly_spec.credential_denied_paths()
            build = [os.path.normcase(path) for path in asked[before:]]
            assert [build.count(os.path.normcase(root)) for root in roots.values()] == [1, 1]
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform != "win32", reason="shares are Windows paths")
    @pytest.mark.parametrize(
        "root",
        [
            r"\\kc.invalid\profiles\u\AppData\Local",
            r"\\?\UNC\kc.invalid\profiles\u\AppData\Local",
            r"\\.\UNC\kc.invalid\profiles\u\AppData\Local",
        ],
        ids=["plain", "verbatim", "device"],
    )
    def test_a_store_on_a_share_is_refused_in_each_spelling_of_the_share(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: str
    ) -> None:
        r"""``\\h\s``, ``\\?\UNC\h\s`` and ``\\.\UNC\h\s`` name one share: a store there is
        refused in each spelling, whichever one ``%LOCALAPPDATA%`` uses, and the share is never
        asked anything."""
        from kiro_crew import security
        from kiro_crew.security import paths

        self._home(monkeypatch, tmp_path, LOCALAPPDATA=root)
        asked = self._resolve_only_under_tmp(monkeypatch, tmp_path)
        store = r"\profiles\u\AppData\Local\kiro-cli\data.sqlite3"
        spellings = [
            r"\\kc.invalid" + store,
            "//kc.invalid" + store.replace("\\", "/"),
            r"\\?\UNC\kc.invalid" + store,
            r"\??\UNC\kc.invalid" + store,
            r"\\.\UNC\kc.invalid" + store,
            "//?/UNC/kc.invalid" + store.replace("\\", "/"),
            r"\\?\UNC\kc.invalid" + store.replace(r"\AppData", r"\AppData\x\.."),
            r"\\.\UNC\kc.invalid\other\.." + store,
            "//?/UNC/kc.invalid" + store.replace("\\", "/").replace("/u/", "/u/./"),
        ]
        try:
            for spelling in spellings:
                assert paths.sensitive_path_refusal(spelling), spelling
                assert paths.sensitive_write_path_refusal(spelling), spelling
            other = r"\\?\UNC\kc.invalid\profiles\u\AppData\Local\Other\notes.txt"
            assert paths.sensitive_path_refusal(other) is None
            assert not [path for path in asked if "kc.invalid" in path.casefold()]
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform != "win32", reason="shares are Windows paths")
    def test_a_folder_named_on_a_share_that_resolves_elsewhere_is_refused_by_its_configured_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        r"""A redirected ``%APPDATA%`` on a share can be a link to another share: each store is
        refused by the path the environment names, in its ``\\?\UNC\`` spelling too, as where
        the folder resolves, and no store is looked up."""
        from kiro_crew import security
        from kiro_crew.security import paths

        share = r"\\kc.invalid\profiles\u\AppData\Roaming"
        dest = r"\\kc-dest.invalid\redirected\Roaming"
        self._home(monkeypatch, tmp_path, APPDATA=share)
        asked = self._resolve_only_under_tmp(monkeypatch, tmp_path, {share: dest})
        roots = (share, dest, "\\\\?\\UNC\\" + share[2:])
        stores = [
            os.path.join(root, *folder.split("/"))
            for root in roots
            for folder in self._FOLDERS["APPDATA"]
        ]
        try:
            for store in stores:
                target = os.path.join(store, "data.sqlite3")
                assert paths.sensitive_path_refusal(target), target
                assert paths.sensitive_write_path_refusal(target), target
            for root in (share, dest):
                logs = os.path.join(root, "kirocrew-desktop", "logs", "main.log")
                assert paths.sensitive_path_refusal(logs) is None, logs
            assert not {store.casefold() for store in stores} & {p.casefold() for p in asked}
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    @pytest.mark.parametrize("spelling", ["drive", "rooted"], ids=["drive_relative", "rooted"])
    def test_a_drive_relative_local_folder_is_judged_fully_qualified(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spelling: str
    ) -> None:
        r"""A ``%LOCALAPPDATA%`` of ``Q:x`` or ``\x`` names the folder this process opens: its
        stores are refused, listed and judged held under that fully qualified spelling, and a
        folder off the home's drive is never looked up."""
        from kiro_crew import security
        from kiro_crew.provider_check_settings import is_fully_qualified, qualify_path
        from kiro_crew.security import paths

        taken = {tmp_path.drive.upper(), Path.cwd().drive.upper()}
        drive = next(letter for letter in ("Q:", "R:", "S:") if letter not in taken)
        value = drive + "kcqa\\Local" if spelling == "drive" else "\\kcqa\\Local"
        home = self._home(monkeypatch, tmp_path, LOCALAPPDATA=value)
        asked = self._resolve_only_under_tmp(monkeypatch, tmp_path)
        qualified = qualify_path(value)
        stores = [os.path.join(qualified, folder) for folder in self._FOLDERS["LOCALAPPDATA"]]
        off = os.path.normcase(Path(qualified).drive) != os.path.normcase(home.drive)
        try:
            for store in stores:
                target = os.path.join(store, "data.sqlite3")
                assert paths.sensitive_path_refusal(target), target
            listed = security.credential_rule_targets()
            assert set(stores) <= set(listed)
            assert all(is_fully_qualified(path) for path in listed if "kcqa" in path.casefold())
            assert bool(paths._held_roots()) is off
            assert off is not any("kcqa" in path.casefold() for path in asked)
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    def test_a_folder_on_the_drive_of_either_home_spelling_is_masked(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A home can resolve onto another drive (a junction): a folder on the drive of
        its logical spelling is masked as one on the drive it resolves to."""
        from kiro_crew import security
        from kiro_crew.security import paths

        base = Path(os.path.realpath(tmp_path))
        elsewhere = ("R:" if base.drive.upper() == "Q:" else "Q:") + "\\Users\\u"
        roots = {env: str(base / "redirected" / env) for env in self._FOLDERS}
        logical = str(self._home(monkeypatch, tmp_path, **roots))
        resolve = paths._realpaths_or_none

        def home_resolves_elsewhere(batch: list[str]) -> list[str | None]:
            answers = iter(resolve([path for path in batch if path != logical]))
            return [elsewhere if path == logical else next(answers) for path in batch]

        monkeypatch.setattr(paths, "_realpaths_or_none", home_resolves_elsewhere)
        try:
            masked = {target.casefold() for target in paths.sandbox_credential_targets()}
            assert {folder.casefold() for folder in self._spellings(roots)} <= masked
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    def test_an_extended_length_folder_on_the_home_drive_is_masked(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        r"""``\\?\C:\x`` is on the drive of a ``C:\`` home: such a folder is masked, and
        refused in that spelling and in its plain ``C:\x`` one."""
        from kiro_crew import security
        from kiro_crew.security import paths

        base = Path(os.path.realpath(tmp_path))
        plain = {env: str(base / "redirected" / env) for env in self._FOLDERS}
        roots = {env: "\\\\?\\" + root for env, root in plain.items()}
        self._home(monkeypatch, tmp_path, **roots)
        try:
            for target in self._spellings(roots, "data.sqlite3") + self._spellings(
                plain, "data.sqlite3"
            ):
                assert paths.sensitive_path_refusal(target), target
                assert paths.sensitive_write_path_refusal(target), target
            masked = {target.casefold() for target in paths.sandbox_credential_targets()}
            assert {folder.casefold() for folder in self._spellings(roots)} <= masked
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    def test_a_device_spelling_that_climbs_off_the_home_drive_is_never_looked_up(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        r"""``\\.\C:\..\GLOBALROOT\x`` names the home's drive letter but leaves the drive, so
        that spelling is never asked about."""
        from kiro_crew import security
        from kiro_crew.security import paths

        drive = Path(os.path.realpath(tmp_path)).drive
        root = "\\\\.\\" + drive + "\\..\\GLOBALROOT\\kc.invalid\\u\\AppData\\Local"
        self._home(monkeypatch, tmp_path, LOCALAPPDATA=root)
        asked: list[str] = []
        resolve = paths._realpaths_or_none

        def spy(batch: list[str]) -> list[str | None]:
            asked.extend(batch)
            return resolve(batch)

        monkeypatch.setattr(paths, "_realpaths_or_none", spy)
        try:
            paths.sandbox_credential_targets()
            assert asked
            assert root.casefold() not in {path.casefold() for path in asked}
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    @pytest.mark.parametrize(
        "link", ["drive", "a%%b", "$KC_QA_SET"], ids=["plain", "percent", "dollar_var"]
    )
    def test_a_store_named_through_another_volume_is_refused_by_the_readers(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, link: str
    ) -> None:
        """A ``subst`` or mapped drive names a folder by a spelling that resolves elsewhere:
        the guarded readers refuse a store under ``%LOCALAPPDATA%`` named through it, as the
        file tools do, even with ``%%`` or a set ``$VAR`` in its name, and read the rest of
        that folder.

        A junction under the test's own folder stands in for that drive, and the drive check
        is told its spelling is on another volume, so nothing outside ``tmp_path`` is mapped.
        """
        from kiro_crew import hooks, security
        from kiro_crew.browser_harness import upload
        from kiro_crew.security import paths, paths_resolver

        other = tmp_path / "other"
        (other / "Local" / "kiro-cli").mkdir(parents=True)
        (other / "Local" / "Other").mkdir()
        (other / "Local" / "kiro-cli" / "data.sqlite3").write_text("token", encoding="utf-8")
        (other / "Local" / "Other" / "notes.txt").write_text("notes", encoding="utf-8")
        monkeypatch.setenv("KC_QA_SET", "unrelated")  # both expansions rewrite "$KC_QA_SET"
        drive = tmp_path / link
        make_dir_link(drive, other)
        root = str(drive / "Local")
        on_drive_of = getattr(paths_resolver, "_on_drive_of", None)

        def elsewhere(path: str, *homes: str) -> bool:
            folded = os.path.normcase(path)
            if folded == os.path.normcase(root) or folded.startswith(os.path.normcase(root) + "\\"):
                return False
            assert on_drive_of is not None  # only a build with the drive check calls this
            return on_drive_of(path, *homes)

        # Through the facade, whose mirror reaches every module holding the name. Tolerant
        # of a build without the drive check; the first check below still fails if this
        # stand-in stops taking effect.
        monkeypatch.setattr(paths, "_on_drive_of", elsewhere, raising=False)
        self._home(monkeypatch, tmp_path, LOCALAPPDATA=root)
        try:
            store = os.path.join(root, "kiro-cli", "data.sqlite3")
            # The stand-in took effect: the root is held in its written spelling alone, so no
            # row names where the store resolves. That place is the gap security.md declares.
            assert paths.sensitive_path_refusal(os.path.realpath(store)) is None
            assert os.path.normcase(os.path.realpath(store)) != os.path.normcase(store)
            with pytest.raises(PermissionError):
                hooks.safe_read_file(store)
            assert hooks.validate_file_path(store) is None
            with pytest.raises(upload._PathRefused) as refused:
                upload.expand([root])
            assert refused.value.code == "path_refused"
            assert "kiro-cli" in refused.value.error
            assert hooks.safe_read_file(os.path.join(root, "Other", "notes.txt")) == "notes"
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="drive letters and shares are Windows paths"
    )
    @pytest.mark.parametrize(
        "handed", [("$KC_QA_SET", "Local", "kiro-cli"), ("lnk",)], ids=["store", "link"]
    )
    @pytest.mark.parametrize("held", [True, False], ids=["held", "home_drive"])
    def test_a_store_in_a_folder_named_after_a_set_variable_is_refused_by_the_readers(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, handed: tuple[str, ...], held: bool
    ) -> None:
        """A root's folder, held or on the home's drive, can be literally named after a set
        variable, which the realpath gate reads by its expansion: the guarded readers refuse a
        store there, handed as it is or through a link to it, and read the rest of that folder."""
        from kiro_crew import hooks, security
        from kiro_crew.security import paths, paths_resolver

        monkeypatch.setenv("KC_QA_SET", "unrelated")  # both expansions rewrite "$KC_QA_SET"
        local = tmp_path / "$KC_QA_SET" / "Local"
        (local / "kiro-cli").mkdir(parents=True)
        (local / "Other").mkdir()
        (local / "kiro-cli" / "data.sqlite3").write_text("token", encoding="utf-8")
        (local / "Other" / "notes.txt").write_text("notes", encoding="utf-8")
        root = str(local)
        on_drive_of = getattr(paths_resolver, "_on_drive_of", None)

        def elsewhere(path: str, *homes: str) -> bool:
            folded = os.path.normcase(path)
            if folded == os.path.normcase(root) or folded.startswith(os.path.normcase(root) + "\\"):
                return False
            assert on_drive_of is not None  # only a build with the drive check calls this
            return on_drive_of(path, *homes)

        if held:  # Tolerant of a build without the drive check, as the test above.
            monkeypatch.setattr(paths, "_on_drive_of", elsewhere, raising=False)
        self._home(monkeypatch, tmp_path, LOCALAPPDATA=root)
        make_dir_link(tmp_path / "lnk", local / "kiro-cli")
        store = str(tmp_path.joinpath(*handed, "data.sqlite3"))
        try:
            # tmp_path and the test home share a drive: only the stand-in holds the root.
            assert bool(paths._held_roots()) is held
            # The realpath gate reads the folder by its expansion, so it misses the store.
            assert paths.sensitive_path_refusal(os.path.realpath(store)) is None
            with pytest.raises(PermissionError):
                hooks.safe_read_file(store)
            with pytest.raises(PermissionError):
                hooks.safe_read_file(store, canonical_gate=True)
            assert hooks.validate_file_path(store) is None
            assert hooks.safe_read_file(os.path.join(root, "Other", "notes.txt")) == "notes"
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.parametrize("form", ["set_variable", "substituted_drive"])
    @pytest.mark.parametrize(
        "reader",
        [
            "is_sensitive_path",
            "write",
            "canonical",
            "resolved",
            "safe_read_file",
            "validate_file_path",
            "kas_prompt",
            "knowledge",
            "contains",
            "screen",
            "context_add",
            "spec_carry",
            "session_prompt",
            "artifact_source",
            "knowledge_source",
        ],
    )
    def test_every_reader_judges_a_profile_folder_store_as_written(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reader: str, form: str
    ) -> None:
        """Kiro Crew's readers open a spelling as written, where the gate reads a set ``$NAME``
        in it by its expansion (``set_variable``) and never resolves a root held in its written
        spelling (``substituted_drive``: another drive letter names the folder, so no row names
        its realpath). On Windows each, the writers' boolean (``write``) too, refuses a
        profile-folder store so named, as handed and, in a set-variable folder, through a
        junction, and reads the rest of that folder, on the event loop too where a reader has
        an on-loop branch; a sweep rooted at that folder or above it is refused (``contains``);
        the agent tool tier, read and edit, judges a set variable by its expansion alone and
        refuses a held root's handed spelling. Off Windows these variables name no store, so
        each reader reads both files and no sweep is refused."""
        from kiro_crew import hooks, security
        from kiro_crew.acp import kas_spec_carry
        from kiro_crew.acp.kas_agents import KasAgentTranslationError, resolve_prompt
        from kiro_crew.artifacts_source_link import _try_read_source_path
        from kiro_crew.context_assembly.agent_spec import _read_agent_prompt_file
        from kiro_crew.dashboard.handlers.knowledge_sources import _probe_local_uri
        from kiro_crew.knowledge.readers import FileReader
        from kiro_crew.security import paths, paths_resolver

        monkeypatch.setenv("KC_QA_SET", "unrelated")  # both expansions rewrite "$KC_QA_SET"
        drive = form == "substituted_drive"
        local = tmp_path / ("other" if drive else "$KC_QA_SET") / "Local"
        (local / "kiro-cli").mkdir(parents=True)
        (local / "Other").mkdir()
        (local / "kiro-cli" / "data.sqlite3").write_text("token", encoding="utf-8")
        (local / "Other" / "notes.md").write_text("notes", encoding="utf-8")
        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        if drive:  # a junction stands in for the drive letter, told it is on another volume
            make_dir_link(tmp_path / "drive", tmp_path / "other")
            local = tmp_path / "drive" / "Local"
            root = os.path.normcase(str(local))
            on_drive_of = getattr(paths_resolver, "_on_drive_of", None)

            def elsewhere(path: str, *homes: str) -> bool:
                folded = os.path.normcase(path)
                if folded == root or folded.startswith(root + "\\"):
                    return False
                assert on_drive_of is not None  # only a build with the drive check calls this
                return on_drive_of(path, *homes)

            monkeypatch.setattr(paths, "_on_drive_of", elsewhere, raising=False)
        self._home(monkeypatch, tmp_path, LOCALAPPDATA=str(local))
        windows = sys.platform == "win32"
        stores = [str(local / "kiro-cli" / "data.sqlite3")]
        if windows and not drive:  # a junction inside the same folder, handed unresolved
            make_dir_link(tmp_path / "$KC_QA_SET" / "lnk", local / "kiro-cli")
            stores.append(str(tmp_path / "$KC_QA_SET" / "lnk" / "data.sqlite3"))
        notes = str(local / "Other" / "notes.md")

        def gate_refuses(path: str) -> bool:
            real = os.path.realpath(path)
            held = False
            if drive and reader in ("canonical", "resolved"):  # a reader that resolved it itself
                held = paths.as_written_refusal(real, pre_resolved=True, handed=path) is not None
            if reader == "is_sensitive_path":
                return paths.is_sensitive_path(path)
            if reader == "write":
                return paths.is_sensitive_write_path(path)
            if reader == "canonical":
                refused = paths.is_sensitive_canonical_path(real) or held
                assert (paths.canonical_path_refusal(real) is not None or held) is refused, path
                return refused
            if reader == "resolved":
                return paths.is_sensitive_resolved_path(real) or held
            if reader == "screen":  # the classifying second reading: a match is lasting
                return hooks.screen_file_path(path) is hooks.PathDecline.REFUSED
            if reader == "context_add":  # a path handed to a KAS session's /context add
                from kiro_crew.dashboard.kas_local_commands import _checked_path

                return _checked_path(path, "")[0] is None
            return hooks.validate_file_path(path) is None

        def read(path: str) -> str | None:
            """What *reader* returns for *path*, or ``None`` when it refuses."""
            if reader == "safe_read_file":
                try:
                    text = hooks.safe_read_file(path)
                except PermissionError:
                    with pytest.raises(PermissionError):
                        hooks.safe_read_file(path, canonical_gate=True)
                    return None
                assert hooks.safe_read_file(path, canonical_gate=True) == text
                return text
            if reader == "kas_prompt":
                spec = {"prompt": "file://" + path}
                try:
                    return resolve_prompt(spec, agent_id="a", agents_dir=agents_dir)
                except KasAgentTranslationError as exc:
                    assert "not an allowed location" in str(exc), exc
                    return None
            if reader == "knowledge":
                try:
                    return FileReader().read(path)[0]
                except PermissionError:
                    return None
            if reader == "spec_carry":
                source = kas_spec_carry._source("file://" + path)
                if source is None:
                    return None
                return Path(source.removeprefix("file://")).read_text(encoding="utf-8")
            if reader == "session_prompt":
                spec_path = agents_dir / "a.json"
                text = _read_agent_prompt_file(
                    agent="a", ref=path, spec_path=spec_path, project=None
                )
                return text or None
            if reader == "artifact_source":
                owner = SimpleNamespace(allowed_source_roots=lambda _root: [tmp_path.resolve()])
                return _try_read_source_path(owner, path, str(tmp_path))
            if reader == "knowledge_source":  # adding a local file as a knowledge source
                if _probe_local_uri(path).sensitive:
                    return None
                return Path(path).read_text(encoding="utf-8")
            return None if gate_refuses(path) else Path(path).read_text(encoding="utf-8")

        def reads_as_expected() -> None:
            for store in stores:
                assert read(store) == (None if windows else "token"), store
            assert read(notes) == "notes"

        async def on_loop() -> None:
            reads_as_expected()

        try:
            if windows and drive:  # the agent tool tier refuses the handed spelling
                assert bool(paths._held_roots())
                assert paths.sensitive_path_refusal(stores[0]) is not None
                # The stand-in took effect: no row names where the store resolves.
                assert paths.sensitive_path_refusal(os.path.realpath(stores[0])) is None
                assert os.path.normcase(os.path.realpath(stores[0])) != os.path.normcase(stores[0])
            elif windows:  # the agent tool tier judges only the expansion, which names no store
                assert paths.sensitive_path_refusal(stores[0]) is None
                assert paths.sensitive_write_path_refusal(stores[0]) is None
                if reader == "is_sensitive_path":
                    assert paths.is_sensitive_path(stores[0])
            if reader == "contains" and drive:  # a sweep rooted at the held root, as handed
                handed = [(tmp_path / "drive", windows), (local, windows), (local / "Other", False)]
                for folder, holds in handed:
                    assert paths.path_contains_sensitive(str(folder)) is holds, folder
                    # Where a held root resolves is never looked up, so it is not judged there.
                    real = os.path.realpath(folder)
                    assert not paths.path_contains_sensitive(real, pre_resolved=True), real
                return
            if reader == "contains":  # a sweep rooted here opens the folder as written
                roots = [(tmp_path / "$KC_QA_SET", windows), (local, windows)]
                for folder, holds in [*roots, (local / "Other", False)]:
                    real = os.path.realpath(folder)
                    assert paths.path_contains_sensitive(str(folder)) is holds, folder
                    assert paths.path_contains_sensitive(real, pre_resolved=True) is holds, real
                return
            if reader == "knowledge_source":  # a folder source is swept under its canonical path
                # Not ``root``: the drive stand-in above reads that name when it is called.
                top = tmp_path / ("drive" if drive else "$KC_QA_SET")
                # The home holds the default roaming stores, which resolve: its sweep refuses them.
                # Refused where the folder resolves elsewhere, as the drive stand-in does.
                folders = [(top, windows and drive), (local, windows and drive)]
                for folder, holds in [
                    *folders,
                    (local / "Other", False),
                    (tmp_path / "home", False),
                ]:
                    assert _probe_local_uri(str(folder)).sensitive is holds, folder
            if reader == "spec_carry" and not drive:
                # It expands a set $NAME as kiro-cli does, so it never names that folder.
                for path in [*stores, notes]:
                    source = kas_spec_carry._source("file://" + path)
                    assert source is not None and "$KC_QA_SET" not in source, source
                return
            reads_as_expected()
            if reader in ("canonical", "kas_prompt"):  # their on-loop branches
                asyncio.run(on_loop())
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform != "win32", reason="the profile-folder rows are Windows rows")
    def test_a_plain_folder_holding_a_held_store_is_a_source_whose_sweep_skips_the_store(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """``%LOCALAPPDATA%`` moved to another drive, no link on the way: the folder above it can
        be a knowledge source, as the home folder can at the default place. The sweep's check of
        each file (``is_sensitive_path`` on its resolved path) still refuses the store in it."""
        from kiro_crew import security
        from kiro_crew.dashboard.handlers.knowledge_sources import _probe_local_uri
        from kiro_crew.knowledge.folder_watcher import FolderWatcher
        from kiro_crew.security import paths, paths_resolver

        base = Path(os.path.realpath(tmp_path)) / "other"
        local = base / "Local"
        store = local / "kiro-cli" / "notes.md"
        store.parent.mkdir(parents=True)
        store.write_text("token", encoding="utf-8")
        (base / "notes.md").write_text("notes", encoding="utf-8")
        root = os.path.normcase(os.path.join(local, ""))
        on_drive_of = paths_resolver._on_drive_of

        def elsewhere(path: str, *homes: str) -> bool:
            held = os.path.normcase(os.path.join(path, "")).startswith(root)
            return not held and on_drive_of(path, *homes)

        monkeypatch.setattr(paths, "_on_drive_of", elsewhere)
        self._home(monkeypatch, tmp_path, LOCALAPPDATA=str(local))
        try:
            assert bool(paths._held_roots())
            for folder in (base, local):
                probe = _probe_local_uri(str(folder))
                assert probe.sensitive is False and probe.is_dir, folder
            for path, refused in [(store, True), (base / "notes.md", False)]:
                assert paths.is_sensitive_path(str(path.resolve())) is refused, path
            # The store itself, and its folder, are refused as a source.
            assert _probe_local_uri(str(store)).sensitive
            assert _probe_local_uri(str(store.parent)).sensitive
            walked = FolderWatcher(None, None)._walk(str(base), [], set())  # type: ignore[arg-type]
            assert [Path(path) for path, _ in walked] == [base / "notes.md"]
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform != "win32", reason="the profile-folder rows are Windows rows")
    def test_a_sweep_skips_a_held_store_it_reaches_through_a_junction(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """The walk goes into a junction below a plain source folder, where a store in the moved
        folder resolves to a path no rule names: the file is judged by its walked path too."""
        from kiro_crew import security
        from kiro_crew.dashboard.handlers.knowledge_sources import _probe_local_uri
        from kiro_crew.knowledge.folder_watcher import FolderWatcher
        from kiro_crew.security import paths, paths_resolver

        base = Path(os.path.realpath(tmp_path)) / "base"
        other = Path(os.path.realpath(tmp_path)) / "other"
        base.mkdir()
        store = other / "Local" / "kiro-cli" / "notes.md"
        store.parent.mkdir(parents=True)
        store.write_text("token", encoding="utf-8")
        (other / "Local" / "plain.md").write_text("notes", encoding="utf-8")
        make_dir_link(base / "drive", other)
        root = os.path.normcase(os.path.join(base, "drive", "Local", ""))
        on_drive_of = paths_resolver._on_drive_of

        def elsewhere(path: str, *homes: str) -> bool:
            held = os.path.normcase(os.path.join(path, "")).startswith(root)
            return not held and on_drive_of(path, *homes)

        monkeypatch.setattr(paths, "_on_drive_of", elsewhere)
        self._home(monkeypatch, tmp_path, LOCALAPPDATA=str(base / "drive" / "Local"))
        try:
            assert bool(paths._held_roots())
            assert not paths.is_sensitive_path(str(store))  # no rule names where it resolves
            assert _probe_local_uri(str(base)).sensitive is False
            walked = FolderWatcher(None, None)._walk(str(base), [], set())  # type: ignore[arg-type]
            assert [Path(path).name for path, _ in walked] == ["plain.md"]
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform != "win32", reason="the profile-folder rows are Windows rows")
    def test_a_link_under_another_row_is_judged_by_its_realpath_alone(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """With ``%LOCALAPPDATA%`` held in its written spelling, a link to an ordinary file inside
        ``~/.ssh``, inside the roaming GnuPG folder (a store whose folder resolves) or directly
        under the scratch root as ``.tmp`` is still served: only the stores under the held root
        judge the handed spelling, so the same link inside one of those is refused."""
        from kiro_crew import hooks, security
        from kiro_crew.acp.kas_agents import resolve_prompt
        from kiro_crew.dashboard.handlers.knowledge_sources import _probe_local_uri
        from kiro_crew.security import paths, paths_resolver

        other = tmp_path / "other"
        (other / "Local").mkdir(parents=True)
        make_dir_link(tmp_path / "drive", other)
        root = os.path.normcase(os.path.join(tmp_path, "drive", "Local", ""))
        on_drive_of = paths_resolver._on_drive_of

        def elsewhere(path: str, *homes: str) -> bool:
            held = os.path.normcase(os.path.join(path, "")).startswith(root)
            return not held and on_drive_of(path, *homes)

        monkeypatch.setattr(paths, "_on_drive_of", elsewhere)
        home = self._home(monkeypatch, tmp_path, LOCALAPPDATA=str(tmp_path / "drive" / "Local"))
        docs = tmp_path / "outside" / "docs"
        docs.mkdir(parents=True)
        (docs / "readme.txt").write_text("readme", encoding="utf-8")
        (home / ".ssh").mkdir()
        make_dir_link(home / ".ssh" / "docs", docs)
        readme = str(home / ".ssh" / "docs" / "readme.txt")
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        monkeypatch.setenv("KIROCREW_SCRATCH_ROOT", str(scratch))
        make_dir_link(scratch / "notes.tmp", docs)
        gnupg = home / "AppData" / "Roaming" / "gnupg"
        gnupg.mkdir(parents=True)
        make_dir_link(gnupg / "docs", docs)
        (other / "Local" / "kiro-cli").mkdir()
        make_dir_link(other / "Local" / "kiro-cli" / "docs", docs)
        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        try:
            # The written spelling is judged a second time on this host.
            assert bool(paths._held_roots())
            assert os.path.normcase(os.path.realpath(readme)) != os.path.normcase(readme)
            assert hooks.validate_file_path(readme) is not None
            assert hooks.safe_read_file(readme) == "readme"
            notes = str(scratch / "notes.tmp")
            assert os.path.normcase(os.path.realpath(notes)) != os.path.normcase(notes)
            assert hooks.validate_file_path(notes) is not None
            # A store whose folder resolves is judged by the realpath alone.
            roaming = str(gnupg / "docs" / "readme.txt")
            assert hooks.validate_file_path(roaming) is not None
            assert hooks.safe_read_file(roaming) == "readme"
            spec = {"prompt": "file://" + roaming}
            assert resolve_prompt(spec, agent_id="a", agents_dir=agents_dir) == "readme"
            real = os.path.realpath(roaming)
            assert paths.as_written_refusal(real, pre_resolved=True, handed=roaming) is None
            assert _probe_local_uri(str(gnupg / "docs")).sensitive is False
            held = str(tmp_path / "drive" / "Local" / "kiro-cli" / "docs" / "readme.txt")
            with pytest.raises(PermissionError):
                hooks.safe_read_file(held)
            real = os.path.realpath(held)
            assert paths.as_written_refusal(real, pre_resolved=True, handed=held) is not None
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform != "win32", reason="the profile-folder rows are Windows rows")
    @pytest.mark.parametrize(
        "form", ["absolute", "drive_relative", "tilde", "dollar", "percent", "link", "share"]
    )
    def test_every_reader_takes_a_profile_folder_root_as_staging_reads_it(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, form: str
    ) -> None:
        """Staging, state-db discovery, the file floor, the mask, the credential lists and a
        spawned app backend read a profile-folder setting as one folder: as written (no ``~``
        or variable expanded), fully qualified. Goose's own ``%APPDATA%`` rows keep ``~``, in
        the gateway and in a spawned backend."""
        from kiro_crew import security
        from kiro_crew.apps.backend_settings_env import backend_settings_env
        from kiro_crew.provider_check_settings import qualify_path
        from kiro_crew.security import paths

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("KC_T_ROOT", "elsewhere")  # expanded, each would name another folder
        if form == "link":
            for tail in ("Roaming", "Local"):
                (tmp_path / "target" / tail).mkdir(parents=True)
            make_dir_link(tmp_path / "link", tmp_path / "target")
        parent = {
            "absolute": str(tmp_path / "abs"),
            "drive_relative": tmp_path.drive + "rel",
            "tilde": "~\\tilde",
            "dollar": "$KC_T_ROOT",
            "percent": "%KC_T_ROOT%",
            "link": str(tmp_path / "link"),
            "share": r"\\kc.invalid\share",
        }[form]
        raw = {"APPDATA": parent + "\\Roaming", "LOCALAPPDATA": parent + "\\Local"}
        home = self._home(monkeypatch, tmp_path, **raw)
        self._resolve_only_under_tmp(monkeypatch, tmp_path)
        expected = {env: os.path.normpath(qualify_path(value)) for env, value in raw.items()}
        env_of = {Path(*r.home_relative_dir.split("/")): r.env_var for r in IDENTITY_STORE_ROOTS}
        try:
            for mapping in store_mappings("win32", home, os.environ):
                source = os.path.normpath(qualify_path(str(mapping.source.parent)))
                assert source == expected[env_of[mapping.staged_relative]], mapping
            local = str(state_db_candidates("win32", home, os.environ)[0].parent.parent)
            assert os.path.normpath(qualify_path(local)) == expected["LOCALAPPDATA"]
            roots = {e: (r, f) for e, r, f in paths._resolve_root_anchors(str(home)).profile_roots}
            assert {env: root for env, (root, _found) in roots.items()} == expected
            listed = set(paths.credential_rule_targets())
            masked, forwarded = paths.sandbox_credential_targets(), backend_settings_env()
            for env, tail in (("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local")):
                configured, found = roots[env]
                if form == "link":
                    assert found and os.path.normcase(found) == os.path.normcase(
                        os.path.realpath(tmp_path / "target" / tail)
                    )
                store = os.path.join(expected[env], "kiro-cli")
                db = os.path.join(store, "data.sqlite3")
                assert paths.profile_folder_refusal(db), db
                assert paths.is_sensitive_path(db), db
                assert paths.is_sensitive_write_path(db), db
                # The realpath gate reads a set ``$NAME`` by its expansion; the readers hold it.
                assert form == "dollar" or paths.sensitive_path_refusal(db), db
                assert form == "dollar" or paths.sensitive_write_path_refusal(db), db
                assert store in listed, store
                assert os.path.normpath(forwarded[env]) == expected[env]
                in_mask = os.path.join(found or configured, "kiro-cli") in masked
                assert in_mask is (form != "share"), env
            spelt = forwarded.get("KIROCREW_ADAPTER_ROOT_APPDATA")
            assert (spelt is None) is (form != "tilde"), spelt
            if form == "tilde":  # never a target, on main or here; goose's row is, as on main
                for value in raw.values():
                    moved = os.path.join(os.path.expanduser(value), "kiro-cli")
                    assert paths.sensitive_path_refusal(os.path.join(moved, "data.sqlite3")) is None
                    assert moved not in listed and moved not in masked, moved
                goose = os.path.join(os.path.expanduser(raw["APPDATA"]), "Block", "goose")
                secrets = os.path.join(goose, "config", "secrets.yaml")
                assert paths.sensitive_path_refusal(secrets)
                # A spawned backend gets goose's root as well, so it refuses that file there too.
                assert os.path.normpath(spelt) == os.path.normpath(
                    os.path.expanduser(raw["APPDATA"])
                )
                for name in ("APPDATA", "LOCALAPPDATA", "KIROCREW_ADAPTER_ROOT_APPDATA"):
                    monkeypatch.setenv(name, forwarded[name])
                security._home_targets_cache.clear()
                assert paths.sensitive_path_refusal(secrets)
                store = os.path.join(expected["LOCALAPPDATA"], "kiro-cli", "data.sqlite3")
                assert paths.sensitive_path_refusal(store), store
        finally:
            security._home_targets_cache.clear()

    @pytest.mark.skipif(sys.platform == "win32", reason="off Windows these variables name no store")
    def test_the_profile_folder_variables_move_nothing_off_windows(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """WSL can inherit both variables as POSIX paths: the floor and the mask ignore them."""
        from kiro_crew import security
        from kiro_crew.security import paths

        roots = {env: str(tmp_path / "redirected" / env) for env in self._FOLDERS}
        self._home(monkeypatch, tmp_path, **roots)
        try:
            for target in self._spellings(roots, "data.sqlite3"):
                assert paths.sensitive_path_refusal(target) is None, target
                assert paths.sensitive_write_path_refusal(target) is None, target
            masked = set(paths.sandbox_credential_targets())
            real = {env: os.path.realpath(root) for env, root in roots.items()}
            assert not masked & {*self._spellings(roots), *self._spellings(real)}
        finally:
            security._home_targets_cache.clear()


class TestGoldenSqliteTuples:
    def test_kiro_cli_tuple_exact_order(self) -> None:
        home = Path("/home/u")
        assert sqlite_dbs(Trust.TRUSTED, home) == (
            home / ".local" / "share" / "kiro-cli" / "data.sqlite3",
            home / "Library" / "Application Support" / "kiro-cli" / "data.sqlite3",
            home / "AppData" / "Local" / "kiro-cli" / "data.sqlite3",
            home / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3",
        )

    def test_amazon_q_tuple_exact_order(self) -> None:
        home = Path("/home/u")
        assert sqlite_dbs(Trust.OTHER, home) == (
            home / ".local" / "share" / "amazon-q" / "data.sqlite3",
            home / "Library" / "Application Support" / "amazon-q" / "data.sqlite3",
            home / "AppData" / "Local" / "amazon-q" / "data.sqlite3",
            home / "AppData" / "Roaming" / "amazon-q" / "data.sqlite3",
        )

    def test_default_home_matches_explicit(self) -> None:
        assert sqlite_dbs(Trust.TRUSTED) == sqlite_dbs(Trust.TRUSTED, Path.home())


class TestGoldenSelectedStore:
    def test_darwin_fixed_anchor(self) -> None:
        home = Path("/home/u")
        assert selected_store("darwin", home) == (
            home / "Library" / "Application Support" / "kiro-cli" / "data.sqlite3"
        )

    def test_posix_fixed_anchor(self) -> None:
        home = Path("/home/u")
        assert selected_store("linux", home) == (
            home / ".local" / "share" / "kiro-cli" / "data.sqlite3"
        )

    def test_win32_neither_exists_prefers_local(self, tmp_path: Path) -> None:
        assert selected_store("win32", tmp_path) == (
            tmp_path / "AppData" / "Local" / "kiro-cli" / "data.sqlite3"
        )

    def test_win32_only_roaming_exists(self, tmp_path: Path) -> None:
        roaming = tmp_path / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3"
        roaming.parent.mkdir(parents=True)
        roaming.write_bytes(b"x")
        assert selected_store("win32", tmp_path) == roaming

    def test_win32_both_exist_newer_roaming_wins(self, tmp_path: Path) -> None:
        import os

        local = tmp_path / "AppData" / "Local" / "kiro-cli" / "data.sqlite3"
        roaming = tmp_path / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3"
        for db in (local, roaming):
            db.parent.mkdir(parents=True)
            db.write_bytes(b"x")
        os.utime(local, (_PAST + 1000, _PAST + 1000))
        os.utime(roaming, (_PAST + 2000, _PAST + 2000))
        assert selected_store("win32", tmp_path) == roaming

    def test_win32_equal_mtime_prefers_local(self, tmp_path: Path) -> None:
        import os

        local = tmp_path / "AppData" / "Local" / "kiro-cli" / "data.sqlite3"
        roaming = tmp_path / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3"
        for db in (local, roaming):
            db.parent.mkdir(parents=True)
            db.write_bytes(b"x")
            os.utime(db, (_PAST + 1500, _PAST + 1500))
        assert selected_store("win32", tmp_path) == local

    def test_win32_wal_sidecar_counts_as_recency(self, tmp_path: Path) -> None:
        import os

        local = tmp_path / "AppData" / "Local" / "kiro-cli" / "data.sqlite3"
        roaming = tmp_path / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3"
        for db in (local, roaming):
            db.parent.mkdir(parents=True)
            db.write_bytes(b"x")
        # Local main file is newest, but Roaming's WAL sidecar is newer still,
        # so Roaming (the actually-written store) must win.
        os.utime(local, (_PAST + 3000, _PAST + 3000))
        os.utime(roaming, (_PAST + 1000, _PAST + 1000))
        wal = roaming.with_name(roaming.name + "-wal")
        wal.write_bytes(b"x")
        os.utime(wal, (_PAST + 4000, _PAST + 4000))
        assert selected_store("win32", tmp_path) == roaming


class TestGoldenStoreMappings:
    def test_linux_source_and_staged(self) -> None:
        home = Path("/home/u")
        mappings = store_mappings("linux", home, {})
        assert [(m.source, m.staged_relative, m.product) for m in mappings] == [
            (
                home / ".local" / "share" / "kiro-cli",
                Path(".local/share/kiro-cli"),
                Product.KIRO_CLI,
            ),
            (
                home / ".local" / "share" / "amazon-q",
                Path(".local/share/amazon-q"),
                Product.AMAZON_Q,
            ),
        ]

    def test_darwin_source_and_staged(self) -> None:
        home = Path("/home/u")
        mappings = store_mappings("darwin", home, {})
        assert [(m.source, m.staged_relative) for m in mappings] == [
            (
                home / "Library" / "Application Support" / "kiro-cli",
                Path("Library/Application Support/kiro-cli"),
            ),
            (
                home / "Library" / "Application Support" / "amazon-q",
                Path("Library/Application Support/amazon-q"),
            ),
        ]

    def test_win32_product_major_order_matches_pre_refactor(self) -> None:
        """PRODUCT-MAJOR: the exact emission order of the pre-refactor
        ``_auth_store_mappings`` win32 loop (all kiro-cli, then all amazon-q).
        Order-sensitive on purpose -- a reorder must fail here, not slide by."""
        home = Path("/home/u")
        mappings = store_mappings("win32", home, {})
        assert [(m.source, m.staged_relative) for m in mappings] == [
            (home / "AppData" / "Local" / "kiro-cli", Path("AppData/Local/kiro-cli")),
            (home / "AppData" / "Roaming" / "kiro-cli", Path("AppData/Roaming/kiro-cli")),
            (home / "AppData" / "Local" / "amazon-q", Path("AppData/Local/amazon-q")),
            (home / "AppData" / "Roaming" / "amazon-q", Path("AppData/Roaming/amazon-q")),
        ]

    def test_win32_env_vars_honoured_on_source_only(self) -> None:
        home = Path("/home/u")
        mappings = store_mappings("win32", home, {"LOCALAPPDATA": "/loc", "APPDATA": "/roam"})
        kiro = {m.source: m.staged_relative for m in mappings if m.source.name == "kiro-cli"}
        assert kiro == {
            Path("/loc/kiro-cli"): Path("AppData/Local/kiro-cli"),
            Path("/roam/kiro-cli"): Path("AppData/Roaming/kiro-cli"),
        }

    def test_linux_xdg_data_home_honoured_on_source_only(self) -> None:
        home = Path("/home/u")
        mappings = store_mappings("linux", home, {"XDG_DATA_HOME": "/xdg"})
        kiro = [m for m in mappings if m.product is Product.KIRO_CLI][0]
        assert kiro.source == Path("/xdg/kiro-cli")
        assert kiro.staged_relative == Path(".local/share/kiro-cli")


class TestGoldenStateDbCandidates:
    def test_darwin(self) -> None:
        home = Path("/home/u")
        assert state_db_candidates("darwin", home, {}) == (
            home / "Library" / "Application Support" / "kiro-cli" / "data.sqlite3",
        )

    def test_linux(self) -> None:
        home = Path("/home/u")
        assert state_db_candidates("linux", home, {}) == (
            home / ".local" / "share" / "kiro-cli" / "data.sqlite3",
        )

    def test_win32_local_before_roaming(self) -> None:
        home = Path("/home/u")
        assert state_db_candidates("win32", home, {}) == (
            home / "AppData" / "Local" / "kiro-cli" / "data.sqlite3",
            home / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3",
        )

    def test_linux_xdg_data_home_honoured(self) -> None:
        home = Path("/home/u")
        assert state_db_candidates("linux", home, {"XDG_DATA_HOME": "/xdg"}) == (
            Path("/xdg/kiro-cli/data.sqlite3"),
        )

    def test_win32_localappdata_honoured_roaming_fixed(self) -> None:
        # Matches the pre-refactor kiro_cli_state_dbs: LOCALAPPDATA moves the
        # Local candidate, APPDATA is NOT followed (Roaming stays anchored).
        home = Path("/home/u")
        assert state_db_candidates(
            "win32",
            home,
            {"LOCALAPPDATA": "/loc", "APPDATA": "/roam"},
        ) == (
            Path("/loc/kiro-cli/data.sqlite3"),
            home / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3",
        )

    def test_win32_localappdata_equal_to_default_dedupes(self) -> None:
        home = Path("/home/u")
        # When LOCALAPPDATA points at the default Local root, no duplicate.
        result = state_db_candidates(
            "win32",
            home,
            {"LOCALAPPDATA": str(home / "AppData" / "Local")},
        )
        assert result == (
            home / "AppData" / "Local" / "kiro-cli" / "data.sqlite3",
            home / "AppData" / "Roaming" / "kiro-cli" / "data.sqlite3",
        )


class TestConstants:
    def test_auth_sqlite_db_filename(self) -> None:
        assert ids.AUTH_SQLITE_DB == "data.sqlite3"

    def test_platform_product_trust_values(self) -> None:
        assert Platform.DARWIN.value == "darwin"
        assert Platform.WIN32.value == "win32"
        assert Platform.POSIX.value == "posix"
        assert Product.KIRO_CLI.value == "kiro-cli"
        assert Product.AMAZON_Q.value == "amazon-q"
        assert {t.value for t in Trust} == {"trusted", "other"}


class TestUsageTuplesAnchorTheRealHome:
    """Replacement pin for the host-isolation ratchet's deleted exclusions.

    ``kiro_usage_api._CLI_SQLITE_DBS`` / ``_OTHER_SQLITE_DBS`` were direct
    import-time ``Path.home()`` bindings, tracked by
    ``test_host_isolation_floor.py``'s ratchet as excluded-with-reason security
    anchors ("must name the REAL home"). As projections they do not match
    that tripwire's AST shape, so THIS test carries the property forward: the
    tuples must anchor the operator's real home at import, because an entry is
    trusted precisely when it equals a home-anchored path inside the
    ``_SENSITIVE_HOME_DIRS`` fence -- a redirected value would manufacture a
    forgeable "trusted" path. Tests that need different paths must stub the
    READER (as ``test_kiro_usage_api.py`` does per test), never move the anchor.
    """

    def test_import_time_tuples_are_real_home_anchored(self) -> None:
        from kiro_crew.dashboard.handlers import kiro_usage_api as api

        real_home = Path.home()
        for db in (*api._CLI_SQLITE_DBS, *api._OTHER_SQLITE_DBS):
            assert real_home in db.parents, (
                f"{db} is not anchored at the real home -- the trusted-store "
                "anchor property regressed (stub the reader, never the anchor)"
            )
            assert db.name == ids.AUTH_SQLITE_DB


def test_profile_folder_helpers_stay_private_to_paths() -> None:
    """Only ``paths`` calls the profile-folder refusal, and the held-root predicate is gone:
    neither name is a facade export a caller could come to rely on."""
    from kiro_crew import security
    from kiro_crew.security import _exports, paths

    for name in ("profile_folder_held_as_written", "profile_folder_refusal"):
        assert name not in _exports.EXPORTED_NAMES
        assert not hasattr(security, name), name
    assert not hasattr(paths, "profile_folder_held_as_written")
    assert callable(paths.profile_folder_refusal)
