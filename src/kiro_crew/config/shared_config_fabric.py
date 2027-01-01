"""One configuration object for every caller while nothing a load reads has changed.

``KiroCrewConfig.load()`` answers through here with the runtime fabric on. The loader
remembers the parsed document, but builds every section from it again at each call;
this module keeps the object of one build and answers it until an input of a build
differs (:func:`_inputs` names them all). The next call then builds, so an answer is
always what a build at that moment gives.

Everyone holds that object, so nobody may change it: its sections, lists, dictionaries
and sets report every write (:func:`_written`). In a gateway a write goes through, is
logged, and has the settings read from the files again; under :data:`STRICT_ENV`, which
the tests set, a write by the product's own code raises. Code that has to change a
configuration takes its own with ``load_memo.own_copy``.
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import logging
import os
import sys
from collections.abc import Callable
from types import FrameType
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew import acp_backends, speech_providers
from kiro_crew.config import loader_pipeline
from kiro_crew.config.loader_config import KiroCrewConfig

if TYPE_CHECKING:
    from kiro_crew.config.loader_pipeline import ConfigDocument

logger = logging.getLogger("kiro_crew.config.loader")

#: ``1`` makes a write by the product's own code to what it loaded raise. What a test's own
#: code loads is then the test's: it sets its scene by changing it.
STRICT_ENV = "KIROCREW_STRICT_SHARED_CONFIG"

#: What the loader itself records on a configuration it has already handed out: which
#: bytes it was parsed from, and that ``save()`` wrote it. Neither is a setting.
_LOADER_RECORDS = frozenset({"_content_digest", "_base_read"})
#: Carries :func:`note_settled`'s answer from the write-back to :func:`resolved`.
_SETTLED = "_shared_config_settled"


class _Kept(NamedTuple):
    inputs: tuple
    config: KiroCrewConfig
    digest: str | None


#: The object every load answers now, with the inputs it was built from. Rebound as a
#: whole, so a reader needs no lock; a load that finds other inputs builds and replaces it.
_kept: _Kept | None = None
#: Code places whose write was logged, each once. Bounded by the program's own text.
_told: set[str] = set()
#: Code places whose write raised, for the test guard: a caller may swallow the error.
_refused: list[str] = []


# ── The shared object and what makes it stale ──


def _inputs() -> tuple:
    """Everything a build from the remembered document reads, as it stands now.

    The two files, whose paths carry the data home; the document the loader remembers for
    them, which another thread's read of the same files can replace, and how often it was
    told to forget it; the marker whose absence makes a one-time upgrade due; the sections
    this process saw broken; the harnesses a policy leaves selectable; the speech services
    an edition registered and the one it prefers. A build reads no environment variable
    but ``KIROCREW_HOME`` and the fabric's switch, which decides whether this runs.
    """
    marker = os.path.join(
        loader_pipeline.config_dir(), loader_pipeline.CONNECTIONS_UI_MIGRATION_MARKER
    )
    return (
        loader_pipeline._config_fingerprint(),
        loader_pipeline._CONFIG_CACHE._entry,
        loader_pipeline._CONFIG_CACHE.generation(),
        os.path.exists(marker),
        frozenset(loader_pipeline._OBSERVED_DEGRADED_SECTIONS),
        acp_backends.selectable_backends(),
        speech_providers.registered_stt_names(),
        speech_providers.edition_default_stt(),
    )


def resolved(cls: type[KiroCrewConfig]) -> tuple[KiroCrewConfig, int, str | None]:
    """``KiroCrewConfig._load_resolved``'s answer: the kept object while its inputs hold,
    else a new build.

    A build is kept only when it is settled (:func:`note_settled`) and no input moved
    while it was made. Anything else, such as a missing or unreadable file, builds at
    every load, and that object is its caller's own. Under :data:`STRICT_ENV` it refuses
    a write all the same: code that changes what it loaded meets the kept object sooner
    or later.
    """
    global _kept
    strict = _strict()
    if cls is not KiroCrewConfig or (strict and _is_a_tests(sys._getframe(2))):
        config, ticket, digest = cls._load_resolved()
        vars(config).pop(_SETTLED, None)
        return config, ticket, digest
    # Drawn before the first look at the files, as the pipeline draws its own, so the
    # snapshots published with it cannot replace those of a load that looked later.
    ticket = loader_pipeline.next_config_load_ticket()
    inputs = _inputs()
    kept = _kept
    if kept is not None and kept.inputs == inputs:
        return kept.config, ticket, kept.digest
    config, ticket, digest = cls._load_resolved()
    settled = vars(config).pop(_SETTLED, False)
    keep = settled and _inputs() == inputs
    if keep or strict:
        _read_only(config)
    if keep:
        _kept = _Kept(inputs, config, digest)
    return config, ticket, digest


def note_settled(config: KiroCrewConfig, doc: ConfigDocument, owes_a_write: bool) -> None:
    """Mark *config* as an answer later loads may share.

    That is a build from the remembered document which owes the files nothing. The
    loader remembers a document only when it read every file there was, so a build that
    read the files itself may stand for a failed read, which the next load tries again.
    One that has an upgrade to write is tried again until the write lands.
    """
    if not doc.disk_read and not owes_a_write:
        vars(config)[_SETTLED] = True


def own_copy(config: Any) -> Any:
    """A private copy of the shared object, else *config* itself. See ``load_memo.own_copy``.

    An object of somebody's own can hold a shared section, which a live settings apply
    put there. It stays the object its holders know, with a copy of that section on it.
    """
    if isinstance(config, _Shared):
        return copy.deepcopy(config)
    for name, part in list(getattr(config, "__dict__", {}).items()):
        if isinstance(part, _Shared):
            setattr(config, name, copy.deepcopy(part))
    return config


# ── Nobody writes to it ──


class SharedConfigWrite(RuntimeError):
    """Product code changed a configuration that everyone shares (:data:`STRICT_ENV`)."""


def _strict() -> bool:
    return os.environ.get(STRICT_ENV) == "1"


def _written(part: str) -> None:
    """Something is about to change *part* of a loaded configuration.

    Raises under :data:`STRICT_ENV` when the product's own code writes, before the value
    changes. In every other case the write goes through, so the code that writes goes on
    as it would with an object of its own, and no later load answers the object. A memo of
    the configuration and the live watcher give it out too; in a gateway both read the
    files again. Names the place and the kind of object, never a value or a key: a setting
    can hold a secret.
    """
    global _kept
    module, line = _acting_for(sys._getframe(2))
    place = f"{module}:{line}"
    strict = _strict()
    if strict and _is_the_products(module):
        _refused.append(f"{place} ({part})")
        raise SharedConfigWrite(
            f"{place} changes a loaded configuration ({part}), which every caller shares. "
            "Take your own with kiro_crew.config.load_memo.own_copy."
        )
    _kept = None
    if strict:
        # A test sets its scene. A memo and a snapshot keep it, as with the fabric off.
        return
    # Lazy, as in the loader: ``config.live`` loads through this module.
    from kiro_crew.config import live

    # As after a save, but the watcher is not woken: code that writes at every call then
    # costs it one reload per poll, not one per write.
    loader_pipeline._invalidate_config_cache()
    live.reread_on_next_tick()
    if place not in _told:
        _told.add(place)
        logger.error(
            "%s changed the configuration every caller shares (%s). The settings are read "
            "from the files again; this code needs its own copy (load_memo.own_copy).",
            place,
            part,
        )


def _acting_for(frame: FrameType) -> tuple[str, int]:
    """Module and line of the code that *frame* carries something out for: the nearest that
    is neither this module's nor the standard library's. A thread's first, where none is."""
    while frame.f_back is not None and _only_carries_out(frame.f_globals.get("__name__", "")):
        frame = frame.f_back
    return frame.f_globals.get("__name__", ""), frame.f_lineno


