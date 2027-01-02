"""Whether a ``config.json`` write would drop every Bot, every named memory store, or an
app adoption record.

One wrong whole-document save (a blank snapshot, a document built for another data
home) replaces the ``agents`` and ``memory_stores`` tables at once. No product path does
that on purpose, bar the ones that say so (``allow_bot_loss``), so
``loader_document.write_config_atomically`` refuses it before a byte is written.

The same holds for one ``agent.apps_builtin_adoption`` entry, the record that an app moved
out of Kiro Crew and was trusted: an ``adopted`` one is never removed by design (uninstall
and revoke keep it), so a write without it is a stale copy that also drops the trust.
"""

from __future__ import annotations

from kiro_crew.path_component import agent_row_loads, store_row_loads

#: The store every install has; it has no owner and is never evidence of a loss.
_DEFAULT_STORE = "default"

#: The Bots of a document (:func:`_bots`), its named memory stores and its app adoption
#: records (:func:`_adoptions`).
Holdings = tuple[dict[str, str], set[str], set[str]]

#: Rows a blank config is given too, so without a ``member_id`` they are no Bot of anyone's.
_BUILT_IN_ROWS = frozenset({"default", "kirocrew", "mate"})


def _bots(document: object) -> dict[str, str]:
    """Each Bot row in *document* by name, with its ``member_id`` (``""`` for none yet).

    Only the rows the load keeps, by the load's own rule.
    """
    agents = document.get("agents") if isinstance(document, dict) else None
    found: dict[str, str] = {}
    for name, row in agents.items() if isinstance(agents, dict) else ():
        if not agent_row_loads(name, row):
            continue
        member_id = row.get("member_id")
        if isinstance(member_id, str) and member_id:
            found[name] = member_id
        elif name not in _BUILT_IN_ROWS:
            found[name] = ""
    return found


def _keeps_a_bot(prior: dict[str, str], new: dict[str, str]) -> bool:
    """A Bot is kept under its ``member_id``, or under its name while it has none."""
    ids = set(new.values()) - {""}
    return any(member_id in ids if member_id else name in new for name, member_id in prior.items())


def _named_stores(document: object) -> set[str]:
    stores = document.get("memory_stores") if isinstance(document, dict) else None
    if not isinstance(stores, dict):
        return set()
    return {name for name, row in stores.items() if store_row_loads(row)} - {_DEFAULT_STORE}


def _adoptions(document: object, *, adopted_only: bool = False) -> set[str]:
    agent = document.get("agent") if isinstance(document, dict) else None
    markers = agent.get("apps_builtin_adoption") if isinstance(agent, dict) else None
    if not isinstance(markers, dict):
        return set()
    return {
        name
        for name, marker in markers.items()
        if not adopted_only or (isinstance(marker, dict) and marker.get("state") == "adopted")
    }


def holdings(document: object) -> Holdings:
    """The Bots, named stores and adopted apps *document* holds.

    Names only, read two levels down: a later change to *document* does not reach them,
    and no depth of nesting elsewhere in it matters.
    """
    return _bots(document), _named_stores(document), _adoptions(document, adopted_only=True)


def drops_every_bot(prior: Holdings, new: object) -> bool:
    """Whether *new* keeps none of the Bots in *prior*, a single one included."""
    bots = prior[0]
    return bool(bots) and not _keeps_a_bot(bots, _bots(new))


def bot_loss(prior: Holdings, new: object) -> str | None:
    """What writing *new* over a document with *prior* loses whole, in words, or ``None``.

    Bots need two before: deleting the last one is an ordinary delete. One named store
    is enough, because a deleted Bot's store record stays in the file.
    """
    bots, stores, _adopted = prior
    if len(bots) >= 2 and not _keeps_a_bot(bots, _bots(new)):
        return f"all {len(bots)} Bots"
    if stores and not stores & _named_stores(new):
        return f"every named memory store ({len(stores)})"
    return None


def bot_loss_refusal(prior: Holdings, new: object) -> str | None:
    """The message refusing the loss :func:`bot_loss` finds, or ``None`` when there is none."""
    lost = bot_loss(prior, new)
    if lost is None:
        # A rollback removes only a ``granting`` entry, and an app may be granted again,
        # so the entry must stay, in whatever state.
        if forgotten := prior[2] - _adoptions(new):
            return (
                f"This save would remove the record of {len(forgotten)} app(s) that moved out "
                "of Kiro Crew from config.json, so nothing was written. Keep the "
                "agent.apps_builtin_adoption entries in the new file, or put back an "
                "earlier one with `kirocrew config restore`."
            )
    if lost is None:
        return None
    return (
        f"This save would remove {lost} from config.json, so nothing was written. "
        "To remove them on purpose, run `kirocrew config edit`."
    )
