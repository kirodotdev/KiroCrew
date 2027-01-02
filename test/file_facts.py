"""Answers about one file's text, kept from run to run.

A guard that scans the whole tree asks one question of each of some 20,000 files, and
most of its time goes into parsing them. A pull request changes a handful of them; for
all others the answer is what it was. A function decorated with :func:`per_text` runs
only for a text it has not answered yet::

    @file_facts.per_text
    def unguarded_kills(text: str) -> list[tuple[int, str]]: ...

The guard stays what it was: it visits every file and judges every answer. Kept is the
answer alone, by the text, the other arguments and the code that gives it. So a changed
file is read again, and a changed function starts anew.

The answers must depend on nothing else. What can be checked is checked: the code counts
with every function it reaches in ``test/`` and ``scripts/`` and with the value of every
global it reads, and a function that reaches the product, a path or any other object is
refused (:class:`NotPlain`). Pass such a thing as an argument, in plain data. The answer
is plain data too: ``None``, numbers, strings, and tuples, lists, sets and dicts of them.

Answers outlive the process only in the directory ``KIROCREW_FILE_FACTS`` names. A pull
request's test jobs get one from ``test-map.yml``, and ``scripts/local-gate.py`` keeps one
in the clone. A push to main has none and computes everything, as does a run by hand.

``python test/file_facts.py`` prints the test files that keep answers.
"""

from __future__ import annotations

import ast
import contextlib
import copy
import dis
import functools
import hashlib
import json
import os
import re
import sys
import time
import types
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, TypeVar

ROOT = Path(__file__).resolve().parent.parent
#: Code below these counts as the guard's own. The product does not: too much of it is
#: reachable from any name, and what it holds can be passed as an argument.
OWN = tuple(os.path.join(ROOT, name) + os.sep for name in ("test", "scripts"))
#: Answers of a function that changed since are removed after this long.
KEPT_SECONDS = 14 * 24 * 3600

Answer = TypeVar("Answer")


class NotPlain(TypeError):
    """An answer would depend on something that cannot be part of its key."""


def plain(value: Any) -> str:
    """*value* written the same way whenever it is equal; :class:`NotPlain` if it has an identity."""
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return repr(value)
    if isinstance(value, (tuple, list)):
        return f"[{','.join(map(plain, value))}]"
    if isinstance(value, (set, frozenset)):
        return f"{{{','.join(sorted(map(plain, value)))}}}"
    if isinstance(value, Mapping):
        return f"{{{','.join(sorted(f'{plain(k)}:{plain(v)}' for k, v in value.items()))}}}"
    if isinstance(value, re.Pattern):
        return f"re{plain((value.pattern, value.flags))}"
    if isinstance(value, type) and _is_foreign(value.__module__):
        return f"{value.__module__}.{value.__qualname__}"
    raise NotPlain(f"{value!r:.80} is not plain data")


def _is_foreign(module: str | None) -> bool:
    """Whether *module* is the standard library's, which only changes with the interpreter."""
    return (module or "builtins").partition(".")[0] in sys.stdlib_module_names


def _named(value: Any) -> str:
    """Which function, class or module *value* is; the line tells two of one name apart."""
    code = getattr(value, "__code__", None)
    line = code.co_firstlineno if code and code.co_filename.startswith(OWN) else ""
    kind = getattr(value, "__name__", None) or type(value).__qualname__
    name = getattr(value, "__qualname__", None) or kind
    return f"{getattr(value, '__module__', None)}.{name}:{line}"


