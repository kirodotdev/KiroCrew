"""A fingerprint of the code a process has LOADED, not of the files on disk.

Two processes that loaded the same masking code get the same fingerprint, whatever
the file names, the loader, the hash seed, or how long one of them has run; one whose
code differs gets another. It hashes, per module:

* each function's and class's code objects: bytecode, names, constants, nested code
  and exception table, never the file name or line numbers;
* the module's constant values: strings, numbers, tuples, sets, dicts, lists,
  compiled patterns, and the fields of objects of ``kiro_crew`` classes, recursively,
  with sets and dict items sorted so the hash seed cannot change the order.

Runtime state is left out: a global that the module's own code writes (``global x``,
``x[k] = v``, ``x.append(...)`` and the other mutators) is a cache, a counter or a
memo, and so is every lock, logger or other object of a foreign class.

:func:`used_modules` names the modules the masking code can reach: the entry modules,
every ``kiro_crew`` module one of them refers to, and every module one of them
imports inside a function.
"""

from __future__ import annotations

import collections
import dis
import hashlib
import re
import sys
import types
from typing import Any

_PACKAGE = "kiro_crew"
_MUTATORS = frozenset(
    {
        "append",
        "add",
        "clear",
        "discard",
        "extend",
        "insert",
        "move_to_end",
        "pop",
        "popitem",
        "remove",
        "setdefault",
        "update",
        "__setitem__",
        "__delitem__",
    }
)
#: What may sit between a global and the subscript store that writes it: the key's own
#: loads, attribute reads and calls.
_PASS_THROUGH = frozenset(
    {
        "LOAD_FAST",
        "LOAD_FAST_CHECK",
        "LOAD_FAST_LOAD_FAST",
        "LOAD_CONST",
        "LOAD_GLOBAL",
        "LOAD_NAME",
        "LOAD_DEREF",
        "LOAD_ATTR",
        "PUSH_NULL",
        "CALL",
        "COPY",
        "BINARY_OP",
        "BUILD_TUPLE",
    }
)
#: Values drawn at random in each process: a key, not a rule.
_PER_PROCESS = frozenset({("kiro_crew.security.redaction", "_PATH_LABEL_KEY")})
#: The kinds one module can change in place under another module's name.
_MUTABLE = (dict, list, set, bytearray, collections.deque)
_PLAIN = (str, bytes, int, float, complex, bool, type(None), type(Ellipsis))


def _ours(name: str | None) -> bool:
    return bool(name) and (name == _PACKAGE or str(name).startswith(_PACKAGE + "."))


def _codes(obj: Any, seen: set[int]) -> list[types.CodeType]:
    """Every code object under *obj* (a function, a class, a code object)."""
    if id(obj) in seen:
        return []
    seen.add(id(obj))
    if isinstance(obj, types.CodeType):
        out = [obj]
        for const in obj.co_consts:
            out += _codes(const, seen)
        return out
    obj = getattr(obj, "__wrapped__", obj)
    if isinstance(obj, (staticmethod, classmethod)):
        return _codes(obj.__func__, seen)
    if isinstance(obj, property):
        return [c for f in (obj.fget, obj.fset, obj.fdel) if f for c in _codes(f, seen)]
    if isinstance(obj, types.FunctionType):
        return _codes(obj.__code__, seen)
    if isinstance(obj, type):
        return [c for v in vars(obj).values() for c in _codes(v, seen)]
    return []


def _written_globals(module: types.ModuleType) -> set[str]:
    """The globals the module's own functions write: runtime state, not rules."""
    written: set[str] = set()
    seen: set[int] = set()
    names = vars(module)
    containers = {k for k, v in names.items() if isinstance(v, (dict, list, set))}
    for value in list(names.values()):
        if getattr(value, "__module__", None) != module.__name__:
            continue
        for code in _codes(value, seen):
            if not _writes_a_global(code) and not containers.intersection(code.co_names):
                continue
            ins = list(dis.get_instructions(code))
            for i, op in enumerate(ins):
                if op.opname in ("STORE_GLOBAL", "DELETE_GLOBAL"):
                    written.add(op.argval)
                if op.opname == "LOAD_GLOBAL" and _written_after(ins, i):
                    written.add(op.argval)
    return written


