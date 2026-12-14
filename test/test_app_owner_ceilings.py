"""``ownerCeilings``: a setting only the owner changes, edited in core, read by the app.

What is pinned: the manifest grammar (seam level 59), and that the scan that sets a pin's
minimum level counts it; that core serves only a first-party app's own file that is
already on both halves of core's floor and is not a credential, which today is exactly one
file; the read, which fails closed on every state it cannot show as the declared fields;
the write, which keeps every undeclared key, refuses a stale revision and writes the
``allowed`` audit row fail-closed before it publishes; and both routes, which answer the
owner's dashboard only and leave a Security Event Log row for every refusal and write.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import sandbox, security
from kiro_crew.apps import owner_ceiling_shape as shape
from kiro_crew.apps import owner_ceilings, owner_ceilings_routes
from kiro_crew.apps.manifest import CORE_APP_ROUTE_SEGMENTS, AppManifest
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard.handlers import source_providers

#: The one first-party app whose ceiling is on core's floor today, and that file.
APP = "ops-mission-control"
FILE = "ops_mission_control_policy.json"

MODE = {
    "key": "mode",
    "label": "Most it may do",
    "type": "choice",
    "choices": [
        {"value": "observe", "label": "Only watch"},
        {"value": "propose", "label": "Suggest"},
        {"value": "act", "label": "Act on its own"},
    ],
}
RULES = {
    "key": "autonomy_rules",
    "label": "Signals it may act on",
    "type": "list",
    "maxItems": 10,
    "fields": [
        {"key": "source", "label": "Source", "type": "text", "required": True, "maxLength": 64},
        {
            "key": "mode",
            "label": "Most it may do",
            "type": "choice",
            "required": True,
            "choices": MODE["choices"],
        },
        {"key": "resource_glob", "label": "Resource pattern", "type": "text"},
        {"key": "label_match", "label": "Only with these labels", "type": "pairs"},
        {
            "key": "actions",
            "label": "Allowed actions",
            "type": "choices",
            "choices": [
                {"value": "ack", "label": "Acknowledge"},
                {"value": "resolve", "label": "Resolve"},
            ],
        },
    ],
}
DECLARATION = [{"file": FILE, "title": "What it may do on its own", "fields": [MODE, RULES]}]


def _manifest(declaration: Any = DECLARATION, name: str = APP) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": name,
            "version": "1.0.0",
            "displayName": "Probe",
            "description": "x",
            "ownerCeilings": declaration,
        }
    )


def _declared() -> dict[str, Any]:
    return _manifest().ownerCeilings[0]


def _path() -> Path:
    return config_dir() / FILE


def _publish_nothing(keys: list[str]) -> None:
    return None


# ── the manifest grammar ────────────────────────────────────────────────────


def test_a_valid_declaration_parses_with_its_defaults_filled() -> None:
    manifest = _manifest()
    assert manifest.validate() == []
    (ceiling,) = manifest.ownerCeilings
    assert ceiling["file"] == FILE
    assert [f["key"] for f in ceiling["fields"]] == ["mode", "autonomy_rules"]
    mode, rules = ceiling["fields"]
    assert mode["required"] is False
    assert rules["maxItems"] == 10
    source, _, glob, labels, _ = rules["fields"]
    assert (source["required"], source["maxLength"]) == (True, 64)
    assert glob["maxLength"] == shape.TEXT_DEFAULT_MAX_CHARS
    assert labels["maxItems"] == shape.ROWS_DEFAULT_MAX
    assert manifest.to_dict()["ownerCeilings"] == manifest.ownerCeilings
    # A tampered declaration points core's owner-only writer somewhere else: it is signed.
    signed = json.loads(manifest.signing_payload())
    assert signed["ownerCeilings"] == manifest.ownerCeilings
    assert "ownerCeilings" not in json.loads(_manifest(None).signing_payload())


@pytest.mark.parametrize(
    ("declaration", "fragment"),
    [
        (
            [{**DECLARATION[0], "file": "other_app_policy.json"}],
            "starts with 'ops_mission_control_'",
        ),
        ([{**DECLARATION[0], "file": "ops_mission_control_.json"}], "starts with"),
        ([{**DECLARATION[0], "file": "ops_mission_control_x/y.json"}], "starts with"),
        ([{**DECLARATION[0], "file": "ops_mission_control_policy.yaml"}], "starts with"),
        ([{**DECLARATION[0], "title": ""}], "title must be a non-empty string"),
        ([{**DECLARATION[0], "extra": 1}], "unknown keys: extra"),
        ([DECLARATION[0], DECLARATION[0]], "declared twice"),
        ([DECLARATION[0]] * 5, "1 to 4 ceilings"),
        ([], "1 to 4 ceilings"),
        ({"file": FILE}, "1 to 4 ceilings"),
        ([{**DECLARATION[0], "fields": [MODE, MODE]}], "declared twice"),
        ([{**DECLARATION[0], "fields": [{**MODE, "type": "number"}]}], "type must be one of"),
        ([{**DECLARATION[0], "fields": [{**MODE, "maxLength": 3}]}], "takes no maxLength"),
        ([{**DECLARATION[0], "fields": [{**MODE, "choices": []}]}], "1 to 32 choices"),
        (
            [{**DECLARATION[0], "fields": [{**MODE, "choices": [{"value": "a b", "label": "x"}]}]}],
            "value must be",
        ),
        (
            [{**DECLARATION[0], "fields": [{**RULES, "fields": [RULES]}]}],
            "type must be one of choice, choices, text, pairs",
        ),
        ([{**DECLARATION[0], "fields": [{**RULES, "maxItems": 101}]}], "from 1 to 100"),
        ([{**DECLARATION[0], "fields": [{**MODE, "label": "a\nb"}]}], "control character"),
    ],
)
def test_a_declaration_outside_the_grammar_refuses_the_manifest(declaration, fragment) -> None:
    manifest = _manifest(declaration)
    assert manifest.ownerCeilings == []
    errors = manifest.validate()
    assert any(fragment in e for e in errors), errors


def test_the_pin_tool_holds_a_declaration_at_level_fifty_nine(monkeypatch, tmp_path) -> None:
    import importlib.util
    import sys

    from builtin_adoption_helpers import repository_manifest, write_tree

    path = Path(__file__).resolve().parents[1] / "scripts" / "adoption_pin.py"
    spec = importlib.util.spec_from_file_location("adoption_pin_tool", path)
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "adoption_pin_tool", tool)
    spec.loader.exec_module(tool)
    tree = write_tree(tmp_path / "tree", repository_manifest(ownerCeilings=DECLARATION))
    assert tool._seam_level_uses(tree) == {"app.json ownerCeilings": 59}
    assert tool._seam_level_uses(write_tree(tmp_path / "bare", repository_manifest())) == {}

    from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL

    assert APP_SDK_LEVEL >= 59


# ── the values a field accepts ──────────────────────────────────────────────


def test_values_are_checked_against_the_declared_fields_and_stored_in_one_shape() -> None:
    fields = _declared()["fields"]
    checked = shape.check_values(
        fields,
        {
            "mode": "act",
            "autonomy_rules": [
                {
                    "source": " pagerduty ",
                    "mode": "act",
                    "resource_glob": "",
                    "label_match": {"env": "prod"},
                    "actions": [],
                }
            ],
        },
    )
    assert checked == {
        "mode": "act",
        "autonomy_rules": [{"source": "pagerduty", "mode": "act", "label_match": {"env": "prod"}}],
    }
    assert shape.check_values(fields, {"autonomy_rules": []}) == {"autonomy_rules": []}
    assert shape.check_values(fields, {}) == {}


@pytest.mark.parametrize(
    ("values", "fragment"),
    [
        ({"mode": "everything"}, "must be one of observe, propose, act"),
        ({"ledger_sync_remote": "https://example.invalid/x.git"}, "undeclared fields"),
        ({"autonomy_rules": [{"mode": "act"}]}, "source is required"),
        ({"autonomy_rules": [{"source": "p", "mode": "act", "extra": 1}]}, "undeclared fields"),
        ({"autonomy_rules": [{"source": "p", "mode": "act", "actions": ["drop"]}]}, "list of ack"),
        ({"autonomy_rules": [{"source": "p", "mode": "act", "actions": ["ack", "ack"]}]}, "twice"),
        ({"autonomy_rules": [{}]}, "is required"),
        ({"autonomy_rules": [{"source": "x" * 65, "mode": "act"}]}, "at most 64"),
        ({"autonomy_rules": [{"source": "p\x00", "mode": "act"}]}, "control character"),
        ({"autonomy_rules": [{"source": "p", "mode": "act", "label_match": {"": "x"}}]}, "no name"),
        ({"autonomy_rules": [{"source": "p", "mode": "act"}] * 11}, "at most 10 rows"),
        ({"autonomy_rules": {"source": "p"}}, "at most 10 rows"),
        (["mode"], "must be an object"),
    ],
)
def test_a_value_outside_the_declaration_is_refused(values, fragment) -> None:
    with pytest.raises(shape.ValuesRefused, match=fragment):
        shape.check_values(_declared()["fields"], values)


@pytest.mark.parametrize(
    "document",
    [
        # An absent ``actions`` grants every action; an empty one grants none. This page
        # never writes the empty one, so it must not read it and save it back absent.
        {"autonomy_rules": [{"source": "p", "mode": "act", "actions": []}]},
        {"mode": ""},
        {"mode": None},
        {"autonomy_rules": None},
        {"autonomy_rules": [{"source": "p", "mode": "act", "label_match": {}}]},
    ],
)
def test_a_stored_empty_value_is_outside_the_shape(document) -> None:
    with pytest.raises(shape.ValuesRefused, match="empty value"):
        shape.stored_values(_declared()["fields"], document)


@pytest.mark.parametrize(
    "rule",
    [
        # The app compares a label exactly, so a save of an unrelated field must not trim
        # " prod " into "prod" and start matching signals the stored rule did not.
        {"source": "p", "mode": "act", "label_match": {"env": " prod "}},
        {"source": "p", "mode": "act", "label_match": {" env": "prod"}},
        {"source": " pagerduty", "mode": "act", "resource_glob": "db-*"},
    ],
)
def test_a_stored_value_the_page_would_save_differently_is_outside_the_shape(rule) -> None:
    with pytest.raises(shape.ValuesRefused, match="save differently"):
        shape.stored_values(_declared()["fields"], {"autonomy_rules": [rule]})
    _path().write_text(json.dumps({"autonomy_rules": [rule]}), encoding="utf-8")
    assert owner_ceilings.read_ceiling(APP, _declared()).state == "outside_shape"


# ── which file core serves ──────────────────────────────────────────────────


def _first_party_names() -> set[str]:
    from kiro_crew.apps.builtin_adoption_pins import adoption_pin_names
    from kiro_crew.apps.execution import _shipped_builtin_apps

    return {name for _root, name in _shipped_builtin_apps()} | set(adoption_pin_names())


def test_core_serves_exactly_the_first_party_ceilings_already_on_its_floor() -> None:
    """Every data-home root leaf on the floor, judged for every first-party app.

    A new first-party leaf on the floor, or a core record whose name happens to start like
    a first-party app's, shows up here instead of becoming writable from an app's page.
    """
    leaves = {
        leaf for leaf in security._CREW_SECRET_LEAVES if "/" not in leaf and leaf.endswith(".json")
    }
    served = {
        (app, leaf)
        for app in _first_party_names()
        for leaf in leaves
        if shape.is_ceiling_file_name(leaf, app) and owner_ceilings.serving_refusal(app, leaf) == ""
    }
    assert served == {(APP, FILE)}


@pytest.mark.parametrize(
    ("app", "file", "code"),
    [
        (APP, "ops_mission_control_secrets.json", owner_ceilings.IS_CREDENTIAL),
        (APP, "ops_mission_control_other.json", owner_ceilings.NOT_ON_FLOOR),
        (APP, "aws_service_consent.json", owner_ceilings.NOT_A_FILE_NAME),
        # A third-party app named so its prefix fits a core record on the floor.
        ("aws-service", "aws_service_consent.json", owner_ceilings.NOT_FIRST_PARTY),
    ],
)
def test_every_other_file_is_refused_with_its_reason(app: str, file: str, code: str) -> None:
    assert owner_ceilings.serving_refusal(app, file) == code


def test_the_refusals_read_real_floor_rows() -> None:
    assert "aws_service_consent.json" in security._CREW_SECRET_LEAVES
    assert "ops_mission_control_secrets.json" in sandbox._CREW_HARDLINK_REFUSED_LEAVES
    assert FILE in security._CREW_SECRET_LEAVES and FILE in sandbox._CREW_HIDDEN_LEAVES


def test_a_floor_that_cannot_be_read_refuses(monkeypatch) -> None:
    def broken(name: str) -> bool:
        raise OSError("pin table unreadable")

    monkeypatch.setattr(owner_ceilings, "_is_first_party", broken)
    assert owner_ceilings.serving_refusal(APP, FILE) == owner_ceilings.FLOOR_UNKNOWN


# ── read and write ──────────────────────────────────────────────────────────


def _revision() -> str:
    return owner_ceilings.read_ceiling(APP, _declared()).revision


def test_an_absent_file_is_the_empty_ceiling_and_a_save_creates_it() -> None:
    view = owner_ceilings.read_ceiling(APP, _declared())
    assert (view.state, view.values) == ("absent", {})
    written = owner_ceilings.write_ceiling(
        APP, _declared(), {"mode": "propose"}, view.revision, before_publish=_publish_nothing
    )
    assert written.state == "ok" and written.values == {"mode": "propose"}
    assert json.loads(_path().read_text(encoding="utf-8")) == {"mode": "propose"}
    assert written.revision == _revision() != view.revision


def test_the_revision_binds_the_declaration_as_well_as_the_file() -> None:
    """A form opened before an app update must not save against the newer fields.

    The update below declares ``autonomy_rules`` for a file that already holds rules; a
    save of the older form names only ``mode``, so it would delete the stored rules.
    """
    rules = [{"source": "pagerduty", "mode": "act", "resource_glob": "db-*"}]
    _path().write_text(json.dumps({"mode": "observe", "autonomy_rules": rules}), encoding="utf-8")
    older = _manifest([{**DECLARATION[0], "fields": [MODE]}]).ownerCeilings[0]
    shown = owner_ceilings.read_ceiling(APP, older)
    assert shown.values == {"mode": "observe"}
    assert shown.revision != _revision()
    with pytest.raises(owner_ceilings.CeilingWriteRefused) as refused:
        owner_ceilings.write_ceiling(
            APP, _declared(), {"mode": "act"}, shown.revision, before_publish=_publish_nothing
        )
    assert refused.value.code == "owner_ceiling_changed"
    assert json.loads(_path().read_text(encoding="utf-8"))["autonomy_rules"] == rules


def test_a_save_replaces_only_the_declared_keys() -> None:
    _path().write_text(
        json.dumps({"mode": "observe", "slack_channel": "C1", "primary_instance": True}),
        encoding="utf-8",
    )
    view = owner_ceilings.read_ceiling(APP, _declared())
    assert view.values == {"mode": "observe"}
    keys: list[list[str]] = []
    owner_ceilings.write_ceiling(
        APP,
        _declared(),
        {"autonomy_rules": [{"source": "pagerduty", "mode": "act", "resource_glob": "db-*"}]},
        view.revision,
        before_publish=keys.append,
    )
    assert json.loads(_path().read_text(encoding="utf-8")) == {
        "autonomy_rules": [{"source": "pagerduty", "mode": "act", "resource_glob": "db-*"}],
        "slack_channel": "C1",
        "primary_instance": True,
    }
    assert keys == [["autonomy_rules", "mode"]]


def test_a_stale_revision_writes_nothing() -> None:
    _path().write_text(json.dumps({"mode": "observe"}), encoding="utf-8")
    before = _path().read_bytes()
    with pytest.raises(owner_ceilings.CeilingWriteRefused) as refused:
        owner_ceilings.write_ceiling(
            APP, _declared(), {"mode": "act"}, "not-the-revision", before_publish=_publish_nothing
        )
    assert refused.value.code == "owner_ceiling_changed"
    assert _path().read_bytes() == before


@pytest.mark.parametrize(
    ("content", "state"),
    [
        (b"{not json", "corrupt"),
        (b"\xff\xfe", "corrupt"),
        (b"[1, 2]", "corrupt"),
        (b'{"mode": ""}', "outside_shape"),
        (b'{"mode": "everything"}', "outside_shape"),
        (b" " * (owner_ceilings.MAX_FILE_BYTES + 1), "unreadable"),
    ],
    # Explicit ids: the oversized file's bytes would otherwise be the test's node id.
    ids=["not-json", "not-utf8", "not-an-object", "stored-empty", "unlisted-choice", "oversized"],
)
def test_a_state_it_cannot_show_refuses_the_write(content: bytes, state: str) -> None:
    _path().write_bytes(content)
    view = owner_ceilings.read_ceiling(APP, _declared())
    assert view.state == state
    assert "values" not in view.to_dict()
    with pytest.raises(owner_ceilings.CeilingWriteRefused) as refused:
        owner_ceilings.write_ceiling(
            APP, _declared(), {"mode": "act"}, view.revision, before_publish=_publish_nothing
        )
    assert refused.value.code == f"owner_ceiling_{state}"
    assert _path().read_bytes() == content


def test_a_state_it_cannot_show_names_the_file_path_and_the_field() -> None:
    """The owner fixes such a file by hand, so the page needs where it is and what is wrong."""
    _path().write_text(json.dumps({"mode": "observe", "autonomy_rules": None}), encoding="utf-8")
    body = owner_ceilings.read_ceiling(APP, _declared()).to_dict()
    assert (body["state"], body["errorField"], body["path"]) == (
        "outside_shape",
        "autonomy_rules",
        str(_path()),
    )
    _path().write_bytes(b"{not json")
    body = owner_ceilings.read_ceiling(APP, _declared()).to_dict()
    assert (body["state"], body["path"]) == ("corrupt", str(_path()))
    assert "errorField" not in body
    _path().unlink()
    assert "path" not in owner_ceilings.read_ceiling(APP, _declared()).to_dict()


def test_a_file_with_a_second_name_is_unreadable(tmp_path: Path) -> None:
    _path().write_text(json.dumps({"mode": "observe"}), encoding="utf-8")
    os.link(_path(), tmp_path / "second-name.json")
    assert owner_ceilings.read_ceiling(APP, _declared()).state == "unreadable"


def test_a_required_field_the_file_lacks_is_shown_and_required_on_save() -> None:
    """The file may hold the app's other values before the owner sets the field."""
    required_mode = {**MODE, "required": True}
    declaration = {
        **_declared(),
        "fields": _manifest([{**DECLARATION[0], "fields": [required_mode, RULES]}]).ownerCeilings[
            0
        ]["fields"],
    }
    _path().write_text(
        json.dumps({"slack_channel": "C1", "autonomy_rules": [{"mode": "act"}]}), encoding="utf-8"
    )
    view = owner_ceilings.read_ceiling(APP, declaration)
    assert (view.state, view.values) == ("ok", {"autonomy_rules": [{"mode": "act"}]})
    with pytest.raises(owner_ceilings.CeilingWriteRefused, match="is required"):
        owner_ceilings.write_ceiling(
            APP, declaration, {"autonomy_rules": []}, view.revision, before_publish=_publish_nothing
        )
    owner_ceilings.write_ceiling(
        APP, declaration, {"mode": "observe"}, view.revision, before_publish=_publish_nothing
    )
    assert json.loads(_path().read_text(encoding="utf-8")) == {
        "mode": "observe",
        "slack_channel": "C1",
    }