class _Code:
    """Everything the answers of one function depend on besides its arguments."""

    def __init__(self, function: Callable[..., Any]) -> None:
        self.files: set[str] = set()
        self.values: dict[str, str] = {}
        #: Where each global was found, to notice a test that replaces one.
        self.read: list[tuple[Mapping[str, Any], str, Any]] = []
        #: Each value that can be changed in place, with a copy of what it was.
        self.copies: list[tuple[Any, Any]] = []
        self._seen: set[int] = set()
        self._add_function(function)
        digest = hashlib.sha256(repr(sys.version_info[:2]).encode())
        for file in sorted(self.files):
            digest.update(Path(file).read_bytes().replace(b"\r\n", b"\n"))
        digest.update(plain(self.values).encode("utf-8", "surrogatepass"))
        self.key = digest.hexdigest()[:24]

    def is_current(self) -> bool:
        return all(names.get(name) is value for names, name, value in self.read) and all(
            value == copied for value, copied in self.copies
        )

    def _add_function(self, function: Any) -> None:
        function = getattr(function, "__wrapped__", function)
        if id(function) in self._seen:
            return
        self._seen.add(id(function))
        where = f"{function.__module__}.{function.__qualname__}"
        file = function.__code__.co_filename
        if not file.startswith(OWN):
            if not _is_foreign(function.__module__):
                raise NotPlain(f"it runs {where}, which is not test code")
            return
        self.files.add(file)
        for name, cell in zip(function.__code__.co_freevars, function.__closure__ or ()):
            self._add(f"{where} closure {name}", cell.cell_contents)
        defaults = {
            **dict(enumerate(function.__defaults__ or ())),
            **(function.__kwdefaults__ or {}),
        }
        for name, default in defaults.items():
            self._add(f"{where} default {name}", default)
        names = function.__globals__
        for name, attributes in _globals_read(function.__code__):
            if name not in names or name[0] == "@":
                continue  # a builtin, or what pytest puts into a module to explain asserts
            value = names[name]
            self.read.append((names, name, value))
            path = name
            while isinstance(value, types.ModuleType) and attributes:
                if _is_foreign(value.__name__):
                    break
                path = f"{path}.{attributes[0]}"
                self.read.append((vars(value), attributes[0], vars(value).get(attributes[0])))
                value = getattr(value, attributes.pop(0))
            self._add(f"{function.__module__}.{path}", value)

    def _add(self, where: str, value: Any) -> None:
        """Count *value*, and that *where* stands for it: a test may put another in its place."""
        wrapped = getattr(value, "__wrapped__", value)
        if isinstance(wrapped, types.FunctionType):
            self._add_function(wrapped)
        elif isinstance(value, type) and not _is_foreign(value.__module__):
            self._add_class(value)
        elif isinstance(value, (types.ModuleType, types.BuiltinFunctionType)) and _is_foreign(
            value.__name__ if isinstance(value, types.ModuleType) else value.__module__
        ):
            pass
        else:
            try:
                self._add_value(where, value)
            except NotPlain as why:
                raise NotPlain(f"it reads {where}, and {why}") from None
            return
        self.values[where] = f"{_named(value)} {_named(wrapped)}"

    def _add_value(self, where: str, value: Any) -> None:
        self.values[where] = plain(value)
        with contextlib.suppress(TypeError):  # a read-only view has no copy, and needs none
            copied = copy.deepcopy(value)
            if copied is not value:
                self.copies.append((value, copied))

    def _add_class(self, cls: type) -> None:
        if id(cls) in self._seen:
            return
        self._seen.add(id(cls))
        file = getattr(sys.modules.get(cls.__module__), "__file__", None) or ""
        if not file.startswith(OWN):
            raise NotPlain(f"it uses {cls.__module__}.{cls.__qualname__}, which is not test code")
        self.files.add(file)
        for number, base in enumerate(cls.__bases__):
            self._add(f"{cls.__qualname__} base {number}", base)
        for name, member in vars(cls).items():
            self.read.append((vars(cls), name, member))
            for part in (member, *(getattr(member, n, None) for n in ("__func__", "fget"))):
                if isinstance(part, types.FunctionType) and part.__code__.co_filename == file:
                    self._add_function(part)
            if not name.startswith("__"):
                with contextlib.suppress(NotPlain, RecursionError):  # the file says what it is
                    self._add_value(f"{cls.__module__}.{cls.__qualname__}.{name}", member)


def _globals_read(code: types.CodeType) -> Iterator[tuple[str, list[str]]]:
    """Each global *code* and the functions in it read, and the attributes taken of it."""
    steps = list(dis.get_instructions(code))
    for number, step in enumerate(steps):
        if step.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
            attributes = []
            for after in steps[number + 1 :]:
                if after.opname not in ("LOAD_ATTR", "LOAD_METHOD"):
                    break
                attributes.append(after.argval)
            yield step.argval, attributes
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            yield from _globals_read(constant)