def _written_after(ins: list[dis.Instruction], i: int) -> bool:
    """Whether the global loaded at ``ins[i]`` is written by what follows: ``X[k] = v``
    (the key may be an attribute or a call), ``del X[k]``, ``X.add(...)`` and the other
    mutators, or a mutator on one of its items (``X[k].append(...)``)."""
    nxt = ins[i + 1] if i + 1 < len(ins) else None
    if nxt is not None and nxt.opname in ("LOAD_ATTR", "LOAD_METHOD"):
        return nxt.argval in _MUTATORS
    for j, op in enumerate(ins[i + 1 : i + 9], start=i + 1):
        if op.opname in ("STORE_SUBSCR", "DELETE_SUBSCR"):
            return True
        if op.opname == "BINARY_SUBSCR":
            after = ins[j + 1] if j + 1 < len(ins) else None
            return after is not None and after.argval in _MUTATORS
        if op.opname not in _PASS_THROUGH:
            return False
    return False


_WRITE_OPS = frozenset(dis.opmap[op] for op in ("STORE_GLOBAL", "DELETE_GLOBAL"))


def _writes_a_global(code: types.CodeType) -> bool:
    return not _WRITE_OPS.isdisjoint(code.co_code[::2])


class _Hasher:
    def __init__(self) -> None:
        self._active: set[int] = set()

    def code(self, code: types.CodeType) -> bytes:
        parts = [
            code.co_code,
            code.co_exceptiontable,
            repr(
                (
                    code.co_name,
                    code.co_qualname,
                    code.co_names,
                    code.co_varnames,
                    code.co_freevars,
                    code.co_cellvars,
                    code.co_argcount,
                    code.co_posonlyargcount,
                    code.co_kwonlyargcount,
                    code.co_flags,
                )
            ).encode(),
        ]
        parts += [self.value(const) for const in code.co_consts]
        return self._digest(b"code", parts)

    def value(self, obj: Any) -> bytes:
        if isinstance(obj, _PLAIN):
            return self._digest(type(obj).__name__.encode(), [repr(obj).encode()])
        if id(obj) in self._active:
            return b"cycle"
        self._active.add(id(obj))
        try:
            return self._compound(obj)
        finally:
            self._active.discard(id(obj))

    def _compound(self, obj: Any) -> bytes:
        if isinstance(obj, types.CodeType):
            return self.code(obj)
        if isinstance(obj, re.Pattern):
            return self._digest(b"re", [self.value(obj.pattern), str(obj.flags).encode()])
        if isinstance(obj, (tuple, list)):
            return self._digest(type(obj).__name__.encode(), [self.value(v) for v in obj])
        if isinstance(obj, range):
            return self._digest(b"range", [repr((obj.start, obj.stop, obj.step)).encode()])
        if isinstance(obj, types.MappingProxyType):
            return self.value(dict(obj))
        if isinstance(obj, (set, frozenset)):
            return self._digest(b"set", sorted(self.value(v) for v in obj))
        if isinstance(obj, dict):
            items = sorted(self.value(k) + self.value(v) for k, v in obj.items())
            return self._digest(b"dict", items)
        if isinstance(obj, types.ModuleType):
            return self._digest(b"module", [obj.__name__.encode()])
        wrapped = getattr(obj, "__wrapped__", None)
        if wrapped is not None and callable(obj):
            return self.value(wrapped)
        if isinstance(obj, (staticmethod, classmethod)):
            return self.value(obj.__func__)
        if isinstance(obj, property):
            return self._digest(b"property", [self.value(f) for f in (obj.fget, obj.fset)])
        if isinstance(obj, types.FunctionType):
            return self._function(obj)
        if isinstance(obj, type):
            return self._class(obj)
        cls = type(obj)
        if _ours(getattr(cls, "__module__", None)):
            fields = getattr(obj, "__dict__", None)
            if fields is None:
                slots = [s for c in cls.__mro__ for s in getattr(c, "__slots__", ())]
                fields = {s: getattr(obj, s) for s in slots if hasattr(obj, s)}
            # An object's fields hold rules (tuples, patterns, strings) and, in other
            # objects, state another module sets at run time (an event, a loop, a set
            # of waiters): only the fields of a fixed kind are compared.
            kept = {k: v for k, v in fields.items() if _fixed(v)}
            return self._digest(b"object", [self._name(cls), self.value(kept)])
        return self._digest(b"foreign", [self._name(cls)])

    def _function(self, fn: types.FunctionType) -> bytes:
        if not _ours(fn.__module__):
            return self._digest(b"foreign-fn", [self._name(fn)])
        cells = [self.value(c.cell_contents) for c in fn.__closure__ or () if _filled(c)]
        parts = [self.code(fn.__code__), self.value(fn.__defaults__)]
        parts += [self.value(fn.__kwdefaults__), *cells]
        return self._digest(b"fn", parts)

    def _class(self, cls: type) -> bytes:
        if not _ours(cls.__module__):
            return self._digest(b"foreign-class", [self._name(cls)])
        parts = [self._name(b) for b in cls.__bases__]
        for name, value in sorted(vars(cls).items()):
            if name in ("__dict__", "__weakref__") or name.startswith("_abc_"):
                continue
            parts.append(name.encode() + self.value(value))
        return self._digest(b"class", parts)

    @staticmethod
    def _name(obj: Any) -> bytes:
        return f"{getattr(obj, '__module__', '')}.{getattr(obj, '__qualname__', '')}".encode()

    @staticmethod
    def _digest(tag: bytes, parts: list[bytes]) -> bytes:
        h = hashlib.sha256(tag)
        for part in parts:
            h.update(len(part).to_bytes(8, "little"))
            h.update(part)
        return h.digest()


