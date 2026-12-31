"""``ui.pages[].frame``: the opt-in work-container frame the host draws around an app page."""

from kiro_crew.apps.manifest_sections import UIPage


def test_frame_defaults_to_none_and_is_not_written():
    page = UIPage.from_dict({"route": "/apps/x", "label": "X"})
    assert page.frame == "none"
    assert "frame" not in page.to_dict()


def test_frame_container_round_trips():
    page = UIPage.from_dict({"route": "/apps/x", "label": "X", "frame": "container"})
    assert page.frame == "container"
    assert page.to_dict()["frame"] == "container"
    assert UIPage.from_dict(page.to_dict()).frame == "container"


def test_any_other_frame_value_reads_as_none():
    for raw in ("Container", "box", None, 1, ["container"]):
        assert UIPage.from_dict({"route": "/apps/x", "label": "X", "frame": raw}).frame == "none"
