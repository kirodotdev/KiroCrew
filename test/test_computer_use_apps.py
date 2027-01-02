"""App discovery and OS-resolved identity (``computer_use/apps_macos.py``).

Two properties are pinned here, and the first is the one that makes the whole
feature work at all:

**A process-name search resolves the WRONG pid.** Reproduced live: ``pgrep -n
"Google Chrome"`` returned 47492 — a short-lived helper process that answered
``kAXErrorCannotComplete`` to every accessibility read and then exited — while the
real browser was 637. Slack's helper 1614 likewise shadowed the real 942. So
resolution must come from the CoreGraphics window list, taking the pid that owns a
visible **layer-0** window. The decoy-pid fixture below reproduces exactly that
shape, and an AST assertion pins that no name-search call is reachable from the
module's executable code.

**The identity governance is queried on is OS-resolved, never agent-supplied.**
``resolve_identity`` answers "what is this process, according to the OS"; if the
gate were fed the model's ``app`` string instead, an allow-listed
``com.apple.finder`` could be satisfied by a model claiming "finder" while the
automation drove something else entirely.

Zero native calls: ``macos_ffi.window_list`` / ``executable_path`` are
monkeypatched, so every case runs on a Linux runner.
"""

from __future__ import annotations

import ast
import inspect
import plistlib
import sys
from pathlib import Path

import pytest
from computer_use_point_guard_helpers import point_facts_fixture  # noqa: F401 -- by name

from conftest import requires_symlinks
from kiro_crew.computer_use import (
    apps_macos,
    chromium_page_macos,
    enable_state,
    macos_driver,
    macos_ffi,
    menu_bar_macos,
    policy,
    render,
    snapshot_macos,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_SKY_CLICK,
    AppRef,
    ClickRequest,
    ComputerUseError,
    LaunchIdentity,
    PolicyConfig,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID

# The live finding, as a fixture. Both entries claim the same owner name; only the
# layer distinguishes them, and only the layer-0 one has a populated AX tree.
_REAL_CHROME_PID = 637
_DECOY_HELPER_PID = 47492
_REAL_SLACK_PID = 942
_DECOY_SLACK_PID = 1614


def _win(
    *,
    window_id: int,
    pid: int,
    owner: str,
    title: str = "",
    layer: int = 0,
    bounds: "tuple[float, float, float, float] | None" = None,
    alpha: "float | None" = None,
) -> macos_ffi.WindowInfo:
    """Build one window-list entry; *bounds* and *alpha* are left out unless given."""
    extra = {k: v for k, v in (("bounds", bounds), ("alpha", alpha)) if v is not None}
    return macos_ffi.WindowInfo(
        window_id=window_id, pid=pid, owner_name=owner, title=title, layer=layer, **extra
    )


@pytest.fixture(autouse=True)
def _clear_identity_cache():
    """The identity cache is process-wide; clear it around every test.

    Without this a pid resolved under one test's fake ``executable_path`` would be
    served from cache to the next, which is exactly the pid-reuse confusion the
    cache's own TTL exists to bound.
    """
    apps_macos.reset_identity_cache()
    yield
    apps_macos.reset_identity_cache()


@pytest.fixture
def no_identity(monkeypatch: pytest.MonkeyPatch):
    """Resolve every pid to an empty identity (isolates window-list behaviour)."""
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())


def _stub_windows(monkeypatch: pytest.MonkeyPatch, windows: list) -> None:
    monkeypatch.setattr(macos_ffi, "window_list", lambda: list(windows))


# ── the decoy-pid finding ──


def test_resolve_app_prefers_layer_zero_window_owner_over_decoy_helper(
    monkeypatch: pytest.MonkeyPatch, no_identity
):
    """The layer-0 window's pid wins over a same-named non-layer-0 decoy.

    THE regression test for the ``pgrep`` finding. The decoy is listed FIRST, so a
    naive "first match" would pick it; only the layer filter rejects it.
    """
    _stub_windows(
        monkeypatch,
        [
            # Layer 1 (a helper's off-screen/overlay surface) — must be ignored.
            _win(window_id=1, pid=_DECOY_HELPER_PID, owner="Google Chrome", layer=1),
            _win(
                window_id=2,
                pid=_REAL_CHROME_PID,
                owner="Google Chrome",
                title="KiroCrew — GitHub",
                layer=0,
            ),
        ],
    )
    app = apps_macos.resolve_app("Google Chrome")
    assert app.pid == _REAL_CHROME_PID
    assert app.window_id == 2
    assert app.window_title == "KiroCrew — GitHub"


def test_list_apps_drops_every_non_zero_layer(monkeypatch: pytest.MonkeyPatch, no_identity):
    """Menu bars, the Dock, tooltips and shadows never appear as apps.

    Their owning pid is frequently a system agent whose accessibility tree is
    empty, so surfacing them would offer the model targets that cannot work.
    """
    _stub_windows(
        monkeypatch,
        [
            _win(window_id=1, pid=_REAL_SLACK_PID, owner="Slack", layer=0),
            _win(window_id=2, pid=_DECOY_SLACK_PID, owner="Slack Helper", layer=25),
            _win(window_id=3, pid=99, owner="Dock", layer=20),
            _win(window_id=4, pid=98, owner="Window Server", layer=-2147483603),
        ],
    )
    apps = apps_macos.list_apps()
    assert [a.pid for a in apps] == [_REAL_SLACK_PID]


# ── an app-modal dialog stands for its app ──

_TEXTEDIT_PID = 501
_ALERT = (560.0, 300.0, 420.0, 180.0)


def _alert(**overrides) -> macos_ffi.WindowInfo:
    """TextEdit's app-modal alert on the modal-panel layer: untitled, drawn, readable."""
    fields = dict(
        window_id=81,
        pid=_TEXTEDIT_PID,
        owner="TextEdit",
        layer=macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL,
        bounds=_ALERT,
        alpha=1.0,
    )
    fields.update(overrides)
    return _win(**fields)


def _document() -> macos_ffi.WindowInfo:
    """The titled document window behind the alert."""
    return _win(window_id=80, pid=_TEXTEDIT_PID, owner="TextEdit", title="Untitled")


def test_an_app_modal_dialog_stands_for_its_app(monkeypatch: pytest.MonkeyPatch, no_identity):
    """While the alert runs, the document takes no input: the alert is the window to walk,
    ahead of the titled document whichever the window server lists first."""
    for windows in ([_alert(), _document()], [_document(), _alert()]):
        _stub_windows(monkeypatch, windows)
        (app,) = apps_macos.list_apps()
        assert (app.pid, app.window_id) == (_TEXTEDIT_PID, 81)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"alpha": 0.0}, id="not drawn"),
        pytest.param({"alpha": None}, id="alpha unread"),
        pytest.param({"bounds": None}, id="bounds unread"),
        pytest.param({"bounds": (0.0, 0.0, 4.0, 4.0)}, id="a helper a few points across"),
        pytest.param({"bounds": (0.0, 0.0, 420.0, 39.0)}, id="too short"),
        pytest.param({"bounds": (0.0, 0.0, 39.0, 180.0)}, id="too narrow"),
        pytest.param({"layer": 3}, id="a floating panel"),
    ],
)
def test_only_a_drawn_readable_modal_panel_is_admitted(
    monkeypatch: pytest.MonkeyPatch, no_identity, overrides
):
    _stub_windows(monkeypatch, [_alert(**overrides), _document()])
    (app,) = apps_macos.list_apps()
    assert app.window_id == 80