def test_a_save_the_read_would_refuse_is_not_published() -> None:
    """Within every declared cap, escaped text can still pass the read's size cap."""
    labels = {f"k{i}": "界" * shape.PAIR_VALUE_MAX_CHARS for i in range(shape.ROWS_DEFAULT_MAX)}
    rules = [{"source": f"s{i}", "mode": "act", "label_match": labels} for i in range(10)]
    keys: list[list[str]] = []
    with pytest.raises(owner_ceilings.CeilingWriteRefused) as refused:
        owner_ceilings.write_ceiling(
            APP, _declared(), {"autonomy_rules": rules}, _revision(), before_publish=keys.append
        )
    assert refused.value.code == "owner_ceiling_too_large"
    assert keys == [] and not _path().exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX")
def test_a_fifo_at_the_name_is_unreadable_without_waiting_for_a_writer() -> None:
    """A sandbox that started before the file existed can create a FIFO at its name."""
    os.mkfifo(_path())
    assert owner_ceilings.read_ceiling(APP, _declared()).state == "unreadable"
    with pytest.raises(owner_ceilings.CeilingWriteRefused) as refused:
        owner_ceilings.write_ceiling(
            APP, _declared(), {"mode": "act"}, "", before_publish=_publish_nothing
        )
    assert refused.value.code == "owner_ceiling_unreadable"


