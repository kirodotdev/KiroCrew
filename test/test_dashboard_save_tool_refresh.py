"""``dashboard_save`` and a package's ``refresh``: stored, kept when left out, replaced when sent.

The helpers and the ``store`` fixture are ``test_dashboard_save_tool.py``'s.
"""

from __future__ import annotations

import pytest
from test_dashboard_save_tool import _client, _flip, _package_body, _save, store

from kiro_crew.artifact_store.dashboard_package import parse_package
from kiro_crew.artifacts import ArtifactValidationError

__all__ = ["store"]  # the fixture, imported so pytest finds it here

_SRC = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'state': 'green'}, max_age_s=1200)\n"
_ENTRY = {"type": "ci", "every_min": 10, "script": _SRC}


@pytest.mark.asyncio
async def test_a_save_stores_the_scripts_and_a_later_save_without_them_keeps_them(
    monkeypatch, store
):
    first = {**_package_body(), "refresh": [_ENTRY]}
    second = _package_body()
    _flip(second)
    async with _client(monkeypatch) as client:
        assert (await _save(client, first)).status == 200
        [slug] = store.records
        assert parse_package(store.records[slug].content)["refresh"] == [_ENTRY]
        assert (await _save(client, second)).status == 200
    stored = parse_package(store.records[slug].content)
    assert stored["view"]["html"] == second["view"]["html"]
    assert stored["refresh"] == [_ENTRY]


@pytest.mark.asyncio
async def test_a_utf8_script_with_a_byte_order_mark_is_saved_and_shown_as_sent(monkeypatch, store):
    from kiro_crew.dashboard.handlers.cron_script_source import _display_source

    entry = {**_ENTRY, "script": "\ufeff" + _SRC}
    async with _client(monkeypatch) as client:
        saved = await _save(client, {**_package_body(), "refresh": [entry]})
        assert saved.status == 200, await saved.text()
    [slug] = store.records
    (stored,) = parse_package(store.records[slug].content)["refresh"]
    assert stored["script"] == entry["script"]
    # Schedule shows the bytes the runner gets as the same text, and calls it reviewable.
    assert _display_source(stored["script"].encode("utf-8")) == (entry["script"], True)


@pytest.mark.asyncio
async def test_sent_scripts_replace_the_stored_ones_and_an_empty_list_removes_them(
    monkeypatch, store
):
    async with _client(monkeypatch) as client:
        assert (await _save(client, {**_package_body(), "refresh": [_ENTRY]})).status == 200
        [slug] = store.records
        changed = {**_ENTRY, "every_min": 30}
        assert (await _save(client, {**_package_body(), "refresh": [changed]})).status == 200
        assert parse_package(store.records[slug].content)["refresh"] == [changed]
        assert (await _save(client, {**_package_body(), "refresh": []})).status == 200
    assert "refresh" not in parse_package(store.records[slug].content)


@pytest.mark.asyncio
async def test_a_script_that_reads_a_credential_file_is_refused_and_nothing_is_written(
    monkeypatch, store
):
    bad = {**_ENTRY, "script": "def refresh(ctx):\n    open('~/.aws/credentials').read()\n"}
    async with _client(monkeypatch) as client:
        resp = await _save(client, {**_package_body(), "refresh": [bad]})
        body = await resp.json()
    assert resp.status == 400 and body["code"] == "invalid_package"
    assert "refresh[0].script" in body["error"]
    assert store.records == {}


_MASKED = "zq_sync"
_MASKED_ENTRY = {"type": _MASKED, "every_min": 10, "script": _SRC}


def _mask_type(monkeypatch) -> None:
    """An edition change after the save: today's redactor rewrites this one type."""
    from kiro_crew import security

    real = security.refuses
    monkeypatch.setattr(
        security, "refuses", lambda text, *a, **k: text == _MASKED or real(text, *a, **k)
    )


@pytest.mark.asyncio
async def test_a_stored_type_masked_since_its_save_is_removed_by_an_empty_list(monkeypatch, store):
    """The binding is read from the decoded snapshot, so the repair is not refused
    as "not bound to you"."""
    async with _client(monkeypatch) as client:
        assert (await _save(client, {**_package_body(), "refresh": [_MASKED_ENTRY]})).status == 200
        [slug] = store.records
        _mask_type(monkeypatch)
        repaired = await _save(client, {**_package_body(), "refresh": []})
        assert repaired.status == 200, await repaired.text()
    assert "refresh" not in parse_package(store.records[slug].content)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_widgets", [False, True], ids=["refresh-only", "with-widgets"])
async def test_a_save_that_leaves_out_a_masked_stored_type_says_how_to_repair_it(
    monkeypatch, store, with_widgets
):
    """The refusal names the part that failed, whatever else the save carries forward."""
    import json

    async with _client(monkeypatch) as client:
        assert (await _save(client, {**_package_body(), "refresh": [_MASKED_ENTRY]})).status == 200
        [slug] = store.records
        if with_widgets:
            stored = json.loads(store.records[slug].content)
            stored["widgets"] = [{"id": "build-health"}]
            store.records[slug].content = json.dumps(stored)
        before = store.records[slug].content
        _mask_type(monkeypatch)
        refused = await _save(client, _package_body())
        body = await refused.json()
    assert refused.status == 400
    assert "stored refresh scripts no longer pass" in body["error"]
    assert "not bound" not in body["error"] and "widgets" not in body["error"]
    assert store.records[slug].content == before  # nothing written


