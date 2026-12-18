"""Focused regression probe for non-capability materialization drift.

An empty review reaches ``put``'s no-op branch exactly when the drift sits in a
top-level key the projection does not rebuild. The review renders nothing for
such a key, so Save must not restamp the file as reviewed unless every
pass-through key on it is vouched for: inherited unchanged from the parent,
Crew's own derivation, or inert. An edit-carrying save stamps the same file and
is held to the same rule once the file has drifted.
"""

import json

import pytest
from agent_capabilities_helpers import _accepting_kiro_cli  # noqa: F401 -- autouse, by import
from test_agent_capabilities import (  # noqa: F401 -- editor is a pytest fixture used by name
    editor,
    save,
    spec_for,
)

from kiro_crew import agent_state
from kiro_crew.agent_capabilities import (
    CapabilityError,
    _digest,
    prepare_member_capabilities,
    reconcile_member_capabilities,
)


def _enrolled(service, home, specs):
    save(service, enroll=True)
    spec = spec_for(home, specs)
    return spec, spec["name"], specs / (spec["name"] + ".json")


@pytest.mark.parametrize(
    "key, value",
    [
        # Permission-shaped: an approval shortcut the review never lists.
        ("toolsSettings", {"shell": {"autoAllowReadonly": True}}),
        ("autoAllowReadonly", True),
        ("permissions", {"rules": [{"capability": "fsWrite", "effect": "allow"}]}),
        # Not permission-shaped, still ungoverned: a denylist on name shape misses these.
        ("toolsSettings", {"read": {"setting": "custom"}}),
        ("managedToolPolicy", {"deny": ["kirocrew-computer"]}),
        ("excludedTools", ["execute_bash"]),
        ("includeMcpJson", True),
        # A key no current release knows: the allowlist refuses it unread.
        ("futureField", {"anything": 1}),
    ],
)
def test_empty_review_refuses_ungoverned_drift(
    editor,  # noqa: F811 -- pytest fixture by name
    key,
    value,
):
    service, home, specs, _ = editor
    spec, target, path = _enrolled(service, home, specs)
    original_intent = agent_state.get_capabilities(target)
    spec[key] = value
    path.write_text(json.dumps(spec), encoding="utf-8")
    on_disk = path.read_bytes()
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")

    with pytest.raises(CapabilityError, match="unreviewable_drift") as refused:
        save(service)
    # The refusal names the file only: no key name or value leaves the service.
    assert refused.value.file == target + ".json"
    assert refused.value.status == 409

    # Refused before the intent or the file is touched: nothing was restamped.
    assert agent_state.get_capabilities(target) == original_intent
    assert path.read_bytes() == on_disk
    assert spec_for(home, specs) == spec
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")


def test_edit_carrying_save_refuses_ungoverned_drift(
    editor,  # noqa: F811 -- pytest fixture by name
):
    """The publish branch stamps the projected file too; drift is held to the same rule."""
    service, home, specs, _ = editor
    spec, target, path = _enrolled(service, home, specs)
    original_intent = agent_state.get_capabilities(target)
    # Not permission-shaped, so ``_align_permissions`` has nothing to say about it:
    # only the drift rule stands between this key and a reviewed stamp.
    spec["managedToolPolicy"] = {"deny": ["kirocrew-computer"]}
    path.write_text(json.dumps(spec), encoding="utf-8")
    on_disk = path.read_bytes()

    with pytest.raises(CapabilityError, match="unreviewable_drift"):
        save(service, [{"section": "tools", "id": "write", "action": "remove"}])

    assert agent_state.get_capabilities(target) == original_intent
    assert path.read_bytes() == on_disk
    assert spec_for(home, specs) == spec


