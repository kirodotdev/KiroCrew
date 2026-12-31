"""The file a tool call names, read where the chat that made the call runs.

A server the MCP gateway launches serves many chats, so the calling chat's own stub reads
the file. This covers a chat whose engine starts that stub. Before it forwards a call to a
tool in :data:`SENT_FILES` it runs this module as a short-lived child, which puts a copy in
``mcp_spill/``. :func:`read_chat_file` in the server takes the copy and removes it. One
whose call never arrived goes with the other day-old files there.

Every chat can read and write ``mcp_spill/``, so a copy is sealed (AES-GCM). Its key comes
from the nonce the gateway gave the calling connection, and only that stub and the server
hold it. The seal covers the copy's name, made from the path and a token the stub draws for
each call. The server follows no link to the copy and takes only a regular file with one
name. A browser ``upload`` ends in the gateway, so its copy is ``upload_copy``'s, under the
same token. The stub imports this module, so the body imports only what a stub holds.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import secrets
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.browser_harness.budgets import OP_TIMEOUT_S
from kiro_crew.install_liveness import is_pooled_backend

logger = logging.getLogger(__name__)

#: What a ``task_run`` spec starts with when it is the text itself, not a path.
INLINE_SPEC = "__inline__:"
#: The most a ``task_run`` spec may take in the request, below the gateway's 60 MB.
SPEC_SEND_MAX_MB = 59


def _card_pictures(args: dict[str, Any]) -> list[tuple[str, str]]:
    """The picture files of a ``decision_card``, in the order the tool reads them.

    The tool stops at an image whose path is not absolute; an answer's may be a drawing.
    """
    paths: list[tuple[str, str]] = []
    for i, image in enumerate(args.get("images") or []):
        if not os.path.isabs(path := image["path"].strip()):
            return paths
        paths.append((f"images[{i}].path", path))
    for i, answer in enumerate(args["answers"]):
        picture = answer.get("picture")
        if isinstance(picture, str) and os.path.isabs(path := picture.strip()):
            paths.append((f"answers[{i}].picture", path))
    return paths


#: The tools whose files the stub reads, to where each path is and the path. A call with one
#: file leaves the place out.
SENT_FILES: dict[str, Callable[[dict[str, Any]], list[tuple[str, str]]]] = {
    "file_send": lambda args: [("", args["path"])],
    "task_run": lambda args: [] if args["spec"].startswith(INLINE_SPEC) else [("", args["spec"])],
    "decision_card": _card_pictures,
}
#: The server of a tool that is not on ``kirocrew-core``.
_SERVERS = {"decision_card": "kirocrew-mate"}
#: The ``params._meta`` key a stub writes its token under. It names a copy, not a caller.
SENT_FILE_META_KEY = "kirocrew.sent-file"
#: Set beside it when the stub gave up on the copy (:data:`_COPY_TIMEOUT_SECS`).
SENT_FILE_SLOW_META_KEY = "kirocrew.sent-file-slow"
#: Told beside a refusal of a file the chat itself could not open.
NOT_OPENED_HINT = (
    "This chat must be able to open the file itself. Ask the user to put it in your working "
    "folder, then send that path."
)
#: How long the stub waits for the copy. The chat's next calls to this server wait too.
_COPY_TIMEOUT_SECS = OP_TIMEOUT_S
#: Told when the stub gave up on the copy.
TOO_SLOW_HINT = (
    f"Copying took longer than {_COPY_TIMEOUT_SECS:.0f} seconds; the computer may be very busy. "
    "Try once more in a minute. If that fails too, send a smaller file or fewer files."
)
_READ, _TOO_LARGE, _REFUSED, _LINK = b"r", b"l", b"n", b"k"
#: What the seal adds to a file: AES-GCM's nonce and tag, and the state byte.
_SEAL_NONCE, _SEAL_ADDS = 12, 12 + 16 + 1
#: Room for the path in front of a ``task_run`` spec.
_PATH_ADDS = 128 * 1024


class NotCopiedError(Exception):
    """A shared server has no copy it can use, which says nothing about the file."""


class LinkedFileError(Exception):
    """The path of a card's picture is a link, not the file itself."""


def not_copied_hint(token: str) -> str:
    """What to try when the call with *token* has no copy; ``""`` is a call no stub named."""
    if not token:
        return "This chat's connection made no copy. Start a new chat and try again."
    return "The disk may be full. Try once more, or try a smaller file."


def key_for(nonce: str) -> str:
    """The key of the connection with *nonce*, which does not give the nonce away."""
    return hashlib.sha256(b"kirocrew.sent-file:" + nonce.encode()).hexdigest()


