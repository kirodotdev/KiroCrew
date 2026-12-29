"""The optional ``refresh`` list of a dashboard package: the page's own refresh scripts.

A refresh entry is a small Python script that fetches outside data (CI, tickets) and
writes it with ``ctx.crew_log_append(<type>, data)``, so the page's
``custom.latest.<type>`` fields stay current with no model turn. The script lives IN
the package, beside the page and its field list, so it is versioned with them: a
save stores it, a script change is a new version that shows in the version diff, and
a rollback restores the script with the page. The gateway runs only the APPLIED
version's script (``dashboard/page_refresh.sync``); a saved draft runs nothing.

The rules enforced here, every one a refusal in :func:`_refuse`'s shape:

* at most :data:`MAX_REFRESH` entries, each with a unique ``type`` that is a
  ``custom`` record type (``custom_type_name_ok``);
* ``every_min`` is an integer from :data:`MIN_EVERY_MIN` to :data:`MAX_EVERY_MIN`;
* ``script`` is Python source of at most :data:`MAX_SCRIPT_BYTES` bytes that defines
  ``def refresh(ctx)``, and passes the same body scan a ``cron_add`` script gets
  (``mcp_cron._vet_script_contents``).

A package with no ``refresh`` (or an empty list) is stored without the key, so it
canonicalizes to exactly the bytes it did before refresh scripts existed.
"""

from __future__ import annotations

import ast
import codecs
import io
import tokenize
from typing import Any, Final

from kiro_crew.artifact_store.dashboard_package import _an_object, _check_keys, _refuse

#: The package key this module owns.
REFRESH_KEY: Final = "refresh"
#: The function a refresh script defines; the cron runs ``<file>:refresh``.
REFRESH_FUNC: Final = "refresh"

MAX_REFRESH: Final = 4
MIN_EVERY_MIN: Final = 5
MAX_EVERY_MIN: Final = 24 * 60
MAX_SCRIPT_BYTES: Final = 16 * 1024


def _source_encoding(source: str) -> str:
    """The encoding Python reads *source*'s UTF-8 bytes with, or ``""`` if unknown."""
    try:
        name = tokenize.detect_encoding(io.BytesIO(source.encode("utf-8")).readline)[0]
        # The codec's own name, so an alias Python accepts (`UTF8`, `u8`) reads as one.
        return name if name == "utf-8-sig" else codecs.lookup(name).name
    except (SyntaxError, LookupError):
        return ""


def _defines_refresh(source: str) -> bool:
    """Whether *source* parses and defines a top-level ``def refresh(ctx)``."""
    try:
        # Compiled, not only parsed: a module-level ``return`` parses but does not
        # compile, and the cron runner compiles the file. Its UTF-8 BYTES, as the
        # runner reads them, so an encoding declaration counts here too. Nothing is
        # executed here. Parsed from the same bytes, so a leading BOM reads as the
        # runner reads it.
        body = source.encode("utf-8")
        compile(body, "<refresh>", "exec")
        tree = ast.parse(body)
    except (SyntaxError, ValueError):
        return False
    # Exactly one top-level binding of the name: a later ``def`` or assignment would be
    # the one the runner calls, so the definition checked here must be the only one.
    bindings = [node for node in tree.body if REFRESH_FUNC in _top_level_names(node)]
    if len(bindings) != 1:
        return False
    (node,) = bindings
    return (
        isinstance(node, ast.FunctionDef)
        and _takes_ctx_alone(node.args)
        # A generator's body runs only when iterated, and the runner calls it once.
        and not _yields(node)
    )


def _top_level_names(node: ast.stmt) -> set[str]:
    """The module-level names *node* binds: a ``def`` or class, an import, and any name
    stored or deleted at module scope (an assignment, a loop or ``with`` target, a walrus,
    a ``del``, an ``except ... as`` name, a ``match`` capture).

    Only a bare name counts, so ``refresh.__doc__ = ...`` or a subscript
    keyed by ``refresh`` rebinds nothing. A nested ``def``, class, lambda or comprehension
    has its own scope and is not entered.
    """
    names: set[str] = set()
    stack: list[ast.AST] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(cur.name)
            # Decorators and defaults run at module scope; the body does not.
            stack.extend(getattr(cur, "decorator_list", []))
            continue
        if isinstance(cur, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in cur.names)
            continue
        if isinstance(cur, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(cur, ast.Name) and isinstance(cur.ctx, (ast.Store, ast.Del)):
            names.add(cur.id)
        # Names bound as plain strings: ``except E as n``, ``case n``, ``case [*n]``,
        # ``case {**n}``.
        if isinstance(cur, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and cur.name:
            names.add(cur.name)
        if isinstance(cur, ast.MatchMapping) and cur.rest:
            names.add(cur.rest)
        stack.extend(ast.iter_child_nodes(cur))
    return names


def _yields(func: ast.FunctionDef) -> bool:
    """Whether *func* is a generator: a ``yield`` in its own body, not a nested one."""
    stack: list[ast.AST] = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))
    return False


def _takes_ctx_alone(args: ast.arguments) -> bool:
    """Whether a function with *args* can be called as ``refresh(ctx)``.

    At most one positional parameter has no default, one positional parameter or a
    ``*args`` takes ``ctx``, and every keyword-only parameter has a default.
    """
    positional = [*args.posonlyargs, *args.args]
    required = len(positional) - len(args.defaults)
    if required > 1:
        return False
    if not positional and args.vararg is None:
        return False  # nothing would take ctx
    return all(default is not None for default in args.kw_defaults)


