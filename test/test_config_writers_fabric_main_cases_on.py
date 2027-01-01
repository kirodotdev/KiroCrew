"""Main's cases for the places that change a loaded configuration, with the fabric on.

With the fabric on ``KiroCrewConfig.load()`` answers every caller with one object, so
a place that changes what it loaded takes its own copy first (``load_memo.own_copy``).
Under the test floor a write to the shared object raises, so a place that lost its copy
fails here at its first write, and each case still holds what it holds on main: what
the place answers and what it saves. One case for each place main's tests reach; the
other places are in ``test_config_writers_fabric.py``.
"""

from __future__ import annotations

import pytest
import test_agent_avatar as _crew_editor
import test_app_members_sdk as _app_bots
import test_cli_agent as _cli_agent
import test_cli_config_set_stored_type as _config_set
import test_crewmate_prune_migration as _prune
import test_mate_migration_real_kirocrew as _first_crewmate
import test_mate_update_self as _self_edit
import test_member_memory_stripped_declaration as _stores
import test_pruned_crewmate_leftovers as _leftovers

# Main's fixtures, under the names its cases ask for. The autouse ones belong to the
# class of their own case below: what one file's cases start from is wrong for another's.
granted = _app_bots.granted_fixture
rows = _app_bots.rows_fixture
bindings_dir = _prune.bindings_dir
log = _prune.log
old_style_config = _prune.old_style_config
generated = _first_crewmate.generated


@pytest.fixture(autouse=True)
def _fabric(runtime_fabric_on) -> None:
    """Every case here runs with the fabric on, where a load is shared."""
    return None


class TestTheBotEditorOn(_crew_editor.TestAvatarEndpoints):
    """``crew_records._api_kirocrew_agents_create``, ``crew_update.api_kirocrew_agent_update``."""


class TestTheAgentCommandOn:
    """``cli_commands_agent._handle_agent``, and ``mate_config.adopt_own_file`` under create."""

    test_create = _cli_agent.TestAgentCreate.test_create_with_defaults
    test_update = _cli_agent.TestAgentModel.test_update_changes_only_the_model


class TestAnAppsBotOn:
    """``app_members_sdk._create_blocking``."""

    _isolated_home = staticmethod(_app_bots.isolated_home_fixture)
    test_create = staticmethod(
        _app_bots.test_a_create_makes_a_private_bot_of_the_apps_own_on_its_own_file
    )


class TestTheStartPruneOn:
    """``crewmate_prune_migration._prune_locked``."""

    _agents_dir = staticmethod(_prune._agents_dir)
    test_removes = _prune.TestThePass.test_removes_never_chatted_keeps_chatted_leaves_hand_made


class TestABotEditsItselfOn:
    """``members_parts.self_edit._self_target``."""

    _events = staticmethod(_self_edit._events)
    _fresh_undo_store = staticmethod(_self_edit._fresh_undo_store)
    _owner_ok = staticmethod(_self_edit._owner_ok)
    _quiet_sel = staticmethod(_self_edit._quiet_sel)
    test_renames = staticmethod(_self_edit.test_the_caller_renames_itself_and_only_itself)


class TestTheStoreRepairOn:
    """``memory_stores.repair_legacy_member_stores``."""

    test_repairs_once = _stores.TestAStrippedDeclarationIsRestored.test_a_second_run_changes_nothing


# ``first_crewmate._create_private``
test_the_first_crewmate = _first_crewmate.test_the_generated_templates_are_the_real_shapes
# ``server_runtime.crewmate_prune``: ``_remove_leftovers``
test_the_start_prune_removes_leftovers = (
    _leftovers.test_startup_prune_removes_the_removed_crewmates_leftovers
)
# ``installed_agents._do_agents_sync``
test_the_agent_sync_prunes = _leftovers.test_agent_sync_prune_removes_the_pruned_crews_leftovers
# ``cli_config._refuse_unknown_key``
test_config_set_on_an_unmodelled_section = (
    _config_set.test_a_section_the_core_does_not_model_can_still_be_set
)
