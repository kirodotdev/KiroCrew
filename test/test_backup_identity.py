"""Identity hashes: what two homes must agree on after a restore, and what they may differ in."""

from __future__ import annotations

from kiro_crew.backup_identity import (
    DROPPED,
    cron_identity,
    lesson_identity,
    memory_identity,
    pin_identity,
    session_identity,
    skill_identity,
    tree_identity,
)

HOME = "/home/alice/.kiro/crew"


class TestMemories:
    def test_order_does_not_matter(self) -> None:
        a = {"id": "1", "content": "x", "kind": "fact", "tags": ["a", "b"], "store": "main"}
        b = {"id": "2", "content": "y", "kind": "fact", "tags": [], "store": "main"}
        assert memory_identity([a, b]) == memory_identity([b, a])

    def test_tag_order_does_not_matter(self) -> None:
        a = {"id": "1", "content": "x", "kind": "k", "tags": ["a", "b"], "store": "s"}
        b = {**a, "tags": ["b", "a"]}
        assert memory_identity([a]) == memory_identity([b])

    def test_content_change_changes_the_hash(self) -> None:
        a = {"id": "1", "content": "x", "kind": "k", "tags": [], "store": "s"}
        assert memory_identity([a]) != memory_identity([{**a, "content": "y"}])

    def test_the_store_name_is_part_of_the_identity(self) -> None:
        a = {"id": "1", "content": "x", "kind": "k", "tags": [], "store": "s"}
        assert memory_identity([a]) != memory_identity([{**a, "store": "t"}])

    def test_the_row_boundary_is_not_ambiguous(self) -> None:
        one = {"id": "1", "content": "ab", "kind": "k", "tags": [], "store": "s"}
        two = {"id": "1", "content": "a", "kind": "bk", "tags": [], "store": "s"}
        assert memory_identity([one]) != memory_identity([two])

    def test_free_text_holding_a_home_path_is_hashed_as_is(self) -> None:
        text = f"see {HOME}/notes"
        row = {"id": "1", "content": text, "kind": "k", "tags": [], "store": "s"}
        assert memory_identity([row]) == memory_identity([dict(row)])


def test_pins_and_lessons() -> None:
    assert pin_identity(["b", "a"]) == pin_identity(["a", "b"])
    assert pin_identity(["a"]) != pin_identity(["a", "b"])
    assert lesson_identity([("1", "t"), ("2", "u")]) == lesson_identity([("2", "u"), ("1", "t")])
    assert lesson_identity([("1", "t")]) != lesson_identity([("1", "u")])


class TestSessions:
    @staticmethod
    def _rows() -> list[bytes]:
        return [b'{"role":"user","text":"hi"}', b'{"role":"assistant","text":"yo"}']

    def test_a_project_under_the_home_anchor_is_normalized(self) -> None:
        on_a = {"key": "c1", "project": f"{HOME}/workspace/p"}
        on_b = {"key": "c1", "project": "/Users/bob/.kiro/crew/workspace/p"}
        assert session_identity("c1", on_a, self._rows(), home_anchor=HOME) == session_identity(
            "c1", on_b, self._rows(), home_anchor="/Users/bob/.kiro/crew"
        )

    def test_a_project_outside_the_home_is_dropped(self) -> None:
        """R2: an external path the target lacks is dropped on restore, so it hashes as dropped."""
        with_path = session_identity(
            "c1", {"key": "c1", "project": "/work/elsewhere"}, self._rows(), home_anchor=HOME
        )
        dropped = session_identity(
            "c1", {"key": "c1", "project": DROPPED}, self._rows(), home_anchor=HOME
        )
        without = session_identity("c1", {"key": "c1"}, self._rows(), home_anchor=HOME)
        assert with_path == dropped == without

    def test_a_changed_row_changes_the_hash(self) -> None:
        head = {"key": "c1"}
        rows = self._rows()
        changed = [rows[0], b'{"role":"assistant","text":"no"}']
        assert session_identity("c1", head, rows, home_anchor=HOME) != session_identity(
            "c1", head, changed, home_anchor=HOME
        )

    def test_row_order_matters(self) -> None:
        head = {"key": "c1"}
        rows = self._rows()
        assert session_identity("c1", head, rows, home_anchor=HOME) != session_identity(
            "c1", head, rows[::-1], home_anchor=HOME
        )

    def test_the_retain_flag_is_ignored(self) -> None:
        """R1: restore writes ``retain: true`` on archive segments; identity must not see it."""
        plain = session_identity("c1", {"key": "c1"}, self._rows(), home_anchor=HOME)
        kept = session_identity("c1", {"key": "c1", "retain": True}, self._rows(), home_anchor=HOME)
        assert plain == kept


class TestCrons:
    JOB = {
        "id": "j1",
        "schedule": "0 * * * *",
        "message": "m",
        "command": None,
        "script_sha256": "abc",
        "agent": "a",
        "env": {"TOKEN": "x", "B": "y"},
    }

    def test_enabled_and_paused_are_not_identity(self) -> None:
        a = {**self.JOB, "enabled": True, "paused": False, "next_run": "t1"}
        b = {**self.JOB, "enabled": False, "paused": True, "next_run": "t2"}
        assert cron_identity([a]) == cron_identity([b])

    def test_env_values_are_not_identity_but_keys_are(self) -> None:
        blanked = {**self.JOB, "env": {"TOKEN": "", "B": ""}}
        assert cron_identity([self.JOB]) == cron_identity([blanked])
        fewer = {**self.JOB, "env": {"B": "y"}}
        assert cron_identity([self.JOB]) != cron_identity([fewer])

    def test_a_schedule_change_changes_the_hash(self) -> None:
        assert cron_identity([self.JOB]) != cron_identity([{**self.JOB, "schedule": "5 * * * *"}])


def test_tree_identity_hashes_names_and_bytes(tmp_path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f.md").write_bytes(b"one")
    first = tree_identity(tmp_path / "a")
    (tmp_path / "a" / "f.md").write_bytes(b"two")
    assert tree_identity(tmp_path / "a") != first
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "f.md").write_bytes(b"two")
    assert tree_identity(tmp_path / "b") == tree_identity(tmp_path / "a")
    (tmp_path / "b" / "g.md").write_bytes(b"")
    assert tree_identity(tmp_path / "b") != tree_identity(tmp_path / "a")


def test_skill_identity_is_name_plus_tree(tmp_path) -> None:
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "SKILL.md").write_bytes(b"s")
    assert skill_identity("deploy", tmp_path / "deploy") != skill_identity(
        "other", tmp_path / "deploy"
    )
