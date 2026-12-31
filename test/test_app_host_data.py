"""``permissions.hostData`` (seam level 39): the profile registry and the artifact library.

What is pinned, per ruling D8 A ("align everything with the built-in version and go
through the gateway"): each seam exists only for a manifest that declares its entry; every
call re-reads that declaration, the owner's approved set and the owner's sealed enable,
a refusal touches nothing and writes one denial row, and every admitted call writes
exactly one row however it leaves; the registry is read, and edited
only inside the registry's own lock, under the registry's own rules; the artifact library
is listed and read, never written, every read through a pinned, no-follow open; and the
grant is shown at install, disclosed before a store install, held to the wheel copy at
adoption but for an entry only the owner approves, which the adoption carries held
(``test_builtin_host_data_owner_only.py``), and counted by the pin tool.
"""

# guard-tier: not a member -- the shipped permissions it reads are the pin row's frozen copy

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from conftest import requires_symlinks
from kiro_crew import aws_consent, platform_compat
from kiro_crew.apps import artifact_library_sdk as lib
from kiro_crew.apps import aws_profiles_sdk as reg
from kiro_crew.apps import host_data_grants as grants
from kiro_crew.apps import host_exec_grants, manager
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.artifacts import ArtifactNotFoundError, ArtifactStore, ArtifactValidationError
from kiro_crew.deploy import profiles
from kiro_crew.testing.links import make_dir_link

APP = "cloud-app"


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, Any]:
    """The app declares every entry and the owner's enable stands; each switchable."""
    state: dict[str, Any] = {"entries": list(grants.DECLARABLE), "enabled": True}

    def _manifest(name: str) -> AppManifest | None:
        if name != APP:
            return None
        if isinstance(state.get("broken"), Exception):
            raise state["broken"]
        perms = {"hostData": list(state["entries"])}
        return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})

    def _approved(name, family, read_declared):
        declared = read_declared() or []
        held = state.get("approved")
        return [e for e in declared if held is None or e in held]

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(manager, "staged_app_grants", _approved)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: state["enabled"])
    return state


def _refused(rows: list[dict[str, Any]], reason: str) -> None:
    assert rows and rows[-1]["outcome"] == "denied" and rows[-1]["error"] == reason, rows
    assert rows[-1]["caller"] == f"app:{APP}" and rows[-1]["source"] == "app_context"


def _allowed(rows: list[dict[str, Any]], operation: str) -> None:
    assert rows and rows[-1]["outcome"] == "allowed" and rows[-1]["operation"] == operation
    assert rows[-1]["caller"] == f"app:{APP}"


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_a_list_of_table_entries_declares_the_grant() -> None:
    perms = Permissions.from_dict({"hostData": ["artifacts.read"]})
    assert perms.hostData == ["artifacts.read"] and not perms.bad_host_data
    assert perms.to_dict()["hostData"] == ["artifacts.read"]
    assert perms.list_errors() == []
    for value in (True, "artifacts.read", [3]):
        perms = Permissions.from_dict({"hostData": value})
        assert perms.hostData == [] and perms.bad_host_data
        assert "permissions.hostData must be an array of strings" in perms.list_errors()
    assert grants.host_data_errors(["artifacts.write"])
    assert grants.host_data_errors(["artifacts.read", "artifacts.read"])
    assert grants.host_data_errors(list(grants.DECLARABLE)) == []
    assert grants.declared_host_data(["artifacts.read", "x", "awsProfiles.read"]) == [
        "awsProfiles.read",
        "artifacts.read",
    ]


def test_each_context_seam_needs_its_own_entry(tmp_path) -> None:
    def _ctx(entries: Any):
        return build_app_context(APP, tmp_path, permissions={"hostData": entries})

    assert isinstance(_ctx(["awsProfiles.read"]).aws_profiles, reg.AwsProfilesSDK)
    assert isinstance(_ctx(["awsProfiles.edit"]).aws_profiles, reg.AwsProfilesSDK)
    assert _ctx(["awsProfiles.read"]).artifact_library is None
    assert isinstance(_ctx(["artifacts.read"]).artifact_library, lib.ArtifactLibrarySDK)
    assert _ctx(["artifacts.read"]).aws_profiles is None
    for entries in (None, True, [], ["artifacts.write"]):
        ctx = _ctx(entries)
        assert ctx.aws_profiles is None and ctx.artifact_library is None


