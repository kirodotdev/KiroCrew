"""An ad-hoc whole-gateway YOLO arm against an Off that lands while it runs.

Split out of ``test_chat_yolo.py`` to keep it under its line cap; it shares that
file's ``home`` fixture.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_chat_yolo import home  # noqa: F401 -- the shared fixture

from kiro_crew import kept_grants, kept_yolo
from kiro_crew import safety_override as so


class TestTheGatewayGrantRecordOrder:
    """An ad-hoc arm is fenced by an Off that lands while it is audited or saved.

    The record is saved before the grant goes live (``test_gateway_yolo_record.py``).
    """

    def test_an_off_while_an_ad_hoc_activation_audits_refuses_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        kept_yolo.restore_at_boot()
        grant = so.safety_override()
        real_log = grant._log_sel
        real_tmp = kept_grants._synced_tmp
        fired: list[bool] = []
        logged: list[str] = []
        written: list[Path] = []

        def _log_then_off(*args, **kwargs):
            logged.append(str(kwargs.get("resources", "")))
            if not fired:
                fired.append(True)
                grant.deactivate("dashboard")  # a newer Off from another surface
            return real_log(*args, **kwargs)

        def _spy_tmp(path: Path, text: str) -> Path:
            written.append(path)
            return real_tmp(path, text)

        monkeypatch.setattr(grant, "_log_sel", _log_then_off)
        monkeypatch.setattr(kept_grants, "_synced_tmp", _spy_tmp)
        assert not grant.activate("dashboard").active
        assert fired
        assert not grant.has_grant()
        # Refused before the record is written, so no crash can leave one to restore.
        assert written == []
        assert kept_grants.read_record(kept_grants.YOLO_RECORD, "yolo") is None
        assert any("reason:off_since_arm" in row for row in logged)
        # The refusal is retryable: the next arm, with no Off during it, goes in.
        assert grant.activate("dashboard").active

    def test_an_overtaken_arm_does_not_cancel_a_fresh_arm_being_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        kept_yolo.restore_at_boot()
        real_tmp = kept_grants._synced_tmp
        stale: list[bool | None] = []

        def _stale_arm_meanwhile(path: Path, text: str) -> Path:
            if not stale:
                # An older arm an Off overtook reaches the save while this one writes.
                stale.append(
                    kept_yolo.commit_grant(
                        "slack",
                        permanent=True,
                        ttl=0,
                        at=0.0,
                        install=lambda: True,
                        fence=lambda: False,
                    )
                )
            return real_tmp(path, text)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _stale_arm_meanwhile)
        fresh = kept_yolo.commit_grant(
            "dashboard", permanent=True, ttl=0, at=0.0, install=lambda: True
        )
        assert stale == [kept_grants.STALE]
        assert fresh is True

    def test_an_off_during_the_save_refuses_the_arm_and_queues_no_sync(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        kept_yolo.restore_at_boot()
        real_tmp = kept_grants._synced_tmp
        off: list[bool] = []
        synced: list[bool] = []

        def _off_while_writing(path: Path, text: str) -> Path:
            off.append(True)  # an Off lands after the arm's first check
            return real_tmp(path, text)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _off_while_writing)
        monkeypatch.setattr(kept_yolo, "request_sync", lambda: synced.append(True))
        result = kept_yolo.commit_grant(
            "dashboard",
            permanent=True,
            ttl=0,
            at=0.0,
            install=lambda: True,
            fence=lambda: not off,
        )
        assert off == [True]
        assert result is kept_grants.STALE
        # A sync would count as a change and cancel a newer arm being saved.
        assert synced == []
        assert kept_grants.read_record(kept_grants.YOLO_RECORD, "yolo") is None

    def test_an_off_before_an_ad_hoc_activation_does_not_refuse_it(
        self, home: Path  # noqa: F811
    ) -> None:
        kept_yolo.restore_at_boot()
        grant = so.safety_override()
        grant.deactivate("dashboard")
        assert grant.activate("dashboard").active

    def test_a_re_arm_of_a_live_grant_is_not_refused(self, home: Path) -> None:  # noqa: F811
        kept_yolo.restore_at_boot()
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        assert grant.activate("dashboard").active