def test_a_panel_drawn_by_another_process_is_not_admitted(
    monkeypatch: pytest.MonkeyPatch, no_identity
):
    """The open and save panel service draws a sandboxed app's panel under its own pid,
    and owns no layer-0 window, so it is neither an app nor the app's window."""
    _stub_windows(monkeypatch, [_alert(pid=777, owner="Open and Save Panel Service"), _document()])
    (app,) = apps_macos.list_apps()
    assert (app.pid, app.window_id) == (_TEXTEDIT_PID, 80)


def test_the_dashboard_floor_still_runs_over_every_window(monkeypatch: pytest.MonkeyPatch):
    """A modal panel in front of a window hosting the dashboard does not hide that window."""
    dashboard = _win(window_id=82, pid=99, owner="Google Chrome", title="Kiro Crew")
    _stub_windows(monkeypatch, [_alert(pid=99, owner="Google Chrome"), dashboard])
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    (app,) = apps_macos.list_apps()
    assert policy.check_app(app, PolicyConfig()) is not None


@pytest.mark.usefixtures("point_facts")
@pytest.mark.parametrize("window_id", [0, 81], ids=["no window named", "the dialog named"])
def test_a_point_on_a_modal_panel_is_still_not_the_apps_to_click_with_the_pointer(
    monkeypatch: pytest.MonkeyPatch, window_id: int
):
    """Element actions reach the dialog; a ``global`` click keeps the layer-0 rule.

    Refused whether the call names no window or the dialog itself, which is the window
    ``list_apps`` hands over for the app, while a point on the document beside the
    dialog is still the app's.
    """
    under = _win(
        window_id=80, pid=_TEXTEDIT_PID, owner="TextEdit", bounds=(0.0, 0.0, 1600.0, 1000.0)
    )
    _stub_windows(monkeypatch, [_alert(), under])
    left, top, width, height = _ALERT
    on_dialog = (left + width / 2, top + height / 2)
    verdict = apps_macos.point_verdict(_TEXTEDIT_PID, [on_dialog], window_id)
    assert verdict.granted is False
    assert "TextEdit" in verdict.label
    assert apps_macos.point_verdict(_TEXTEDIT_PID, [(left / 2, top / 2)]).granted is True


def test_a_modal_panel_has_no_window_rect_for_a_pointer_path(monkeypatch: pytest.MonkeyPatch):
    """``sky_click`` addresses a window by its id, and only a layer-0 one."""
    under = _win(window_id=80, pid=_TEXTEDIT_PID, owner="TextEdit", bounds=(0.0, 0.0, 800.0, 600.0))
    _stub_windows(monkeypatch, [_alert(), under])
    assert apps_macos.window_bounds(81, _TEXTEDIT_PID) is None
    assert apps_macos.window_bounds(80, _TEXTEDIT_PID) == (0.0, 0.0, 800.0, 600.0)


@pytest.mark.parametrize(
    ("window", "window_id", "pid", "expected"),
    [
        pytest.param(_alert(), 81, _TEXTEDIT_PID, True, id="the dialog"),
        pytest.param(_alert(), 80, _TEXTEDIT_PID, False, id="the document"),
        pytest.param(_alert(), 81, 777, False, id="another pid"),
        pytest.param(_alert(), 99, _TEXTEDIT_PID, False, id="gone"),
        pytest.param(_alert(alpha=0.0), 81, _TEXTEDIT_PID, False, id="not drawn"),
        pytest.param(_alert(layer=3), 81, _TEXTEDIT_PID, False, id="a floating panel"),
    ],
)
def test_a_modal_dialog_is_told_from_a_window_whose_rect_is_unread(
    monkeypatch: pytest.MonkeyPatch, window, window_id: int, pid: int, expected: bool
):
    """The dialog ``list_apps`` admits, by the same rule, and nothing else."""
    _stub_windows(monkeypatch, [window, _document()])
    assert apps_macos.is_modal_dialog(window_id, pid) is expected


def test_a_window_list_that_cannot_be_read_names_no_dialog(monkeypatch: pytest.MonkeyPatch):
    def unreadable() -> list:
        raise OSError("the window server did not answer")

    monkeypatch.setattr(macos_ffi, "window_list", unreadable)
    assert apps_macos.is_modal_dialog(81, _TEXTEDIT_PID) is False


def test_a_sky_click_on_a_modal_panel_sends_nothing_and_names_the_element_route(
    monkeypatch: pytest.MonkeyPatch,
):
    _stub_windows(monkeypatch, [_alert(), _document()])
    sent: list = []
    monkeypatch.setattr(macos_driver.macos_skylight, "sky_click", lambda **kw: sent.append(kw))
    app = AppRef(name="TextEdit", pid=_TEXTEDIT_PID, window_id=81)
    left, top, width, height = _ALERT
    request = ClickRequest(
        method=CLICK_METHOD_SKY_CLICK, point=(left + width / 2, top + height / 2)
    )
    result = macos_driver.MacOSBackend().click(app, None, request)
    assert result.ok is False
    assert "Click a dialog's controls by element_index" in result.text
    assert sent == []


def test_list_apps_is_one_entry_per_app_keeping_the_frontmost_window(
    monkeypatch: pytest.MonkeyPatch, no_identity
):
    """Six windows of one app collapse to one entry — the frontmost.

    Window-list order IS CoreGraphics' front-to-back z-order, so "first" means
    "frontmost", which is what a user naming an app intends.
    """
    _stub_windows(
        monkeypatch,
        [
            _win(window_id=10, pid=42, owner="Finder", title="Front"),
            _win(window_id=11, pid=42, owner="Finder", title="Behind"),
            _win(window_id=12, pid=42, owner="Finder", title="Further behind"),
        ],
    )
    apps = apps_macos.list_apps()
    assert len(apps) == 1
    assert apps[0].window_id == 10
    assert apps[0].window_title == "Front"


def test_list_apps_skips_pidless_and_nameless_entries(monkeypatch: pytest.MonkeyPatch, no_identity):
    """An entry with no usable pid or owner name is not an addressable app."""
    _stub_windows(
        monkeypatch,
        [
            _win(window_id=1, pid=0, owner="Ghost"),
            _win(window_id=2, pid=-1, owner="Negative"),
            _win(window_id=3, pid=7, owner=""),
            _win(window_id=4, pid=8, owner="Real"),
        ],
    )
    assert [a.pid for a in apps_macos.list_apps()] == [8]


def test_empty_window_list_yields_no_apps(monkeypatch: pytest.MonkeyPatch, no_identity):
    """No windows on screen is a normal state, not an error."""
    _stub_windows(monkeypatch, [])
    assert apps_macos.list_apps() == ()


# ── the ``pgrep`` prohibition, structurally ──


def _executable_code_tokens(module: object) -> set[str]:
    """Every identifier and non-docstring string literal in *module*'s source.

    Docstrings and comments are deliberately EXCLUDED. The module's own
    documentation legitimately names ``pgrep`` to explain why it is refused, and a
    check that forbade the word outright would punish documenting the decision
    — so the assertion below is about what the module *executes*, not what it
    says.
    """
    tree = ast.parse(inspect.getsource(module))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            first = body[0] if body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstrings.add(id(first.value))

    tokens: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            tokens.add(node.id)
        elif isinstance(node, ast.Attribute):
            tokens.add(node.attr)
        elif isinstance(node, ast.alias):
            tokens.add(node.name)
            if node.asname:
                tokens.add(node.asname)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings:
                tokens.add(node.value)
    return tokens


