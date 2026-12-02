"""What a person can do about an agent spec file a session start could not read.

A spec that is there but cannot be read (a permission, a file another program
holds open) or does not parse fails every session that names its agent. The read
error alone does not say what to do, so the refusal adds one remedy line and names
the harness the person runs. The file itself is never copied or rewritten here:
an unreadable file's contents are unknown (``ensure_agent_materialized`` leaves it
alone for that reason), and a damaged one is the rebuild's to replace.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.acp.kas_agents import AgentSpecFileError, KasAgentTranslationError

__all__ = ["spec_read_refusal"]


def _is_managed_default(agent: str) -> bool:
    from kiro_crew.agent import AGENT_FILENAME

    return agent == Path(AGENT_FILENAME).stem


def spec_read_refusal(agent: str, harness: str, exc: KasAgentTranslationError) -> str:
    """The session-start refusal for *exc*, with a remedy when it is about the spec file.

    *harness* is the person's name for the harness that refused (``Kiro Agent``,
    ``Kiro CLI``). Blocking: for ``kirocrew.json`` it asks the shared-home guard
    whether a deleted file would be rebuilt, which reads the agents directory, so
    call it off the event loop.
    """
    if not isinstance(exc, AgentSpecFileError):
        return f"cannot project agent {agent!r} onto KAS: {exc}"
    if exc.unreadable:
        fix = "Fix the file's permissions, or close the program that has it open."
    else:
        fix = "Fix the file's contents."
    if _is_managed_default(agent):
        from kiro_crew.agent import _damaged_spec_declined_hint

        # Deleting the file helps only where this instance may write a new one.
        rebuild = _damaged_spec_declined_hint()
        fix += " " + (
            rebuild or "You can also delete it and restart Kiro Crew, which writes a new one."
        )
    # An OS error text can end in its own period (Windows' sharing violation does).
    detail = str(exc).rstrip(".")
    return f"cannot start agent {agent!r} on {harness}: {detail}. {fix}"


def managed_spec_refusal(agent: str | None, harness: str) -> str | None:
    """The refusal for a start whose ``kirocrew.json`` is there but unusable, else ``None``.

    For a host that reads the spec itself (kiro-cli): a file a plain read cannot open,
    or that is not a JSON object, is one that host cannot load either, and without
    this the session fails with no reply. Only the managed default is judged, the
    one spec Kiro Crew writes for that host, and only on what that host also fails
    on, so a spec kiro-cli loads is never refused here. An absent file is
    ``None``: materialization reports that case. Blocking.
    """
    if not agent or not _is_managed_default(agent):
        return None
    import json

    from kiro_crew.agent import AGENT_FILENAME, kiro_agents_dir_path
    from kiro_crew.atomic_write import read_bytes_with_retry
    from kiro_crew.hooks import MAX_FILE_BYTES

    path = kiro_agents_dir_path() / AGENT_FILENAME
    if path.is_symlink():
        # Not followed here: judging a link's target is the hardened reader's job,
        # and kiro-cli reports on the file it loads.
        return None
    try:
        raw = read_bytes_with_retry(path, max_bytes=MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            return None
        doc = json.loads(raw)
    except FileNotFoundError:
        return None
    except OSError as exc:
        err = AgentSpecFileError(f"agent spec {path} is unreadable: {exc}", unreadable=True)
        return spec_read_refusal(agent, harness, err)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        err = AgentSpecFileError(f"agent spec {path} is not a valid spec: {exc}", unreadable=False)
        return spec_read_refusal(agent, harness, err)
    if not isinstance(doc, dict):
        err = AgentSpecFileError(f"agent spec {path} is not an object", unreadable=False)
        return spec_read_refusal(agent, harness, err)
    return None
