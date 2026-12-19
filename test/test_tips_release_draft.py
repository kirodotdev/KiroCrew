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

from scripts import tips_freshness as tf
from scripts import tips_from_release as tr

ROOT = Path(__file__).resolve().parents[1]
LOCALES = "website/src/i18n/locales"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root, check=True, capture_output=True,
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


class TestInternalTagsAreReadOnlyByThePublicLoaders:
    def test_curated_loader_skips_an_internal_tip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import tips

        f = tmp_path / "c.json"
        keep = {**_CARD_LANG, "id": "a"}
        f.write_text(
            json.dumps(
                {
                    "tips": [
                        keep,
                        {**keep, "id": "b", "audience": "internal"},
                        {**keep, "id": "c", "audience": "external"},
                    ]
                }
            )
        )
        monkeypatch.setattr(tips, "_CURATED_FILE", f)
        assert [t["id"] for t in tips._load_curated_tips()] == ["a", "c"]

    def test_exploratory_loader_skips_an_internal_tip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import tips_exploratory as te

        f = tmp_path / "e.json"
        tip = {"id": "e1-a", "body": "Hi", "requires": [], "source": "https://x"}
        f.write_text(json.dumps({"tips": [tip, {**tip, "id": "e2-b", "audience": "internal"}]}))
        monkeypatch.setattr(te, "_FILE", f)
        te.load_exploratory_tips.cache_clear()
        try:
            assert [t["id"] for t in te.load_exploratory_tips()] == ["e1-a"]
            # An edition's own pool goes through clean_exploratory_tips and keeps its tags.
            assert [
                t["id"] for t in te.clean_exploratory_tips([{**tip, "audience": "internal"}])
            ] == ["e1-a"]
        finally:
            te.load_exploratory_tips.cache_clear()

    def test_tags_are_validated(self) -> None:
        assert tf.check_tags({"audience": "internal", "surface": "universal"}) == []
        assert tf.check_tags({}) == []
        assert len(tf.check_tags({"audience": "staff", "surface": "web"})) == 2
        assert (tf.DEFAULT_AUDIENCE, tf.DEFAULT_SURFACE) == ("all", "crew")


class TestDraftsMustPassTheBankChecks:
    def _check(self, tmp_path: Path, draft: dict) -> tuple[dict | None, str]:
        root = _tree(tmp_path)
        ctx = _ctx(root)
        snap = tf.load_snapshot(tf.worktree_reader(root))
        banks = {"curated": snap.banks["curated"], "exploratory": snap.banks["exploratory"]}
        return tr.validate_add(draft, ctx, banks, snap, tf.website_corpus(root))

    def test_a_good_card_tip_with_a_real_route(self, tmp_path: Path) -> None:
        tip = {"id": "split-view", "title": "Split a chat", "body": "Turn on **Settings > Chat > Split**.", "audience": "all", "surface": "crew", "translations": _DE,
               "action": {"kind": "route", "label": "Open Split", "route": "/settings/chat/sessions?highlight=chat.split"}}  # fmt: skip
        entry, why = self._check(tmp_path, {"bank": "card", "ref": "R1", "tip": tip})
        assert entry and not why, why
        assert entry["source"].endswith("/tag/v0.2.0") and entry["audience"] == "all"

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
            ({"title": "T", "body": "Go.", "audience": "staff"}, "audience"),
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
        res = tr.apply_drafts(root, ctx, {"add": [{"bank": "card", "ref": "R1", "tip": tip}]})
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
        res = tr.apply_drafts(root, _ctx(root), {"update": [long, chord, titled]})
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
