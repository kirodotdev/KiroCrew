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
name. The stub imports this module, so the body imports only what a stub holds.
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
from kiro_crew.install_liveness import is_pooled_backend

logger = logging.getLogger(__name__)

#: The ``kirocrew-core`` tools whose files the stub reads, to the paths in the arguments.
SENT_FILES: dict[str, Callable[[dict[str, Any]], list[str]]] = {
    "file_send": lambda args: [args["path"]],
}
#: The ``params._meta`` key a stub writes its token under. It names a copy, not a caller.
SENT_FILE_META_KEY = "kirocrew.sent-file"
#: Told beside a refusal of a file the chat itself could not open.
NOT_OPENED_HINT = (
    "This chat must be able to open the file itself. Save a copy in your working folder "
    "and send that path."
)
#: How long the stub waits for the copy. The chat's next calls to this server wait too.
_COPY_TIMEOUT_SECS = 20.0
_READ, _TOO_LARGE, _REFUSED = b"r", b"l", b"n"
#: What the seal adds to a file: AES-GCM's nonce and tag, and the state byte.
_SEAL_NONCE, _SEAL_ADDS = 12, 12 + 16 + 1


class NotCopiedError(Exception):
    """A shared server has no copy it can use, which says nothing about the file."""


def key_for(nonce: str) -> str:
    """The key of the connection with *nonce*, which does not give the nonce away."""
    return hashlib.sha256(b"kirocrew.sent-file:" + nonce.encode()).hexdigest()


def _name(token: str, path: str) -> str:
    """The name of the copy of *path* for the call with *token*, on both sides."""
    named = f"{token}:{Path(path)}".encode("utf-8", "surrogatepass")
    return f"sent-copy-{hashlib.sha256(named).hexdigest()}"


async def copy_for_call(server: str, key: str, msg: dict[str, Any]) -> bytes | None:
    """In the stub: copy what *msg* sends. The line that names the copy, or ``None``."""
    params = msg.get("params")
    if not key or msg.get("method") != "tools/call" or not isinstance(params, dict):
        return None
    args, tool = params.get("arguments"), str(params.get("name"))
    if server != "kirocrew-core" or tool not in SENT_FILES or not isinstance(args, dict):
        return None
    token, proc = secrets.token_hex(16), None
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
        logger.warning("a file to send was not copied (%s)", type(exc).__name__)
    finally:
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
    meta = params.get("_meta")
    meta = {**(meta if isinstance(meta, dict) else {}), SENT_FILE_META_KEY: token}
    named = {**msg, "params": {**params, "_meta": meta}}
    text = json.dumps(named, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8", "backslashreplace") + b"\n"


def _copy(key: str, token: str, tool: str, args: dict[str, Any]) -> None:
    """In the child: seal a copy of each file *tool* sends, or a note of why there is none."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes
    from kiro_crew.mcp_gateway import temp_result_copy
    from kiro_crew.validation_parts import field_engine, server_registries

    # As the server does it, so both mean one path. The server answers a call this refuses.
    schema = server_registries.MCP_CORE_SCHEMAS[tool]
    try:
        args = field_engine.coerce_mcp_tool_args(args, schema)
        paths = SENT_FILES[tool](field_engine.validate_tool_args(args, schema))
    except field_engine.ValidationError:
        return
    with contextlib.closing(temp_result_copy._open_spill_dir()) as root:
        with platform_compat.pinned_directory(root.path, links_only=True) as held:
            for path in paths:
                try:
                    data = safe_read_file_bytes(path)
                    plain = _REFUSED if data is None else _READ + data
                except FileTooLargeError:
                    plain = _TOO_LARGE
                name, nonce = _name(token, path), os.urandom(_SEAL_NONCE)
                sealed = AESGCM(bytes.fromhex(key)).encrypt(nonce, plain, name.encode())
                try:
                    with os.fdopen(held.create_file(name), "wb") as out:
                        out.write(nonce + sealed)
                except OSError:
                    with contextlib.suppress(OSError):
                        held.unlink(name)
                    raise


def read_chat_file(path: str) -> bytes | None:
    """``safe_read_file_bytes`` as the calling chat, by the stub's copy on a shared server."""
    from kiro_crew.hooks import MAX_FILE_BYTES, FileTooLargeError, safe_read_file_bytes

    if not is_pooled_backend():
        return safe_read_file_bytes(path)
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from kiro_crew.mcp_caller import CURRENT_CALL_META, current_tenant_nonce
    from kiro_crew.mcp_gateway import spill

    meta, nonce = CURRENT_CALL_META.get(), current_tenant_nonce()
    token = meta.get(SENT_FILE_META_KEY) if isinstance(meta, dict) else None
    try:
        if not nonce or not isinstance(token, str):
            raise ValueError("the call names no copy")
        name = _name(token, path)
        with platform_compat.pinned_directory(spill._spill_dir(), links_only=True) as held:
            try:
                blob = held._read_bytes(name, MAX_FILE_BYTES + _SEAL_ADDS)
            finally:
                with contextlib.suppress(OSError):
                    held.unlink(name)
        seal = AESGCM(bytes.fromhex(key_for(nonce)))
        plain = seal.decrypt(blob[:_SEAL_NONCE], blob[_SEAL_NONCE:], name.encode())
    except (OSError, ValueError, InvalidTag) as exc:
        logger.warning("a chat's copy of a file was refused (%s)", type(exc).__name__)
        raise NotCopiedError(
            "the file could not be copied for sending. Try once more. If it fails again, "
            "check that the disk has free space."
        ) from exc
    if plain[:1] == _TOO_LARGE:
        raise FileTooLargeError(f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB safety cap")
    return plain[1:] if plain[:1] == _READ else None


if __name__ == "__main__":
    _copy(**json.load(sys.stdin))
