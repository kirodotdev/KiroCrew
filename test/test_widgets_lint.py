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
    assert "`python3 scripts/lint.py body.html`" in body
    assert "fix exactly those items once" in body
    assert "checked the code, not the pixels" in body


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