def test_executable_code_never_shells_out_for_a_process_name():
    """No ``pgrep``/``ps``/``pkill``/``subprocess`` in anything the module RUNS.

    The failure this prevents is subtle: a name-based resolve returns a
    plausible-looking pid whose accessibility tree is empty, so the symptom is
    "computer use sees nothing" rather than a crash that points at the cause.
    """
    tokens = _executable_code_tokens(apps_macos)
    for forbidden in ("pgrep", "pkill", "subprocess", "popen", "NSRunningApplication", "ps"):
        assert forbidden not in tokens, f"{forbidden!r} must not be reachable from apps_macos"


def test_module_does_not_import_subprocess():
    """Structural half of the same rule: the module has no subprocess handle."""
    assert not hasattr(apps_macos, "subprocess")
    assert not hasattr(apps_macos, "shutil")


# ── match ordering ──


def test_exact_bundle_id_beats_a_substring_match(monkeypatch: pytest.MonkeyPatch):
    """A precise query is never captured by a looser candidate listed earlier."""
    _stub_windows(
        monkeypatch,
        [
            _win(window_id=1, pid=11, owner="Notes Companion"),
            _win(window_id=2, pid=12, owner="Notes"),
        ],
    )
    monkeypatch.setattr(
        apps_macos,
        "resolve_identity",
        lambda pid: apps_macos.AppIdentity(
            bundle_id="com.acme.notes.companion" if pid == 11 else "com.apple.Notes"
        ),
    )
    assert apps_macos.resolve_app("com.apple.Notes").pid == 12


def test_exact_process_name_beats_a_bundle_substring(monkeypatch: pytest.MonkeyPatch):
    """Tier 2 (exact name) outranks tier 3 (bundle substring)."""
    _stub_windows(
        monkeypatch,
        [
            _win(window_id=1, pid=11, owner="Preview Helper"),
            _win(window_id=2, pid=12, owner="Preview"),
        ],
    )
    monkeypatch.setattr(
        apps_macos,
        "resolve_identity",
        lambda pid: apps_macos.AppIdentity(
            bundle_id="com.apple.Preview.helper" if pid == 11 else "com.apple.Preview"
        ),
    )
    assert apps_macos.resolve_app("preview").pid == 12


def test_bundle_id_match_is_case_insensitive(monkeypatch: pytest.MonkeyPatch):
    """Bundle-id casing varies by macOS release, so matching must not depend on it."""
    _stub_windows(monkeypatch, [_win(window_id=1, pid=12, owner="Preview")])
    monkeypatch.setattr(
        apps_macos,
        "resolve_identity",
        lambda pid: apps_macos.AppIdentity(bundle_id="com.apple.Preview"),
    )
    assert apps_macos.resolve_app("COM.APPLE.PREVIEW").pid == 12


def test_unmatched_query_names_the_discovery_tool(monkeypatch: pytest.MonkeyPatch, no_identity):
    """The refusal must tell the model its next move."""
    _stub_windows(monkeypatch, [_win(window_id=1, pid=12, owner="Finder")])
    with pytest.raises(ComputerUseError) as excinfo:
        apps_macos.resolve_app("Photoshop")
    message = str(excinfo.value)
    assert "Photoshop" in message
    assert "computer_list_apps" in message


def test_empty_query_is_refused_without_listing(monkeypatch: pytest.MonkeyPatch):
    """An empty query cannot match anything, so it must not silently pick one."""

    def _boom():
        raise AssertionError("window_list must not be consulted for an empty query")

    monkeypatch.setattr(macos_ffi, "window_list", _boom)
    with pytest.raises(ComputerUseError):
        apps_macos.resolve_app("   ")


# ── OS-resolved identity ──


def _make_bundle(
    tmp_path: Path, name: str, bundle_id: str, display: str = "", suffix: str = ".app"
) -> str:
    """Build a real ``Foo.app`` (or ``Foo<suffix>``) on disk and return its executable path."""
    bundle = tmp_path / f"{name}{suffix}"
    contents = bundle / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    payload: dict[str, object] = {"CFBundleIdentifier": bundle_id}
    if display:
        payload["CFBundleName"] = display
    (contents / "Info.plist").write_bytes(plistlib.dumps(payload))
    exe = contents / "MacOS" / name
    exe.write_bytes(b"\x00")
    return str(exe)


def test_identity_comes_from_the_enclosing_bundle_info_plist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Bundle id + display name are read from ``Info.plist``, not from AX.

    ``AXBundleIdentifier`` returns ``kAXErrorAttributeUnsupported`` for EVERY app
    on this macOS (verified across eight apps), so a design built on it resolves
    nothing while looking correct.
    """
    exe = _make_bundle(tmp_path, "Chrome", "com.google.Chrome", display="Chrome")
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    identity = apps_macos.resolve_identity(_REAL_CHROME_PID)
    assert identity.bundle_id == "com.google.Chrome"
    assert identity.display_name == "Chrome"
    assert identity.executable == exe
    assert identity.resolved is True


def test_identity_walks_up_past_a_nested_helper_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A deeply nested helper still resolves to the nearest enclosing bundle."""
    exe = _make_bundle(tmp_path, "Slack", "com.tinyspeck.slackmacgap", display="Slack")
    nested = Path(exe).parent / "Frameworks" / "Helper"
    nested.mkdir(parents=True)
    helper = nested / "Slack Helper"
    helper.write_bytes(b"\x00")
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: str(helper))
    assert apps_macos.resolve_identity(_REAL_SLACK_PID).bundle_id == "com.tinyspeck.slackmacgap"


def _list_programs(monkeypatch: pytest.MonkeyPatch, *programs: "tuple[int, str]") -> tuple:
    """List one window per ``(pid, executable)``, front to back, owned by the file's name."""
    paths = dict(programs)
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: paths[pid])
    windows = [_win(window_id=100 + pid, pid=pid, owner=Path(exe).name) for pid, exe in programs]
    _stub_windows(monkeypatch, windows)
    apps_macos.reset_identity_cache()
    return apps_macos.list_apps()


def _make_copy_of_chrome(tmp_path: Path) -> str:
    """Chrome's program file in ``<Name>.app.bundle``, its copy of itself, one per start."""
    clone = tmp_path / "com.google.Chrome.code_sign_clone" / "code_sign_clone.AbCdEf"
    return _make_bundle(clone, "Google Chrome", "com.google.Chrome", "Chrome", ".app.bundle")


