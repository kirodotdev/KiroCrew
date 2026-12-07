"""Scenario DSL, harness bookkeeping and report rendering -- all offline."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from gui_user import harness, report, scenarios

SCENARIOS_DIR = Path(__file__).parent / "scenarios"
#: The markdown notes boot.sh stages at the fixed folder path the Knowledge
#: scenario types (docs/build/gui-user-test.md, "Seeds").
KNOWLEDGE_NOTES_DIR = (
    Path(__file__).resolve().parents[2] / "scripts" / "gui-user-test" / "knowledge-notes"
)
#: boot.sh's seed step; a script, not a package, so the test loads it by path.
SEED_HOME_PY = Path(__file__).resolve().parents[2] / "scripts" / "gui-user-test" / "seed_home.py"


# --------------------------------------------------------------------------
# Scenario DSL
# --------------------------------------------------------------------------


SHIPPED_SMOKE = {
    "apps-discover-enable-auto-improvement",
    "apps-library-enable-dev-fleet",
    "artifacts-library-table-and-kind-filter",
    "auth-sign-in-card-signed-out",
    "capabilities-agents-list-and-open-editor",
    "capabilities-skills-filter-and-open-builtin",
    "chat-activity-side-panel-toggle",
    "chat-files-side-panel-browse",
    "chat-session-title",
    "chat-sessions-page",
    "chat-switch-seeded-sessions",
    "chat-turn-stats-footer",
    "connections-services-search-and-mcp-list",
    "memory-open-browser-from-overview",
    "notifications-bell-sheet-open-close",
    "notifications-center-empty-state",
    "schedule-list-calendar-executions-views",
    "search-everywhere-jump-to-setting",
    "sessions-new-chat",
    "settings-chat-toggle-show-timestamps",
    "settings-developer-panel-pages",
    "settings-search-jump-to-theme",
    "settings-security-docs-section",
    "settings-security-layers-section",
    "settings-security-rail-navigation",
    "settings-security-rules-custom-deny",
    "settings-security-trusted-apps-toggle",
    "settings-shortcuts",
    "settings-tab-rail-navigation",
    "settings-theme-toggle",
    "sidebar-folders-and-older-sessions",
    "sidebar-rail-collapse-expand",
    "taskrunner-projects-page-compose",
}
SHIPPED = SHIPPED_SMOKE | {
    "chat-subagents-panel-empty",
    "crewmate-chat-clean",
    "crewmate-create-first",
    "crewmate-panel-tabs",
    "crewmate-reply-thread",
    "customize-tabs",
    "knowledge-add-folder-source-and-scan",
    "members-dm-hello",
    "members-private-memory-keeps-thread",
    "members-roster-filter",
    "schedule-add-cron-job",
}


class TestShippedScenarios:
    def test_every_shipped_scenario_loads(self) -> None:
        loaded = scenarios.load_all(SCENARIOS_DIR)
        assert {s.name for s in loaded} == SHIPPED

    def test_smoke_tier_is_the_short_core_paths(self) -> None:
        smoke = scenarios.select(scenarios.load_all(SCENARIOS_DIR), tier="smoke")
        assert {s.name for s in smoke} == SHIPPED_SMOKE
        # A smoke scenario is a core path in a handful of actions; the tier's bill is
        # the sum of the scenarios' own limits, which the nightly tier then inherits.
        # The totals are pinned, not bounded, so a new smoke scenario moves them on
        # purpose and the cost note in docs/build/gui-user-test.md is re-read with them.
        # Re-pin by summing `max_steps` / `max_seconds` over this `smoke` selection;
        # the assertion messages print the live totals, so a stale pin names its fix.
        for s in smoke:
            assert len(s.steps) <= 5, s.name
            assert s.max_steps <= 14, s.name
        smoke_steps = sum(s.max_steps for s in smoke)
        smoke_seconds = sum(s.max_seconds for s in smoke)
        assert smoke_steps == 321, f"smoke max_steps total is {smoke_steps}; re-pin"
        assert smoke_seconds == 8720, f"smoke max_seconds total is {smoke_seconds}; re-pin"

    def test_nightly_includes_smoke(self) -> None:
        nightly = scenarios.select(scenarios.load_all(SCENARIOS_DIR), tier="nightly")
        assert {s.name for s in nightly} == SHIPPED
        assert SHIPPED_SMOKE < SHIPPED

    def test_knowledge_sample_notes_are_the_count_the_scenario_asserts(self) -> None:
        # Each staged note is one chunk, so the file count IS the item count the
        # scenario reads off the source row. A note added or removed without the
        # scenario moving -- or a chunker change that splits a note -- fails here,
        # not as a paid nightly run.
        from kiro_crew.knowledge.chunker import HeadingAwareChunker

        notes = sorted(KNOWLEDGE_NOTES_DIR.glob("*.md"))
        assert len(notes) == 3
        chunker = HeadingAwareChunker()
        for note in notes:
            assert len(chunker.chunk(note.read_text(encoding="utf-8"))) == 1, note.name
        sc = scenarios.load_scenario(SCENARIOS_DIR / "knowledge-add-folder-source-and-scan.yaml")
        assert any("3 supported files found" in step for step in sc.steps)
        assert any('"3 items"' in exp for exp in sc.expectations)
        assert any("/tmp/kirocrew-gui-user-test/team-notes" in step for step in sc.steps)

    def test_knowledge_scenario_judges_the_settled_badge_and_survives_a_retry(self) -> None:
        # Two ways this scenario reached NO_VERDICT on a night the product was
        # healthy (run 36550183001). (1) The row's badge settles on "Up to date"
        # once the scan the wait step waits for has finished; "Active" is only
        # the in-flight state after "Start Scanning", so an expectation demanding it
        # asks for a screen the tester can never see, and the verdict then rides
        # on judge leniency. (2) The retry runs against the same un-reseeded
        # gateway, so attempt 2 meets the row attempt 1 added; a second add of
        # the same folder is refused (409 "source already exists"), so the add
        # step must name the final state and add nothing when the row is there.
        sc = scenarios.load_scenario(SCENARIOS_DIR / "knowledge-add-folder-source-and-scan.yaml")
        assert any('"Up to date"' in exp for exp in sc.expectations)
        for exp in sc.expectations:
            if '"Active"' in exp:
                assert '"Up to date"' in exp, f"expectation demands the in-flight badge: {exp}"
        guard = [s for s in sc.steps if "already listed" in s and "add nothing" in s]
        assert guard, "no step tells a retry to leave an already-listed source alone"
        add_step = next(i for i, s in enumerate(sc.steps) if 'Click "Add folder by path"' in s)
        assert sc.steps.index(guard[0]) < add_step, "the guard must come before the add"
        assert '"Up to date"' in sc.steps[-1], "the wait must stop on the settled badge"

    def test_seeded_project_reaches_the_transcript_reader(self, tmp_path: Path) -> None:
        # seed_home.py --project writes into the starter transcript's metadata line
        # by hand, and the dashboard restores `slot.project` from the same record
        # through ConversationLog. Patch the real `rich` starter and read it back
        # with the real reader, so a metadata-shape change on either side fails
        # here rather than as "No project directory is set" on a paid nightly run.
        import importlib.util

        from kiro_crew.history import ConversationLog
        from kiro_crew.testing.fixtures import seeded_home

        spec = importlib.util.spec_from_file_location("gui_seed_home", SEED_HOME_PY)
        assert spec is not None and spec.loader is not None
        seed_home = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed_home)

        project = tmp_path / "sample-project"
        project.mkdir()
        with seeded_home("rich") as home:
            sessions = home / "sessions"
            starter = sessions / seed_home.STARTER_SESSION
            before = starter.read_text(encoding="utf-8").splitlines()
            seed_home._set_session_project(starter, str(project))
            after = starter.read_text(encoding="utf-8").splitlines()
            assert after[1:] == before[1:]  # only the metadata line moved
            meta = ConversationLog(base_dir=sessions).get_metadata(starter.stem)
        assert meta["project"] == str(project)
        assert meta["title"] == "Welcome to KiroCrew"  # brand-ok: verbatim seeded title
        sc = scenarios.load_scenario(SCENARIOS_DIR / "chat-files-side-panel-browse.yaml")
        assert any(meta["title"] in step for step in sc.steps)

    def test_scenarios_search_before_clicking_a_seeded_members_card(self) -> None:
        # The Mates page lists a mate unasked only once its DM thread
        # holds a message or the user starred it (rfc-session-template-vs-crewmate,
        # rule 3); a seeded member's thread is empty at boot, so its card is
        # reached through the roster search and nothing else. A scenario that
        # tells the tester to click the card without searching first stalls on a
        # roster that lists only `default` and Mate, so the search step must come
        # before the first click, in every scenario that opens that page. The
        # Capabilities > Mates pane is a different surface: it lists every
        # config row, so a scenario on it has nothing to search for.
        checked = 0
        for path in sorted(SCENARIOS_DIR.glob("*.yaml")):
            sc = scenarios.load_scenario(path)
            if not sc.members or not any("Open the Bots page" in step for step in sc.steps):
                continue
            labels = list(sc.members) + [
                " ".join(part.capitalize() for part in m.split("-")) for m in sc.members
            ]
            click_at = next(
                (
                    i
                    for i, step in enumerate(sc.steps)
                    if any(label in step for label in labels)
                    and re.search(r"\b(click|find)\b", step, re.IGNORECASE)
                    and "Search bots" not in step
                ),
                None,
            )
            if click_at is None:
                continue
            checked += 1
            searched = any(
                "Search bots" in step and any(m.split("-")[0] in step.lower() for m in sc.members)
                for step in sc.steps[:click_at]
            )
            assert (
                searched
            ), f"{path.name}: step {click_at + 1} clicks a seeded member's card with no search step before it"
        assert checked >= 5, f"only {checked} scenarios click a seeded member's card"

    def test_rich_seed_artifacts_are_the_ones_the_scenario_reads(self) -> None:
        # The Artifacts scenario names the three artifacts the `rich` seed ships and
        # narrows the table to the one markdown artifact by slug and kind. An
        # artifact renamed, re-kinded or dropped from the fixture without the
        # scenario moving fails here rather than as a paid nightly run. The set is
        # a copy of the `artifacts-library` fixture's, and the two are held equal
        # so the copies cannot drift apart silently.
        from kiro_crew.artifacts import ArtifactStore
        from kiro_crew.testing.fixtures import seeded_home

        def fingerprint(fixture: str) -> dict[str, tuple[str, str, int]]:
            with seeded_home(fixture):
                return {a.slug: (a.name, a.kind, a.version) for a in ArtifactStore().list()}

        rich = fingerprint("rich")
        assert rich == fingerprint("artifacts-library")
        assert {slug: kind for slug, (_, kind, _) in rich.items()} == {
            "pagination-design": "markdown",
            "queue-badge": "svg",
            "release-checklist": "widget",
        }
        sc = scenarios.load_scenario(SCENARIOS_DIR / "artifacts-library-table-and-kind-filter.yaml")
        first_step = sc.steps[0]
        for name, _, _ in rich.values():
            assert name in first_step, name
        markdown = [(slug, *rest) for slug, rest in rich.items() if rest[1] == "markdown"]
        assert len(markdown) == 1
        slug, name, _, version = markdown[0]
        assert any(
            name in exp and f'"{slug}"' in exp and '"markdown"' in exp for exp in sc.expectations
        )
        assert any(f'"v{version}"' in exp for exp in sc.expectations)

    def test_fresh_target_scenarios_run_before_any_scenario_that_writes(self) -> None:
        # The target boots once and nothing resets it. In file-name order the
        # members-*/crewmate-* chats post crewmate notes and add crewmates
        # before notifications-* and customize-tabs read an empty inbox and a
        # one-card roster. The scenarios that read the boot state say so, and
        # select() runs them first in every tier.
        fresh = {
            "capabilities-agents-list-and-open-editor",
            "customize-tabs",
            "notifications-bell-sheet-open-close",
            "notifications-center-empty-state",
        }
        loaded = scenarios.load_all(SCENARIOS_DIR)
        assert {s.name for s in loaded if s.fresh_target} == fresh
        for tier in ("smoke", "nightly"):
            run = scenarios.select(loaded, tier=tier)
            flags = [s.fresh_target for s in run]
            first_other = flags.index(False)
            assert all(flags[:first_other]) and not any(flags[first_other:]), tier
            scenarios.check_run_order(run)
            # Each part keeps file-name order, so the rest of the run is unchanged.
            rest = [s.name for s in run[first_other:]]
            assert rest == sorted(rest), tier
        picked = scenarios.select(loaded, names=["members-dm-hello", "customize-tabs"])
        assert [s.name for s in picked] == ["customize-tabs", "members-dm-hello"]

    def test_explicit_name_selection(self) -> None:
        picked = scenarios.select(scenarios.load_all(SCENARIOS_DIR), names=["members-dm-hello"])
        assert [s.name for s in picked] == ["members-dm-hello"]
        with pytest.raises(scenarios.ScenarioError, match="unknown scenario"):
            scenarios.select(scenarios.load_all(SCENARIOS_DIR), names=["nope"])

    def test_task_prompt_is_built_only_from_the_yaml(self) -> None:
        sc = scenarios.load_scenario(SCENARIOS_DIR / "sessions-new-chat.yaml")
        prompt = sc.task_prompt()
        assert prompt.startswith("TASK: ")
        for step in sc.steps:
            assert step in prompt
        for exp in sc.expectations:
            assert exp in prompt
        assert f"at most {sc.max_steps} actions" in prompt
        # The catalog fields describe the scenario to people, not to the model.
        assert sc.user_story not in prompt

    def test_a_retry_creates_a_new_name_not_the_first_attempts(self) -> None:
        # The target boots once per run, so attempt 2 finds the crewmate attempt 1
        # made. Asking it for the same name is refused as a duplicate and leaves
        # a dirty "New crewmate" form for the next scenario (Leave site?).
        sc = scenarios.load_scenario(SCENARIOS_DIR / "crewmate-create-first.yaml")
        first, second = sc.task_prompt(1), sc.task_prompt(2)
        assert scenarios.ATTEMPT_SUFFIX not in first + second
        assert 'type exactly "Radar" in the "Name" field' in first
        assert 'type exactly "Radar 2" in the "Name" field' in second
        assert '"Radar 2" is visible' in second
        assert sc.task_prompt() == first

    def test_attempt_suffix(self) -> None:
        assert [scenarios.attempt_suffix(n) for n in (0, 1, 2, 3)] == ["", "", " 2", " 3"]

    def test_report_summary_carries_no_placeholder(self) -> None:
        sc = scenarios.load_scenario(SCENARIOS_DIR / "crewmate-create-first.yaml")
        res = harness.ScenarioResult.for_scenario(sc, "SKIPPED")
        assert scenarios.ATTEMPT_SUFFIX not in res.summary
        assert "named Radar with a job" in res.summary

    def test_every_shipped_scenario_is_classified(self) -> None:
        for sc in scenarios.load_all(SCENARIOS_DIR):
            assert sc.feature in scenarios.FEATURES
            assert sc.user_story.startswith("As a "), sc.name
            assert sc.docs_url.startswith("docs/") or sc.docs_url.startswith("https://")
            if sc.docs_url.startswith("docs/"):
                assert (Path(__file__).parents[2] / sc.docs_url.split("#")[0]).is_file(), sc.name

    def test_shipped_scenarios_group_by_feature(self) -> None:
        groups = scenarios.by_feature(scenarios.load_all(SCENARIOS_DIR))
        assert {slug: [s.name for s in g] for slug, g in groups.items()} == {
            "chat": [
                "chat-session-title",
                "chat-subagents-panel-empty",
                "chat-switch-seeded-sessions",
                "chat-turn-stats-footer",
                "sessions-new-chat",
            ],
            "side-panel": ["chat-activity-side-panel-toggle"],
            "sidebar": [
                "chat-sessions-page",
                "sidebar-folders-and-older-sessions",
                "sidebar-rail-collapse-expand",
            ],
            "search": ["search-everywhere-jump-to-setting"],
            "members": [
                "crewmate-chat-clean",
                "crewmate-create-first",
                "crewmate-panel-tabs",
                "crewmate-reply-thread",
                "members-dm-hello",
                "members-private-memory-keeps-thread",
                "members-roster-filter",
            ],
            "capabilities": [
                "capabilities-agents-list-and-open-editor",
                "capabilities-skills-filter-and-open-builtin",
                "customize-tabs",
            ],
            "connections": ["connections-services-search-and-mcp-list"],
            "memory": ["memory-open-browser-from-overview"],
            "knowledge": ["knowledge-add-folder-source-and-scan"],
            "artifacts": ["artifacts-library-table-and-kind-filter"],
            "files": ["chat-files-side-panel-browse"],
            "apps": [
                "apps-discover-enable-auto-improvement",
                "apps-library-enable-dev-fleet",
            ],
            "task-runner": ["taskrunner-projects-page-compose"],
            "schedule": [
                "schedule-add-cron-job",
                "schedule-list-calendar-executions-views",
            ],
            "notifications": [
                "notifications-bell-sheet-open-close",
                "notifications-center-empty-state",
            ],
            "auth": ["auth-sign-in-card-signed-out"],
            "settings": [
                "settings-chat-toggle-show-timestamps",
                "settings-developer-panel-pages",
                "settings-search-jump-to-theme",
                "settings-shortcuts",
                "settings-tab-rail-navigation",
                "settings-theme-toggle",
            ],
            "security": [
                "settings-security-docs-section",
                "settings-security-layers-section",
                "settings-security-rail-navigation",
                "settings-security-rules-custom-deny",
                "settings-security-trusted-apps-toggle",
            ],
        }
        # FEATURES order, not alphabetical: chat is the product's primary surface.
        assert list(groups) == [
            "chat",
            "side-panel",
            "sidebar",
            "search",
            "members",
            "capabilities",
            "connections",
            "memory",
            "knowledge",
            "artifacts",
            "files",
            "apps",
            "task-runner",
            "schedule",
            "notifications",
            "auth",
            "settings",
            "security",
        ]

    def test_members_scenario_holds_across_the_crew_mode_retirement(self) -> None:
        """The Feature Previews card carries two titles across the Crew Mode retirement; the steps name both."""
        sc = scenarios.load_scenario(SCENARIOS_DIR / "members-dm-hello.yaml")
        preview_step = next(
            s for s in sc.steps if "preview" in s.lower() and "make sure it is on" in s.lower()
        )
        assert 'starts with "Mates"' in preview_step
        assert (
            "Crew Members and Crew Mode" in preview_step
        )  # the older titles are still valid readings on older builds
        assert any('"Bots" item is in the left rail' in s for s in sc.steps)

    def test_members_dm_scenario_says_where_the_list_is_before_the_search(self) -> None:
        """The page reopens the last mate with the list in the switcher; the steps say so before the search."""
        sc = scenarios.load_scenario(SCENARIOS_DIR / "members-dm-hello.yaml")
        search = next(i for i, s in enumerate(sc.steps) if "Search bots" in s)
        before = " ".join(sc.steps[:search])
        assert "avatar switcher" in before
        assert '"Show the full roster"' in before
        assert "hover or focus" in before

    def test_members_scenarios_hedge_the_card_label(self) -> None:
        """A seeded member has no display name, so its card shows the id; every members scenario says so."""
        for name in (
            "members-dm-hello",
            "members-private-memory-keeps-thread",
            "crewmate-reply-thread",
        ):
            sc = scenarios.load_scenario(SCENARIOS_DIR / f"{name}.yaml")
            card_steps = [s for s in sc.steps if "Nova Sky" in s]
            assert card_steps, name
            for step in card_steps:
                assert 'may read "nova-sky"' in step, (name, step)
            assert not any('named "Nova Sky"' in s for s in sc.steps), name

    def test_crewmates_scenarios_name_the_current_preview_and_rail_label(self) -> None:
        """Every scenario that meets the old Mates preview treats it as optional and names today's rail label.

        Mates is always on, so a current build has no such switch; older
        builds still do, and the step must hold on both.
        """
        checked = 0
        for path in sorted(SCENARIOS_DIR.glob("*.yaml")):
            sc = scenarios.load_scenario(path)
            preview_steps = [s for s in sc.steps if "Crew Members and Crew Mode" in s]
            for step in preview_steps:
                checked += 1
                assert 'starts with "Mates"' in step, (path.name, step)
                assert step.startswith("If the Feature Previews list has"), (path.name, step)
                assert "turn on the preview" not in step.lower(), (path.name, step)
            assert not any("item appears in the left rail" in s for s in sc.steps), path.name
            rail_steps = [s for s in sc.steps if "item is in the left rail" in s]
            for step in rail_steps:
                assert '"Bots" item is in the left rail' in step, (path.name, step)
        assert checked >= 5

    def test_created_crewmate_speaks_first_with_no_user_greeting_bubble(self) -> None:
        """A new crewmate's first turn is a hidden kickoff, so the only bubble is its reply.

        The create sends ``first_greeting`` and the server starts the
        mate's first turn from a kickoff that is never written to the
        transcript (``mate_welcome``). No user bubble is drawn, so an
        expectation that asks for one fails on every nightly.
        """
        sc = scenarios.load_scenario(SCENARIOS_DIR / "crewmate-create-first.yaml")
        expectations = " ".join(sc.expectations)
        assert "welcome to the team" not in expectations
        assert "on your behalf" not in expectations
        from kiro_crew.testing.fake_acp_backend import REPLY_TEXT

        assert f'"{REPLY_TEXT}"' in expectations
        assert "no bubble from you" in expectations

    def test_create_first_unfolds_advanced_settings_before_typing_the_goal(self) -> None:
        """The Goal field lives inside the folded Advanced settings section.

        The New mate dialog opens with Advanced settings folded, so a step
        that asks for the Goal field must open that section first, and quote
        both labels exactly as the en catalog ships them.
        """
        locales = Path(__file__).resolve().parents[2] / "website/src/i18n/locales"
        members = json.loads((locales / "en.json").read_text(encoding="utf-8"))["pages"][
            "membersPage"
        ]
        advanced = members["create_advanced_settings"]
        goal = members["create_job"]
        sc = scenarios.load_scenario(SCENARIOS_DIR / "crewmate-create-first.yaml")
        goal_steps = [s for s in sc.steps if f'"{goal}"' in s]
        assert len(goal_steps) == 1, goal_steps
        step = goal_steps[0]
        assert f'click the "{advanced}" toggle' in step, step
        assert step.index(f'"{advanced}"') < step.index(f'"{goal}"'), step
        assert "Leave the Advanced section as it is" not in " ".join(sc.steps)
        assert any(f'"{members["create_submit"]}"' in s for s in sc.steps)

    def test_customize_and_memory_scenarios_quote_the_shipped_labels(self) -> None:
        """Each label these scenarios tell the tester to find is a string the UI ships.

        A quoted label the dashboard does not draw fails the scenario on every
        nightly, at a model-call cost, so the quote is read from the same en
        catalog the page renders and the retired readings are refused. The
        memory scenario starts on Overview, so that page's subtitle must not
        promise memory there either.
        """
        locales = Path(__file__).resolve().parents[2] / "website/src/i18n/locales"
        en = json.loads((locales / "en.json").read_text(encoding="utf-8"))
        manual = json.loads((locales / "en.manual.json").read_text(encoding="utf-8"))
        pages = en["pages"]
        rail = manual["crewEditorNext"]

        def text(name: str) -> str:
            sc = scenarios.load_scenario(SCENARIOS_DIR / f"{name}.yaml")
            return " ".join([*sc.steps, *sc.expectations])

        new_crewmate = pages["kiroCrewAgentsPage"]["add_crew_member"]
        editor = text("capabilities-agents-list-and-open-editor")
        for label in (
            new_crewmate,
            pages["kiroCrewAgentsPage"]["filter_agents"],
            manual["components"]["avatarBuilder"]["edit_avatar"],
            *(rail[k] for k in ("section_general", "section_capabilities", "tab_approvals")),
            *(rail[k] for k in ("tab_schedules", "tab_webhooks", "section_memory")),
            rail["section_danger"],
        ):
            assert f'"{label}"' in editor, label
        for retired in ("Add crewmate", "Chat with this crewmate", "Who it is", "Overview"):
            assert retired not in editor, retired

        customize = text("customize-tabs")
        assert f'"{new_crewmate}"' in customize
        assert f'"{pages["capabilitiesPage"]["agent_capabilities"]}"' in customize
        assert "Add crewmate" not in customize
        picker_step = next(s for s in customize.split(". ") if "New sessions use" in s)
        assert "At its top" in picker_step, picker_step

        memory = text("memory-open-browser-from-overview")
        memory_tab = pages["overview"]["memoryTab"]
        assert f'"{manual["settings"]["tabs"]["memory"]["label"]}"' in memory
        assert f'"{manual["memoryPage"]["tab_settings"]}"' in memory
        assert f'"{memory_tab["consolidation_idle_hours"]}"' in memory
        assert f'"{memory_tab["memory_settings"]}"' in memory
        for retired in ("View details", "Memory store", "Consolidation idle"):
            assert retired not in memory, retired
        assert "memory" not in manual["settings"]["tabs"]["overview"]["description"].lower()

    def test_shortcuts_scenario_judges_everything_on_the_frame_it_lands_on(self) -> None:
        """The harness judges every expectation on the last screenshot.

        A scroll moves the Preferences switch off screen, so the scenario reads
        the first frame only: the switch and the Chat Navigation rows under it.
        """
        sc = scenarios.load_scenario(SCENARIOS_DIR / "settings-shortcuts.yaml")
        assert not any("scroll down" in s.lower() for s in sc.steps), sc.steps
        assert any('"Enable shortcuts"' in e for e in sc.expectations), sc.expectations
        assert any('"Chat Navigation"' in e for e in sc.expectations), sc.expectations
        for exp in sc.expectations:
            assert "screenshot taken" not in exp, exp
            assert "Panel Navigation" not in exp, exp

    def test_notifications_scenarios_quote_the_shipped_empty_sheet(self) -> None:
        """The bell scenarios quote the empty state the sheet draws.

        It has no "Activity will appear here" line under "No notifications", and
        a scenario that expects one fails every night whatever the product does.
        """
        locales = Path(__file__).resolve().parents[2] / "website/src/i18n/locales"
        en = json.loads((locales / "en.json").read_text(encoding="utf-8"))
        empty = en["components"]["notifications"]["notificationFeed"]["no_notifications"]
        for name in ("notifications-bell-sheet-open-close", "notifications-center-empty-state"):
            sc = scenarios.load_scenario(SCENARIOS_DIR / f"{name}.yaml")
            text = " ".join([*sc.steps, *sc.expectations])
            for label in (en["app"]["notifications"], empty, en["app"]["open_inbox"]):
                assert f'"{label}"' in text, (name, label)
            assert "Activity will appear here" not in text, name

    def test_crewmate_panel_tabs_quotes_the_bot_panels_workspace_label(self) -> None:
        """The Bot panel titles its Files view with the Profile card's word.

        A scenario that asks for a "Files" tab there stalls the tester every night.
        """
        locales = Path(__file__).resolve().parents[2] / "website/src/i18n/locales"
        en = json.loads((locales / "en.json").read_text(encoding="utf-8"))
        workspace = en["pages"]["membersPage"]["profile_workspace"]
        sc = scenarios.load_scenario(SCENARIOS_DIR / "crewmate-panel-tabs.yaml")
        text = " ".join([*sc.steps, *sc.expectations])
        assert f'Click the "{workspace}" tab' in text
        assert '"Files"' not in text

    def test_crewmate_chat_clean_finds_the_speaker_in_the_chat_header(self) -> None:
        """A Bot's replies carry no author line; the chat header names the speaker.

        The reply is drawn as the bubble alone (``CrewmateMessage``), so a
        scenario that asks for an avatar and a name above each reply fails
        every night whatever the product does.
        """
        sc = scenarios.load_scenario(SCENARIOS_DIR / "crewmate-chat-clean.yaml")
        speaker = [e for e in sc.expectations if "avatar" in e]
        assert len(speaker) == 1
        assert speaker[0].startswith("The header above the conversation shows")
        assert "no avatar or name of their own" in speaker[0]

    def test_settings_security_scenarios_read_the_panes_as_they_render(self) -> None:
        """The Documentation and Layers scenarios quote what those panes draw.

        A settings card has no frame, and the Layers intro sits behind the
        heading's info icon, so a scenario expecting a card or an intro line
        fails every night whatever the product does.
        """
        locales = Path(__file__).resolve().parents[2] / "website/src/i18n/locales"
        en = json.loads((locales / "en.json").read_text(encoding="utf-8"))
        manual = json.loads((locales / "en.manual.json").read_text(encoding="utf-8"))
        panel = {
            **en["pages"]["settings"]["securityPanel"],
            **manual["pages"]["settings"]["securityPanel"],
        }

        def text(name: str) -> str:
            sc = scenarios.load_scenario(SCENARIOS_DIR / f"{name}.yaml")
            return " ".join([*sc.steps, *sc.expectations])

        docs = text("settings-security-docs-section")
        for key in (
            "documentation",
            "section_group_reference",
            "security_model",
            "security_deep_dive",
            "security_module_spec",
        ):
            assert f'"{panel[key]}"' in docs, key
        assert "card" not in docs

        layers = text("settings-security-layers-section")
        for key in (
            "defense_in_depth_architecture",
            "feature_os_sandbox",
            "feature_sensitive_paths",
            "feature_credential_redaction",
        ):
            assert f'"{panel[key]}"' in layers, key
        assert "info icon" in layers
        for retired in ("intro line", "six", "6 security layers"):
            assert retired not in layers, retired

    def test_show_timestamps_scenario_reads_the_time_under_an_answer(self) -> None:
        """The switch is found on the Transcript pane and read under the first answer.

        Its description is the label's info tip, and once the transcript
        scrolls the question above that answer is the pinned prompt, a card
        whose "Jump to this turn" tooltip covers the row under it, so a
        scenario that hovers that question fails a full run whatever the
        product does.
        """
        root = Path(__file__).resolve().parents[2]
        en = json.loads((root / "website/src/i18n/locales/en.json").read_text(encoding="utf-8"))
        chat = en["pages"]["settings"]["chatPanel"]
        fixture = root / "src/kiro_crew/tests_fixtures/rich/sessions/dashboard_starter.jsonl"
        rows = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()]
        answer = next(r["content"] for r in rows if r.get("role") == "assistant")
        sc = scenarios.load_scenario(SCENARIOS_DIR / "settings-chat-toggle-show-timestamps.yaml")
        steps = " ".join(sc.steps)
        for key in ("transcript", "show_timestamps"):
            assert f'"{chat[key]}"' in steps, key
        assert chat["display_time_on_each_message"] not in steps
        hovers = [s for s in sc.steps if "Move the mouse" in s]
        assert len(hovers) == 2
        for step in hovers:
            assert "last sentence" in step, step
            ending = step.split('it ends "', 1)[1].split('"', 1)[0]
            assert answer.endswith(ending), step
            assert "first message" not in step, step

    def test_scenarios_name_the_dormant_row_by_its_shipped_sentence(self) -> None:
        """The sleeping-session expander row is named by its shipped sentence.

        A step or expectation naming the row must quote the exact en.json
        sentence for a count of one so the tester looks for the right words.
        """
        en = json.loads(
            (Path(__file__).resolve().parents[2] / "website/src/i18n/locales/en.json").read_text(
                encoding="utf-8"
            )
        )["pages"]["chatSidebar"]
        allowed = {
            en[f"stale_collapse_row_{state}_one"].replace("{{count}}", "1")
            for state in ("hidden", "shown")
        }
        # Derive the key adjective from the allowed set, e.g. "sleeping".
        # Skip short words and generic ones shared across many labels.
        generic = {"show", "hide", "count", "session", "sessions", "1"}
        row_adj = {
            w for label in allowed for w in label.lower().split() if w not in generic and len(w) > 3
        }
        checked = 0
        for path in sorted(SCENARIOS_DIR.glob("*.yaml")):
            sc = scenarios.load_scenario(path)
            for text in [*sc.steps, *sc.expectations]:
                assert "Dormant sessions" not in text, (path.name, text)
                for quoted in text.split('"')[1::2]:
                    if any(w in quoted.lower() for w in row_adj):
                        checked += 1
                        assert quoted in allowed, (path.name, quoted)
        assert checked >= 3


def _write(tmp_path: Path, name: str, doc: dict) -> Path:
    p = tmp_path / f"{name}.yaml"
    p.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return p


def _valid(name: str = "demo") -> dict:
    return {
        "name": name,
        "tier": "smoke",
        "feature": "settings",
        "user_story": "As a user, I want to do a thing, so that the thing is done.",
        "summary": "do a thing",
        "preconditions": {"seed": "rich", "members": ["nova-sky"], "start_url": "/settings"},
        "steps": ["click the thing"],
        "expectations": ["the thing is clicked"],
        "max_steps": 5,
        "max_seconds": 60,
    }


class TestScenarioValidation:
    def test_valid_document_round_trips(self, tmp_path: Path) -> None:
        sc = scenarios.load_scenario(_write(tmp_path, "demo", _valid()))
        assert sc.members == ("nova-sky",) and sc.start_url == "/settings" and sc.seed == "rich"
        assert sc.feature == "settings" and sc.user_story.startswith("As a user")
        assert sc.docs_url == "" and sc.fresh_target is False

    def test_runner_refuses_a_fresh_target_scenario_after_any_other(self, tmp_path: Path) -> None:
        doc = _valid("fresh")
        doc["preconditions"]["fresh_target"] = True
        fresh = scenarios.load_scenario(_write(tmp_path, "fresh", doc))
        other = scenarios.load_scenario(_write(tmp_path, "other", _valid("other")))
        assert fresh.fresh_target and not other.fresh_target
        scenarios.check_run_order([fresh, other])
        with pytest.raises(scenarios.ScenarioError, match="fresh needs a fresh target"):
            scenarios.check_run_order([other, fresh])
        assert scenarios.select([other, fresh]) == [fresh, other]
        # The runner's own check fires before it touches the model or the display,
        # so a bare instance is enough.
        runner = harness.Runner.__new__(harness.Runner)
        with pytest.raises(scenarios.ScenarioError, match="fresh needs a fresh target"):
            harness.Runner.run(runner, [other, fresh], retries=0)

    def test_docs_url_accepts_https_and_repo_docs_paths(self, tmp_path: Path) -> None:
        for url in (
            "https://github.com/kirodotdev/KiroCrew/issues/9578",
            "docs/system-specs/modules/themes.md",
            "docs/build/gui-user-test.md#adding-a-scenario",
        ):
            doc = _valid()
            doc["docs_url"] = url
            assert scenarios.load_scenario(_write(tmp_path, "demo", doc)).docs_url == url

    def test_defaults(self, tmp_path: Path) -> None:
        doc = _valid()
        for k in ("tier", "preconditions", "max_steps", "max_seconds"):
            doc.pop(k)
        sc = scenarios.load_scenario(_write(tmp_path, "demo", doc))
        assert (sc.tier, sc.seed, sc.members, sc.start_url, sc.max_steps, sc.max_seconds) == (
            "nightly",
            "rich",
            (),
            "/",
            15,
            300,
        )

    @pytest.mark.parametrize(
        "mutate,match",
        [
            (lambda d: d.update(name="Demo"), "lowercase slug"),
            (lambda d: d.update(name="other"), "file stem"),
            (lambda d: d.update(tier="weekly"), "tier"),
            (lambda d: d.pop("feature"), "'feature' is required"),
            (lambda d: d.update(feature="Settings"), "'feature' is required"),
            (lambda d: d.update(feature="not-a-feature"), "'feature' is required"),
            (lambda d: d.pop("user_story"), "'user_story' is required"),
            (lambda d: d.update(user_story="   "), "'user_story' is required"),
            (lambda d: d.update(user_story="x" * (scenarios.USER_STORY_MAX + 1)), "user_story"),
            (lambda d: d.update(docs_url="http://insecure.example"), "docs_url"),
            (lambda d: d.update(docs_url="docs/../secret.md"), "docs_url"),
            (lambda d: d.update(docs_url="README.md"), "docs_url"),
            (lambda d: d.update(docs_url=7), "docs_url"),
            (lambda d: d.update(summary=""), "summary"),
            (lambda d: d.update(steps=[]), "steps"),
            (lambda d: d.update(expectations=[""]), "expectations"),
            (lambda d: d.update(max_steps=0), "max_steps"),
            (lambda d: d.update(max_steps=scenarios.MAX_STEPS_CEILING + 1), "max_steps"),
            (lambda d: d.update(max_seconds=scenarios.MAX_SECONDS_CEILING + 1), "max_seconds"),
            (lambda d: d.update(max_seconds=True), "max_seconds"),
            (lambda d: d.update(bonus=1), "unknown keys"),
            (lambda d: d["preconditions"].update(fresh_target="yes"), "fresh_target"),
            (lambda d: d["preconditions"].update(start_url="settings"), "start_url"),
            (lambda d: d["preconditions"].update(start_url="/x?token=1"), "start_url"),
            (lambda d: d["preconditions"].update(members=["Nova Sky"]), "members"),
            (lambda d: d["preconditions"].update(seed="../etc"), "seed"),
            (lambda d: d["preconditions"].update(display=":0"), "unknown preconditions"),
        ],
    )
    def test_rejects_malformed_documents(self, tmp_path: Path, mutate, match: str) -> None:
        doc = _valid()
        mutate(doc)
        with pytest.raises(scenarios.ScenarioError, match=match):
            scenarios.load_scenario(_write(tmp_path, "demo", doc))

    def test_non_mapping_and_invalid_yaml(self, tmp_path: Path) -> None:
        p = tmp_path / "demo.yaml"
        p.write_text("- just\n- a list\n", encoding="utf-8")
        with pytest.raises(scenarios.ScenarioError, match="mapping"):
            scenarios.load_scenario(p)
        p.write_text("name: [unclosed\n", encoding="utf-8")
        with pytest.raises(scenarios.ScenarioError, match="invalid YAML"):
            scenarios.load_scenario(p)

    def test_empty_directory_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(scenarios.ScenarioError, match="no \\*.yaml"):
            scenarios.load_all(tmp_path)


# --------------------------------------------------------------------------
# Harness bookkeeping (no Bedrock, no display)
# --------------------------------------------------------------------------


class TestToolShapes:
    def test_native_tool_advertises_the_screenshot_size(self) -> None:
        from gui_user import x11

        tools = harness.native_tools(x11.Geometry(1600, 1000, 1280))
        assert tools == [
            {
                "type": harness.COMPUTER_TOOL_TYPE,
                "name": "computer",
                "display_width_px": 1280,
                "display_height_px": 800,
            }
        ]

    def test_custom_tools_cover_the_backend_vocabulary_and_nothing_else(self) -> None:
        from gui_user import x11

        names = {t["name"] for t in harness.custom_tools()}
        assert names <= x11.ACTIONS
        assert {"screenshot", "left_click", "type", "key", "scroll", "wait"} <= names
        for t in harness.custom_tools():
            assert t["input_schema"]["additionalProperties"] is False

    def test_decode_native_and_custom_tool_use(self) -> None:
        native = {
            "type": "tool_use",
            "id": "t1",
            "name": "computer",
            "input": {"action": "left_click", "coordinate": [1, 2]},
        }
        assert harness.decode_tool_use(native) == ("left_click", {"coordinate": [1, 2]})
        custom = {"type": "tool_use", "id": "t2", "name": "key", "input": {"text": "Return"}}
        assert harness.decode_tool_use(custom) == ("key", {"text": "Return"})
        assert harness.decode_tool_use({"name": "computer", "input": None}) == ("", {})


class TestConversation:
    def test_trim_images_keeps_the_newest_n_across_user_and_tool_result_blocks(self) -> None:
        img = harness.image_block(b"png")
        messages = [
            {"role": "user", "content": [{"type": "text", "text": "task"}, dict(img)]},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "a", "name": "computer", "input": {}}],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "a",
                        "content": [dict(img), {"type": "text", "text": "x"}],
                    }
                ],
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "b", "name": "computer", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "b", "content": [dict(img)]}],
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "c", "name": "computer", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "c", "content": [dict(img)]}],
            },
        ]
        assert harness.trim_images(messages, keep=2) == 2
        assert messages[0]["content"][1]["type"] == "text"
        assert messages[2]["content"][0]["content"][0]["type"] == "text"
        assert messages[4]["content"][0]["content"][0]["type"] == "image"
        assert messages[6]["content"][0]["content"][0]["type"] == "image"
        # Structure stays valid: tool_result still has a content list.
        assert isinstance(messages[2]["content"][0]["content"], list)
        # Idempotent once under the cap.
        assert harness.trim_images(messages, keep=2) == 0

    def test_parse_verdict(self) -> None:
        assert harness.parse_verdict("VERDICT: PASS\nEXPECTATIONS:\n- x : MET") == "PASS"
        assert harness.parse_verdict("some prose\n  verdict: fail -- could not find it") == "FAIL"
        assert harness.parse_verdict("I think it passed") is None

    def test_usage_cost(self) -> None:
        u = harness.Usage()
        u.add({"input_tokens": 1_000_000, "output_tokens": 100_000})
        u.add({"input_tokens": 0})
        assert u.calls == 2
        assert u.usd(3.0, 15.0) == pytest.approx(3.0 + 1.5)


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def _summary() -> dict:
    return {
        "model": "test-model",
        "region": "us-west-2",
        "tool_mode": "custom",
        "tier": "smoke",
        "seconds": 123.4,
        "usage": {"input_tokens": 50_000, "output_tokens": 1_200, "calls": 9},
        "usd": 0.17,
        "budget_usd": 3.0,
        "scenarios": [
            {
                "name": "settings-theme-toggle",
                "tier": "smoke",
                "feature": "settings",
                "user_story": "As a user, I want to switch theme | quickly.",
                "summary": "s",
                "status": "PASS",
                "attempts": [
                    {
                        "status": "PASS",
                        "steps": 4,
                        "seconds": 40.0,
                        "input_tokens": 1,
                        "output_tokens": 1,
                        "usd": 0.05,
                        "final_text": "VERDICT: PASS\nEXPECTATIONS:\n- ok : MET\nUI-ISSUES: none",
                        "error": "",
                        "shots_dir": "a",
                    }
                ],
            },
            {
                "name": "sessions-new-chat",
                "tier": "smoke",
                "feature": "chat",
                "user_story": "As a user, I want a new chat.",
                "summary": "s",
                "status": "FAIL",
                "attempts": [
                    {
                        "status": "FAIL",
                        "steps": 9,
                        "seconds": 80.0,
                        "input_tokens": 1,
                        "output_tokens": 1,
                        "usd": 0.06,
                        "final_text": "VERDICT: FAIL\nEXPECTATIONS:\n- x : NOT MET -- no new row",
                        "error": "",
                        "shots_dir": "b1",
                    },
                    {
                        "status": "MAX_STEPS",
                        "steps": 14,
                        "seconds": 90.0,
                        "input_tokens": 1,
                        "output_tokens": 1,
                        "usd": 0.06,
                        "final_text": "",
                        "error": "",
                        "shots_dir": "b2",
                    },
                ],
            },
        ],
    }


class TestReport:
    def test_overall(self) -> None:
        assert report.overall(_summary()) == "FAIL"
        s = _summary()
        s["scenarios"][1]["status"] = "PASS"
        assert report.overall(s) == "PASS"
        s["scenarios"][1]["status"] = "ERROR"
        assert report.overall(s) == "ERROR"
        assert report.overall({"scenarios": []}) == "ERROR"

    def test_markdown_has_one_row_per_scenario_and_the_cost_line(self) -> None:
        md = report.render_markdown(
            _summary(), artifact_url="https://x/artifact", run_url="https://x/run"
        )
        assert md.count("| `settings-theme-toggle` |") == 1
        assert (
            "| ❌ FAIL | `sessions-new-chat` | As a user, I want a new chat. | smoke "
            "| 14 | 90.0s | 2 | $0.12 | MAX_STEPS |" in md
        )
        assert "≈ $0.17 of $3.00 budget" in md
        assert "[screenshots + steps.jsonl](https://x/artifact)" in md
        # A failing scenario's final report is shown; a passing one only if it flagged UI issues.
        assert "no new row" in md
        assert "VERDICT: PASS" not in md

    def test_markdown_is_grouped_by_feature_in_registry_order(self) -> None:
        md = report.render_markdown(_summary())
        chat = md.index("### Chat sessions (`chat`) — ❌ FAIL 0/1")
        settings = md.index("### Settings (`settings`) — ✅ PASS 1/1")
        assert chat < settings  # FEATURES order, even though the fixture lists settings first
        assert md.count("| | Scenario | User story | Tier |") == 2
        # A pipe inside a repo-authored user story cannot break the table.
        assert "switch theme / quickly." in md and "theme | quickly" not in md

    def test_pre_feature_summaries_still_render(self) -> None:
        s = _summary()
        for sc in s["scenarios"]:
            sc.pop("feature")
            sc.pop("user_story")
        md = report.render_markdown(s)
        assert "### Unclassified (`unclassified`) — ❌ FAIL 1/2" in md
        assert md.count("| `") == 2
        assert report.group_by_feature([]) == {}

    def test_console_groups_too(self) -> None:
        out = report.render_console(_summary())
        assert out.splitlines()[0].startswith("GUI user test: FAIL")
        assert "  [chat] Chat sessions: FAIL" in out
        assert "  [settings] Settings: PASS" in out

    def test_features_catalog_lists_stories_verdicts_and_gaps(self) -> None:
        catalog = scenarios.load_all(SCENARIOS_DIR)
        md = report.render_features(catalog, _summary(), run_url="https://x/run")
        assert md.startswith("# GUI user-test feature catalog\n")
        assert (
            f"_18 of {len(scenarios.FEATURES)} features covered · 44 scenarios (33 smoke / 11 nightly)._"
            in md
        )
        assert (
            "_Latest verdict: **FAIL** on tier `smoke` with `test-model` ([workflow run](https://x/run))._"
            in md
        )
        # Sections in FEATURES order, each with its stories; the nightly-only member
        # scenario was not selected by this smoke run and says so.
        assert (
            md.index("## Chat sessions (`chat`)")
            < md.index("## Crew Members (`members`)")
            < md.index("## Settings (`settings`)")
        )
        assert "| ❌ FAIL | As a user, I want to start a new chat" in md
        assert "| ▫️ not run | As a user with several agents" in md
        assert (
            "| `settings-theme-toggle` | smoke | [docs](docs/system-specs/modules/themes.md) |"
            in md
        )
        # Uncovered features are the backlog.
        assert "## Not yet covered" in md
        assert "- `terminal` Terminal panel" in md
        assert "- `chat` Chat sessions" not in md
        assert "- `files` File viewer & project files" not in md

    def test_features_catalog_without_a_run(self) -> None:
        md = report.render_features(scenarios.load_all(SCENARIOS_DIR))
        assert "_No run attached" in md
        assert md.count("▫️ not run") == len(SHIPPED) and "✅" not in md and "❌" not in md

    def test_neutralize_defangs_fences_mentions_and_control_chars(self) -> None:
        raw = "ok\n```\n@maintainer see <img src=x onerror=1>\x07\r~~~\n" + "z" * 50
        out = report.neutralize(raw, max_chars=40)
        assert "```" not in out and "~~~" not in out
        assert "@maintainer" not in out and "@\u200bmaintainer" in out
        assert "\x07" not in out and "\r" not in out
        assert out.endswith("…") and len(out) == 41

    def test_model_text_is_only_ever_rendered_inside_a_neutralized_fence(self) -> None:
        s = _summary()
        s["scenarios"][1]["attempts"][0][
            "final_text"
        ] = "VERDICT: FAIL\n```\n@everyone [x](https://evil)"
        s["scenarios"][0]["attempts"][0][
            "final_text"
        ] = "VERDICT: PASS\nUI-ISSUES: ``` overlap @you"
        md = report.render_markdown(s)
        # Each model block opens with our fence and the model's own fences are gone.
        assert md.count("```text\n") == 2
        assert "\n```\n@everyone" not in md
        assert "@\u200beveryone" in md and "@\u200byou" in md
        assert md.count("```") == 4  # two opens, two closes: nothing broke out

    def test_comment_carries_marker_and_head_proof(self) -> None:
        body = report.render_comment(
            _summary(), head_sha="abc123", artifact_url=None, run_url="https://x/run"
        )
        assert body.startswith(report.COMMENT_MARKER + "\n")
        assert "❌ FAIL" in body.splitlines()[1]
        assert "Advisory — does not block merge" in body
        assert body.rstrip().endswith(f"{report.REVIEWED_MARKER} abc123")

    def test_issue_title_names_the_failures(self) -> None:
        title, body = report.render_issue(_summary(), sha="abc", run_url=None, artifact_url=None)
        assert title == "Nightly GUI user test FAIL: sessions-new-chat"
        assert "#9578" in body

    def test_cli_formats(self, tmp_path: Path, capsys) -> None:
        p = tmp_path / "summary.json"
        p.write_text(json.dumps(_summary()), encoding="utf-8")
        assert report.main(["--summary", str(p), "--format", "verdict"]) == 0
        assert capsys.readouterr().out.strip() == "FAIL"
        assert (
            report.main(["--summary", str(p), "--format", "comment", "--head-sha", "deadbeef"]) == 0
        )
        assert report.COMMENT_MARKER in capsys.readouterr().out
        assert report.main(["--summary", str(tmp_path / "missing.json")]) == 2
        capsys.readouterr()
        # Every non-catalog format needs a summary.
        assert report.main(["--format", "verdict"]) == 2
        assert "--summary is required" in capsys.readouterr().err

    def test_cli_features_with_and_without_summary(
        self, tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        p = tmp_path / "summary.json"
        p.write_text(json.dumps(_summary()), encoding="utf-8")
        assert report.main(["--format", "features", "--summary", str(p)]) == 0
        out = capsys.readouterr().out
        assert "# GUI user-test feature catalog" in out and "Latest verdict: **FAIL**" in out
        assert report.main(["--format", "features"]) == 0
        assert "_No run attached" in capsys.readouterr().out
        # A malformed shipped scenario is a hard error, not a half catalog.
        (tmp_path / "bad.yaml").write_text("name: bad\n", encoding="utf-8")
        monkeypatch.setattr(report, "SCENARIOS_DIR", tmp_path)
        assert report.main(["--format", "features"]) == 2
        assert "could not load scenarios" in capsys.readouterr().err


class TestScenarioResultCarriesTheCatalogFields:
    def test_for_scenario_copies_feature_and_story(self) -> None:
        sc = scenarios.load_scenario(SCENARIOS_DIR / "members-dm-hello.yaml")
        res = harness.ScenarioResult.for_scenario(sc, "SKIPPED")
        assert (res.name, res.tier, res.status) == ("members-dm-hello", "nightly", "SKIPPED")
        assert res.feature == "members" and res.user_story == sc.user_story
        assert res.attempts == []


class TestSeededTitleReset:
    """A scenario may rename a shared seeded session (``chat-session-title``
    renames the pinned seeded welcome starter), and every scenario and
    retry runs against ONE un-reseeded gateway, so a scenario that aborts
    mid-flow can leak the rename into the next scenario's start state. The
    harness restores the seeded titles before each attempt. These tests drive
    the real ``urllib`` round-trip against a fake loopback gateway, so they fail
    on a tree that has no reset and pass once it does.
    """

    #: The title the ``rich`` fixture seeds for the pinned starter session.
    _FIXTURE_WELCOME_TITLE = "Welcome to KiroCrew"  # brand-ok: verbatim fixture title

    #: The session cookie the harness sends. The link-token window does not
    #: matter to it; a cookie that validates is all the reset needs.
    _COOKIE = "mc_token_7788=sess.cookie.value"

    @staticmethod
    def _fake_gateway(slots: list[dict], cookie: str, *, reject_link_token: bool = False):
        """A loopback HTTP server answering GET /api/chat/slots and
        PATCH /api/chat/slots/{slot}/title, authenticating on the session
        ``Cookie`` header, recording every applied rename.

        ``reject_link_token=True`` additionally 401s any request carrying a
        ``?token=`` query param, modelling the gateway AFTER the 5-minute link
        window: this is what proves a reset keyed on the link token would fail
        but one keyed on the session cookie still works.

        Returns ``(base_url, patches, stop)``.
        """
        import socketserver
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlsplit

        state = {s["key"]: dict(s) for s in slots}
        patches: list[tuple[str, str]] = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                return

            def _auth_ok(self, parsed) -> bool:
                if reject_link_token and parse_qs(parsed.query).get("token"):
                    return False
                return self.headers.get("Cookie", "") == cookie

            def do_GET(self):  # noqa: N802
                parsed = urlsplit(self.path)
                if not self._auth_ok(parsed):
                    self.send_response(401)
                    self.end_headers()
                    return
                if parsed.path == "/api/chat/slots":
                    body = json.dumps(list(state.values())).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_PATCH(self):  # noqa: N802
                parsed = urlsplit(self.path)
                if not self._auth_ok(parsed):
                    self.send_response(401)
                    self.end_headers()
                    return
                prefix, _, suffix = parsed.path.partition("/api/chat/slots/")
                if prefix or not suffix.endswith("/title"):
                    self.send_response(404)
                    self.end_headers()
                    return
                key = suffix[: -len("/title")]
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                title = str(payload.get("title", ""))
                if key not in state:
                    self.send_response(404)
                    self.end_headers()
                    return
                state[key]["title"] = title
                patches.append((key, title))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "title": title}).encode())

        # Subclass with a server_bind that skips the socket.getfqdn lookup
        # http.server does between bind() and listen() (testing-conventions.md;
        # it can stall on macOS). Loopback-only and reached by URL, never a name.
        class _LoopbackServer(ThreadingHTTPServer):
            def server_bind(self) -> None:
                socketserver.TCPServer.server_bind(self)
                host, port = self.server_address[:2]
                self.server_name = str(host)
                self.server_port = int(port)

        srv = _LoopbackServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        return base_url, patches, srv.shutdown

    def _runner(self, base_url: str, cookie: str) -> "harness.Runner":
        # The reset path touches neither the model client nor the display, so
        # bare objects stand in for them.
        return harness.Runner(
            object(),
            object(),
            base_url=base_url,
            tool_mode="custom",
            price_in=0.0,
            price_out=0.0,
            budget_usd=0.0,
            out=Path("."),
            dashboard_cookie=cookie,
        )

    def test_the_fixture_title_is_the_one_the_reset_restores(self) -> None:
        # The reset target must match the title the rich fixture seeds, or it
        # would "restore" the wrong name. Hold them equal here. The harness
        # keys the map on the SLOT NAME the gateway lists, which startup restore
        # derives from the ``dashboard_starter`` transcript stem by stripping
        # ``dashboard_``; assert both the key and the title against that real
        # mapping so neither can drift away from the gateway silently.
        from kiro_crew.dashboard.slot_persistence.restore_inputs import (
            _recent_session_slot_name,
        )
        from kiro_crew.history import ConversationLog
        from kiro_crew.testing.fixtures import seeded_home

        slot_name = _recent_session_slot_name("dashboard_starter")
        assert slot_name == "starter"
        assert slot_name in harness.SEEDED_SLOT_TITLES
        with seeded_home("rich") as home:
            meta = ConversationLog(base_dir=home / "sessions").get_metadata("dashboard_starter")
        assert harness.SEEDED_SLOT_TITLES[slot_name] == meta["title"]

    def test_renamed_seeded_title_is_restored_before_the_next_attempt(self) -> None:
        # A prior scenario left the pinned starter renamed; a clean session is
        # left untouched.
        base_url, patches, stop = self._fake_gateway(
            [
                {"key": "starter", "title": "Welcome renamed by gui test"},
                {"key": "research-notes", "title": "Research: MCP transport trade-offs"},
            ],
            self._COOKIE,
        )
        try:
            self._runner(base_url, self._COOKIE).reset_seeded_titles()
        finally:
            stop()
        # Exactly the drifted seeded title is restored; nothing else is touched.
        assert patches == [("starter", self._FIXTURE_WELCOME_TITLE)]

    def test_reset_works_after_the_link_token_window_has_closed(self) -> None:
        # The whole point of authenticating with the session cookie rather than
        # the boot link token: late in a run the 5-minute link window has
        # closed, but the reset must still restore the title. The gateway here
        # 401s any ?token= request yet honours the cookie.
        base_url, patches, stop = self._fake_gateway(
            [{"key": "starter", "title": "Welcome renamed by gui test"}],
            self._COOKIE,
            reject_link_token=True,
        )
        try:
            self._runner(base_url, self._COOKIE).reset_seeded_titles()
        finally:
            stop()
        assert patches == [("starter", self._FIXTURE_WELCOME_TITLE)]

    def test_a_title_already_at_the_fixture_value_is_not_rewritten(self) -> None:
        base_url, patches, stop = self._fake_gateway(
            [{"key": "starter", "title": self._FIXTURE_WELCOME_TITLE}], self._COOKIE
        )
        try:
            self._runner(base_url, self._COOKIE).reset_seeded_titles()
        finally:
            stop()
        assert patches == []

    def test_no_cookie_no_ops(self) -> None:
        # Local reproduction without the cookie file: the reset must do nothing
        # rather than raise, so a scenario still runs.
        base_url, patches, stop = self._fake_gateway(
            [{"key": "starter", "title": "Welcome renamed by gui test"}], self._COOKIE
        )
        try:
            self._runner(base_url, "").reset_seeded_titles()
        finally:
            stop()
        assert patches == []

    def test_read_dashboard_cookie_parses_target_env(self, tmp_path: Path) -> None:
        env = tmp_path / "target.env"
        env.write_text(
            "GUI_BASE_URL=http://127.0.0.1:7788\n"
            "GUI_DASHBOARD_TOKEN=abc.def\n"
            "GUI_DASHBOARD_COOKIE=mc_token_7788=sess.cookie\n",
            encoding="utf-8",
        )
        assert harness.read_dashboard_cookie(env) == "mc_token_7788=sess.cookie"
        assert harness.read_dashboard_cookie(None) == ""
        assert harness.read_dashboard_cookie(tmp_path / "missing.env") == ""

    def test_a_non_http_base_url_is_refused_not_opened(self) -> None:
        # Defence in depth behind the scheme-restricted opener: a base URL that
        # is not http(s) must never reach a handler that could read a file.
        runner = self._runner("file:///etc", self._COOKIE)
        with pytest.raises(ValueError, match="non-HTTP"):
            runner._api_url("/api/chat/slots")