def test_edit_carrying_save_stamps_inert_drift(editor):  # noqa: F811 -- pytest fixture by name
    """Inherited pass-through keys (``includeMcpJson`` here) never block a real edit."""
    service, home, specs, parent = editor
    assert "includeMcpJson" in parent
    spec, target, path = _enrolled(service, home, specs)
    spec["$schema"] = "https://example.invalid/agent-v1.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")

    save(service, [{"section": "tools", "id": "write", "action": "remove"}])

    repaired = spec_for(home, specs)
    assert repaired["name"] != target
    assert repaired["includeMcpJson"] == parent["includeMcpJson"]
    assert prepare_member_capabilities("A")["status"] == "unverified"


def test_empty_review_restamps_inert_drift(editor):  # noqa: F811 -- pytest fixture by name
    service, home, specs, parent = editor
    # The fixture parent carries ``includeMcpJson``; the fork inherits it unchanged,
    # which is exactly the pass-through shape the restamp must vouch for.
    assert "includeMcpJson" in parent
    spec, target, path = _enrolled(service, home, specs)
    original_intent = agent_state.get_capabilities(target)
    spec["$schema"] = "https://example.invalid/agent-v1.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    on_disk = path.read_bytes()
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")

    save(service)

    repaired_intent = agent_state.get_capabilities(target)
    assert path.read_bytes() == on_disk
    assert repaired_intent["revision"] != original_intent["revision"]
    assert repaired_intent["materialized"] == _digest(spec)
    assert repaired_intent["materialized"] != original_intent["materialized"]
    assert prepare_member_capabilities("A")["status"] == "unverified"


def test_empty_review_writes_a_new_spec_for_reviewed_section_drift(
    editor,  # noqa: F811 -- pytest fixture by name
):
    service, home, specs, _ = editor
    spec, target, path = _enrolled(service, home, specs)
    spec["tools"] = ["read", "write"]
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")

    save(service)

    repaired = spec_for(home, specs)
    assert repaired["name"] != target
    assert repaired["tools"] == ["read"]
    assert prepare_member_capabilities("A")["status"] == "unverified"


def _drop_parent_key(service, home, specs, parent, key):
    parent_value = parent[key]
    spec, target, path = _enrolled(service, home, specs)
    assert spec.get(key) == parent_value
    del spec[key]
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")
    return spec, target, path


def test_empty_review_refuses_a_deleted_parent_key(editor):  # noqa: F811 -- pytest fixture
    """Deleting a key is drift: an absent ``includeMcpJson`` reads as true in kiro-cli."""
    service, home, specs, parent = editor
    spec, target, path = _drop_parent_key(service, home, specs, parent, "includeMcpJson")
    original_intent = agent_state.get_capabilities(target)
    on_disk = path.read_bytes()

    with pytest.raises(CapabilityError, match="unreviewable_drift"):
        save(service)
    assert agent_state.get_capabilities(target) == original_intent
    assert path.read_bytes() == on_disk


def test_edit_carrying_save_refuses_a_deleted_parent_key(editor):  # noqa: F811 -- fixture
    service, home, specs, parent = editor
    # A deny list the fork inherits; deleting it from the fork lifts the denial.
    parent["managedToolPolicy"] = {"deny": ["kirocrew-computer"]}
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    spec, target, path = _drop_parent_key(service, home, specs, parent, "managedToolPolicy")
    original_intent = agent_state.get_capabilities(target)

    with pytest.raises(CapabilityError, match="unreviewable_drift"):
        save(service, [{"section": "tools", "id": "write", "action": "remove"}])
    assert agent_state.get_capabilities(target) == original_intent
    assert spec_for(home, specs) == spec


def _drop_key_from_both(service, home, specs, parent, key, value):
    parent[key] = value
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    spec, target, path = _enrolled(service, home, specs)
    assert spec.get(key) == value
    assert key in agent_state.get_capabilities(target)["reviewed_keys"]
    del parent[key]
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    del spec[key]
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")
    return spec, target, path


