"""Redacted strings for the memory graph's replies, remembered in memory and in
the layout file.

Every id, link id and label a graph reply carries goes through the memory
redaction chain, which costs about 0.25 ms a string. A 23,000-memory store's
first read after the gateway starts asked for about 70,000 of them, six seconds
of CPU that held the graph's first full frame back for eight seconds. Each
answer is now kept twice: in this process (:data:`_cache`) and in the layout
file's ``redacted`` table, which the layout build fills for every node, so a
restart or a rebuild costs a lookup, not the chain.

The key is a digest of the text, the cut and the installed context's exemption
sets (the chain's only other input), so an answer is never reused for another
text or under other exemptions, and the file holds no unredacted text.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Iterable, Sequence

from kiro_crew.security import redact as _plain_filter
from kiro_crew.terminal_safe import reads_as_written

#: Redacted strings remembered in this process: about a store's ids, labels and
#: link ids twice over.
_CAP = 1 << 17
_cache: OrderedDict[bytes, str] = OrderedDict()
_lock = threading.Lock()

#: Read and write answers in the layout file: ``get(keys) -> {key: text}`` and
#: ``put([(node, part, key, text), ...])``. Each answer is filed under the node it
#: belongs to (``part`` is ``id`` or ``label``), so forgetting a memory drops its
#: answers, and a node keeps only its latest.
Store = tuple[
    Callable[[Sequence[bytes]], dict[bytes, str]],
    Callable[[list[tuple[str, str, bytes, str]]], None],
]


def exemptions() -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """What the chain's answer depends on besides the text: the chain's own code
    (:func:`chain_identity`) and the installed context's two exemption sets.

    The sets are read live from ``installed_context()`` and can change while the
    process runs (a companion loads, a test installs another context). The code
    identity is in every key, so after an upgrade that redacts more, an answer the
    older chain filed matches nothing and the text is redacted again.
    """
    from kiro_crew.security.exfil import _exempt_exact_hosts
    from kiro_crew.security.redaction import _token_param_exempt_prefixes

    return chain_identity(), _token_param_exempt_prefixes(), tuple(sorted(_exempt_exact_hosts()))


_ROOT = Path(__file__).resolve().parent
#: :func:`chain_identity`'s answer, once read (the files do not change while
#: the process runs).
_identity: str | None = None


def chain_files() -> list[Path]:
    """The source of every module the memory redaction chain runs: the
    ``security`` package, the memory scrubber and the scanning normalizer."""
    files = sorted((_ROOT / "security").rglob("*.py"))
    return files + [
        _ROOT / "dashboard" / "handlers" / "_shared_scrub.py",
        _ROOT / "terminal_safe.py",
    ]


def chain_identity(on_file: Callable[[int], None] = lambda _n: None) -> str:
    """A digest of :func:`chain_files`, read once per process; *on_file* hears
    how many files are read, after each, on that first read."""
    global _identity
    if _identity is None:
        digest = hashlib.blake2b(digest_size=16)
        for i, f in enumerate(chain_files(), 1):
            digest.update(f.relative_to(_ROOT).as_posix().encode() + b"\0")
            digest.update(f.read_bytes())
            on_file(i)
        _identity = digest.hexdigest()
    return _identity


def key(text: str, cut: int | None, exempt: object) -> bytes:
    # repr() escapes NUL, so the separator cannot occur in the first part.
    digest = hashlib.blake2b(repr((cut, exempt)).encode(), digest_size=16)
    digest.update(b"\0")
    digest.update(text.encode())
    return digest.digest()


def _chain(text: str) -> str:
    # Through the facade, read at call time, so a patch of it reaches this chain too.
    from kiro_crew.dashboard.handlers import _shared

    return _shared._redact_memory_field(text)


#: What a JSON document starts with, as the chain's document step judges it.
_DOCUMENT_STARTS = ("{", "[", '"')


def scrub(text: str) -> str:
    """*text* as the memory redaction chain reads it, kept nowhere: for text read once,
    such as the text a layout build names topics from.

    After its first pass the chain acts on three things only: a control character, an
    invisible character and a JSON document. A text that holds none of them, which is
    most of a store, is read with the plain filter, that pass with its two redactors
    composed in one rewrite. A layout build reads every row of the store, and the
    chain walks a text outside ASCII one character at a time, so the rows the chain
    could not change do not pay for it.
    """
    if reads_as_written(text) and text.lstrip()[:1] not in _DOCUMENT_STARTS:
        return _plain_filter(text)
    return _chain(text)


def _remember(pairs: Iterable[tuple[bytes, str]]) -> None:
    with _lock:
        for k, v in pairs:
            _cache[k] = v
            _cache.move_to_end(k)
        while len(_cache) > _CAP:
            _cache.popitem(last=False)


def redact_many(
    items: Sequence[tuple[str, int | None]],
    store: Store | None = None,
    owners: Sequence[tuple[str, str]] | None = None,
) -> list[str]:
    """Each ``(text, cut)`` through the chain, then cut: from this process's
    memory, else from *store* (the layout file), else computed and kept in both;
    *owners* names each item's ``(node, part)``, and only owned answers are filed.

    The whole text is redacted before the cut, so a secret across it goes whole.
    Answers are kept only when the exemptions read the same after the chain ran
    as before it, so none is filed under a set it was not computed under.
    """
    exempt = exemptions()
    keys = [key(text, cut, exempt) for text, cut in items]
    out: list[str | None] = [None] * len(items)
    with _lock:
        for i, k in enumerate(keys):
            hit = _cache.get(k)
            if hit is not None:
                _cache.move_to_end(k)
                out[i] = hit
    missing = [i for i, v in enumerate(out) if v is None]
    if missing and store is not None:
        found = store[0](list({keys[i] for i in missing}))
        if found:
            _remember(found.items())
            for i in missing:
                out[i] = found.get(keys[i])
            missing = [i for i in missing if out[i] is None]
    fresh: dict[bytes, str] = {}
    for i in missing:
        text, cut = items[i]
        v = fresh.get(keys[i])
        if v is None:
            v = fresh[keys[i]] = _chain(text)[:cut]
        out[i] = v
    if fresh and exemptions() == exempt:
        _remember(fresh.items())
        if store is not None and owners is not None:
            store[1]([(*owners[i], keys[i], out[i] or "") for i in missing])
    return [v if v is not None else "" for v in out]


def redact(text: str, cut: int | None = None, store: Store | None = None) -> str:
    """One string: :func:`redact_many` of one."""
    return redact_many([(text, cut)], store)[0]


def warm(on_file: Callable[[int], None] = lambda _n: None) -> None:
    """Load what the first :func:`redact_many` would: the chain's code identity
    (*on_file* hears each of :func:`chain_files` read), then the exemption sets
    and the chain's modules. The layout build's child calls it in its load
    phase, so this time is not spent inside the titles phase. Remembers no
    answer."""
    chain_identity(on_file)
    exemptions()
    _chain("")


def clear() -> None:
    """Forget every answer this process remembers (tests)."""
    with _lock:
        _cache.clear()