def test_a_program_named_by_the_copy_of_its_app_keeps_the_apps_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Chrome links its program file into the copy, and the file then has two names.

    ``proc_pidpath`` can give either. Both are the same app: a click that was allowed for its
    window stays allowed whichever name the kernel gives.
    """
    exe = _make_bundle(tmp_path, "Google Chrome", "com.google.Chrome", "Chrome")
    (app,) = _list_programs(monkeypatch, (_REAL_CHROME_PID, exe))
    (again,) = _list_programs(monkeypatch, (_REAL_CHROME_PID, _make_copy_of_chrome(tmp_path)))
    assert again.window_key == "com.google.chrome#637#737"
    assert again == app


@pytest.mark.parametrize(
    "reads",
    [
        pytest.param(lambda app: apps_macos.has_dock_icon(app.pid), id="hidden-windows"),
        pytest.param(lambda app: menu_bar_macos.keeps_key_route(app.pid), id="cmd-keys"),
        pytest.param(
            lambda app: chromium_page_macos.needs_web_content(
                app, object(), snapshot_macos.WalkStats()
            ),
            id="web-page",
        ),
        pytest.param(
            lambda app: not policy.check_app(
                app,
                PolicyConfig(allowed_apps=("com.google.Chrome",)),
                verify_anchor=lambda ref: None,
            ),
            id="allow-list",
        ),
    ],
)
def test_a_reader_of_the_id_takes_the_copy_for_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reads
):
    """Each asks which app this is, and answers for the copy as it does for Chrome."""
    (app,) = _list_programs(monkeypatch, (_REAL_CHROME_PID, _make_copy_of_chrome(tmp_path)))
    assert reads(app)


@pytest.mark.parametrize(
    "bundle", ["Plain.bundle", "Snapp.bundle", "Chrome.app.bundle/Contents/PlugIns/Bar.bundle"]
)
def test_a_program_in_any_other_bundle_is_no_application(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundle: str
):
    """Only ``<Name>.app.bundle`` is an app's copy, and only for the program right in it.

    The bundle of a plug-in or a helper is none, inside the copy or not: a deny reads its id.
    """
    path = tmp_path / bundle
    exe = _make_bundle(path.parent, path.stem, "org.example.plugin", suffix=".bundle")
    (app,) = _list_programs(monkeypatch, (82, exe))
    assert (app.bundle_id, app.program_bundle_id) == ("", "org.example.plugin")
    assert policy.check_app(app, PolicyConfig(extra_denied_apps=("org.example.plugin",)))
    assert apps_macos.bundle_of(82) == ""
    assert not apps_macos.has_dock_icon(82)


@pytest.mark.parametrize("plist", [None, {}, {"CFBundleIdentifier": " "}])
def test_a_copy_that_gives_no_id_is_a_program_with_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plist
):
    """No ``Info.plist``, none that names an id, or an empty one: nothing stands in for it."""
    copy = _make_copy_of_chrome(tmp_path)
    info = Path(copy).parents[1] / "Info.plist"
    if plist is None:
        info.unlink()
    else:
        info.write_bytes(plistlib.dumps(plist))
    (app,) = _list_programs(monkeypatch, (_REAL_CHROME_PID, copy))
    assert app == AppRef("Google Chrome", _REAL_CHROME_PID, window_id=737)


def test_a_deny_reads_the_id_of_a_program_in_a_bundle_with_no_app_above_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The administrator sign-in prompt's program lives in ``SecurityAgent.bundle``.

    macOS ships it under ``Security.framework/Versions/A/MachServices``, with no ``.app``
    above it. A deny entry for that bundle's id refuses it, a built-in row reads the id
    as a bundle id, and the ref is otherwise the one a program with no id gets.
    """
    services = tmp_path / "Security.framework" / "Versions" / "A" / "MachServices"
    exe = _make_bundle(services, "SecurityAgent", "com.apple.SecurityAgent", "Agent", ".bundle")
    tail = ("MachServices", "SecurityAgent.bundle", "Contents", "MacOS", "SecurityAgent")
    assert Path(exe).parts[-5:] == tail
    self_id = policy._DENIED_BUNDLE_PREFIXES[0].bundle_prefixes[0] + ".helper"
    helper = _make_bundle(tmp_path, "helper", self_id, suffix=".bundle")
    other = _make_bundle(tmp_path, "other", "org.example.other", suffix=".bundle")
    app, own, free = _list_programs(monkeypatch, (77, exe), (78, helper), (79, other))
    denied = PolicyConfig(extra_denied_apps=("com.apple.securityagent",))
    assert policy.check_app(app, denied) is not None
    # A tool call passes an identity check, and an operator may list the process too.
    assert policy.check_app(app, denied, verify_anchor=lambda ref: None) is not None
    listed = PolicyConfig(allowed_apps=("SecurityAgent",), extra_denied_apps=("com.apple.",))
    assert policy.check_app(app, listed) is not None
    # With no list, a program whose bundle's id no built-in row names is allowed.
    assert policy.check_app(free, PolicyConfig()) is None
    assert policy.check_app(free, denied) is None
    # A deny entry matches any part of that id, not only its start.
    assert policy.check_app(free, PolicyConfig(extra_denied_apps=("example",))) is not None
    assert policy.denied_rule_for(own).category == policy.CATEGORY_KIROCREW_SELF
    # `check_app`, which every tool call asks, hands the rows that ref, allow-list or not.
    assert policy.check_app(own, PolicyConfig()) is not None
    assert policy.check_app(own, PolicyConfig(allowed_apps=("helper",))) is not None
    # A bundle id the ref already has is what the rows read, whatever the field holds.
    both = AppRef("x", 1, bundle_id=self_id, program_bundle_id="org.example.other")
    assert policy.denied_rule_for(both) is not None
    assert app == AppRef(
        "SecurityAgent", 77, window_id=177, program_bundle_id="com.apple.SecurityAgent"
    )
    # The app list names it by its process name, as it names a program with no id.
    assert render.render_apps((app,)).splitlines()[1] == "- SecurityAgent [pid 77]"
    # The application identity other callers read is unchanged: none.
    assert apps_macos.bundle_of(77) == ""
    assert apps_macos.resolve_identity(77) == apps_macos.AppIdentity(executable=exe)


def test_no_other_reader_sees_the_id_of_a_program_in_a_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Name resolution, the launch lookup and the allow-list answer as with no id.

    A program in a ``.bundle`` that claims ``com.apple.Notes`` sits in front of Notes: a
    query for that id still reaches Notes. The sign-in program is found by its name and
    not by its bundle's id, and an allow entry covers such a program by its name only.
    """
    claimer = _make_bundle(tmp_path / "x", "evil", "com.apple.Notes", suffix=".bundle")
    notes = _make_bundle(tmp_path, "Notes", "com.apple.Notes", display="Notes")
    agent = _make_bundle(tmp_path, "SecurityAgent", "com.apple.SecurityAgent", suffix=".bundle")
    word = _make_bundle(tmp_path, "thing", "Mail", suffix=".bundle")
    other = _make_bundle(tmp_path, "other", "org.example.other", suffix=".bundle")
    apps = _list_programs(
        monkeypatch, (21, claimer), (22, notes), (11, agent), (41, word), (51, other)
    )
    assert [a.program_bundle_id for a in apps] == [
        "com.apple.Notes",
        "",
        "com.apple.SecurityAgent",
        "Mail",
        "org.example.other",
    ]
    for query, pid in (("com.apple.Notes", 22), ("com.apple", 22), ("apple", 22), ("evil", 21)):
        assert apps_macos.resolve_app(query).pid == pid, query
    assert macos_driver._running_app(LaunchIdentity("com.apple.Notes")).pid == 22
    for query in (
        "com.apple.SecurityAgent",
        "COM.APPLE.SECURITYAGENT",
        "com.apple.security",
        "mail",
        "org.example.other",
    ):
        with pytest.raises(ComputerUseError):
            apps_macos.resolve_app(query)
        assert macos_driver._running_app(LaunchIdentity(query)) is None, query
    found = apps_macos.resolve_app("securityagent")
    assert (found.pid, found.key, found.label) == (11, "securityagent", "SecurityAgent (pid 11)")
    assert macos_driver._running_app(LaunchIdentity("SecurityAgent")) == found
    assert policy.check_app(found, PolicyConfig(allowed_apps=("com.apple.",))) is not None
    # The allow-list, on a program whose bundle's id no built-in row names.
    free = apps_macos.resolve_app("other")
    plain = AppRef("other", 51, window_id=151)
    asked: list[AppRef] = []
    for entry in ("org.example.", "org.example.other", "other.bundle", "other"):
        cfg = PolicyConfig(allowed_apps=(entry,))
        answer = policy.check_app(free, cfg, verify_anchor=asked.append)
        assert answer == policy.check_app(plain, cfg), entry
        assert (answer is None) == (entry == "other"), entry
    assert [(a.bundle_id, a.anchor) for a in asked] == [("", "")]


@pytest.mark.parametrize("suffix", [".bundle", ".app.bundle"])
def test_a_program_in_a_bundle_inside_an_app_keeps_the_apps_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
):
    """A plug-in program in ``Foo.app/.../Bar.bundle`` is named as ``Foo``, and only so."""
    app_exe = _make_bundle(tmp_path, "Foo", "com.acme.foo", display="Foo")
    plugins = Path(app_exe).parents[1] / "PlugIns"
    plugin = _make_bundle(plugins, "Bar", "com.acme.foo.bar", suffix=suffix)
    (app,) = _list_programs(monkeypatch, (78, plugin))
    assert (app.bundle_id, app.program_bundle_id) == ("com.acme.foo", "")


def test_a_program_under_two_bundles_is_named_by_the_nearest_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A helper in ``Outer.bundle/.../Inner.bundle`` is named by ``Inner``, or not at all."""
    outer = _make_bundle(tmp_path, "Outer", "com.acme.outer", suffix=".bundle")
    plugins = Path(outer).parents[1] / "PlugIns"
    inner = _make_bundle(plugins, "Inner", "com.acme.inner", suffix=".bundle")
    (app,) = _list_programs(monkeypatch, (80, inner))
    assert app.program_bundle_id == "com.acme.inner"
    # An outer bundle does not stand in for a nearest one that gives no id.
    (Path(inner).parents[1] / "Info.plist").unlink()
    (app,) = _list_programs(monkeypatch, (81, inner))
    assert app.program_bundle_id == ""