def test_empty_review_refuses_a_key_deleted_from_parent_and_file(editor):  # noqa: F811
    """A reviewed deny list gone from BOTH sides is still drift the review never showed."""
    service, home, specs, parent = editor
    spec, target, path = _drop_key_from_both(
        service, home, specs, parent, "managedToolPolicy", {"deny": ["kirocrew-computer"]}
    )
    original_intent = agent_state.get_capabilities(target)
    on_disk = path.read_bytes()

    with pytest.raises(CapabilityError, match="unreviewable_drift"):
        save(service)
    assert agent_state.get_capabilities(target) == original_intent
    assert path.read_bytes() == on_disk
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")


def test_edit_carrying_save_refuses_a_key_deleted_from_parent_and_file(editor):  # noqa: F811
    service, home, specs, parent = editor
    spec, target, path = _drop_key_from_both(
        service, home, specs, parent, "managedToolPolicy", {"deny": ["kirocrew-computer"]}
    )
    original_intent = agent_state.get_capabilities(target)

    with pytest.raises(CapabilityError, match="unreviewable_drift"):
        save(service, [{"section": "tools", "id": "write", "action": "remove"}])
    assert agent_state.get_capabilities(target) == original_intent
    assert spec_for(home, specs) == spec


def test_stamp_records_the_reviewed_keys(editor):  # noqa: F811 -- pytest fixture by name
    service, home, specs, _ = editor
    spec, target, _path = _enrolled(service, home, specs)
    assert agent_state.get_capabilities(target)["reviewed_keys"] == sorted(spec)


def test_every_stamp_refreshes_the_reviewed_keys(editor):  # noqa: F811 -- pytest fixture
    """A baseline an older release wrote is replaced on the first save, never read stale."""
    service, home, specs, _ = editor
    _spec, target, _path = _enrolled(service, home, specs)
    with agent_state._locked():
        state = agent_state._read(strict=True)
        state[target]["capabilities"]["reviewed_keys"] = ["aKeyNoFileEverHad"]
        agent_state._write(state)
    assert agent_state.get_capabilities(target)["reviewed_keys"] == ["aKeyNoFileEverHad"]

    save(service, [{"section": "tools", "id": "read", "action": "remove"}])

    spec = spec_for(home, specs)
    assert agent_state.get_capabilities(spec["name"])["reviewed_keys"] == sorted(spec)


def test_permissions_removed_for_an_old_cli_is_vouched(editor, monkeypatch):  # noqa: F811
    """On a release that refuses ``permissions``, Crew itself drops the block."""
    from kiro_crew import kiro_cli
    from kiro_crew.agent_sdk.drivers.acp import derived_agent_permissions

    service, home, specs, parent = editor
    parent["permissions"] = derived_agent_permissions(parent["allowedTools"], "parent")
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    monkeypatch.setattr(kiro_cli, "spec_permissions_supported", lambda _version: False)
    save(service, enroll=True)
    # A tools edit re-aligns permissions, which this release removes.
    save(service, [{"section": "tools", "id": "read", "action": "remove"}])
    spec = spec_for(home, specs)
    target, path = spec["name"], specs / (spec["name"] + ".json")
    assert "permissions" not in spec
    spec["$schema"] = "https://example.invalid/agent-v1.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")

    save(service)

    assert agent_state.get_capabilities(target)["materialized"] == _digest(spec)


def test_permissions_removed_for_a_missing_bundled_engine_is_vouched(
    editor, monkeypatch  # noqa: F811 -- fixture
):
    """On the bundle route the writer and the vouch read the SAME gate.

    ``agent.kas_bundle`` on, no engine installed, an accepting kiro-cli: the
    writer removes ``permissions`` because the engine cannot vouch for it, so the
    missing key is Crew's output and a later save must not call it a hand edit.
    """
    from kiro_crew import kiro_cli
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.agent_sdk.drivers.acp import derived_agent_permissions

    service, home, specs, parent = editor
    parent["permissions"] = derived_agent_permissions(parent["allowedTools"], "parent")
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.agent_sdk.backend_install._kas_bundle_route", lambda: True)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
    monkeypatch.setattr(kiro_cli, "resolve_kiro_cli", lambda: "/opt/kiro/bin/kiro-cli")
    monkeypatch.setattr(kiro_cli, "spec_permissions_supported", lambda _version: True)
    save(service, enroll=True)
    save(service, [{"section": "tools", "id": "read", "action": "remove"}])
    spec = spec_for(home, specs)
    target, path = spec["name"], specs / (spec["name"] + ".json")
    assert "permissions" not in spec
    spec["$schema"] = "https://example.invalid/agent-v1.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")

    save(service)

    assert agent_state.get_capabilities(target)["materialized"] == _digest(spec)


