"""The ``widgets`` skill's geometry lint (``builtin_skills/widgets/scripts/lint.py``).

The lint draws a widget body in a headless Chromium and prints the faults it
measures. Most checks here need no browser: the palette copy against the web
app's stylesheets, the frame it borrows from the living-ui harness, that the
files ship in the wheel, and when the browser's own sandbox is turned off. The
rest draw real widgets and skip, saying why, on a host where no browser opens.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from configparser import ConfigParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import widget_palettes
from skill_script_helpers import load_skill_script

# One worker for this module's browsers, not several at once.
pytestmark = pytest.mark.xdist_group(name="widgets_lint_browser")

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "kiro_crew"
SKILL = PACKAGE / "builtin_skills" / "widgets"
LINT = SKILL / "scripts" / "lint.py"
HARNESS = PACKAGE / "builtin_skills" / "living-ui" / "scripts" / "harness.py"


@pytest.fixture(scope="module")
def lint() -> Any:
    return load_skill_script("widgets_lint_under_test", LINT)


@pytest.fixture(scope="module")
def harness() -> Any:
    return load_skill_script("widgets_lint_harness_under_test", HARNESS)


# --------------------------------------------------------------------------- #
# what ships, and what it is read from
# --------------------------------------------------------------------------- #


def test_the_palette_copy_matches_the_web_apps_stylesheets() -> None:
    assert widget_palettes.COPY.read_text(encoding="utf-8") == widget_palettes.render(), (
        "palettes.json drifted from the web app's palettes; "
        "refresh it with `python3 test/widget_palettes.py`"
    )


def test_the_copy_holds_every_built_in_dark_palette_and_the_default() -> None:
    data = json.loads(widget_palettes.COPY.read_text(encoding="utf-8"))
    default, slugs = widget_palettes.builtin_themes()
    assert data["default"] == default
    assert sorted(data["dark"]) == sorted(slugs)
    assert list(data["light"]) == [default]
    assert len(slugs) > 10, "fewer built-in palettes than expected; update this test"


def test_the_default_palette_is_the_one_the_living_ui_preview_uses(harness: Any) -> None:
    """Both read the same palette, so the lint and the preview agree on the default look."""
    data = json.loads(widget_palettes.COPY.read_text(encoding="utf-8"))
    assert data["dark"][data["default"]] == harness.THEMES["dark"]
    assert data["light"][data["default"]] == harness.THEMES["light"]


def _package_data_globs() -> list[str]:
    config = ConfigParser()
    config.read(ROOT / "setup.cfg")
    raw = config.get("options.package_data", "kiro_crew", fallback="")
    return [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


@pytest.mark.parametrize("name", ["lint.py", "palettes.json"])
def test_the_lint_ships_in_the_wheel(name: str) -> None:
    """setuptools expands each package_data glob with recursive glob from the package
    root; a file no glob reaches is left out of the wheel."""
    target = SKILL / "scripts" / name
    shipped = {path for glob in _package_data_globs() for path in PACKAGE.glob(glob)}
    assert target in shipped, f"no [options.package_data] glob ships {target}"


def test_the_skill_tells_the_agent_to_run_it_and_what_exit_3_means() -> None:
    body = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    assert "python3 scripts/lint.py body.html --shots" in body
    assert "fix exactly those items once" in body
    assert "checked the code, not the pixels" in body


def test_the_skill_names_the_kit_root_and_every_reference_it_points_to() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert '<div class="kc">' in text
    named = set(re.findall(r"`(references/[a-z-]+\.md)`", text))
    assert named == {
        f"references/{n}.md" for n in ("status", "charts", "explainers", "interactive")
    }
    for rel in named:
        assert (SKILL / rel).is_file(), f"SKILL.md names {rel}, which is missing"


def test_the_skill_names_every_fault_the_lint_reports(lint: Any) -> None:
    """The fault table is how a reader learns what an item means."""
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    kinds = set(re.findall(r"^``([a-z0-9-]+)``", lint.__doc__, re.M))
    assert len(kinds) > 10
    for kind in kinds:
        assert f"`{kind}`" in text, f"the skill's fault table misses {kind}"


def test_the_frame_is_the_living_ui_previews(lint: Any, harness: Any) -> None:
    page = lint.page("<p>hi</p>", "dark", {"--bg": "#000"}, {"geom": True}, {}, harness, "", "out")
    assert f'content="{harness.FRAME_CSP}"' in page
    assert harness.BASE_BODY_CSS in page
    assert '<body data-mode="dark">' in page
    assert "--surface:var(--card)" in page


def test_a_closing_script_tag_in_the_runtime_cannot_end_its_script(lint: Any, harness: Any) -> None:
    page = lint.page("", "light", {}, {}, {}, harness, "a</SCRIPT>b", "out")
    assert "a<\\/SCRIPT>b" in page


# --------------------------------------------------------------------------- #
# which browser, and its sandbox
# --------------------------------------------------------------------------- #


class _Recorder:
    made: list[bool] = []

    def __init__(self, path: str, work: Path, no_sandbox: bool) -> None:
        _Recorder.made.append(no_sandbox)

    def call(self, method: str, **_: Any) -> dict[str, Any]:
        return {}


@pytest.mark.skipif(os.name != "posix", reason="the lint opens its DevTools pipe on POSIX only")
def test_the_browser_never_asks_the_macos_keychain(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression: without these switches a fresh profile's Chrome asks the macOS
    keychain for its Safe Storage key, and a "Keychain Not Found" dialog stays up
    until the draw is killed."""
    launched: list[list[str]] = []

    def _popen(argv: list[str], **_: Any) -> object:
        launched.append(argv)
        return object()

    # The lint gets its own stand-in for ``subprocess``: patching ``Popen`` on the
    # real module would also catch any other child this pytest worker starts.
    stand_in = SimpleNamespace(Popen=_popen, DEVNULL=subprocess.DEVNULL)
    monkeypatch.setattr(lint, "subprocess", stand_in)
    browser = lint.Browser("/opt/chrome", tmp_path, False)
    os.close(browser.to_browser)
    os.close(browser.from_browser)
    assert "--use-mock-keychain" in launched[0]
    assert "--password-store=basic" in launched[0]