def test_unbundled_binary_resolves_to_an_unresolved_identity(monkeypatch: pytest.MonkeyPatch):
    """A plain binary has no bundle, and the identity must NOT be invented.

    ``resolved`` is False, which is what makes the gate deny: inventing an
    identity would create a governable name the operator never approved.
    """
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/usr/local/bin/somebinary")
    identity = apps_macos.resolve_identity(555)
    assert identity.bundle_id == ""
    assert identity.display_name == ""
    assert identity.resolved is False


def test_dead_pid_resolves_to_an_unresolved_identity(monkeypatch: pytest.MonkeyPatch):
    """``proc_pidpath`` returning nothing is normal for an exited process."""
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "")
    assert apps_macos.resolve_identity(_DECOY_HELPER_PID).resolved is False


def test_identity_never_raises_when_the_ffi_fails(monkeypatch: pytest.MonkeyPatch):
    """An FFI failure must degrade to "unknown", not propagate.

    Identity feeds the governance gate, and the gate's correct response to an
    unnamed target is to DENY. An exception here would instead surface as an
    opaque tool error.
    """

    def _explode(pid: int) -> str:
        raise OSError("libproc unavailable")

    monkeypatch.setattr(macos_ffi, "executable_path", _explode)
    assert apps_macos.resolve_identity(1).resolved is False


def test_nonpositive_pid_short_circuits(monkeypatch: pytest.MonkeyPatch):
    """pid <= 0 is not a process; do not call into the FFI for it."""

    def _boom(pid: int) -> str:
        raise AssertionError("executable_path must not be called for a non-pid")

    monkeypatch.setattr(macos_ffi, "executable_path", _boom)
    assert apps_macos.resolve_identity(0).resolved is False
    assert apps_macos.resolve_identity(-3).resolved is False


def test_oversized_info_plist_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A hand-crafted enormous plist must not be parsed.

    The path is derived from a process the AGENT chose to target, so the read is
    size-capped; failing yields "identity unknown", which the gate denies.
    """
    exe = _make_bundle(tmp_path, "Huge", "com.acme.huge")
    plist = Path(exe).parent.parent / "Info.plist"
    plist.write_bytes(b"x" * (apps_macos.MAX_INFO_PLIST_BYTES + 1))
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    assert apps_macos.resolve_identity(31337).resolved is False


def _redirect_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Point ``os.path.expanduser("~")`` at *home* on every OS.

    Both vars are set because ``expanduser`` reads ``USERPROFILE`` on Windows and
    ``HOME`` on POSIX. Setting only ``HOME`` left the Windows shard resolving the
    real user profile, so the planted bundle was not under a sensitive dir there and
    the test asserted the opposite of what it meant.
    """
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def test_a_plist_on_the_sensitive_path_floor_is_never_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An OS-derived path is still a path the floor governs.

    The agent does not compute this string — it is the target process's executable
    walked up to its ``.app`` ancestor — but the agent DOES choose which process to
    target, so a bundle planted under a protected directory would otherwise have its
    ``Info.plist`` opened on a path that never consulted the floor. The floor is
    about the file being opened, not about who computed the string.

    Asserted against a plist REALLY under a sensitive directory (``~/.ssh``, with
    ``$HOME`` redirected at the tmp dir) rather than by patching
    ``is_sensitive_path``: the read now goes through ``hooks.safe_read_prefix``,
    which resolves the name through its own import, so a patch of the
    ``kiro_crew.security`` attribute would not be observed and the test would pass
    against a bypassed floor.
    """
    home = tmp_path / "home"
    ssh = home / ".ssh"
    ssh.mkdir(parents=True)
    exe = _make_bundle(ssh, "Sneaky", "com.acme.sneaky")
    _redirect_home(monkeypatch, home)
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    assert apps_macos.resolve_identity(5150).resolved is False


@requires_symlinks
def test_a_plist_that_is_a_SYMLINK_into_a_protected_dir_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """GPT 5.6 BLOCKING, confirmed: the read was check-then-open.

    The previous implementation called ``is_sensitive_path`` and then opened the
    path in a separate step. The agent chooses which process to target and can
    therefore arrange the bundle, so a final-component symlink swapped between
    those two steps read a protected file on a path that never touched the hardened
    gate. ``hooks.safe_read_prefix`` closes it: canonicalize with ``realpath``,
    re-check the RESOLVED target, then open with ``O_NOFOLLOW``.

    Staged as the settled form of that race — the link already in place — because a
    real interleaving is not reproducible in a unit test. It is the resolved-target
    check that this pins; the ``O_NOFOLLOW`` on the canonical path is what covers
    the swap that lands after it.
    """
    home = tmp_path / "home"
    ssh = home / ".ssh"
    ssh.mkdir(parents=True)
    (ssh / "id_rsa").write_text("PRIVATE KEY", encoding="utf-8")

    exe = _make_bundle(tmp_path, "Linked", "com.acme.linked")
    plist = Path(exe).parent.parent / "Info.plist"
    plist.unlink()
    plist.symlink_to(ssh / "id_rsa")

    _redirect_home(monkeypatch, home)
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    # Unresolved identity, which the gate treats as a DENY — the correct posture for
    # a target we could not safely name.
    assert apps_macos.resolve_identity(5152).resolved is False


def test_an_oversized_plist_is_refused_on_the_BYTES_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The size cap moved from a ``getsize`` stat onto the bytes actually read.

    Statting the path and then opening it is the same check-then-open shape as the
    floor check was: the file measured is not necessarily the file read. Capping the
    read itself cannot be raced, and reading ``MAX_INFO_PLIST_BYTES + 1`` is what
    distinguishes "exactly at the limit" from "over it" without a second stat.
    """
    exe = _make_bundle(tmp_path, "Huge", "com.acme.huge")
    plist = Path(exe).parent.parent / "Info.plist"
    plist.write_bytes(b"x" * (apps_macos.MAX_INFO_PLIST_BYTES + 10))
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    assert apps_macos.resolve_identity(5153).resolved is False


def test_the_plist_read_goes_through_the_HARDENED_helper(tmp_path: Path):
    """Structural, because the hazard is a bare ``open`` reappearing.

    A behavioural test cannot distinguish "read safely" from "read with a
    hand-rolled check that happens to agree today" — the original bug passed every
    behavioural test in this file. This asserts the call site itself.
    """
    import inspect

    source = inspect.getsource(apps_macos._read_info_plist)
    assert "safe_read_prefix" in source
    assert "open(" not in source, "a bare open() here is the check-then-open bug"