def test_a_raising_audit_writes_nothing() -> None:
    def refuse(keys: list[str]) -> None:
        raise OSError("audit log unwritable")

    with pytest.raises(OSError, match="audit log unwritable"):
        owner_ceilings.write_ceiling(
            APP, _declared(), {"mode": "act"}, _revision(), before_publish=refuse
        )
    assert not _path().exists()


def test_a_file_core_does_not_serve_is_never_read_or_written() -> None:
    other = {**_declared(), "file": "ops_mission_control_secrets.json"}
    secret = config_dir() / "ops_mission_control_secrets.json"
    secret.write_text(json.dumps({"mode": "observe"}), encoding="utf-8")
    view = owner_ceilings.read_ceiling(APP, other)
    assert (view.state, view.error) == ("refused", owner_ceilings.IS_CREDENTIAL)
    assert "values" not in view.to_dict()
    with pytest.raises(owner_ceilings.CeilingWriteRefused):
        owner_ceilings.write_ceiling(
            APP, other, {"mode": "act"}, "", before_publish=_publish_nothing
        )
    assert json.loads(secret.read_text(encoding="utf-8")) == {"mode": "observe"}


# ── the routes ──────────────────────────────────────────────────────────────


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every Security Event Log row the routes write, the ``critical`` flag included."""
    written: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            written.append(dict(row))

    monkeypatch.setattr(owner_ceilings_routes, "sel", lambda: _Sel())
    return written


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    manifests = {APP: _manifest()}
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", manifests.get)
    monkeypatch.setattr(
        source_providers,
        "is_owner_dashboard_request",
        lambda request: request.get("owner_for_test") is True,
    )


def _routes_app(identity: str) -> web.Application:
    """The routes behind a stand-in for ``token_auth`` that sets one caller identity."""

    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if identity == "app":
            request["app"] = APP
        elif identity == "internal":
            request["internal_auth"] = True
        elif identity == "owner":
            request["owner_for_test"] = True
            request["user"] = "owner"
        return await handler(request)

    app = web.Application(middlewares=[auth])
    owner_ceilings_routes.register_owner_ceiling_routes(app)
    return app


async def _call(identity: str, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    async with TestClient(TestServer(_routes_app(identity))) as client:
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


_URL = f"/api/apps/{APP}/owner-ceilings"


@pytest.mark.asyncio
@pytest.mark.usefixtures("installed")
@pytest.mark.parametrize(
    ("identity", "code"),
    [
        ("app", "app_token_forbidden"),
        ("internal", "dashboard_session_required"),
        ("other-dashboard", "owner_only"),
    ],
)
async def test_only_the_owners_dashboard_reads_or_saves(
    identity: str, code: str, rows: list[dict[str, Any]]
) -> None:
    status, body = await _call(identity, "GET", _URL)
    assert (status, body.get("code")) == (403, code)
    status, body = await _call(
        identity, "PUT", f"{_URL}/{FILE}", {"values": {"mode": "act"}, "revision": ""}
    )
    assert (status, body.get("code")) == (403, code)
    assert not _path().exists()
    if identity != "other-dashboard":
        # The owner gate writes its own row for the third; the first two are this module's.
        assert [(r["operation"], r["outcome"]) for r in rows] == [
            ("apps.owner_ceilings.read", "denied"),
            ("apps.owner_ceilings.write", "denied"),
        ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("installed")
async def test_the_owner_reads_and_saves_and_each_save_is_audited(
    rows: list[dict[str, Any]],
) -> None:
    status, body = await _call("owner", "GET", _URL)
    assert status == 200
    (ceiling,) = body["ceilings"]
    assert (ceiling["file"], ceiling["state"], ceiling["values"]) == (FILE, "absent", {})
    status, body = await _call(
        "owner",
        "PUT",
        f"{_URL}/{FILE}",
        {"values": {"mode": "act"}, "revision": ceiling["revision"]},
    )
    assert status == 200 and body["values"] == {"mode": "act"}
    (allowed,) = rows
    assert (allowed["operation"], allowed["outcome"], allowed["critical"]) == (
        "apps.owner_ceilings.write",
        "allowed",
        True,
    )
    # The row names the keys the save replaced, never their values.
    assert allowed["resources"] == f"name={APP!r} file={FILE!r} keys=['autonomy_rules', 'mode']"
    status, body = await _call(
        "owner",
        "PUT",
        f"{_URL}/{FILE}",
        {"values": {"mode": "observe"}, "revision": ceiling["revision"]},
    )
    assert (status, body["code"]) == (409, "owner_ceiling_changed")
    assert rows[-1]["outcome"] == "denied" and rows[-1]["error"] == "owner_ceiling_changed"
    assert json.loads(_path().read_text(encoding="utf-8")) == {"mode": "act"}


@pytest.mark.asyncio
@pytest.mark.usefixtures("installed")
@pytest.mark.parametrize(
    ("path", "body", "status", "code"),
    [
        (
            f"{_URL}/{FILE}",
            {"values": {"mode": "all"}, "revision": ""},
            400,
            "owner_ceiling_invalid",
        ),
        (f"{_URL}/{FILE}", {"values": {"mode": "act"}}, 400, "owner_ceiling_invalid"),
        (f"{_URL}/{FILE}", ["mode"], 400, "bad_request"),
        (
            f"{_URL}/ops_mission_control_secrets.json",
            {"values": {}, "revision": ""},
            404,
            "owner_ceiling_not_declared",
        ),
        (
            f"/api/apps/not-installed/owner-ceilings/{FILE}",
            {"values": {}, "revision": ""},
            404,
            "app_not_installed",
        ),
    ],
)
async def test_every_refused_save_writes_nothing_and_a_denied_row(
    path: str, body: Any, status: int, code: str, rows: list[dict[str, Any]]
) -> None:
    got_status, got = await _call("owner", "PUT", path, body)
    assert (got_status, got["code"]) == (status, code)
    assert not _path().exists()
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", code)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("installed")
async def test_a_save_the_audit_cannot_record_is_not_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Unwritable:
        def log_api_access(self, **row: Any) -> None:
            if row.get("critical"):
                raise OSError("audit log unwritable")

    monkeypatch.setattr(owner_ceilings_routes, "sel", lambda: _Unwritable())
    status, body = await _call(
        "owner", "PUT", f"{_URL}/{FILE}", {"values": {"mode": "act"}, "revision": _revision()}
    )
    assert (status, body["code"]) == (500, "owner_ceiling_not_saved")
    assert not _path().exists()


@pytest.mark.asyncio
async def test_a_refused_file_is_read_as_refused_and_audited(
    monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]
) -> None:
    declaration = [{**DECLARATION[0], "file": "ops_mission_control_secrets.json"}]
    monkeypatch.setattr(
        "kiro_crew.apps.manager.get_app_manifest", {APP: _manifest(declaration)}.get
    )
    monkeypatch.setattr(
        source_providers,
        "is_owner_dashboard_request",
        lambda request: request.get("owner_for_test") is True,
    )
    status, body = await _call("owner", "GET", _URL)
    assert status == 200
    (ceiling,) = body["ceilings"]
    assert (ceiling["state"], ceiling["error"]) == ("refused", owner_ceilings.IS_CREDENTIAL)
    assert "values" not in ceiling
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", owner_ceilings.IS_CREDENTIAL)]


def test_the_segment_is_reserved_from_apps() -> None:
    assert "owner-ceilings" in CORE_APP_ROUTE_SEGMENTS