def _fixed(value: Any) -> bool:
    """Whether *value* is of a kind that no one changes in place: a rule, not state."""
    if value is None:
        return False
    if isinstance(value, (tuple, frozenset)):
        return all(_fixed(v) or v is None for v in value)
    if isinstance(value, (*_PLAIN, range, re.Pattern, types.FunctionType, type)):
        return True
    return _ours(getattr(type(value), "__module__", None))


def _filled(cell: Any) -> bool:
    try:
        cell.cell_contents
    except ValueError:
        return False
    return True


def fingerprints(names: list[str]) -> dict[str, str]:
    """The fingerprint of each module in *names*, as this process has them loaded.

    A value one module writes is state in every module that imported it too.
    """
    modules = [sys.modules[name] for name in names]
    written = set()
    for module in modules:
        names_of = vars(module)
        written |= {
            id(names_of[n])
            for n in _written_globals(module)
            if isinstance(names_of.get(n), _MUTABLE)
        }
    return {module.__name__: module_fingerprint(module, written) for module in modules}


def module_fingerprint(module: types.ModuleType, written: set[int] | None = None) -> str:
    """The fingerprint of *module* as this process has it loaded."""
    hasher = _Hasher()
    skip = _written_globals(module)
    parts = []
    for name, value in sorted(vars(module).items()):
        if written and isinstance(value, _MUTABLE) and id(value) in written:
            continue
        if (module.__name__, name) in _PER_PROCESS:
            continue
        if name in skip or name in ("__builtins__", "__loader__", "__spec__", "__file__"):
            continue
        if name in ("__cached__", "__path__", "__package__"):
            continue
        if isinstance(value, types.ModuleType):
            continue  # a submodule shows up here once it is imported anywhere
        parts.append(name.encode() + hasher.value(value))
    return hasher._digest(b"module", parts).hex()


def used_modules(entries: tuple[str, ...]) -> list[str]:
    """The loaded ``kiro_crew`` modules the *entries* can reach, sorted."""
    found: set[str] = set()
    todo = [name for name in entries if name in sys.modules]
    while todo:
        name = todo.pop()
        if name in found:
            continue
        found.add(name)
        module = sys.modules[name]
        for ref in _references(module):
            if ref not in found and ref in sys.modules:
                todo.append(ref)
    return sorted(found)


def _references(module: types.ModuleType) -> set[str]:
    """The ``kiro_crew`` modules *module* refers to: by a value, or by an import inside
    one of its functions (the target's name is then among the function's names)."""
    refs: set[str] = set()
    name = module.__name__
    package = name if hasattr(module, "__path__") else name.rpartition(".")[0]
    seen: set[int] = set()
    for value in list(vars(module).values()):
        owner = value.__name__ if isinstance(value, types.ModuleType) else None
        owner = owner or getattr(value, "__module__", None)
        if _ours(owner):
            refs.add(str(owner))
        if getattr(value, "__module__", None) != name:
            continue
        for code in _codes(value, seen):
            for word in code.co_names:
                if _ours(word):
                    refs.add(word)
                elif f"{package}.{word}" in sys.modules:
                    refs.add(f"{package}.{word}")
    return refs