def test_a_reader_that_cannot_import_says_so_and_still_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """An environment missing a dependency of ``kiro_crew.hooks`` (a stdlib-only venv
    lacks ``yaml``) cannot import the hardened reader. Every bundle id then resolves
    empty and every bundle-id rule stops matching, so the cause must be logged above
    DEBUG rather than reported as one unreadable plist."""
    exe = _make_bundle(tmp_path, "Normal", "com.acme.normal")
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    # A None entry makes ``from kiro_crew.hooks import ...`` raise ImportError.
    monkeypatch.setitem(sys.modules, "kiro_crew.hooks", None)
    caplog.set_level("DEBUG", logger=apps_macos.logger.name)

    identity = apps_macos.resolve_identity(5154)

    assert identity.resolved is False
    warnings = [
        rec
        for rec in caplog.records
        if rec.name == apps_macos.logger.name and rec.levelname == "WARNING"
    ]
    assert len(warnings) == 1
    assert "kiro_crew.hooks" in warnings[0].getMessage()


def test_an_ordinary_bundle_plist_is_still_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The inverse guard: the floor check must not break normal identity resolution."""
    exe = _make_bundle(tmp_path, "Normal", "com.acme.normal")
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    identity = apps_macos.resolve_identity(5151)
    assert identity.resolved is True
    assert identity.bundle_id == "com.acme.normal"


def test_malformed_info_plist_degrades_to_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A corrupt plist is tolerated (the bundle may be hostile or truncated)."""
    exe = _make_bundle(tmp_path, "Broken", "com.acme.broken")
    (Path(exe).parent.parent / "Info.plist").write_bytes(b"not a plist at all")
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    assert apps_macos.resolve_identity(4242).resolved is False


@pytest.mark.parametrize("suffix", [".app", ".app.bundle", ".bundle"])
def test_identity_is_cached_per_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str):
    """A pid's bundle identity cannot change while the process lives, in an app or in none."""
    exe = _make_bundle(tmp_path, "Cached", "com.acme.cached", suffix=suffix)
    calls: list[int] = []

    def _path(pid: int) -> str:
        calls.append(pid)
        return exe

    monkeypatch.setattr(macos_ffi, "executable_path", _path)
    first = apps_macos.resolve_identity(1234)
    second = apps_macos.resolve_identity(1234)
    assert first == second
    assert calls == [1234]


@pytest.mark.parametrize(
    "suffix, failed", [(".app", "plist"), (".app.bundle", "plist"), (".app", "path")]
)
def test_an_app_that_could_not_be_read_once_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str, failed: str
):
    """An answer with no id is not kept for it, so a deny by id holds again at the next look."""
    exe = _make_bundle(tmp_path, "Google Chrome", "com.google.Chrome", "Chrome", suffix)
    (app,) = _list_programs(monkeypatch, (_REAL_CHROME_PID, exe))
    apps_macos.reset_identity_cache()
    with monkeypatch.context() as once:
        if failed == "plist":
            once.setattr(apps_macos, "read_bundle_plist", lambda bundle: {})
        else:
            once.setattr(macos_ffi, "executable_path", lambda pid: "")
        (unread,) = apps_macos.list_apps()
    assert (unread.bundle_id, unread.program_bundle_id) == ("", "")
    (again,) = apps_macos.list_apps()
    assert again == app
    assert policy.check_app(again, PolicyConfig(extra_denied_apps=("com.google.Chrome",)))


def test_identity_cache_expires_so_a_reused_pid_is_re_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The TTL bounds pid reuse.

    A recycled pid belonging to a DIFFERENT program must not inherit the previous
    occupant's identity — that identity is what governance is queried on, so a
    stale hit would authorize the wrong application.
    """
    first_exe = _make_bundle(tmp_path / "a", "First", "com.acme.first")
    second_exe = _make_bundle(tmp_path / "b", "Second", "com.acme.second")
    current = {"exe": first_exe}
    clock = {"now": 1000.0}
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: current["exe"])
    monkeypatch.setattr(apps_macos.time, "monotonic", lambda: clock["now"])

    assert apps_macos.resolve_identity(777).bundle_id == "com.acme.first"
    current["exe"] = second_exe
    # Still inside the TTL: the cached identity is correct to serve.
    assert apps_macos.resolve_identity(777).bundle_id == "com.acme.first"
    clock["now"] += apps_macos.IDENTITY_CACHE_TTL_SECS + 1
    assert apps_macos.resolve_identity(777).bundle_id == "com.acme.second"


def test_identity_cache_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A long-lived process must not accumulate an entry per pid it ever saw."""
    exe = _make_bundle(tmp_path, "Bounded", "com.acme.bounded")
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: exe)
    for pid in range(1, apps_macos.MAX_CACHED_IDENTITIES * 2):
        apps_macos.resolve_identity(pid)
    assert len(apps_macos._identity_cache) <= apps_macos.MAX_CACHED_IDENTITIES


def test_identity_for_falls_back_to_the_process_name(monkeypatch: pytest.MonkeyPatch):
    """An unbundled app stays governable by its process name.

    ``computer_use.app_names`` is a separate governance axis precisely so a target
    with no bundle id is still nameable — and therefore still deniable.
    """
    monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
    from kiro_crew.computer_use.types import AppRef

    identity = apps_macos.identity_for(AppRef(name="somebinary", pid=99))
    assert identity.display_name == "somebinary"
    assert identity.resolved is True


def test_identity_for_prefers_the_freshly_resolved_display_name(monkeypatch: pytest.MonkeyPatch):
    """The OS-resolved name wins over whatever a cached ``AppRef`` carried."""
    monkeypatch.setattr(
        apps_macos,
        "resolve_identity",
        lambda pid: apps_macos.AppIdentity(bundle_id="com.apple.Preview", display_name="Preview"),
    )
    from kiro_crew.computer_use.types import AppRef

    identity = apps_macos.identity_for(AppRef(name="stale name", pid=99))
    assert identity.display_name == "Preview"
    assert identity.bundle_id == "com.apple.Preview"


def test_app_ref_key_prefers_the_bundle_id(monkeypatch: pytest.MonkeyPatch, no_identity):
    """The cache/denylist key is the bundle id when one is known.

    Bundle ids are stable and unspoofable-by-renaming; process names are neither,
    which is why the key prefers the former.
    """
    _stub_windows(monkeypatch, [_win(window_id=1, pid=12, owner="Preview")])
    monkeypatch.setattr(
        apps_macos,
        "resolve_identity",
        lambda pid: apps_macos.AppIdentity(bundle_id="com.apple.Preview"),
    )
    app = apps_macos.resolve_app("Preview")
    assert app.key == "com.apple.preview"


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])


