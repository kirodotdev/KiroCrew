"""A session id and a trash batch id are judged whole: a trailing newline is no part of one.

``_UNIT_ID_RE`` ends in ``$``, which also matches just before a final newline, so
every check of it uses ``fullmatch``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from session_storage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _NOW,
    _cli_half,
    _index,
    stores_fixture,
)

from kiro_crew import session_storage
from kiro_crew.session_storage import SessionStorageError

NEWLINE = chr(10)


def test_a_session_id_with_a_trailing_newline_is_refused(stores: tuple[Path, Path]) -> None:
    _crew_home, kiro_home = stores
    _cli_half(kiro_home, "aaaa1111", log_bytes=8, age_days=40)
    with pytest.raises(SessionStorageError, match="not a valid session id"):
        session_storage.move_to_trash(
            ["aaaa1111" + NEWLINE], reason="manual", index=_index(), now=_NOW
        )
    assert (kiro_home / "sessions" / "cli" / "aaaa1111.jsonl").is_file()


def test_a_batch_id_with_a_trailing_newline_is_refused(stores: tuple[Path, Path]) -> None:
    _crew_home, kiro_home = stores
    _cli_half(kiro_home, "aaaa1111", log_bytes=8, age_days=40)
    batch = session_storage.move_to_trash(["aaaa1111"], reason="manual", index=_index(), now=_NOW)
    with pytest.raises(SessionStorageError, match="not a valid batch id"):
        session_storage.restore(batch.batch_id + NEWLINE)
    assert [b.batch_id for b in session_storage.list_trash()] == [batch.batch_id]