@pytest.mark.skipif(os.name != "posix", reason="the lint opens its DevTools pipe on POSIX only")
@pytest.mark.parametrize(("level", "expected"), [("", False), ("standard", True)])
def test_the_browsers_sandbox_is_off_only_inside_the_agent_sandbox(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, level: str, expected: bool
) -> None:
    monkeypatch.setattr(lint, "browser_candidates", lambda: ["/opt/chrome"])
    monkeypatch.setattr(lint, "Browser", _Recorder)
    if level:
        monkeypatch.setenv("KIROCREW_SANDBOX_LEVEL", level)
    else:
        monkeypatch.delenv("KIROCREW_SANDBOX_LEVEL", raising=False)
    _Recorder.made = []
    lint.open_browser(tmp_path)
    assert _Recorder.made == [expected]


def test_no_browser_exits_3_and_says_code_not_pixels(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lint, "browser_candidates", lambda: [])
    body = tmp_path / "body.html"
    body.write_text("<p>hi</p>", encoding="utf-8")
    assert lint.main([str(body)]) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "checked the code, not the pixels" in captured.err


def test_without_the_living_ui_skill_the_packaged_harness_frames_it(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An owner may remove the living-ui skill and keep widgets."""
    monkeypatch.setattr(lint, "HARNESS", tmp_path / "removed" / "harness.py")
    monkeypatch.setattr(lint, "package_dir", lambda: PACKAGE)
    assert lint._load_harness().FRAME_CSP


def test_with_no_harness_anywhere_it_exits_3(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lint, "HARNESS", tmp_path / "removed" / "harness.py")
    monkeypatch.setattr(lint, "package_dir", lambda: None)
    body = tmp_path / "body.html"
    body.write_text("<p>hi</p>", encoding="utf-8")
    assert lint.main([str(body)]) == 3
    assert "checked the code, not the pixels" in capsys.readouterr().err


def test_an_unreadable_body_exits_2(lint: Any, tmp_path: Path) -> None:
    assert lint.main([str(tmp_path / "missing.html")]) == 2


def test_kiros_own_chromium_is_found_under_the_data_home(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    exe = tmp_path / "browser-harness" / "chromium" / "154.0.0.0" / "chrome-linux64" / "chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.setattr(lint.shutil, "which", lambda _name: None)
    assert lint.browser_candidates()[0] == str(exe)


# --------------------------------------------------------------------------- #
# real drawings
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def _sandbox_level() -> str:
    """The agent-sandbox marker as this session started, before any test scrubs it."""
    return os.environ.get("KIROCREW_SANDBOX_LEVEL", "")


@pytest.fixture
def drawable(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _sandbox_level: str
) -> None:
    """A browser opens here, with the sandbox marker the session really has."""
    if _sandbox_level:
        monkeypatch.setenv("KIROCREW_SANDBOX_LEVEL", _sandbox_level)
    try:
        lint.open_browser(tmp_path).close()
    except lint.NoBrowser as err:
        pytest.skip(f"no browser opens on this host: {err}")


#: One fault of each kind the lint names.
BAD = """
<svg viewBox="0 0 400 200" width="400" height="200" style="font-family:sans-serif">
  <rect x="10" y="10" width="60" height="30" fill="var(--card)" stroke="var(--border)"/>
  <text x="15" y="30" font-size="14" fill="var(--text)">A very long label here</text>
  <rect x="150" y="60" width="80" height="40" fill="var(--card)" stroke="var(--border)"/>
  <text x="160" y="85" font-size="12" fill="var(--text)">Middle</text>
  <line x1="100" y1="80" x2="300" y2="80" stroke="var(--text)" stroke-width="2"/>
  <rect x="260" y="120" width="80" height="40" fill="var(--card)" stroke="var(--border)"/>
  <rect x="300" y="140" width="80" height="40" fill="var(--card)" stroke="var(--border)"/>
  <text x="380" y="195" font-size="14" fill="var(--text)">Off the edge</text>
  <text x="20" y="150" font-size="12" fill="#333333">Dim words</text>
  <text x="20" y="175" font-size="12" fill="var(--text)">Upper</text>
  <text x="22" y="179" font-size="12" fill="var(--text)">Lower</text>
</svg>
<svg viewBox="0 0 200 200" width="200" height="200">
  <rect x="60" y="80" width="80" height="40" fill="var(--card)" stroke="var(--border)"/>
  <text x="70" y="105" font-size="12" fill="var(--text)">Crossed</text>
  <line x1="100" y1="10" x2="100" y2="190" stroke="var(--text)" stroke-width="2"/>
  <line x1="180" y1="20" x2="180" y2="260" stroke="var(--text)" stroke-width="2"/>
</svg>
<svg viewBox="0 0 1600 100" style="width:100%">
  <text x="10" y="50" font-size="14" fill="var(--text)">Shrinks on a phone</text>
</svg>
<div style="width:700px;white-space:nowrap">A row that is far too wide for a phone screen</div>
"""

#: The same parts, laid out with room to spare.
CLEAN = """
<svg viewBox="0 0 300 120" style="width:100%;max-width:300px;font-family:sans-serif">
  <rect x="10" y="20" width="120" height="40" rx="6" fill="var(--card)" stroke="var(--border)"/>
  <text x="70" y="45" font-size="14" text-anchor="middle" fill="var(--text)">Client</text>
  <rect x="170" y="20" width="120" height="40" rx="6" fill="var(--card)" stroke="var(--border)"/>
  <text x="230" y="45" font-size="14" text-anchor="middle" fill="var(--text)">Server</text>
  <line x1="130" y1="40" x2="170" y2="40" stroke="var(--muted)" stroke-width="2"/>
</svg>
<p style="color:var(--muted)">Two boxes and one line.</p>
"""


def _kinds(items: list[dict[str, Any]]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for item in items:
        found.setdefault(item["kind"], []).append(item["text"])
    return found


@pytest.mark.usefixtures("drawable")
def test_a_planted_bad_widget_is_caught_on_every_kind(lint: Any) -> None:
    kinds = _kinds(lint.lint(BAD))
    assert "A very long label here" in kinds.get("text-past-box", [])
    assert "Upper / Lower" in kinds.get("overlap", [])
    assert "Middle" in kinds.get("arrow-through-box", [])
    # A vertical line's box is 0 px wide; it is still a drawn connector.
    assert "Crossed" in kinds.get("arrow-through-box", [])
    assert "line" in kinds.get("past-viewbox", [])
    assert "Off the edge" in kinds.get("past-viewbox", [])
    assert "Dim words" in kinds.get("low-contrast-dark", [])
    assert "Shrinks on a phone" in kinds.get("tiny-text-390", [])
    assert "page" in kinds.get("clipped-390", [])


@pytest.mark.usefixtures("drawable")
def test_a_clean_widget_passes(lint: Any) -> None:
    assert lint.lint(CLEAN) == []


@pytest.mark.usefixtures("drawable")
def test_a_label_in_a_nested_svg_is_measured_once(lint: Any) -> None:
    body = (
        '<svg viewBox="0 0 300 120" width="300" height="120"><svg x="0" y="0" width="300" height="120">'
        '<text x="20" y="60" font-size="14" fill="var(--text)">Client</text></svg></svg>'
    )
    assert lint.lint(body) == []


@pytest.mark.usefixtures("drawable")
def test_contrast_is_measured_in_every_built_in_dark_palette(lint: Any) -> None:
    """``--muted-strong`` is an icon colour: as text it fails in some palettes and
    reads in others, so only a real palette set can say how many."""
    items = lint.lint('<p style="color:var(--muted-strong)">Faint words</p>')
    [item] = [i for i in items if i["text"] == "Faint words"]
    total = len(json.loads(widget_palettes.COPY.read_text(encoding="utf-8"))["dark"])
    assert item["kind"] == "low-contrast-dark"
    assert f"of {total} built-in dark palettes, worst " in item["detail"]
    assert "empty marker" in item["fix"] and "status colour" in item["fix"]


#: Status text on its own tint, as a pill draws it.
OK_PILL = (
    '<span style="background:var(--ok-subtle);color:var(--ok);{extra}'
    'padding:2px 6px;border-radius:4px">passing</span>'
)


@pytest.mark.usefixtures("drawable")
def test_ok_text_on_its_own_tint_is_the_themes_pair_and_passes(lint: Any) -> None:
    """In the default dark palette ``--ok`` on ``--ok-subtle`` sits near 3:1; a fix that
    chased it turned the status colour grey. The theme picks that pair."""
    assert lint.lint(OK_PILL.format(extra="")) == []


@pytest.mark.usefixtures("drawable")
def test_ok_text_drawn_fainter_than_the_theme_draws_it_fails_and_keeps_its_hue(lint: Any) -> None:
    items = lint.lint(OK_PILL.format(extra="opacity:.45;"))
    [item] = [i for i in items if i["text"] == "passing"]
    assert item["kind"] == "low-contrast-dark"
    assert "keep --ok" in item["detail"]


@pytest.mark.usefixtures("drawable")
def test_contrast_below_the_first_screen_is_measured_against_its_own_card(lint: Any) -> None:
    """Text far below the first 900 px is judged on the card behind it, not the page."""
    body = (
        '<div style="height:1400px"></div>'
        '<div style="background:#ffffff;padding:8px"><span style="color:#eeeeee">Below the fold</span></div>'
    )
    texts = [i["text"] for i in lint.lint(body) if i["kind"] == "low-contrast-dark"]
    assert "Below the fold" in texts


def test_a_cut_list_says_how_many_faults_it_left_out(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _Many:
        def __init__(self, *_: Any) -> None:
            pass

        def measure(self, _url: str, _width: int, _out: str) -> list[dict[str, Any]]:
            return [{"kind": "overlap", "text": f"a{n} / b{n}", "detail": "x"} for n in range(20)]

        def close(self) -> None:
            pass

    monkeypatch.setattr(lint, "open_browser", lambda _work: _Many())
    items = lint.lint("<p>x</p>")
    assert len(items) == lint.MAX_ITEMS + 1
    assert items[-1]["kind"] == "more-faults"
    assert items[-1]["detail"].startswith(f"{20 - lint.MAX_ITEMS} more faults")
    assert "run the lint once more" in items[-1]["fix"]


def test_the_browser_gets_its_profile_as_home(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Chromium writes its key store and caches under HOME; that must not be the real one."""
    seen: dict[str, Any] = {}

    class _Proc:
        pid = 0

    def _popen(argv: list[str], **kwargs: Any) -> _Proc:
        seen.update(kwargs)
        return _Proc()

    monkeypatch.setenv("XDG_CACHE_HOME", "/real/cache")
    # The lint gets its own stand-in for ``subprocess``: patching ``Popen`` on the
    # real module would also catch any other child this pytest worker starts.
    stand_in = SimpleNamespace(Popen=_popen, DEVNULL=subprocess.DEVNULL)
    monkeypatch.setattr(lint, "subprocess", stand_in)
    browser = lint.Browser("/opt/chrome", tmp_path, False)
    os.close(browser.to_browser)
    os.close(browser.from_browser)
    home = Path(seen["env"]["HOME"])
    assert home.parent == tmp_path and home.name.startswith("profile-")
    assert not any(k.startswith("XDG_") for k in seen["env"])


def test_a_closed_browser_leaves_no_singleton_dir_behind(lint: Any, tmp_path: Path) -> None:
    """A killed browser leaves its TMPDIR singleton dir; close removes only that one."""
    scratch = tmp_path / "com.google.Chrome.Ab12Cd"
    other = tmp_path / "com.google.Chrome.Other1"
    scratch.mkdir()
    other.mkdir()
    (scratch / "SingletonSocket").write_text("", encoding="utf-8")
    profile = tmp_path / "profile-x"
    profile.mkdir()
    (profile / "SingletonSocket").symlink_to(scratch / "SingletonSocket")
    browser = lint.Browser.__new__(lint.Browser)
    browser.profile = profile
    browser._remove_scratch()
    assert not scratch.exists()
    assert other.exists()


def test_the_tailwind_runtime_is_read_from_a_universal_apps_shared_bundle(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A universal macOS app ships the dashboard once, beside both backends."""
    backend = tmp_path / "backend-dist" / "kirocrew-backend-arm64"
    pkg = backend / "lib" / "python3.12" / "site-packages" / "kiro_crew"
    pkg.mkdir(parents=True)
    vendor = tmp_path / "backend-dist" / "dashboard-dist" / "vendor"
    vendor.mkdir(parents=True)
    (vendor / "tailwindcss-browser.js").write_text("tw", encoding="utf-8")
    monkeypatch.setattr(lint, "package_dir", lambda: pkg)
    assert lint.tailwind_runtime() == "tw"


# --------------------------------------------------------------------------- #
# the widget kit, icons and script faults
# --------------------------------------------------------------------------- #

VENDOR_PATHS = ROOT / "website" / "src" / "lib" / "vendorPaths.ts"

#: A stand-in for the built bundle: kit rules for three kit classes and one icon.
FAKE_KIT_CSS = ".kc{gap:20px}.kc .card{padding:18px}.kc .badge{padding:5px}.kc .callout{gap:12px}.kc .grid{gap:12px}"
FAKE_ICON = [["path", {"d": "M20 6 9 17l-5-5"}]]


def _fake_kit(lint: Any, **fields: Any) -> Any:
    return lint.Kit(
        **{"css": FAKE_KIT_CSS, "runtime": "window.KC={}", "icons": {"check": FAKE_ICON}, **fields}
    )


@pytest.mark.parametrize(
    ("name", "ts_const"),
    [
        ("KIT_CSS_FILE", "WIDGET_KIT_LINT_CSS_PATH"),
        ("KIT_RUNTIME_FILE", "WIDGET_KIT_LINT_RUNTIME_PATH"),
        ("KIT_ICONS_FILE", "WIDGET_KIT_LINT_ICONS_PATH"),
        ("D3_FILE", "D3_RUNTIME_PATH"),
        ("PLOT_FILE", "PLOT_RUNTIME_PATH"),
        ("TAILWIND_FILE", "TAILWIND_RUNTIME_PATH"),
    ],
)
def test_the_lint_reads_the_files_the_build_emits(lint: Any, name: str, ts_const: str) -> None:
    source = VENDOR_PATHS.read_text(encoding="utf-8")
    match = re.search(rf"export const {ts_const} = '([^']+)'", source)
    assert match, f"{ts_const} is gone from vendorPaths.ts"
    assert "/" + getattr(lint, name).as_posix() == match.group(1)


def test_the_kit_files_are_read_from_the_built_bundle(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pkg = tmp_path / "kiro_crew"
    kit_dir = pkg / "static" / "dist" / "vendor" / "widget-kit"
    kit_dir.mkdir(parents=True)
    (kit_dir / "kit.css").write_text(".kc .card{}", encoding="utf-8")
    (kit_dir / "runtime.js").write_text("rt", encoding="utf-8")
    (kit_dir / "lucide-icons.json").write_text(json.dumps({"check": FAKE_ICON}), encoding="utf-8")
    monkeypatch.setattr(lint, "package_dir", lambda: pkg)
    kit = lint.load_kit()
    assert (kit.css, kit.runtime, kit.d3, kit.plot) == (".kc .card{}", "rt", "", "")
    assert kit.icons == {"check": FAKE_ICON}


def test_kit_classes_leave_out_the_generic_names(lint: Any) -> None:
    assert _fake_kit(lint).classes() == ["badge", "callout", "card"]


def test_only_a_kc_root_gets_the_kit_and_only_a_chart_gets_plot(lint: Any, harness: Any) -> None:
    kit = _fake_kit(lint, d3="D3LIB", plot="PLOTLIB")
    plain = lint.page('<div class="card">x</div>', "light", {}, {}, {}, harness, "", "o", kit)
    assert FAKE_KIT_CSS not in plain and "window.KC={}" not in plain
    # Text that only shows the class, as a code sample does, is not a kit root.
    sample = lint.page(
        '<pre>&lt;div class="kc"&gt;</pre>', "light", {}, {}, {}, harness, "", "o", kit
    )
    assert FAKE_KIT_CSS not in sample
    with_kit = lint.page('<div class="kc">x</div>', "light", {}, {}, {}, harness, "", "o", kit)
    assert FAKE_KIT_CSS in with_kit and "window.KC={}" in with_kit
    assert "D3LIB" not in with_kit
    chart = lint.page(
        '<div class="kc"><div id="c"></div></div><script>KC.chart("#c", {})</script>',
        "light",
        {},
        {},
        {},
        harness,
        "",
        "o",
        kit,
    )
    assert chart.index("D3LIB") < chart.index("PLOTLIB") < chart.index("<body")
    # The runtime runs ahead of the body, so the body's scripts can call it.
    assert chart.index("window.KC={}") < chart.index('<div class="kc">')


def test_icons_are_swapped_for_svg_and_unknown_names_are_kept(lint: Any) -> None:
    body = (
        '<span><i data-lucide="check" class="spin lucide-old" title="Done"></i></span>'
        '<i data-lucide="alert-triangle"></i><i data-lucide="check"></i>'
    )
    markup = lint.read_markup(body)
    out, unknown = lint.inline_icons(body, markup, {"check": FAKE_ICON})
    assert unknown == ["alert-triangle"]
    assert out.count("<svg ") == 2 and '<i data-lucide="alert-triangle"></i>' in out
    assert 'class="lucide lucide-check spin"' in out
    assert 'data-lucide="check"' in out
    assert "<title>Done</title>" in out and 'role="img"' in out
    assert 'aria-hidden="true"' in out  # the untitled one
    assert '<path d="M20 6 9 17l-5-5"></path>' in out


@pytest.mark.usefixtures("drawable")
def test_only_unresolved_icons_created_by_script_are_faults(
    lint: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: _fake_kit(lint))
    body = """<i data-lucide="check"></i><i data-lucide="not-an-icon"></i>
<script>
const selected = document.querySelector('[data-lucide="check"]');
selected.setAttribute('aria-label', 'Done');
const unused = '<i data-lucide="play"></i>';
const holder = document.createElement('div'); document.body.appendChild(holder);
holder.innerHTML = '<i data-lucide="check"></i>';
const other = document.createElement('i'); other.setAttribute('data-lucide', 'play');
document.body.appendChild(other);
</script>"""
    items = lint.lint(body)
    assert sorted(i["text"] for i in items if i["kind"] == "icon-from-script") == ["check", "play"]
    assert [i["text"] for i in items if i["kind"] == "unknown-icon"] == ["not-an-icon"]
    selected_only = body[: body.index("const holder")] + "</script>"
    assert not [i for i in lint.lint(selected_only) if i["kind"] == "icon-from-script"]


@pytest.mark.usefixtures("drawable")
def test_script_and_policy_faults_are_reported_with_the_files_line(
    lint: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: lint.Kit())
    body = "<p>x</p>\n<script>\nnope()\n</script>\n<script>new Function('return 1')()</script>"
    items = lint.lint(body, line_offset=4)
    [thrown] = [i for i in items if i["kind"] == "script-error" and "nope" in i["text"]]
    assert "(line 7)" in thrown["detail"]
    assert [i["text"] for i in items if i["kind"] == "csp-refused"] == ["eval"]


@pytest.mark.usefixtures("drawable")
def test_a_cdn_script_that_does_not_load_is_a_fault(
    lint: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: lint.Kit())
    src = "https://cdn.jsdelivr.net/npm/chart.js"
    items = lint.lint(f'<script src="{src}"></script><p>x</p>')
    [item] = [i for i in items if i["kind"] == "script-error"]
    assert item["text"] == src and "did not load" in item["detail"]


@pytest.mark.usefixtures("drawable")
def test_an_element_wider_than_the_frame_is_named_once_and_a_scroller_is_not(
    lint: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: lint.Kit())
    body = (
        '<div class="row-wide" style="width:1000px"><span>inside</span></div>'
        '<div style="overflow-x:auto"><div style="width:1000px">scrolls</div></div>'
    )
    wide = [i for i in lint.lint(body) if i["kind"] == "wider-than-frame"]
    assert [i["text"] for i in wide] == ["div.row-wide inside"]
    assert "800px frame" in wide[0]["detail"]


@pytest.mark.usefixtures("drawable")
def test_kit_classes_outside_a_kc_root_are_a_fault(
    lint: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: _fake_kit(lint))
    outside = lint.lint('<div class="card"><span class="badge">ok</span></div>')
    assert [i["text"] for i in outside if i["kind"] == "no-kc-root"] == ["card badge"]
    inside = lint.lint(
        '<div class="kc"><div class="card"><span class="badge">ok</span></div></div>'
    )
    assert not [i for i in inside if i["kind"] == "no-kc-root"]
    # A widget that styles its own .card and .badge is not using the kit.
    own = lint.lint(
        '<style>.card{padding:4px}.badge{color:var(--ok)}</style><div class="card"><span class="badge">ok</span></div>'
    )
    assert not [i for i in own if i["kind"] == "no-kc-root"]


@pytest.mark.usefixtures("drawable")
def test_an_unknown_icon_is_a_fault_and_shots_are_saved(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: _fake_kit(lint))
    items = lint.lint('<i data-lucide="check"></i><i data-lucide="loader-2"></i>', shots=tmp_path)
    assert [i["text"] for i in items if i["kind"] == "unknown-icon"] == ["loader-2"]
    for name in ("light.png", "dark.png", "390.png"):
        assert (tmp_path / name).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.usefixtures("drawable")
def test_an_svg_drawn_with_overflow_visible_cuts_nothing_off(lint: Any) -> None:
    """A Plot chart lets its end tick labels run past its viewBox on purpose."""
    body = (
        '<svg viewBox="0 0 200 60" width="200" height="60" style="overflow:visible;margin:0 40px">'
        '<text x="-20" y="30" font-size="14" fill="var(--text)">Dec 1</text></svg>'
    )
    assert not [i for i in lint.lint(body) if i["kind"] == "past-viewbox"]


@pytest.mark.usefixtures("drawable")
def test_a_disabled_controls_faint_label_is_not_low_contrast(lint: Any) -> None:
    body = '<button disabled style="opacity:.3;color:var(--text);background:none;border:0">Back</button>'
    assert not [i for i in lint.lint(body) if i["kind"] == "low-contrast-dark"]


def test_template_contents_do_not_activate_the_kit_but_their_icons_are_inlined(
    lint: Any, harness: Any
) -> None:
    body = '<template><template><div class="kc"><i data-lucide="check"></i></div></template></template>'
    markup = lint.read_markup(body)
    assert not lint.uses_kit(markup)
    drawn, unknown = lint.inline_icons(body, markup, {"check": FAKE_ICON})
    assert "<svg " in drawn and unknown == []
    assert FAKE_KIT_CSS not in lint.page(
        drawn, "light", {}, {}, {}, harness, "", "o", _fake_kit(lint)
    )
    assert lint.uses_kit(lint.read_markup(body + '<div class="kc"></div>'))
    assert lint.uses_kit(lint.read_markup('<template class="kc"></template>'))


def test_icon_replacement_preserves_unicode_label_and_source_lines(lint: Any) -> None:
    body = 'Label\u2028still here\r\n<i\n data-lucide="check"\n>\n</i>\n<script>nope()</script>'
    drawn, unknown = lint.inline_icons(body, lint.read_markup(body), {"check": FAKE_ICON})
    assert drawn.startswith("Label\u2028still here\r\n<svg ")
    assert unknown == []
    assert drawn.count("\n") == body.count("\n")
    assert drawn[: drawn.index("<script>")].count("\n") == 5
    encoded = '<i data-lucide="check" title="First&#10;Second"></i>\n<script>nope()</script>'
    drawn, _ = lint.inline_icons(encoded, lint.read_markup(encoded), {"check": FAKE_ICON})
    assert drawn.count("\n") == encoded.count("\n")
    assert "<title>First&#10;Second</title>" in drawn


@pytest.mark.usefixtures("drawable")
@pytest.mark.parametrize(
    "icon", ['<i\n data-lucide="check"\n>\n</i>', '<span\n data-lucide="check"\n\n/>']
)
def test_multiline_icon_has_no_visible_newlines_and_keeps_script_error_line(
    lint: Any, monkeypatch: pytest.MonkeyPatch, icon: str
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: _fake_kit(lint))
    body = f'<div style="white-space:pre-wrap">{icon}Done</div>\n<script>nope()</script>'
    drawn, unknown = lint.inline_icons(body, lint.read_markup(body), {"check": FAKE_ICON})
    assert unknown == []
    start_tag = re.search(r"<svg\s[^>]*>", drawn)
    assert start_tag is not None
    assert start_tag.group().count("\n") == icon.count("\n")
    assert "</svg>Done</div>\n<script>" in drawn
    assert drawn.count("\n") == body.count("\n")
    [item] = [i for i in lint.lint(body, line_offset=4) if i["kind"] == "script-error"]
    assert "(line 9)" in item["detail"]


@pytest.mark.usefixtures("drawable")
def test_broken_embedded_image_is_a_resource_error(lint: Any) -> None:
    items = lint.lint('<img src="data:image/png;base64,YmFk" alt="Broken picture">')
    [item] = [i for i in items if i["kind"] == "resource-error"]
    assert "img resource did not load" in item["detail"]
    assert not [i for i in items if i["kind"] == "script-error"]


@pytest.mark.usefixtures("drawable")
def test_plot_gridlines_are_not_connectors_but_diagram_lines_are(lint: Any) -> None:
    body = """<svg width="300" height="150" viewBox="0 0 300 150">
<g aria-label="y-grid"><line x1="0" x2="300" y1="60" y2="60" stroke="var(--text)"/></g>
<g aria-label="x-grid"><path d="M140,0V150" fill="none" stroke="var(--text)"/></g>
<rect x="100" y="40" width="80" height="50" fill="var(--card)"/>
<text x="105" y="70" fill="var(--text)">Bar</text></svg>"""
    assert not [i for i in lint.lint(body) if i["kind"] == "arrow-through-box"]
    diagram = body.replace('aria-label="y-grid"', 'aria-label="arrows"')
    assert [i["text"] for i in lint.lint(diagram) if i["kind"] == "arrow-through-box"] == ["Bar"]


@pytest.mark.usefixtures("drawable")
def test_oklab_kit_text_surfaces_and_alpha_are_measured(
    lint: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    css = (ROOT / "website/src/lib/widgetKit.css").read_text(encoding="utf-8")
    monkeypatch.setattr(lint, "load_kit", lambda: _fake_kit(lint, css=css))
    body = """<div class="kc"><div class="card">
<p class="muted" style="opacity:.2">Faint muted label</p>
<p style="color:color(srgb 1 1 1 / .1)">Faint alpha label</p>
<div style="background:oklab(1 0 0)"><p style="color:oklab(.95 0 0)">White on white</p></div>
<div style="background:oklab(1 0 0 / .1)"><p style="color:white">Transparent surface</p></div>
</div></div>"""
    low = _kinds(lint.lint(body)).get("low-contrast-dark", [])
    assert {"Faint muted label", "Faint alpha label", "White on white"} <= set(low)
    assert "Transparent surface" not in low


def test_chart_palettes_are_installed_before_each_render(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = json.loads(widget_palettes.COPY.read_text(encoding="utf-8"))
    renders: list[tuple[dict[str, str], dict[str, dict[str, str]]]] = []
    real_page = lint.page

    def page(*args: Any, **kwargs: Any) -> str:
        if args[3].get("contrast"):
            renders.append((args[2], args[4]))
        return real_page(*args, **kwargs)

    class Browser:
        def measure(self, *_: Any, **__: Any) -> list[dict[str, Any]]:
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(lint, "page", page)
    monkeypatch.setattr(lint, "open_browser", lambda _: Browser())
    lint.lint('<div class="kc"><script>KC.chart("#chart", {})</script></div>')
    assert len(renders) == len(data["dark"])
    for theme, palettes in renders:
        assert len(palettes) == 1
        assert next(iter(palettes.values())) == theme
    assert {name for _, palettes in renders for name in palettes} == set(data["dark"])


def test_screenshot_write_failure_keeps_findings_and_only_reports_saved_paths(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    browser = lint.Browser.__new__(lint.Browser)
    findings = [{"kind": "script-error", "text": "bad", "detail": "a script threw"}]
    calls: list[str] = []

    def call(method: str, params: Any = None, *_: Any) -> dict[str, Any]:
        calls.append(method)
        if method == "Target.createTarget":
            return {"targetId": "target"}
        if method == "Target.attachToTarget":
            return {"sessionId": "session"}
        if method == "Runtime.evaluate":
            expr = params["expression"]
            value: Any = True if expr.startswith("typeof") else 900
            if "textContent" in expr:
                value = json.dumps(findings)
            return {"result": {"value": value}}
        return {"data": "cG5n"}

    monkeypatch.setattr(browser, "call", call)
    denied = tmp_path / "denied.png"
    saved = tmp_path / "saved.png"
    real_write = Path.write_bytes

    def write(path: Path, data: bytes) -> int:
        if path == denied:
            raise PermissionError("test denies this screenshot")
        return real_write(path, data)

    monkeypatch.setattr(Path, "write_bytes", write)
    assert browser.measure("file:///fixture.html", 800, "out", denied) == findings
    assert browser.measure("file:///fixture.html", 800, "out", saved) == findings
    err = capsys.readouterr().err
    assert f"cannot save screenshot {denied}" in err
    assert f"screenshot: {denied}" not in err
    assert f"screenshot: {saved}" in err
    assert calls.count("Target.closeTarget") == 2


def test_screenshot_directory_failure_does_not_prevent_json_report(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = tmp_path / "body.html"
    body.write_text("<p>x</p>", encoding="utf-8")
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("occupied", encoding="utf-8")
    seen: list[Any] = []

    def fake_lint(_: str, **kwargs: Any) -> list[dict[str, Any]]:
        seen.append(kwargs["shots"])
        return [{"kind": "script-error", "text": "bad"}]

    monkeypatch.setattr(lint, "lint", fake_lint)
    assert lint.main([str(body), "--shots", str(blocked)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == [{"kind": "script-error", "text": "bad"}]
    assert seen == [None]
    assert "cannot make screenshot directory" in captured.err
    assert "screenshot:" not in captured.err


@pytest.mark.usefixtures("drawable")
def test_explainer_svg_minimum_is_readable_at_phone_width(lint: Any) -> None:
    text = (SKILL / "references/explainers.md").read_text(encoding="utf-8")
    minimum = re.search(r"at least (\d+)-unit text", text)
    assert minimum
    body = f"""<svg viewBox="0 0 700 100" width="100%">
<text x="20" y="40" font-size="{minimum[1]}" fill="var(--text)">Readable label</text></svg>"""
    assert not [i for i in lint.lint(body) if i["kind"] == "tiny-text-390"]


# Plot's boundary is the options object; the real KC runtime owns bind and palette resolution.
PLOT_OPTIONS_PROBE = """window.Plot = {
  barY: (data, options) => ({data, options}),
  text: (data, options) => ({data, options}),
  plot: options => {
    window.lastPlotOptions = options;
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 300 80'); svg.style.width = '300px';
    for (const mark of options.marks || []) {
      const label = document.createElementNS(svg.namespaceURI, 'text');
      label.setAttribute('x', '20'); label.setAttribute('y', '40');
      label.setAttribute('font-size', '16'); label.setAttribute('fill', mark.options.fill);
      label.textContent = mark.data[0].label || 'Cost'; svg.appendChild(label);
    }
    return svg;
  }
};"""


def _runtime_kit(lint: Any) -> Any:
    lib = ROOT / "website/src/lib"
    return _fake_kit(
        lint,
        css=(lib / "widgetKit.css").read_text(encoding="utf-8"),
        runtime=(lib / "widgetKitRuntime.js").read_text(encoding="utf-8"),
        d3="window.d3 = {}",
        plot=PLOT_OPTIONS_PROBE,
    )


@pytest.mark.usefixtures("drawable")
def test_pricing_example_runs_initially_and_updates_both_controls(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(lint, "load_kit", lambda: _runtime_kit(lint))
    # Binding semantics do not depend on palette; the palette tests cover all draws.
    monkeypatch.setattr(lint, "PASSES", (("light", 800, {"geom": True}, "light.png"),))
    text = (SKILL / "references/interactive.md").read_text(encoding="utf-8")
    section = text.split("## Controls driving a chart", 1)[1]
    body = section.split("```html\n", 1)[1].split("```", 1)[0]
    body += """<script>
function check(expected) {
  if (document.getElementById('cost').textContent !== '$' + expected.toLocaleString())
    throw Error('wrong displayed price');
  const mark = window.lastPlotOptions.marks[0];
  if (!mark || mark.data[0].cost !== expected || mark.options.y !== 'cost')
    throw Error('wrong chart price');
}
check(2500);
const users = document.querySelector('[name="users"]'); users.value = '1000';
users.dispatchEvent(new Event('input')); check(5000);
const plan = document.querySelector('[name="plan"]'); plan.value = 'team';
plan.dispatchEvent(new Event('change')); check(8000);
</script>"""
    assert not [i for i in lint.lint(body) if i["kind"] == "script-error"]


@pytest.mark.usefixtures("drawable")
def test_chart_status_labels_use_the_palette_the_chart_was_drawn_in(
    lint: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = json.loads(widget_palettes.COPY.read_text(encoding="utf-8"))
    data["dark"] = {name: data["dark"][name] for name in (data["default"], "nord")}
    palettes = tmp_path / "palettes.json"
    palettes.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(lint, "PALETTES", palettes)
    monkeypatch.setattr(lint, "load_kit", lambda: _runtime_kit(lint))
    body = """<div class="kc"><div id="chart" style="background:var(--card)"></div></div>
<script>KC.chart('#chart', (Plot, t) => ({marks: [
Plot.text([{label: 'Healthy chart label'}], {text: 'label', fill: t.ok})]}))</script>"""
    items = lint.lint(body)
    assert not [i for i in items if i["kind"] in {"low-contrast-dark", "script-error"}]
