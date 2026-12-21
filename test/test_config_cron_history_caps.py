"""A non-positive cron history cap reads as the field default."""

import pytest

from kiro_crew.config.section_builders import _build_cron_history_config

_DEFAULTS = {
    "cron_summary_cap": 200,
    "cron_trace_cap_kb": 50,
    "cron_max_records_per_job": 100,
    "cron_max_index_records": 2000,
}


@pytest.mark.parametrize("key", sorted(_DEFAULTS))
@pytest.mark.parametrize("bad", [-1, -50])
def test_negative_cap_falls_back_to_the_default(key, bad):
    cfg = _build_cron_history_config({key: bad})
    assert getattr(cfg, key) == _DEFAULTS[key]


def test_a_positive_or_zero_cap_is_kept():
    assert _build_cron_history_config({"cron_trace_cap_kb": 7}).cron_trace_cap_kb == 7
    assert _build_cron_history_config({"cron_max_records_per_job": 0}).cron_max_records_per_job == 0
