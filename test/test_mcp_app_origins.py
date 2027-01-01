"""The origins a server's apps were given, recorded on render and shown on its row.

The owner is not asked to approve an app's origins, so the MCP Servers page is
where they are visible: each render records what its frame got and what was
dropped, and ``GET /api/mcp`` puts the union for the server on its row.
"""

from __future__ import annotations

import json
import threading

from kiro_crew import mcp_app_origins as store
from kiro_crew.mcp_app_csp import check_app_csp
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _csp(**raw: object):
    return check_app_csp(raw)


def _record(server: str, tool: str, csp) -> bool:
    return store.record_app_origins(server, tool, csp, path=store.store_path())


def test_a_render_is_recorded_and_shown_on_the_servers_row() -> None:
    _record(
        "aws-mcp",
        "visualize",
        _csp(
            connectDomains=["https://api.example.com"],
            resourceDomains=["https://d7u88p52ruaoh.cloudfront.net", "https://*.com"],
        ),
    )
    rows = [{"name": "aws-mcp"}, {"name": "other"}]
    store.annotate_app_origins(rows)
    assert rows[0]["appOrigins"] == {
        "connectDomains": ["https://api.example.com"],
        "resourceDomains": ["https://d7u88p52ruaoh.cloudfront.net"],
        "frameDomains": [],
        "baseUriDomains": [],
        "rejected": [{"field": "resourceDomains", "value": "https://*.com", "reason": "too_broad"}],
        "rejectedOmitted": 0,
    }
    assert "appOrigins" not in rows[1]


def test_a_server_shows_the_union_of_its_tools_and_a_tool_replaces_only_its_own() -> None:
    _record("srv", "a", _csp(connectDomains=["https://a.example"]))
    _record("srv", "b", _csp(connectDomains=["https://b.example"]))
    _record("srv", "a", _csp(connectDomains=["https://a2.example"]))
    origins = store.app_origins("srv")
    assert origins is not None
    assert origins["connectDomains"] == ["https://b.example", "https://a2.example"]


def test_an_app_that_declares_nothing_puts_nothing_on_the_row() -> None:
    _record("srv", "plain", _csp())
    rows = [{"name": "srv"}]
    store.annotate_app_origins(rows)
    assert "appOrigins" not in rows


def test_showing_the_same_app_again_writes_nothing(monkeypatch) -> None:
    csp = _csp(connectDomains=["https://a.example"])
    _record("srv", "a", csp)

    def no_write(*_a, **_k):
        raise AssertionError("an unchanged record was written again")

    monkeypatch.setattr(store, "atomic_write", no_write)
    _record("srv", "a", csp)


def test_a_hand_edited_store_is_checked_before_it_reaches_the_row() -> None:
    # The file is a report a local process can write, so the reader re-checks
    # every source and bounds every string rather than trusting it.
    store.store_path().parent.mkdir(parents=True, exist_ok=True)
    store.store_path().write_text(
        json.dumps(
            {
                "version": 1,
                "servers": {
                    "srv": {
                        "t": {
                            "connectDomains": [
                                "https://ok.example",
                                "https://*.com",
                                "'unsafe-eval'",
                                4,
                            ],
                            "resourceDomains": "https://x.example",
                            "rejected": [{"field": "f", "value": "v" * 999, "reason": "r"}, "junk"],
                        },
                        "u": "junk",
                    }
                },
            }
        )
    )
    origins = store.app_origins("srv")
    assert origins is not None
    assert origins["connectDomains"] == ["https://ok.example"]
    assert origins["resourceDomains"] == []
    assert origins["rejected"] == [{"field": "f", "value": "v" * 120, "reason": "r"}]


def test_a_missing_or_unreadable_store_reads_as_nothing() -> None:
    assert store.app_origins("srv") is None
    store.store_path().parent.mkdir(parents=True, exist_ok=True)
    store.store_path().write_text("{not json")
    assert store.app_origins("srv") is None
    rows = [{"name": "srv", "appOrigins": {"stale": []}}]
    store.annotate_app_origins(rows)
    assert "appOrigins" not in rows[0]


