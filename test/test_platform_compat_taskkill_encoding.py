"""Windows taskkill error text is decoded in the OEM code page, not UTF-8."""

from __future__ import annotations

import pytest

from kiro_crew import platform_compat as pc
from kiro_crew import platform_compat_kill as pck


def test_taskkill_error_text_is_decoded_in_the_oem_code_page(monkeypatch):
    """Localized taskkill text keeps its letters instead of U+FFFD."""
    monkeypatch.setattr(pck, "_taskkill_encoding", lambda: "cp437", raising=False)
    raw = "ERROR: caf\u00e9 introuvable.".encode("cp437")
    with pytest.raises(ProcessLookupError) as exc:
        pck._raise_taskkill_error(4242, 128, raw)
    assert "caf\u00e9" in str(exc.value)
    assert "\ufffd" not in str(exc.value)


def test_taskkill_encoding_uses_oem_on_windows_and_utf8_elsewhere(monkeypatch):
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    assert pck._taskkill_encoding() == "oem"
    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    assert pck._taskkill_encoding() == "utf-8"


def test_fake_windows_bins_stubs_a_real_codec_for_simulated_taskkill(monkeypatch):
    from platform_compat_helpers import _fake_windows_bins

    monkeypatch.setattr("sys.platform", "linux")
    _fake_windows_bins(monkeypatch)
    assert pck._taskkill_encoding() == "cp437"
    with pytest.raises(ProcessLookupError):
        pck._raise_taskkill_error(4242, 128, b"ERROR: process not found")