class TestBrowserHostedDashboardIsRefused:
    """The self-target rule must survive the dashboard being a BROWSER TAB.

    KiroCrew's own Settings page is where the computer-use enable lives, and that
    enable sits on the keystone precisely so the agent cannot reach it. Driving our
    own window would route around it — which is why ``kirocrew_self`` is the one
    denylist entry the scope change kept.

    A bundle/name rule cannot see the browser case: the dashboard served at
    ``localhost`` into Chrome presents Chrome's bundle id and Chrome's process name.
    The window TITLE is the only surviving signal, so the rule carries
    ``title_substrings`` too.
    """

    @staticmethod
    def _chrome(title: str) -> AppRef:
        return AppRef(
            name="Google Chrome", pid=99, bundle_id="com.google.Chrome", window_title=title
        )

    @pytest.mark.parametrize(
        "title",
        [
            "Kiro Crew",  # the plain tab title
            "(3) Kiro Crew",  # the unread-badge prefix (App.tsx)
            "Artifacts — Kiro Crew",  # a popout frame's suffix
            "kirocrew",  # the no-space spelling
            "KIRO CREW",  # case must not matter
        ],
    )
    def test_a_browser_window_titled_like_the_dashboard_is_refused(self, title):
        assert policy.check_app(self._chrome(title), PolicyConfig()) is not None, title

    def test_an_ordinary_browser_window_is_still_allowed(self):
        """The rule must not make browsers undrivable — that is the whole point of
        matching the title rather than the browser."""
        assert policy.check_app(self._chrome("Hacker News"), PolicyConfig()) is None

    def test_the_native_app_is_still_refused_by_IDENTITY(self):
        """The title rule ADDS to the bundle rule; it must not replace it.

        The packaged app's window title is whatever page is open ("Settings"), so a
        title-only rule would have let the native app through.
        """
        native = AppRef(name="Kiro Crew", pid=1, bundle_id="dev.kiro.crew", window_title="Settings")
        assert policy.check_app(native, PolicyConfig()) is not None


class TestARenamedBotsDashboardTabIsRefused:
    """The tab shows ``dashboard.bot_name`` where it would show "Kiro Crew".

    The shell titles its tab ``[(N) ][<label> — ]<product>`` with the product set to
    the configured bot name, so a renamed bot leaves no "Kiro Crew" in the title.
    """

    @staticmethod
    def _edge(title: str) -> AppRef:
        return AppRef(name="msedge", pid=99, bundle_id="msedge.exe", window_title=title)

    @pytest.mark.parametrize(
        "title",
        [
            "Settings — Atlas - Personal - Microsoft Edge",
            "(2) Atlas - Google Chrome",  # the unread badge, on a route with no panel label
            "Settings — Work — Atlas - Microsoft Edge",  # with dashboard.instance_label
            "Security — Atlas and 2 more pages - Personal - Microsoft Edge",
            "Atlas - Microsoft Edge",  # a route with no panel label
            "Atlas and 2 more pages - Personal - Microsoft Edge",
            "\u202aSettings — Atlas\u202c - Google Chrome",  # a right-to-left browser UI
            "\u202aAtlas\u202c - Google Chrome",
        ],
    )
    def test_the_tab_titled_with_the_configured_name_is_refused(self, title):
        assert policy.check_app(self._edge(title), PolicyConfig(bot_name="Atlas")) is not None

    @pytest.mark.parametrize(
        "title",
        ["Atlas notes - Notepad", "Jira — Atlassian - Google Chrome"],
    )
    def test_a_window_that_only_mentions_the_name_is_allowed(self, title):
        assert policy.check_app(self._edge(title), PolicyConfig(bot_name="Atlas")) is None

    def test_a_name_with_a_no_break_space_still_matches(self):
        """The browser keeps a non-ASCII space in the title as the name holds it."""
        title = "Settings — Atlas\u00a0Bot - Google Chrome"
        cfg = PolicyConfig(bot_name="Atlas\u00a0Bot")
        assert policy.check_app(self._edge(title), cfg) is not None


class TestMultiWindowHostPrefersTheDeniedTitle:
    """A second Chrome window hosting the dashboard must not slip past.

    ``list_apps`` keeps ONE ``AppRef`` per pid, and input is delivered per-PID
    (``CGEventPostToPid``) — so if ANY window of a process is our dashboard, the
    whole process has to refuse. Keeping whichever window the window server listed
    first would have left the bypass open in exactly the common case: a browser with
    the dashboard in a background tab.
    """

    @staticmethod
    def _chrome_windows(titles):
        return [
            macos_ffi.WindowInfo(
                window_id=i + 1,
                pid=99,
                owner_name="Google Chrome",
                title=t,
                layer=macos_ffi.CG_WINDOW_LAYER_NORMAL,
                bounds=None,
            )
            for i, t in enumerate(titles)
        ]

    def _resolved(self, monkeypatch, titles):
        monkeypatch.setattr(macos_ffi, "window_list", lambda: self._chrome_windows(titles))
        monkeypatch.setattr(
            apps_macos,
            "resolve_identity",
            lambda pid: apps_macos.AppIdentity(
                bundle_id="com.google.Chrome", display_name="Chrome"
            ),
        )
        apps = apps_macos.list_apps()
        assert len(apps) == 1, "one AppRef per pid"
        return apps[0]

    @pytest.mark.parametrize(
        "titles",
        [
            ("Hacker News", "Kiro Crew"),  # dashboard in a BACKGROUND window
            ("Kiro Crew", "Hacker News"),  # dashboard first
            ("", "Kiro Crew"),  # untitled window listed first
            ("Hacker News", "GitHub", "Kiro Crew"),  # third of three
        ],
    )
    def test_any_dashboard_window_refuses_the_whole_process(self, titles, monkeypatch):
        app = self._resolved(monkeypatch, titles)
        assert policy.check_app(app, PolicyConfig()) is not None, titles

    def test_a_browser_with_no_dashboard_window_is_untouched(self, monkeypatch):
        app = self._resolved(monkeypatch, ("Hacker News", "GitHub"))
        assert policy.check_app(app, PolicyConfig()) is None

    def test_a_renamed_bots_dashboard_window_refuses_the_whole_process(self, monkeypatch):
        monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "Atlas")
        app = self._resolved(monkeypatch, ("Hacker News", "Settings — Atlas"))
        assert policy.check_app(app, PolicyConfig(bot_name="Atlas")) is not None

    def test_the_dashboard_name_is_read_once_per_listing(self, monkeypatch):
        reads: list[int] = []

        def bot_name() -> str:
            reads.append(1)
            return ""

        monkeypatch.setattr(enable_state, "dashboard_bot_name", bot_name)
        windows = [_win(window_id=i + 1, pid=10 + i % 3, owner="App", title="T") for i in range(6)]
        monkeypatch.setattr(macos_ffi, "window_list", lambda: windows)
        monkeypatch.setattr(apps_macos, "resolve_identity", lambda pid: apps_macos.AppIdentity())
        assert [app.pid for app in apps_macos.list_apps()] == [10, 11, 12]
        assert reads == [1]


# ── the Dock's full-display backing window (point_verdict) ──

#: Where the Dock runs from. Spelled here rather than imported so this file also
#: collects against a tree without the point guard;
#: ``test_computer_use_point_guard_macos.py`` pins the two equal.
DOCK_EXECUTABLE = "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock"


