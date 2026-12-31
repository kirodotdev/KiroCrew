"""The front's copy of a file a tool call sends, made in the sandbox of the calling chat.

A server several chats share opens no path a call names (:mod:`kiro_crew.mcp_sent_file`):
the chat's stub, which runs in the chat's sandbox, copies the file for it. A chat served on
the front has no stub, so gatewayd starts that module's child itself. It wraps the child
with what the chat's engine was wrapped with (``per_chat_copy.PerChatLaunch``, in the grant),
so the child opens what the chat can open and nothing more. A relative path names a file in
the chat's folder, as it does where the engine starts the server itself.

Loaded only with the runtime fabric on.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.mcp_sent_file import (
    _COPY_TIMEOUT_SECS,
    _SERVERS,
    INLINE_SPEC,
    SENT_FILE_META_KEY,
    SENT_FILE_SLOW_META_KEY,
    SENT_FILES,
    _names_a_picture,
)

logger = logging.getLogger(__name__)

#: The argument of each tool in ``SENT_FILES`` that may name a file from the chat's folder.
#: A ``decision_card`` takes absolute paths only.
_PATH_ARGUMENT = {"file_send": "path", "task_run": "spec"}
#: The parts of the engine's wrap that decide which paths its children can open.
_OPENS = (
    "extra_hidden_dirs",
    "extra_private_dirs",
    "extra_readonly_windows",
    "extra_expose_files",
)


async def naming_sent_file(session: Any, msg: dict[str, Any]) -> dict[str, Any]:
    """*msg*; a call that sends a file names the copy the server takes in its place.

    ``mcp_sent_file.copy_for_call`` for a chat on the front. Without the launch of the
    chat's engine there is no sandbox to read in, so nothing is copied, and the server
    answers that the file was not copied.
    """
    launch, params = session.grant.launch, msg.get("params")
    if msg.get("method") != "tools/call" or not isinstance(params, dict):
        return msg
    args, tool = params.get("arguments"), str(params.get("name"))
    if session.server != _SERVERS.get(tool, "kirocrew-core") or not isinstance(args, dict):
        return msg
    if tool not in SENT_FILES and not (tool == "browser" and args.get("op") == "upload"):
        return msg
    if tool == "task_run" and str(args.get("spec")).startswith(INLINE_SPEC):
        return msg
    if tool == "decision_card" and not _names_a_picture(args):
        return msg
    if launch is None or not session.sent_key:
        logger.warning("a file to send was not copied (no launch to read it with)")
        return msg
    args, token, slow = _in_folder(tool, args, launch.work_dir), secrets.token_hex(16), False
    order = {"key": session.sent_key, "token": token, "tool": tool, "args": args}
    try:
        await _copy_in_sandbox(launch, json.dumps(order).encode())
    except (OSError, RuntimeError, asyncio.TimeoutError) as exc:
        slow = isinstance(exc, asyncio.TimeoutError)
        logger.warning("a file to send was not copied (%s)", type(exc).__name__)
    meta = params.get("_meta")
    meta = {**(meta if isinstance(meta, dict) else {}), SENT_FILE_META_KEY: token}
    if slow:
        meta[SENT_FILE_SLOW_META_KEY] = True
    return {**msg, "params": {**params, "arguments": args, "_meta": meta}}


def _in_folder(tool: str, args: dict[str, Any], folder: str) -> dict[str, Any]:
    """*args* with a relative path made one in *folder*: the server runs elsewhere.

    An ``upload`` keeps its own: it takes absolute paths only.
    """
    name = _PATH_ARGUMENT.get(tool, "")
    path = args.get(name)
    if not isinstance(path, str) or not path or os.path.isabs(os.path.expanduser(path)):
        return args
    return {**args, name: os.path.join(folder, path)}


async def _copy_in_sandbox(launch: Any, order: bytes) -> None:
    """Run the copying child on *order*, wrapped as the engine of *launch* was.

    Raises ``RuntimeError`` when Kiro Crew's sandbox was on the engine and cannot be put on
    the child. An engine in its harness's own sandbox has none to hand over, so the child
    gets Kiro Crew's at the engine's tier.
    """
    from kiro_crew.platform.bootstrap import compose_policy_context_unbooted
    from kiro_crew.platform.context import scoped_context
    from kiro_crew.sandbox import (
        create_subprocess_limited,
        sandboxed_spawn_argv,
        shielded_prepare_off_loop,
        wrapped_by_crew_sandbox,
    )

    def prepare() -> tuple[list[str], dict[str, str], str | None]:
        # gatewayd runs no boot: the policy the wrap reads is composed for it, as for a
        # per-chat copy (``per_chat_copy.wrap_argv_for_copy``).
        policy = compose_policy_context_unbooted()
        home = launch.env.get("HOME")
        with scoped_context(policy) if policy is not None else contextlib.nullcontext():
            argv, env, cleanup = sandboxed_spawn_argv(
                platform_compat.isolated_python_argv("-P", "-m", "kiro_crew.mcp_sent_file"),
                launch.wrap_kwargs["mode"],
                env={**os.environ, **({"HOME": home} if home else {})},
                **{name: launch.wrap_kwargs.get(name, ()) for name in _OPENS},
            )
        if launch.wrapped_by_crew and not wrapped_by_crew_sandbox(argv):
            _remove(cleanup)
            raise RuntimeError("the chat's sandbox could not be applied")
        return argv, env, cleanup

    argv, env, cleanup = await shielded_prepare_off_loop(prepare)
    proc = None
    try:
        proc = await create_subprocess_limited(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
        )
        await asyncio.wait_for(proc.communicate(order), _COPY_TIMEOUT_SECS)
        if proc.returncode:
            logger.warning("the copy of a file to send ended with status %d", proc.returncode)
    finally:
        if proc is not None and proc.returncode is None:
            await platform_compat.kill_and_reap(proc)
        _remove(cleanup)


def _remove(path: str | None) -> None:
    if path:
        with contextlib.suppress(OSError):
            os.unlink(path)


__all__ = ["naming_sent_file"]
