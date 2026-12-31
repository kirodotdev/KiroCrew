"""Regression coverage for the standalone widget palette migration."""

from pathlib import Path

import pytest
from publish_sync_helpers import (  # noqa: F401 -- fixtures are requested by name
    fake_client_fixture,
    store_fixture,
    wire,
)

from kiro_crew import publish_sync


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return sum(channel * weight for channel, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def test_standalone_accent_text_meets_wcag_aa():
    palette = publish_sync._STANDALONE_THEME_VARS
    foreground = _luminance(palette["--accent-fg"])
    background = _luminance(palette["--accent"])
    contrast = (max(foreground, background) + 0.05) / (min(foreground, background) + 0.05)
    assert contrast >= 4.5, f"Standalone accent text contrast is {contrast:.2f}:1"
    document = publish_sync.wrap_widget_html("<p>Palette</p>")
    assert f"--accent-fg:{palette['--accent-fg']}" in document


@pytest.mark.asyncio
async def test_revision_three_widget_rewraps_without_content_change(
    store, fake_client, monkeypatch
):
    content = "<p>Unchanged widget</p>"
    store.create(name="Widget", content=content, kind="widget", slug="w")
    await publish_sync.publish("w")
    publication = store.get("w").publication
    publication.wrapper_revision = 3
    store.set_publication("w", publication)
    fake_client.calls.clear()

    documents = []
    original_push = fake_client.push_version

    async def capture_push(**kwargs):
        documents.append(Path(kwargs["file_path"]).read_text(encoding="utf-8"))
        return await original_push(**kwargs)

    monkeypatch.setattr(fake_client, "push_version", capture_push)
    await publish_sync.push_version(store.get("w"))

    assert len(fake_client.called("upload_version")) == 1
    assert "--accent-fg:#000000" in documents[0]
    assert publish_sync.unwrap_widget_html(documents[0]) == content
    artifact = store.get("w")
    assert artifact.version == artifact.publication.last_synced_kirocrew_version == 1
    assert artifact.publication.wrapper_revision == publish_sync.WRAPPER_REVISION > 3

    await publish_sync.push_version(artifact)
    assert len(fake_client.called("upload_version")) == 1
