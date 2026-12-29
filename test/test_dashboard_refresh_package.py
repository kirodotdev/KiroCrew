"""A page's refresh scripts live in its package (artifact_store.dashboard_refresh)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew.artifact_store import dashboard_package as pkg
from kiro_crew.artifact_store.model import ArtifactValidationError
from kiro_crew.testing.synthetic_credentials import github_classic

SCRIPT = "def refresh(ctx):\n" '    ctx.crew_log_append("ci", {"state": "green"}, max_age_s=1200)\n'


def _package(refresh: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": pkg.DASHBOARD_KIND,
        "bound_to": "crewmate:ada",
        "model": {
            "types": {"ci": {"type": "object", "source": {"fold": "custom", "path": "latest.ci"}}}
        },
        "view": {"html": "<p>ci</p>"},
        "theme": {"tokens": {}},
    }
    if refresh is not None:
        out["refresh"] = refresh
    return out


def _canon(refresh: Any) -> dict[str, Any]:
    """Through the write gate's checks (policy on), as a save is."""
    return pkg.validate_package(_package(refresh))


def test_a_refresh_entry_is_stored_and_a_script_change_is_a_new_version():
    stored = _canon([{"type": "ci", "every_min": 10, "script": SCRIPT}])
    assert stored["refresh"] == [{"type": "ci", "every_min": 10, "script": SCRIPT}]
    before = pkg.dump_package(stored)
    after = pkg.dump_package(_canon([{"type": "ci", "every_min": 10, "script": SCRIPT + "# v2\n"}]))
    assert pkg.layout_changed(before, after)
    assert not pkg.layout_changed(before, before)


def test_an_empty_list_stores_no_key_and_keeps_the_old_fingerprint():
    assert "refresh" not in _canon([])
    assert not pkg.layout_changed(pkg.dump_package(_canon(None)), pkg.dump_package(_canon([])))


@pytest.mark.parametrize(
    ("entry", "says"),
    [
        ({"type": "c i", "every_min": 10, "script": SCRIPT}, "custom record type"),
        ({"type": "app__ci", "every_min": 10, "script": SCRIPT}, "reserved for app records"),
        ({"type": github_classic(), "every_min": 10, "script": SCRIPT}, "credential"),
        ({"type": "ci", "every_min": 1, "script": SCRIPT}, "every_min"),
        ({"type": "ci", "every_min": True, "script": SCRIPT}, "every_min"),
        ({"type": "ci", "every_min": 10, "script": "def other(ctx):\n    pass\n"}, "def refresh"),
        ({"type": "ci", "every_min": 10, "script": "def refresh(ctx):\n  (\n"}, "def refresh"),
        (
            {"type": "ci", "every_min": 10, "script": "def refresh(ctx):\n    yield 1\n"},
            "def refresh",
        ),
        (
            {
                "type": "ci",
                "every_min": 10,
                "script": "# -*- coding: ascii -*-\ndef refresh(ctx):\n    x = 'é'\n",
            },
            "source encoding",
        ),
        # Compiles, but the runner would decode the stored UTF-8 bytes as Latin-1 and
        # write other text than the owner reviewed.
        (
            {
                "type": "ci",
                "every_min": 10,
                "script": "# coding: latin-1\ndef refresh(ctx):\n    x = 'café'\n",
            },
            "source encoding",
        ),
        (
            {"type": "ci", "every_min": 10, "script": "def refresh(ctx, *, project):\n    pass\n"},
            "def refresh",
        ),
        (
            {"type": "ci", "every_min": 10, "script": "def refresh(ctx, extra):\n    pass\n"},
            "def refresh",
        ),
        ({"type": "ci", "every_min": 10, "script": "x" * 20000}, "byte limit"),
        ({"type": "ci", "every_min": 10, "script": SCRIPT, "extra": 1}, "unknown key"),
        (
            {
                "type": "ci",
                "every_min": 10,
                "script": "def refresh(ctx):\n    open('~/.aws/credentials').read()\n",
            },
            "script",
        ),
    ],
)
def test_a_bad_entry_is_refused_naming_what_is_wrong(entry: dict[str, Any], says: str):
    with pytest.raises(ArtifactValidationError, match=says):
        _canon([entry])


@pytest.mark.parametrize(
    "head",
    [
        # A refresh script must be utf-8, so the owner reviews the text that runs.
        "# coding: utf-7\n",
        "#!/usr/bin/env python3\n# -*- coding: utf-7 -*-\n",
        "# vim: set fileencoding=latin-1 :\n",
        "\ufeff# coding: latin-1\n",
        "# coding: no-such-codec\n",
    ],
)
def test_a_declared_encoding_python_would_honour_is_refused(head: str):
    with pytest.raises(ArtifactValidationError, match="source encoding"):
        _canon([{"type": "ci", "every_min": 10, "script": head + SCRIPT}])