def test_the_store_keeps_the_newest_servers_when_it_is_full() -> None:
    for i in range(store._MAX_SERVERS + 3):
        _record(f"s{i}", "t", _csp(connectDomains=["https://a.example"]))
    servers = json.loads(store.store_path().read_text())["servers"]
    assert len(servers) == store._MAX_SERVERS
    assert "s0" not in servers and f"s{store._MAX_SERVERS + 2}" in servers


def test_two_renders_at_once_both_land() -> None:
    # Two apps shown together each read, change and replace the file; the lock
    # keeps the second from writing over the first.
    barrier = threading.Barrier(8, timeout=FALLBACK_TIMEOUT_SECS)
    errors: list[BaseException] = []

    def render(i: int) -> None:
        try:
            barrier.wait()
            _record(f"s{i}", "t", _csp(connectDomains=[f"https://h{i}.example"]))
        except BaseException as exc:  # surfaced at the test line below
            errors.append(exc)

    threads = [threading.Thread(target=render, args=(i,), daemon=True) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=FALLBACK_TIMEOUT_SECS)
    assert not any(t.is_alive() for t in threads), "a writer never finished"
    assert errors == []
    servers = json.loads(store.store_path().read_text())["servers"]
    assert sorted(servers) == sorted(f"s{i}" for i in range(8))


def test_the_store_never_grows_past_what_its_reader_accepts(monkeypatch) -> None:
    # The reader refuses a file over its cap, so the writer drops the oldest
    # servers rather than write one; the newest stays readable.
    monkeypatch.setattr(store, "_STORE_MAX_BYTES", 4096)
    big = _csp(
        resourceDomains=[f"https://host-{i:02d}-" + "a" * 20 + ".example" for i in range(30)]
    )
    for i in range(6):
        assert _record(f"s{i}", "t", big)
    assert store.store_path().stat().st_size <= 4096
    assert store.app_origins("s5") is not None
    assert store.app_origins("s0") is None


def test_a_store_that_is_not_a_regular_file_reads_as_nothing() -> None:
    # A FIFO in its place must not park the MCP Servers request.
    import os

    if not hasattr(os, "mkfifo"):
        return
    store.store_path().parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(store.store_path())
    assert store.app_origins("srv") is None


def test_a_dropped_entry_is_redacted_before_it_is_stored() -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    _record("srv", "t", _csp(connectDomains=[f"https://api.example.com/?token={secret}"]))
    assert secret not in store.store_path().read_text()
    origins = store.app_origins("srv")
    assert origins is not None and secret not in json.dumps(origins)


def test_recording_reports_whether_the_file_changed() -> None:
    csp = _csp(connectDomains=["https://a.example"])
    assert _record("srv", "t", csp) is True
    assert _record("srv", "t", csp) is False


