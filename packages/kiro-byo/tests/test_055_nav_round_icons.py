"""The 0.5.5 management sidebar keeps rounded icon badges across themes."""
from pathlib import Path
from tests._ui_sources import read_all_ui

CSS = Path(__file__).resolve().parents[1] / "ui" / "styles.mjs"


def test_navigation_icon_badges_survive_flat_style_reset():
    ui = CSS.read_text(encoding="utf-8")
    # The final override must follow the old Quiet Line flat-icon reset.
    flat_reset = ui.index(".ka-root .ka-navbtn .ka-ic{\n  width:20px")
    circled = ui.index("/* Compact navigation pictograms: retain the white circular icon base")
    assert flat_reset < circled
    assert "--ka-nav-icon-base:#fff" in ui[circled:]
    assert "border-radius:50%" in ui[circled:]
    assert "width:24px;height:24px;flex:0 0 24px" in ui[circled:]
    assert "width:15px;height:15px;flex:0 0 15px" in ui[circled:]
    assert "min-height:42px" in ui[circled:]
    assert "width:34px;height:34px" not in ui[circled:]
    assert "width:30px;height:30px" not in ui[circled:]
    assert '.ka-root[data-ka-scheme="dark"]' in ui[circled:]
    assert "@media(forced-colors:active)" in ui[circled:]


def test_navigation_order_and_handlers_unchanged():
    ui = read_all_ui()
    assert "...nav.map(([id,label])=>h('button'" in ui
    assert "onClick:()=>navigate(id)" in ui
    assert "h('span',{className:'ka-ic'},h(NavIcon,{name:id,framed:true}))" in ui


def test_light_sidebar_contrast_covers_optional_mode_entries():
    ui = read_all_ui()
    css = CSS.read_text(encoding="utf-8")
    section = css[css.index('.ka-root:not([data-ka-scheme="dark"]) .ka-side_navwrap .ka-navbtn{'.replace("side_navwrap","side-navwrap")):]
    assert '.ka-root:not([data-ka-scheme="dark"]) .ka-side-navwrap .ka-navbtn{' in section
    assert 'color:color-mix(in srgb,var(--ka-text) 86%,var(--bg))' in section
    assert 'color:color-mix(in srgb,var(--ka-text) 75%,var(--bg))' in section
    assert 'border-color:color-mix(in srgb,var(--ka-accent) 33%,var(--ka-border-soft))' in section
    # Optional links use the same navigation style, not a separate implementation.
    assert "const nav=TAB_META.filter(([id])=>id!=='modes'||hasModes)" in ui
    assert "...(hasRsi?[['rsi','RSI']]:[])" not in ui
    assert "const hasModes=!!status.mode_plugins?.mode_available" in ui
    assert "const hasRsi=!!status.rsi?.enabled" not in ui