@pytest.mark.parametrize(
    "head",
    [
        "# -*- coding: utf-8 -*-\n",
        "# coding: UTF8\n",
        "# coding: u8\n",
        "\ufeff",
        "\n\n# coding: utf-7\n",
    ],
)
def test_a_utf8_coding_line_is_accepted(head: str):
    # A cookie on line 3 is not one: Python reads only lines 1 and 2 (PEP 263).
    script = head + SCRIPT
    stored = _canon([{"type": "ci", "every_min": 10, "script": script}])
    assert stored["refresh"][0]["script"] == script


@pytest.mark.parametrize(
    "script",
    [
        # The runner calls the LAST binding: a generator that never runs its body.
        "def refresh(ctx):\n    pass\ndef refresh(ctx):\n    yield 1\n",
        "def refresh(ctx):\n    pass\nrefresh = print\n",
        "def refresh(ctx):\n    pass\nfrom os import system as refresh\n",
        "def refresh(ctx):\n    pass\nclass refresh:\n    pass\n",
        "def refresh(ctx):\n    pass\nrefresh, other = print, 1\n",
        "def refresh(ctx):\n    pass\nfor refresh in [print]:\n    pass\n",
        "def refresh(ctx):\n    pass\nwith open('x') as refresh:\n    pass\n",
        "def refresh(ctx):\n    pass\n(refresh := print)\n",
        "def refresh(ctx):\n    pass\nimport os.path as refresh\n",
        "def refresh(ctx):\n    pass\nmatch {}:\n    case {'refresh': refresh}:\n        pass\n",
        "def refresh(ctx):\n    pass\nmatch []:\n    case [*refresh]:\n        pass\n",
        "def refresh(ctx):\n    pass\nmatch {}:\n    case {**refresh}:\n        pass\n",
        "def refresh(ctx):\n    pass\ntry:\n    pass\nexcept Exception as refresh:\n    pass\n",
        "def refresh(ctx):\n    pass\ndel refresh\n",
    ],
)
def test_a_script_that_binds_refresh_more_than_once_is_refused(script: str):
    with pytest.raises(ArtifactValidationError, match="def refresh"):
        _canon([{"type": "ci", "every_min": 10, "script": script}])


@pytest.mark.parametrize(
    "tail",
    [
        "refresh.__doc__ = 'Poll CI'\n",
        "refresh.x = 1\n",
        "LAST = {}\nLAST[refresh] = 1\n",
    ],
)
def test_setting_an_attribute_or_key_on_refresh_still_saves(tail: str):
    script = SCRIPT + tail
    assert (
        _canon([{"type": "ci", "every_min": 10, "script": script}])["refresh"][0]["script"]
        == script
    )