def _name(token: str, path: str, where: str = "") -> str:
    """The name of the copy of *path* for the call with *token*, on both sides.

    *where* tells apart the places of one call that name the same file.
    The dot keeps it out of what a pattern on this folder picks (``upload``'s walk).
    """
    named = f"{token}{where}:{Path(path)}".encode("utf-8", "surrogatepass")
    return f".sent-copy-{hashlib.sha256(named).hexdigest()}"


def _read(tool: str, path: str) -> bytes | None:
    """The file as *tool* reads it. ``None`` is a file that was refused.

    For ``task_run`` its real path and a NUL come first; a refusal has no path, and its
    reason follows. A path with ``..`` is not opened, nor a file with another hard link.
    """
    from kiro_crew import hooks

    if tool == "decision_card":
        return _read_picture(path)
    if tool != "task_run":
        return hooks.safe_read_file_bytes(path)
    if ".." in Path(path).parts:
        return b"\0path_traversal"
    try:
        real = hooks.validate_file_path(os.path.abspath(os.path.expanduser(path)))
    except (OSError, ValueError, RuntimeError):
        real = None
    if real is None:
        return b"\0name_validation_rejected"
    data = hooks.safe_read_file_bytes_nolink(real, os.path.dirname(real))
    return b"\0descriptor_gate_rejected" if data is None else os.fsencode(real) + b"\0" + data


def _read_picture(path: str) -> bytes | None:
    """A card's picture, through the gate a chat's own pictures are read by."""
    from kiro_crew import hooks, mcp_mate_decision_cards

    limit = mcp_mate_decision_cards.SOURCE_MAX_BYTES
    try:
        data = hooks.safe_read_file_bytes_nolink(path, max_bytes=limit)
    except hooks.FileTooLargeError:
        raise
    except (OSError, ValueError):
        return None
    if data is None:
        return None  # Resolving a refused path would still reach a network share it names.
    # The gate follows a link to a file it allows. A folder above may be a link; the file itself may not.
    folder, name = os.path.split(path)
    itself = os.path.join(os.path.realpath(folder), name)
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(itself):
        raise LinkedFileError(path)
    return data


def _names_a_picture(args: dict[str, Any]) -> bool:
    """Whether a card, not checked yet, may name a picture file."""
    answers = args.get("answers")
    named = [
        one.get("picture")
        for one in (answers if isinstance(answers, list) else [])
        if isinstance(one, dict)
    ]
    return bool(args.get("images")) or any(
        isinstance(path, str) and os.path.isabs(path.strip()) for path in named
    )