def _only_carries_out(module: str) -> bool:
    return module == __name__ or module.partition(".")[0] in sys.stdlib_module_names


def _is_the_products(module: str) -> bool:
    return module.startswith("kiro_crew.") and not module.startswith("kiro_crew.testing")


def _is_a_tests(caller: FrameType) -> bool:
    """Whether a test's own code loads here. A load on a thread of its own, which does not
    show who asked for it, counts as the product's."""
    module, _line = _acting_for(caller)
    return not _is_the_products(module) and not _only_carries_out(module)


class _Shared:
    """Marks a part of the configuration everyone shares."""

    __slots__ = ()


def _reports_writes(*names: str) -> Callable[[type], type]:
    """Class decorator: each named method of the built-in base reports before it writes."""

    def reporting(base: type, name: str) -> Callable[..., Any]:
        write = getattr(base, name)

        @functools.wraps(write)
        def method(self: Any, *args: Any, **kwargs: Any) -> Any:
            _written(base.__name__)
            return write(self, *args, **kwargs)

        return method

    def decorate(shared: type) -> type:
        base = shared.__base__
        assert base is not None
        for name in names:
            setattr(shared, name, reporting(base, name))
        return shared

    return decorate


# Each class below makes an ordinary object of its base wherever a new one is asked for
# (``type(value)(...)``, which ``dataclasses.asdict`` does, ``copy``, ``pickle``), so only
# :func:`_read_only` makes a shared one.


