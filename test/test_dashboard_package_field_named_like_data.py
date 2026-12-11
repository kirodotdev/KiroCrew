"""A package field NAMED like a values key (``items``, ``series``, ``entries``) is layout.

``model.types`` is a table keyed by field names the author chooses. The values-key
rule (``_DATA_KEYS``) exists to refuse a VALUE pasted into the layout -- ``{"value": 4}``
on a field, ``data`` at the top level, ``rows`` on a block -- but it is also applied to
the field-name table itself, so a field called ``items`` that binds ``work.items`` is
refused with "a package holds layout only -- values stay in the crew log". Most of
the shipped templates declare a field with one of those names, and
``dashboard_fields`` lists them to the Bot, so a Bot replacing its template page with
its own and keeping the names it was shown is refused for a reason that is not true.

Counts refusals: none of the field names below is refused, and the value-shaped keys
the rule is for still are.
"""

from __future__ import annotations

import glob
import json
from pathlib import Path

import pytest

from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.artifact_store.model import ArtifactValidationError

_BUILTIN = Path(dp.__file__).resolve().parents[1] / "dashboard_templates" / "builtin"


def _package(name: str, source: dict) -> dict:
    return {
        "kind": "dashboard",
        "bound_to": "crewmate:atlas",
        "model": {"types": {name: {"type": "array", "source": source}}},
        "view": {"html": f'<section><ul data-dashboard-field="{name}"></ul></section>'},
    }


def _template_names_that_are_values_keys() -> list[tuple[str, str, dict]]:
    """``(template id, field name, source)`` for every shipped field named like a values key."""
    out = []
    for manifest in sorted(glob.glob(str(_BUILTIN / "*" / "manifest.json"))):
        data = json.loads(Path(manifest).read_text(encoding="utf-8"))
        for name, spec in (data.get("fields") or {}).items():
            if name in dp._DATA_KEYS and isinstance(spec.get("source"), dict):
                source = spec["source"]
                if source.get("agentic") is True or {"fold", "path"} <= set(source):
                    out.append((str(data.get("id")), name, dict(source)))
    return out


def test_shipped_template_field_names_are_accepted_in_a_package() -> None:
    cases = _template_names_that_are_values_keys()
    # The premise: the shipped templates really do name fields this way.
    assert cases, "no shipped template names a field like a values key"
    refused = []
    for tid, name, source in cases:
        source = {k: source[k] for k in ("fold", "path") if k in source} or {"agentic": True}
        try:
            stored = dp.canonical_package_content(json.dumps(_package(name, source)))
        except ArtifactValidationError as exc:
            refused.append((tid, name, str(exc)))
            continue
        assert name in json.loads(stored)["model"]["types"]
    assert refused == [], f"{len(refused)} of {len(cases)} valid packages refused: {refused[:3]}"


@pytest.mark.parametrize("name", sorted(dp._DATA_KEYS))
def test_a_field_named_like_a_values_key_round_trips(name: str) -> None:
    content = dp.canonical_package_content(json.dumps(_package(name, {"agentic": True})))
    package = dp.parse_package(content)
    assert list(package["model"]["types"]) == [name]
    assert dp.subscribed_fields(package) == {name: f"custom:{name}"}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["model"]["types"]["open_prs"].update({"value": 4}),
        lambda p: p.update({"data": {"open_prs": 4}}),
        lambda p: p["model"].update({"rows": [1, 2]}),
        lambda p: p["model"]["types"]["open_prs"]["source"].update({"values": [1]}),
    ],
    ids=["value-on-a-field", "data-at-top-level", "rows-on-the-model", "values-in-a-source"],
)
def test_a_value_pasted_into_the_layout_is_still_refused(mutate) -> None:
    p = {
        "kind": "dashboard",
        "bound_to": "crewmate:atlas",
        "model": {
            "types": {"open_prs": {"type": "number", "source": {"fold": "work", "path": "summary"}}}
        },
        "view": {"html": '<p data-dashboard-field="open_prs"></p>'},
    }
    mutate(p)
    with pytest.raises(ArtifactValidationError, match="values stay in the crew log"):
        dp.canonical_package_content(json.dumps(p))


@pytest.mark.asyncio
async def test_dashboard_save_of_a_template_shaped_page_is_stored_and_applied(
    monkeypatch, tmp_path
) -> None:
    """The Bot's own call: dashboard_save then dashboard_apply, on a real artifact store.

    The fields keep the names the office template gave them (``items``, ``series``), so
    the write path checks later ``dashboard_write`` calls against the same names.
    """
    from test_dashboard_save_tool import SLUG, _apply, _client, _save, routes

    from kiro_crew import artifacts, dashboard_agentic
    from kiro_crew import dashboard_package as reader
    from kiro_crew.artifacts import ArtifactStore

    real = ArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr(routes, "_dashboard_artifact_store", lambda: real)
    monkeypatch.setattr(artifacts, "get_default_store", lambda: real)
    body = {
        "model": {
            "types": {
                "items": {"type": "array", "source": {"fold": "workstreams", "path": "items"}},
                "series": {"type": "array", "source": {"agentic": True}},
            }
        },
        "view": {
            "html": '<ul data-dashboard-field="items"></ul><p data-dashboard-field="series"></p>'
        },
    }
    async with _client(monkeypatch) as client:
        saved = await _save(client, body)
        assert saved.status == 200, await saved.text()
        applied = await _apply(client)
        assert applied.status == 200, await applied.text()
    read = reader.read_package_model(SLUG)
    assert read.state == reader.STATE_LIVE and read.model is not None
    assert sorted(read.model.manifest.fields) == ["items", "series"]
    dashboard_agentic.check_write(read.model, "series", [1, 2], {})
