"""Guide location ids and label keys are judged whole.

The guide catalog's id patterns end in ``$``, which also matches just before a
final newline, so every check of one uses ``fullmatch``: an id a tab reports or
an agent names that ends in a newline is refused as malformed.
"""

from __future__ import annotations

import pytest

from kiro_crew import guide_catalog
from kiro_crew.guide_catalog import GuideCatalogError

NEWLINE = chr(10)


def test_a_found_report_with_well_formed_ids_is_kept() -> None:
    report = {"result": "found", "count": 1, "location_id": "chat.x", "label_key": "chat.x"}
    assert guide_catalog.clean_find_report(report) == report


@pytest.mark.parametrize("field", ["location_id", "label_key"])
def test_a_found_report_whose_id_ends_in_a_newline_is_refused(field: str) -> None:
    report = {"result": "found", "count": 1, field: "chat.x" + NEWLINE}
    with pytest.raises(GuideCatalogError) as caught:
        guide_catalog.clean_find_report(report)
    assert caught.value.code == "invalid_find"


def test_a_ui_find_location_id_with_a_trailing_newline_is_malformed_not_unknown() -> None:
    location_id = sorted(guide_catalog.ui_find_location_ids())[0]
    params, _ = guide_catalog._validate_ui_find({"label": "x", "location_id": location_id})
    assert params["location_id"] == location_id
    with pytest.raises(GuideCatalogError) as caught:
        guide_catalog._validate_ui_find({"label": "x", "location_id": location_id + NEWLINE})
    assert caught.value.code == "invalid_params"
