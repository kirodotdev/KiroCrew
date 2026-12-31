"""Cross-platform regression tests for wheel manifest field validation."""

from __future__ import annotations

import pytest
from wheel_engine_helpers import _ARTIFACT_BASE, _manifest, _raw

from kiro_crew.platform.wheel_engine import WheelUpdateError, parse_and_validate_manifest


class TestWheelManifestTrailingNewline:
    def test_valid_sha256_and_pub_date_pass(self) -> None:
        payload, _, _ = parse_and_validate_manifest(
            _raw(_manifest()), channel="stable", artifact_base=_ARTIFACT_BASE
        )
        assert payload["sha256"] == "a" * 64
        assert payload["pub_date"] == "2026-01-01T00:00:00Z"

    @pytest.mark.parametrize(
        "mutation",
        [
            {"sha256": ("a" * 64) + "\n"},
            {"pub_date": "2026-01-01T00:00:00Z\n"},
        ],
    )
    def test_trailing_newline_in_sha256_or_pub_date_refused(
        self, mutation: dict[str, object]
    ) -> None:
        with pytest.raises(WheelUpdateError):
            parse_and_validate_manifest(
                _raw(_manifest(**mutation)), channel="stable", artifact_base=_ARTIFACT_BASE
            )
