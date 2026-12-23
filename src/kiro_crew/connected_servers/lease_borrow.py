"""``runner_run`` called by an agent that is itself on a runner: the lease's half.

The sign-in that borrows a runner stays on the person's computer, so the call is made
there (:mod:`.computer_tools`), but the files to send and the place for what comes back
are here, in the chat's lease. They do not travel with the call, whose frames are too
small for them:

1. :func:`borrow` packs the files here, exactly as ``runner_run`` does on a computer
   (``mcp_tools.runner_pools.files_to_send``), into one archive under
   ``contract.BORROW_DIR`` in the lease's folder, and names it in the call
   (``contract.CHAT_FILES``) in place of ``workdir`` and ``send``.
2. The person's gateway takes that archive out of this lease, and puts the one that
   came back beside it (:mod:`.chat_files`), as this lease's owner.
3. :func:`borrow` unpacks it into the agent's folder.

Both archives are deleted when the call ends.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Callable

from kiro_crew.connected_servers import session_host_contract as contract

CORE_SERVER = "kirocrew-core"
RUN_TOOL = "runner_run"

#: Calls ``runner_run`` on the person's computer with these arguments; its result.
Ask = Callable[[dict[str, Any]], dict[str, Any]]


def _failed(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _answer(result: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The text part of ``result`` and the JSON object in it; ``None`` for a refusal."""
    content = result.get("content")
    for part in content if isinstance(content, list) else ():
        if isinstance(part, dict) and part.get("type") == "text":
            try:
                doc = json.loads(part["text"])
            except (KeyError, TypeError, ValueError, RecursionError):
                return None
            return (part, doc) if isinstance(doc, dict) else None
    return None


def borrow(ask: Ask, arguments: dict[str, Any], home: str) -> dict[str, Any]:
    """Run ``runner_run`` with this lease's files. ``home`` is the lease's folder."""
    try:
        from kiro_crew.mcp_tools import runner_pools as tools
        from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener
    except ImportError as exc:
        return _failed(f"This runner's Kiro Crew cannot send files: {exc}")

    folder = tools.work_folder(arguments)
    if isinstance(folder, str):
        return _failed(folder)
    files_id = secrets.token_hex(16)
    packed = Path(home, contract.borrow_sent(files_id))
    back = Path(home, contract.borrow_back(files_id))
    given = {k: v for k, v in arguments.items() if k not in ("workdir", "send")}
    try:
        archive, sent, skipped = tools.files_to_send(
            folder, arguments, cap=contract.MAX_BORROW_BYTES
        )
        if archive:
            mkdirs_owner_only(packed.parent)
            with open(packed, "wb", opener=owner_only_opener) as out:
                out.write(archive)
        given[contract.CHAT_FILES] = {"id": files_id, "sent": bool(archive)}
        result = ask(given)
        found = _answer(result)
        if found is None:
            return result
        part, doc = found
        written: list[str] = []
        if doc.pop(contract.CHAT_FILES_BACK, False):
            written = tools.unpack_into(folder, back.read_bytes, doc)
        part["text"] = tools.summary(doc, sent, skipped, written)
        return result
    except (OSError, ValueError) as exc:
        return _failed(f"Error: {exc}")
    finally:
        packed.unlink(missing_ok=True)
        back.unlink(missing_ok=True)


__all__ = ["CORE_SERVER", "RUN_TOOL", "borrow"]
