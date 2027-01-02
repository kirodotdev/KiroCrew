"""``ledger_wake.delivered_seq`` reads the rate file as ``already_woke`` does.

With the runtime fabric on, both go through the shared parse memo, so a probe tick
that asks for several items re-parses an unchanged file once. Off, ``delivered_seq``
is main's read and never imports ``ledger_wake_fabric``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from kiro_crew import ledger_wake as lw
from kiro_crew.testing.wait import default_timeout

CONDUCTOR = "chat-conductor"
ITEM = "it_abcd1234"
OTHER_ITEM = "it_beef5678"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


def _plant(entries: dict) -> None:
    path = lw._rate_path(CONDUCTOR)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries), encoding="utf-8")


def _other_writer_replaces(text: str) -> None:
    path = lw._rate_path(CONDUCTOR)
    other = path.with_name("other-writer.tmp")
    other.write_text(text, encoding="utf-8")
    os.replace(other, path)  # rename-ok: stands in for another process writing the file


@pytest.mark.usefixtures("runtime_fabric_on")
class TestDeliveredSeqOn:
    def test_two_reads_of_an_unchanged_file_parse_it_once(self, monkeypatch):
        _plant({ITEM: {"delivered": {"w": 7}}, OTHER_ITEM: {"delivered": {"w": 3}}})
        calls = []
        real = lw.json.loads

        def loads(text, *args, **kwargs):
            calls.append(len(text))
            return real(text, *args, **kwargs)

        monkeypatch.setattr(lw.json, "loads", loads)
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 7
        assert lw.delivered_seq(CONDUCTOR, OTHER_ITEM, watcher="w") == 3
        assert len(calls) == 1

    def test_a_wake_noted_in_this_process_is_read_at_once(self):
        assert lw.note_wake(CONDUCTOR, ITEM, watcher="w", delivered=4, now=1000.0)
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 4
        assert lw.note_wake(CONDUCTOR, ITEM, watcher="w", delivered=9, now=1001.0)
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 9

    def test_a_rewrite_by_another_writer_is_read(self):
        assert lw.note_wake(CONDUCTOR, ITEM, watcher="w", delivered=4, now=1000.0)
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 4
        _other_writer_replaces(json.dumps({ITEM: {"delivered": {"w": 12345}}}))
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 12345


@pytest.mark.usefixtures("_runtime_fabric_off")
class TestDeliveredSeqOff:
    """Main's read, held off even when a run forces the switch on for every test."""

    @pytest.fixture(autouse=True)
    def _switch_off(self, _floor_monkeypatch):
        _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    def test_no_file_reads_zero(self):
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 0

    def test_a_damaged_file_reads_zero(self):
        path = lw._rate_path(CONDUCTOR)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 0

    def test_a_file_past_main_s_bound_reads_zero(self, monkeypatch):
        _plant({ITEM: {"delivered": {"w": 7}}})
        monkeypatch.setattr(lw, "_MAX_RATE_BYTES", 4)
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 0

    def test_a_valid_entry_is_read(self):
        _plant({ITEM: {"delivered": {"w": 7}}})
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 7
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="other") == 0
        assert lw.delivered_seq(CONDUCTOR, OTHER_ITEM, watcher="w") == 0

    @pytest.mark.parametrize("value", [True, -1, "7", 1.5, None])
    def test_a_bool_negative_or_non_int_value_reads_zero(self, value):
        _plant({ITEM: {"delivered": {"w": value}}})
        assert lw.delivered_seq(CONDUCTOR, ITEM, watcher="w") == 0

    @pytest.mark.xdist_group(name="subprocess_spawn")
    def test_off_never_imports_the_fabric_module(self, tmp_path):
        _plant({ITEM: {"delivered": {"w": 7}}})
        code = (
            "import sys\n"
            "from kiro_crew import ledger_wake as lw\n"
            f"assert lw.delivered_seq({CONDUCTOR!r}, {ITEM!r}, watcher='w') == 7\n"
            "assert 'kiro_crew.ledger_wake_fabric' not in sys.modules\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_RUNTIME_FABRIC"}
        env["KIROCREW_HOME"] = str(tmp_path / "home")
        done = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
        assert done.returncode == 0, done.stderr