def test_an_entry_the_owner_approves_after_an_update_works_with_no_restart(
    granted, rows, store, tmp_path
) -> None:
    """The hook context is built once: its seams follow the declaration, each call the approval.

    ``approved_manifest_permissions`` is what the gateway hands the context builder; an
    update that added the entries is held for the owner, and their approval on the app's
    page reaches the context that already exists.
    """
    from kiro_crew.apps.manager_records import approved_manifest_permissions

    _make(store, "doc", "<p>doc</p>", "2026-01-01T00:00:00+00:00")
    granted["approved"] = set()
    info = {"name": APP, "manifest": {"permissions": {"hostData": list(grants.DECLARABLE)}}}
    perms = approved_manifest_permissions(info)
    assert perms["hostData"] == list(grants.DECLARABLE)
    ctx = build_app_context(APP, tmp_path / "data", permissions=perms)
    assert ctx.aws_profiles is not None and ctx.artifact_library is not None
    with pytest.raises(grants.HostDataRefused) as raised:
        ctx.artifact_library.read("doc")
    assert raised.value.reason == grants.NOT_APPROVED
    granted["approved"] = set(grants.DECLARABLE)
    assert ctx.artifact_library.read("doc")["content"] == "<p>doc</p>"
    _allowed(rows, "artifact_library_read")


def test_the_family_is_staged_and_an_added_entry_waits_for_the_owner(granted, rows) -> None:
    from kiro_crew.apps.point_grants import explicit_only_grant_families, point_grant_families

    assert grants.GRANT_KEY in point_grant_families()
    assert grants.GRANT_KEY in explicit_only_grant_families()
    granted["approved"] = {"awsProfiles.read"}
    manifest = {"permissions": {"hostData": ["awsProfiles.read", "artifacts.read", "x"]}}
    assert grants.host_data_grant_row(APP, manifest) == {
        "hostDataGrant": {"approved": ["awsProfiles.read"], "staged": ["artifacts.read"]}
    }
    assert grants.host_data_grant_row(APP, {"permissions": {}}) == {}
    with pytest.raises(grants.HostDataRefused) as raised:
        lib.ArtifactLibrarySDK(APP).list()
    assert raised.value.reason == grants.NOT_APPROVED
    _refused(rows, grants.NOT_APPROVED)


# ── the grant on every call ─────────────────────────────────────────────────


@pytest.fixture()
def aws_names() -> dict[str, Any]:
    """What the stubbed AWS CLI reports (``names``, or None when it cannot be asked)."""
    return {"names": ["work", "play", "ops"]}


@pytest.fixture()
def registry_home(tmp_path, monkeypatch, aws_names) -> Path:
    """A throwaway data home for the registry, with the AWS CLI's profiles stubbed."""
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setattr(profiles, "config_dir", lambda: home)
    monkeypatch.setattr(profiles, "discover_aws_profiles", lambda: aws_names["names"])
    return home


def _registry_file(home: Path) -> Path:
    return home / "deploy" / "profiles.json"


def _seed(home: Path, names: list[str], default: str = "") -> None:
    path = _registry_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [profiles.make_entry(n, "eu-west-1") for n in names]
    path.write_text(json.dumps({"version": 2, "profiles": entries, "default": default}))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"entries": []}, grants.NOT_DECLARED),
        ({"approved": set()}, grants.NOT_APPROVED),
        ({"enabled": False}, grants.NOT_ENABLED),
        ({"broken": OSError("unreadable")}, grants.NOT_ENABLED),
    ],
)
def test_every_call_needs_the_declaration_the_approval_and_the_enable(
    granted, rows, registry_home, tmp_path, monkeypatch, change, reason
) -> None:
    store = ArtifactStore(tmp_path / "artifacts")
    store.create(name="Report", content="<p>hi</p>")
    monkeypatch.setattr("kiro_crew.artifacts.get_default_store", lambda: store)
    _seed(registry_home, ["work"], "work")
    before = _registry_file(registry_home).read_bytes()
    granted.update(change)
    calls = (
        lambda: reg.AwsProfilesSDK(APP).registry(),
        lambda: reg.AwsProfilesSDK(APP).discover(),
        lambda: reg.AwsProfilesSDK(APP).add(["play"]),
        lambda: reg.AwsProfilesSDK(APP).remove(["work"]),
        lambda: lib.ArtifactLibrarySDK(APP).list(),
        lambda: lib.ArtifactLibrarySDK(APP).read("report"),
    )
    for call in calls:
        rows.clear()
        with pytest.raises(grants.HostDataRefused) as raised:
            call()
        assert raised.value.reason == reason
        _refused(rows, reason)
        assert len(rows) == 1
    assert _registry_file(registry_home).read_bytes() == before


