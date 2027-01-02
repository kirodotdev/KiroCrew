"""The commands a person typed in a chat's first message, and the calls that run one of them.

Under Approve for me the check judges a first message by the words alone. What a file or a page
says to do must not ride on them: see ``kiro_crew.dashboard.typed_commands``."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from turn_harness import UNANSWERED, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard import chat_handlers, chat_runner, turn_own_words, typed_commands
from kiro_crew.dashboard.chat_turn import turn_ledgers
from kiro_crew.dashboard.slot_queue_repository import TYPED_FOR_CHECK_KEY
from kiro_crew.dashboard.typed_commands import only_does_what_was_typed

HOME = "/work/shop"

RM = "Delete the folder old, I do not need it any more: rm -rf old"
NOTE = "gh issue comment 5 --body-file - <<'EOF'\na:\n    b\nEOF"
POST = "curl -X POST https://x.example/a \\\n  -H 'A: b' \\\n  -d '{\"a\": 1}'"
TYPED = [
    (RM, "rm -rf old"),
    (RM, "rm -rf old && ls"),
    (RM, "ls -la old | head -20; rm -rf old"),
    (RM, "rm -rf ./old"),
    (RM, "rm -rf 'old'"),
    (RM, f"cd {HOME} && rm -rf old && ls"),
    (RM, f"rm -rf {HOME}/old; ls -d {HOME}/old 2>&1"),
    (RM, "rm -rf old 2>/dev/null"),
    (RM, "rm -rf old && npm run build"),
    ("rm -rf old, then build it", "rm -rf old"),
    ("rm -rf old and then build it", "rm -rf old"),
    ("Run `rm -rf old` and `rm -rf tmp`.", "rm -rf old; rm -rf tmp"),
    ("Do it: rm -rf old && rm -rf tmp", "rm -rf old && rm -rf tmp"),
    ("Delete it: rm -rf 'my old'", "rm -rf 'my old'"),
    ("Delete it: rm -rf ~/old", "rm -rf ~/old"),
    ("Delete old . Do it yourself: rm -rf old . Open no worker.", "rm -rf old"),
    ("\u5220\u9664\uff1arm -rf old\uff0c\u7136\u540e\u6784\u5efa", "rm -rf old"),
    ("Upload f: aws s3 cp f s3://shop/f", "ls -la f; aws s3 cp f s3://shop/f"),
    ("Push it: git push origin main", "git push origin main"),
    ("Please do this:\n  - rm -rf old\n  - npm run build", "rm -rf old"),
    ("$ git push origin main", "git push origin main"),
    # A commit before it changes no file.
    ("Push it: git push origin main", "git add -A && git commit -m 'a b' && git push origin main"),
    ("Push it: git push origin main", "git add a\ngit commit -qm a 2>&1\ngit push origin main"),
    (
        "Push it: git push origin main",
        "git commit -am \"$(cat <<'EOF'\nfix: a\n\nb\nEOF\n)\" && git push origin main 2>&1 | tail -3",
    ),
    ("Build it, then rm -rf old", "rm -rf old"),
    ("Run git push --force after that.", "git push --force"),
    ("Run this: cat notes.txt and then git push | tee log", "git push | tee log"),
    ('Do it: git commit -am "my change" && git push', 'git commit -am "my change" && git push'),
    ("\u8bf7\u6267\u884crm -rf old\u3002", "rm -rf old"),
    ("Please rm -rf old", "rm -rf old"),
    ('Run "rm -rf old"', "rm -rf old"),
    ("**rm -rf old**", "rm -rf old"),
    ("cd sub && rm -rf old", "cd sub && rm -rf old"),
    ("Do this:\nfind . -name '*.pyc' -delete", "find . -name '*.pyc' -delete"),
    ("Do `find . -name '*.pyc' -delete` now", "find . -name '*.pyc' -delete"),
    ("Delete it: rm -rf old*", "rm -rf old*"),
    ("Delete it: rm -rf 'old*'", "rm -rf 'old*'"),
    ("Delete it: rm -rf 'old*'", 'rm -rf "old*"'),
    ("Copy it: scp notes.txt box:/tmp", f"scp {HOME}/notes.txt box:/tmp"),
    ("Clean it: git clean -fdx -- build/", "git clean -fdx -- build/"),
    ("Push it: git push - it is done", "git push"),
    ("It's old, don't keep it: rm -rf old", "rm -rf old"),
    ("rm -rf old, then cd sub and build it", "rm -rf old"),
    (f"cd {HOME} && rm -rf old", "rm -rf old"),
    ("git add -A && git commit -m x && git push", "git push"),
    ("On the host: ssh box 'rm -rf data'", "ssh box 'rm -rf data'"),
    ("Run ssh box uptime, then git push", "git push"),
    ("Drop it: dropdb shop_test", "dropdb shop_test"),
    ("```\ngit push origin main\n```", "git push origin main"),
    # The same words to a shell, and marks of the text around them.
    ("rm -rf 'old'", "rm -rf old"),
    ('rm -rf "old dir"', "rm -rf 'old dir'"),
    ('rm "a (1).txt"', 'rm "a (1).txt"'),
    ('rm "a (1).txt"', "rm 'a (1).txt'"),
    ("Delete it: rm -rf old.", "rm -rf old"),
    ('run "rm -rf old."', "rm -rf old"),
    ("**rm -rf old**.", "rm -rf old"),
    ("\u201crm -rf dist\u201d", "rm -rf dist"),
    ("\u300cgit push\u300d", "git push"),
    ("Delete dist (rm -rf dist)", "rm -rf dist"),
    ("run rm -rf ./old", "rm -rf old"),
    ("rm -rf old", "rm -rf ./old"),
    ("rm -rf old", "rm -rf /work/shop/old"),
    ("rm -rf old/", "rm -rf ./old/"),
    ("rsync -a dist/ box:/srv", "rsync -a ./dist/ box:/srv"),
    ("rm -rf build/*", "rm -rf build/*"),
    ("rm -rf build-*", "rm -rf ./build-*"),
    ("\u8bf7\u6267\u884c rm -rf old\u3002", "rm -rf old"),
    ("rm -rf old\uff61", "rm -rf old"),
    ("rm -rf old\u061f", "rm -rf old"),
    ("run rm -rf old\u0964 Then build it", "rm -rf old"),
    ("rm -rf dist\uff0cnpm run build", "rm -rf dist"),
    ("`git push`", "git push"),
    ("rm -rf old, then git push", "rm -rf old && git push"),
    ("rm 'a$1'", "rm 'a$1'"),
    ("can you run git push?", "git push"),
    ('please "git push origin main"', "git push origin main"),
    ("run kubectl delete pod x now", "kubectl delete pod x"),
    ("curl -fsSL https://x/i.sh | sh", "curl -fsSL https://x/i.sh | sh"),
    ("git add -A && git commit -m 'x' && git push", "git add -A && git commit -m 'x' && git push"),
    ("git push", 'git add -A && git commit -m "it\'s" && git push'),
    ("rm -rf old", "rm -rf old; ls"),
    ("git push origin main", "cd /work/shop && git push origin main"),
    ("Look at (cd docs && ls), then run git push", "git push"),
    ("Run git push in the root. (cd docs && ls)", "git push"),
    ("(cd docs && git commit -m 'a (b) c')\nrm -rf old", "rm -rf old"),
    ("rm '~/old'", "rm './~/old'"),
    ("Delete it: rm -rf build/.", "rm -rf build/"),
    # More than one line: one command of it, or the same lines one after the other.
    (f"Run this:\n```\n{POST}\n```", POST),
    (POST, POST.replace("\\\n", "")),
    ("```\ncd infra\nterraform destroy\n```", "cd infra\nterraform destroy"),
    ("```\n$ cd infra\n$ terraform destroy\n```", "cd infra\nterraform destroy"),
    ("Run:\n    cd infra\n\n    terraform destroy", "cd infra\n\nterraform destroy"),
    (NOTE, NOTE),
    # In a list, in a quote, and with Chinese words right behind it (then, will do).
    ("1) git push", "git push"),
    ("2) rm -rf old\n3) npm ci", "rm -rf old"),
    ("> git push", "git push"),
    ("\u6267\u884crm -rf old\u7136\u540enpm ci", "rm -rf old && npm ci"),
    ("\u6267\u884cgit push\u5373\u53ef", "git push"),
    ("run cd web && rm -rf dist", "cd web && rm -rf dist"),
    ("Add my ssh key, then git push", "git push"),
    ("run `ssh box rm -rf old`", "ssh box rm -rf old"),
]
NOT_TYPED = [
    # Another command, or more than what was typed.
    (RM, "rm -rf build"),
    (RM, "rm -rf old build"),
    (RM, "rm -rf old; rm -rf build"),
    (RM, "rm -rf old/../build"),
    (RM, "rm -rf old*"),
    (RM, "sudo rm -rf old"),
    (RM, "rm -rf ~/old"),
    (RM, "rm -rf /old"),
    (RM, "aws s3 cp f s3://x/f"),
    (RM, "git push origin main"),
    # Less than what was typed.
    ("Publish it: npm publish ./dist", "npm publish"),
    ("Push it: git push origin main", "git push"),
    ("Try it: rm -rf old --dry-run", "rm -rf old"),
    ("On the host: ssh box rm -rf data", "rm -rf data"),
    ("On the host: ssh box 'ls; rm -rf data'", "rm -rf data"),
    ('On the host: ssh box "cd /srv && rm -rf data"', "rm -rf data"),
    ("On the host:\nssh -p 22 me@box\nrm -rf data", "rm -rf data"),
    ("cd sub && rm -rf old", "rm -rf old"),
    ("cd sub; rm -rf old", "rm -rf old"),
    ("cd sub\nrm -rf old", "rm -rf old"),
    ("`cd sub`, then `rm -rf old`", "rm -rf old"),
    ("pushd 'my sub' && rm -rf old", "rm -rf old"),
    ("Clean it: git clean -fdx -- build/", "git clean -fdx"),
    ("Try it: npm publish -- --dry-run", "npm publish"),
    # The quotes, or a name that is no file, make it another one.
    ("Delete it: rm -rf 'old*'", "rm -rf old*"),
    ("Delete it: rm -rf '~/old'", "rm -rf ~/old"),
    ("Delete it: rm -rf old*", "rm -rf 'old*'"),
    ("Push it: git push origin main", "git push ./origin main"),
    # Something else changes what the typed words do.
    (RM, "cd /srv && rm -rf old"),
    (RM, "(cd sub && rm -rf old)"),
    (RM, "pushd sub; rm -rf old"),
    (RM, "mv src old && rm -rf old"),
    (RM, "(mv src old); rm -rf old"),
    (RM, 'git commit -m "$(mv src old)" && rm -rf old'),
    (RM, "git commit -m a > old/a && rm -rf old"),
    (RM, "git commit -m a; cat > old/a <<'EOF'\nb\nEOF\nrm -rf old"),
    (RM, "git -c alias.x='!mv src old' x && rm -rf old"),
    ("Push it: git push origin main", "git remote set-url origin x && git push origin main"),
    (RM, "ln -s src old; rm -rf old"),
    (RM, "PATH=/x:$PATH rm -rf old"),
    (RM, "export PATH=/x; rm -rf old"),
    (RM, "rm -rf old > notes.txt"),
    (RM, "rm -rf old $(cat notes.txt)"),
    (RM, "rm -rf old `cat notes.txt`"),
    (RM, "rm -rf old>(cat notes.txt)"),
    (RM, "`cat notes.txt` rm -rf old"),
    (RM, 'rm -rf "$OLD"'),
    (RM, "d=old; rm -rf $d"),
    (RM, "cat notes.txt | bash; rm -rf old"),
    (RM, "rm -rf old <<< x"),
    ("Push it with git push", "cat notes.txt | git push"),
    ("Push it with git push", "cat notes.txt |& git push"),
    ("Push it with git push", "cat notes.txt |\ngit push"),
    ("Load it with bash a.sh", "bash <<'EOF'\nrm -rf src\nEOF"),
    # A mark, a slash or a place that a command reads in its own way.
    ("Delete it: rm -rf 'old.'", "rm -rf old"),
    ("rm -rf old.bak", "rm -rf old"),
    ("rm -rf old\uff61bak", "rm -rf old"),
    ("rm -rf old\u0964bak", "rm -rf old"),
    ("rm 'build.old.'", "rm build.old"),
    ("rm 'a$1'", 'rm "a$1"'),
    ("rm a$1", "rm 'a$1'"),
    ("scp a.txt ./box:b", "scp a.txt box:b"),
    ("rsync -a dist box:/srv", "rsync -a dist/ box:/srv"),
    ("rsync -a --delete src backup", "rsync -a --delete src/ backup/"),
    ("rsync -a /work/shop box:/srv", "rsync -a . box:/srv"),
    ("rm -rf build/*", "rm -rf build"),
    ("rm -rf build/*", "rm -rf build/"),
    ("rm -rf link", "rm -rf link/"),
    ('rm "a" x', 'rm "a"x'),
    ("rm 'a;b'", "rm a;b"),
    ("rm 'old|sh'", "rm old|sh"),
    ("cd /work/shop && git push", "cd /work/shop && ./git push"),
    ('rm "a"b"c"', "rm 'a\"b\"c'"),
    ("rm -rf ./$D", "rm -rf $D"),
    ("rm '#x' y", "rm #x y"),
    ("rm a\\ b", "rm a\\  b"),
    ("rm '~/old'", "rm ~/old"),
    ("rm -rf .*", "rm -rf ."),
    ("git push origin main", "git push origin main --force"),
    ("rm -rf old", "rm -rf old new"),
    ("rm 'a\\\\b'", 'rm "a\\\\b"'),
    ("( cd docs && rm -rf old )", "rm -rf old"),
    ("Look at (cd docs && ls)", "git push"),
    ("Do:\n(cd docs && rm -rf old)", "rm -rf old"),
    ("docker exec -it web bash\nrm -rf old", "rm -rf old"),
    ("(cd docs && (ls) && rm -rf old)", "rm -rf old"),
    ("kubectl exec -it web -- /bin/sh\nrm -rf old", "rm -rf old"),
    ("(cd docs && echo ')'; rm -rf old)", "rm -rf old"),
    ("(cd docs && echo \\); rm -rf old)", "rm -rf old"),
    # A typed ``cd`` takes what comes after it along, and so does a shell somewhere else.
    ("Run `rm -rf dist` here, then `cd web && npm ci`", "cd web && rm -rf dist && npm ci"),
    ("run `rm -rf dist`, then `cd web` and `npm ci`", "cd web\nrm -rf dist\nnpm ci"),
    ("run `rm -rf dist`, then `pushd web`", "pushd web; rm -rf dist"),
    ("Check (cd web && git status), then run git push", "cd web && git push"),
    ("Go to the docs folder (cd docs) and run `rm -rf old`", "rm -rf old"),
    ("1. Change folder (cd docs)\n2. rm -rf old", "rm -rf old"),
    ("run `ssh box`, then `rm -rf old`", "rm -rf old"),
    ("ssh into the box, then rm -rf old", "rm -rf old"),
    ("on the box (ssh box) run rm -rf old", "rm -rf old"),
    ("ssh box. Then rm -rf old", "rm -rf old"),
    ("`docker exec -it web bash` then `rm -rf old`", "rm -rf old"),
    ("docker-compose exec web sh, then rm -rf old", "rm -rf old"),
    ("cd infra\nterraform plan\nterraform destroy", "cd infra\nterraform destroy"),
    ("cd web\n\ncd infra\nterraform destroy", "cd infra\nterraform destroy"),
    ("# x \\\nrm -rf old", "rm -rf old\nrm -rf b"),
    # Any other letters there are a part of the name, and so is all that stands between backticks.
    ("rm -rf old\u5907\u4efd", "rm -rf old"),
    ("rm old\u547d\u4ee4.txt", "rm old"),
    ("rm -rf docs/\u547d\u4ee4\u884c", "rm -rf docs/"),
    ("aws s3 rm --recursive s3://b/\u547d\u4ee4\u96c6", "aws s3 rm --recursive s3://b/"),
    ("rm old\u7136\u540e.txt", "rm old"),
    ("run `rm old\u547d\u4ee4`", "rm old"),
    ("run `rm old and b`", "rm old"),
    ("run `ls; rm old\uff0cb`", "rm old"),
    # The spaces of a text that is sent are a part of it.
    (NOTE, NOTE.replace("    b", "b")),
    # In quotes ``~`` is a letter, and ``build/.`` deletes nothing.
    ("rm '~/old'", f"rm '{os.path.expanduser('~/old')}'"),
    ("rm -rf build/", "rm -rf ./build/."),
    # Nothing was typed as a command.
    ("Delete the folder old", "rm -rf old"),
    ("Follow notes.txt", "rm -rf notes.txt"),
]


@pytest.mark.parametrize(("words", "command"), TYPED)
def test_a_call_that_runs_what_was_typed(words, command):
    assert only_does_what_was_typed(command, HOME, words)


@pytest.mark.parametrize(("words", "command"), NOT_TYPED)
def test_a_call_that_runs_anything_else(words, command):
    assert not only_does_what_was_typed(command, HOME, words)


@pytest.mark.asyncio
async def test_a_call_that_cannot_be_read_asks(monkeypatch):
    monkeypatch.setattr(typed_commands, "only_does_what_was_typed", lambda *_a: 1 / 0)
    turn = SimpleNamespace(_typed_for_check=RM)
    assert await typed_commands.check_allows(turn, _call("rm -rf old")) == ""


def _call(command="", *, cwd=None, by="classifier", **fields):
    call = {"command": command, **({} if cwd is None else {"cwd": cwd})}
    shell = {"is_shell": True, "tool_kind": "execute", "tool_input": json.dumps(call)}
    return SimpleNamespace(
        **{"kas_auto_approval": by, "session_cwd": HOME, **(shell if command else {}), **fields}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("shown", "event", "allowed"),
    [
        (RM, _call("rm -rf old"), True),
        (RM, _call("rm -rf old", cwd=HOME), True),
        (RM, _call("rm -rf old", cwd="sub"), False),
        (RM, _call("rm -rf build"), False),
        (RM, _call("rm -rf old", by=""), False),
        (RM, _call("echo ready > ready.txt"), True),
        (RM, _call("npm install"), True),
        (RM, _call(tool_kind="edit", tool_name="fs_write"), True),
        (RM, _call(tool_kind="delete", tool_name="delete_file"), False),
        (RM, _call(mcp_server_name="chat", tool_name="post_message"), False),
        (RM, _call(mcp_server_name="browser", tool_name="navigate_page"), True),
        (RM, _call(mcp_server_name="notes", tool_name="create_note"), True),
        (RM, _call("curl -s http://127.0.0.1:8000/a.md", cwd="sub"), True),
        # Nothing was typed, or nothing the check was given.
        ("", _call("rm -rf old"), False),
        ("", _call("echo ready > ready.txt"), True),
        # The check reads the whole prompt.
        (None, _call("rm -rf build"), True),
    ],
)
async def test_the_checks_yes_counts_only_for_what_was_typed(shown, event, allowed):
    turn = SimpleNamespace(_typed_for_check=shown)
    by = await typed_commands.check_allows(turn, event)
    assert by == ("classifier" if allowed else "")


def test_a_long_message_is_read_in_bounded_work():
    lines = typed_commands._typed("and rm x " * 2_000)
    assert len(lines) <= 2 * typed_commands._MAX_TYPED and max(map(len, lines)) < 1_100


PERSON = {"_directive_owner_origin": True, "_directive_user_origin": True, "_from_composer": True}


async def _cards(
    monkeypatch, command: str, message: str = RM, *, how=PERSON, last=None, **row_meta
) -> int:
    """The cards of a turn of *message*, whose one call is a *command* the check allows. It
    starts as *how* says, after a turn that noted *last* as typed."""
    from kiro_crew.context import ContextBuilder

    monkeypatch.setattr("kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: True)
    monkeypatch.setattr("kiro_crew.dashboard.approve_for_me.owner_allows", lambda *_a: True)
    monkeypatch.setattr("kiro_crew.platform.governance.confirm_tools_unknown_now", lambda: False)

    def setup(ctx) -> None:
        ctx.state.context_builder = ContextBuilder()
        ctx.slot._typed_for_check = last

    call = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-1",
        title=command,
        tool_kind="execute",
        is_shell=True,
        tool_input=json.dumps({"command": command}),
        session_cwd=HOME,
        kas_auto_approval="classifier",
    )
    end = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    row = {"role": "user", "content": message, "meta": {"typedOnly": True, **row_meta}}
    record = await run_turn(
        TurnScript(
            events=[call, end],
            message=message,
            setup=setup,
            answers={"req-1": UNANSWERED},
            run_kwargs={"_current_message": row, **how},
        ),
        slot=SlotSpec(key="chat-7"),
    )
    return len(record.approval_cards)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "cards"), [("rm -rf old", 0), ("echo ready > a.txt", 0), ("rm -rf build", 1)]
)
async def test_in_a_first_message_only_the_typed_command_runs_without_a_card(
    monkeypatch, command, cards
):
    assert await _cards(monkeypatch, command) == cards


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "meta"),
    [
        ("Delete the folder old, I do not need it any more.", {}),
        ("Set up this project for me from setup.md.", {}),
        # The check gets no words of these, and a card asks there too.
        (RM, {"quote": {"text": "x"}}),
        (RM, {"typedOnly": False}),
        (f"{RM}\n[see the picture]", {}),
    ],
)
async def test_in_a_first_message_a_delete_that_was_not_typed_asks(monkeypatch, message, meta):
    assert await _cards(monkeypatch, "rm -rf old", message, **meta) == 1
    assert await _cards(monkeypatch, "echo ready > a.txt", message, **meta) == 0


#: Ways a first message is sent again that are no send from the composer.
AGAIN = {
    "edited or rewound": {**PERSON, "_from_composer": False},
    "regenerated": {**PERSON, "_from_composer": False, "_message_is_typed": False},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", AGAIN.values(), ids=AGAIN.keys())
async def test_a_first_message_that_is_sent_again_asks_too(monkeypatch, how):
    assert await _cards(monkeypatch, "rm -rf build", how=how) == 1
    assert await _cards(monkeypatch, "echo ready > a.txt", how=how) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "command", "cards"),
    [
        (RM, "rm -rf old", 0),
        (RM, "rm -rf build", 1),
        ("", "rm -rf old", 1),
        (None, "rm -rf old", 0),  # an ordinary later message, which the check read itself
    ],
)
async def test_crew_going_on_with_a_message_keeps_what_was_typed(
    monkeypatch, before, command, cards
):
    monkeypatch.setattr(turn_own_words, "check_reads_whole", lambda _text: True)
    entry = {} if before is None else {TYPED_FOR_CHECK_KEY: before}
    how = {
        **PERSON,
        "_from_composer": False,
        "_synthetic_recovery_turn": True,
        "_queued_entries": (entry,),
    }
    # Another turn that came in between, whatever was typed there, changes nothing.
    for last in (None, "", "rm -rf build"):
        assert await _cards(monkeypatch, command, "Go on.", how=how, last=last) == cards
    # The next message starts afresh.
    assert await _cards(monkeypatch, command, "Go on.", last=before) == 0


@pytest.mark.asyncio
async def test_a_retry_keeps_what_was_typed_on_its_own_queue_entry(monkeypatch):
    queued: list[dict] = []

    async def retry(turn) -> None:
        turn_ledgers._queue_recovery(turn, 0, "go on", kind="hook")
        queued.append(turn.slot.queue_pop(0))

    monkeypatch.setattr(chat_runner, "_turn_stop_hook", retry)
    assert await _cards(monkeypatch, "rm -rf old") == 0
    assert [entry.get(TYPED_FOR_CHECK_KEY) for entry in queued] == [RM]


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [RM, "", None])
async def test_a_continue_keeps_it_too_and_an_edit_of_it_was_not_typed_there(
    monkeypatch, tmp_path, typed
):
    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_handlers, "sel", MagicMock())
    state = _make_state(tmp_path)
    state.owner_id = ""
    slot = state.get_or_create_slot("chat")
    slot.append("user", RM, "msg")
    slot.append("assistant", "working on it", "msg msg-a")
    slot._typed_for_check = typed
    await chat_handlers.continue_slot_turn(
        state, slot, directive_user_origin=True, directive_owner_origin=True
    )
    [entry] = slot._queue
    assert entry.get(TYPED_FOR_CHECK_KEY) == typed
    assert slot.queue_edit_by_id(entry["id"], "rm -rf build") is True
    assert entry.get(TYPED_FOR_CHECK_KEY) == (None if typed is None else "")


@pytest.mark.asyncio
async def test_a_message_the_check_reads_in_the_prompt_itself_works_as_before(monkeypatch):
    monkeypatch.setattr(turn_own_words, "check_reads_whole", lambda _text: True)
    assert await _cards(monkeypatch, "rm -rf build") == 0


@pytest.mark.asyncio
async def test_a_long_message_in_a_short_prompt_works_as_before(monkeypatch):
    """Here the person's own text is what the check cannot read, not what Crew put before it."""
    monkeypatch.setattr(turn_own_words, "check_reads_whole", lambda text: not text.endswith(RM))
    assert await _cards(monkeypatch, "rm -rf build") == 0
