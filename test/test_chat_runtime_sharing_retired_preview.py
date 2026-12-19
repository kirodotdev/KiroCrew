"""The per-harness sharing switches against the retired by-hand preview flag."""

import pytest


@pytest.mark.parametrize("preview,codex", [(None, True), (True, True), (False, True)])
def test_a_harness_switch_applies_whatever_the_retired_preview_holds(preview, codex):
    """A stored codex switch applies, whatever the retired by-hand preview holds."""
    from types import SimpleNamespace

    from kiro_crew.acp.chat_runtime_sharing import chat_runtime_sharing_harness_enabled

    previews = {} if preview is None else {"chat_runtime_sharing": preview}
    cfg = SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews=previews),
        agent=SimpleNamespace(chat_runtime_sharing_harnesses={"codex": True, "kas": True}),
    )
    assert chat_runtime_sharing_harness_enabled(cfg, "codex") is codex
    assert chat_runtime_sharing_harness_enabled(cfg, "kas") is True