def _move_generation():
    """What a gateway restart or a ceiling install does to a saved generation."""
    from kiro_crew.platform.context import current_context, set_context

    set_context(current_context())


def _refusal(action):
    """The code *action* was refused with, or ``None`` when it went through."""
    try:
        action()
    except CapabilityError as exc:
        return exc.code
    return None


def _add_server(spec):
    spec["mcpServers"]["extra"] = {"command": "extra", "args": []}
    spec["allowedTools"] = [*spec["allowedTools"], "@extra"]


def _repoint_server(spec):
    spec["mcpServers"]["search"]["command"] = "/moved/search"


@pytest.mark.parametrize("permissions", [False, True])
@pytest.mark.parametrize("change", [_add_server, _repoint_server])
def test_outside_edit_is_named_once_the_governance_generation_moved(
    editor,  # noqa: F811 -- pytest fixture by name
    change,
    permissions,
):
    """A changed file keeps a stale generation for good, so the check names the change.

    The fork refresh stops at the changed file before it saves, and a save is the
    one writer of the generation. Naming the stale generation instead leaves the
    Approvals section with no review to offer.

    With a ``permissions`` block the file is the shape a current kiro-cli gets: an
    outside writer that adds an approval leaves the block Crew derived for the
    reviewed approvals, which the repair writes back unchanged.
    """
    service, home, specs, parent = editor
    if permissions:
        parent["permissions"] = {"rules": []}
        (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    spec, _target, path = _enrolled(service, home, specs)
    assert ("permissions" in spec) is permissions
    change(spec)
    path.write_text(json.dumps(spec), encoding="utf-8")
    _move_generation()

    with pytest.raises(CapabilityError, match="materialization_changed"):
        reconcile_member_capabilities("A")
    with pytest.raises(CapabilityError, match="materialization_changed"):
        prepare_member_capabilities("A")
    runtime = service.get("A")["runtime"]
    assert (runtime["status"], runtime["error_code"]) == ("failed", "materialization_changed")

    # Review change, then Save, on an empty draft.
    assert _refusal(lambda: save(service)) is None

    assert prepare_member_capabilities("A")["status"] == "unverified"
    reconcile_member_capabilities("A")
    assert "error_code" not in service.get("A")["runtime"]


def test_unchanged_file_with_a_stale_generation_still_reads_pending(
    editor,  # noqa: F811 -- pytest fixture by name
):
    service, home, specs, _ = editor
    _enrolled(service, home, specs)
    _move_generation()

    with pytest.raises(CapabilityError, match="governance_reconciliation_pending"):
        prepare_member_capabilities("A")


def test_hand_edited_permissions_beside_an_outside_approval_still_need_review(
    editor,  # noqa: F811 -- pytest fixture by name
):
    """A block that is neither derivation is a hand edit, changed approvals or not."""
    service, home, specs, parent = editor
    parent["permissions"] = {"rules": []}
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    spec, target, path = _enrolled(service, home, specs)
    original_intent = agent_state.get_capabilities(target)
    _add_server(spec)
    spec["permissions"] = {"rules": [{"capability": "fsWrite", "effect": "allow"}]}
    path.write_text(json.dumps(spec), encoding="utf-8")
    on_disk = path.read_bytes()

    with pytest.raises(CapabilityError, match="alternate_permissions_require_review"):
        save(service)

    assert agent_state.get_capabilities(target) == original_intent
    assert path.read_bytes() == on_disk