def test_a_failed_write_never_raises(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise OSError("read-only")

    monkeypatch.setattr(store, "atomic_write", boom)
    assert _record("srv", "t", _csp(connectDomains=["https://a.example"])) is False
    assert store.app_origins("srv") is None


def test_the_mcp_servers_row_pass_puts_the_origins_on_the_row() -> None:
    # GET /api/mcp stamps its rows through the one pass that reads the drop store.
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    _record("srv", "t", _csp(connectDomains=["https://a.example"]))
    rows = [{"name": "srv", "enabled": True}, {"name": "other", "enabled": True}]
    mcp_mod._annotate_agent_drops(rows)
    assert rows[0]["appOrigins"]["connectDomains"] == ["https://a.example"]
    assert "appOrigins" not in rows[1]


def test_a_server_name_and_its_row_alias_find_the_same_record() -> None:
    # A registry `namespace/name` server records under that name while its
    # MCP Servers row is the slash-free alias.
    _record("acme/charts", "draw", _csp(connectDomains=["https://a.example"]))
    rows = [{"name": "acme-charts"}]
    store.annotate_app_origins(rows)
    assert rows[0]["appOrigins"]["connectDomains"] == ["https://a.example"]


def test_an_unreadable_store_is_not_overwritten() -> None:
    # A report that exists but cannot be read must not be replaced by one
    # holding only the newest server: every other record would be lost.
    path = store.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    assert _record("srv", "t", _csp(connectDomains=["https://a.example"])) is False
    assert path.read_text() == "{not json"


def test_a_stored_dropped_entry_is_redacted_again_when_shown(monkeypatch) -> None:
    from kiro_crew.platform import context

    store.store_path().parent.mkdir(parents=True, exist_ok=True)
    store.store_path().write_text(
        json.dumps(
            {
                "version": 1,
                "servers": {
                    "srv": {
                        "t": {
                            "rejected": [
                                {"field": "f", "value": "https://x/?k=EDITIONSECRET", "reason": "r"}
                            ]
                        }
                    }
                },
            }
        )
    )
    monkeypatch.setattr(context, "redact_via_context", lambda t: t.replace("EDITIONSECRET", "[x]"))
    origins = store.app_origins("srv")
    assert origins is not None and "EDITIONSECRET" not in json.dumps(origins)


def test_the_unreadable_store_warning_is_given_in_each_test() -> None:
    # The once-per-process flag is reset for every test (conftest), so this test
    # sees the warning whatever an earlier test on the worker met. Set here to
    # stand in for that earlier test: a leaked flag would silence the warning.
    store._warned_unreadable = True


def test_a_test_starts_with_the_warning_ungiven() -> None:
    # Runs after the test above in this module: the guard put the flag back.
    assert store._warned_unreadable is False


def test_omitted_dropped_entries_are_counted_on_the_row() -> None:
    sources = [f"http://h{i}.example" for i in range(40)]
    _record("srv", "a", _csp(connectDomains=sources))
    _record("srv", "b", _csp(resourceDomains=["https://*.com"]))
    origins = store.app_origins("srv")
    assert origins is not None
    assert len(origins["rejected"]) == 32
    # 41 dropped across the two tools, 32 shown.
    assert origins["rejectedOmitted"] == 41 - 32


def test_the_same_app_shown_by_two_tools_is_not_counted_twice() -> None:
    # Dropped entries are de-duplicated across a server's tools when shown, so
    # the count of those left out is too.
    csp = _csp(connectDomains=[f"http://h{i}.example" for i in range(40)])
    _record("srv", "a", csp)
    _record("srv", "b", csp)
    origins = store.app_origins("srv")
    assert origins is not None and origins["rejectedOmitted"] == 8


def test_reading_the_details_compares_dropped_entries_in_linear_time(monkeypatch) -> None:
    # A server can keep 16 tools of 32 dropped entries each. De-duplicating them
    # must not compare each entry with every earlier one on each page read.
    comparisons = 0

    class CountingEntry(dict):
        def __eq__(self, other: object) -> bool:
            nonlocal comparisons
            comparisons += 1
            return dict.__eq__(self, other)

        __hash__ = None  # type: ignore[assignment]

    real = store._rejected
    monkeypatch.setattr(store, "_rejected", lambda value: [CountingEntry(e) for e in real(value)])
    for t in range(16):
        _record(
            "srv", f"t{t}", _csp(connectDomains=[f"http://t{t}-{i}.example" for i in range(32)])
        )
    origins = store.app_origins("srv")
    assert origins is not None and origins["rejectedOmitted"] == 16 * 32 - 32
    assert comparisons <= 16 * 32, comparisons


def test_a_hand_grown_store_is_read_only_as_far_as_the_writer_grows_it() -> None:
    # The writer keeps the newest 16 tools a server showed; a store edited to hold
    # more is read the same way, so one page read stays bounded.
    store.store_path().parent.mkdir(parents=True, exist_ok=True)
    tools = {f"t{i:02d}": {"connectDomains": [f"https://h{i:02d}.example"]} for i in range(40)}
    store.store_path().write_text(json.dumps({"version": 1, "servers": {"srv": tools}}))
    origins = store.app_origins("srv")
    assert origins is not None
    assert origins["connectDomains"] == [f"https://h{i:02d}.example" for i in range(24, 40)]
