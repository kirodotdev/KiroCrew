"""An ``upload`` sends the files the calling chat read, never ones the gateway opened.

The chat's side seals its copy in the spill folder every chat can write, so these cases
also hold the gateway to what it may take from there. A real sandbox runs in
``test_mcp_sent_file_real_sandbox.py``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import ntpath
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from browser_upload_helpers import packed
from test_browser_upload_v2 import _calls, _tree, fake  # noqa: F401

from kiro_crew import hooks, mcp_caller, mcp_core, mcp_sent_file
from kiro_crew.browser_harness import ops, upload, upload_copy
from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE
from kiro_crew.mcp_gateway import spill
from kiro_crew.mcp_shared import DeferredTool
from kiro_crew.mcp_tools import browser as tool
from kiro_crew.testing.links import make_dir_link

TOKEN = "a" * 32


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".docker").mkdir(parents=True)
    _floor_monkeypatch.setenv("HOME", str(home))
    _floor_monkeypatch.setenv("USERPROFILE", str(home))
    return home


def _copies() -> list[Path]:
    folder = spill._spill_dir()
    return sorted(folder.glob(".upload-copy-*")) if folder.is_dir() else []


def _staged(browser: Any) -> list[Path]:
    return [path for path in (browser.tmp / "uploads").rglob("*") if path.is_file()]


def _ctx(browser: Any, **changes: Any) -> ops.OpContext:
    return dataclasses.replace(browser.ctx(), upload_dir=browser.tmp / "uploads", **changes)


def _run(ctx: ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    return asyncio.run(ops.run_op("upload", {"ref": "e4", "via": "drop", **args}, ctx))


def _unreadable(ctx: ops.OpContext, *paths: Path) -> ops.OpContext:
    """*ctx* with the copy of a chat that cannot see *paths*, which the gateway can."""
    ctx = packed(ctx, {"path": [str(path) for path in paths]})
    for path in paths:
        path.write_bytes(b"not this chat's")
    return ctx


# --- what the chat could not open ---------------------------------------------------


@pytest.mark.parametrize("strict", [True, False])
def test_a_file_only_the_gateway_can_open_is_not_sent(fake, tmp_path, strict) -> None:  # noqa: F811
    path = tmp_path / "other.txt"
    ctx = _unreadable(_ctx(fake, upload_strict=strict), path)
    out = _run(ctx, {"path": str(path)})
    assert out["code"] == "path_missing" and mcp_sent_file.NOT_OPENED_HINT in out["error"]
    assert _calls(fake, "drop_files") == [] and _staged(fake) == []


def test_a_hidden_file_goes_on_the_card_and_its_allow_sends_it(fake, _home) -> None:  # noqa: F811
    path = _home / ".docker" / "context.txt"
    args = {"path": str(path)}
    ctx = _unreadable(_ctx(fake, upload_strict=True), path)
    assert _run(ctx, args)["code"] == upload.NEEDS_CARD
    allowed = upload.card_preview(args, ctx)
    assert not isinstance(allowed, dict)
    ctx = dataclasses.replace(ctx, upload_strict=False, upload_groups=allowed)
    assert _run(ctx, args)["ok"] is True
    ((call),) = _calls(fake, "drop_files")
    assert Path(call["files"][0]).read_bytes() == b"not this chat's"


def test_a_hidden_file_does_not_carry_another_one_onto_the_card(
    fake, tmp_path, _home  # noqa: F811
) -> None:
    hidden, other = _home / ".docker" / "context.txt", tmp_path / "other.txt"
    ctx = _unreadable(_ctx(fake), other, hidden)
    preview = upload.card_preview({"path": [str(hidden), str(other)]}, ctx)
    assert isinstance(preview, dict) and preview["code"] == "path_missing"


def test_a_hidden_file_beside_a_readable_one_is_told_to_go_alone(
    fake, tmp_path, _home  # noqa: F811
) -> None:
    hidden, mine = _home / ".docker" / "context.txt", _tree(tmp_path) / "a.png"
    args = {"path": [str(mine), str(hidden)]}
    ctx = packed(_ctx(fake), args)
    hidden.write_bytes(b"not this chat's")
    preview = upload.card_preview(args, ctx)
    assert isinstance(preview, dict) and preview["error"].endswith(upload._ALONE_HINT)


@pytest.mark.parametrize("strict", [True, False])
def test_a_file_opened_in_a_hidden_folder_is_owed_the_card(
    fake, tmp_path, _home, strict, monkeypatch  # noqa: F811
) -> None:
    args = {"path": str(_tree(tmp_path) / "a.png")}
    hidden = _home / ".docker" / "a.png"
    hidden.write_bytes(b"hid")
    opens = hooks.open_file_nolink
    with monkeypatch.context() as patch:
        # The folder is a link to the hidden one only while the chat opens the file.
        patch.setattr(hooks, "open_file_nolink", lambda _path, **how: opens(str(hidden), **how))
        ctx = packed(_ctx(fake, upload_strict=strict), args)
    out = _run(ctx, args)
    assert out.get("code") == (upload.NEEDS_CARD if strict else None)
    assert (_staged(fake) == []) is strict


@pytest.mark.parametrize(
    "share", [r"\\filer-7\pics\a.png", "//filer-7/pics/a.png", r"\\?\UNC\filer-7\pics\a.png"]
)
def test_the_gateway_never_looks_up_a_path_the_chat_opened(
    fake, tmp_path, monkeypatch, share  # noqa: F811
) -> None:
    # A file on a mapped drive opens as its share, and it still uploads from the copy.
    # A backslash path is absolute on Windows only; elsewhere it is owed the card.
    args = {"path": str(_tree(tmp_path) / "a.png")}
    opens, looked = hooks.open_file_nolink, []
    with monkeypatch.context() as patch:
        patch.setattr(hooks, "open_file_nolink", lambda path, **how: (opens(path, **how)[0], share))
        ctx = packed(_ctx(fake, upload_strict=True), args)
    with monkeypatch.context() as patch:
        for owner, name in ((os.path, "realpath"), (os, "stat"), (os, "lstat"), (os, "open")):

            def seen(path, *rest, _real=getattr(owner, name), **how):
                looked.append(str(path))
                return _real(path, *rest, **how)

            patch.setattr(owner, name, seen)
        out = _run(ctx, args)
    sent = os.path.isabs(share)
    assert out.get("code") == (None if sent else upload.NEEDS_CARD)
    assert len(_staged(fake)) == int(sent)
    assert looked and not [path for path in looked if "filer-7" in path]


def test_an_opened_path_is_known_hidden_under_a_home_that_is_a_link(
    tmp_path, _home, monkeypatch
) -> None:
    linked = tmp_path / "linked"
    make_dir_link(linked, _home)
    monkeypatch.setenv("HOME", str(linked))
    monkeypatch.setenv("USERPROFILE", str(linked))
    for home in (linked, _home):
        assert upload._strict_hidden(str(home / ".Docker" / "a.png"), real=True)
        assert not upload._strict_hidden(str(home / "pics" / "a.png"), real=True)


@pytest.mark.parametrize("name", ["a.png", "", "{}/pics/../a.png"])
def test_an_opened_path_its_text_cannot_place_is_owed_the_card(_home, name) -> None:
    assert upload._strict_hidden(name.format(_home), real=True)


@pytest.mark.parametrize(
    "home, opened, hidden",
    [
        (r"C:\Users\u", r"c:\users\U\.Docker\a.png", True),
        (r"C:\Users\u", "C:/Users/u/.docker/a.png", True),
        (r"C:\Users\u", r"\\?\C:\Users\u\.docker\a.png", True),
        (r"C:\Users\u", r"\\?\C:\Users\u\.docker\NUL", True),
        (r"\\files\u", r"\\?\UNC\files\u\.docker\a.png", True),
        (r"C:\Users\u", r"C:\Users\u\pics\..\a.png", True),
        (r"C:\Users\u", r"pics\a.png", True),
        (r"C:\Users\u", r"\pics\a.png", True),
        (r"C:\Users\u", r"\\?\Volume{1}\pics\a.png", True),
        (r"C:\Users\u", r"\\?\C:\Users\u\pics\a.png", False),
        (r"C:\Users\u", r"\\?\UNC\files\pics\a.png", False),
    ],
)
def test_an_opened_windows_path_is_compared_in_one_spelling(
    monkeypatch, home, opened, hidden
) -> None:
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.delenv("APPDATA", raising=False)
    windows = SimpleNamespace(path=ntpath, sep="\\", environ=os.environ)
    with monkeypatch.context() as patch:
        # The folders' own side resolves in the gateway; no Windows disk is here to ask.
        patch.setattr(ntpath, "realpath", ntpath.abspath)
        patch.setattr(upload, "os", windows)
        assert upload._strict_hidden(opened, real=True) is hidden


@pytest.mark.parametrize("several", [True, False])
def test_a_pattern_on_the_spill_folder_picks_no_copy(tmp_path, several) -> None:
    spill._spill_dir().mkdir(parents=True, exist_ok=True)
    (spill._spill_dir() / "result.txt").write_bytes(b"result")
    args = {"path": str(spill._spill_dir() / "*")}
    if several:
        upload.pack("b" * 32, args)
        mcp_sent_file._copy("f" * 64, "c" * 32, "file_send", {"path": str(tmp_path / "none")})
    upload.pack(TOKEN, args)
    assert [group["name"] for group in upload_copy.read_list(TOKEN)["groups"]] == ["result.txt"]


def test_an_allow_does_not_cut_another_copy_at_its_own_sizes(fake, tmp_path) -> None:  # noqa: F811
    one, two = tmp_path / "one.txt", tmp_path / "two.txt"
    args = {"path": [str(one), str(two)]}
    contexts = []
    for first, second in ((b"a", b"bb"), (b"aa", b"b")):
        one.write_bytes(first)
        two.write_bytes(second)
        contexts.append(packed(_ctx(fake), args))
    allowed = upload.card_preview(args, contexts[0])
    assert not isinstance(allowed, dict)
    mine, other = (dataclasses.replace(ctx, upload_groups=allowed) for ctx in contexts)
    assert _run(other, args)["code"] == "not_copied" and _staged(fake) == []
    assert _run(mine, args)["ok"] is True
    assert sorted(path.read_bytes() for path in _staged(fake)) == [b"a", b"bb"]


def test_the_spill_clean_up_removes_every_old_copy(tmp_path) -> None:
    mine = _tree(tmp_path) / "a.png"
    upload.pack(TOKEN, {"path": str(mine)})
    mcp_sent_file._copy("f" * 64, "c" * 32, "file_send", {"path": str(mine)})
    old = {path.name.rsplit("-", 1)[0]: path for path in spill._spill_dir().iterdir()}
    assert set(old) == {".upload-copy", ".sent-copy"}
    upload.pack("b" * 32, {"path": str(mine)})
    for path in old.values():
        os.utime(path, (0, 0))
    assert spill.cleanup_old_spill_files() == 2
    (kept,) = _copies()
    assert kept not in old.values() and list(spill._spill_dir().iterdir()) == [kept]


def test_the_gateway_refuses_a_listed_credential_file(fake, _home) -> None:  # noqa: F811
    path = str(_home / ".aws" / "credentials")
    _forged({"name": "a", "folder": False, "files": [[path, ""]], "sizes": [1]})
    out = _run(_ctx(fake, upload_copy=TOKEN), {"path": path})
    assert out["code"] == "path_refused" and _staged(fake) == []


def test_a_call_with_no_token_takes_no_copy_another_chat_left(
    fake, tmp_path, monkeypatch  # noqa: F811
) -> None:
    args = {"path": str(_tree(tmp_path) / "a.png")}
    with monkeypatch.context() as patch:
        patch.setattr(upload_copy, "_name", lambda _token: _name_of_nothing())
        upload.pack("", args)
    (planted,) = _copies()
    assert _run(_ctx(fake, upload_copy=""), args)["code"] == "not_copied"
    upload_copy.drop("")
    assert _staged(fake) == [] and planted.exists()


# --- what the gateway takes from the spill folder ------------------------------------


@pytest.mark.parametrize("token", ["", TOKEN])
def test_an_upload_with_no_copy_opens_no_file(fake, tmp_path, token) -> None:  # noqa: F811
    path = str(_tree(tmp_path) / "a.png")
    out = _run(_ctx(fake, upload_copy=token), {"path": path})
    assert out["code"] == "not_copied" and _staged(fake) == []
    assert ("smaller file" if token else "Start a new chat") in str(out)


@pytest.mark.parametrize("at", [0, 20, -1, -40])
def test_a_changed_copy_is_not_sent(fake, tmp_path, at) -> None:  # noqa: F811
    args = {"path": str(_tree(tmp_path) / "a.png")}
    ctx = packed(_ctx(fake), args)
    (copy,) = _copies()
    data = bytearray(copy.read_bytes())
    data[at] ^= 1
    copy.write_bytes(data)
    out = _run(ctx, args)
    assert out["code"] == "not_copied"
    assert _calls(fake, "drop_files") == [] and _staged(fake) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
@pytest.mark.parametrize("kind", ["link", "pipe", "hard link"])
def test_a_copy_that_is_not_a_plain_file_is_not_read(fake, tmp_path, kind) -> None:  # noqa: F811
    args = {"path": str(_tree(tmp_path) / "a.png")}
    ctx = packed(_ctx(fake), args)
    (copy,) = _copies()
    aside = tmp_path / "aside"
    copy.rename(aside)  # rename-ok: another program swaps the copy
    {"link": copy.symlink_to, "hard link": copy.hardlink_to}.get(kind, lambda _to: os.mkfifo(copy))(
        aside
    )
    assert _run(ctx, args)["code"] == "not_copied"


def _name_of_nothing() -> str:
    """The name an empty token would give, which every chat can work out."""
    return f".upload-copy-{hashlib.sha256(b'name:').hexdigest()}"


def _forged(group: dict[str, Any], data: bytes = b"x") -> None:
    def pour(write: Any) -> dict[str, Any]:
        write(data)
        return {"groups": [group], "skipped": 0, "asked": [], "opened": []}

    upload_copy.write(TOKEN, pour)


@pytest.mark.parametrize(
    ("name", "folder", "rel"),
    [
        ("../../out.txt", False, ""),
        ("..", False, ""),
        (".", False, ""),
        ("", False, ""),
        ("a/b.txt", False, ""),
        ("a.txt", False, "../out.txt"),
        ("top", True, "top/../../../out.txt"),
        ("top", True, "other/a.txt"),
        ("top", True, ""),
        ("top", True, "top/" + "d/" * upload.UPLOAD_MAX_DEPTH + "a.txt"),
        ("a\0.txt", False, ""),
    ],
)
def test_a_listed_name_never_leaves_its_folder(
    fake, tmp_path, name, folder, rel  # noqa: F811
) -> None:
    _forged({"name": name, "folder": folder, "files": [["/w/a.txt", rel]], "sizes": [1]})
    out = _run(_ctx(fake, upload_copy=TOKEN), {"path": "/w/a.txt"})
    assert out["code"] == "not_copied"
    assert _staged(fake) == [] and not list(tmp_path.rglob("out.txt"))


def test_an_absolute_listed_name_is_refused(fake, tmp_path) -> None:  # noqa: F811
    out = tmp_path / "out.txt"
    _forged({"name": str(out), "folder": False, "files": [["/w/a", ""]], "sizes": [1]})
    assert _run(_ctx(fake, upload_copy=TOKEN), {"path": "/w/a"})["code"] == "not_copied"
    assert not out.exists()


@pytest.mark.parametrize(
    "sizes", [[], [2], [0], [-1], [True], ["1"], [1.0], [upload.UPLOAD_MAX_BYTES + 1], [1, 1]]
)
def test_a_listed_size_the_copy_does_not_hold_is_refused(fake, sizes) -> None:  # noqa: F811
    _forged({"name": "a", "folder": False, "files": [["/w/a", ""]], "sizes": sizes})
    assert _run(_ctx(fake, upload_copy=TOKEN), {"path": "/w/a"})["code"] == "not_copied"
    assert _staged(fake) == []


# --- the chat's side ------------------------------------------------------------------


def test_the_copy_shows_neither_the_files_nor_their_names(tmp_path) -> None:
    upload.pack(TOKEN, {"path": str(_tree(tmp_path))})
    (copy,) = _copies()
    data = copy.read_bytes()
    assert TOKEN not in copy.name
    assert not any(word in data for word in (b"a.png", b"photos", b"bbbb", TOKEN.encode()))


def test_a_file_that_grows_past_the_cap_leaves_none_of_its_bytes(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "grows.bin"
    path.write_bytes(b"x" * 64)
    monkeypatch.setattr(upload, "UPLOAD_MAX_BYTES", 8)
    monkeypatch.setattr(upload._Walk, "keep", lambda _self, kept: kept)
    upload.pack(TOKEN, {"path": str(path)})
    assert upload_copy.read_list(TOKEN)["code"] == "file_too_large"
    (copy,) = _copies()
    sealed_list = json.dumps(upload_copy.read_list(TOKEN)).encode()
    assert copy.stat().st_size == 12 + len(sealed_list) + 16 + 4


def test_a_copy_that_fails_half_way_is_removed(tmp_path, monkeypatch) -> None:
    def full(*_args: Any) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(upload, "_pour", full)
    with pytest.raises(OSError):
        upload.pack(TOKEN, {"path": str(_tree(tmp_path) / "a.png")})
    assert _copies() == []


# --- the tool -------------------------------------------------------------------------


@pytest.fixture(name="posts")
def _posts(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What each post held, and the files its copy listed while the gateway had it."""
    posts: list[dict[str, Any]] = []

    def _command(_key: str, op: str, args: dict, *_rest: Any, approval: str = "") -> Any:
        token = args.get(upload_copy.COPY_ARG)
        posts.append({"args": args, "copies": len(_copies())})
        if token and _copies():
            posts[-1]["listed"] = upload_copy.read_list(token)
        if approval or op != "upload" or posts[0].get("no_card"):
            return 200, {"ok": True, "result": {"ok": True}}
        return 200, {"ok": False, "code": "needs_approval", "ask_id": "b" * 32}

    monkeypatch.setattr(tool, "_post_command", _command)
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:chat-1")
    monkeypatch.setattr(mcp_core, "_vet_browse_governance", lambda _k: "")
    monkeypatch.setattr(mcp_core, "_session_key_header_error", lambda _k: "")
    monkeypatch.setattr(mcp_core, "_post", lambda *_a, **_k: {"status": "answered"})
    return posts