@_reports_writes("append", "clear", "extend", "insert", "pop", "remove", "reverse", "sort")
@_reports_writes("__delitem__", "__iadd__", "__imul__", "__setitem__")
class _SharedList(_Shared, list):
    __slots__ = ()

    def __new__(cls, *args: Any) -> list:  # type: ignore[misc]
        return list(*args)


@_reports_writes("clear", "pop", "popitem", "setdefault", "update")
@_reports_writes("__delitem__", "__ior__", "__setitem__")
class _SharedDict(_Shared, dict):
    __slots__ = ()

    def __new__(cls, *args: Any, **kwargs: Any) -> dict:  # type: ignore[misc]
        return dict(*args, **kwargs)


@_reports_writes("add", "clear", "discard", "pop", "remove", "update")
@_reports_writes("difference_update", "intersection_update", "symmetric_difference_update")
@_reports_writes("__iand__", "__ior__", "__isub__", "__ixor__")
class _SharedSet(_Shared, set):
    __slots__ = ()

    def __new__(cls, *args: Any) -> set:  # type: ignore[misc]
        return set(*args)

    def __repr__(self) -> str:  # alone among the three, a set prints the name of its class
        return repr(set(self))


@functools.cache
def _shared_class(original: Any) -> type:
    """A subclass of the class *original* whose instances report every write to an attribute.

    An instance still answers *original* as its ``__class__``: ``dataclasses.replace``
    makes an ordinary object through it, and a generated ``__eq__`` compares a shared
    section with an ordinary one by it.
    """

    def __new__(cls: type, *args: Any, **kwargs: Any) -> Any:
        return original(*args, **kwargs)

    def __setattr__(self: Any, name: str, value: Any) -> None:
        if name not in _LOADER_RECORDS:
            _written(original.__name__)
        original.__setattr__(self, name, value)

    def __delattr__(self: Any, name: str) -> None:
        _written(original.__name__)
        original.__delattr__(self, name)

    def __reduce_ex__(self: Any, protocol: Any) -> tuple:
        return _ordinary, (original, dict(vars(self)))

    return type(
        original.__name__,
        (original, _Shared),
        {
            "__slots__": (),
            "__module__": original.__module__,
            "__qualname__": original.__qualname__,
            "__doc__": original.__doc__,
            "__class__": property(lambda self: original),
            "__new__": __new__,
            "__setattr__": __setattr__,
            "__delattr__": __delattr__,
            "__reduce_ex__": __reduce_ex__,
        },
    )


def _ordinary(original: type, attributes: dict[str, Any]) -> Any:
    """An *original* that holds *attributes*: what ``copy`` and ``pickle`` make."""
    made: Any = object.__new__(original)
    vars(made).update(attributes)
    return made


#: Values nothing can change. Most of a configuration is these, so they are asked first.
_UNCHANGEABLE = frozenset({bool, bytes, float, frozenset, int, str, type(None)})


def _read_only(value: Any) -> Any:
    """*value* with the write guard on it and on everything below it.

    A section keeps its identity and changes its class. A container can not, so a new
    one with the same members takes its place.
    """
    if type(value) in _UNCHANGEABLE or isinstance(value, _Shared):
        return value
    if isinstance(value, dict):
        table = dict.__new__(_SharedDict)
        dict.update(table, {key: _read_only(member) for key, member in value.items()})
        return table
    if isinstance(value, list):
        row = list.__new__(_SharedList)
        list.extend(row, [_read_only(member) for member in value])
        return row
    if isinstance(value, set):
        group = set.__new__(_SharedSet)
        set.update(group, value)
        return group
    if isinstance(value, tuple):
        return tuple([_read_only(member) for member in value])
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        attributes = vars(value)
        for name, held in attributes.items():
            attributes[name] = _read_only(held)
        object.__setattr__(value, "__class__", _shared_class(type(value)))
    return value


def take_refused() -> list[str]:
    """The places whose write raised since the last call (for the test guard)."""
    taken = _refused[:]
    _refused.clear()
    return taken


def forget() -> None:
    """Drop the kept object and what was noted about writes (for tests)."""
    global _kept
    _kept = None
    _told.clear()
    _refused.clear()
