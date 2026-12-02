"""``ctx.appearance_packs``: the gateway's appearance-pack library over the app's own data.

The seam is by reference: each method calls the core store or transfer function, so
the tests pin that the call reaches the core owner with the handle's own store, that
the store is rooted at the context's ``data_dir`` and nowhere else, and that one handle
keeps one store. No test reaches the network: the PetDex fetch is stubbed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.appearance_packs import store as store_mod
from kiro_crew.appearance_packs import transfer
from kiro_crew.apps.appearance_packs_sdk import AppearancePacks
from kiro_crew.apps.context import AppContext, build_app_context


def _manifest(pack_id: str) -> dict:
    return {
        "meta": {"id": pack_id, "name": pack_id, "format": "svg", "type": "custom"},
        "states": {"idle": "idle.svg"},
    }


def _save(packs: AppearancePacks, pack_id: str) -> bool:
    return packs.save_pack(pack_id, _manifest(pack_id), {"idle.svg": "<svg/>"})


def _ids(packs: AppearancePacks) -> list[str]:
    return [pack["id"] for pack in packs.list_packs()]


def test_every_context_carries_the_library_whatever_its_permissions(tmp_path: Path) -> None:
    for permissions in (None, {}, {"storage": True}):
        ctx = build_app_context("demo-app", tmp_path, permissions=permissions)
        assert isinstance(ctx.appearance_packs, AppearancePacks)
    assert isinstance(
        AppContext(name="demo-app", data_dir=tmp_path).appearance_packs, AppearancePacks
    )


def test_the_library_is_rooted_at_the_contexts_own_data_dir(tmp_path: Path) -> None:
    mine = AppContext(name="demo-app", data_dir=tmp_path / "mine").appearance_packs
    other = AppContext(name="other-app", data_dir=tmp_path / "other").appearance_packs
    mine.load()
    other.load()

    assert _save(mine, "aurora")

    assert (tmp_path / "mine" / store_mod.PACKS_DIRNAME / "aurora" / "idle.svg").is_file()
    assert "aurora" in _ids(mine)
    assert "aurora" not in _ids(other)
    assert not (tmp_path / "other" / store_mod.PACKS_DIRNAME / "aurora").exists()


def test_the_built_in_pack_is_listed_first_and_cannot_be_deleted(tmp_path: Path) -> None:
    packs = AppearancePacks(tmp_path)
    packs.load()

    assert _ids(packs)[0] == store_mod.DEFAULT_PACK
    assert packs.delete_pack(store_mod.DEFAULT_PACK) is False


def test_the_store_methods_answer_as_the_core_store_answers(tmp_path: Path) -> None:
    packs = AppearancePacks(tmp_path)
    packs.load()
    assert _save(packs, "aurora")

    detail = packs.pack_detail("aurora")
    assert detail is not None and detail["meta"]["id"] == "aurora"
    assert packs.pack_detail("missing") is None
    assert packs.set_colour_map("aurora", {"#000000": "#ffffff"}) is True
    assert packs.set_colour_map("aurora", "not a map") is False
    assert packs.save_pack("../escape", _manifest("escape"), {"idle.svg": "<svg/>"}) is False
    assert packs.delete_pack("aurora") is True
    assert "aurora" not in _ids(packs)


def test_a_bundle_round_trips_through_the_handle(tmp_path: Path) -> None:
    packs = AppearancePacks(tmp_path)
    packs.load()
    assert _save(packs, "aurora")

    bundle = packs.export_bundle("aurora")
    assert bundle is not None
    assert packs.import_bundle(bundle)["ok"] is False  # the id is taken: never overwritten
    assert packs.delete_pack("aurora") is True
    result = packs.import_bundle(bundle)

    assert result["ok"] is True
    assert "aurora" in _ids(packs)


def test_one_handle_builds_one_store_and_hands_it_to_every_transfer_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, object]] = []

    def record(name: str):
        def fake(library, *args):
            seen.append((name, library))
            return {"ok": True, "args": args}

        return fake

    monkeypatch.setattr(transfer, "export_bundle", record("export_bundle"))
    monkeypatch.setattr(transfer, "import_bundle", record("import_bundle"))
    monkeypatch.setattr(transfer, "save_sprite_pack", record("save_sprite_pack"))
    packs = AppearancePacks(tmp_path)

    assert packs.export_bundle("aurora") == {"ok": True, "args": ("aurora",)}
    assert packs.import_bundle({"kind": "x"}) == {"ok": True, "args": ({"kind": "x"},)}
    assert packs.save_sprite_pack("pet", {"meta": {}}, "QUJD") == {
        "ok": True,
        "args": ("pet", {"meta": {}}, "QUJD", "sprites.png"),
    }

    libraries = {id(library) for _, library in seen}
    assert [name for name, _ in seen] == ["export_bundle", "import_bundle", "save_sprite_pack"]
    assert len(libraries) == 1
    (library,) = {library for _, library in seen}
    assert isinstance(library, store_mod.AppearanceStore)
    assert library is packs._library()


def test_the_petdex_fetch_is_the_libraries_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def fake_fetch(user_input):
        calls.append(user_input)
        return {"ok": False, "error": "No PetDex pet found"}

    monkeypatch.setattr(transfer, "fetch_petdex_pet", fake_fetch)

    answer = AppearancePacks(tmp_path).fetch_petdex_pet("https://petdex.dev/pets/boba")

    assert answer == {"ok": False, "error": "No PetDex pet found"}
    assert calls == ["https://petdex.dev/pets/boba"]
    assert not (tmp_path / store_mod.PACKS_DIRNAME).exists()  # a fetch writes nothing
