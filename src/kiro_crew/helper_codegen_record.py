"""Record the chat servers' dataclass and pattern compiles for :mod:`kiro_crew.helper_codegen`.

usage: ``python -B -OO -X no_debug_ranges -X pycache_prefix=<cache> -P -m
kiro_crew.helper_codegen_record OUT``, run by the opt-2 fill
(:mod:`kiro_crew.opt2_pycache`) with the servers' own flags, so each stored value is what
a server would compile. It imports the modules a server's boot imports
(:data:`BOOT_MODULES` and every ``mcp_entry.SLIM_SERVERS`` module), as each server start
does, notes each text their bodies compile and compiles it itself. It also stores the
committed UI index's search forms (:func:`_ui_forms`), which the guide server's first
``find_ui`` would otherwise compute. Exit 0 when OUT is
written, readable by all and writable only by its owner. Kept apart from the reader so
the servers never load it.
"""

from __future__ import annotations

import dataclasses
import importlib
import marshal
import os
import re
import sys
from array import array
from typing import Any

from kiro_crew.helper_codegen import (
    MAGIC,
    _pattern_parts,
    _PatternCache,
    blake2b,
    codegen_key,
    identity_bytes,
    value_digest,
)

#: What a server imports from its start to its first calls, beyond its own module
#: (``mcp_entry.SLIM_SERVERS``): the boot steps, the platform boot and its first
#: redaction, the default speech provider the configuration names, and the UI index
#: and guide catalog the guide server's first ``find_ui`` loads.
BOOT_MODULES = (
    "kiro_crew.config.loader",
    "kiro_crew.config.validation",
    "kiro_crew.sandbox_probe",
    "kiro_crew.apps.manager_records",
    "kiro_crew.platform.discovery",
    "kiro_crew.platform.bootstrap",
    "kiro_crew.platform.defaults",
    "kiro_crew.security.text_redaction",
    "kiro_crew.security.redaction_structured.compat",
    "kiro_crew.speech_providers",
    "kiro_crew.mcp_tools.spawn",
    "kiro_crew.ui_index",
    "kiro_crew.guide_catalog",
)


#: The file name ``dataclasses`` compiles under, interned so that every stored code object
#: loads with the one shared copy instead of a string of its own (about 60 KB a server).
_FILE = sys.intern("<string>")


def _record(modules: list[str]) -> tuple[dict[bytes, bytes], list[str]]:
    """Import *modules* and return each compile their bodies made, as stored values."""
    from kiro_crew.boot_image_fill import _regex_arguments  # noqa: PLC0415  the recorder only

    values: dict[bytes, bytes] = {}
    patterns: dict[bytes, tuple[Any, Any, int]] = {}

    def exec_(source: Any, namespace: Any = None, local: Any = None) -> None:
        if type(source) is str:
            code = compile(source, _FILE, "exec", dont_inherit=True)
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- this recorder's own code objects
            values.setdefault(codegen_key(b"dataclass", source), marshal.dumps(code))
            source = code
        # nosemgrep: python.lang.security.audit.exec-detected.exec-detected -- text dataclasses made, run as dataclasses runs it
        exec(source, namespace, local)  # noqa: S102

    def note(kind: Any, text: Any, flags: Any) -> None:
        key = _pattern_parts(kind, text, flags)
        if key is not None:
            patterns.setdefault(key, (kind, text, flags))
        return None

    dataclasses.exec = exec_  # type: ignore[attr-defined]
    re._cache = _PatternCache(re._cache, note)  # type: ignore[attr-defined]
    failed = []
    try:
        for name in modules:
            try:
                importlib.import_module(name)
            except Exception as exc:  # noqa: BLE001 - one module never ends the recording
                failed.append(f"{name}: {type(exc).__name__}")
    finally:
        re._cache = dict(re._cache)  # type: ignore[attr-defined]
        vars(dataclasses).pop("exec", None)
    for key, (_kind, text, flags) in patterns.items():
        arguments = _regex_arguments(text, flags)
        if arguments is not None:
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- this recorder's own values
            values[key] = marshal.dumps(arguments)
    return values, failed