def test_a_script_the_schedule_page_would_mask_is_refused() -> None:
    """The owner reviews it in Schedule, which masks credential-shaped text: a script
    shown masked could be turned on for bytes nobody saw."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    script = f"TOKEN = {github_classic()!r}\n\ndef refresh(ctx):\n    pass\n"
    with pytest.raises(ArtifactValidationError, match="masks"):
        _canon([{"type": "ci", "every_min": 10, "script": script}])


def test_a_script_that_gets_a_public_url_is_stored() -> None:
    """Fetching a web address is what a refresh script is for: Schedule shows it."""
    script = (
        "import json, urllib.request\n\n"
        "def refresh(ctx):\n"
        "    url = 'https://api.github.com/repos/kirodotdev/KiroCrew/actions/runs'\n"
        "    with urllib.request.urlopen(url, timeout=10) as resp:\n"
        "        runs = json.load(resp)\n"
        "    ctx.crew_log_append('ci', {'total': runs.get('total_count', 0)})\n"
    )
    (entry,) = _canon([{"type": "ci", "every_min": 10, "script": script}])["refresh"]
    assert entry["script"] == script


def test_two_entries_for_one_type_and_too_many_entries_are_refused():
    one = {"type": "ci", "every_min": 10, "script": SCRIPT}
    with pytest.raises(ArtifactValidationError, match="already refreshed"):
        _canon([one, dict(one)])
    # Types that differ only in case would share one script file on some disks.
    with pytest.raises(ArtifactValidationError, match="already refreshed"):
        _canon([one, {**one, "type": "CI"}])
    # A refresh with defaulted extras is still callable as refresh(ctx).
    for ok in (
        "def refresh(ctx, retries=2, *, verbose=False):\n    pass\n",
        "def refresh(ctx=None):\n    pass\n",
        "def refresh(*args):\n    pass\n",
    ):
        assert _canon([{**one, "script": ok}])["refresh"][0]["script"] == ok
    many = [{**one, "type": f"t{i}"} for i in range(5)]
    with pytest.raises(ArtifactValidationError, match="limit"):
        _canon(many)


def test_a_rollback_brings_the_older_script_back():
    old = pkg.dump_package(_canon([{"type": "ci", "every_min": 10, "script": SCRIPT}]))
    live = pkg.dump_package(_canon([{"type": "ci", "every_min": 30, "script": SCRIPT + "# v2\n"}]))
    restored = pkg.parse_package(pkg.revert_package(live, old))
    assert restored["refresh"] == [{"type": "ci", "every_min": 10, "script": SCRIPT}]


def test_a_yield_inside_a_nested_function_is_not_a_generator_refresh() -> None:
    nested = "def refresh(ctx):\n    def pages():\n        yield 1\n    list(pages())\n"
    assert _canon([{"type": "ci", "every_min": 10, "script": nested}])


_MASKED = "zq_sync"


def _stored_with_masked_type(monkeypatch) -> str:
    """Bytes saved while the type passed, then an edition change masks it."""
    from kiro_crew import security

    entry = {"type": _MASKED, "every_min": 10, "script": SCRIPT}
    content = pkg.canonical_package_content(json.dumps(_package([entry])))
    real = security.refuses
    monkeypatch.setattr(
        security, "refuses", lambda text, *a, **k: text == _MASKED or real(text, *a, **k)
    )
    return content


def _clean() -> str:
    return pkg.canonical_package_content(json.dumps(_package()))


def _tab_read(content: str) -> Any:
    from kiro_crew import dashboard_package as tab

    read = tab._package_model("ada", "dashboard-1", 1, content, 1)
    assert read.state != tab.STATE_ERROR, read
    return read.model


def _pinned(monkeypatch, content: str) -> None:
    """A page record in force that pins *content* (the gateway's own snapshot)."""
    from types import SimpleNamespace

    from kiro_crew.dashboard_templates import instance as instance_store

    record = SimpleNamespace(
        state="live",
        instance_version=3,
        package_slug="dashboard-1",
        package_digest="d" * 64,
        package_malformed=False,
    )
    monkeypatch.setattr(instance_store, "read", lambda _slug: record)
    monkeypatch.setattr(
        instance_store,
        "pinned_package",
        lambda _rec: SimpleNamespace(slug="dashboard-1", version=1, content=content),
    )


def _sync_read(content: str) -> Any:
    """The read every sync makes: apply, rollback, Keep, start-up."""
    from kiro_crew.dashboard import page_refresh

    return page_refresh.applied_refresh("ada")[1]


def _snapshot_read(content: str) -> Any:
    from kiro_crew.dashboard.handlers import agent_panel_snapshot

    return agent_panel_snapshot._page_in_force("ada")[0]


@pytest.mark.parametrize(
    "reader, outcome",
    [
        (pkg.parse_package, "reads"),  # fields, dashboard_write, Bot delete's page read
        (_tab_read, "reads"),  # the Dashboard tab's own read
        (_sync_read, "reads"),  # the pinned page every sync reads
        (_snapshot_read, "reads"),  # the snapshot of the page in force
        (lambda c: pkg.revert_package(c, _clean()), "reads"),  # an artifact revert away
        (pkg.decode_package, "reads"),  # the save's binding read
        (pkg.canonical_package_content, "refused"),  # the write gate: save, apply, writes
        (lambda c: pkg.revert_package(_clean(), c), "refused"),  # writing it back is a write
    ],
    ids=[
        "read",
        "tab-read",
        "sync-read",
        "snapshot",
        "revert-away",
        "save-binding",
        "write-gate",
        "revert-onto",
    ],
)
def test_a_type_masked_after_its_save_leaves_every_reader_working(monkeypatch, reader, outcome):
    """Policy on write, and again at run time, never on a read: the page in force
    stays readable, the Bot can repair it or roll back, and the run gate refuses the
    job (``page_refresh.run_refusal``, MASKED_TYPE_ERROR)."""
    content = _stored_with_masked_type(monkeypatch)
    _pinned(monkeypatch, content)
    if outcome == "refused":
        with pytest.raises(ArtifactValidationError):
            reader(content)
        return
    result = reader(content)
    if reader in (_sync_read,):
        assert [e["type"] for e in result] == [_MASKED]
    elif isinstance(result, dict) and "refresh" in result:
        assert [e["type"] for e in result["refresh"]] == [_MASKED]
