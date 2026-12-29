"""The optional ``summaries`` list of a dashboard package: model-written summary fields.

A summary turns the page's raw, script-fed data into a sentence ("CI is green; two
tickets are new since this morning"). Each entry is ``{name, from, prompt}``: ``from``
names the page's refresh types (``refresh[].type``) whose latest records it reads, and
the gateway writes the result as ``custom.latest.<name>`` (``dashboard/page_summaries``),
so the page binds it like any refresh record and shows its ``at`` as "as of". A model
runs only when the inputs' hash changed; the raw fields stay live without it.

The rules enforced here, every one a refusal in :func:`_refuse`'s shape:

* at most :data:`MAX_SUMMARIES` entries, each ``name`` a ``custom`` record type that is
  unique and is not one of the refresh types;
* ``from`` is 1 to :data:`MAX_FROM` distinct refresh types of the same package;
* ``prompt`` is 1 to :data:`MAX_PROMPT_CHARS` characters, none of which a credential or
  exfiltration redactor would change.

A package with no ``summaries`` (or an empty list) is stored without the key.
"""

from __future__ import annotations

from typing import Any, Final

from kiro_crew.artifact_store.dashboard_package import _an_object, _check_keys, _refuse

#: The package key this module owns.
SUMMARIES_KEY: Final = "summaries"

MAX_SUMMARIES: Final = 4
MAX_FROM: Final = 4
MAX_PROMPT_CHARS: Final = 400


def validate_summaries(
    raw: Any, refresh_types: frozenset[str], *, policy: bool = True
) -> list[dict[str, Any]]:
    """The canonical ``summaries`` list (sorted by ``name``), or raise saying why not.

    *policy* ``False`` is a stored read: shape only, so a page saved before a redactor
    change still opens; :func:`refused_by_policy` keeps such a summary from running."""
    from kiro_crew.crew_log.projection_dashboard import custom_type_name_ok
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.security import refuses

    if not isinstance(raw, list):
        raise _refuse(SUMMARIES_KEY, f"must be a list, got {type(raw).__name__}")
    if len(raw) > MAX_SUMMARIES:
        raise _refuse(SUMMARIES_KEY, f"has {len(raw)} entries, over the limit of {MAX_SUMMARIES}")
    out: dict[str, dict[str, Any]] = {}
    for i, item in enumerate(raw):
        path = f"{SUMMARIES_KEY}[{i}]"
        entry = _an_object(item, path)
        _check_keys(entry, path, ("name", "from", "prompt"))
        name = entry.get("name")
        if not custom_type_name_ok(name):
            raise _refuse(
                f"{path}.name", "must be a custom record type: letters, digits and _ only"
            )
        assert isinstance(name, str)  # custom_type_name_ok holds only for a str
        # A name is served as a record type: one the redactor would rewrite is refused.
        if policy and refuses(name, redact_via_context):
            raise _refuse(
                f"{path}.name", f"{redact_via_context(name)!r} is shaped like a credential"
            )
        if "__" in name:
            # The record door refuses it too: '__' spells an installed app's key.
            raise _refuse(f"{path}.name", "must not contain '__', reserved for app records")
        if name in out or name in refresh_types:
            raise _refuse(f"{path}.name", f"{name!r} is already a refresh type or another summary")
        sources = entry.get("from")
        if (
            not isinstance(sources, list)
            or not 1 <= len(sources) <= MAX_FROM
            or not all(isinstance(source, str) for source in sources)
            or len(set(sources)) != len(sources)
        ):
            raise _refuse(f"{path}.from", f"must list 1 to {MAX_FROM} distinct refresh types")
        unknown = sorted(str(s) for s in sources if s not in refresh_types)
        if unknown:
            # Masked as the name is: the refusal is the save's HTTP reply.
            raise _refuse(
                f"{path}.from",
                f"{redact_via_context(str(unknown))} are not refresh types of this page: "
                "a summary reads what "
                "the page's own refresh scripts write",
            )
        prompt = entry.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
            raise _refuse(f"{path}.prompt", f"must be 1 to {MAX_PROMPT_CHARS} characters")
        if policy and refuses(prompt, redact_via_context):
            # The prompt is stored with the page and sent to a model: a credential in it
            # is refused, and the refusal does not repeat it.
            raise _refuse(f"{path}.prompt", "holds a credential or a flagged URL")
        out[name] = {"name": name, "from": sorted(sources), "prompt": prompt.strip()}
    return [out[name] for name in sorted(out)]


def refused_by_policy(summary: dict[str, Any]) -> bool:
    """Whether today's redactor refuses *summary*'s name, prompt or a source it reads:
    a summary saved before a policy change is off, while its page and the other
    summaries go on. A source name is a key of the model's prompt."""
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.security import refuses

    texts = [str(summary.get("name") or ""), str(summary.get("prompt") or "")]
    texts += [str(source) for source in summary.get("from") or []]
    return any(refuses(text, redact_via_context) for text in texts)