def stored_forms_value(idx: Any) -> tuple[Any, ...]:
    """``idx.texts`` (a parsed ``ui_index`` index) as plain data for ``marshal``, laid out
    so that loading it makes few objects that do not live on (each short-lived small
    object can pin memory the server then keeps): one tuple per ``_Text`` field over the
    distinct forms, and one array of numbers saying which forms each location has in
    each locale.

    ``(byte order, locales, norm, compact, cjk, tokens, content, core, term, key, layout)``;
    ``cjk`` and ``term`` are bytes of 0/1. ``layout``, per location in ``idx.texts``
    order: how many locales, then per locale its position in ``locales``, how many forms,
    and each form's position. A form several locations or locales share is stored once.
    ``ui_index_load._stored_texts`` reads it back.
    """
    locales = tuple(idx.labels)
    where = {locale: n for n, locale in enumerate(locales)}
    position: dict[int, int] = {}
    forms: list[Any] = []
    layout = array("I")
    for per in idx.texts.values():
        layout.append(len(per))
        for locale, row in per.items():
            layout.extend((where[locale], len(row)))
            for t in row:
                n = position.get(id(t))
                if n is None:
                    n = position[id(t)] = len(forms)
                    forms.append(t)
                layout.append(n)
    return (
        sys.byteorder,
        locales,
        tuple(t.norm for t in forms),
        tuple(t.compact for t in forms),
        bytes(t.cjk for t in forms),
        tuple(t.tokens for t in forms),
        tuple(t.content for t in forms),
        tuple(t.core for t in forms),
        bytes(t.term for t in forms),
        tuple(t.key for t in forms),
        layout.tobytes(),
    )


def _ui_forms() -> dict[bytes, bytes]:
    """The committed UI index's search forms (``ui_index_load``), as ``find_ui`` in a
    server would compute them at its first call: one stored value, or none when the
    index or the code cannot be read."""
    from kiro_crew import ui_index  # noqa: PLC0415  the recorder only

    text = ui_index.INDEX_PATH.read_text(encoding="utf-8")
    material = ui_index.forms_material(text)
    if material is None:
        return {}
    idx = ui_index._parse(ui_index.parse_index_text(text))
    value = stored_forms_value(idx)
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- this recorder's own values
    return {codegen_key(ui_index._FORMS_KIND, material): marshal.dumps(value)}


def build(values: dict[bytes, bytes]) -> bytes:
    """The bytes of a file holding *values*."""
    ident = identity_bytes()
    rows, blobs, size = [], [], 0
    for key in sorted(values):
        blob = values[key]
        rows.append(
            key + size.to_bytes(4, "little") + len(blob).to_bytes(4, "little") + value_digest(blob)
        )
        blobs.append(blob)
        size += len(blob)
    head = MAGIC + len(rows).to_bytes(4, "little") + len(ident).to_bytes(4, "little")
    return b"".join((head, ident, *rows, *blobs))


def main(argv: list[str]) -> int:
    """``python -B -OO -X no_debug_ranges -X pycache_prefix=<cache> -P -m
    kiro_crew.helper_codegen_record OUT``: the opt-2 fill's recorder, run with the
    servers' own flags. It records every server's start. Exit 0 when OUT is written."""
    if len(argv) != 1 or blake2b is None:
        print("helper codegen: usage: OUT; needs _blake2", file=sys.stderr)
        return 2
    from kiro_crew.mcp_entry import SLIM_SERVERS  # noqa: PLC0415  the recorder only

    if hasattr(os, "nice"):
        os.nice(10)

    values, failed = _record([*BOOT_MODULES, *(module for module, _func in SLIM_SERVERS.values())])
    try:
        values.update(_ui_forms())
    except Exception as exc:  # noqa: BLE001 - the forms are one more entry, never the file
        failed.append(f"ui index forms: {type(exc).__name__}")
    for line in failed:
        print(f"helper codegen: not recorded {line}", file=sys.stderr)
    out = argv[0]
    temp = f"{out}.{os.getpid()}.tmp"
    # No group or other write: the servers refuse such a file.
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with open(fd, "wb") as stream:
        stream.write(build(values))
    os.replace(temp, out)  # rename-ok: a fresh temp in the fill's own staging directory
    print(f"helper codegen: {len(values)} entries", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
