"""Drafting tip-bank changes from a release: scripts/tips_from_release.py.

The model only reads the notes and writes JSON. Everything after that is rule: each
draft passes the same checks CI runs on the banks, a renamed label or moved Settings tab
is rewritten without the model, and a retirement needs evidence in the tip itself. The
end-to-end tests run on a tiny repository built in a temp directory, with a real git tag
for "the last release".
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from scripts import tips_freshness as tf
from scripts import tips_from_release as tr

ROOT = Path(__file__).resolve().parents[1]
LOCALES = "website/src/i18n/locales"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root, check=True, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS,
    )  # fmt: skip


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _registry(entries: list[dict]) -> str:
    return "export const SETTINGS_REGISTRY = \n" + json.dumps(entries, indent=2) + "\n"


def _bank(tips: object) -> str:
    return tr.render_bank({"_comment": "c", "tips": tips})


_APP = '<Route path="/apps" element={<A />} />\n<Route path="/settings/*" element={<S />} />\n'
_CHAT = {
    "id": "chat.interface",
    "tab": "chat",
    "label": "Interface",
    "params": {"sub": "transcript"},
}
_LANG = {"id": "general.language", "tab": "general", "label": "Language"}
_SPLIT = {"id": "chat.split", "tab": "chat", "label": "Split", "params": {"sub": "sessions"}}
_DE = {
    "de": {
        "title": "Eine Sitzung teilen",
        "body": "Aktiviere **Einstellungen > Chat > Split**.",
        "action": "Teilen öffnen",
    }
}
_CARD_LANG = {
    "id": "language-picker", "feature": "Language", "title": "Pick a language",
    "body": "Open **Settings > Display > Language** to switch.", "why": "", "doc": "", "cta_prompt": "",
}  # fmt: skip


def _tree(tmp_path: Path) -> Path:
    """v0.1.0: Language lives under Display. HEAD: it lives under General, 'Split' is new,
    and the Apps page is gone."""
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    _git(root, "init", "-q")
    cat_old = {
        "settings": {
            "tabs": {
                "display": {"label": "Display"},
                "general": {"label": "General"},
                "chat": {"label": "Chat"},
            }
        }
    }
    _write(root, f"{LOCALES}/en.json", json.dumps({"x": {"apps": "Apps"}}, indent=2))
    curated = {"language_picker_body": _CARD_LANG["body"], "old_tip_body": "Open **Old thing**."}
    manual = {**cat_old, "components": {"tipCard": {"curated": curated}}}
    _write(root, f"{LOCALES}/en.manual.json", json.dumps(manual, indent=2))
    labels = {"display": "Anzeige", "general": "Allgemein", "chat": "Chat"}
    de_curated = {
        "language_picker_body": "Unter **Einstellungen > Anzeige > Sprache** umstellen.",
        "old_tip_body": "x",
        "old_tip_title": "x",
    }
    de = {
        "settings": {"tabs": {k: {"label": v} for k, v in labels.items()}},
        "components": {"tipCard": {"curated": de_curated}},
    }
    _write(root, f"{LOCALES}/de.json", json.dumps(de, indent=2))
    _write(
        root,
        "website/src/components/commandPalette/settingsRegistry.gen.ts",
        _registry([{**_LANG, "tab": "display"}, _CHAT]),
    )
    _write(root, "website/src/App.tsx", _APP + '<Route path="/old" element={<O />} />\n')
    _write(root, "website/src/lib/shortcutRegistry.ts", "")
    _write(root, "website/src/hooks/useTipShortcutCaps.ts", "")
    rows = "  'old-tip': 'components.tipCard.curated.old_tip_title',\n  'language-picker': 'x',\n"
    maps = "const CURATED_TIP_{}_KEY = {{\n{}}} as const\n"
    ts = "".join(maps.format(n, rows if n == "TITLE" else "") for n in ("TITLE", "BODY", "ACTION"))
    _write(root, "website/src/utils/curatedTips.ts", ts)
    old_tip = {
        "id": "old-tip",
        "title": "Old",
        "body": "Open **Old thing**.",
        "action": {"kind": "route", "label": "Open", "route": "/old"},
    }
    _write(root, tf.BANK_FILES["curated"], _bank([_CARD_LANG, old_tip]))
    _write(root, tf.BANK_FILES["exploratory"], _bank([]))
    _write(
        root,
        tf.CONTEXT_FILE,
        tr.render_bank({"_comment": "c", "tips": {"old-tip": {"when": ["rate_limited"]}}}),
    )
    _write(root, "src/kiro_crew/tips.py", '_RETIRED_CURATED_IDS = frozenset({"gone-one"})\n')
    _write(
        root,
        "CHANGELOG.md",
        "# Changelog\n\n## [0.2.0] - 2026-01-01\n\nTheme.\n\n### Language\n\n- **Split**: Settings > Chat has Split.\n- **Old thing removed**: the Old page is gone.\n",
    )
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "v1")
    _git(root, "tag", "v0.1.0")
    # HEAD: Language moved to General, Split added, /old removed.
    _write(
        root,
        "website/src/components/commandPalette/settingsRegistry.gen.ts",
        _registry([_LANG, _CHAT, _SPLIT]),
    )
    _write(root, "website/src/App.tsx", _APP)
    return root


def _ctx(root: Path) -> dict:
    return tr.build_context("0.2.0", root, "v0.1.0")


@pytest.fixture(autouse=True)
def _restore_root():
    saved = tf.ROOT
    yield
    tf.ROOT = saved


class TestReleaseNotes:
    def test_items_of_a_real_section(self) -> None:
        items = tr.release_items((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), "0.17.0")
        assert len(items) > 20
        assert items[0].ref == "R1" and items[0].section and items[0].title and items[0].text
        assert not any(
            i.title.startswith("In Kiro Crew 0.17.0") for i in items
        )  # not the theme paragraph

    def test_unknown_version_is_an_error(self) -> None:
        with pytest.raises(SystemExit):
            tr.release_items("## [0.1.0] - 2026-01-01\n\n### A\n\n- **B**: c\n", "9.9.9")

    def test_previous_stable_tag(self, tmp_path: Path) -> None:
        _git(tmp_path, "init", "-q")
        _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "x")
        for tag in ("v0.1.0", "v0.2.0", "v0.2.1-rc.1", "v0.3.0-rc.2"):
            _git(tmp_path, "tag", tag)
        assert tr.previous_tag("0.3.0", tmp_path) == "v0.2.0"


class TestBankFiles:
    @pytest.mark.parametrize("name", ["tips_curated", "tips_exploratory", "tips_context"])
    def test_render_matches_the_shipped_layout(self, name: str) -> None:
        text = (ROOT / f"src/kiro_crew/data/{name}.json").read_text(encoding="utf-8")
        assert tr.render_bank(json.loads(text)) == text


class TestDraftsMustPassTheBankChecks:
    def _check(self, tmp_path: Path, draft: dict) -> tuple[dict | None, str]:
        root = _tree(tmp_path)
        ctx = _ctx(root)
        snap = tf.load_snapshot(tf.worktree_reader(root))
        banks = {"curated": snap.banks["curated"], "exploratory": snap.banks["exploratory"]}
        return tr.validate_add(draft, ctx, banks, snap, tf.website_corpus(root))

    def test_a_good_card_tip_with_a_real_route(self, tmp_path: Path) -> None:
        tip = {"id": "split-view", "title": "Split a chat", "body": "Turn on **Settings > Chat > Split**.", "translations": _DE,
               "action": {"kind": "route", "label": "Open Split", "route": "/settings/chat/sessions?highlight=chat.split"}}  # fmt: skip
        entry, why = self._check(tmp_path, {"bank": "card", "ref": "R1", "tip": tip})
        assert entry and not why, why
        assert entry["source"].endswith("/tag/v0.2.0")

    def test_a_card_tip_needs_a_real_translation_in_every_language(self, tmp_path: Path) -> None:
        base = {"id": "x-tip", "title": "T", "body": "Open **Settings > Chat > Split**.", "action": {"kind": "route", "label": "Open", "route": "/settings/chat/sessions?highlight=chat.split"}}  # fmt: skip
        for translations, needle in (
            (None, "needs translations"),
            ({}, "no de translation"),
            (
                {"de": {"title": "T", "body": "Öffne **A** und **B**.", "action": "Auf"}},
                "different number of bold",
            ),
            (
                {"de": {"title": "Titel", "body": "Öffne {{x}} **A > B**.", "action": "Auf"}},
                "braces",
            ),
            (
                {
                    "de": {
                        "title": "Titel",
                        "body": "Open **Settings > Chat > Split**.",
                        "action": "Open this settings page",
                    }
                },
                "still English",
            ),
        ):
            entry, why = self._check(
                tmp_path / needle[:4],
                {"bank": "card", "tip": {**base, "translations": translations}},
            )
            assert entry is None and needle in why, (needle, why)

    @pytest.mark.parametrize(
        ("tip", "needle"),
        [
            ({"title": "T", "body": "Open **Settings > Chat > Nope**."}, "not a label"),
            (
                {
                    "title": "T",
                    "body": "Go.",
                    "action": {"kind": "route", "label": "Go", "route": "/nowhere"},
                },
                "not a dashboard route",
            ),
            (
                {
                    "title": "T",
                    "body": "Go.",
                    "action": {"kind": "route", "label": "Go", "route": "https://example.com"},
                },
                "internal route",
            ),
            ({"title": "T" * 201, "body": "Go."}, "over 200"),
            ({"title": "Pick a language", "body": "Go."}, "same title"),
        ],
    )
    def test_a_bad_card_tip_is_dropped_with_a_reason(
        self, tmp_path: Path, tip: dict, needle: str
    ) -> None:
        entry, why = self._check(tmp_path, {"bank": "card", "tip": {"id": "x-tip", **tip}})
        assert entry is None and needle in why

    def test_a_good_thinking_tip_gets_the_next_id_and_the_release_as_source(
        self, tmp_path: Path
    ) -> None:
        tip = {"id": "side", "body": "**Side question?** Ask it.", "requires": []}
        entry, why = self._check(tmp_path, {"bank": "thinking", "tip": tip})
        assert entry and not why, why
        assert (
            entry["id"] == "e01-side"
            and entry["source"] == "https://github.com/kirodotdev/KiroCrew/releases/tag/v0.2.0"
        )

    @pytest.mark.parametrize(
        ("tip", "needle"),
        [
            ({"body": "x" * 161}, "loader would drop"),
            ({"body": "Press **Ctrl+K**."}, "chord"),
            ({"body": "Hi", "requires": ["no-such-key"]}, "loader would drop"),
            (
                {"body": "Hi", "action": {"kind": "route", "label": "x", "route": "/apps"}},
                "no button",
            ),
        ],
    )
    def test_a_bad_thinking_tip_is_dropped(self, tmp_path: Path, tip: dict, needle: str) -> None:
        entry, why = self._check(
            tmp_path, {"bank": "thinking", "tip": {"id": "t", "requires": [], **tip}}
        )
        assert entry is None and needle in why


class TestRules:
    def test_a_moved_tab_is_rewritten_in_english_and_in_a_translation(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        out = tmp_path / "out"
        out.mkdir()
        ctx = _ctx(root)
        res = tr.apply_drafts(root, ctx, {})
        assert res.updated and "is under Settings > General" in res.updated[0]
        bank = json.loads((root / tf.BANK_FILES["curated"]).read_text(encoding="utf-8"))
        assert "**Settings > General > Language**" in bank["tips"][0]["body"]
        de = (root / f"{LOCALES}/de.json").read_text(encoding="utf-8")
        assert "**Einstellungen > Allgemein > Sprache**" in de
        manual = (root / f"{LOCALES}/en.manual.json").read_text(encoding="utf-8")
        assert "**Settings > General > Language**" in manual

    def test_a_test_that_quotes_the_old_sentence_is_named(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        _write(root, "test/test_pin.py", f"BODY = {_CARD_LANG['body']!r}\n")
        _git(root, "add", "-A")
        res = tr.apply_drafts(root, _ctx(root), {})
        assert any("test/test_pin.py" in m for m in res.manual)

    def test_a_model_nomination_alone_does_not_retire_a_tip(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        res = tr.apply_drafts(
            root, _ctx(root), {"retire": [{"id": "language-picker", "why": "model says so"}]}
        )
        assert not any("language-picker" in r for r in res.retired)
        assert any("nothing it names is gone" in why for _, why in res.dropped)

    def test_a_retired_localized_tip_leaves_no_catalog_rows(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        ctx = _ctx(root)
        res = tr.apply_drafts(root, ctx, {})  # no model: the removed /old route is evidence enough
        assert [r for r in res.retired if "old-tip" in r]
        bank = json.loads((root / tf.BANK_FILES["curated"]).read_text(encoding="utf-8"))
        assert [t["id"] for t in bank["tips"]] == ["language-picker"]
        assert json.loads((root / tf.CONTEXT_FILE).read_text(encoding="utf-8"))["tips"] == {}
        assert "old_tip_" not in (root / f"{LOCALES}/de.json").read_text(encoding="utf-8")
        assert "old-tip" not in (root / "website/src/utils/curatedTips.ts").read_text(
            encoding="utf-8"
        )
        assert '"gone-one", "old-tip"' in (root / "src/kiro_crew/tips.py").read_text(
            encoding="utf-8"
        )
        json.loads((root / f"{LOCALES}/de.json").read_text(encoding="utf-8"))  # still valid JSON

    def test_a_card_tip_lands_in_the_catalog_in_every_language(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        ctx = _ctx(root)
        tip = {"id": "split-view", "title": "Split a chat", "body": "Turn on **Settings > Chat > Split**.", "translations": _DE,
               "action": {"kind": "route", "label": "Open Split", "route": "/settings/chat/sessions?highlight=chat.split"}}  # fmt: skip
        res = tr.apply_drafts(
            root,
            ctx,
            {
                "items": [{"ref": "R1", "class": "new"}],
                "add": [{"bank": "card", "ref": "R1", "tip": tip}],
            },
        )
        assert [e["id"] for e in res.added] == ["split-view"]
        manual = json.loads((root / f"{LOCALES}/en.manual.json").read_text(encoding="utf-8"))[
            "components"
        ]["tipCard"]["curated"]
        assert (
            manual["split_view_title"] == "Split a chat"
            and manual["split_view_action"] == "Open Split"
        )
        de = json.loads((root / f"{LOCALES}/de.json").read_text(encoding="utf-8"))["components"][
            "tipCard"
        ]["curated"]
        assert de["split_view_title"] == "Eine Sitzung teilen"
        assert "**Einstellungen > Allgemein > Sprache**" not in de["split_view_body"]
        ts = (root / "website/src/utils/curatedTips.ts").read_text(encoding="utf-8")
        assert (
            ts.count("'split-view': 'components.tipCard.curated.split_view_") == 2 + 1
        )  # title, body, action

    @pytest.mark.parametrize(
        "drafts",
        [
            {"add": ["text", {"bank": ["card"], "tip": {}}, {"bank": "card", "tip": "x"}]},
            {
                "update": [
                    {"id": "language-picker", "fields": {"body": None}},
                    {"id": 5, "fields": {}},
                ]
            },
            {"retire": [{"id": "old-tip", "why": None}, "old-tip"]},
            {"items": [None, {"ref": "R1", "class": None, "note": None}]},
            ["not", "an", "object"],
        ],
    )
    def test_a_malformed_reply_never_aborts_the_run(self, tmp_path: Path, drafts: object) -> None:
        root = _tree(tmp_path)
        res = tr.apply_drafts(root, _ctx(root), drafts)  # type: ignore[arg-type]
        assert res.updated  # the rule-based tab move still ran
        json.loads((root / tf.BANK_FILES["curated"]).read_text(encoding="utf-8"))

    def test_a_drafted_rewrite_must_pass_the_bank_checks(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        _write(
            root,
            tf.BANK_FILES["exploratory"],
            _bank([{"id": "e01-a", "body": "Hello there.", "requires": [], "source": "https://x"}]),
        )
        long = {"id": "e01-a", "fields": {"body": "x" * 161}}
        chord = {"id": "e01-a", "fields": {"body": "Press **Ctrl+K**."}}
        titled = {"id": "e01-a", "fields": {"title": "Not allowed", "body": "Hello again."}}
        ctx = _ctx(root)
        ctx["affected"] = [{"tip_id": "e01-a"}]
        res = tr.apply_drafts(root, ctx, {"update": [long, chord, titled]})
        bank = json.loads((root / tf.BANK_FILES["exploratory"]).read_text(encoding="utf-8"))["tips"]
        assert bank[0]["body"] == "Hello again." and "title" not in bank[0]
        assert len(res.dropped) == 2

    def test_the_release_is_judged_by_its_own_tag_not_by_main(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "v2")
        _git(root, "tag", "v0.2.0")
        later = _registry(
            [_LANG, _CHAT, _SPLIT, {"id": "chat.later", "tab": "chat", "label": "Later"}]
        )
        _write(root, "website/src/components/commandPalette/settingsRegistry.gen.ts", later)
        added = [c["label"] for c in _ctx(root)["changes"]["controls_added"]]
        assert "Split" in added and "Later" not in added

    def test_a_moved_control_is_not_retired_and_a_prefix_is_not_a_match(
        self, tmp_path: Path
    ) -> None:
        root = _tree(tmp_path)
        button = {
            "kind": "route",
            "label": "Open",
            "route": "/settings/chat/sessions?highlight=chat.split",
        }
        tip = {"id": "split-tip", "title": "Split", "body": "Open it.", "action": button}
        prefix = {
            **tip,
            "id": "prefix-tip",
            "title": "Prefix",
            "action": {**button, "route": "/settings/chat/sessions?highlight=chat.spl"},
        }
        _write(root, tf.BANK_FILES["curated"], _bank([tip, prefix]))
        old = tf.load_snapshot(tf.git_reader("v0.1.0", root))
        new = tf.load_snapshot(tf.worktree_reader(root))
        assert not tr._control_removed(old, new, button["route"])  # chat.split is new, not removed
        gone = _registry(
            [_LANG, _CHAT]
        )  # chat.interface stays; a control that existed before is deleted
        _write(root, "website/src/components/commandPalette/settingsRegistry.gen.ts", gone)
        new = tf.load_snapshot(tf.worktree_reader(root))
        assert (
            tr._control_removed(old, new, "/settings/chat/transcript?highlight=chat.interface")
            is False
        )
        moved = _registry([_LANG, {**_CHAT, "tab": "display", "id": "display.interface"}])
        _write(root, "website/src/components/commandPalette/settingsRegistry.gen.ts", moved)
        new = tf.load_snapshot(tf.worktree_reader(root))
        assert not tr._control_removed(
            old, new, "/settings/chat/transcript?highlight=chat.interface"
        )

    def test_an_id_that_ever_shipped_cannot_be_reused(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        _write(root, "src/kiro_crew/tips.py", '_RETIRED_CURATED_IDS = frozenset({"split-view"})\n')
        tip = {
            "id": "split-view",
            "title": "Split a chat",
            "body": "Turn on **Settings > Chat > Split**.",
            "translations": _DE,
        }
        res = tr.apply_drafts(
            root,
            _ctx(root),
            {
                "items": [{"ref": "R1", "class": "new"}],
                "add": [{"bank": "card", "ref": "R1", "tip": tip}],
            },
        )
        assert not res.added and any("is taken" in why for _, why in res.dropped)

    def test_untyped_ref_and_when_do_not_abort(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        tip = {"id": "side", "body": "Ask a **side** question.", "requires": []}
        drafts = {
            "items": [{"ref": ["R1"], "class": "new"}],
            "add": [{"bank": "thinking", "tip": tip, "when": 7, "ref": ["R1"]}],
        }
        res = tr.apply_drafts(root, _ctx(root), drafts)
        assert res.updated  # the rule-based edit still ran

    def test_wrapped_and_untitled_bullets_are_whole_items(self) -> None:
        md = (
            "## [0.2.0] - 2026-01-01\n\nTheme.\n\n### Area\n\n"
            "- **Persistent mode**: keeps a window\n  open across chats.\n- Works with GitHub Enterprise hosts.\n"
        )
        items = tr.release_items(md, "0.2.0")
        assert [(i.title, i.text) for i in items] == [
            ("Persistent mode", "keeps a window open across chats."),
            ("Area", "Works with GitHub Enterprise hosts."),
        ]

    def test_a_button_must_point_at_the_pane_that_holds_its_control(self, tmp_path: Path) -> None:
        snap = tf.load_snapshot(tf.worktree_reader(_tree(tmp_path)))
        ok = "/settings/chat/transcript?highlight=chat.interface"
        assert tr.highlight_problems(snap, ok) == []
        assert tr.highlight_problems(snap, "/settings/chat/sessions?highlight=chat.interface")
        assert tr.highlight_problems(snap, "/settings/chat/transcript?highlight=chat.nope")

    def test_a_highlight_on_a_page_that_is_not_settings_is_rejected(self, tmp_path: Path) -> None:
        snap = tf.load_snapshot(tf.worktree_reader(_tree(tmp_path)))
        assert tr.highlight_problems(snap, "/apps?highlight=general.language")

    def test_a_short_translation_equal_to_the_english_is_rejected(self) -> None:
        entry = {"title": "Copy address", "body": "Do **a**.", "action": {"label": "Open"}}
        tr_ = {"de": {"title": "Copy address", "body": "Tue **a**.", "action": "Offnen"}}
        assert any("still English" in m for m in tr.check_translations(entry, tr_, ["de"]))

    def test_a_rewrite_that_names_the_wrong_tab_is_rejected(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        _write(
            root,
            tf.BANK_FILES["exploratory"],
            _bank([{"id": "e01-a", "body": "Hello there.", "requires": [], "source": "https://x"}]),
        )
        bad = {"id": "e01-a", "fields": {"body": "Open **Settings > Chat > Language**."}}
        ctx = _ctx(root)
        ctx["affected"] = [{"tip_id": "e01-a"}]
        res = tr.apply_drafts(root, ctx, {"update": [bad]})
        assert any("e01-a" in w and "Language" in why for w, why in res.dropped)

    def test_a_rewrite_of_a_tip_the_release_did_not_touch_is_left_for_a_person(
        self, tmp_path: Path
    ) -> None:
        root = _tree(tmp_path)
        _write(
            root,
            tf.BANK_FILES["exploratory"],
            _bank([{"id": "e01-a", "body": "Hello there.", "requires": [], "source": "https://x"}]),
        )
        res = tr.apply_drafts(
            root, _ctx(root), {"update": [{"id": "e01-a", "fields": {"body": "Something else."}}]}
        )
        bank = json.loads((root / tf.BANK_FILES["exploratory"]).read_text(encoding="utf-8"))["tips"]
        assert bank[0]["body"] == "Hello there." and any("e01-a" in m for m in res.manual)

    def test_a_control_on_a_channel_pane_gets_the_pane_in_its_route(self) -> None:
        entry = {
            "id": "channels.webex-allow",
            "tab": "channels",
            "params": {"channel": "webex", "x": "1"},
        }
        assert tr._route_for(entry) == "/settings/channels/webex?highlight=channels.webex-allow&x=1"

    def test_a_non_string_translation_is_rejected(self) -> None:
        entry = {"title": "T", "body": "Do **a**.", "action": {"label": "Open"}}
        bad = {"de": {"title": ["Titel"], "body": "Tue **a**.", "action": "Offnen"}}
        assert any("not a string" in m for m in tr.check_translations(entry, bad, ["de"]))

    def test_a_removal_in_the_tags_is_not_enough_when_the_button_works_here(
        self, tmp_path: Path
    ) -> None:
        root = _tree(tmp_path)
        ctx = _ctx(root)
        ctx["changes"]["routes_removed"].append(
            "/apps"
        )  # removed in the release tags, present on this checkout
        apps_tip = {
            "id": "apps-tip",
            "title": "Apps",
            "body": "Open it.",
            "action": {"kind": "route", "label": "Open", "route": "/apps"},
        }
        _write(root, tf.BANK_FILES["curated"], _bank([apps_tip]))
        res = tr.apply_drafts(root, ctx, {})
        assert not any("apps-tip" in r for r in res.retired)

    def test_a_button_on_the_wrong_pane_is_not_a_reason_to_retire(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        route = "/settings/display?highlight=general.language"  # the control exists, on another tab
        tip = {
            "id": "lang-tip",
            "title": "Lang",
            "body": "Open it.",
            "action": {"kind": "route", "label": "Open", "route": route},
        }
        _write(root, tf.BANK_FILES["curated"], _bank([tip]))
        res = tr.apply_drafts(root, _ctx(root), {"retire": [{"id": "lang-tip"}]})
        assert not res.retired

    def test_a_removed_shortcut_retires_its_thinking_tip_without_a_model(
        self, tmp_path: Path
    ) -> None:
        root = _tree(tmp_path)
        tip = {
            "id": "e01-stash",
            "body": "Stash a draft.",
            "requires": [],
            "source": "https://x",
            "shortcut": "stash-prompt",
        }
        _write(root, tf.BANK_FILES["exploratory"], _bank([tip]))
        ctx = _ctx(root)
        ctx["changes"]["shortcuts_removed"] = ["stash-prompt"]
        res = tr.apply_drafts(root, ctx, {})
        assert [r for r in res.retired if "e01-stash" in r]

    def test_text_that_cannot_be_written_never_empties_a_bank(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        _write(root, tf.BANK_FILES["exploratory"], _bank([]))
        tip = {"id": "side", "body": "Bad \ud800 text.", "requires": []}
        res = tr.apply_drafts(
            root, _ctx(root), {"add": [{"bank": "thinking", "ref": "R1", "tip": tip}]}
        )
        assert not res.added
        assert (
            json.loads((root / tf.BANK_FILES["exploratory"]).read_text(encoding="utf-8"))["tips"]
            == []
        )

    def test_an_add_must_cite_a_release_item_that_is_not_a_skip(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        tip = {"id": "side", "body": "Ask a side question.", "requires": []}
        rows = [
            {"bank": "thinking", "tip": tip},
            {"bank": "thinking", "ref": "R99", "tip": tip},
            {"bank": "thinking", "ref": "R1", "tip": tip},
        ]
        drafts = {"items": [{"ref": "R1", "class": "skip"}], "add": rows}
        res = tr.apply_drafts(root, _ctx(root), drafts)
        assert not res.added and len(res.dropped) == 3

    def test_a_link_must_carry_the_params_its_control_needs(self, tmp_path: Path) -> None:
        snap = tf.load_snapshot(tf.worktree_reader(_tree(tmp_path)))
        snap.registry.append(
            {
                "id": "memory.pinned",
                "tab": "memory",
                "label": "Pinned",
                "params": {"focus": "settings"},
            }
        )
        assert tr.highlight_problems(snap, "/settings/memory?highlight=memory.pinned")
        assert not tr.highlight_problems(
            snap, "/settings/memory?highlight=memory.pinned&focus=settings"
        )

    def test_a_shortened_translated_path_is_rejected(self) -> None:
        entry = {
            "title": "T",
            "body": "Open **Settings > Chat > Split**.",
            "action": {"label": "Open"},
        }
        short = {
            "de": {"title": "Titel", "body": "Offne **Einstellungen > Chat**.", "action": "Offnen"}
        }
        assert any("path" in m for m in tr.check_translations(entry, short, ["de"]))

    def test_an_add_for_a_removed_item_is_dropped(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        tip = {"id": "side", "body": "Ask a side question.", "requires": []}
        drafts = {
            "items": [{"ref": "R1", "class": "removed"}],
            "add": [{"bank": "thinking", "ref": "R1", "tip": tip}],
        }
        assert not tr.apply_drafts(root, _ctx(root), drafts).added

    def test_retiring_a_tip_leaves_the_same_named_keys_outside_the_curated_block(
        self, tmp_path: Path
    ) -> None:
        root = _tree(tmp_path)
        de = json.loads((root / f"{LOCALES}/de.json").read_text(encoding="utf-8"))
        de["app"] = {"old_tip_title": "Kopfzeile bleibt"}
        _write(root, f"{LOCALES}/de.json", json.dumps(de, indent=2))
        tr.apply_drafts(root, _ctx(root), {})  # the removed /old route retires old-tip
        assert "Kopfzeile bleibt" in (root / f"{LOCALES}/de.json").read_text(encoding="utf-8")

    def test_a_nominated_tip_whose_control_only_moved_is_kept(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        route = "/settings/chat/transcript?highlight=chat.interface"
        tip = {
            "id": "iface",
            "title": "I",
            "body": "Open it.",
            "action": {"kind": "route", "label": "Open", "route": route},
        }
        _write(root, tf.BANK_FILES["curated"], _bank([tip]))
        other = {
            "id": "chat.other",
            "tab": "chat",
            "label": "Other",
            "params": {"sub": "transcript"},
        }
        moved = _registry([_LANG, other, {**_CHAT, "tab": "display", "id": "display.interface"}])
        _write(root, "website/src/components/commandPalette/settingsRegistry.gen.ts", moved)
        res = tr.apply_drafts(root, _ctx(root), {"retire": [{"id": "iface"}]})
        assert not res.retired

    def test_a_malformed_button_url_is_dropped_not_fatal(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        tip = {
            "id": "bad-url",
            "title": "T",
            "body": "Go.",
            "translations": _DE,
            "action": {"kind": "route", "label": "Go", "route": "//[bad/x"},
        }
        res = tr.apply_drafts(
            root,
            _ctx(root),
            {
                "items": [{"ref": "R1", "class": "new"}],
                "add": [{"bank": "card", "ref": "R1", "tip": tip}],
            },
        )
        assert not res.added and res.dropped

    def test_the_fallback_report_lists_every_release_item(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        ctx = _ctx(root)
        text = tr.report(ctx, tr.apply_drafts(root, ctx, {}), [], False)
        assert "still need a decision" in text and "R1" in text and "R2" in text

    def test_a_name_in_the_plain_text_is_not_swapped_for_the_bold_one(self) -> None:
        en = {"k.shell": "Default shell"}
        loc = {"k.shell": "Standard-Shell"}
        out = tr.localize_body(
            "Pick the **Default shell**.", "Der Standardshell: waehle **Standardshell**.", en, loc
        )
        assert out == "Der Standardshell: waehle **Standard-Shell**."

    def test_adds_are_capped_and_the_report_names_what_was_dropped(self, tmp_path: Path) -> None:
        root = _tree(tmp_path)
        ctx = _ctx(root)
        drafts = {
            "items": [{"ref": "R1", "class": "new", "note": "n"}],
            "add": [{"bank": "thinking", "ref": "R1", "tip": {"id": f"t{n}", "body": f"**Hi {n}?** Ask it.", "requires": []}} for n in range(5)],
        }  # fmt: skip
        res = tr.apply_drafts(root, ctx, drafts)
        assert len(res.added) == tr.MAX_ADDS["thinking"]
        assert sum("more than" in why for _, why in res.dropped) == 2
        text = tr.report(ctx, res, [], True)
        assert (
            "Thinking-row tip: one line" in text
            and "Card tip: action-first" in text
            and "R1" in text
        )
        assert not [
            f for f in tf.check_head(tf.worktree_reader(root), corpus="") if f.bank == "exploratory"
        ]
