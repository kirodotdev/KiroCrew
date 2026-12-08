"""Bring a legacy copy's saved prompt intent up to the ``systemPrompt``-aware rows, once.

Intent saved without :data:`MARK` recorded its prompt row from ``prompt`` alone,
so kiro-cli's ``systemPrompt`` spelling counted as no prompt at all. A legacy copy
(a private copy enrolled with every choice its own) then holds a prompt row that
does not match the directions it runs: diffed against rows that read the alias, it
would take the Parent's prompt or delete its own ``systemPrompt``. The upgrade
records the copy's prompt as enrollment records it now. A fork that follows its
Parent needs nothing: its ``systemPrompt`` is the Parent prompt it last took.
"""

from __future__ import annotations

from kiro_crew.agent_sdk import agent_specs

#: Set on intent whose prompt row was recorded with ``systemPrompt`` read.
MARK = "prompt_alias"


def _alias_only(spec: dict) -> bool:
    """Whether *spec*'s prompt row differs between the ``prompt``-only reader and this one."""
    return spec.get("prompt") is None and spec.get("systemPrompt") is not None


def drop_unless_kept(result: dict, preserved: set[str]) -> None:
    """Drop ``systemPrompt`` from *result* when its prompt row was edited or removed.

    An edited or removed prompt is written as ``prompt`` alone.
    """
    if "prompt" not in preserved:
        result.pop("systemPrompt", None)


def vouched(spec: dict) -> set[str]:
    """``{"systemPrompt"}`` when the review accounts for it in the saved *spec*, else empty.

    With ``prompt`` unset the prompt row reads ``systemPrompt``, so the review shows
    it; when it is absent, an edited prompt row dropped it. Beside a ``prompt`` the
    row never reads it, so a ``systemPrompt`` there stays unvouched drift.
    """
    if spec.get("prompt") is None or "systemPrompt" not in spec:
        return {"systemPrompt"}
    return set()


def upgrade(intent: dict, spec: dict, parent: dict) -> None:
    """Re-record *intent*'s prompt row in place for the fork *spec* under *parent*.

    Only a legacy copy's intent saved before the mark needs it, only when *spec* or
    *parent* writes ``systemPrompt`` alone (everywhere else both readers agree),
    and never over the owner's own prompt value. The saved Parent baseline is kept,
    so a Parent edit made meanwhile still shows as a Parent change.
    """
    if intent.get(MARK):
        return
    own = agent_specs.spec_prompt(spec)
    if own is not None and not isinstance(own, str):
        # The rows refuse this spec as ``invalid_spec``; leave the intent unmarked.
        return
    intent[MARK] = True
    saved = intent["overrides"]["prompt"].get("prompt", {})
    if not intent.get("ordinary_local") or saved.get("action") == "set":
        return
    # ``ordinary_local`` tracks the ordinary fields, not the prompt: with no override
    # and the copy's prompt at its accepted baseline, the owner chose Inherit.
    if not saved and own is not None and own == intent["accepted"]["prompt"].get("prompt"):
        return
    if _alias_only(spec) or _alias_only(parent):
        intent["overrides"]["prompt"] = {
            "prompt": {"action": "remove"} if own is None else {"action": "set", "value": own}
        }
