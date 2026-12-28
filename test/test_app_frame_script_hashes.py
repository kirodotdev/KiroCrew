"""The ``script-src`` hashes an app frame's srcdoc fallback needs (``apps/frame_script_hashes.py``).

Pinned here: one hash per registered point for the frame document's own module, one
per enabled app's frame entry for the module the runtime runs inline, both over the
exact text the browser runs; the app hashes follow an update, a disable, an uninstall
and every republication of the frame origins (the reconciler tick among them), and an
entry the UI route refuses to serve gets none.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from kiro_crew.apps import app_frame as lp
from kiro_crew.apps import frame_script_hashes as fsh
from kiro_crew.apps.frame_sources import last_scan_published, refresh_frame_sources
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    app_dir,
    disable_app,
    enable_app,
    install_app,
    uninstall_app,
    update_app,
)

APP = "cards-app"
V1 = (
    "export function activate() { return { show() {} } }\nglobalThis.kirocrew?.register(activate)\n"
)
V2 = "export function activate() { return { show() { /* v2 */ } } }\n"


@pytest.fixture
def app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    return home


def _source(tmp_path: Path, sub: str, version: str, module: str) -> Path:
    src = tmp_path / sub / APP
    (src / "ui" / "dist").mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Cards",
        "description": "link preview cards",
        "author": "tester",
        "contributes": {
            "linkPreviews": [
                {"id": "cards", "entry": "dist/lp.mjs", "hosts": ["probe.example.com"]}
            ]
        },
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    # Bytes, not text: Windows would write CRLF, and the hash is over the bytes served.
    (src / "ui" / "dist" / "lp.mjs").write_bytes(module.encode("utf-8"))
    return src


def _published() -> list[str]:
    return fsh.frame_script_src_extra().split()


def test_a_bootstrap_hash_is_over_the_module_text_the_frame_document_carries() -> None:
    nonce = "N0123456789"
    for point in lp._POINTS.values():
        doc = lp._frame_html(APP, "dist/lp.mjs", nonce, point.script, srcdoc=True)
        found = re.search(rf'<script type="module" nonce="{nonce}">(.*)</script>', doc, re.S)
        assert found is not None
        assert found.group(1) == lp.frame_module_text(point.script)
        # The dashboard rewrites SRCDOC_SELF before it sets srcdoc; the module must not
        # carry it, or the text the browser hashes would differ from this one.
        assert lp.SRCDOC_SELF not in found.group(1)
        # The HTML parser turns CR and CRLF into LF inside a script, so neither appears.
        assert "\r" not in found.group(1)
    assert fsh.bootstrap_hashes() == sorted(
        {fsh.script_hash(lp.frame_module_text(p.script)) for p in lp._POINTS.values()}
    )


def test_the_runtime_spells_the_suffix_the_hash_is_computed_with() -> None:
    js_literal = "'" + lp.INLINE_MODULE_SUFFIX.replace("\n", "\\n") + "'"
    assert f"s.textContent = code + {js_literal};" in lp._RUNTIME


def test_the_served_text_drops_a_byte_order_mark_as_response_text_does() -> None:
    assert fsh.served_text(b"\xef\xbb\xbfexport {}") == "export {}"
    assert fsh.script_hash("a") == "'sha256-ypeBEsobvcr6wjGzmiPcTaeG7/gUfE5yuYB3ha/uSLs='"


def test_an_app_module_hash_is_over_its_inline_text_and_follows_its_bytes() -> None:
    v1 = fsh.app_module_hash(V1.encode("utf-8"))
    assert v1 == fsh.script_hash(V1 + lp.INLINE_MODULE_SUFFIX)
    # A byte order mark the browser drops does not change the hash.
    assert fsh.app_module_hash(b"\xef\xbb\xbf" + V1.encode("utf-8")) == v1
    assert fsh.app_module_hash(V2.encode("utf-8")) != v1


def test_an_enabled_apps_entry_is_published_and_follows_its_updates(
    app_home: Path, tmp_path: Path
) -> None:
    assert install_app(_source(tmp_path, "v1", "1.0.0", V1)).ok
    assert enable_app(APP).ok
    v1 = fsh.app_module_hash(V1.encode("utf-8"))
    v2 = fsh.app_module_hash(V2.encode("utf-8"))
    # Every bootstrap hash is published, beside the app's entry.
    assert set(fsh.bootstrap_hashes()) <= set(_published())
    assert v1 in _published()

    assert update_app(_source(tmp_path, "v2", "2.0.0", V2)).ok
    assert v2 in _published()
    assert v1 not in _published()

    assert disable_app(APP).ok
    # No app frame is left, so no hash is either.
    assert _published() == []

    assert enable_app(APP).ok
    assert v2 in _published()
    assert uninstall_app(APP).ok
    assert v2 not in _published()


def test_an_entry_edited_in_place_is_picked_up_on_the_next_republication(
    app_home: Path, tmp_path: Path
) -> None:
    """A dev-mode edit reaches no lifecycle call; the reconciler tick republishes the
    frame origins, and with them the hashes."""
    assert install_app(_source(tmp_path, "v1", "1.0.0", V1)).ok
    assert enable_app(APP).ok
    (app_dir(APP) / "ui" / "dist" / "lp.mjs").write_bytes(V2.encode("utf-8"))
    refresh_frame_sources()
    assert fsh.app_module_hash(V2.encode("utf-8")) in _published()
    assert fsh.app_module_hash(V1.encode("utf-8")) not in _published()


def test_an_app_frame_with_no_frame_origin_is_marked_for_a_staged_start(
    app_home: Path, tmp_path: Path
) -> None:
    """A staged start's page names no hash, so it waits for a scan when one would."""
    assert install_app(_source(tmp_path, "v1", "1.0.0", V1)).ok
    assert enable_app(APP).ok
    refresh_frame_sources()
    assert last_scan_published()


def test_the_frame_origin_refresh_republishes_the_hashes_even_when_its_own_scan_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import frame_sources

    def broken() -> list[str]:
        raise RuntimeError("scan failed")

    calls: list[int] = []
    monkeypatch.setattr(frame_sources, "_scan", broken)
    monkeypatch.setattr(fsh, "refresh_frame_script_hashes", lambda: calls.append(1) or "")
    assert refresh_frame_sources() == ""
    assert calls == [1]


def test_an_entry_the_ui_route_will_not_serve_gets_no_hash(app_home: Path, tmp_path: Path) -> None:
    assert install_app(_source(tmp_path, "v1", "1.0.0", V1)).ok
    assert enable_app(APP).ok
    (app_dir(APP) / "ui" / "dist" / "lp.mjs").unlink()
    fsh.refresh_frame_script_hashes()
    assert _published() == []


def test_a_failed_scan_publishes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> list[str]:
        raise RuntimeError("scan failed")

    monkeypatch.setattr(fsh, "_scan", broken)
    assert fsh.refresh_frame_script_hashes() == ""
    assert fsh.frame_script_src_extra() == ""
