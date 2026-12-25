import json
import time

from kiro_crew.apps.builtins.auto_improvement.spine.ledger import Ledger

GOOD = {"fp": "good", "kind": "bug", "target": "a.py::f", "status": "filed"}


def _write(path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_row_with_non_numeric_ts_does_not_break_known(tmp_path):
    p = tmp_path / "ledger.jsonl"
    _write(p, [dict(GOOD, fp="bad", status="error", ts="yesterday"), GOOD])
    led = Ledger(p)
    assert led.known("bad") is False
    assert led.known("good") is True
    assert led.terminal_targets() == ["a.py::f"]


def test_soft_terminal_row_stamped_far_in_the_future_is_retryable(tmp_path):
    p = tmp_path / "ledger.jsonl"
    _write(p, [dict(GOOD, fp="f", status="error", ts=time.time() + 10**9)])
    assert Ledger(p, retry_cooldown_s=3600).known("f") is False


def test_rows_with_a_non_string_field_are_ignored(tmp_path):
    p = tmp_path / "ledger.jsonl"
    bad = [
        dict(GOOD, fp=["x"]),
        dict(GOOD, fp="k", kind=5),
        dict(GOOD, fp="t1", target=[]),
        dict(GOOD, fp="t2", target=5),
        dict(GOOD, fp="s", status=None),
    ]
    _write(p, bad + [GOOD])
    led = Ledger(p)
    assert led.known("t1") is False
    assert led.known("s") is False
    assert led.known("good") is True
    assert led.terminal_targets() == ["a.py::f"]