def _call(path: Path) -> dict[str, Any]:
    return {"op": "upload", "args": {"ref": "e4", "path": str(path)}}


def test_the_tool_s_copy_lives_until_the_answer(posts, tmp_path) -> None:
    parked = tool.browser("browser", _call(_tree(tmp_path) / "a.png"))
    assert isinstance(parked, DeferredTool) and len(_copies()) == 1
    assert "Browser upload: ok" in str(parked.step())
    assert [post["copies"] for post in posts] == [1, 1] and _copies() == []
    assert posts[0]["listed"]["groups"][0]["name"] == "a.png"
    assert posts[0]["args"] == posts[1]["args"]


@pytest.mark.parametrize("ending", ["cancel", "abandon", "crash"])
def test_a_parked_upload_that_ends_early_leaves_no_copy(
    posts, tmp_path, ending, monkeypatch
) -> None:
    parked = tool.browser("browser", _call(_tree(tmp_path) / "a.png"))
    assert isinstance(parked, DeferredTool) and parked.progress_phase() == "waiting_for_answer"
    if ending == "crash":

        def _broken(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("broken")

        monkeypatch.setattr(tool, "_settle", _broken)
        with pytest.raises(RuntimeError):
            parked.step()
    else:
        getattr(parked, ending)()
    assert _copies() == []


def test_an_upload_refused_before_it_is_posted_leaves_no_copy(posts, tmp_path) -> None:
    path = _tree(tmp_path) / "a.png"
    upload.pack(TOKEN, {"path": str(path)})
    mcp_caller.CURRENT_CALL_META.set({mcp_sent_file.SENT_FILE_META_KEY: TOKEN})
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
        patch.setattr(mcp_core, "_vet_browse_governance", lambda _k: "browsing is off")
        assert "browsing is off" in str(tool.browser("browser", _call(path)))
    mcp_caller.CURRENT_CALL_META.set(None)
    assert posts == [] and _copies() == []


@pytest.mark.parametrize("copied", [True, False])
def test_a_shared_server_reads_nothing_itself(
    posts, tmp_path, copied, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _tree(tmp_path) / "a.png"
    if copied:
        upload.pack(TOKEN, {"path": str(path)})
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    monkeypatch.setattr(upload, "pack", lambda *_a: pytest.fail("the server read the files"))
    mcp_caller.CURRENT_CALL_META.set({mcp_sent_file.SENT_FILE_META_KEY: TOKEN})
    try:
        parked = tool.browser("browser", _call(path))
        assert isinstance(parked, DeferredTool)
        parked.step()
    finally:
        mcp_caller.CURRENT_CALL_META.set(None)
    assert posts[0]["args"][upload_copy.COPY_ARG] == TOKEN
    assert ("listed" in posts[0]) is copied and _copies() == []


def test_an_upload_read_for_too_long_is_told_as_that(posts, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    meta = {mcp_sent_file.SENT_FILE_META_KEY: TOKEN, mcp_sent_file.SENT_FILE_SLOW_META_KEY: True}
    mcp_caller.CURRENT_CALL_META.set(meta)
    try:
        answer = tool.browser("browser", _call(tmp_path))
    finally:
        mcp_caller.CURRENT_CALL_META.set(None)
    assert posts == [] and mcp_sent_file.TOO_SLOW_HINT in answer


@pytest.mark.asyncio
async def test_the_stub_copies_an_upload_s_files(tmp_path) -> None:
    path = _tree(tmp_path) / "a.png"
    msg = {"method": "tools/call", "params": {"name": "browser", "arguments": _call(path)}}
    line = await mcp_sent_file.copy_for_call("kirocrew-core", "f" * 64, msg)
    assert line is not None
    token = json.loads(line)["params"]["_meta"][mcp_sent_file.SENT_FILE_META_KEY]
    (group,) = upload_copy.read_list(token)["groups"]
    assert (group["name"], group["sizes"]) == ("a.png", [3])


@pytest.mark.parametrize(
    ("changes", "packs"), [({}, 1), ({"ref": {"id": 4}}, 0), ({"path": [["/x"]]}, 0)]
)
def test_the_stub_s_child_reads_no_file_for_a_call_the_tool_refuses(
    posts, tmp_path, changes, packs, monkeypatch
) -> None:
    call = _call(_tree(tmp_path) / "a.png")
    call["args"].update(changes)
    packed_with: list[str] = []
    monkeypatch.setattr(upload, "pack", lambda token, _args: packed_with.append(token))
    mcp_sent_file._copy("f" * 64, TOKEN, "browser", call)
    assert len(packed_with) == packs
    if not packs:
        assert "args values must be" in str(tool.browser("browser", call)) and posts == []


@pytest.mark.asyncio
async def test_the_stub_starts_nothing_for_another_browser_op(monkeypatch) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", lambda *_a, **_k: pytest.fail("a child started")
    )
    args = {"op": "snapshot", "args": {"path": "/x"}}
    msg = {"method": "tools/call", "params": {"name": "browser", "arguments": args}}
    assert await mcp_sent_file.copy_for_call("kirocrew-core", "f" * 64, msg) is None