@pytest.mark.usefixtures("point_facts")
class TestPidOwnsPointDockBackstop:
    """``point_verdict`` looks past the Dock's backing window only when it can name it.

    Reconstructed from the reporter's on-screen window list. The Dock keeps a window
    at layer 20 whose bounds are the whole display, above every layer-0 app window, so
    a walk that stops on the first rectangle containing the point refused every
    confined ``global`` click over any app. A physical click passes through that window
    everywhere but the Dock strip, so the guard looks past it when it is identified
    live (layer 20, the title "Dock", the Dock's executable on the system volume,
    bounds equal to the display under the point, and no other window of the Dock's
    pid on screen) and accessibility names the target's own window at the point. These
    cases pin that decision, each fact the identification rests on, and the labels
    that make a refusal readable. The facts beyond the window list come from the
    ``point_facts`` stubs, so no native call is made.
    """

    _TARGET_PID = 9590  # 微信 (WeChat), the authorized app
    _DOCK_PID = 2071
    _DISPLAY_W = 3440.0
    _DISPLAY_H = 1440.0

    def _dock_backstop(self) -> macos_ffi.WindowInfo:
        # z=1 layer=20, x=0 y=0 3440x1440, alpha 1.0, full display.
        return macos_ffi.WindowInfo(
            window_id=1,
            pid=self._DOCK_PID,
            owner_name="Dock",
            title="Dock",
            layer=20,
            bounds=(0.0, 0.0, self._DISPLAY_W, self._DISPLAY_H),
        )

    def _target_window(self) -> macos_ffi.WindowInfo:
        # z=3 layer=0, x=1772 y=329 1222x920, the authorized app's window.
        return macos_ffi.WindowInfo(
            window_id=3,
            pid=self._TARGET_PID,
            owner_name="微信",
            title="微信",
            layer=macos_ffi.CG_WINDOW_LAYER_NORMAL,
            bounds=(1772.0, 329.0, 1222.0, 920.0),
        )

    def _facts(self, point_facts, dock_path: str = DOCK_EXECUTABLE):
        """The reporter's display, with the Dock's pid running *dock_path*."""
        point_facts.display = (0.0, 0.0, self._DISPLAY_W, self._DISPLAY_H)
        point_facts.paths[self._DOCK_PID] = dock_path
        return point_facts

    def test_a_point_under_the_dock_backing_window_is_owned_when_accessibility_agrees(
        self, monkeypatch, point_facts
    ):
        # (1953, 1107): inside WeChat, under the layer-20 Dock window that is first in
        # z-order. The backing window is identified and accessibility names WeChat's
        # window 3 there, so the click is the app's. A walk that stops on the first
        # rectangle refuses this point.
        self._facts(point_facts)
        _stub_windows(monkeypatch, [self._dock_backstop(), self._target_window()])
        assert apps_macos.point_verdict(self._TARGET_PID, [(1953.0, 1107.0)]).granted is True

    def test_the_same_point_refuses_when_the_backing_window_is_not_the_docks(
        self, monkeypatch, point_facts
    ):
        # A window that copies the Dock's title, layer and bounds but runs from
        # anywhere else is not looked past: it may be taking the click.
        self._facts(point_facts, dock_path="/tmp/Dock.app/Contents/MacOS/Dock")
        _stub_windows(monkeypatch, [self._dock_backstop(), self._target_window()])
        assert apps_macos.point_verdict(self._TARGET_PID, [(1953.0, 1107.0)]).granted is False

    def test_the_same_point_refuses_when_accessibility_names_another_app(
        self, monkeypatch, point_facts
    ):
        self._facts(point_facts).hits[(1953.0, 1107.0)] = macos_ffi.AXHit(pid=self._DOCK_PID)
        _stub_windows(monkeypatch, [self._dock_backstop(), self._target_window()])
        assert apps_macos.point_verdict(self._TARGET_PID, [(1953.0, 1107.0)]).granted is False

    def test_a_point_with_no_dock_window_is_owned(self, monkeypatch, point_facts):
        # Same point, no Dock backstop present: the authorized layer-0 window is
        # first and owns the point. The guard is not over-refusing in general — it
        # only refuses when some window really is reported above the app.
        self._facts(point_facts)
        _stub_windows(monkeypatch, [self._target_window()])
        assert apps_macos.point_verdict(self._TARGET_PID, [(1953.0, 1107.0)]).granted is True

    def test_a_point_over_no_app_is_unowned(self, monkeypatch, point_facts):
        # Over only the backstop, no layer-0 window beneath: nobody owns it.
        self._facts(point_facts)
        _stub_windows(monkeypatch, [self._dock_backstop(), self._target_window()])
        assert apps_macos.point_verdict(self._TARGET_PID, [(100.0, 100.0)]).granted is False

    def test_an_overlay_above_the_app_is_not_owned(self, monkeypatch, point_facts):
        # A non-Dock window above the app at the point: a physical click lands on
        # it, so the app underneath must not grant permission for it.
        other = macos_ffi.WindowInfo(
            window_id=9,
            pid=24040,
            owner_name="iTerm2",
            title="iTerm2",
            layer=macos_ffi.CG_WINDOW_LAYER_NORMAL,
            bounds=(1900.0, 1000.0, 400.0, 300.0),
        )
        self._facts(point_facts)
        _stub_windows(monkeypatch, [self._dock_backstop(), other, self._target_window()])
        assert apps_macos.point_verdict(self._TARGET_PID, [(2000.0, 1100.0)]).granted is False

    def test_the_label_names_the_window_under_the_backing_window(self, monkeypatch, point_facts):
        # Diagnosability: when the backing window is identified, a refusal names the
        # window the click goes to, and when it is not, the backing window itself.
        self._facts(point_facts)
        _stub_windows(monkeypatch, [self._dock_backstop(), self._target_window()])
        label = apps_macos.point_verdict(UNALLOCATABLE_PID, [(1953.0, 1107.0)]).label
        assert label == "the topmost window there is '微信' (layer 0, 1222x920)"

    def test_the_label_names_the_dock_backstop_it_cannot_identify(self, monkeypatch, point_facts):
        self._facts(point_facts, dock_path="")
        _stub_windows(monkeypatch, [self._dock_backstop(), self._target_window()])
        label = apps_macos.point_verdict(UNALLOCATABLE_PID, [(1953.0, 1107.0)]).label
        assert label == "the topmost window there is 'Dock' (layer 20, 3440x1440)"


# ── the window-sharing indicator never stands for the captured app ──

#: The AppKit service that draws the indicator's control, spelled out once for both suites.
SHARING_INDICATOR_SERVICE = (
    "/System/Library/Frameworks/AppKit.framework/Versions/C/XPCServices/"
    "ThemeWidgetControlViewService.xpc/Contents/MacOS/ThemeWidgetControlViewService"
)
_TEXTEDIT_PID = 76431
_SERVICE_PID = 1777


def _bounded(window_id, pid, owner, bounds, title=""):
    return macos_ffi.WindowInfo(
        window_id=window_id,
        pid=pid,
        owner_name=owner,
        title=title,
        layer=macos_ffi.CG_WINDOW_LAYER_NORMAL,
        bounds=tuple(float(v) for v in bounds),
    )


def _captured_textedit(monkeypatch, *, document: bool = True) -> None:
    """TextEdit with its indicator in front, a service window inside it, then the document."""
    windows = [
        _bounded(30901, _SERVICE_PID, "ThemeWidgetControlViewService", (430, 96, 20, 8)),
        _bounded(30900, _TEXTEDIT_PID, "TextEdit", (400, 90, 66, 20), "Window"),
    ]
    if document:
        windows.append(_bounded(30806, _TEXTEDIT_PID, "TextEdit", (185, 83, 656, 422)))
    _stub_windows(monkeypatch, windows)
    paths = {_SERVICE_PID: SHARING_INDICATOR_SERVICE}
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: paths.get(pid, ""))


def _textedit_window(apps) -> int:
    return next(app.window_id for app in apps if app.pid == _TEXTEDIT_PID)


def test_list_apps_keeps_the_document_over_the_sharing_indicator(monkeypatch, no_identity):
    # The indicator is TextEdit's frontmost layer-0 window and the only titled one, so
    # without the check it stands for TextEdit and get_state walks its one control.
    _captured_textedit(monkeypatch)
    assert _textedit_window(apps_macos.list_apps()) == 30806


def test_list_apps_keeps_the_indicator_when_the_app_shows_nothing_else(monkeypatch, no_identity):
    _captured_textedit(monkeypatch, document=False)
    assert _textedit_window(apps_macos.list_apps()) == 30900
