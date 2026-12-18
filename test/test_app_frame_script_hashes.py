"""The ``script-src`` hashes an app frame's srcdoc fallback needs (``apps/frame_script_hashes.py``).

Pinned here: one hash per registered point for the frame document's own module, and an
app module's hash over the inline text the runtime runs from its served bytes, both
over the exact text the browser runs.
"""

from __future__ import annotations

import re

from kiro_crew.apps import app_frame as lp
from kiro_crew.apps import frame_script_hashes as fsh

APP = "cards-app"
V1 = (
    "export function activate() { return { show() {} } }\nglobalThis.kirocrew?.register(activate)\n"
)
V2 = "export function activate() { return { show() { /* v2 */ } } }\n"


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
