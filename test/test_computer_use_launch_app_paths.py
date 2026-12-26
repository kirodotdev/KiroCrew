from __future__ import annotations

import ntpath
import os

import pytest

pytestmark = pytest.mark.xdist_group("computer_use_launch")


class TestWindowsAppPathsReader:
    """``_app_paths_entries`` against a FAKE ``winreg``, so it runs on every platform.

    The reader is one of the module's two registry contacts, and its degradation paths are the
    ones a real host cannot produce on demand: a hive that will not open, a key with no default
    value, a value naming a file that does not exist. Injecting the module — which the
    production code already fetches lazily through ``_winreg()``, for import portability —
    covers all of them and makes the Linux shards measure the branch that decides which
    executable a name means.
    """

    @staticmethod
    def _reg(monkeypatch, hives, *, open_error=None, install_values=None):
        """Install a fake ``winreg``. *hives* maps a hive name to ``{key: value}``."""
        from kiro_crew.computer_use import launch_windows

        class _Key:
            def __init__(self, entries, name=None):
                self.entries, self.name = entries, name

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        class _Reg:
            HKEY_LOCAL_MACHINE = "HKEY_LOCAL_MACHINE"
            HKEY_CURRENT_USER = "HKEY_CURRENT_USER"

            def OpenKey(self, hive, path):  # noqa: N802 - mirrors winreg's own spelling
                if path == launch_windows._INSTALL_ROOT_KEY:
                    if hive != self.HKEY_LOCAL_MACHINE or install_values is None:
                        raise OSError("no such key")
                    return _Key(install_values, path)
                entries = hives.get(hive)
                if entries is None:
                    raise OSError("no such hive")
                if open_error is not None and path.endswith(open_error):
                    raise OSError("key vanished between enumeration and open")
                tail = path[len(launch_windows._APP_PATHS_KEY) :].lstrip("\\")
                return _Key(entries, tail or None)

            def QueryInfoKey(self, key):  # noqa: N802
                return (len(key.entries), 0, 0)

            def EnumKey(self, key, position):  # noqa: N802
                return sorted(key.entries)[position]

            REG_SZ = 1
            REG_EXPAND_SZ = 2

            def QueryValueEx(self, key, name):  # noqa: N802
                if key.name == launch_windows._INSTALL_ROOT_KEY:
                    if name not in key.entries:
                        raise OSError("no such value")
                    return key.entries[name], self.REG_SZ
                value = key.entries[key.name]
                if value is None:
                    raise OSError("no default value")
                return value if isinstance(value, tuple) else (value, self.REG_SZ)

            def ExpandEnvironmentStrings(self, text):  # noqa: N802
                return ntpath.expandvars(text)

            def CloseKey(self, key):  # noqa: N802
                return None

        monkeypatch.setattr(launch_windows, "_winreg", lambda: _Reg())
        return launch_windows

    def test_it_reads_BOTH_hives_and_prefers_HKLM_on_a_collision(self, monkeypatch, tmp_path):
        # HKCU is agent-writable, so a machine-wide install must win the name — an agent
        # should not be able to change even WHICH installed app a name selects.
        machine = tmp_path / "machine"
        user = tmp_path / "user"
        for root in (machine, user):
            root.mkdir()
            (root / "app.exe").write_bytes(b"MZ")
        launch = self._reg(
            monkeypatch,
            {
                "HKEY_LOCAL_MACHINE": {"app.exe": str(machine / "app.exe")},
                "HKEY_CURRENT_USER": {"app.exe": str(user / "app.exe")},
            },
        )
        entries = launch._app_paths_entries()
        assert [e.executable for e in entries] == [str(machine / "app.exe")]
        assert entries[0].source.startswith("HKLM")

    def test_a_QUOTED_value_is_accepted(self, monkeypatch, tmp_path):
        # Both shapes are documented, so quotes are stripped rather than treated as a
        # parse failure — an entry lost here is an app the model cannot launch.
        (tmp_path / "app.exe").write_bytes(b"MZ")
        launch = self._reg(
            monkeypatch, {"HKEY_LOCAL_MACHINE": {"app.exe": f'"{tmp_path / "app.exe"}"'}}
        )
        assert [e.name for e in launch._app_paths_entries()] == ["app"]

    @pytest.mark.parametrize("value", ["", "   ", None])
    def test_an_EMPTY_or_missing_value_is_skipped(self, monkeypatch, value):
        # A key without a usable default value is ordinary on a real host.
        launch = self._reg(monkeypatch, {"HKEY_LOCAL_MACHINE": {"app.exe": value}})
        assert launch._app_paths_entries() == []

    def test_a_value_naming_a_MISSING_file_is_skipped(self, monkeypatch, tmp_path):
        # The listing is honest only if it shows what the OS said AND the file exists;
        # a stale entry would otherwise become a resolution that fails at spawn time.
        launch = self._reg(
            monkeypatch, {"HKEY_LOCAL_MACHINE": {"app.exe": str(tmp_path / "gone.exe")}}
        )
        assert launch._app_paths_entries() == []

    def test_an_UNREADABLE_hive_degrades_to_a_smaller_catalog(self, monkeypatch, tmp_path):
        # Never an exception inside a tool call: one hive missing must still yield the other.
        (tmp_path / "app.exe").write_bytes(b"MZ")
        launch = self._reg(
            monkeypatch, {"HKEY_CURRENT_USER": {"app.exe": str(tmp_path / "app.exe")}}
        )
        assert [e.source for e in launch._app_paths_entries()] == ["HKCU App Paths"]

    def test_a_SUBKEY_that_vanishes_mid_walk_is_skipped(self, monkeypatch, tmp_path):
        # A registry walk is not atomic: an uninstaller can remove a key between the
        # enumeration and the open, and that must cost one entry rather than the catalog.
        (tmp_path / "kept.exe").write_bytes(b"MZ")
        launch = self._reg(
            monkeypatch,
            {
                "HKEY_LOCAL_MACHINE": {
                    "kept.exe": str(tmp_path / "kept.exe"),
                    "vanishing.exe": str(tmp_path / "kept.exe"),
                }
            },
            open_error="vanishing.exe",
        )
        assert [e.name for e in launch._app_paths_entries()] == ["kept"]

    def test_the_stem_drops_only_a_trailing_exe(self, monkeypatch, tmp_path):
        # ``name`` is what a model handed a ``computer_list_apps`` row would type, and both
        # forms are matched by ``resolve_target`` — so a mangled stem is an unlaunchable app.
        for leaf in ("app.exe", "noext"):
            (tmp_path / leaf).write_bytes(b"MZ")
        launch = self._reg(
            monkeypatch,
            {
                "HKEY_LOCAL_MACHINE": {
                    "app.exe": str(tmp_path / "app.exe"),
                    "noext": str(tmp_path / "noext"),
                }
            },
        )
        assert sorted(e.name for e in launch._app_paths_entries()) == ["app", "noext"]

    @staticmethod
    def _windows_tree(monkeypatch, tmp_path):
        from kiro_crew.computer_use import launch_windows

        windows = tmp_path / "Windows"
        (windows / "System32").mkdir(parents=True)
        monkeypatch.setattr(launch_windows, "_system_windows_folder", lambda: str(windows))
        roots = {
            "ProgramFilesDir": tmp_path / "Program Files",
            "ProgramFilesDir (x86)": tmp_path / "Program Files (x86)",
            "CommonFilesDir": tmp_path / "Program Files" / "Common Files",
        }
        for root in roots.values():
            root.mkdir(parents=True, exist_ok=True)
        return windows, {name: str(root) for name, root in roots.items()}

    @pytest.mark.parametrize(
        ("key", "value", "root"),
        [
            (
                "licensemanagershellext.exe",
                r"%SystemRoot%\System32\LicenseManagerShellext.exe",
                "SystemRoot",
            ),
            (
                "mplayer2.exe",
                r"%ProgramFiles(x86)%\Windows Media Player\wmplayer.exe",
                "ProgramFilesDir (x86)",
            ),
            (
                "PowerShell.exe",
                r"%SystemRoot%\system32\WindowsPowerShell\v1.0\PowerShell.exe",
                "SystemRoot",
            ),
            (
                "TabTip.exe",
                r"%CommonProgramFiles%\microsoft shared\ink\TabTip.exe",
                "CommonFilesDir",
            ),
            ("wab.exe", r"%ProgramFiles%\Windows Mail\wab.exe", "ProgramFilesDir"),
            ("wabmig.exe", r"%ProgramFiles%\Windows Mail\wabmig.exe", "ProgramFilesDir"),
            (
                "wmplayer.exe",
                r"%ProgramFiles(x86)%\Windows Media Player\wmplayer.exe",
                "ProgramFilesDir (x86)",
            ),
            ("app.exe", r"%PROGRAMFILES%\App\app.exe", "ProgramFilesDir"),
        ],
    )
    def test_a_stock_REG_EXPAND_SZ_value_resolves_from_the_trusted_roots(
        self, monkeypatch, tmp_path, key, value, root
    ):
        for variable in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "CommonProgramFiles"):
            monkeypatch.setenv(variable, str(tmp_path / "planted"))
        windows, install_values = self._windows_tree(monkeypatch, tmp_path)
        base = str(windows) if root == "SystemRoot" else install_values[root]
        tail = value.split("%", 2)[2].replace("\\", os.sep)
        target = base + tail
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(b"MZ")
        launch = self._reg(
            monkeypatch,
            {"HKEY_LOCAL_MACHINE": {key: (value.replace("\\", os.sep), 2)}},
            install_values=install_values,
        )
        assert [e.executable for e in launch._app_paths_entries()] == [target]

    def test_a_POISONED_environment_does_not_change_the_expansion(self, monkeypatch, tmp_path):
        _windows, install_values = self._windows_tree(monkeypatch, tmp_path)
        real = os.path.join(install_values["ProgramFilesDir"], "App", "app.exe")
        planted = tmp_path / "planted"
        for path in (real, str(planted / "App" / "app.exe")):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as handle:
                handle.write(b"MZ")
        monkeypatch.setenv("ProgramFiles", str(planted))
        launch = self._reg(
            monkeypatch,
            {"HKEY_LOCAL_MACHINE": {"app.exe": (f"%ProgramFiles%{os.sep}App{os.sep}app.exe", 2)}},
            install_values=install_values,
        )
        assert [e.executable for e in launch._app_paths_entries()] == [real]

    @pytest.mark.parametrize(
        ("value", "literal"),
        [
            ("%APPDATA%/app.exe", "%APPDATA%/app.exe"),
            ("%FOO%/app.exe", "%FOO%/app.exe"),
            ("%ProgramFiles%/%FOO%/app.exe", "{ProgramFilesDir}/%FOO%/app.exe"),
        ],
    )
    def test_an_UNKNOWN_variable_is_not_expanded_and_the_entry_is_skipped(
        self, monkeypatch, tmp_path, value, literal
    ):
        _windows, install_values = self._windows_tree(monkeypatch, tmp_path)
        planted = tmp_path / literal.format(**install_values)
        for path in (planted, tmp_path / "app.exe", tmp_path / "kept.exe"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"MZ")
        monkeypatch.setenv("APPDATA", str(tmp_path))
        monkeypatch.setenv("FOO", str(tmp_path))
        monkeypatch.chdir(tmp_path)
        launch = self._reg(
            monkeypatch,
            {
                "HKEY_LOCAL_MACHINE": {
                    "app.exe": (value.replace("/", os.sep), 2),
                    "kept.exe": (str(tmp_path / "kept.exe"), 1),
                }
            },
            install_values=install_values,
        )
        assert [e.name for e in launch._app_paths_entries()] == ["kept"]

    def test_a_QUOTED_REG_EXPAND_SZ_value_resolves(self, monkeypatch, tmp_path):
        _windows, install_values = self._windows_tree(monkeypatch, tmp_path)
        target = os.path.join(install_values["ProgramFilesDir"], "app.exe")
        with open(target, "wb") as handle:
            handle.write(b"MZ")
        launch = self._reg(
            monkeypatch,
            {"HKEY_LOCAL_MACHINE": {"app.exe": (f'"%ProgramFiles%{os.sep}app.exe"', 2)}},
            install_values=install_values,
        )
        assert [e.executable for e in launch._app_paths_entries()] == [target]

    def test_a_REG_EXPAND_SZ_value_with_NO_trusted_source_is_skipped(self, monkeypatch, tmp_path):
        (tmp_path / "app.exe").write_bytes(b"MZ")
        monkeypatch.setenv("ProgramFiles", str(tmp_path))
        launch = self._reg(
            monkeypatch,
            {"HKEY_LOCAL_MACHINE": {"app.exe": (f"%ProgramFiles%{os.sep}app.exe", 2)}},
        )
        monkeypatch.setattr(launch, "_system_windows_folder", lambda: "")
        assert launch._app_paths_entries() == []

    def test_a_MISSING_root_skips_only_the_entries_that_name_it(self, monkeypatch, tmp_path):
        _windows, install_values = self._windows_tree(monkeypatch, tmp_path)
        x86 = os.path.join(install_values["ProgramFilesDir (x86)"], "x86.exe")
        for path in (x86, os.path.join(install_values["ProgramFilesDir"], "app.exe")):
            with open(path, "wb") as handle:
                handle.write(b"MZ")
        monkeypatch.setenv("ProgramFiles", install_values["ProgramFilesDir"])
        del install_values["ProgramFilesDir"]
        launch = self._reg(
            monkeypatch,
            {
                "HKEY_LOCAL_MACHINE": {
                    "app.exe": (f"%ProgramFiles%{os.sep}app.exe", 2),
                    "x86.exe": (f"%ProgramFiles(x86)%{os.sep}x86.exe", 2),
                }
            },
            install_values=install_values,
        )
        assert [e.executable for e in launch._app_paths_entries()] == [x86]

    def test_a_substituted_value_is_NOT_expanded_again(self, monkeypatch, tmp_path):
        _windows, install_values = self._windows_tree(monkeypatch, tmp_path)
        root = tmp_path / "%SystemRoot%"
        root.mkdir()
        (root / "app.exe").write_bytes(b"MZ")
        install_values["ProgramFilesDir"] = str(root)
        launch = self._reg(
            monkeypatch,
            {"HKEY_LOCAL_MACHINE": {"app.exe": (f"%ProgramFiles%{os.sep}app.exe", 2)}},
            install_values=install_values,
        )
        assert [e.executable for e in launch._app_paths_entries()] == [str(root / "app.exe")]

    def test_a_REG_SZ_value_keeps_its_percent_text(self, monkeypatch, tmp_path):
        _windows, install_values = self._windows_tree(monkeypatch, tmp_path)
        target = os.path.join(install_values["ProgramFilesDir"], "app.exe")
        with open(target, "wb") as handle:
            handle.write(b"MZ")
        launch = self._reg(
            monkeypatch,
            {"HKEY_LOCAL_MACHINE": {"app.exe": (f"%ProgramFiles%{os.sep}app.exe", 1)}},
            install_values=install_values,
        )
        assert launch._app_paths_entries() == []