def test_edit_needs_its_own_entry(granted, rows, registry_home) -> None:
    granted["entries"] = ["awsProfiles.read"]
    assert reg.AwsProfilesSDK(APP).registry()["profiles"] == []
    with pytest.raises(grants.HostDataRefused) as raised:
        reg.AwsProfilesSDK(APP).add(["work"])
    assert raised.value.reason == grants.NOT_DECLARED
    assert not _registry_file(registry_home).exists()


# ── the profile registry ────────────────────────────────────────────────────


def test_the_reads_answer_the_registry_and_its_helpers(
    granted, rows, registry_home, aws_names
) -> None:
    _seed(registry_home, ["work", "play"], "play")
    sdk = reg.AwsProfilesSDK(APP)
    snapshot = sdk.registry()
    assert [p["name"] for p in snapshot["profiles"]] == ["work", "play"]
    assert snapshot["default"] == "play"
    snapshot["profiles"].clear()
    assert len(sdk.registry()["profiles"]) == 2, "the answer is a copy"
    _allowed(rows, "aws_profiles_read")
    assert sdk.resolve("") == ("play", "eu-west-1")
    assert sdk.resolve("work") == ("work", "eu-west-1")
    assert sdk.resolve("nobody") is None
    with pytest.raises(grants.HostDataRefused) as raised:
        sdk.resolve("-bad")
    assert raised.value.reason == reg.INVALID_NAMES
    assert sdk.discover() == ["work", "play", "ops"]
    aws_names["names"] = None
    assert sdk.discover() is None
    assert "Statement" in json.loads(sdk.drive_policy())
    assert all("work" not in row.get("resources", "") for row in rows), "no name is logged"