def refresh_type_syntax_ok(name: Any) -> bool:
    """Whether *name* has a refresh type's shape: a custom record type with no ``__``
    (an app's key). Policy-free, so the job key parser reads it the same under any
    edition; :func:`refresh_type_ok` adds the redactor test."""
    from kiro_crew.crew_log.projection_dashboard import custom_type_name_ok

    return custom_type_name_ok(name) and "__" not in name


def refresh_type_ok(name: Any) -> bool:
    """Whether *name* is a type a package's ``refresh`` entry may declare: a custom
    record type, with no ``__`` (an app's key) and nothing the credential redactor would
    rewrite. :func:`validate_refresh` reads it at save, and the run gate reads it again
    (``dashboard.page_refresh.run_refusal``), so a type masked since is refused."""
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.security import refuses

    return refresh_type_syntax_ok(name) and not refuses(name, redact_via_context)


#: Why a script Schedule would show masked is refused.
MASKED_SCRIPT_REASON: Final[str] = (
    "holds text the Schedule page masks (a credential-shaped value, such as a token in a "
    "URL), so the owner could not review it; keep secrets out of the script"
)


def script_policy_refusal(script: str) -> str | None:
    """Why today's edition policy refuses this script body, else ``None``: the cron
    body scan, then the Schedule mask. Read at save (:func:`validate_refresh`) and again
    at run time and turn-on (``dashboard.page_refresh``), on the bytes the job runs."""
    from kiro_crew.mcp_cron import _vet_script_contents
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    vetted = _vet_script_contents(script)
    if vetted:
        return vetted
    # The owner reviews it in Schedule, which masks credential-shaped text (and the URLs
    # the exfiltration filter matches; an ordinary https address is shown as it is): a
    # script Schedule cannot show as it is cannot be reviewed (its turn-on would bless
    # bytes the owner never saw).
    if redact_credentials(redact_exfiltration_urls(script)[0])[0] != script:
        return MASKED_SCRIPT_REASON
    return None


def validate_refresh(raw: Any, *, policy: bool = True) -> list[dict[str, Any]]:
    """The canonical ``refresh`` list (sorted by ``type``), or raise saying why not.

    *policy* runs the checks that read today's edition policy (the redactor on the
    type, the cron body scan, the Schedule mask): the write gate's, at save. A read of
    a stored package passes ``False`` and checks shape only, so a policy change after
    a save never makes the page unreadable or the save that repairs it impossible;
    the run gate refuses what the policy now refuses (``page_refresh.run_refusal``)."""
    from kiro_crew.crew_log.projection_dashboard import custom_type_name_ok

    if not isinstance(raw, list):
        raise _refuse(REFRESH_KEY, f"must be a list, got {type(raw).__name__}")
    if len(raw) > MAX_REFRESH:
        raise _refuse(REFRESH_KEY, f"has {len(raw)} entries, over the limit of {MAX_REFRESH}")
    out: dict[str, dict[str, Any]] = {}
    for i, item in enumerate(raw):
        path = f"{REFRESH_KEY}[{i}]"
        entry = _an_object(item, path)
        _check_keys(entry, path, ("type", "every_min", "script"))
        type_name = entry.get("type")
        if not custom_type_name_ok(type_name):
            raise _refuse(
                f"{path}.type",
                "must be a custom record type: letters, digits and _ only, as "
                "ctx.crew_log_append(type, ...) takes",
            )
        assert isinstance(type_name, str)  # custom_type_name_ok holds only for a str
        # A type is served to the page's readers and named in its job: one the
        # credential redactor would rewrite is refused, as a field name is, and the
        # refusal names it by its redacted spelling.
        from kiro_crew.platform.context import redact_via_context
        from kiro_crew.security import refuses

        if policy and refuses(type_name, redact_via_context):
            raise _refuse(
                f"{path}.type", f"{redact_via_context(type_name)!r} is shaped like a credential"
            )
        if "__" in type_name:
            # The record door refuses it too: '__' spells an installed app's key.
            raise _refuse(f"{path}.type", "must not contain '__', reserved for app records")
        # Compared without case, so a page never declares two sources a person
        # cannot tell apart in Schedule.
        if type_name.lower() in {name.lower() for name in out}:
            raise _refuse(f"{path}.type", f"{type_name!r} is already refreshed by another entry")
        every = entry.get("every_min")
        if (
            not isinstance(every, int)
            or isinstance(every, bool)
            or not MIN_EVERY_MIN <= every <= MAX_EVERY_MIN
        ):
            raise _refuse(
                f"{path}.every_min",
                f"must be a whole number of minutes from {MIN_EVERY_MIN} to {MAX_EVERY_MIN}",
            )
        script = entry.get("script")
        if not isinstance(script, str) or not script.strip():
            raise _refuse(f"{path}.script", "must be the script's Python source")
        if len(script.encode("utf-8")) > MAX_SCRIPT_BYTES:
            raise _refuse(f"{path}.script", f"is over the {MAX_SCRIPT_BYTES}-byte limit")
        if _source_encoding(script) not in ("utf-8", "utf-8-sig"):
            # The file is written as UTF-8 and the runner decodes it by its coding
            # line, so any other declared encoding would run text other than the one
            # the owner reviewed.
            raise _refuse(
                f"{path}.script",
                "must not declare a source encoding other than utf-8; remove the " "# coding: line",
            )
        if not _defines_refresh(script):
            raise _refuse(
                f"{path}.script",
                "must be valid Python that defines def refresh(ctx); the gateway runs "
                "it and the script writes with ctx.crew_log_append",
            )
        refused = script_policy_refusal(script) if policy else None
        if refused:
            raise _refuse(f"{path}.script", refused)
        out[type_name] = {"type": type_name, "every_min": every, "script": script}
    return [out[name] for name in sorted(out)]
