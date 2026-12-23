"""Which entries the host runs as one server, and what the Bots page reads of it.

Entries that hold one chat app's credentials form one server; bots that would take
one conversation twice are not started; no token leaves memory. Spec: channel-host.md.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from channel_shared_connection_helpers import (
    MOMO_CHANNEL,
    NANA_CHANNEL,
    TOKENS,
    entry,
    resolve,
    specs,
)

from kiro_crew import bot_channels
from kiro_crew.channel_host import grouping, host, settings


class TestGrouping:
    @pytest.mark.parametrize("channels", [[MOMO_CHANNEL], [], [NANA_CHANNEL]])
    @pytest.mark.parametrize("naming", ["duplicate", "collision", "invalid"])
    def test_naming_fallback_still_refuses_conversation_conflicts(
        self,
        channels: list[str],
        naming: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [] if not channels else [MOMO_CHANNEL]),
            "slack-nana": entry("nana", channels),
        }
        for name, raw in servers.items():
            local, bot = next(iter(raw["bots"].items()))
            bot.pop("bot")
            bot["session"] = f"dashboard:{name}"
            raw["bots"] = {"bot" if naming == "duplicate" else local: bot}
        expected_name = grouping.group_name("slack", list(servers))
        if naming != "duplicate":
            expected_name = "slack-momo" if naming == "collision" else "not/a/name"
            monkeypatch.setattr(grouping, "group_name", lambda *args: expected_name)
        run, shared = grouping.group_servers(specs(servers), resolve)
        messages = [r.getMessage() for r in caplog.records if r.name == grouping.logger.name]
        if channels == [NANA_CHANNEL]:
            assert [s.name for s in run] == list(servers)
            assert shared == {}
            assert any("each runs alone" in message for message in messages)
            return
        assert run == []
        code = "shared_conversation" if channels else "shared_no_list"
        for name, peer in (("slack-momo", "slack-nana"), ("slack-nana", "slack-momo")):
            row = shared[name]
            local = "bot" if naming == "duplicate" else peer.removeprefix("slack-")
            assert row["refused"] == code
            assert row["other"] == f"{peer}/{local}"
            assert row["conversation"] == (MOMO_CHANNEL if channels else "")
            assert row["entries"] == [peer]
            assert "second" not in row
            assert row["server"] == (expected_name if naming == "duplicate" else name)
        assert any("slack-momo/" in message and "slack-nana/" in message for message in messages)
        kept = [_state(tmp_path, name) for name in servers]
        grouping.clear_stale(tmp_path, run, shared, set(servers), set())
        assert all(path.exists() for path in kept)

    @pytest.mark.parametrize("channels", [[], [MOMO_CHANNEL]])
    def test_uninvolved_bot_names_both_conflicting_bots(
        self, tmp_path: Path, channels: list[str]
    ) -> None:
        servers = {
            "slack-momo": entry("momo", channels),
            "slack-nana": entry("nana", channels),
            "slack-pipi": entry("pipi", [NANA_CHANNEL]),
        }
        run, shared = grouping.group_servers(specs(servers), resolve)
        assert run == []
        assert shared["slack-pipi"]["other"] == "Momo"
        assert shared["slack-pipi"]["second"] == "Nana"
        assert shared["slack-momo"]["other"] == "Nana"
        assert shared["slack-nana"]["other"] == "Momo"
        assert "second" not in shared["slack-momo"]
        assert "second" not in shared["slack-nana"]
        applied = {name: settings.entry_fingerprint(raw) for name, raw in servers.items()}
        (row,) = bot_channels.connections_for(
            servers, "Pipi", "pipi", tmp_path, applied, shared=shared
        )
        assert (row["refused_bot"], row["refused_second"]) == ("Momo", "Nana")
        assert row["refused"] == ("shared_conversation" if channels else "shared_no_list")

    @pytest.mark.parametrize("rust", [True, False])
    def test_rust_slack_entries_stay_alone_until_their_queue_filters_conversations(
        self, rust: bool, caplog: pytest.LogCaptureFixture
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [NANA_CHANNEL]),
        }
        if rust:
            for raw in servers.values():
                raw["env"]["SLACK_RUST_SERVER"] = "1"
        run, state = grouping.group_servers(specs(servers), resolve)
        if rust:
            assert [s.name for s in run] == list(servers) and state == {}
            warnings = [r.getMessage() for r in caplog.records if r.name == grouping.logger.name]
            assert len(warnings) == 2
            assert all("conversation filter" in line for line in warnings)
            assert "secret://" not in caplog.text
            assert not any(token in caplog.text for token in TOKENS)
            assert not any(ref in caplog.text for ref in ("momo-bot", "nana-bot"))
        else:
            assert len(run) == 1 and run[0].shared and len(state) == 2

    @pytest.mark.asyncio
    async def test_shared_survives_adding_and_removing_a_bot(self, tmp_path: Path) -> None:
        run, _ = grouping.group_servers(
            specs({"slack-momo": entry("momo", [MOMO_CHANNEL]), "slack-nana": entry("nana")}),
            resolve,
        )
        process = host.ServerProcess(run[0], tmp_path, resolve)
        process.add_bot(settings.BotSpec("pipi", "dashboard:pipi", ()))
        assert process.spec.shared
        await process.remove_bot("pipi")
        assert process.spec.shared and process.spec.bots == run[0].bots

    def test_a_channel_one_bot_lists_twice_is_not_a_clash(self) -> None:
        run, state = grouping.group_servers(
            specs(
                {
                    "slack-momo": entry("momo", [MOMO_CHANNEL, MOMO_CHANNEL]),
                    "slack-nana": entry("nana", [NANA_CHANNEL]),
                }
            ),
            resolve,
        )
        (server,) = run
        assert server.shared and [b.name for b in server.bots] == ["momo", "nana"]
        assert all(not row["refused"] for row in state.values())

    def test_entries_on_the_same_tokens_are_one_server_holding_each_bot_as_it_is(self) -> None:
        run, state = grouping.group_servers(
            specs(
                {
                    "slack-momo": entry("momo", [MOMO_CHANNEL], senders=("U0MOMO",)),
                    "slack-other": entry("other", tokens="other"),
                    "slack-nana": entry("nana", senders=("U0NANA",)),
                }
            ),
            resolve,
        )
        shared, alone = run
        assert alone.name == "slack-other" and not alone.shared
        assert shared.shared and shared.name == grouping.group_name(
            "slack", ["slack-nana", "slack-momo"]
        )
        # Each bot keeps its own senders and its own list: nothing is merged.
        assert [(b.name, b.allow_senders, b.allow_conversations) for b in shared.bots] == [
            ("momo", ("U0MOMO",), (MOMO_CHANNEL,)),
            ("nana", ("U0NANA",), ()),
        ]
        row = {"server": shared.name, "direct": "Nana", "refused": "", "other": ""}
        assert state == {
            "slack-momo": {**row, "entries": ["slack-nana"], "with": ["Nana"], "conversation": ""},
            "slack-nana": {**row, "entries": ["slack-momo"], "with": ["Momo"], "conversation": ""},
        }

    def test_entries_that_share_only_the_app_token_run_alone_with_a_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [NANA_CHANNEL], tokens="other", app_tokens="momo"),
        }
        with caplog.at_level(logging.WARNING, logger="kiro_crew.channel_host.grouping"):
            run, state = grouping.group_servers(specs(servers), resolve)
        assert [s.name for s in run] == ["slack-momo", "slack-nana"] and state == {}
        assert "share a credential but not their whole setup" in caplog.text

    @pytest.mark.parametrize(
        ("momo", "nana", "code", "conversation"),
        [
            ([MOMO_CHANNEL, "C0BOTH"], ["C0BOTH"], "shared_conversation", "C0BOTH"),
            (None, None, "shared_no_list", ""),
        ],
        ids=["one-channel-in-both-lists", "no-list-in-either"],
    )
    def test_bots_that_would_take_one_conversation_twice_are_not_started(
        self,
        momo: list[str] | None,
        nana: list[str] | None,
        code: str,
        conversation: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        servers = {
            "slack-momo": entry("momo", momo),
            "slack-nana": entry("nana", nana),
            "slack-other": entry("other", tokens="other"),
        }
        with caplog.at_level(logging.WARNING, logger="kiro_crew.channel_host.grouping"):
            run, state = grouping.group_servers(specs(servers), resolve)
        # The other app's Bot is not held back by it.
        assert [s.name for s in run] == ["slack-other"]
        refusals = {n: (r["refused"], r["other"], r["conversation"]) for n, r in state.items()}
        assert refusals == {
            "slack-momo": (code, "Nana", conversation),
            "slack-nana": (code, "Momo", conversation),
        }
        assert "not started" in caplog.text

    def test_no_token_reaches_a_log_line_a_server_name_or_what_the_page_reads(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [MOMO_CHANNEL]),
            "slack-pipi": entry("pipi", tokens="other", app_tokens="momo"),
            "slack-other": entry("other", tokens="other"),
        }
        with caplog.at_level(logging.DEBUG):
            run, state = grouping.group_servers(specs(servers), resolve)
        said = caplog.text + json.dumps(state) + " ".join(s.name for s in run)
        assert "not started" in said and "share a credential" in said
        # Whole or in part: no token, and no name of a reference to one.
        assert not any(token in said or token[5:] in said for token in TOKENS)
        assert "secret://" not in said

    def test_an_entry_whose_reference_does_not_resolve_is_never_grouped(self) -> None:
        def unresolved(env: dict[str, str]) -> dict[str, str]:
            raise ValueError("no such secret")

        servers = {"slack-momo": entry("momo"), "slack-nana": entry("nana")}
        run, state = grouping.group_servers(specs(servers), unresolved)
        assert [s.name for s in run] == ["slack-momo", "slack-nana"] and state == {}

    def test_an_entry_with_no_credential_is_never_grouped(self) -> None:
        servers = {"slack-momo": entry("momo"), "slack-nana": entry("nana")}
        for raw in servers.values():
            raw["env"] = {"SLACK_API_BASE": "http://127.0.0.1:1"}
        run, state = grouping.group_servers(specs(servers), resolve)
        assert [s.name for s in run] == ["slack-momo", "slack-nana"] and state == {}

    def test_an_entry_that_serves_no_bot_does_not_take_a_share_of_the_apps_events(self) -> None:
        servers = {"slack-momo": entry("momo"), "slack-nana": entry("nana")}
        servers["slack-nana"]["bots"] = {}
        run, state = grouping.group_servers(specs(servers), resolve)
        assert [s.name for s in run] == ["slack-momo"] and state == {}
        assert not run[0].shared


def _state(root: Path, name: str) -> Path:
    path = host.server_dir(root, name) / "inbox.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    return path


class TestRestartNames:
    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            (["momo"], {"momo", "nana", "shared"}),
            (["alone"], {"alone"}),
            (["nana", "alone"], {"momo", "nana", "shared", "alone"}),
            ([], set()),
        ],
    )
    def test_restart_includes_the_applied_server_and_its_entries(self, names, expected) -> None:
        shared = {
            "momo": {"server": "shared", "entries": ["nana"]},
            "nana": {"server": "shared", "entries": ["momo"]},
        }
        assert grouping.restart_names(names, shared) == frozenset(expected)


class TestClearStale:
    def test_confirmed_members_and_marks_are_cleared_but_unknown_orphans_are_kept(
        self, tmp_path: Path
    ) -> None:
        run, state = grouping.group_servers(
            specs({"slack-momo": entry("momo", [MOMO_CHANNEL]), "slack-nana": entry("nana")}),
            resolve,
        )
        momo, nana = _state(tmp_path, "slack-momo"), _state(tmp_path, "slack-nana")
        orphan = _state(tmp_path, grouping.group_name("slack", ["old", "group"]))
        mark = tmp_path / grouping.MARKS / "slack-momo"
        mark.parent.mkdir()
        mark.touch()
        grouping.clear_stale(tmp_path, run, state, set(state), set(), infer=False)
        assert not momo.exists() and not mark.exists()
        assert not nana.exists() and orphan.exists()

    def test_a_failed_cursor_delete_keeps_the_retired_inbox_and_mark(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        name = "slack-momo"
        inbox = _state(tmp_path, name)
        cursor = host.cursor_file(tmp_path, name)
        queue = host.queue_file(tmp_path, name)
        mark = tmp_path / grouping.MARKS / name
        for path in (cursor, queue, mark):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}", encoding="utf-8")
        unlink = Path.unlink

        def fail_cursor(path: Path, missing_ok: bool = False) -> None:
            if path == cursor:
                raise OSError("cursor held open")
            unlink(path, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", fail_cursor)
        grouping.clear_stale(tmp_path, [], {}, set(), set(), infer=False)
        assert inbox.exists() and cursor.exists() and queue.exists()
        assert mark.exists()

    def test_a_stale_server_that_still_runs_is_removed_once_it_has_stopped(
        self, tmp_path: Path
    ) -> None:
        run, state = grouping.group_servers(
            specs({"slack-momo": entry("momo", [MOMO_CHANNEL]), "slack-nana": entry("nana")}),
            resolve,
        )
        entries = {"slack-momo", "slack-nana"}
        momo, nana = _state(tmp_path, "slack-momo"), _state(tmp_path, "slack-nana")
        grouping.clear_stale(tmp_path, run, state, entries, {"slack-momo"})
        # Its server writes this file once more as it stops: removing it now is no use.
        assert momo.exists() and not nana.exists()
        # The next read, in this process or the next, finds it stopped.
        grouping.clear_stale(tmp_path, [], {}, entries, set())
        assert not momo.exists()
        assert list((tmp_path / grouping.MARKS).iterdir()) == []

    def test_an_entry_named_like_a_group_keeps_its_state(self, tmp_path: Path) -> None:
        name = grouping.group_name("slack", ["a", "b"])
        kept = _state(tmp_path, name)
        grouping.clear_stale(tmp_path, [], {}, {name}, set())
        assert kept.exists()
        grouping.clear_stale(tmp_path, [], {}, set(), set())
        assert not kept.exists()

    def test_a_group_that_is_not_started_keeps_its_state(self, tmp_path: Path) -> None:
        # Two bots list one channel: nothing runs, and the marks wait for the fix.
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [MOMO_CHANNEL]),
        }
        run, state = grouping.group_servers(specs(servers), resolve)
        kept = _state(tmp_path, state["slack-momo"]["server"])
        grouping.clear_stale(tmp_path, run, state, set(servers), set())
        assert run == [] and kept.exists()


class TestBotsPage:
    @pytest.fixture
    def grant_config(self, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
        cfg = SimpleNamespace(agents={"Momo": {}, "Nana": {}, "Pipi": {}})
        monkeypatch.setattr(
            "kiro_crew.channel_host.bot_grant._bot_chat_session",
            lambda cfg, bot: f"dashboard:{bot}" if bot in cfg.agents else None,
        )
        return cfg

    def _started(self, servers: dict[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        applied = {name: settings.entry_fingerprint(raw) for name, raw in servers.items()}
        return applied, grouping.group_servers(specs(servers), resolve)[1]

    def test_a_shared_connection_reads_connected_from_the_servers_key_file(
        self, tmp_path: Path
    ) -> None:
        servers = {"slack-momo": entry("momo", [MOMO_CHANNEL]), "slack-nana": entry("nana")}
        applied, shared = self._started(servers)

        def row() -> dict[str, Any]:
            (found,) = bot_channels.connections_for(
                servers, "Momo", "momo", tmp_path, applied, frozenset(), shared
            )
            return found

        assert row()["restart_needed"] is True
        key = host.runtime_file(tmp_path, shared["slack-momo"]["server"], "momo")
        key.parent.mkdir(parents=True)
        key.write_text("{}", encoding="utf-8")
        assert row()["restart_needed"] is False
        # The shared server is the one asked whether it listens (issue 56763).
        (down,) = bot_channels.connections_for(
            servers,
            "Momo",
            "momo",
            tmp_path,
            applied,
            frozenset(),
            shared,
            listening=lambda server: server != shared["slack-momo"]["server"],
        )
        assert down["restart_needed"] is True
        # The server to restart is the one every Bot on the connection shares.
        assert row()["entry"] == "slack-momo"
        assert row()["server"] == shared["slack-momo"]["server"]
        assert row()["shared_with"] == ["Nana"] and row()["direct_messages"] == "Nana"
        assert row()["refused"] == "" and row()["managed"] is True

    def test_a_refused_connection_says_why_and_asks_for_no_restart(self, tmp_path: Path) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [MOMO_CHANNEL]),
        }
        applied, shared = self._started(servers)
        (row,) = bot_channels.connections_for(
            servers, "Momo", "momo", tmp_path, applied, frozenset(), shared
        )
        assert row["restart_needed"] is False and row["server"] == "slack-momo"
        assert (row["refused"], row["refused_bot"], row["refused_conversation"]) == (
            "shared_conversation",
            "Nana",
            MOMO_CHANNEL,
        )
        # Written since the host read it: the reason was the old entry's.
        servers["slack-momo"] = entry("momo", ["C0FIXED"])
        (row,) = bot_channels.connections_for(
            servers, "Momo", "momo", tmp_path, applied, frozenset(), shared
        )
        assert row["restart_needed"] is True and "refused" not in row

    def test_deleted_peer_grant_does_not_refuse_a_live_bots_save(self, grant_config) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [NANA_CHANNEL]),
        }
        servers["slack-nana"]["bots"]["deleted"] = {
            "bot": "Deleted",
            "allow_conversations": ["C0DELETED"],
        }
        applied, shared = self._started(servers)
        servers["slack-momo"] = entry("momo", ["C0DELETED"])
        bot_channels.refuse_shared_claims(
            servers, "slack-momo", shared["slack-momo"], applied, grant_config
        )
        servers["slack-momo"] = entry("momo", [NANA_CHANNEL])
        with pytest.raises(bot_channels.ChannelRequestError) as refused:
            bot_channels.refuse_shared_claims(
                servers, "slack-momo", shared["slack-momo"], applied, grant_config
            )
        assert refused.value.code == "shared_conversation"
        assert refused.value.detail == {"refused_bot": "Nana", "refused_conversation": NANA_CHANNEL}

    def test_a_save_that_would_take_another_bots_conversation_is_refused(
        self, grant_config
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [NANA_CHANNEL]),
            "slack-pipi": entry("pipi"),
        }
        applied, shared = self._started(servers)

        def save(new: dict[str, Any]) -> None:
            bot_channels.refuse_shared_claims(
                {**servers, "slack-momo": new},
                "slack-momo",
                shared["slack-momo"],
                applied,
                grant_config,
            )

        save(entry("momo", [MOMO_CHANNEL, "C0NEW"]))
        for new, code, detail in (
            (
                entry("momo", [NANA_CHANNEL]),
                "shared_conversation",
                {"refused_bot": "Nana", "refused_conversation": NANA_CHANNEL},
            ),
            (entry("momo"), "shared_no_list", {"refused_bot": "Pipi"}),
        ):
            with pytest.raises(bot_channels.ChannelRequestError) as refused:
                save(new)
            assert refused.value.code == code
            # The same names the refused row shows, so the dialog says what to change.
            assert refused.value.detail == detail
            assert not any(token in str(refused.value) for token in TOKENS)
        # New tokens: the entry may leave the group, so the host judges it when it
        # reads the entries next.
        save(entry("momo", [NANA_CHANNEL], tokens="other"))

    def test_issue_56833_new_references_skip_save_refusal_but_host_refuses(
        self, grant_config
    ) -> None:
        # https://github.com/kirodotdev/KiroCrew/issues/56833
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [NANA_CHANNEL]),
        }
        applied, shared = self._started(servers)
        servers["slack-momo"] = entry("momo", [NANA_CHANNEL], tokens="pipi")
        assert resolve(servers["slack-momo"]["env"]) == resolve(entry("momo")["env"])
        bot_channels.refuse_shared_claims(
            servers, "slack-momo", shared["slack-momo"], applied, grant_config
        )
        run, state = grouping.group_servers(specs(servers), resolve)
        assert run == []
        assert all(row["refused"] == "shared_conversation" for row in state.values())

    @pytest.mark.parametrize("field", ["command", "channel_type"])
    def test_a_changed_group_members_launch_does_not_hold_a_save(
        self, field: str, grant_config
    ) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", [NANA_CHANNEL]),
        }
        applied, shared = self._started(servers)
        servers["slack-momo"] = entry("momo", [NANA_CHANNEL])
        if field == "command":
            servers["slack-nana"][field] = [*servers["slack-nana"][field], "--standalone"]
        else:
            servers["slack-nana"][field] = "other-chat"
        bot_channels.refuse_shared_claims(
            servers, "slack-momo", shared["slack-momo"], applied, grant_config
        )
        run, state = grouping.group_servers(specs(servers), resolve)
        assert len(run) == 2 and state == {}

    def test_two_other_bots_clash_does_not_hold_this_bots_save(self, grant_config) -> None:
        servers = {
            "slack-momo": entry("momo", [MOMO_CHANNEL]),
            "slack-nana": entry("nana", ["C0BOTH"]),
            "slack-pipi": entry("pipi", ["C0BOTH"]),
        }
        applied, shared = self._started(servers)
        assert shared["slack-momo"]["refused"] == "shared_conversation"
        bot_channels.refuse_shared_claims(
            servers, "slack-momo", shared["slack-momo"], applied, grant_config
        )