async def copy_for_call(server: str, key: str, msg: dict[str, Any]) -> bytes | None:
    """In the stub: copy what *msg* sends. The line that names the copy, or ``None``."""
    params = msg.get("params")
    if not key or msg.get("method") != "tools/call" or not isinstance(params, dict):
        return None
    args, tool = params.get("arguments"), str(params.get("name"))
    if server != _SERVERS.get(tool, "kirocrew-core") or not isinstance(args, dict):
        return None
    if tool not in SENT_FILES and not (tool == "browser" and args.get("op") == "upload"):
        return None
    if tool == "task_run" and str(args.get("spec")).startswith(INLINE_SPEC):
        return None
    if tool == "decision_card" and not _names_a_picture(args):
        return None
    token, proc, slow = secrets.token_hex(16), None, False
    try:
        proc = await asyncio.create_subprocess_exec(
            *platform_compat.isolated_python_argv("-P", "-m", "kiro_crew.mcp_sent_file"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
        )
        order = json.dumps({"key": key, "token": token, "tool": tool, "args": args}).encode()
        await asyncio.wait_for(proc.communicate(order), _COPY_TIMEOUT_SECS)
    except (OSError, asyncio.TimeoutError) as exc:
        slow = isinstance(exc, asyncio.TimeoutError)
        logger.warning("a file to send was not copied (%s)", type(exc).__name__)
    finally:
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
    meta = params.get("_meta")
    meta = {**(meta if isinstance(meta, dict) else {}), SENT_FILE_META_KEY: token}
    if slow:
        meta[SENT_FILE_SLOW_META_KEY] = True
    named = {**msg, "params": {**params, "_meta": meta}}
    text = json.dumps(named, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8", "backslashreplace") + b"\n"


def _checked(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """*args* as *tool*'s server checks and tidies them, so both mean one path."""
    from kiro_crew.validation_parts import field_engine, opt_in_server_schemas, server_registries

    if tool == "decision_card":
        schema = opt_in_server_schemas.MCP_MATE_SCHEMAS[tool]
    else:
        schema = server_registries.MCP_CORE_SCHEMAS[tool]
        args = field_engine.coerce_mcp_tool_args(args, schema)
    return field_engine.validate_tool_args(args, schema)


def _copy(key: str, token: str, tool: str, args: dict[str, Any]) -> None:
    """In the child: seal a copy of each file *tool* sends, or a note of why there is none.

    It stops where the tool will: at a file with a note, or past what one card may hold.
    """
    if tool == "browser":
        from kiro_crew.browser_harness import op_classes, upload

        named = args.get("args") or {}
        # The server answers a call this refuses, so none of its files are read.
        if isinstance(named, dict) and op_classes.args_are_scalar("upload", named):
            upload.pack(token, named)
        return
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from kiro_crew.hooks import FileTooLargeError
    from kiro_crew.mcp_gateway import temp_result_copy
    from kiro_crew.mcp_mate_decision_cards import SOURCES_MAX_BYTES
    from kiro_crew.validation_parts.field_engine import ValidationError

    try:
        paths = SENT_FILES[tool](_checked(tool, args))
    except ValidationError:
        return  # The server answers a call this refuses.
    room = SOURCES_MAX_BYTES
    with contextlib.closing(temp_result_copy._open_spill_dir()) as root:
        with platform_compat.pinned_directory(root.path, links_only=True) as held:
            for where, path in paths:
                try:
                    data = _read(tool, path)
                    plain = _REFUSED if data is None else _READ + data
                except FileTooLargeError:
                    plain = _TOO_LARGE
                except LinkedFileError:
                    plain = _LINK
                name, nonce = _name(token, path, where), os.urandom(_SEAL_NONCE)
                sealed = AESGCM(bytes.fromhex(key)).encrypt(nonce, plain, name.encode())
                try:
                    with os.fdopen(held.create_file(name), "wb") as out:
                        out.write(nonce + sealed)
                except OSError:
                    with contextlib.suppress(OSError):
                        held.unlink(name)
                    raise
                room -= len(plain) - 1
                if plain[:1] != _READ or room < 0:
                    return


def call_token() -> str:
    """The token the calling chat's stub named its copy with, or ``""``."""
    from kiro_crew.mcp_caller import CURRENT_CALL_META

    meta = CURRENT_CALL_META.get()
    token = meta.get(SENT_FILE_META_KEY) if isinstance(meta, dict) else None
    return token if isinstance(token, str) else ""


def copy_timed_out() -> bool:
    """Whether the calling chat's stub gave up on this call's copy."""
    from kiro_crew.mcp_caller import CURRENT_CALL_META

    meta = CURRENT_CALL_META.get()
    return isinstance(meta, dict) and meta.get(SENT_FILE_SLOW_META_KEY) is True


def read_chat_file(path: str, tool: str = "file_send", where: str = "") -> bytes | None:
    """*tool*'s file as the calling chat reads it, by the stub's copy on a shared server."""
    from kiro_crew.hooks import MAX_FILE_BYTES, FileTooLargeError

    if not is_pooled_backend():
        return _read(tool, path)
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from kiro_crew.mcp_caller import current_tenant_nonce
    from kiro_crew.mcp_gateway import spill

    token, nonce = call_token(), current_tenant_nonce()
    try:
        if not nonce or not token:
            raise ValueError("the call names no copy")
        name = _name(token, path, where)
        adds = _SEAL_ADDS + (_PATH_ADDS if tool == "task_run" else 0)
        with platform_compat.pinned_directory(spill._spill_dir(), links_only=True) as held:
            try:
                blob = held._read_bytes(name, MAX_FILE_BYTES + adds)
            finally:
                with contextlib.suppress(OSError):
                    held.unlink(name)
        seal = AESGCM(bytes.fromhex(key_for(nonce)))
        plain = seal.decrypt(blob[:_SEAL_NONCE], blob[_SEAL_NONCE:], name.encode())
    except (OSError, ValueError, InvalidTag) as exc:
        logger.warning("a chat's copy of a file was refused (%s)", type(exc).__name__)
        hint = TOO_SLOW_HINT if copy_timed_out() else not_copied_hint(token)
        raise NotCopiedError(f"the file could not be copied. {hint}") from exc
    if plain[:1] == _TOO_LARGE:
        raise FileTooLargeError(f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB safety cap")
    if plain[:1] == _LINK:
        raise LinkedFileError(path)
    return plain[1:] if plain[:1] == _READ else None


def read_chat_spec(spec: str) -> tuple[str, bytes]:
    """A ``task_run`` spec's real path and bytes, as the calling chat read them.

    A refused one is ``""`` and the reason.
    """
    real, _, data = (read_chat_file(spec, "task_run") or b"").partition(b"\0")
    return os.fsdecode(real), data


if __name__ == "__main__":
    _copy(**json.load(sys.stdin))
