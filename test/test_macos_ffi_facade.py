"""``computer_use.macos_ffi`` stays the curated surface it was before its split into owners.

``macos_ffi`` is a :mod:`kiro_crew._facade_mirror` facade: every name its owners define is
read and patched as ``macos_ffi.<name>``. Two parts of its surface are not derived from the
owners and are pinned here: the hand-written ``__all__``, which keeps ``from macos_ffi import *``
exporting exactly what it exported before the split rather than every name the owners bind,
and the logger name the whole family logs under, which operators filter on. It
also checks that no module outside the family imports an owner directly, since a patch
through the facade would miss that module's bindings.
"""

from __future__ import annotations

import owner_import_scan
import source_corpus

from kiro_crew.computer_use import macos_ffi

#: The hand-written ``macos_ffi.__all__``: a name an owner binds never joins it on its own.
_BASE_ALL = frozenset(
    {
        "AX_ERR_ACTION_UNSUPPORTED",
        "AX_ERR_ATTRIBUTE_UNSUPPORTED",
        "AX_ERR_CANNOT_COMPLETE",
        "AX_ERR_NO_VALUE",
        "AX_ERR_SUCCESS",
        "AX_MANUAL_ACCESSIBILITY",
        "AX_MESSAGING_TIMEOUT_SECS",
        "CGPoint",
        "CGRect",
        "CGSize",
        "CG_WINDOW_LAYER_NORMAL",
        "CLICK_PAIR_DELAY_SECS",
        "DRAG_STEPS",
        "DRAG_STEP_DELAY_SECS",
        "ELECTRON_OPT_IN_POLL_SECS",
        "ELECTRON_OPT_IN_WAIT_SECS",
        "K_CG_HID_EVENT_TAP",
        "K_CG_MOUSE_EVENT_CLICK_STATE",
        "Libs",
        "MOUSE_EVENT_TYPES",
        "TypeIds",
        "WindowInfo",
        "available",
        "ax_actions",
        "ax_app_element",
        "ax_application",
        "ax_attr",
        "ax_attr_error",
        "ax_bool",
        "ax_children",
        "ax_is_process_trusted",
        "ax_owned_attr",
        "ax_perform",
        "TextTooLong",
        "TextLimit",
        "ax_range",
        "ax_range_length",
        "ax_retained_elements",
        "ax_set_range",
        "ax_set_str",
        "ax_set_true",
        "ax_str",
        "ax_url",
        "ax_window_id",
        "capture_window_jpeg",
        "cf_array_items",
        "cf_bool_value",
        "cf_is",
        "cf_number_int",
        "cf_string",
        "cf_string_units",
        "cf_string_value",
        "cf_true",
        "event_source",
        "executable_path",
        "frameworks",
        "inputs_so_far",
        "jpeg_dimensions",
        "mouse_button_codes",
        "post_key",
        "post_mouse_click",
        "post_mouse_drag",
        "post_mouse_drag_global",
        "post_mouse_global",
        "post_scroll",
        "post_text",
        "preflight_screen_capture",
        "release_all",
        "reset_frameworks",
        "retain",
        "seconds_since_input",
        "shots_dir_default",
        "type_ids",
        "window_list",
    }
)


def test_all_is_the_curated_list_it_was_before_the_split() -> None:
    assert len(macos_ffi.__all__) == len(set(macos_ffi.__all__))
    assert set(macos_ffi.__all__) == _BASE_ALL


def test_every_name_in_all_resolves_on_the_facade() -> None:
    assert [name for name in macos_ffi.__all__ if not hasattr(macos_ffi, name)] == []


def test_the_family_logs_under_the_facade_name() -> None:
    assert macos_ffi.logger.name == "kiro_crew.computer_use.macos_ffi"


def test_only_the_family_imports_an_owner() -> None:
    """A module outside the family that imported an owner would hold bindings the
    facade's mirror never indexes, so a patch through the facade would miss it."""
    owners = frozenset(macos_ffi._OWNERS)
    family = {
        f"{name.removeprefix('kiro_crew.').replace('.', '/')}.py"
        for name in (macos_ffi.__name__, *owners)
    }
    sources = source_corpus.iter_candidate_sources(
        require_any=tuple(name.rpartition(".")[2] for name in owners)
    )
    importers = owner_import_scan.owner_importers(
        sources, source_corpus.src_root(), lambda name: name in owners
    )
    # An owner importing a lower owner proves the scan reads real imports.
    assert "computer_use/macos_ffi_cf.py" in importers
    assert importers - family == set()
