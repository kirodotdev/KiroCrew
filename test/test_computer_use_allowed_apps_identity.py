"""What a Windows ``allowed_apps`` entry matches, from the listed window to the policy.

On Windows an entry that matches a window by name covers it only when the program file
the kernel reports for that window names itself, sits under a protected install root
and cannot be changed by this account. These tests build each ref the way the built-in
driver does (``apps_windows.list_apps`` over a staged window list) and ask the policy
with the driver's own check (``WindowsBackend.verify_anchor``), so the two halves are
tested together on any host. The Windows reads are staged by
``computer_use_identity_helpers``.

The deny side is the mirror: every subject a deny read before is still read, so a deny
matches at least what it matched before.
"""

from __future__ import annotations

import ast
import inspect

import pytest
from computer_use_identity_helpers import (
    DOWNLOADED_EDGE,
    DOWNLOADED_FRAME_HOST,
    FRAME_HOST,
    INSTALLED_EDGE,
    SYSTEM32,
    stage_program_files,
)

from kiro_crew.computer_use import app_identity, apps_windows, policy
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use import windows_ffi_window, windows_program_identity
from kiro_crew.computer_use.app_identity import (
    ANCHOR_HOST_TITLE,
    ANCHOR_IMAGE_PATH,
)
from kiro_crew.computer_use.types import (
    AppRef,
    DeniedApp,
    PolicyConfig,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend

_ALLOW_EDGE = PolicyConfig(allowed_apps=("msedge",))
_NOT_INSTALLED = "is not installed for all users"


@pytest.fixture(autouse=True)
def _no_bot_name(_floor_monkeypatch):
    _floor_monkeypatch.setattr(apps_windows.enable_state, "dashboard_bot_name", lambda: "")


def _window(
    *,
    image: str,
    exe: str = "",
    title: str = "A Window",
    hwnd: int = 0x10,
    pid: int = 42,
    cls: str = "Cls",
) -> ffi.WindowInfo:
    return ffi.WindowInfo(
        hwnd=hwnd,
        root_hwnd=hwnd,
        pid=pid,
        title=title,
        class_name=cls,
        exe_name=exe if exe or not image else image.rsplit("\\", 1)[-1],
        bounds=(0.0, 0.0, 100.0, 100.0),
        image_path=image,
    )


def _listed(monkeypatch, *windows: ffi.WindowInfo) -> tuple[AppRef, ...]:
    monkeypatch.setattr(ffi, "window_list", lambda: list(windows))
    return apps_windows.list_apps()


def _check(app: AppRef, cfg: PolicyConfig = _ALLOW_EDGE) -> "str | None":
    """``check_app`` with one dispatch's verifier over the built-in Windows driver."""
    verifier = app_identity.dispatch_verifier(WindowsBackend().verify_anchor)
    return policy.check_app(app, cfg, verify_anchor=verifier)


class TestAnEntryMatchesAnInstalledProgramFile:
    def test_the_installed_program_still_matches(self, monkeypatch) -> None:
        stage_program_files(monkeypatch)
        (edge,) = _listed(monkeypatch, _window(image=INSTALLED_EDGE, title="New tab"))
        assert (edge.name, edge.bundle_id, edge.anchor) == (
            "msedge",
            "msedge.exe",
            ANCHOR_IMAGE_PATH,
        )
        assert edge.image_path == INSTALLED_EDGE
        assert _check(edge) is None

    def test_a_same_named_program_outside_a_protected_root_does_not_match(
        self, monkeypatch
    ) -> None:
        stage_program_files(monkeypatch)
        (copy,) = _listed(monkeypatch, _window(image=DOWNLOADED_EDGE, title="New tab"))
        # Named exactly like the installed program, so every name-based reader agrees.
        assert (copy.name, copy.bundle_id) == ("msedge", "msedge.exe")
        refusal = _check(copy)
        assert refusal is not None
        assert _NOT_INSTALLED in refusal
        assert DOWNLOADED_EDGE in refusal

    def test_a_reported_path_that_now_resolves_elsewhere_does_not_match(self, monkeypatch) -> None:
        """The kernel kept the path the process was created through; a link now sits on it."""
        moved = "D:\\Moved\\Edge\\msedge.exe"
        stage_program_files(monkeypatch, links={INSTALLED_EDGE: moved})
        (edge,) = _listed(monkeypatch, _window(image=INSTALLED_EDGE))
        refusal = _check(edge)
        assert refusal is not None
        assert "now leads through a link to another location" in refusal
        assert INSTALLED_EDGE in refusal

    def test_a_program_file_this_account_can_change_does_not_match(self, monkeypatch) -> None:
        stage_program_files(monkeypatch, replaceable=[INSTALLED_EDGE])
        (edge,) = _listed(monkeypatch, _window(image=INSTALLED_EDGE))
        refusal = _check(edge)
        assert refusal is not None
        assert "can be changed by this Windows account" in refusal

    def test_an_unreadable_program_file_does_not_satisfy_allowed_apps(self, monkeypatch) -> None:
        """Display and deny are unchanged; only the allow side needs the file."""
        stage_program_files(monkeypatch)
        no_module, with_module = _listed(
            monkeypatch,
            _window(image="", exe="", title="Editor", hwnd=0x10, pid=5),
            _window(image="", exe="editor.exe", title="Notes", hwnd=0x20, pid=6),
        )
        assert no_module.name == "Editor"
        assert with_module.name == "editor"
        for ref, entry in ((no_module, "Editor"), (with_module, "editor")):
            refusal = _check(ref, PolicyConfig(allowed_apps=(entry,)))
            assert refusal is not None
            assert "Windows did not report its program file" in refusal
        denied = policy.check_app(no_module, PolicyConfig(extra_denied_apps=("editor",)))
        assert denied is not None
        assert "added to the blocked list by the operator" in denied

    def test_allowed_apps_match_the_kernel_image_name_not_the_reported_module_name(
        self, monkeypatch
    ) -> None:
        """The module list names the process ``msedge.exe``; the kernel says another file."""
        tool = "C:\\Program Files\\Tool\\tool.exe"
        stage_program_files(monkeypatch)
        (ref,) = _listed(monkeypatch, _window(image=tool, exe="msedge.exe"))
        assert (ref.name, ref.bundle_id) == ("msedge", "msedge.exe")
        refusal = _check(ref)
        assert refusal is not None
        assert "not in the operator's allowed-apps list" in refusal

    def test_resolve_app_names_are_unchanged_for_installed_programs(self, monkeypatch) -> None:
        stage_program_files(monkeypatch)
        monkeypatch.setattr(
            ffi,
            "window_list",
            lambda: [
                _window(image=INSTALLED_EDGE, title="New tab"),
                _window(
                    image=SYSTEM32 + "\\notepad.exe", title="Untitled - Notepad", hwnd=0x20, pid=7
                ),
            ],
        )
        edge = apps_windows.resolve_app("msedge")
        notepad = apps_windows.resolve_app("notepad")
        assert (edge.name, edge.bundle_id, edge.pid) == ("msedge", "msedge.exe", 42)
        assert (notepad.name, notepad.bundle_id, notepad.pid) == ("notepad", "notepad.exe", 7)


class TestWindowHosts:
    def test_the_system_window_host_still_names_windows_by_title(self, monkeypatch) -> None:
        stage_program_files(monkeypatch)
        (settings,) = _listed(
            monkeypatch,
            _window(image=FRAME_HOST, title="Settings", cls="ApplicationFrameWindow"),
        )
        assert settings.name == settings.bundle_id == "Settings"
        assert settings.anchor == ANCHOR_HOST_TITLE

    def test_a_hosted_window_still_matches_an_allowed_entry_by_its_title(self, monkeypatch) -> None:
        """Pinned until a hosted window can be matched by its package identity."""
        stage_program_files(monkeypatch)
        (settings,) = _listed(monkeypatch, _window(image=FRAME_HOST, title="Settings"))
        assert _check(settings, PolicyConfig(allowed_apps=("Settings",))) is None

    def test_a_hosted_window_is_matched_only_while_its_host_folder_cannot_be_changed(
        self, monkeypatch
    ) -> None:
        """The host's program file gets the installed-program check, folders included.

        Listing classifies the host from its file alone, so it writes and walks nothing;
        an allowed-apps match then asks the same verdict any program file gets.
        """
        staged = stage_program_files(monkeypatch, writable_dirs=[SYSTEM32])
        (settings,) = _listed(monkeypatch, _window(image=FRAME_HOST, title="Settings"))
        assert settings.anchor == ANCHOR_HOST_TITLE
        assert staged.judged == []
        refusal = _check(settings, PolicyConfig(allowed_apps=("Settings",)))
        assert refusal is not None
        assert (
            windows_program_identity.REASON_HOST_CHANGEABLE.format(
                path=FRAME_HOST, changeable=SYSTEM32.casefold()
            )
            in refusal
        )
        assert staged.judged == [FRAME_HOST]

    def test_a_hosted_window_refusal_names_the_host_and_never_a_reinstall(
        self, monkeypatch
    ) -> None:
        """The file judged is the system program that shows the window, not the app's own.

        Reinstalling the app cannot change that file, so neither host refusal suggests it,
        and a host that cannot be read again when the entry matches says so.
        """
        stage_program_files(monkeypatch)
        (settings,) = _listed(monkeypatch, _window(image=FRAME_HOST, title="Settings"))
        assert settings.anchor == ANCHOR_HOST_TITLE
        stage_program_files(monkeypatch, unresolvable=[FRAME_HOST])
        refusal = _check(settings, PolicyConfig(allowed_apps=("Settings",)))
        assert refusal is not None
        assert windows_program_identity.REASON_HOST_UNCHECKED in refusal
        for reason in (
            windows_program_identity.REASON_HOST_CHANGEABLE,
            windows_program_identity.REASON_HOST_UNCHECKED,
        ):
            assert "reinstall" not in reason.casefold()
            assert "system program" in reason

    @pytest.mark.parametrize(
        "stage",
        [
            {"image": DOWNLOADED_FRAME_HOST},
            {"image": FRAME_HOST, "replaceable": [FRAME_HOST]},
            {"image": FRAME_HOST, "wow64": True},
            {"image": FRAME_HOST, "wow64": None},
            {"image": FRAME_HOST, "links": {FRAME_HOST: DOWNLOADED_FRAME_HOST}},
            {"image": FRAME_HOST, "unresolvable": [FRAME_HOST]},
            {"image": SYSTEM32 + "\\Sub\\ApplicationFrameHost.exe"},
            {"image": "C:\\Windows\\Sy\ufb06em32\\ApplicationFrameHost.exe"},
        ],
        ids=[
            "user-folder",
            "changeable",
            "wow64",
            "wow64-unknown",
            "link",
            "unresolved",
            "below",
            "ligature-folder",
        ],
    )
    def test_a_same_named_window_host_outside_the_system_folder_gets_no_host_treatment(
        self, monkeypatch, stage: dict
    ) -> None:
        image = stage.pop("image")
        stage_program_files(monkeypatch, **stage)
        (ref,) = _listed(monkeypatch, _window(image=image, title="Settings"))
        assert (ref.name, ref.bundle_id) == ("ApplicationFrameHost", "ApplicationFrameHost.exe")
        assert ref.anchor == ANCHOR_IMAGE_PATH
        refusal = _check(ref, PolicyConfig(allowed_apps=("Settings",)))
        assert refusal is not None
        assert "not in the operator's allowed-apps list" in refusal

    def test_a_host_file_name_that_only_casefolds_to_a_host_is_not_a_host(
        self, monkeypatch
    ) -> None:
        stage_program_files(monkeypatch)
        ligature = SYSTEM32 + "\\ApplicationFrameHo\ufb06.exe"
        assert ligature.casefold() == FRAME_HOST.casefold()
        assert windows_program_identity.is_system_window_host(ligature) is False
        assert windows_program_identity.is_system_window_host(FRAME_HOST) is True

    def test_find_window_for_still_finds_a_hosted_window_by_title(self, monkeypatch) -> None:
        stage_program_files(monkeypatch)
        monkeypatch.setattr(
            ffi,
            "window_list",
            lambda: [_window(image=FRAME_HOST, title="Calculator", cls="ApplicationFrameWindow")],
        )
        found = apps_windows.find_window_for("Calculator")
        assert found is not None
        assert found.anchor == ANCHOR_HOST_TITLE


class TestTheListingReadsEachProgramFileOnce:
    def test_paths_resolve_after_enumeration_returns(self, monkeypatch) -> None:
        """The enumeration callback reads only the kernel's string; no file is touched there."""
        tree = ast.parse(inspect.getsource(windows_ffi_window))
        names = {
            node.attr if isinstance(node, ast.Attribute) else node.id
            for node in ast.walk(tree)
            if isinstance(node, (ast.Attribute, ast.Name))
        }
        for file_read in ("windows_program_identity", "read_image_path", "realpath"):
            assert file_read not in names
        staged = stage_program_files(monkeypatch)
        refs = _listed(
            monkeypatch,
            _window(image=FRAME_HOST, title="Settings", hwnd=0x10, pid=1),
            _window(image=FRAME_HOST, title="Calculator", hwnd=0x20, pid=2),
            _window(image=DOWNLOADED_FRAME_HOST, title="Notes", hwnd=0x30, pid=3),
        )
        assert len(refs) == 3
        assert staged.resolved == [FRAME_HOST, DOWNLOADED_FRAME_HOST]

    def test_a_listing_reads_no_ordinary_program_file(self, monkeypatch) -> None:
        """Only a host-named path is resolved while listing; the allowed-apps check reads the rest.

        So a listing with an empty list, or with no entry matched, opens no program file,
        and a program on a drive that has gone away cannot slow a listing down.
        """
        staged = stage_program_files(monkeypatch)
        refs = _listed(
            monkeypatch,
            _window(image=INSTALLED_EDGE, hwnd=0x10, pid=1),
            _window(image=INSTALLED_EDGE, hwnd=0x20, pid=2),
            _window(image="Z:\\Tools\\editor.exe", hwnd=0x30, pid=3),
        )
        assert [r.image_path for r in refs] == [
            INSTALLED_EDGE,
            INSTALLED_EDGE,
            "Z:\\Tools\\editor.exe",
        ]
        assert staged.resolved == []
        assert staged.drives == []
        assert _check(refs[0]) is None
        assert staged.resolved == [INSTALLED_EDGE]

    def test_a_host_is_checked_once_per_listing(self, monkeypatch) -> None:
        stage_program_files(monkeypatch)
        checked: list[str] = []
        real = windows_program_identity.is_system_window_host
        monkeypatch.setattr(
            windows_program_identity,
            "is_system_window_host",
            lambda p: checked.append(p) or real(p),
        )
        refs = _listed(
            monkeypatch,
            _window(image=FRAME_HOST, title="Settings", hwnd=0x10, pid=1),
            _window(image=FRAME_HOST, title="Calculator", hwnd=0x20, pid=2),
        )
        assert [r.name for r in refs] == ["Settings", "Calculator"]
        assert checked == [FRAME_HOST]


class TestOneCallsAnswersAreKeyedOnTheExactPath:
    def test_paths_that_only_casefold_alike_do_not_share_an_answer(self) -> None:
        asked: list[str] = []

        def verify(app: AppRef) -> "str | None":
            asked.append(app.image_path)
            return None if app.image_path == INSTALLED_EDGE else "refused"

        verifier = app_identity.dispatch_verifier(verify)
        twin = INSTALLED_EDGE.replace("Program Files", "Program \ufb01les")
        assert twin.casefold() == INSTALLED_EDGE.casefold()

        def ref(path: str) -> AppRef:
            return AppRef(name="msedge", pid=1, anchor=ANCHOR_IMAGE_PATH, image_path=path)

        assert verifier(ref(INSTALLED_EDGE)) is None
        assert verifier(ref(twin)) == "refused"
        assert verifier(ref(INSTALLED_EDGE)) is None
        assert asked == [INSTALLED_EDGE, twin]


# ── deny sides ──


def _legacy_ref(info: ffi.WindowInfo) -> AppRef:
    """The ref ``apps_windows`` built before program files were read, frozen here."""
    hosted = info.exe_name.lower() in windows_program_identity.WINDOW_HOST_PROCESSES and bool(
        info.title.strip()
    )
    if hosted:
        name = info.title
    elif info.exe_name:
        name = info.exe_name[:-4] if info.exe_name.lower().endswith(".exe") else info.exe_name
    else:
        name = info.title
    return AppRef(
        name=name,
        pid=info.pid,
        bundle_id=info.title if hosted else info.exe_name,
        window_id=info.root_hwnd,
        window_title=info.title,
    )


def _legacy_denied(app: AppRef, cfg: PolicyConfig) -> bool:
    """Whether the deny sides refused *app* by the subjects they read before, frozen here."""
    bundle = (app.bundle_id or "").strip().lower()
    name = (app.name or "").strip().lower()
    title = (app.window_title or "").strip().lower()
    for rule in policy._DENIED_BUNDLE_PREFIXES:
        if bundle and any(bundle.startswith(p.lower()) for p in rule.bundle_prefixes):
            return True
        if name and any(sub.lower() in name for sub in rule.name_substrings):
            return True
        if title and any(sub.lower() in title for sub in rule.title_substrings):
            return True
        if rule.category == policy.CATEGORY_KIROCREW_SELF and policy._shows_bot_name(
            title, cfg.bot_name
        ):
            return True
    return any(
        policy._matches_operator_pattern(p, bundle, name, title) for p in cfg.extra_denied_apps
    )


def _titles() -> list[str]:
    titles = ["", "Settings", "Untitled - Notepad", "Zed Helper dashboard"]
    for rule in policy._DENIED_BUNDLE_PREFIXES + (_SAMPLE_RULE,):
        titles.extend(rule.bundle_prefixes)
        titles.extend(prefix + ".helper" for prefix in rule.bundle_prefixes)
        titles.extend(rule.name_substrings)
        titles.extend(rule.title_substrings)
    return titles


_SAMPLE_RULE = DeniedApp(
    category="sample",
    reason="a sample rule for this test",
    bundle_prefixes=("org.example.sample",),
    name_substrings=("samplename",),
    title_substrings=("sampletitle",),
)

_PATTERNS = ("", "msedge", "applicationframehost", "settings", "notepad", "zed", ".exe", "dev.")

#: Each layout a window can now be read from: (case, reported path, module name, staging).
_LAYOUTS = (
    ("installed", INSTALLED_EDGE, "msedge.exe", {}),
    ("outside", DOWNLOADED_EDGE, "msedge.exe", {}),
    ("host-outside-system", DOWNLOADED_FRAME_HOST, "ApplicationFrameHost.exe", {}),
    ("host-unresolved", FRAME_HOST, "ApplicationFrameHost.exe", {"unresolvable": [FRAME_HOST]}),
    (
        "host-elsewhere",
        FRAME_HOST,
        "ApplicationFrameHost.exe",
        {"links": {FRAME_HOST: DOWNLOADED_FRAME_HOST}},
    ),
    ("host", FRAME_HOST, "ApplicationFrameHost.exe", {}),
    ("unread", "", "", {}),
    ("unread-with-module", "", "notepad.exe", {}),
    ("module-differs", INSTALLED_EDGE, "helper.exe", {}),
)


class TestDenySidesKeepEverySubject:
    def test_the_built_in_deny_reads_the_reported_program_file_name(self, monkeypatch) -> None:
        """A process whose module list names another file is still denied by its own file."""
        own = "C:\\Users\\u\\AppData\\Local\\Programs\\Kiro Crew\\kirocrew.exe"
        stage_program_files(monkeypatch)
        (ref,) = _listed(monkeypatch, _window(image=own, exe="helper.exe", title="Notes"))
        assert (ref.name, ref.bundle_id, ref.window_title) == ("helper", "helper.exe", "Notes")
        assert policy.denied_rule_for(ref) is not None
        refusal = policy.check_app(ref, PolicyConfig())
        assert refusal is not None
        assert "blocked target" in refusal
        legacy = AppRef(name="helper", pid=ref.pid, bundle_id="helper.exe", window_title="Notes")
        assert policy.denied_rule_for(legacy) is None

    @pytest.mark.parametrize("case, image, module, staging", _LAYOUTS, ids=[c[0] for c in _LAYOUTS])
    def test_deny_matches_at_least_what_it_matched_before(
        self, monkeypatch, case: str, image: str, module: str, staging: dict
    ) -> None:
        # The shipped table, plus a rule whose three lists differ, so a subject read by
        # only one kind of entry is still covered when the shipped rule happens to repeat
        # one list in another.
        monkeypatch.setattr(
            policy, "_DENIED_BUNDLE_PREFIXES", policy._DENIED_BUNDLE_PREFIXES + (_SAMPLE_RULE,)
        )
        stage_program_files(monkeypatch, **staging)
        checked = 0
        for title in _titles():
            info = _window(image=image, exe=module, title=title)
            monkeypatch.setattr(ffi, "window_list", lambda info=info: [info])
            listed = apps_windows.list_apps()
            if not listed:
                # The listing dropped the window: by its title, which is a deny, or because
                # it has no name at all, which the listing never offered.
                assert policy.title_is_denied(title) or not _legacy_ref(info).name
                continue
            (now,) = listed
            before = _legacy_ref(info)
            for bot_name in ("", "Zed Helper"):
                for pattern in _PATTERNS:
                    cfg = PolicyConfig(
                        extra_denied_apps=(pattern,) if pattern else (), bot_name=bot_name
                    )
                    if _legacy_denied(before, cfg):
                        checked += 1
                        refusal = policy.check_app(now, cfg)
                        assert refusal is not None, (case, title, pattern, bot_name)
                if _legacy_denied(before, PolicyConfig(bot_name=bot_name)):
                    assert policy.denied_rule_for(now, bot_name) is not None, (case, title)
        assert checked > 0
