"""A tip must not name a UI label, settings path, command, config key, route,
shortcut or tip id that does not exist.

``scripts/tips_freshness.py`` reads every tip in the curated and exploratory
banks, pulls the names out of its text and button, and resolves each against the
dashboard's English catalog, the settings registry, the route table, the
shortcut registry, the CLI parser and the config schema. A tip added tomorrow is
covered without a code edit. The first class runs it on the shipped banks; the
rest pin that each kind of name is caught, with a tiny fake dashboard so a real
rename is not needed to prove it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import tips_freshness as tf

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.xdist_group("tips_freshness_cli")


@pytest.fixture(scope="module", autouse=True)
def _one_cli_child() -> None:
    """Every command this module asks about, in ONE child interpreter."""
    tf.cli_resolve({"config set", "service install", "telemetry disable", "telemetry vanish"})


def _snapshot(**over: object) -> tf.Snapshot:
    """A fake dashboard: one Settings tab, one control, two routes, one shortcut."""
    snap = tf.Snapshot(
        catalog={
            "settings.tabs.chat.label": "Chat",
            "settings.tabs.general.label": "General",
            "pages.x.apps": "Apps",
            "pages.x.focus": "Focus mode",
        },
        registry=[
            {
                "id": "chat.split-view",
                "tab": "chat",
                "label": "Split View (Session Grid)",
                "params": {"sub": "sessions"},
            },
            {
                "id": "general.language",
                "tab": "general",
                "label": "Language",
                "configKey": "dashboard.language",
            },
        ],
        routes={"/apps": "page", "/settings/*": "page", "/old": "redirect"},
        shortcuts=frozenset({"toggle-focus-mode"}),
    )
    for key, value in over.items():
        setattr(snap, key, value)
    return snap


def _problem(tip: dict, snap: tf.Snapshot | None = None) -> list[str]:
    snap = snap or _snapshot()
    return [p for ref in tf.extract_refs(tip) if (p := tf.check_ref(snap, ref, ""))]


class TestShippedBanks:
    def test_no_tip_names_something_that_is_gone(self) -> None:
        findings = tf.check_head()
        assert not findings, "stale tips (fix the text or the button):\n" + "\n".join(
            f.line() for f in findings
        )

    def test_banks_are_read(self) -> None:
        snap = tf.load_snapshot(tf.worktree_reader())
        assert len(snap.banks["curated"]) >= 8
        assert len(snap.banks["exploratory"]) >= 5
        if (ROOT / "website").is_dir():  # a packaged install carries no website/ tree
            assert snap.has_website, "the dashboard sources moved: update scripts/tips_freshness.py"
            assert snap.shortcuts and snap.tab_labels


class TestEachKindOfNameIsCaught:
    def test_renamed_label(self) -> None:
        assert not _problem({"id": "a", "body": "Turn on **Focus mode** here."})
        assert _problem({"id": "a", "body": "Turn on **Zen mode** here."})

    def test_label_may_be_the_start_of_a_longer_registry_label(self) -> None:
        assert not _problem({"id": "a", "body": "Open **Settings › Chat › Split View**."})

    def test_unknown_settings_tab(self) -> None:
        assert _problem({"id": "a", "body": "Open **Settings › Display › Language**."})

    def test_control_moved_to_another_tab(self) -> None:
        found = _problem({"id": "a", "body": "Open **Settings › Chat › Language**."})
        assert found and "Settings > General" in found[0]
        assert not _problem({"id": "a", "body": "Open **Settings › General › Language**."})

    def test_arrow_value_is_not_a_label(self) -> None:
        assert not _problem({"id": "a", "body": "Set **Settings › General › Language → Klingon**."})

    def test_text_the_user_types_is_not_a_label(self) -> None:
        for body in (
            "Type **Do the thing** in chat.",
            "Ask Crew: **Do the thing.**",
            "Say **Hello?**",
        ):
            assert not _problem({"id": "a", "body": body}), body

    def test_keystrokes_are_not_labels(self) -> None:
        assert not _problem(
            {"id": "a", "body": "Press **⌘K** (**Ctrl+K**), or double-tap **Shift**."}
        )

    def test_route_that_is_gone(self) -> None:
        assert not _problem({"id": "a", "action": {"kind": "route", "route": "/apps"}})
        assert _problem({"id": "a", "action": {"kind": "route", "route": "/gone"}})

    def test_route_with_an_optional_parameter(self) -> None:
        snap = _snapshot(routes={"/chat/:slug?": "page"})
        assert snap.route_kind("/chat") == "page"
        assert snap.route_kind("/chat/abc") == "page"

    def test_a_wrapped_route_declaration_is_read(self, tmp_path: Path) -> None:
        app = '<Route path="/a" element={<A />} />\n<Route\n  path="/mcp"\n  element={<Navigate to="/x" />}\n/>\n'
        snap = tf.load_snapshot(lambda rel: app if rel == tf.APP_FILE else None)
        assert snap.routes == {"/a": "page", "/mcp": "redirect"}

    def test_tab_keys_follow_the_registry(self) -> None:
        snap = _snapshot(
            catalog={
                "settings.tabs.computerUse.label": "Computer Use",
                "sessionEnvironments.title": "Session Environments",
            }
        )
        assert snap.tab_labels == {
            "computer-use": "Computer Use",
            "session-environments": "Session Environments",
        }

    def test_settings_route_with_unknown_tab(self) -> None:
        assert not _problem(
            {"id": "a", "action": {"kind": "route", "route": "/settings/chat/sessions"}}
        )
        assert _problem({"id": "a", "action": {"kind": "route", "route": "/settings/nope"}})

    def test_shortcut_action(self) -> None:
        assert not _problem({"id": "a", "shortcut": "toggle-focus-mode"})
        assert _problem({"id": "a", "shortcut": "toggle-zen-mode"})

    def test_config_key(self) -> None:
        assert not _problem({"id": "a", "body": "Run `session.pool_size`."})
        assert _problem({"id": "a", "body": "Run `session.no_such_key`."})
        assert not _problem({"id": "a", "body": "Open `~/.kiro/crew/config.json`."})  # a file

    def test_cli_command(self) -> None:
        assert not _problem({"id": "a", "body": "Run **kirocrew telemetry disable**."})
        assert _problem({"id": "a", "body": "Run **kirocrew telemetry vanish**."})


_THINKING = {
    "id": "e99-x",
    "body": "**Side question?** Type `/side`.",
    "requires": [],
    "source": "https://x",
}
_CARD = {
    "id": "a",
    "title": "T",
    "body": "Open **Apps**.",
    "action": {"kind": "route", "label": "Open", "route": "/apps"},
}


class TestEachBankHasItsOwnRules:
    """Card tips and thinking-row tips are reviewed against different rules."""

    def test_a_valid_tip_of_each_kind_passes(self) -> None:
        assert tf.check_card_rules(_CARD) == []
        assert tf.check_thinking_rules(_THINKING) == []

    @pytest.mark.parametrize(
        "change",
        [
            {"doc": "cron-and-scheduling.md"},
            {"action": {"kind": "route", "label": "Open", "route": "https://example.com"}},
            {"action": {"kind": "link", "label": "Open", "route": "/apps"}},
            {"title": " "},
            {"requires": ["desktop"]},
            {"id": "Bad Id"},
        ],
    )
    def test_card_rules(self, change: dict) -> None:
        assert tf.check_card_rules({**_CARD, **change})

    @pytest.mark.parametrize(
        "change",
        [
            {"action": {"kind": "route", "label": "Open", "route": "/apps"}},
            {"title": "Not shown"},
            {"body": "Press **⌘K** to search."},
            {"body": "Press **Ctrl+K** to search."},
        ],
    )
    def test_thinking_rules(self, change: dict) -> None:
        assert tf.check_thinking_rules({**_THINKING, **change})

    def test_the_same_text_is_fine_in_one_bank_and_not_the_other(self) -> None:
        card_style = {**_THINKING, "action": _CARD["action"]}
        assert tf.check_thinking_rules(card_style)  # no button in the thinking row
        assert not tf.check_card_rules(
            {**_CARD, "body": "x" * 161}
        )  # no 160-character cap on a card
        assert not tf.check_card_rules(
            {**_CARD, "body": "Press **⌘K**."}
        )  # a card may name a chord


class TestReleaseReport:
    def test_lists_a_renamed_label_with_the_new_name(self) -> None:
        old = _snapshot()
        new = _snapshot(catalog={**old.catalog, "pages.x.focus": "Zen mode"})
        new.banks = {"curated": [{"id": "focus", "body": "Turn on **Focus mode**."}]}
        (finding,) = tf.release_findings(old, new)
        assert finding.tip_id == "focus"
        assert "renamed to 'Zen mode'" in finding.problem
        assert finding.fix == "say 'Zen mode'"

    def test_lists_a_control_that_moved_tabs(self) -> None:
        old = _snapshot()
        moved = [dict(old.registry[0], tab="general"), old.registry[1]]
        new = _snapshot(registry=moved)
        new.banks = {"curated": [{"id": "sv", "body": "Open **Settings › Chat › Split View**."}]}
        (finding,) = tf.release_findings(old, new)
        assert "moved out of Settings > Chat" in finding.problem
        assert "Settings > General > Split View" in finding.fix

    def test_lists_a_button_whose_target_changed(self) -> None:
        old = _snapshot()
        tip = {
            "id": "lang",
            "body": "x",
            "action": {"route": "/settings/general?highlight=general.language"},
        }
        old.banks = {"curated": [dict(tip, action={"route": "/apps"})]}
        new = _snapshot(
            registry=[old.registry[0], dict(old.registry[1], configKey="dashboard.lang")]
        )
        new.banks = {"curated": [tip]}
        (finding,) = tf.release_findings(old, new)
        assert "changed in the bank" in finding.problem
        assert "configKey" in finding.problem

    def test_a_label_only_button_edit_is_not_a_target_change(self) -> None:
        old, new = _snapshot(), _snapshot()
        action = {"kind": "route", "label": "Open", "route": "/apps"}
        old.banks = {"curated": [{"id": "a", "body": "x", "action": action}]}
        new.banks = {
            "curated": [{"id": "a", "body": "x", "action": {**action, "label": "Open Apps"}}]
        }
        assert tf.release_findings(old, new) == []

    def test_a_label_that_moved_to_another_catalog_key_is_not_a_rename(self) -> None:
        old = _snapshot(catalog={"a.focus": "Focus mode"})
        new = _snapshot(catalog={"b.focus": "Focus mode"})
        new.banks = {"curated": [{"id": "focus", "body": "Turn on **Focus mode**."}]}
        assert tf.release_findings(old, new) == []

    def test_a_route_that_became_a_redirect(self) -> None:
        old = _snapshot()
        new = _snapshot(routes={**old.routes, "/apps": "redirect"})
        new.banks = {"curated": [{"id": "apps", "body": "x", "action": {"route": "/apps"}}]}
        (finding,) = tf.release_findings(old, new)
        assert "was a page, now redirect" in finding.problem

    def test_unchanged_dashboard_lists_nothing(self) -> None:
        snap = _snapshot()
        snap.banks = {
            "curated": [
                {"id": "a", "body": "Turn on **Focus mode**.", "action": {"route": "/apps"}}
            ]
        }
        assert tf.release_findings(snap, snap) == []

    @pytest.mark.skipif(not (ROOT / "website").is_dir(), reason="no website/ tree")
    def test_report_renders_against_head(self) -> None:
        head = tf.load_snapshot(tf.worktree_reader())
        text = "\n".join(f.line() for f in tf.release_findings(head, head))
        assert text == ""