@pytest.mark.asyncio
async def test_a_record_converted_to_another_kind_is_never_written_by_a_save(monkeypatch, store):
    """The save reads its binding without validating the layout, so the record's kind
    is checked on that same read: JSON with the same binding in a converted record is
    not this Bot's page."""
    async with _client(monkeypatch) as client:
        assert (await _save(client, _package_body())).status == 200
        [slug] = store.records
        before = store.records[slug].content
        real_get = store.get

        def converted_on_the_token_read(key: str, **kw: object) -> object:
            if kw.get("assign_token"):
                store.records[key].kind = "markdown"  # converted after the lookup
            return real_get(key, **kw)

        monkeypatch.setattr(store, "get", converted_on_the_token_read)
        refused = await _save(client, _package_body())
        body = await refused.json()
    assert refused.status == 400
    assert "not bound to you" in body["error"]
    assert store.records[slug].content == before and store.records[slug].kind == "markdown"


def test_the_store_writes_nothing_when_the_record_changed_kind(tmp_path):
    """``expected_kind`` is checked under the lock that writes."""
    from kiro_crew.artifact_store.model import ArtifactConflictError
    from kiro_crew.artifacts import ArtifactStore

    store = ArtifactStore(root=tmp_path / "artifacts")
    art = store.create(name="notes", content="# notes", kind="markdown")
    with pytest.raises(ArtifactConflictError):
        store.update(art.slug, content="# changed", expected_kind="dashboard")
    assert store.get(art.slug).content == "# notes"


@pytest.mark.asyncio
async def test_a_page_with_every_stored_part_refused_is_repaired_step_by_step(monkeypatch, store):
    """The worst case: stored widgets that bind nothing the model declares, a type today's redactor
    masks and a script Schedule would show masked, all at once. Each refused save
    names one part to fix, the scripts first, and following the messages always
    ends in a saved page."""
    import json

    from kiro_crew.testing.synthetic_credentials import github_classic

    masked_script = {
        **_ENTRY,
        "type": "deploys",
        "script": _SRC + f"TOKEN = {github_classic()!r}\n",
    }
    async with _client(monkeypatch) as client:
        assert (await _save(client, {**_package_body(), "refresh": [_MASKED_ENTRY]})).status == 200
        [slug] = store.records
        stored = json.loads(store.records[slug].content)
        stored["refresh"].append(masked_script)  # stored under an older policy
        stored["widgets"] = [{"id": "build-health"}]  # binds nothing the model declares
        store.records[slug].content = json.dumps(stored)
        _mask_type(monkeypatch)

        first = await _save(client, _package_body())
        first_error = (await first.json())["error"]
        renamed = await _save(client, {**_package_body(), "refresh": [_ENTRY, masked_script]})
        renamed_error = (await renamed.json())["error"]
        scripts_gone = await _save(client, {**_package_body(), "refresh": []})
        scripts_gone_error = (await scripts_gone.json())["error"]
        # Then the widgets, which ``dashboard_save`` does not take: as ``artifact_update``.
        stored = json.loads(store.records[slug].content)
        del stored["widgets"]
        store.records[slug].content = json.dumps(stored)
        saved = await _save(client, {**_package_body(), "refresh": [_ENTRY]})
        assert saved.status == 200, await saved.text()

    assert first.status == 400 and "stored refresh scripts no longer pass" in first_error
    # A save that sends refresh is checked as sent: the masked script is named.
    assert renamed.status == 400 and "refresh[1].script" in renamed_error
    # With the scripts repaired, the stored widgets are what is left to fix.
    assert scripts_gone.status == 400 and "widgets" in scripts_gone_error
    final = parse_package(store.records[slug].content)
    assert final["refresh"] == [_ENTRY] and "widgets" not in final


@pytest.mark.asyncio
async def test_a_save_over_the_package_cap_is_not_said_as_a_widget_problem(monkeypatch, store):
    """Valid stored widgets and scripts carried forward past the package cap: the cap
    is what the Bot is told, since repairing widgets could not save the page."""
    import json

    from kiro_crew.artifact_store import dashboard_package

    widget = {
        "id": "build-health",
        "title": "Build health",
        "sizes": ["small", "medium", "large"],
        "blocks": [
            {"type": "metric", "label": "Open PRs", "field": "open_prs", "format": "integer"}
        ],
        "tap": {"open": "bot"},
    }
    async with _client(monkeypatch) as client:
        first = await _save(client, {**_package_body(), "refresh": [_ENTRY]})
        assert first.status == 200, await first.text()
        [slug] = store.records
        stored = json.loads(store.records[slug].content)
        stored["widgets"] = [widget]  # written as ``artifact_update`` could
        store.records[slug].content = dashboard_package.canonical_package_content(
            json.dumps(stored)
        )
        before = store.records[slug].content
        real = dashboard_package.canonical_package_content

        def capped(content: str) -> str:
            # Only the merged write is over the cap: the replacement, the scripts and
            # the widgets each pass on their own.
            if '"refresh"' in content and '"widgets"' in content:
                raise ArtifactValidationError("dashboard package: is over the size cap")
            return real(content)

        monkeypatch.setattr(dashboard_package, "canonical_package_content", capped)
        refused = await _save(client, _package_body())
        body = await refused.json()
    assert refused.status == 400
    assert body["error"] == "dashboard package: is over the size cap"
    assert store.records[slug].content == before