def test_the_registry_read_hands_over_exactly_the_disclosed_fields(
    granted, rows, registry_home
) -> None:
    """Name, region and account id per entry, and the default: no note, no verify time."""
    path = _registry_file(registry_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = profiles.make_entry(
        "work",
        "eu-west-1",
        account="123456789012",
        verified_at="2026-12-01T00:00:00Z",
        note="private note",
    )
    path.write_text(json.dumps({"version": 2, "profiles": [entry], "default": "work"}))
    snapshot = reg.AwsProfilesSDK(APP).registry()
    assert snapshot == {
        "profiles": [{"name": "work", "region": "eu-west-1", "account": "123456789012"}],
        "default": "work",
    }
    assert all(set(e) == set(reg.REGISTRY_ENTRY_FIELDS) for e in snapshot["profiles"])
    assert "private note" not in json.dumps(snapshot)


def test_add_registers_reported_names_under_the_lock(
    granted, rows, registry_home, monkeypatch
) -> None:
    held: list[bool] = []
    real = profiles.locked_registry

    def _watched():
        manager_ = real()

        class _Ctx:
            def __enter__(self):
                held.append(True)
                return manager_.__enter__()

            def __exit__(self, *exc):
                return manager_.__exit__(*exc)

        return _Ctx()

    monkeypatch.setattr(profiles, "locked_registry", _watched)
    _seed(registry_home, ["work"])
    answer = reg.AwsProfilesSDK(APP).add(["work", "play"], {"play": "us-gov-west-1"})
    assert answer == {"added": ["play"], "skipped": ["work"]}
    assert held == [True]
    stored = json.loads(_registry_file(registry_home).read_text())
    assert [(p["name"], p["region"], p["account"]) for p in stored["profiles"]] == [
        ("work", "eu-west-1", ""),
        ("play", "us-gov-west-1", ""),
    ]
    assert stored["default"] == "work", "an empty default names the first registered profile"
    _allowed(rows, "aws_profiles_add")


def test_add_keeps_the_registry_cap(granted, registry_home, aws_names) -> None:
    names = [f"p{i}" for i in range(profiles.MAX_PROFILES)]
    _seed(registry_home, names[:-1])
    aws_names["names"] = [*names, "extra"]
    answer = reg.AwsProfilesSDK(APP).add([names[-1], "extra"])
    assert answer == {"added": [names[-1]], "skipped": ["extra"]}
    assert len(json.loads(_registry_file(registry_home).read_text())["profiles"]) == 50


@pytest.mark.parametrize(
    ("names", "regions", "reason"),
    [
        (["intruder"], None, reg.UNKNOWN_PROFILE),
        (["-x"], None, reg.INVALID_NAMES),
        (["a b"], None, reg.INVALID_NAMES),
        (["p\x00"], None, reg.INVALID_NAMES),
        ([], None, reg.INVALID_NAMES),
        ("work", None, reg.INVALID_NAMES),
        (["work", "work"], None, reg.INVALID_NAMES),
        (["work"], {"work": "EU-WEST-1"}, reg.INVALID_REGION),
        (["work"], {"play": "eu-west-1"}, reg.INVALID_REGION),
        (["work"], ["eu-west-1"], reg.INVALID_REGION),
    ],
)
def test_add_refuses_what_the_registry_would_not_keep(
    granted, rows, registry_home, names, regions, reason
) -> None:
    with pytest.raises(grants.HostDataRefused) as raised:
        reg.AwsProfilesSDK(APP).add(names, regions)
    assert raised.value.reason == reason
    _refused(rows, reason)
    assert not _registry_file(registry_home).exists()


def test_add_refuses_when_the_cli_cannot_be_asked(granted, rows, registry_home, aws_names) -> None:
    aws_names["names"] = None
    with pytest.raises(grants.HostDataRefused) as raised:
        reg.AwsProfilesSDK(APP).add(["work"])
    assert raised.value.reason == reg.PROFILES_UNAVAILABLE
    _refused(rows, reg.PROFILES_UNAVAILABLE)
    assert not _registry_file(registry_home).exists()


def test_an_unreadable_registry_is_never_saved_over(
    granted, rows, registry_home, monkeypatch
) -> None:
    _seed(registry_home, ["work"])
    before = _registry_file(registry_home).read_bytes()

    def _unreadable(path, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(profiles, "read_bytes_with_retry", _unreadable)
    with pytest.raises(grants.HostDataRefused) as raised:
        reg.AwsProfilesSDK(APP).add(["play"])
    assert raised.value.reason == reg.REGISTRY_UNREADABLE
    _refused(rows, reg.REGISTRY_UNREADABLE)
    assert _registry_file(registry_home).read_bytes() == before


def test_a_corrupt_registry_is_moved_aside_before_an_add(granted, registry_home) -> None:
    path = _registry_file(registry_home)
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert reg.AwsProfilesSDK(APP).add(["play"]) == {"added": ["play"], "skipped": []}
    aside = [p for p in path.parent.iterdir() if p.name.startswith("profiles.json.corrupt-")]
    assert len(aside) == 1 and aside[0].read_text() == "{not json"


def test_remove_withdraws_consent_first_and_repoints_the_default(
    granted, rows, registry_home, monkeypatch
) -> None:
    _seed(registry_home, ["work", "play"], "work")
    order: list[str] = []

    def _revoke(name):
        order.append(f"revoke {name}")
        assert "work" in _registry_file(registry_home).read_text(), "withdrawn first"
        return ["s3"]

    monkeypatch.setattr(aws_consent, "revoke_for_profile", _revoke)
    answer = reg.AwsProfilesSDK(APP).remove(["work", "gone"])
    assert answer == {"removed": ["work"], "skipped": ["gone"], "consentWithdrawn": ["s3"]}
    assert order == ["revoke work"], "only a registered name's grants are withdrawn"
    stored = json.loads(_registry_file(registry_home).read_text())
    assert [p["name"] for p in stored["profiles"]] == ["play"]
    assert stored["default"] == "play"
    _allowed(rows, "aws_profiles_remove")


def test_a_removal_withdraws_consent_from_the_locked_registry_not_a_degraded_read(
    granted, rows, registry_home, monkeypatch
) -> None:
    """A transient read failure degrades the readers' answer to empty; the removal never uses it."""
    _seed(registry_home, ["work", "play"], "work")
    withdrawn: list[str] = []

    def _revoke(name):
        withdrawn.append(name)
        return ["s3"]

    def _degraded():
        return {"version": 2, "profiles": [], "default": ""}

    monkeypatch.setattr(aws_consent, "revoke_for_profile", _revoke)
    monkeypatch.setattr(profiles, "load_registry", _degraded)
    answer = reg.AwsProfilesSDK(APP).remove(["work"])
    assert answer["removed"] == ["work"] and answer["consentWithdrawn"] == ["s3"]
    assert withdrawn == ["work"], "the removed entry's consent is withdrawn"


def test_a_removal_from_a_registry_that_cannot_be_read_refuses(
    granted, rows, registry_home, monkeypatch
) -> None:
    _seed(registry_home, ["work"], "work")
    before = _registry_file(registry_home).read_bytes()
    revoked: list[str] = []
    monkeypatch.setattr(aws_consent, "revoke_for_profile", lambda name: revoked.append(name))

    def _unreadable(*_args, **_kwargs):
        raise PermissionError("transient")

    monkeypatch.setattr(profiles, "read_bytes_with_retry", _unreadable)
    with pytest.raises(grants.HostDataRefused) as raised:
        reg.AwsProfilesSDK(APP).remove(["work"])
    assert raised.value.reason == reg.REGISTRY_UNREADABLE
    _refused(rows, reg.REGISTRY_UNREADABLE)
    assert revoked == [] and _registry_file(registry_home).read_bytes() == before


def test_a_consent_withdrawal_that_fails_keeps_the_profile(
    granted, rows, registry_home, monkeypatch
) -> None:
    _seed(registry_home, ["work"], "work")
    before = _registry_file(registry_home).read_bytes()

    def _unwritable(name):
        raise OSError("consent store unwritable")

    monkeypatch.setattr(aws_consent, "revoke_for_profile", _unwritable)
    with pytest.raises(grants.HostDataRefused) as raised:
        reg.AwsProfilesSDK(APP).remove(["work"])
    assert raised.value.reason == reg.CONSENT_UNWRITABLE
    _refused(rows, reg.CONSENT_UNWRITABLE)
    assert _registry_file(registry_home).read_bytes() == before


# ── the artifact library ────────────────────────────────────────────────────


@pytest.fixture()
def store(tmp_path, monkeypatch) -> ArtifactStore:
    real = ArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr("kiro_crew.artifacts.get_default_store", lambda: real)
    return real


def _make(store: ArtifactStore, slug: str, content: str, updated_at: str) -> Path:
    store.create(name=slug.title(), content=content, slug=slug, tags=["t"])
    meta = store.root / slug / "meta.json"
    data = json.loads(meta.read_text())
    data["updated_at"] = updated_at
    meta.write_text(json.dumps(data))
    return store.root / slug


def _tree(root: Path) -> dict[str, tuple[int, int, str]]:
    """Every file under *root*: size, mtime and digest, so a write anywhere shows."""
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            st = path.stat()
            out[str(path.relative_to(root))] = (
                st.st_size,
                st.st_mtime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return out


def test_the_library_lists_and_reads_and_writes_nothing(granted, rows, store) -> None:
    _make(store, "older", "<p>old</p>", "2026-01-01T00:00:00+00:00")
    _make(store, "newer", "<p>new</p>", "2026-02-01T00:00:00+00:00")
    meta = store.root / "older" / "meta.json"
    legacy = json.loads(meta.read_text())
    legacy.pop("events", None)
    legacy["events_backfilled"] = False
    meta.write_text(json.dumps(legacy))
    before = _tree(store.root)
    sdk = lib.ArtifactLibrarySDK(APP)
    listed = sdk.list()
    assert [r["slug"] for r in listed] == ["newer", "older"]
    assert listed[0]["name"] == "Newer" and listed[0]["tags"] == ["t"]
    assert "content" not in listed[0]
    _allowed(rows, "artifact_library_list")
    record = sdk.read("older")
    assert record["content"] == "<p>old</p>" and record["sourceMissing"] is False
    _allowed(rows, "artifact_library_read")
    assert _tree(store.root) == before, "a read backfilled, tokened or rewrote nothing"


def test_a_read_holds_the_stores_lock_across_record_and_content(
    granted, store, monkeypatch
) -> None:
    """A save takes the same lock, so it cannot land between the two reads."""
    _make(store, "doc", "<p>doc</p>", "2026-01-01T00:00:00+00:00")
    real = lib.ArtifactLibrarySDK._read_current
    held: list[bool] = []

    def _watched(self, pinned, slug):
        held.append(store._lock.locked())
        return real(self, pinned, slug)

    monkeypatch.setattr(lib.ArtifactLibrarySDK, "_read_current", _watched)
    assert lib.ArtifactLibrarySDK(APP).read("doc")["content"] == "<p>doc</p>"
    assert held == [True]
    assert not store._lock.locked()


def test_a_missing_or_malformed_slug_answers_the_stores_errors(granted, rows, store) -> None:
    sdk = lib.ArtifactLibrarySDK(APP)
    assert sdk.NotFound is ArtifactNotFoundError and sdk.Invalid is ArtifactValidationError
    with pytest.raises(ArtifactNotFoundError):
        sdk.read("absent")
    with pytest.raises(ArtifactValidationError):
        sdk.read("../escape")
    _refused(rows, "invalid_slug")
    assert len(rows) == 2
    assert sdk.is_slug("report") and not sdk.is_slug("../x") and not sdk.is_slug(3)


@pytest.mark.parametrize("gone", ["directory", "meta.json", "current.html"])
def test_an_admitted_read_of_a_missing_artifact_writes_one_not_found_row(
    granted, rows, store, gone
) -> None:
    """An app probing for slugs leaves a row for each probe, whichever exit it reaches."""
    artifact = _make(store, "doc", "<p>doc</p>", "2026-01-01T00:00:00+00:00")
    if gone == "directory":
        slug = "absent"
    else:
        slug = "doc"
        (artifact / gone).unlink()
    rows.clear()
    with pytest.raises(ArtifactNotFoundError):
        lib.ArtifactLibrarySDK(APP).read(slug)
    assert len(rows) == 1, rows
    assert rows[0]["outcome"] == grants.NOT_FOUND
    assert rows[0]["operation"] == "artifact_library_read"
    assert rows[0]["resources"] == f"slug={slug}" and rows[0]["caller"] == f"app:{APP}"


def test_an_unreadable_library_root_listing_is_refused_with_one_row(
    granted, rows, store, monkeypatch
) -> None:
    _make(store, "doc", "<p>doc</p>", "2026-01-01T00:00:00+00:00")

    def _fails(self):
        raise PermissionError("denied")

    monkeypatch.setattr(platform_compat.PinnedDirectory, "names", _fails)
    with pytest.raises(grants.HostDataRefused) as raised:
        lib.ArtifactLibrarySDK(APP).list()
    assert raised.value.reason == lib.UNREADABLE
    _refused(rows, lib.UNREADABLE)
    assert len(rows) == 1


# ── one row per admitted call ───────────────────────────────────────────────


class _Unexpected(RuntimeError):
    pass


@pytest.mark.parametrize(
    ("raised", "row"),
    [
        (None, ("allowed", "")),
        (grants.HostDataRefused("some_reason"), ("denied", "some_reason")),
        (KeyError("k"), ("mapped", "mapped_error")),
        (_Unexpected("boom"), ("error", "_Unexpected")),
    ],
)
def test_an_admitted_call_writes_exactly_one_row_however_it_leaves(
    granted, rows, raised, row
) -> None:
    with pytest.raises(type(raised)) if raised else contextlib.nullcontext():
        with grants.admitted(
            APP, grants.ARTIFACTS_READ, "op", outcomes={KeyError: ("mapped", "mapped_error")}
        ) as call:
            call.resources = "n=1"
            if raised:
                raise raised
    assert len(rows) == 1, rows
    assert (rows[0]["outcome"], rows[0]["error"]) == row
    assert rows[0]["resources"] == "n=1" and rows[0]["operation"] == "op"


def test_a_refused_call_runs_no_body_and_writes_one_denial(granted, rows) -> None:
    granted["enabled"] = False
    ran: list[bool] = []
    with pytest.raises(grants.HostDataRefused):
        with grants.admitted(APP, grants.ARTIFACTS_READ, "op"):
            ran.append(True)
    assert ran == []
    _refused(rows, grants.NOT_ENABLED)
    assert len(rows) == 1


def test_an_edit_whose_backend_raises_still_writes_its_row(
    granted, rows, registry_home, monkeypatch
) -> None:
    def _broken():
        raise _Unexpected("cli")

    monkeypatch.setattr(profiles, "discover_aws_profiles", _broken)
    with pytest.raises(_Unexpected):
        reg.AwsProfilesSDK(APP).add(["work"])
    assert len(rows) == 1, rows
    assert rows[0]["outcome"] == "error" and rows[0]["error"] == "_Unexpected"
    assert rows[0]["resources"] == "names=1"


def test_a_link_at_the_slug_is_refused_and_left_out(granted, rows, store, tmp_path) -> None:
    """A symlink on POSIX and a junction on Windows: the open refuses it."""
    _make(store, "real", "<p>real</p>", "2026-01-01T00:00:00+00:00")
    outside = tmp_path / "outside"
    _make(ArtifactStore(outside), "evil", "<p>outside</p>", "2026-03-01T00:00:00+00:00")
    make_dir_link(store.root / "evil", outside / "evil")
    sdk = lib.ArtifactLibrarySDK(APP)
    assert [r["slug"] for r in sdk.list()] == ["real"]
    with pytest.raises(grants.HostDataRefused) as raised:
        sdk.read("evil")
    assert raised.value.reason == lib.LINK_REFUSED
    _refused(rows, lib.LINK_REFUSED)


@pytest.mark.parametrize("leaf", ["meta.json", "current.html"])
@pytest.mark.parametrize(
    "shape", [pytest.param("symlink", marks=requires_symlinks), "hardlink", "dir_link"]
)
def test_a_linked_record_file_is_refused(granted, rows, store, tmp_path, leaf, shape) -> None:
    """A file symlink, a hard link, and a directory link (a junction on Windows) at the name."""
    artifact = _make(store, "doc", "<p>doc</p>", "2026-01-01T00:00:00+00:00")
    decoy = tmp_path / f"decoy-{leaf}"
    decoy.write_bytes((artifact / leaf).read_bytes())
    (artifact / leaf).unlink()
    if shape == "symlink":
        (artifact / leaf).symlink_to(decoy)
    elif shape == "hardlink":
        os.link(decoy, artifact / leaf)
    else:
        decoy_dir = tmp_path / f"decoy-dir-{leaf}"
        decoy_dir.mkdir()
        make_dir_link(artifact / leaf, decoy_dir)
    sdk = lib.ArtifactLibrarySDK(APP)
    with pytest.raises(grants.HostDataRefused) as raised:
        sdk.read("doc")
    assert raised.value.reason == lib.UNREADABLE
    _refused(rows, lib.UNREADABLE)
    if leaf == "meta.json":
        assert sdk.list() == []


@pytest.mark.parametrize("leaf", ["meta.json", "current.html"])
def test_a_record_file_that_is_not_utf8_is_refused(granted, rows, store, leaf) -> None:
    """A corrupt record costs that artifact, never the whole listing, and is refused."""
    _make(store, "good", "<p>good</p>", "2026-01-01T00:00:00+00:00")
    artifact = _make(store, "bad", "<p>bad</p>", "2026-02-01T00:00:00+00:00")
    (artifact / leaf).write_bytes(b"\xff\xfe not utf-8")
    sdk = lib.ArtifactLibrarySDK(APP)
    listed = [r["slug"] for r in sdk.list()]
    assert listed == (["good"] if leaf == "meta.json" else ["bad", "good"])
    rows.clear()
    with pytest.raises(grants.HostDataRefused) as raised:
        sdk.read("bad")
    assert raised.value.reason == lib.UNREADABLE
    _refused(rows, lib.UNREADABLE)
    assert len(rows) == 1


def test_a_record_under_another_slug_is_refused(granted, rows, store) -> None:
    artifact = _make(store, "doc", "<p>doc</p>", "2026-01-01T00:00:00+00:00")
    data = json.loads((artifact / "meta.json").read_text())
    data["slug"] = "other"
    (artifact / "meta.json").write_text(json.dumps(data))
    sdk = lib.ArtifactLibrarySDK(APP)
    assert sdk.list() == []
    with pytest.raises(grants.HostDataRefused) as raised:
        sdk.read("doc")
    assert raised.value.reason == lib.UNREADABLE


@pytest.mark.parametrize("live", ["<p>live</p>", None])
def test_a_file_backed_artifact_reads_its_live_source(
    granted, store, tmp_path, monkeypatch, live
) -> None:
    artifact = _make(store, "linked", "<p>snapshot</p>", "2026-01-01T00:00:00+00:00")
    data = json.loads((artifact / "meta.json").read_text())
    data.update(source_path=str(tmp_path / "doc.html"), source_root=str(tmp_path))
    (artifact / "meta.json").write_text(json.dumps(data))
    seen: list[tuple[str, str]] = []

    def _source(store_, path, root):
        seen.append((path, root))
        return live

    monkeypatch.setattr("kiro_crew.artifacts_source_link._try_read_source_path", _source)
    record = lib.ArtifactLibrarySDK(APP).read("linked")
    assert seen == [(str(tmp_path / "doc.html"), str(tmp_path))]
    assert record["content"] == (live or "<p>snapshot</p>")
    assert record["sourceMissing"] is (live is None)


# ── shown at install ────────────────────────────────────────────────────────


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def test_the_install_summary_names_each_entry() -> None:
    summary = format_permissions_summary(_manifest(hostData=list(grants.DECLARABLE)))
    assert "Your data:" in summary
    assert "registered AWS profiles" in summary
    assert "every artifact in your library, not just its own" in summary
    assert "Your data:" not in format_permissions_summary(_manifest())


def test_the_trust_prompt_discloses_the_entries_before_install() -> None:
    declared = {"hostData": ["artifacts.read", "artifacts.write", "awsProfiles.read"]}
    disclosed = _disclosed_permissions_manifest({"permissions": declared})
    assert disclosed is not None
    assert disclosed["permissions"]["hostData"] == ["awsProfiles.read", "artifacts.read"]
    for value in (True, "artifacts.read", []):
        disclosed = _disclosed_permissions_manifest({"permissions": {"hostData": value}})
        assert "hostData" not in ((disclosed or {}).get("permissions") or {})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    from kiro_crew.apps.point_grants import grant_source

    def _baseline(**perms: Any) -> GrantBaseline:
        wheel = _manifest(**perms)
        source = grant_source(wheel)
        return GrantBaseline(permissions=wheel.permissions, grants=source, approved=source)

    adopted = _manifest(hostData=["awsProfiles.read", "artifacts.read"])
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(hostData=["awsProfiles.read"])) == (
        "permission_widening"
    )
    assert widening_refusal(adopted, _baseline(hostData=list(grants.DECLARABLE))) is None


def test_the_wheel_copy_declares_every_entry_but_the_chat_pictures() -> None:
    """The pictures entry is the app repository's to adopt; the last wheel copy, frozen in
    the pin row, holds the rest."""
    from wheel_copy_limit_sources import deleted_copies

    declared = deleted_copies()["aws-control"]["permissions"]["hostData"]
    assert declared == [e for e in grants.DECLARABLE if e != grants.EXPORT_SESSIONS_ATTACHMENTS]


def test_the_pin_tool_holds_the_grant_and_the_seams_at_level_thirty_nine(
    monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    declared = repository_manifest(
        permissions={**repository_manifest()["permissions"], "hostData": ["artifacts.read"]}
    )
    tree = write_tree(tmp_path / "declared", declared)
    assert tool._seam_level_uses(tree)["app.json permissions.hostData"] == 39
    for seam, source in (
        ("aws_profiles", "def f(ctx):\n    return ctx.aws_profiles.registry()\n"),
        ("artifact_library", "def f(ctx):\n    return ctx.artifact_library.list()\n"),
    ):
        tree = write_tree(tmp_path / seam, repository_manifest(), {"backend/hooks.py": source})
        assert tool._seam_level_uses(tree)[f"ctx.{seam}"] == 39
