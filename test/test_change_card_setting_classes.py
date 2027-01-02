"""Every card-editable config path says whether a change to it can widen.

A path a card can write but no class names would read ``normal`` on its card,
so a setting that widens what an agent may do would ask for no acknowledgement.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_catalog_plans as catalog_plans
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

_CLASSES = {
    "_SETTING_ORDER": set(catalog._SETTING_ORDER),
    "_CODE_EXEC_SETTINGS": set(catalog._CODE_EXEC_SETTINGS),
    "_CANNOT_WIDEN_SETTINGS": set(catalog._CANNOT_WIDEN_SETTINGS),
    "_EITHER_WAY_WIDENS_SETTINGS": set(catalog._EITHER_WAY_WIDENS_SETTINGS),
}


def test_every_editable_path_is_classified():
    classified = set().union(*_CLASSES.values())
    missing = sorted(set(_EDITABLE_CONFIG) - classified)
    assert not missing, (
        "classify each new editable config path in change_card_catalog: "
        "_SETTING_ORDER (with its tightest-to-widest order), _CODE_EXEC_SETTINGS, "
        f"_EITHER_WAY_WIDENS_SETTINGS or _CANNOT_WIDEN_SETTINGS: {missing}"
    )


def test_each_path_has_exactly_one_class():
    names = list(_CLASSES)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            assert not (_CLASSES[a] & _CLASSES[b]), (a, b, sorted(_CLASSES[a] & _CLASSES[b]))


def test_the_cannot_widen_list_names_only_editable_paths():
    assert not (_CLASSES["_CANNOT_WIDEN_SETTINGS"] - set(_EDITABLE_CONFIG))


def test_the_extra_skill_paths_are_in_exactly_the_cannot_widen_class():
    # Listed for exactly-one completeness. A card carries no list value, so none can
    # reach it today (test_change_cards_settings pins that); if cards ever do, this
    # entry must move to a widening class with a type-guarded list comparator.
    path = "skills.extra_paths"
    assert _EDITABLE_CONFIG[path] == {"type": "str_list", "max_items": 64, "max_item_len": 4096}
    assert [name for name, members in _CLASSES.items() if path in members] == [
        "_CANNOT_WIDEN_SETTINGS"
    ]


def test_ordered_values_are_values_the_route_accepts():
    for path, order in catalog._SETTING_ORDER.items():
        spec = _EDITABLE_CONFIG.get(path)
        if spec is None:
            continue
        if spec.get("type") == "bool":
            assert set(order) == {True, False}, path
        elif "values" in spec:
            assert set(order) <= set(spec["values"]), path


def test_the_removed_kiro_cloud_list_has_no_class_and_the_default_keeps_mains_class():
    """The removed Kiro Cloud Sessions list is in no class, so no card can set it.
    The default profile stays where main has it."""
    assert not [n for n, m in _CLASSES.items() if "session_environments.kiro_cloud_profiles" in m]
    assert [n for n, m in _CLASSES.items() if "session_environments.default_profile" in m] == [
        "_CANNOT_WIDEN_SETTINGS"
    ]
    p = {"path": "session_environments.default_profile", "value": "cloud"}
    assert catalog.build_preview("setting.change", p, {"value": ""}, {})["risk"] == "normal"


@pytest.mark.parametrize(
    "path,cls,before,after,risk",
    [
        (
            "session_environments",
            "_CODE_EXEC_SETTINGS",
            {},
            {"coder_url": "https://c"},
            "code_exec",
        ),
        ("session_environments.coder_url", "_CODE_EXEC_SETTINGS", "", "https://c", "code_exec"),
        ("session_environments.default_profile", "_CANNOT_WIDEN_SETTINGS", "", "dev", "normal"),
        ("session_environments.stop_on_shutdown", "_CANNOT_WIDEN_SETTINGS", True, False, "normal"),
    ],
)
def test_session_environment_paths_keep_their_class(path, cls, before, after, risk):
    # The deployment and template pick the machine a session runs on; the default
    # profile and the shutdown switch choose only among the operator's own setups.
    assert [name for name, members in _CLASSES.items() if path in members] == [cls]
    p = {"path": path, "value": after}
    assert catalog.build_preview("setting.change", p, {"value": before}, {})["risk"] == risk


@pytest.mark.parametrize(
    "before,after,risk",
    [
        ("node", "LOGIN", "widen"),
        ("node", " login ", "widen"),
        ("Login", "node", "tighten"),
        ("", "login", "widen"),
        ("bogus", "login", "widen"),
        ("login", "bogus", "tighten"),
        ("node", "NODE", "normal"),
    ],
)
def test_pin_scope_ranks_the_value_the_loader_applies(before, after, risk):
    p = {"path": "dashboard.tailscale.pin_scope", "value": after}
    assert catalog.build_preview("setting.change", p, {"value": before}, {})["risk"] == risk


@pytest.mark.parametrize(
    "before,after,risk",
    [
        (0, 8443, "widen"),
        (None, 8443, "widen"),
        (8443, 8444, "widen"),
        (8443, 0, "tighten"),
    ],
)
def test_the_direct_https_port_widens_when_it_turns_on_or_moves(before, after, risk):
    """A tailnet ACL may let a person reach the HTTPS port and not the plain one."""
    path = "dashboard.shared_crew.tailnet_direct_https_port"
    assert [name for name, members in _CLASSES.items() if path in members] == ["_SETTING_ORDER"]
    p = {"path": path, "value": after}
    assert catalog.build_preview("setting.change", p, {"value": before}, {})["risk"] == risk
    # A card for the value already set is refused before it is ranked; ranked, it is normal.
    assert catalog_plans._listener_port_risk(8443, 8443) == "normal"


def test_a_card_saved_under_an_older_risk_still_loads_with_the_new_one(tmp_path):
    path = tmp_path / "change_cards.json"
    store = CardStore(path)
    params = {"path": "dashboard.tailscale.pin_scope", "value": "login"}
    before = {"value": "node"}
    rec = store.propose(
        slot_key="chat-1",
        session_key="sk-1",
        kind="setting.change",
        params=params,
        reason="roam between devices",
        preview=catalog.build_preview("setting.change", params, before, {}),
        before=before,
        context={},
    )
    asyncio.run(store.flush())
    data = json.loads(path.read_text(encoding="utf-8"))
    # What a build that had not classified pin_scope wrote, signed by this store.
    old = {k: v for k, v in data["cards"][0].items() if k != "mac"}
    old["risk"] = "normal"
    data["cards"][0] = {**old, "mac": CardStore._mac(store._store_key(), old)}
    path.write_text(json.dumps(data), encoding="utf-8")

    again = CardStore(path)
    asyncio.run(again.warm())
    assert again.get(rec["id"])["risk"] == "widen"


@pytest.mark.parametrize("name", ["app_browser_sdk", "installed_app_crew_api"])
@pytest.mark.parametrize("before,after,risk", [(False, True, "widen"), (True, False, "tighten")])
def test_turning_app_access_back_on_widens(name, before, after, risk):
    path = f"dashboard.feature_previews.{name}"
    assert [cls for cls, members in _CLASSES.items() if path in members] == ["_SETTING_ORDER"]
    p = {"path": path, "value": after}
    assert catalog.build_preview("setting.change", p, {"value": before}, {})["risk"] == risk