class _Answers:
    """The answers of one function, and the files they are kept in.

    Each process that adds to them writes a file of its own, with what it found in the files
    there were, and only then removes those. So two that save at once lose nothing: what one
    of them did not see stays in the other's file, until a later one has read both.
    """

    def __init__(self, function: Callable[..., Any]) -> None:
        self.code = _Code(function)
        self.name = f"{function.__module__}.{function.__qualname__}"
        directory = os.environ.get("KIROCREW_FILE_FACTS")
        self.folder = Path(directory) if directory else None
        self.known = self._stored()[0]
        self.new: dict[str, Any] = {}

    def _stored(self) -> tuple[dict[str, Any], list[Path]]:
        """``{key: answer}`` and the files it is from. In one each answer stands once, with
        the keys it belongs to."""
        known: dict[str, Any] = {}
        files = list(self.folder.glob(f"{self.name}-{self.code.key}*.json") if self.folder else ())
        for file in files:
            # Another process took it over, or it was cut short: computed again.
            with contextlib.suppress(OSError, ValueError, SyntaxError, AttributeError):
                rows = json.loads(file.read_text(encoding="utf-8")).items()
                known |= {
                    keys[at : at + 24]: answer
                    for answer, keys in [(ast.literal_eval(a), keys) for a, keys in rows]
                    for at in range(0, len(keys), 24)
                }
        return known, files

    def save(self) -> None:
        if self.folder is None or not self.new:
            return
        try:
            self._store(self.folder)
        except OSError as why:  # a full disk, say: the next run computes them again
            print(f"file_facts: the answers of {self.name} are not kept: {why}", file=sys.stderr)

    def _store(self, folder: Path) -> None:
        known, files = self._stored()
        rows: dict[str, list[str]] = {}
        for key, answer in {**known, **self.new}.items():
            rows.setdefault(repr(answer), []).append(key)
        folder.mkdir(parents=True, exist_ok=True)
        whole = folder / f"{self.name}-{self.code.key}.{uuid.uuid4().hex[:12]}.json"
        part = whole.with_suffix(".part")
        try:
            part.write_text(json.dumps({a: "".join(keys) for a, keys in rows.items()}), "utf-8")
            part.replace(whole)  # rename-ok: an answer that is not kept is computed again
        except OSError:
            part.unlink(missing_ok=True)
            raise
        self.new.clear()
        for other in folder.glob(f"{self.name}-*.json"):
            # Another process removed it first or, on Windows, is reading it.
            with contextlib.suppress(OSError):
                if other in files or other.stat().st_mtime < time.time() - KEPT_SECONDS:
                    other.unlink()


_answers: dict[Callable[..., Any], _Answers] = {}


@functools.lru_cache(maxsize=256)
def _written_once(arguments: tuple[Any, ...]) -> str:
    return plain(arguments)


def _written(arguments: tuple[Any, ...]) -> str:
    try:
        return _written_once(arguments)
    except TypeError:  # an argument that can change, such as a dict
        return plain(arguments)


def _can_be_written(answer: Any) -> bool:
    try:
        return bool(ast.literal_eval(repr(answer)) == answer)
    except (ValueError, SyntaxError):
        return False


def per_text(function: Callable[..., Answer]) -> Callable[..., Answer]:
    """Call ``function(text, *arguments)`` once for each text; see the module's docstring."""

    @functools.wraps(function)
    def answered(text: str, *arguments: Any) -> Answer:
        answers = _answers.get(function)
        if answers is None or not answers.code.is_current():
            try:
                answers = _answers[function] = _Answers(function)
            except NotPlain as why:
                raise NotPlain(f"{function.__qualname__} cannot be per_text: {why}") from None
        said = text.encode("utf-8", "surrogatepass")
        digest = hashlib.blake2b(said, digest_size=12)
        if arguments:
            digest.update(b"\0" + _written(arguments).encode("utf-8", "surrogatepass"))
        key = digest.hexdigest()
        if key not in answers.known:
            answer = function(text, *arguments)
            if not _can_be_written(answer):
                raise NotPlain(f"{answers.name} answers {answer!r:.80}, which is not plain data")
            answers.known[key] = answers.new[key] = answer
        # A copy: the caller may change what it gets.
        return copy.deepcopy(answers.known[key])

    return answered


def save() -> None:
    """Keep what this process found out, and forget it."""
    for answers in _answers.values():
        answers.save()
    _answers.clear()


_IMPORT = re.compile(r"^[ \t]*(?:from|import)\b[^#\n(]*(?:\([^)]*\))?", re.MULTILINE)


def test_files(folder: Path = ROOT / "test") -> list[str]:
    """The test files that keep answers, themselves or through a helper they import."""
    imported = {
        path: set(re.findall(r"\w+", " ".join(_IMPORT.findall(path.read_text("utf-8")))))
        for path in folder.rglob("*.py")
    }
    users: set[Path] = set()
    names = {"file_facts"}
    while found := {path for path in imported.keys() - users if imported[path] & names}:
        users |= found
        names = {path.stem for path in found if not path.name.startswith("test_")}
    return sorted(
        path.relative_to(folder.parent).as_posix()
        for path in users
        if path.name.startswith("test_")
    )


if __name__ == "__main__":
    print("\n".join(test_files()))
