"""
Reclaiming the ``workspace_root()/<key>`` directory each subagent and stateless cron run
gets: only the two names Crew writes, inside the two directories it creates, with
``rmdir`` for every directory. A reclaim uses only evidence the deciding process owns
(its registry, its own data home's pid ledger), never another process's pid or marker.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import unittest.mock
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import requires_symlinks
from kiro_crew import session_pid, session_work_dir
from kiro_crew.acp.types import ACP_BACKEND_KIRO
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workspace_cli_settings import CLI_SETTINGS_LOCK_NAME

OTHER_HOME = "f" * 24
PREDECESSOR_PID = 12345


def _marker_text(home: str | None = None, pid: int | str | None = None) -> str:
    return f"{session_work_dir.data_home_id() if home is None else home}\n" + str(
        os.getpid() if pid is None else pid
    )


def _residue_dir(
    root: Path,
    name: str,
    *,
    age_secs: float = 0.0,
    marked: bool = True,
    home: str | None = None,
    owner_pid: int | str | None = None,
    raw_marker: str | None = None,
    kiro_cli_agents: bool = False,
) -> Path:
    """A run directory exactly as a marked spawn leaves it.

    *marked* False leaves no provenance marker; only the shutdown path may reclaim that.
    *home* / *owner_pid* override the marker, *raw_marker* plants bytes as is, and
    *kiro_cli_agents* adds the empty ``.kiro/agents`` kiro-cli creates.
    """
    work_dir = root / name
    settings = work_dir / ".kiro" / "settings"
    settings.mkdir(parents=True)
    (settings / "cli.json").write_text(json.dumps({"chat.modelDefaults": {}}), encoding="utf-8")
    (settings / CLI_SETTINGS_LOCK_NAME).write_bytes(b"")
    if kiro_cli_agents:
        (work_dir / ".kiro" / "agents").mkdir()
    if marked:
        text = _marker_text(home, owner_pid) if raw_marker is None else raw_marker
        (work_dir / session_work_dir.RUN_DIR_MARKER).write_text(text, encoding="ascii")
    if age_secs:
        old = time.time() - age_secs
        for path in (
            work_dir,
            work_dir / ".kiro",
            *(work_dir / ".kiro").iterdir(),
            *settings.iterdir(),
            *work_dir.iterdir(),
        ):
            if path.exists():
                os.utime(path, (old, old))
    return work_dir


def _tree(work_dir: Path) -> list[str]:
    return sorted(str(p.relative_to(work_dir)) for p in work_dir.rglob("*"))


def _spec_inside_agents(work_dir: Path) -> None:
    agents = work_dir / ".kiro" / "agents"
    agents.mkdir()
    (agents / "planted.json").write_text("{}", encoding="utf-8")


def _folder_inside_agents(work_dir: Path) -> None:
    (work_dir / ".kiro" / "agents" / "nested").mkdir(parents=True)


def _file_named_agents(work_dir: Path) -> None:
    (work_dir / ".kiro" / "agents").write_text("not a folder", encoding="utf-8")


AGENTS_NOT_RESIDUE = pytest.mark.parametrize(
    "plant",
    [_spec_inside_agents, _folder_inside_agents, _file_named_agents],
    ids=["a spec inside", "a folder inside", "a file named agents"],
)

# Which walks a test may force. Forcing ``supports_pinned_walk`` to True on a
# platform that has no pinned walk drives the pinned open into ``pin_parent``,
# which reads ``os.O_DIRECTORY`` -- absent on Windows -- and raises an uncaught
# AttributeError. So the pinned case is offered only where production could
# really take it; the by-name case runs everywhere.
_PINNED_WALK_PARAMS = (
    [True, False] if session_work_dir.pinned_fs.supports_pinned_walk() else [False]
)


class TestDisposableSessionKey:
    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("cron:aaaa1111:bbbb2222", True),
            ("cron:aaaa1111:myagent", False),
            ("cron:aaaa1111", False),
            ("subagent:0123456789abcdef", True),
            ("subagent:0123abcd", True),
            ("subagent:0123abc", False),
            ("subagent:notes", False),
            (f"memory-consolidation:work:{'0123456789abcdef' * 2}", True),
            (f"memory-consolidation:member-scout-{'a' * 32}:{'0123456789abcdef' * 2}", True),
            (f"memory-consolidation:work:{'0123456789abcdef' * 2}0", False),
            ("memory-consolidation:work", False),
            (f"memory-consolidation::{'0123456789abcdef' * 2}", False),
            # judge:<uuid4 hex> (colon; directory name = judge_<hex>)
            (f"judge:{'a' * 32}", True),
            (f"judge:{'a' * 31}", False),  # too short
            (f"judge:{'a' * 33}", False),  # too long
            ("judge:" + "g" * 32, False),  # non-hex character
            ("judge-" + "a" * 32, False),  # hyphen form is not the minted shape
            # taskrunner:refine:<epoch ms>
            ("taskrunner:refine:1234567890123", True),
            ("taskrunner:refine:123456789012", False),  # 12 digits (too short)
            ("taskrunner:refine:12345678901234", False),  # 14 digits (too long)
            ("taskrunner:refine:notdigits12345", False),
            ("taskrunner:basic:1234567890123", False),  # wrong tag component
            ("taskrunner:1234567890123", False),  # missing 'refine' component
            # hook:default:<epoch s>-<token_hex(6)>
            ("hook:default:1234567890-abcdef012345", True),
            ("hook:default:1234567890-abcdef01234", False),  # 11 hex (too short)
            ("hook:default:1234567890-abcdef0123456", False),  # 13 hex (too long)
            ("hook:default:1234567890-ABCDEF012345", False),  # uppercase (not [0-9a-f])
            ("hook:default:1234567890abcdef012345", False),  # no hyphen
            ("hook:other:1234567890-abcdef012345", False),  # wrong sub-key
            # wf-author:<wf_run_id>:a<attempt>
            ("wf-author:wf_000001:a1", True),
            ("wf-author:wf_000001:a0", True),
            ("wf-author:wf_000001:a9", True),
            ("wf-author:wf_1000000:a1", True),  # run id beyond 999999 (7 digits)
            ("wf-author:wf_00001:a1", False),  # 5-digit run id (below minimum)
            ("wf-author:wf_000001:aa", False),  # non-digit attempt suffix
            ("wf-author:wf_000001:1", False),  # missing 'a' prefix in attempt
            # eval_<name>_<ns> keys are NOT in the table: eval/runner.py sets
            # provider._client._work_dir = ws (shared workspace), so there is no
            # per-key derived directory for the sweep to reclaim.
            ("eval_basic_1234567890123456", False),
            ("eval_judge", False),
            # long-lived keys that must never be reclaimed
            ("slot:abcdef1234567890abcdef12", False),
            ("dashboard:hook_test", False),
            ("hook:mywebhook-session", False),
            # dashboard chat slot key: chat-<counter>-<epoch s> (lives for months)
            ("chat-1555-1791951467", False),
            ("chat-69-1785905004", False),
            # member DM slot key: member-<slug> (long-lived pinned thread)
            ("member-bug-resolve", False),
            # member slot key with private memory store: member-<slug>.memory-<store>
            (f"member-bug-resolve.memory-member-bug-resolve-{'a' * 32}", False),
            # member session alias: dashboard:<slot key> (the canonical session-map form)
            ("dashboard:member-bug-resolve", False),
        ],
    )
    def test_only_generated_one_run_key_shapes_are_disposable(
        self, key: str, expected: bool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: True)
        assert session_work_dir.is_disposable_session_key(key) is expected
        name = key.replace(":", "_")
        assert (session_work_dir.DERIVED_NAME_RE.fullmatch(name) is not None) is expected
        assert session_work_dir._is_disposable_dir_name(name) is expected

    @pytest.mark.parametrize(
        "store",
        [
            "a",
            "work",
            f"member-scout-{'a' * 32}",
            "a" * 80,
            "a" * 81,
            "-work",
            "work-",
            "Work",
            "work_1",
            "wo.rk",
            "",
        ],
    )
    def test_a_memory_consolidation_store_follows_the_store_name_grammar(
        self, store: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``background_turn`` mints ``memory-consolidation:<store>:<uuid4 hex>``."""
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: True)
        import uuid

        from kiro_crew.memory_stores import memory_store_name_defect

        key = f"memory-consolidation:{store}:{uuid.uuid4().hex}"
        valid = memory_store_name_defect(store) is None
        assert session_work_dir.is_disposable_session_key(key) is valid

    def test_a_walk_without_the_pin_keeps_memory_consolidation_long_lived(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The by-name form unlinks by path, so it is never handed these folders."""
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: False)
        key = f"memory-consolidation:work:{'0123456789abcdef' * 2}"
        assert session_work_dir.is_disposable_session_key(key) is False
        assert session_work_dir._is_disposable_dir_name(key.replace(":", "_")) is False
        assert session_work_dir.is_disposable_session_key("subagent:0123456789abcdef") is True
        assert session_work_dir._is_disposable_dir_name("subagent_0123456789abcdef") is True
        assert session_work_dir.is_disposable_session_key("cron:aaaa1111:bbbb2222") is True
        assert session_work_dir._is_disposable_dir_name("cron_aaaa1111_bbbb2222") is True

    def test_the_store_component_is_the_memory_store_grammar(self) -> None:
        """The sampled names above cannot catch a widening, so the copy is pinned to the source."""
        from kiro_crew.memory_stores import _STORE_NAME_RE

        assert _STORE_NAME_RE.pattern == rf"^{session_work_dir._MEMORY_STORE_NAME}\Z"

    def test_judge_key_is_the_uuid4_hex_minted_by_impl_llm(self) -> None:
        """``impl_llm.py`` mints ``judge:{uuid.uuid4().hex}``; that is 32 lowercase hex chars."""
        import uuid

        key = f"judge:{uuid.uuid4().hex}"
        assert session_work_dir.is_disposable_session_key(key) is True
        name = key.replace(":", "_")
        assert session_work_dir.DERIVED_NAME_RE.fullmatch(name) is not None
        assert session_work_dir._is_disposable_dir_name(name) is True

    def test_taskrunner_refine_key_matches_current_epoch_milliseconds(self) -> None:
        """``taskrunner.py`` mints ``taskrunner:refine:{int(time.time() * 1000)}``."""
        import time

        key = f"taskrunner:refine:{int(time.time() * 1000)}"
        assert session_work_dir.is_disposable_session_key(key) is True
        name = key.replace(":", "_")
        assert session_work_dir.DERIVED_NAME_RE.fullmatch(name) is not None
        assert session_work_dir._is_disposable_dir_name(name) is True

    def test_hook_default_key_matches_current_epoch_and_token(self) -> None:
        """``hooks.py`` mints ``hook:default:{int(time.time())}-{secrets.token_hex(6)}``."""
        import secrets
        import time

        key = f"hook:default:{int(time.time())}-{secrets.token_hex(6)}"
        assert session_work_dir.is_disposable_session_key(key) is True
        name = key.replace(":", "_")
        assert session_work_dir.DERIVED_NAME_RE.fullmatch(name) is not None
        assert session_work_dir._is_disposable_dir_name(name) is True

    def test_wf_author_key_matches_typical_allocator_run_ids(self) -> None:
        """``service.py`` mints ``wf-author:{wf_run_id}:a{attempt}`` for attempts 1-3."""
        for run_id, attempt in [("wf_000001", 1), ("wf_999999", 3), ("wf_1000000", 2)]:
            key = f"wf-author:{run_id}:a{attempt}"
            assert session_work_dir.is_disposable_session_key(key) is True, key
            name = key.replace(":", "_")
            assert session_work_dir.DERIVED_NAME_RE.fullmatch(name) is not None, name
            assert session_work_dir._is_disposable_dir_name(name) is True, name

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            (f"issue-radar-ai:octo/hello#12:{'a' * 32}", True),
            (f"issue-radar-pr-ai:octo/hello.js#7:{'a' * 32}", True),
            (f"issue-radar-reco:octo/hello_world:{'a' * 32}", True),
            (f"issue-radar-tagging:octo-org/hello-world:{'a' * 32}", True),
            (f"issue-radar-ai:group/sub/project#3:{'a' * 32}", True),  # GitLab subgroup
            (f"issue-radar-reco:group/sub/project:{'a' * 32}", True),
            (f"issue-radar-ai:octo/hello:{'a' * 32}", False),  # no item number
            (f"issue-radar-ai:octo/hello#-1:{'a' * 32}", False),  # negative number
            (f"issue-radar-reco:octo/hello#12:{'a' * 32}", False),  # reco has no number
            (f"issue-radar-reco:hello:{'a' * 32}", False),  # no owner
            (f"issue-radar-reco:octo/hello:{'a' * 31}", False),  # short call id
            (f"issue-radar-tagging:my org/hello:{'a' * 32}", False),  # space: Azure stays
            ("issue-radar-ai:octo/hello#12", False),  # no call id
            (f"issue-radar-other:octo/hello:{'a' * 32}", False),  # unknown surface
        ],
    )
    def test_issue_radar_one_run_keys_and_their_directory_names(
        self, key: str, expected: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The four ``_run_oneshot_model`` keys carry ``/`` and ``#``; their folder is
        named by ``_session_work_dir``, which writes ``_`` for each ``/``."""
        from kiro_crew.config import loader_locations

        monkeypatch.setattr(loader_locations, "workspace_root", lambda: tmp_path)
        name = loader_locations._session_work_dir(key).name
        assert "/" not in name
        assert session_work_dir.is_disposable_session_key(key) is expected
        # The name filter only picks sweep candidates; the marker, written only for
        # a disposable key, decides. So a refused key's name may still look like one.
        if expected:
            assert session_work_dir.DERIVED_NAME_RE.fullmatch(name) is not None
            assert session_work_dir._is_disposable_dir_name(name) is True

    def test_issue_radar_keys_as_the_routes_mint_them(self, tmp_path: Path, monkeypatch) -> None:
        """Mirrors the f-strings in ``ai.py``, ``recommendations.py`` and ``tagging.py``."""
        import uuid

        from kiro_crew.config import loader_locations

        monkeypatch.setattr(loader_locations, "workspace_root", lambda: tmp_path)
        owner, repo, number = "octo-org", "hello-world", 23880
        for key in (
            f"issue-radar-ai:{owner}/{repo}#{int(number)}:{uuid.uuid4().hex}",
            f"issue-radar-pr-ai:{owner}/{repo}#{int(number)}:{uuid.uuid4().hex}",
            f"issue-radar-reco:{owner}/{repo}:{uuid.uuid4().hex}",
            f"issue-radar-tagging:{owner}/{repo}:{uuid.uuid4().hex}",
        ):
            name = loader_locations._session_work_dir(key).name
            assert session_work_dir.is_disposable_session_key(key) is True, key
            assert session_work_dir._is_disposable_dir_name(name) is True, name

    def test_eval_keys_are_not_disposable(self) -> None:
        """eval/runner.py points every session at a shared workspace via
        shared_ws_factory, not a per-key derived directory, so no eval_ key
        is classified as disposable."""
        import time

        for key in (
            "eval_judge",
            "eval_basic_1234567890123456",
            f"eval_scenario_{time.monotonic_ns()}",
        ):
            assert session_work_dir.is_disposable_session_key(key) is False, key
            assert session_work_dir._is_disposable_dir_name(key) is False, key

    def test_caller_supplied_hook_session_key_is_not_disposable(self) -> None:
        """A webhook caller may supply its own ``hook:`` key to continue a session."""
        # Only hook:default:<ts>-<hex> is one-run; other hook: keys are long-lived.
        assert session_work_dir.is_disposable_session_key("hook:my-webhook-session") is False
        assert session_work_dir._is_disposable_dir_name("hook_my-webhook-session") is False


class TestMarker:
    def test_the_home_id_is_stable_hex_and_differs_per_data_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = session_work_dir.data_home_id()
        assert first == session_work_dir.data_home_id()
        assert session_work_dir._HOME_ID_RE.fullmatch(first)
        monkeypatch.setattr(session_work_dir, "config_dir", lambda: tmp_path / "another-home")
        other = session_work_dir.data_home_id()
        assert other != first and session_work_dir._HOME_ID_RE.fullmatch(other)

    def test_mark_run_dir_creates_and_is_idempotent(self, tmp_path: Path) -> None:
        work_dir = tmp_path / "subagent_11111111"
        assert session_work_dir.mark_run_dir(work_dir) is True
        marker = work_dir / session_work_dir.RUN_DIR_MARKER
        assert marker.is_file()
        assert marker.read_text(encoding="ascii").splitlines() == [
            session_work_dir.data_home_id(),
            str(os.getpid()),
        ]
        assert session_work_dir.mark_run_dir(work_dir) is True
        assert marker.read_text(encoding="ascii") == _marker_text()

    def test_mark_run_dir_replaces_this_homes_predecessor(self, tmp_path: Path) -> None:
        """One gateway per data home: a same-home marker with another pid is not running."""
        work_dir = _residue_dir(tmp_path, "subagent_11111111", owner_pid=PREDECESSOR_PID)
        assert session_work_dir.mark_run_dir(work_dir) is True
        assert (work_dir / session_work_dir.RUN_DIR_MARKER).read_text(
            encoding="ascii"
        ) == _marker_text()

    def test_mark_run_dir_never_touches_another_homes_marker(self, tmp_path: Path) -> None:
        """Whatever that pid is doing, it is not this process's to judge."""
        work_dir = _residue_dir(tmp_path, "subagent_11111111", home=OTHER_HOME)
        original = (work_dir / session_work_dir.RUN_DIR_MARKER).read_text(encoding="ascii")
        assert session_work_dir.mark_run_dir(work_dir) is False
        assert (work_dir / session_work_dir.RUN_DIR_MARKER).read_text(encoding="ascii") == original

    @pytest.mark.parametrize(
        "raw",
        [
            "garbled",
            "",
            "12345",
            "not-a-home-id\n12345",
            "F" * 24 + "\n12345",
            "f" * 23 + "\n12345",
            "f" * 24 + "\n0",
            "f" * 24 + f"\n{2**31}",
            "f" * 24 + "\n12345\nextra",
            "f" * 24 + "\n" + json.dumps({"pid": 12345, "start": None}),
        ],
    )
    def test_mark_run_dir_refuses_an_unreadable_marker(self, tmp_path: Path, raw: str) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_11111111", raw_marker=raw)
        assert session_work_dir.mark_run_dir(work_dir) is False
        assert (work_dir / session_work_dir.RUN_DIR_MARKER).read_text(encoding="ascii") == raw

    def test_an_oversized_marker_is_unreadable(self, tmp_path: Path) -> None:
        raw = _marker_text() + " " * 4096
        work_dir = _residue_dir(tmp_path, "subagent_11111111", raw_marker=raw)
        assert session_work_dir._read_run_dir_marker(work_dir) is None
        assert session_work_dir.mark_run_dir(work_dir) is False

    @requires_symlinks
    def test_mark_run_dir_refuses_a_linked_directory(self, tmp_path: Path) -> None:
        real = tmp_path / "elsewhere"
        real.mkdir()
        link = tmp_path / "subagent_22222222"
        link.symlink_to(real, target_is_directory=True)
        assert session_work_dir.mark_run_dir(link) is False
        assert not (real / session_work_dir.RUN_DIR_MARKER).exists()


class TestReclaimRule:
    def test_a_residue_only_directory_is_removed(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        assert session_work_dir.reclaim_session_work_dir(work_dir) is True
        assert not work_dir.exists()

    def test_an_emptied_prefix_of_the_chain_is_still_removed(self, tmp_path: Path) -> None:
        """A run whose overlay was never written, or already cleared, is residue too."""
        bare = tmp_path / "subagent_00000001"
        bare.mkdir()
        (tmp_path / "subagent_00000002" / ".kiro").mkdir(parents=True)
        assert session_work_dir.reclaim_session_work_dir(bare) is True
        assert session_work_dir.reclaim_session_work_dir(tmp_path / "subagent_00000002") is True
        assert not bare.exists() and not (tmp_path / "subagent_00000002").exists()

    @pytest.mark.parametrize(
        "plant",
        [
            lambda d: (d / "report.md").write_text("the run's output", encoding="utf-8"),
            lambda d: (d / "src").mkdir(),
            lambda d: (d / ".kiro" / "steering").mkdir(),
            lambda d: (d / ".kiro" / "settings" / "mcp.json").write_text("{}", encoding="utf-8"),
            lambda d: (d / ".git").mkdir(),
        ],
    )
    def test_anything_that_is_not_residue_keeps_the_whole_directory(
        self, tmp_path: Path, plant
    ) -> None:
        """THE safety property: a file the run wrote is never reachable by this code."""
        work_dir = _residue_dir(tmp_path, "subagent_cafef00d")
        plant(work_dir)
        before = _tree(work_dir)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert _tree(work_dir) == before, "a refusal must leave the tree exactly as it was"

    def test_a_missing_directory_is_a_quiet_no(self, tmp_path: Path) -> None:
        assert session_work_dir.reclaim_session_work_dir(tmp_path / "gone") is False

    def test_a_young_directory_is_kept_when_an_age_is_required(self, tmp_path: Path) -> None:
        """The sweep's brake: a spawn between mkdir and registration is not dead."""
        fresh = _residue_dir(tmp_path, "cron_aaaa_bbbb")
        assert session_work_dir.reclaim_session_work_dir(fresh, min_age_secs=3600) is False
        assert fresh.exists()
        old = _residue_dir(tmp_path, "cron_cccc_dddd", age_secs=7200)
        assert session_work_dir.reclaim_session_work_dir(old, min_age_secs=3600) is True

    def test_a_fresh_overlay_write_renews_an_old_directory(self, tmp_path: Path) -> None:
        """Age is the NEWEST mtime in the tree: a live run rewriting cli.json is young."""
        work_dir = _residue_dir(tmp_path, "subagent_01234567", age_secs=7200)
        (work_dir / ".kiro" / "settings" / "cli.json").write_text("{}", encoding="utf-8")
        assert session_work_dir.reclaim_session_work_dir(work_dir, min_age_secs=3600) is False

    @requires_symlinks
    def test_a_linked_work_directory_is_refused(self, tmp_path: Path) -> None:
        real = _residue_dir(tmp_path, "elsewhere")
        link = tmp_path / "subagent_11111111"
        link.symlink_to(real, target_is_directory=True)
        assert session_work_dir.reclaim_session_work_dir(link) is False
        assert real.exists() and (real / ".kiro" / "settings" / "cli.json").exists()

    @requires_symlinks
    def test_a_link_inside_the_chain_is_refused(self, tmp_path: Path) -> None:
        """A run could plant ``.kiro/settings -> <somewhere>``; nothing there is unlinked."""
        victim = tmp_path / "victim"
        victim.mkdir()
        (victim / "cli.json").write_text("precious", encoding="utf-8")
        work_dir = tmp_path / "subagent_22222222"
        (work_dir / ".kiro").mkdir(parents=True)
        (work_dir / ".kiro" / "settings").symlink_to(victim, target_is_directory=True)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert (victim / "cli.json").read_text(encoding="utf-8") == "precious"

    @requires_symlinks
    def test_a_linked_marker_is_not_a_marker(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_00000009", age_secs=7200, marked=False)
        real = tmp_path / "real-marker"
        real.write_text(_marker_text(pid=PREDECESSOR_PID), encoding="ascii")
        (work_dir / session_work_dir.RUN_DIR_MARKER).symlink_to(real)
        assert session_work_dir.reclaim_session_work_dir(work_dir, require_marker=True) is False
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert work_dir.exists() and real.exists()

    def test_the_marker_is_the_only_provenance_the_sweep_accepts(self, tmp_path: Path) -> None:
        """A run-prefixed name under the workspace root is not provenance.

        Anyone can make a residue-shaped ``subagent_deadbeef``; without the marker the
        sweep leaves it. The shutdown path relies on the factory flag instead.
        """
        theirs = _residue_dir(tmp_path, "subagent_deadbeef", age_secs=10**6, marked=False)
        assert session_work_dir.reclaim_session_work_dir(theirs, require_marker=True) is False
        assert (theirs / ".kiro" / "settings" / "cli.json").exists()
        assert session_work_dir.reclaim_session_work_dir(theirs) is True

    def test_shutdown_reclaim_requires_this_home_and_this_process(self, tmp_path: Path) -> None:
        """The default rule is equality on (home, pid); nothing else is probed."""
        own = _residue_dir(tmp_path, "subagent_00000001")
        predecessor = _residue_dir(tmp_path, "subagent_00000002", owner_pid=PREDECESSOR_PID)
        foreign = _residue_dir(tmp_path, "subagent_00000003", home=OTHER_HOME)
        garbled = _residue_dir(tmp_path, "subagent_00000004", raw_marker="not-a-marker")
        with unittest.mock.patch.object(
            session_work_dir.platform_compat, "pid_liveness", side_effect=AssertionError
        ):
            assert session_work_dir.reclaim_session_work_dir(own) is True
            for kept in (predecessor, foreign, garbled):
                before = _tree(kept)
                assert session_work_dir.reclaim_session_work_dir(kept) is False
                assert _tree(kept) == before
        assert not own.exists()

    def test_the_predecessor_rule_is_this_homes_ledger_and_nothing_else(
        self, tmp_path: Path
    ) -> None:
        """The sweep's rule: same home, another pid, no ledger entry left.

        The pid's liveness is never asked: a same-home pid the ledger retains
        is kept even though nothing is alive here, and one the ledger dropped
        is reclaimed even though the pid (this test's parent) is alive.
        """
        live_pid = os.getppid()
        assert live_pid != os.getpid()
        rule = session_work_dir.predecessor_marker_rule(frozenset({PREDECESSOR_PID}))
        dropped = _residue_dir(tmp_path, "subagent_00000001", owner_pid=live_pid, age_secs=7200)
        retained = _residue_dir(tmp_path, "subagent_00000002", owner_pid=PREDECESSOR_PID)
        own = _residue_dir(tmp_path, "subagent_00000003")
        foreign = _residue_dir(tmp_path, "subagent_00000004", home=OTHER_HOME, owner_pid=1)
        with unittest.mock.patch.object(
            session_work_dir.platform_compat, "pid_liveness", side_effect=AssertionError
        ):
            assert (
                session_work_dir.reclaim_session_work_dir(
                    dropped, require_marker=True, marker_permits=rule
                )
                is True
            )
            for kept in (retained, own, foreign):
                assert (
                    session_work_dir.reclaim_session_work_dir(
                        kept, require_marker=True, marker_permits=rule
                    )
                    is False
                )
        assert not dropped.exists()
        assert all(k.exists() for k in (retained, own, foreign))

    def test_a_marked_directory_is_reclaimed_marker_included(self, tmp_path: Path) -> None:
        marked = _residue_dir(tmp_path, "subagent_0badf00d", age_secs=7200)
        assert session_work_dir.reclaim_session_work_dir(marked, require_marker=True) is True
        assert not marked.exists()

    def test_a_marked_directory_that_gained_a_file_is_kept(self, tmp_path: Path) -> None:
        marked = _residue_dir(tmp_path, "subagent_0badf00d", age_secs=7200)
        (marked / "notes.txt").write_text("mine", encoding="utf-8")
        assert session_work_dir.reclaim_session_work_dir(marked, require_marker=True) is False
        assert (marked / "notes.txt").exists() and (
            marked / session_work_dir.RUN_DIR_MARKER
        ).exists()

    def test_counting_what_the_sweep_cannot_reclaim_for_the_doctor(self, tmp_path: Path) -> None:
        """Two figures, judged by the sweep's own rule over the ledger it is given.

        Unmarked directories are one figure. The other is every marked directory
        this home cannot act on: another home's, an unreadable marker, a same-home
        gateway the ledger still retains. A same-home predecessor the ledger has
        dropped is the sweep's to reclaim and is not counted.
        """
        _residue_dir(tmp_path, "subagent_0000000000000001", marked=False)
        _residue_dir(tmp_path, "cron_aaaaaaaa_bbbbbbbb", marked=False)
        _residue_dir(tmp_path, "subagent_notes", marked=False)
        (tmp_path / "subagent_0000000000000003").write_text("a file, not a dir", encoding="utf-8")
        _residue_dir(tmp_path, "subagent_00000011", home=OTHER_HOME)
        _residue_dir(tmp_path, "subagent_00000012", raw_marker="garbled")
        _residue_dir(tmp_path, "subagent_00000013", owner_pid=PREDECESSOR_PID)
        _residue_dir(tmp_path, "subagent_00000014", owner_pid=PREDECESSOR_PID + 1)
        census = session_work_dir.count_run_dirs(
            tmp_path, retained_gateway_pids=frozenset({PREDECESSOR_PID})
        )
        assert census == session_work_dir.RunDirCensus(unmarked=2, refused=3, floor=False)
        capped = session_work_dir.count_run_dirs(
            tmp_path, retained_gateway_pids=frozenset(), max_entries=1
        )
        assert capped.floor is True and capped.unmarked + capped.refused <= 1
        assert session_work_dir.count_run_dirs(tmp_path / "gone", retained_gateway_pids=()) == (
            session_work_dir.RunDirCensus()
        )
        assert all(p.exists() for p in tmp_path.iterdir()), "the census removed something"

    @pytest.mark.parametrize("pinned", [True, False])
    def test_the_doctor_census_counts_every_run_shape_on_either_walk(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
    ) -> None:
        """The by-name walk never marks a memory consolidation folder; counting it deletes nothing."""
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: pinned)
        memory = _residue_dir(
            tmp_path,
            f"memory-consolidation_work_{'0123456789abcdef' * 2}",
            marked=False,
            kiro_cli_agents=True,
        )
        subagent = _residue_dir(
            tmp_path, "subagent_0123456789abcdef", marked=False, kiro_cli_agents=True
        )

        census = session_work_dir.count_run_dirs(tmp_path, retained_gateway_pids=frozenset())

        assert census == session_work_dir.RunDirCensus(unmarked=2)
        assert memory.exists()
        assert subagent.exists()

    @AGENTS_NOT_RESIDUE
    def test_a_permitted_marked_folder_with_non_residue_is_counted_kept(
        self, tmp_path: Path, plant
    ) -> None:
        """A marked folder the rule permits but the sweep keeps for its contents is *kept*.

        On both walks a folder that gained anything beyond Crew's residue is kept
        by the sweep; the census reports it in a third figure instead of over a
        clean line. Counting reads the tree but removes nothing.
        """
        work_dir = _residue_dir(tmp_path, "subagent_0000000000000009", owner_pid=PREDECESSOR_PID)
        plant(work_dir)
        before = _tree(work_dir)
        census = session_work_dir.count_run_dirs(tmp_path, retained_gateway_pids=frozenset())
        assert census == session_work_dir.RunDirCensus(kept=1)
        assert _tree(work_dir) == before

    @pytest.mark.parametrize("pinned", _PINNED_WALK_PARAMS)
    def test_kiro_clis_empty_agents_is_kept_only_on_the_by_name_walk(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
    ) -> None:
        """A marked folder holding only kiro-cli's empty ``.kiro/agents``.

        The pinned walk reclaims it, so the census counts it nowhere; the by-name
        walk keeps it (removing the folder by name could follow a swapped-in
        junction), so the census reports it as *kept*.
        """
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: pinned)
        work_dir = _residue_dir(
            tmp_path,
            "subagent_0123456789abcdef",
            owner_pid=PREDECESSOR_PID,
            kiro_cli_agents=True,
        )
        census = session_work_dir.count_run_dirs(tmp_path, retained_gateway_pids=frozenset())
        expected = (
            session_work_dir.RunDirCensus() if pinned else session_work_dir.RunDirCensus(kept=1)
        )
        assert census == expected
        assert work_dir.exists()

    def test_a_permitted_residue_only_folder_is_counted_nowhere(self, tmp_path: Path) -> None:
        """A marked, residue-only folder the sweep would reclaim is in no figure."""
        _residue_dir(tmp_path, "subagent_0000000000000009", owner_pid=PREDECESSOR_PID)
        census = session_work_dir.count_run_dirs(tmp_path, retained_gateway_pids=frozenset())
        assert census == session_work_dir.RunDirCensus()

    @pytest.mark.parametrize("pinned", _PINNED_WALK_PARAMS)
    @pytest.mark.parametrize(
        "plant",
        [None, _spec_inside_agents, _folder_inside_agents, _file_named_agents],
        ids=["residue only", "a spec inside", "a folder inside", "a file named agents"],
    )
    def test_the_probe_and_the_sweep_agree_on_every_tree(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        pinned: bool,
        plant: Callable[[Path], None] | None,
    ) -> None:
        """The read-only probe and the sweep's reclaim never disagree on one tree.

        The census copies the sweep's residue rule, so ``_run_dir_holds_only_residue``
        must say *keep* exactly when ``reclaim_session_work_dir`` leaves the directory,
        on each walk the platform offers.
        """
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: pinned)
        probed = _residue_dir(tmp_path, "subagent_0000000000000009", owner_pid=PREDECESSOR_PID)
        reclaimed = _residue_dir(tmp_path, "subagent_000000000000000a", owner_pid=PREDECESSOR_PID)
        if plant is not None:
            plant(probed)
            plant(reclaimed)
        probe_keeps = not session_work_dir._run_dir_holds_only_residue(probed)
        # A permissive marker rule and no age gate isolate the residue decision,
        # which is the only thing the probe judges.
        swept = session_work_dir.reclaim_session_work_dir(
            reclaimed, marker_permits=lambda _record: True
        )
        sweep_keeps = not swept
        assert probe_keeps == sweep_keeps

    def test_kiro_clis_empty_agents_folder_is_residue(self, tmp_path: Path) -> None:
        """kiro-cli creates ``.kiro/agents`` in the folder it starts in; it must not pin the run."""
        work_dir = _residue_dir(tmp_path, "subagent_0123456789abcdef", kiro_cli_agents=True)
        before = _tree(work_dir)
        if session_work_dir.pinned_fs.supports_pinned_walk():
            assert session_work_dir.reclaim_session_work_dir(work_dir) is True
            assert not work_dir.exists()
        else:
            assert session_work_dir.reclaim_session_work_dir(work_dir) is False
            assert _tree(work_dir) == before
        alone = tmp_path / "subagent_00000003"
        (alone / ".kiro" / "agents").mkdir(parents=True)
        before = _tree(alone)
        if session_work_dir.pinned_fs.supports_pinned_walk():
            assert session_work_dir.reclaim_session_work_dir(alone) is True
            assert not alone.exists()
        else:
            assert session_work_dir.reclaim_session_work_dir(alone) is False
            assert _tree(alone) == before

    @AGENTS_NOT_RESIDUE
    def test_an_agents_folder_that_is_not_empty_keeps_the_whole_directory(
        self, tmp_path: Path, plant
    ) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_0000000000000009")
        plant(work_dir)
        before = _tree(work_dir)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert _tree(work_dir) == before

    @requires_symlinks
    def test_a_linked_agents_folder_is_refused(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        work_dir = _residue_dir(tmp_path, "subagent_000000000000000a")
        (work_dir / ".kiro" / "agents").symlink_to(elsewhere, target_is_directory=True)
        before = _tree(work_dir)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert _tree(work_dir) == before and elsewhere.is_dir()

    def test_a_fresh_agents_folder_renews_an_old_directory(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_000000000000000b", age_secs=7200)
        (work_dir / ".kiro" / "agents").mkdir()
        old = time.time() - 7200
        os.utime(work_dir / ".kiro", (old, old))
        assert session_work_dir.reclaim_session_work_dir(work_dir, min_age_secs=3600) is False
        assert work_dir.exists()

    def test_an_agents_folder_that_gains_an_entry_stops_the_reclaim_before_any_unlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The check and the ``rmdir`` are two syscalls; a file landing between them costs nothing."""
        work_dir = _residue_dir(tmp_path, "subagent_000000000000000c", kiro_cli_agents=True)
        check = session_work_dir._empty_directory_mtime_at

        def check_then_a_file_arrives(parent_fd: int, name: str) -> float | None:
            mtime = check(parent_fd, name)
            (work_dir / ".kiro" / "agents" / "late.json").write_text("{}", encoding="utf-8")
            return mtime

        monkeypatch.setattr(
            session_work_dir, "_empty_directory_mtime_at", check_then_a_file_arrives
        )
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert (work_dir / ".kiro" / "settings" / "cli.json").exists()
        if session_work_dir.pinned_fs.supports_pinned_walk():
            assert (work_dir / ".kiro" / "agents" / "late.json").exists()


class TestByNameForm:
    """The platform form without descriptor-relative opens (Windows), driven here.

    Same rule, same refusals as the pinned walk; these tests drive it directly
    on a POSIX host so the contract is pinned on every platform the suite runs.
    """

    @pytest.fixture(autouse=True)
    def _unpinned(self, monkeypatch):
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: False)

    def test_marked_residue_is_removed_marker_included(self, tmp_path: Path) -> None:
        own = _residue_dir(tmp_path, "subagent_0000000a", age_secs=7200)
        assert session_work_dir.reclaim_session_work_dir(own, require_marker=True) is True
        assert not own.exists()
        predecessor = _residue_dir(
            tmp_path, "subagent_0000000b", age_secs=7200, owner_pid=PREDECESSOR_PID
        )
        rule = session_work_dir.predecessor_marker_rule(frozenset())
        assert session_work_dir.reclaim_session_work_dir(predecessor) is False
        assert (
            session_work_dir.reclaim_session_work_dir(
                predecessor, require_marker=True, marker_permits=rule
            )
            is True
        )
        assert not predecessor.exists()

    def test_another_homes_marker_and_a_retained_pid_are_kept(self, tmp_path: Path) -> None:
        foreign = _residue_dir(tmp_path, "subagent_00000017", age_secs=7200, home=OTHER_HOME)
        retained = _residue_dir(
            tmp_path, "subagent_00000018", age_secs=7200, owner_pid=PREDECESSOR_PID
        )
        rule = session_work_dir.predecessor_marker_rule({PREDECESSOR_PID})
        for kept in (foreign, retained):
            before = _tree(kept)
            assert session_work_dir.reclaim_session_work_dir(kept, marker_permits=rule) is False
            assert _tree(kept) == before

    def test_unmarked_residue_is_kept_when_the_marker_is_required(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_0000000b", age_secs=7200, marked=False)
        assert session_work_dir.reclaim_session_work_dir(work_dir, require_marker=True) is False
        assert (work_dir / ".kiro" / "settings" / "cli.json").exists()
        assert session_work_dir.reclaim_session_work_dir(work_dir) is True

    @pytest.mark.parametrize(
        "plant",
        [
            lambda d: (d / "report.md").write_text("output", encoding="utf-8"),
            lambda d: (d / ".kiro" / "steering").mkdir(),
            lambda d: (d / ".kiro" / "settings" / "mcp.json").write_text("{}", encoding="utf-8"),
        ],
    )
    def test_anything_that_is_not_residue_keeps_the_directory(self, tmp_path: Path, plant):
        work_dir = _residue_dir(tmp_path, "subagent_0000000c", age_secs=7200)
        plant(work_dir)
        before = _tree(work_dir)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert _tree(work_dir) == before

    def test_emptied_prefixes_missing_and_young_directories(self, tmp_path: Path) -> None:
        bare = tmp_path / "subagent_0000000d"
        bare.mkdir()
        assert session_work_dir.reclaim_session_work_dir(bare) is True
        (tmp_path / "subagent_0000000e" / ".kiro").mkdir(parents=True)
        assert session_work_dir.reclaim_session_work_dir(tmp_path / "subagent_0000000e") is True
        assert session_work_dir.reclaim_session_work_dir(tmp_path / "gone") is False
        (tmp_path / "a-file").write_text("x", encoding="utf-8")
        assert session_work_dir.reclaim_session_work_dir(tmp_path / "a-file") is False
        young = _residue_dir(tmp_path, "subagent_0000000f")
        assert session_work_dir.reclaim_session_work_dir(young, min_age_secs=3600) is False

    @requires_symlinks
    def test_links_are_refused_at_every_level(self, tmp_path: Path) -> None:
        real = _residue_dir(tmp_path, "elsewhere", age_secs=7200)
        link = tmp_path / "subagent_00000010"
        link.symlink_to(real, target_is_directory=True)
        assert session_work_dir.reclaim_session_work_dir(link) is False
        victim = tmp_path / "victim"
        victim.mkdir()
        (victim / "cli.json").write_text("precious", encoding="utf-8")
        work_dir = tmp_path / "subagent_00000011"
        (work_dir / ".kiro").mkdir(parents=True)
        (work_dir / ".kiro" / "settings").symlink_to(victim, target_is_directory=True)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert (victim / "cli.json").read_text(encoding="utf-8") == "precious"
        linked_marker = _residue_dir(tmp_path, "subagent_00000012", age_secs=7200, marked=False)
        (tmp_path / "real-marker").write_text(_marker_text(), encoding="ascii")
        (linked_marker / session_work_dir.RUN_DIR_MARKER).symlink_to(tmp_path / "real-marker")
        assert (
            session_work_dir.reclaim_session_work_dir(linked_marker, require_marker=True) is False
        )
        assert session_work_dir._read_run_dir_marker(linked_marker) is None

    def test_mark_run_dir_by_name_creates_replaces_a_predecessor_and_keeps_other_homes(
        self, tmp_path: Path
    ) -> None:
        work_dir = tmp_path / "subagent_00000013"
        assert session_work_dir.mark_run_dir(work_dir) is True
        marker = work_dir / session_work_dir.RUN_DIR_MARKER
        assert marker.read_text(encoding="ascii") == _marker_text()
        assert session_work_dir.mark_run_dir(work_dir) is True
        assert session_work_dir.reclaim_session_work_dir(work_dir) is True
        predecessor = _residue_dir(tmp_path, "subagent_00000014", owner_pid=PREDECESSOR_PID)
        assert session_work_dir.mark_run_dir(predecessor) is True
        assert (predecessor / session_work_dir.RUN_DIR_MARKER).read_text(
            encoding="ascii"
        ) == _marker_text()
        foreign = _residue_dir(tmp_path, "subagent_00000015", home=OTHER_HOME)
        assert session_work_dir.mark_run_dir(foreign) is False
        assert (foreign / session_work_dir.RUN_DIR_MARKER).read_text(
            encoding="ascii"
        ) == _marker_text(home=OTHER_HOME)
        garbled = _residue_dir(tmp_path, "subagent_00000016", raw_marker="garbled")
        assert session_work_dir.mark_run_dir(garbled) is False

    def test_sweep_by_name_keeps_another_homes_directory(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(
            tmp_path, "subagent_0000000000000013", age_secs=7200, home=OTHER_HOME
        )
        assert (
            session_work_dir.sweep_predecessor_work_dirs(
                tmp_path, retained_gateway_pids=frozenset(), live_work_dirs=[]
            )
            == 0
        )
        assert work_dir.exists()

    @requires_symlinks
    def test_mark_run_dir_by_name_refuses_links(self, tmp_path: Path) -> None:
        real = tmp_path / "elsewhere"
        real.mkdir()
        link = tmp_path / "subagent_00000014"
        link.symlink_to(real, target_is_directory=True)
        assert session_work_dir.mark_run_dir(link) is False
        work_dir = tmp_path / "subagent_00000015"
        work_dir.mkdir()
        (tmp_path / "real-marker").write_bytes(b"")
        (work_dir / session_work_dir.RUN_DIR_MARKER).symlink_to(tmp_path / "real-marker")
        assert session_work_dir.mark_run_dir(work_dir) is False

    def test_a_tree_holding_kiro_clis_agents_folder_is_kept(self, tmp_path: Path) -> None:
        """Without a pin on ``.kiro``, removing ``agents`` by name could follow a swapped junction."""
        work_dir = _residue_dir(tmp_path, "subagent_00000020", age_secs=7200, kiro_cli_agents=True)
        before = _tree(work_dir)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert _tree(work_dir) == before
        alone = tmp_path / "subagent_00000021"
        (alone / ".kiro" / "agents").mkdir(parents=True)
        assert session_work_dir.reclaim_session_work_dir(alone) is False
        assert (alone / ".kiro" / "agents").is_dir()

    @AGENTS_NOT_RESIDUE
    def test_an_agents_folder_that_is_not_empty_keeps_the_directory(
        self, tmp_path: Path, plant
    ) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_00000022", age_secs=7200)
        plant(work_dir)
        before = _tree(work_dir)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert _tree(work_dir) == before

    @requires_symlinks
    def test_a_linked_agents_folder_is_refused(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        work_dir = _residue_dir(tmp_path, "subagent_00000023", age_secs=7200)
        (work_dir / ".kiro" / "agents").symlink_to(elsewhere, target_is_directory=True)
        before = _tree(work_dir)
        assert session_work_dir.reclaim_session_work_dir(work_dir) is False
        assert _tree(work_dir) == before and elsewhere.is_dir()


def _sweep(root: Path, *, retained=frozenset(), live=(), **kwargs) -> int:
    return session_work_dir.sweep_predecessor_work_dirs(
        root, retained_gateway_pids=retained, live_work_dirs=list(live), **kwargs
    )


def test_the_sweep_reclaims_a_predecessors_issue_radar_folders(tmp_path: Path) -> None:
    """A marked issue-radar folder left by a dead predecessor goes; an unmarked one stays."""
    hexid = "0123456789abcdef" * 2
    gone = [
        _residue_dir(tmp_path, name, age_secs=7200, owner_pid=PREDECESSOR_PID)
        for name in (
            f"issue-radar-ai_octo_hello#12_{hexid}",
            f"issue-radar-pr-ai_group_sub_project#3_{hexid}",
            f"issue-radar-reco_octo_hello_world_{hexid}",
            f"issue-radar-tagging_octo_hello_{hexid}",
        )
    ]
    unmarked = _residue_dir(
        tmp_path, f"issue-radar-reco_octo_other_{hexid}", age_secs=7200, marked=False
    )

    assert _sweep(tmp_path) == len(gone)

    assert not any(p.exists() for p in gone)
    assert unmarked.exists()


class TestSweepBounds:
    def test_a_root_too_large_to_count_inside_the_budget_sweeps_nothing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        for n in range(3):
            _residue_dir(tmp_path, f"subagent_{n:016x}", age_secs=7200, owner_pid=PREDECESSOR_PID)
        # The deadline, one entry counted inside it, then a spent budget: a sweep
        # that skipped the counting pass's check would judge (and reclaim) an entry
        # before its judging bound fired. The script replaces the module's own
        # ``time`` name, never the shared stdlib clock, which every other reader on
        # the worker (a loop thread, a finalizer) would draw from too.
        ticks = iter([0.0, 0.5])
        clock = SimpleNamespace(monotonic=lambda: next(ticks, 10.0), time=time.time)
        monkeypatch.setattr(session_work_dir, "time", clock)
        assert _sweep(tmp_path, max_seconds=1.0) == 0
        assert all((tmp_path / f"subagent_{n:016x}").exists() for n in range(3))

    def test_a_linked_root_and_an_unlistable_root_sweep_nothing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(session_work_dir.platform_compat, "is_link_or_junction", lambda p: True)
        assert _sweep(tmp_path) == 0
        monkeypatch.setattr(
            session_work_dir.platform_compat, "is_link_or_junction", lambda p: False
        )
        assert _sweep(tmp_path / "gone") == 0
        assert session_work_dir.count_run_dirs(tmp_path / "gone", retained_gateway_pids=()) == (
            session_work_dir.RunDirCensus()
        )


class TestSweep:
    def test_reclaims_a_dead_predecessors_idle_residue_and_nothing_else(
        self, tmp_path: Path
    ) -> None:
        idle = _residue_dir(
            tmp_path, "subagent_0000000000000001", age_secs=7200, owner_pid=PREDECESSOR_PID
        )
        idle_cron = _residue_dir(
            tmp_path, "cron_11112222_33334444", age_secs=7200, owner_pid=PREDECESSOR_PID
        )
        persistent_cron = _residue_dir(
            tmp_path, "cron_11112222", age_secs=7200, owner_pid=PREDECESSOR_PID
        )
        live = _residue_dir(
            tmp_path, "subagent_0000000000000002", age_secs=7200, owner_pid=PREDECESSOR_PID
        )
        young = _residue_dir(tmp_path, "subagent_0000000000000003", owner_pid=PREDECESSOR_PID)
        own = _residue_dir(tmp_path, "subagent_0000000000000005", age_secs=7200)
        foreign = _residue_dir(
            tmp_path, "subagent_0000000000000006", age_secs=7200, home=OTHER_HOME
        )
        retained = _residue_dir(
            tmp_path, "subagent_0000000000000007", age_secs=7200, owner_pid=PREDECESSOR_PID + 1
        )
        garbled = _residue_dir(
            tmp_path, "subagent_0000000000000008", age_secs=7200, raw_marker="garbled"
        )
        dashboard = _residue_dir(tmp_path, "dashboard_slot-1", age_secs=7200)
        data = _residue_dir(
            tmp_path, "subagent_0000000000000004", age_secs=7200, owner_pid=PREDECESSOR_PID
        )
        (data / "out.txt").write_text("kept", encoding="utf-8")
        legacy = _residue_dir(tmp_path, "subagent_000000000000abcd", age_secs=10**6, marked=False)
        theirs = _residue_dir(tmp_path, "subagent_project", age_secs=10**6, marked=False)

        with unittest.mock.patch.object(
            session_work_dir.platform_compat, "pid_liveness", side_effect=AssertionError
        ):
            reclaimed = _sweep(tmp_path, retained={PREDECESSOR_PID + 1}, live=[str(live)])

        assert reclaimed == 2
        assert not idle.exists() and not idle_cron.exists()
        assert persistent_cron.exists(), "a persistent cron directory was swept"
        assert live.exists(), "a directory a registered session names was swept"
        assert young.exists(), "a directory inside the grace window was swept"
        assert own.exists(), "a directory this process marked is not the sweep's business"
        assert foreign.exists(), "another data home's directory was swept"
        assert retained.exists(), "a gateway the ledger still retains was swept"
        assert garbled.exists(), "an unreadable marker authorized a sweep"
        assert dashboard.exists(), "a long-lived session's directory was swept"
        assert (data / "out.txt").exists()
        assert legacy.exists(), "an unmarked directory from an older build was swept"
        assert (
            theirs / ".kiro" / "settings" / "cli.json"
        ).exists(), "a person's own directory under a run prefix was swept"

    def test_the_sweep_is_bounded_and_finishes_on_later_wakes(self, tmp_path: Path) -> None:
        dirs = [
            _residue_dir(tmp_path, f"subagent_{n:016x}", age_secs=7200, owner_pid=PREDECESSOR_PID)
            for n in range(10)
        ]
        first = _sweep(tmp_path, max_entries=4)
        assert first == 4
        assert sum(d.exists() for d in dirs) == 6
        total = first
        for _ in range(3):
            total += _sweep(tmp_path, max_entries=4)
        assert total == 10 and not any(d.exists() for d in dirs)

    def test_a_missing_root_sweeps_nothing(self, tmp_path: Path) -> None:
        assert _sweep(tmp_path / "no") == 0

    def test_reclaims_what_real_runs_leave_including_memory_consolidation(
        self, tmp_path: Path
    ) -> None:
        """Every run directory kiro-cli started in holds its empty agents folder."""
        consolidation = _residue_dir(
            tmp_path,
            f"memory-consolidation_work_{'0123456789abcdef' * 2}",
            age_secs=7200,
            owner_pid=PREDECESSOR_PID,
            kiro_cli_agents=True,
        )
        subagent = _residue_dir(
            tmp_path,
            "subagent_00000000000000aa",
            age_secs=7200,
            owner_pid=PREDECESSOR_PID,
            kiro_cli_agents=True,
        )
        if session_work_dir.pinned_fs.supports_pinned_walk():
            assert _sweep(tmp_path) == 2
            assert not consolidation.exists() and not subagent.exists()
        else:
            assert _sweep(tmp_path) == 0
            assert consolidation.exists() and subagent.exists()


class TestRetainedGatewayPids:
    """The one read the sweep makes of the pid ledger; the file is never changed."""

    @pytest.fixture
    def ledger(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        path = tmp_path / "home" / "kiro_session_pids.txt"
        path.parent.mkdir()
        monkeypatch.setattr(session_pid, "_session_pid_file_path", lambda: path)
        return path

    def test_every_gateway_with_an_entry_is_retained(self, ledger: Path) -> None:
        ledger.write_text(
            "111:222:tok\n111:223\n333:444:tok\n\nnot-a-line\n555\n0:9:tok\nx:1:tok\n",
            encoding="utf-8",
        )
        before = ledger.read_bytes()
        assert session_pid.retained_gateway_pids() == frozenset({111, 333})
        assert ledger.read_bytes() == before

    def test_a_missing_ledger_retains_nothing(self, ledger: Path) -> None:
        assert session_pid.retained_gateway_pids() == frozenset()

    def test_an_unreadable_ledger_raises_rather_than_answering_nothing(
        self, ledger: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ledger.write_text("111:222\n", encoding="utf-8")
        monkeypatch.setattr(
            Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(OSError("io"))
        )
        with pytest.raises(OSError):
            session_pid.retained_gateway_pids()

    def test_a_ledger_with_a_damaged_line_still_answers(self, ledger: Path) -> None:
        """A byte that is not UTF-8 is a malformed entry, as an ASCII-garbled one is."""
        ledger.write_bytes(b"111:222\n4\xff21:333\n")
        assert session_pid.retained_gateway_pids() == frozenset({111})

    def test_damage_outside_the_gateway_pid_keeps_the_gateway(self, ledger: Path) -> None:
        ledger.write_bytes(b"111:2\xff2\n")
        assert session_pid.retained_gateway_pids() == frozenset({111})


class TestGatewayWiring:
    """The gateway sweeps predecessors at boot, after the ledger reap, before writers."""

    def test_the_boot_sweep_follows_the_ledger_reap_and_precedes_every_session_writer(
        self,
    ) -> None:
        from kiro_crew.slack import gateway
        from kiro_crew.slack.gateway_runtime import process_entry, service_boot

        # ``run`` holds the boot sequence; ``run_gateway``'s hourly wake comes after it.
        source = "\n".join(
            Path(module.__file__).read_text(encoding="utf-8")
            for module in (service_boot, process_entry)
        )
        reap = source.index(
            "await asyncio.to_thread(cleanup_orphaned_sessions, narrow_with_leaders=False)"
        )
        ready = source.index('print(f"KIROCREW_READY:{json.dumps(ready_payload)}", flush=True)')
        sweep = source.index("_sweep_predecessor_session_work_dirs,\n", reap)
        writers = source.index("await self._ensure_subagent_coordinator()", ready)
        hourly = source.index("_sweep_predecessor_session_work_dirs,\n", sweep + 1)
        assert reap < ready < sweep < writers, (
            "the boot sweep must run after cleanup_orphaned_sessions reaped the ledger, "
            "past KIROCREW_READY (no-new-work-on-gateway-boot-path), and before the "
            "first session writer starts"
        )
        assert (
            "_run_agent_scratch_sweep" in source[writers:hourly]
        ), "the hourly wake keeps calling the same predecessor-only sweep"
        facade = Path(gateway.__file__)
        assert "sweep_disposable_work_dirs" not in "\n".join(
            path.read_text(encoding="utf-8")
            for path in [facade, *sorted((facade.parent / "gateway_runtime").glob("*.py"))]
        )

    def test_the_wrapper_hands_the_sweep_this_homes_ledger_and_live_dirs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import gateway

        seen: dict = {}

        def fake_sweep(root, **kwargs):
            seen["root"] = root
            seen.update(kwargs)
            return 3

        monkeypatch.setattr(gateway.session_work_dir, "sweep_predecessor_work_dirs", fake_sweep)
        monkeypatch.setattr(gateway, "workspace_root", lambda: tmp_path)
        monkeypatch.setattr(session_pid, "retained_gateway_pids", lambda: frozenset({7}))
        assert gateway._sweep_predecessor_session_work_dirs(["/a/b"]) == 3
        assert seen == {
            "root": tmp_path,
            "retained_gateway_pids": frozenset({7}),
            "live_work_dirs": ["/a/b"],
        }

    def test_an_unreadable_ledger_sweeps_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import gateway

        monkeypatch.setattr(gateway, "workspace_root", lambda: tmp_path)
        monkeypatch.setattr(
            session_pid,
            "retained_gateway_pids",
            lambda: (_ for _ in ()).throw(OSError("ledger unreadable")),
        )
        monkeypatch.setattr(
            gateway.session_work_dir,
            "sweep_predecessor_work_dirs",
            lambda *a, **k: pytest.fail("swept on an unreadable ledger"),
        )
        with pytest.raises(OSError):
            gateway._sweep_predecessor_session_work_dirs([])

    def test_live_work_dirs_are_the_registered_providers_cwds(self) -> None:
        from kiro_crew.slack import gateway

        assert gateway._live_session_work_dirs(None) == []
        sessions = MagicMock()
        sessions.active_providers.return_value = [
            MagicMock(cwd="/w/one"),
            MagicMock(cwd=""),
            MagicMock(spec=[]),
        ]
        assert gateway._live_session_work_dirs(sessions) == ["/w/one"]


def _cfg(tmp_path: Path) -> KiroCrewConfig:
    cfg_file = tmp_path / "kirocrew.json"
    cfg_file.write_text(
        json.dumps({"agent": {"provider": "acp", "acp_backend": ACP_BACKEND_KIRO}}),
        encoding="utf-8",
    )
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=cfg_file):
        return KiroCrewConfig.load()


class TestFactoryMarksOnlyDerivedOneRunDirectories:
    """The provider learns from the factory which directories are its to reclaim."""

    @staticmethod
    def _captured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **factory_kwargs) -> dict:
        import kiro_crew.providers.acp as acp_mod

        monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
        seen: list[dict] = []

        class _FakeProvider:
            def __init__(self, **kwargs: object) -> None:
                seen.append(kwargs)

        with unittest.mock.patch.object(acp_mod, "AcpProvider", _FakeProvider):
            _cfg(tmp_path).create_provider_factory()(**factory_kwargs)
        return seen[0]

    @pytest.mark.parametrize(
        "key",
        [
            "subagent:0123456789abcdef",
            "cron:aaaa1111:bbbb2222",
            f"memory-consolidation:work:{'0123456789abcdef' * 2}",
        ],
    )
    def test_a_derived_one_run_directory_is_marked(self, tmp_path, monkeypatch, key) -> None:
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: True)
        got = self._captured(tmp_path, monkeypatch, session_key=key)
        assert got["disposable_work_dir"] is True
        assert Path(got["work_dir"]).parent == Path(os.path.realpath(tmp_path / "ws"))

    def test_a_walk_without_the_pin_does_not_mark_a_memory_consolidation_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(session_work_dir.pinned_fs, "supports_pinned_walk", lambda: False)
        key = f"memory-consolidation:work:{'0123456789abcdef' * 2}"
        got = self._captured(tmp_path, monkeypatch, session_key=key)
        assert got["disposable_work_dir"] is False

    @pytest.mark.parametrize(
        "key",
        [
            "cron:aaaa1111",
            "cron:aaaa1111:myagent",
            "subagent:notes",
            "memory-consolidation:work",
            "dashboard:slot-1",
            "slack:C123:456.789",
            None,
        ],
    )
    def test_a_long_lived_session_directory_is_not_marked(self, tmp_path, monkeypatch, key):
        got = self._captured(tmp_path, monkeypatch, session_key=key)
        assert got["disposable_work_dir"] is False

    def test_an_explicit_cwd_is_never_marked_whatever_the_key(self, tmp_path, monkeypatch):
        project = tmp_path / "project"
        project.mkdir()
        got = self._captured(
            tmp_path, monkeypatch, session_key="subagent:0123abcd", cwd=str(project)
        )
        assert got["disposable_work_dir"] is False
        assert Path(got["work_dir"]) == project


class TestProviderReclaimsAtShutdown:
    @staticmethod
    def _provider(work_dir: Path, *, disposable: bool, claimed: bool = True):
        from kiro_crew.providers.acp import AcpProvider

        with unittest.mock.patch("kiro_crew.providers.acp.AcpClient"):
            provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO, disposable_work_dir=disposable)
        provider._client = MagicMock()
        provider._client.backend = ACP_BACKEND_KIRO
        provider._client._work_dir = work_dir
        provider._client.session_id = None
        provider._client.process_tree_confirmed_dead = True
        provider._client.shutdown = AsyncMock()
        if claimed:

            @asynccontextmanager
            async def claim():
                yield True

            provider.set_work_dir_claim_probe(claim)
        return provider

    @pytest.mark.asyncio
    async def test_a_run_directory_disappears_when_its_run_ends(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        provider = self._provider(work_dir, disposable=True)
        await provider.shutdown()
        provider._client.shutdown.assert_awaited_once()
        assert not work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_surviving_process_tree_keeps_the_run_directory(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        provider = self._provider(work_dir, disposable=True)
        provider._client.process_tree_confirmed_dead = False
        await provider.shutdown()
        assert work_dir.exists()

    @pytest.mark.asyncio
    async def test_an_unknown_process_tree_keeps_the_run_directory(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        provider = self._provider(work_dir, disposable=True)
        provider._client.process_tree_confirmed_dead = None
        await provider.shutdown()
        assert work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_marker_that_is_not_this_home_and_process_keeps_the_directory(
        self, tmp_path: Path
    ) -> None:
        """Shutdown's provenance is the flag plus (home, pid) equality; no probe."""
        predecessor = _residue_dir(tmp_path, "subagent_00000001", owner_pid=PREDECESSOR_PID)
        foreign = _residue_dir(tmp_path, "subagent_00000002", home=OTHER_HOME)
        with unittest.mock.patch.object(
            session_work_dir.platform_compat, "pid_liveness", side_effect=AssertionError
        ):
            for work_dir in (predecessor, foreign):
                provider = self._provider(work_dir, disposable=True)
                await provider.shutdown()
                assert (work_dir / session_work_dir.RUN_DIR_MARKER).exists()

    @pytest.mark.asyncio
    async def test_a_provider_without_a_registry_claim_keeps_the_run_directory(
        self, tmp_path: Path
    ) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        provider = self._provider(work_dir, disposable=True, claimed=False)
        await provider.shutdown()
        assert work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_broken_registry_claim_keeps_the_run_directory(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        provider = self._provider(work_dir, disposable=True, claimed=False)

        @asynccontextmanager
        async def broken_claim():
            raise RuntimeError("registry unavailable")
            yield True  # pragma: no cover - makes this an async context manager

        provider.set_work_dir_claim_probe(broken_claim)
        await provider.shutdown()
        assert work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_run_that_wrote_a_file_keeps_its_directory(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        (work_dir / "result.json").write_text("{}", encoding="utf-8")
        provider = self._provider(work_dir, disposable=True)
        await provider.shutdown()
        assert (work_dir / "result.json").exists()

    @pytest.mark.asyncio
    async def test_an_unmarked_directory_is_untouched(self, tmp_path: Path) -> None:
        work_dir = _residue_dir(tmp_path, "dashboard_slot-1")
        provider = self._provider(work_dir, disposable=False)
        await provider.shutdown()
        assert (work_dir / ".kiro" / "settings" / "cli.json").exists()

    @pytest.mark.asyncio
    async def test_start_marks_a_derived_directory_before_any_writer(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The marker is written on start, so a crash after it leaves a sweepable dir."""
        work_dir = tmp_path / "subagent_deadbeef"
        provider = self._provider(work_dir, disposable=True)
        provider._client.ensure_ready = AsyncMock()
        provider._client.memory_mode = "persistent"
        monkeypatch.setattr(provider, "_apply_effort_overlay", lambda: None)
        monkeypatch.setattr(provider, "_apply_tool_search_overlay", lambda: None)
        monkeypatch.setattr(type(provider), "is_acp_runtime_backend", property(lambda self: False))
        monkeypatch.setattr(provider, "_apply_initial_effort", AsyncMock())
        await provider.start()
        provider._client.ensure_ready.assert_awaited_once()
        marker = work_dir / session_work_dir.RUN_DIR_MARKER
        assert marker.read_text(encoding="ascii").splitlines() == [
            session_work_dir.data_home_id(),
            str(os.getpid()),
        ]
        # A caller's cwd is never marked.
        project = tmp_path / "project"
        project.mkdir()
        other = self._provider(project, disposable=False)
        other._client.ensure_ready = AsyncMock()
        other._client.memory_mode = "persistent"
        monkeypatch.setattr(other, "_apply_effort_overlay", lambda: None)
        monkeypatch.setattr(other, "_apply_tool_search_overlay", lambda: None)
        monkeypatch.setattr(other, "_apply_initial_effort", AsyncMock())
        await other.start()
        assert not (project / session_work_dir.RUN_DIR_MARKER).exists()

    @pytest.mark.asyncio
    async def test_start_writes_the_cli_overlays_off_the_loop_thread(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The cli.json lock needs a real wait, which the loop thread never gets."""
        import threading

        loop_thread = threading.get_ident()
        seen: dict[str, int] = {}
        work_dir = tmp_path / "project"
        work_dir.mkdir()
        provider = self._provider(work_dir, disposable=False)
        provider._client.ensure_ready = AsyncMock()
        provider._client.memory_mode = "persistent"
        monkeypatch.setattr(
            provider,
            "_apply_effort_overlay",
            lambda: seen.__setitem__("effort", threading.get_ident()),
        )
        monkeypatch.setattr(
            provider,
            "_apply_tool_search_overlay",
            lambda: seen.__setitem__("tool_search", threading.get_ident()),
        )
        monkeypatch.setattr(type(provider), "is_acp_runtime_backend", property(lambda self: False))
        monkeypatch.setattr(provider, "_apply_initial_effort", AsyncMock())
        await provider.start()
        assert set(seen) == {"effort", "tool_search"}
        assert loop_thread not in seen.values()

    @pytest.mark.asyncio
    async def test_a_reclaim_failure_never_fails_the_shutdown(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        provider = self._provider(work_dir, disposable=True)

        def boom(*args, **kwargs):
            raise RuntimeError("filesystem said no")

        import kiro_crew.providers.acp as acp_mod

        monkeypatch.setattr(acp_mod, "reclaim_session_work_dir", boom)
        await provider.shutdown()
        assert work_dir.exists()

    @pytest.mark.asyncio
    async def test_cancellation_waits_for_reclaim_before_releasing_claim(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        work_dir = _residue_dir(tmp_path, "subagent_deadbeef")
        provider = self._provider(work_dir, disposable=True, claimed=False)
        worker_entered = threading.Event()
        release_worker = threading.Event()
        claim_exited = asyncio.Event()
        events: list[str] = []

        @asynccontextmanager
        async def claim():
            events.append("claim-enter")
            try:
                yield True
            finally:
                events.append("claim-exit")
                claim_exited.set()

        def blocked_reclaim(candidate: Path) -> bool:
            assert candidate == work_dir
            events.append("worker-enter")
            worker_entered.set()
            if not release_worker.wait(timeout=3.0):
                raise TimeoutError("test did not release reclaim worker")
            events.append("worker-return")
            return True

        import kiro_crew.providers.acp as acp_mod

        provider.set_work_dir_claim_probe(claim)
        monkeypatch.setattr(acp_mod, "reclaim_session_work_dir", blocked_reclaim)
        task = asyncio.create_task(provider._reclaim_work_dir())
        try:
            assert await asyncio.to_thread(worker_entered.wait, 3.0)
            assert task.cancel()
            await asyncio.sleep(0)
            assert not claim_exited.is_set(), "cancellation released the claim before reclaim ended"
        finally:
            release_worker.set()

        (result,) = await asyncio.gather(task, return_exceptions=True)
        assert isinstance(result, asyncio.CancelledError)
        assert events == ["claim-enter", "worker-enter", "worker-return", "claim-exit"]


class TestDeferredReclaimAfterASurvivor:
    """A kill that left a process running defers the reclaim; the hourly wake finishes it.

    The dir a KAS sub-agent leaves holds only the marker. Before the deferral a
    shutdown whose kill left a survivor kept it for the gateway's whole life,
    because the sweep takes only a dead predecessor's directories.
    """

    SURVIVOR = 2**22 + 12345

    def _provider(self, work_dir: Path, *, claimed: bool = True):
        provider = TestProviderReclaimsAtShutdown._provider(
            work_dir, disposable=True, claimed=claimed
        )
        provider._client.process_tree_confirmed_dead = False
        # The owned runtime as AcpRuntime.kill leaves it with a descendant running.
        provider._client._runtime = SimpleNamespace(
            process_tree_confirmed_dead=False,
            _windows_cleanup_receipt=None,
            _unreaped_pids=(self.SURVIVOR,),
            is_alive=lambda: False,
        )
        return provider

    @staticmethod
    def _marker_only(root: Path, name: str = "subagent_0123456789abcdef") -> Path:
        work_dir = root / name
        assert session_work_dir.mark_run_dir(work_dir)
        assert os.listdir(work_dir) == [session_work_dir.RUN_DIR_MARKER]
        return work_dir

    @staticmethod
    def _survivor_gone(gone: bool):
        return unittest.mock.patch(
            "kiro_crew.session_pid_tracking._pid_gone_or_unmanaged", return_value=gone
        )

    @staticmethod
    async def _retry() -> int:
        # What the hourly wake runs; a build without the retry reclaims nothing.
        retry = getattr(session_work_dir, "retry_deferred_reclaims", None)
        return 0 if retry is None else await retry()

    @pytest.mark.asyncio
    async def test_the_marker_only_dir_goes_once_the_survivor_is_gone(self, tmp_path) -> None:
        work_dir = self._marker_only(tmp_path)
        await self._provider(work_dir).shutdown()
        assert work_dir.exists(), "the survivor may still run in it"
        swept = session_work_dir.sweep_predecessor_work_dirs(
            tmp_path, retained_gateway_pids=frozenset(), live_work_dirs=[], min_age_secs=0
        )
        assert swept == 0, "the predecessor sweep never takes this process's directory"
        with self._survivor_gone(True):
            assert await self._retry() == 1
        assert not work_dir.exists()
        assert session_work_dir._DEFERRED_RECLAIMS == {}

    @pytest.mark.asyncio
    async def test_a_survivor_still_running_keeps_the_dir_for_the_next_wake(self, tmp_path) -> None:
        work_dir = self._marker_only(tmp_path)
        await self._provider(work_dir).shutdown()
        with self._survivor_gone(False):
            assert await self._retry() == 0
        assert work_dir.exists()
        with self._survivor_gone(True):
            assert await self._retry() == 1
        assert not work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_session_starting_in_the_dir_takes_it_back(self, tmp_path) -> None:
        from kiro_crew.acp.runtime_session_setup import _ensure_unbound_session_workspace

        first = self._marker_only(tmp_path, "subagent_0123456789abcdef")
        second = self._marker_only(tmp_path, "subagent_fedcba9876543210")
        await self._provider(first).shutdown()
        await self._provider(second).shutdown()
        # A continuation on a shared runtime, and a dedicated start, in each.
        _ensure_unbound_session_workspace(str(first))
        assert session_work_dir.mark_run_dir(second)
        with self._survivor_gone(True):
            assert await self._retry() == 0
        assert first.exists() and second.exists()

    @pytest.mark.asyncio
    async def test_a_refused_claim_keeps_the_dir_for_the_next_wake(self, tmp_path) -> None:
        work_dir = self._marker_only(tmp_path)
        provider = self._provider(work_dir, claimed=False)
        claims: list[bool] = [False]

        @asynccontextmanager
        async def taken_once():
            yield claims.pop() if claims else True

        provider.set_work_dir_claim_probe(taken_once)
        await provider.shutdown()
        with self._survivor_gone(True):
            assert await self._retry() == 0
            assert work_dir.exists(), "a registered session names it"
            assert await self._retry() == 1
        assert not work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_dir_that_gained_a_file_is_kept(self, tmp_path) -> None:
        work_dir = self._marker_only(tmp_path)
        await self._provider(work_dir).shutdown()
        (work_dir / "report.md").write_text("kept", encoding="utf-8")
        with self._survivor_gone(True):
            assert await self._retry() == 0
        assert (work_dir / "report.md").exists()

    @pytest.mark.asyncio
    async def test_a_refused_removal_of_residue_is_tried_again(self, tmp_path) -> None:
        work_dir = self._marker_only(tmp_path)
        await self._provider(work_dir).shutdown()
        with self._survivor_gone(True):
            with unittest.mock.patch.object(
                session_work_dir, "reclaim_session_work_dir", return_value=False
            ):
                assert await self._retry() == 0
            assert work_dir.exists(), "the filesystem refused this wake"
            assert await self._retry() == 1
        assert not work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_tree_with_nothing_to_watch_is_not_deferred(self, tmp_path) -> None:
        work_dir = self._marker_only(tmp_path)
        provider = self._provider(work_dir)
        provider._client._runtime._unreaped_pids = ()
        await provider.shutdown()
        assert work_dir.exists()
        assert session_work_dir._DEFERRED_RECLAIMS == {}

    @pytest.mark.asyncio
    async def test_a_deferral_does_not_keep_the_finished_provider(self, tmp_path) -> None:
        import gc
        import weakref

        work_dir = self._marker_only(tmp_path)
        provider = self._provider(work_dir)
        await provider.shutdown()
        assert session_work_dir._DEFERRED_RECLAIMS
        gone = weakref.ref(provider)
        del provider
        gc.collect()
        assert gone() is None

    def test_the_registry_is_bounded(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(session_work_dir, "DEFERRED_RECLAIM_MAX_ENTRIES", 2)
        for name in ("a", "b", "c"):
            session_work_dir.defer_reclaim(tmp_path / name, AsyncMock(return_value=False))
        kept = [path.name for path, _token in session_work_dir.deferred_reclaims()]
        assert kept == ["b", "c"]

    def test_the_hourly_wake_retries_the_deferrals_after_the_sweep(self) -> None:
        from kiro_crew.slack.gateway_runtime import process_entry

        source = Path(process_entry.__file__).read_text(encoding="utf-8")
        sweep = source.index("_sweep_predecessor_session_work_dirs,\n")
        assert source.index("await session_work_dir.retry_deferred_reclaims()", sweep) > sweep


# One lost-run ceiling for every wait in a test together, never a race: the slowest
# single wait below measured 1.8s with every off-loop hop 0.2s late on a GIL-starved
# host, so only a wedged registry spends it. With the hold it stays under half the
# suite's --timeout=120, so it fails here by name, not as a lost worker.
_LOST_RUN_CEILING = 55.0
# The parked loser must outlast this while the winner holds the lease. The park is
# proven first and only ``mgr.release`` wakes it, so a correct registry never ends
# inside it -- a cost, not a race; a lease wait that gives up sooner reds here.
_PARKED_HOLD = 3.0


def _ceiling_spent(what: str, give_up_at: float) -> NoReturn:
    """Fail by name: *what* did not happen inside the test's ``_LOST_RUN_CEILING``."""
    spent = asyncio.get_running_loop().time() - (give_up_at - _LOST_RUN_CEILING)
    pytest.fail(
        f"{what}: not inside _LOST_RUN_CEILING ({_LOST_RUN_CEILING:.0f}s), {spent:.1f}s spent"
    )


async def _await_until(predicate: Callable[[], bool], what: str, give_up_at: float) -> None:
    """Yield the loop until *predicate* holds, failing by name at *give_up_at*."""
    loop = asyncio.get_running_loop()
    try:
        await async_wait_until(predicate, timeout=max(0.0, give_up_at - loop.time()))
    except AssertionError:
        _ceiling_spent(what, give_up_at)


class TestRegistryLeavesASiblingsDirectory:
    """Two providers for one KEY derive one directory; the discarded one leaves it.

    The factory flag does not say which instance the registry kept, so a provider shut
    down while a live one holds its key (race loser, recycle predecessor, bootstrap) is
    told first. The final ``close_all`` pins that the live sibling still reclaims.
    """

    KEY = "subagent:0123abcd"

    @staticmethod
    def _factory(work_dir: Path, made: list, gate: "asyncio.Event | None" = None):
        def factory(session_key=None, agent=None, channel_id=None, **kwargs):
            provider = TestProviderReclaimsAtShutdown._provider(work_dir, disposable=True)
            provider._client._session_id = ""
            provider._client._pid = None
            provider._client._runtime = None

            async def _start() -> None:
                if gate is not None:
                    await gate.wait()

            provider.start = _start  # type: ignore[method-assign]
            provider.is_process_alive = lambda: True  # type: ignore[method-assign]
            provider.is_alive = lambda: True  # type: ignore[method-assign]
            provider.context_usage_pct = lambda: 0.0  # type: ignore[method-assign]
            provider.context_window_tokens = lambda: 0  # type: ignore[method-assign]
            provider.has_active_turn = lambda: False  # type: ignore[method-assign]
            provider.runtime_abort_target = lambda: None  # type: ignore[method-assign]
            made.append(provider)
            return provider

        return factory

    @pytest.mark.asyncio
    async def test_the_loser_of_a_cold_start_race_leaves_the_winners_directory(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.session import SessionManager

        work_dir = _residue_dir(tmp_path, "subagent_0123abcd")
        made: list = []
        gate = asyncio.Event()
        mgr = SessionManager(_cfg(tmp_path), provider_factory=self._factory(work_dir, made, gate))
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + _LOST_RUN_CEILING
        first = asyncio.create_task(mgr.get_or_create(self.KEY))
        second = asyncio.create_task(mgr.get_or_create(self.KEY))
        # A provider is built only after its cold start read the key as free, and
        # the gate holds both short of registration: two built IS the race. Off-loop
        # hops precede each build, so this waits on that state, never a sleep.
        await _await_until(
            lambda: len(made) == 2 or first.done() or second.done(),
            "both cold starts building a provider",
            give_up_at,
        )
        assert len(made) == 2, f"a cold start ended before the race: {first!r} {second!r}"
        gate.set()
        done, pending = await asyncio.wait(
            {first, second}, timeout=give_up_at - loop.time(), return_when=asyncio.FIRST_COMPLETED
        )
        if not done:
            _ceiling_spent("a cold start winning the key", give_up_at)
        assert len(done) == 1 and len(pending) == 1, "exactly one cold start wins the key"
        (parked,) = pending
        session = mgr._sessions[mgr._fold_key(self.KEY)]
        # The loser shuts its duplicate down and only then queues on the winner's
        # lease, so a waiter on that semaphore is a loser whose shutdown has run.
        await _await_until(
            lambda: bool(session.semaphore._waiters) or parked.done(),
            "the loser queueing on the winner's lease",
            give_up_at,
        )
        assert not parked.done(), "the loser did not wait for the winner's lease"

        winner = session.provider
        (loser,) = [p for p in made if p is not winner]
        loser._client.shutdown.assert_awaited_once()
        assert work_dir.exists(), "the discarded provider reclaimed the live sibling's cwd"
        assert loser._disposable_work_dir is False
        assert winner._disposable_work_dir is True
        await asyncio.wait({parked}, timeout=_PARKED_HOLD)
        assert not parked.done(), "the loser stopped waiting for the winner's lease"
        assert work_dir.exists(), "the discarded provider reclaimed the live sibling's cwd"

        mgr.release(self.KEY)
        try:
            await asyncio.wait_for(parked, timeout=give_up_at - loop.time())
        except asyncio.TimeoutError:
            _ceiling_spent("the loser claiming the key once the winner released it", give_up_at)
        mgr.release(self.KEY)
        await mgr.close_all()
        assert not work_dir.exists(), "the winner still owned the directory at its shutdown"

    @pytest.mark.asyncio
    async def test_a_recycled_session_leaves_its_registered_successors_directory(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.session import SessionManager

        work_dir = _residue_dir(tmp_path, "subagent_0123abcd")
        made: list = []
        mgr = SessionManager(_cfg(tmp_path), provider_factory=self._factory(work_dir, made))
        key = mgr._fold_key(self.KEY)
        await mgr.get_or_create(self.KEY)
        predecessor = mgr._sessions[key]
        mgr.release(self.KEY)
        # A successor registers while the predecessor is being recycled: the
        # marker is what lets allocation treat the key as free.
        mgr._recycling[key] = predecessor
        await mgr.get_or_create(self.KEY)
        mgr.release(self.KEY)
        mgr._recycling.pop(key, None)
        successor = mgr._sessions[key]
        assert successor is not predecessor

        await mgr._recycle_held(key, predecessor, 95.0)

        predecessor.provider._client.shutdown.assert_awaited_once()
        assert mgr._sessions[key] is successor
        assert work_dir.exists(), "the recycled predecessor reclaimed its successor's cwd"
        assert predecessor.provider._disposable_work_dir is False
        assert successor.provider._disposable_work_dir is True
        await mgr.close_all()
        assert not work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_provider_without_a_weakref_slot_gets_mains_claim(self, tmp_path) -> None:
        """A stand-in or ``__slots__`` provider is held strongly, as main held it."""
        from kiro_crew.session import SessionManager

        class Slotted:
            __slots__ = ("cwd", "claim")

            def set_work_dir_claim_probe(self, probe) -> None:
                self.claim = probe

        mgr = SessionManager(_cfg(tmp_path), provider_factory=lambda **_: None)
        boundary = mgr._allocation_boundary()
        boundary._install_work_dir_claim_probe("k", SimpleNamespace(cwd=str(tmp_path)))
        slotted = Slotted()
        slotted.cwd = str(tmp_path)
        boundary._install_work_dir_claim_probe("k", slotted)
        async with slotted.claim() as claimed:
            assert claimed is True

    @pytest.mark.asyncio
    async def test_a_successor_registering_during_shutdown_keeps_its_directory(
        self, tmp_path: Path
    ) -> None:
        """The final registry claim spans process teardown and filesystem reclaim."""
        from kiro_crew.session import SessionManager

        work_dir = _residue_dir(tmp_path, "subagent_0123abcd")
        made: list = []
        mgr = SessionManager(_cfg(tmp_path), provider_factory=self._factory(work_dir, made))
        key = mgr._fold_key(self.KEY)
        await mgr.get_or_create(self.KEY)
        predecessor = mgr._sessions[key]
        mgr.release(self.KEY)

        async def register_successor() -> None:
            await mgr.get_or_create(self.KEY)
            mgr.release(self.KEY)

        predecessor.provider._client.shutdown = AsyncMock(side_effect=register_successor)
        await mgr._recycle_held(key, predecessor, 95.0)

        successor = mgr._sessions[key]
        assert successor is not predecessor
        assert predecessor.provider._disposable_work_dir is True
        assert work_dir.exists(), "the predecessor reclaimed a successor registered mid-shutdown"
        await mgr.close_all()
        assert not work_dir.exists()

    @pytest.mark.asyncio
    async def test_a_recycle_with_no_successor_still_reclaims(self, tmp_path: Path) -> None:
        """The disown is keyed on a successor being registered, not on recycling."""
        from kiro_crew.session import SessionManager

        work_dir = _residue_dir(tmp_path, "subagent_0123abcd")
        made: list = []
        mgr = SessionManager(_cfg(tmp_path), provider_factory=self._factory(work_dir, made))
        key = mgr._fold_key(self.KEY)
        await mgr.get_or_create(self.KEY)
        session = mgr._sessions[key]
        await mgr._recycle_held(key, session, 95.0)
        assert key not in mgr._sessions
        assert not work_dir.exists()
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_runtime_bootstrap_provider_leaves_the_parents_directory(
        self, tmp_path: Path
    ) -> None:
        """A bootstrap provider borrows the PARENT's key, so it derives the parent's cwd."""
        from kiro_crew.session import SessionManager

        work_dir = _residue_dir(tmp_path, "subagent_0123abcd")
        made: list = []
        mgr = SessionManager(_cfg(tmp_path), provider_factory=self._factory(work_dir, made))
        adopted = MagicMock()
        mgr.get_subagent_runtime = AsyncMock(return_value=adopted)  # type: ignore[method-assign]

        # ``_runtime`` is None on the bootstrap provider's client, so no runtime
        # is adopted and the provider is shut down instead.
        assert await mgr._get_or_bootstrap_run_runtime(self.KEY, agent="kirocrew") is adopted

        (bootstrap,) = made
        bootstrap._client.shutdown.assert_awaited_once()
        assert bootstrap._disposable_work_dir is False
        assert work_dir.exists(), "the bootstrap provider reclaimed the parent's cwd"
