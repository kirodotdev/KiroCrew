"""Note which functions, files and classes of the repository a Python program uses.

`Tracer` watches the process it is installed in. `scripts/ci_test_deps_record.py`
installs it in the recording run: first while modules are imported, then
around each test. A Python process that a test starts is watched too, by `attach`:

    python scripts/ci_test_deps_trace.py

writes a `.pth` file into the interpreter's site-packages that calls it at each
start. Only for a machine that is thrown away after the recording.

What is noted is a key, a tuple of three strings:

    ("ran", path, function)        the function's code ran: `function_of`
    ("read", path, "")             the file was opened by something other than an import
    ("listed", directory, "")      the directory's entries were listed
    ("probed", path, "")           it was asked whether the file or directory is there
    ("fields", path, class)        a library function listed the class's fields
    ("members", path, class)       ... or all its members
    ("imported", path, "")         the module was imported by its name, in a string
    ("asked", question, "")        it had the files looked through for certain words
    ("program", use, "")           it started a program whose reads are not seen

Paths are relative to the repository. Nothing else is noted: what happens outside
the repository cannot be changed by a commit to it. The files that are looked through to
answer a question (`ci_test_deps_words.py`) are not noted as opened or listed.

Needs `sys.monitoring` (Python 3.12). An event is switched off where it fired, so
a function costs its first call only, until `restart` arms them all again.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import os
import re
import shutil
import sys
import sysconfig
import threading
from collections.abc import Callable
from types import CodeType, FrameType
from typing import Any

Key = tuple[str, str, str]

TOOL_ID = 4
MODULE = "<module>"
#: Where the Python processes a test starts find it, and leave what they used. A recording that
#: a test of the recorder makes has a directory of its own.
PROCESSES_ENV = "KIROCREW_TEST_DEPS_PROCESSES"
PROCESSES = os.environ.get(PROCESSES_ENV) or "/dev/shm/kirocrew-test-deps"
#: The uses of a program that `_program` tells apart.
GIT_FILES = "git file list"
GIT_CONTENT = "git content"
#: Followed by a directory the program can take files from: a top-level one, or "." for the
#: files beside those, such as the `Makefile`.
FOREIGN = "other program in "
UNTRACED = "untraced python"

#: Parts of the checkout no commit changes.
_NOT_SOURCE = (".git/", ".venv/", "build/", "website/node_modules/")
#: Library functions that list a class: the local variable that holds it, and what they list.
#: The last one is given the name of a module.
_LISTERS = {
    ("dataclasses", "fields"): ("class_or_instance", "fields"),
    ("dataclasses", "_recursive_repr.<locals>.wrapper"): ("self", "fields"),
    ("inspect", "_getmembers"): ("object", "members"),
    ("inspect", "classify_class_attrs"): ("cls", "members"),
    ("inspect", "_signature_from_callable"): ("obj", "fields"),
    ("inspect", "get_annotations"): ("obj", "fields"),
    ("typing", "get_type_hints"): ("obj", "fields"),
    ("enum", "EnumType.__iter__"): ("cls", "fields"),
    ("enum", "EnumType.__reversed__"): ("cls", "fields"),
    ("enum", "EnumType.__len__"): ("cls", "fields"),
    ("enum", "EnumType.__members__"): ("cls", "fields"),
    ("importlib/__init__", "import_module"): ("name", "imported"),
}
_LIBRARY = os.path.dirname(os.__file__) + os.sep
#: Where the interpreter is that `main` prepares.
_INTERPRETERS = os.path.dirname(os.path.abspath(sys.executable))
#: Files that open a file for whoever called them.
_PASSED_ON = tuple(
    _LIBRARY + name
    for name in (
        "tokenize.py",
        "codecs.py",
        "linecache.py",
        "pathlib.py",
        "genericpath.py",
        "posixpath.py",
    )
)
#: Who opens a Python file without wanting its text: an import, a report that quotes a line, or
#: this file.
_IGNORED = ("<frozen importlib.", _LIBRARY + "traceback.py", _LIBRARY + "warnings.py", __file__)
_PATHLIB = _LIBRARY + "pathlib.py"
_REWRITE = os.sep.join(("_pytest", "assertion", "rewrite.py"))
_MODULE_ENDS = (".py", "/__init__.py")
#: The event `test/source_corpus.py` raises around each look at a file it was not asked for.
UNSEEN = "kirocrew.unseen"
#: The event raised here for the calls of `os` that look at a path without an event of their own.
PROBED = "kirocrew.probed"
_PROBES = ("stat", "lstat", "access")
#: Who wants to know of a path no more than whether there is such a file or directory. Anyone else
#: can depend on the size or the time of a file, which its content decides.
_ASKS_WHETHER = frozenset(
    "exists lexists isfile isdir islink ismount is_file is_dir is_symlink access".split()
)
#: They take a path apart to resolve it, whether it exists or not.
_RESOLVERS = frozenset({"_joinrealpath", "realpath"})

#: git commands that answer from the configuration, and two that no test's result depends on,
#: though their answer differs at every commit: a gateway names its own version when it starts,
#: and a pytest session compares `git status` at its two ends (`test/conftest_floor_tmp.py`).
_GIT_NEUTRAL = re.compile(
    r"(config|rev-parse|credential|(--)?version|symbolic-ref|var|remote|worktree|branch|init|clone"
    r"|check-ref-format|ls-remote|--exec-path)( |$)"
    r"|ls-files -s -z --full-name|diff --no-ext-diff --no-textconv --no-color HEAD -- "
    r"|status --porcelain -z --untracked-files=all --no-renames$|$"
)
_GIT_VALUE_OPTIONS = frozenset(
    {"-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--exec-path"}
)


def function_of(code: CodeType) -> str:
    """The first line and the name of a function; `<module>` for code outside one.

    The line says which function of the file it is: the product puts functions into classes
    and renames their code to match (`kiro_crew._facade_compose`). The name is for code that
    was compiled from a piece of the file.
    """
    if not code.co_flags & inspect.CO_OPTIMIZED:
        return MODULE
    return f"{code.co_firstlineno} {code.co_qualname}"  # type: ignore[attr-defined]


class Tracer:
    """Calls *emit* with each key the process uses, while it is `on`."""

    def __init__(self, root: str, emit: Callable[[Key], None]) -> None:
        self.root = os.path.join(root, "")
        self.emit = emit
        self.on = False
        #: While modules are imported: the module bodies that are running, innermost last.
        self.importing: list[str] | None = None
        #: What an event of a code object means; keeps the object, so that its id stays its own.
        self._codes: dict[int, tuple[CodeType, Key | tuple[str, str] | None]] = {}
        self._listed: dict[type, list[tuple[str, str]]] = {}
        #: The threads that look for the answer to a question right now.
        self._unseen: set[int] = set()
        tops = [entry.name for entry in os.scandir(root) if entry.is_dir()]
        self._tops = re.compile(rf"(?<![\w.-])({'|'.join(map(re.escape, tops)) or '(?!)'})/")
        self._itself = re.compile(re.escape(self.root[:-1]) + r"/?(?![\w./-])")

    def install(self) -> None:
        """Start watching. The audit hook stays for the life of the process."""
        monitoring = sys.monitoring  # type: ignore[attr-defined]
        events = monitoring.events
        monitoring.use_tool_id(TOOL_ID, "ci-test-deps")
        monitoring.register_callback(TOOL_ID, events.PY_START, self._started)
        monitoring.register_callback(TOOL_ID, events.PY_RETURN, self._returned)
        monitoring.register_callback(TOOL_ID, events.PY_UNWIND, self._unwound)
        self._disable = monitoring.DISABLE
        sys.addaudithook(self._audit)
        for name in _PROBES:
            _announce(name)

    def watch_imports(self) -> None:
        """Note, per statement that runs when a module is imported, what it uses."""
        events = sys.monitoring.events  # type: ignore[attr-defined]
        self.importing = []
        self._set_events(events.PY_START | events.PY_RETURN | events.PY_UNWIND)
        self.on = True

    def watch_tests(self) -> None:
        self.importing = None
        self._set_events(sys.monitoring.events.PY_START)  # type: ignore[attr-defined]
        self.on = True

    def _set_events(self, events: int) -> None:
        sys.monitoring.set_events(TOOL_ID, events)  # type: ignore[attr-defined]
        self.restart()

    def restart(self) -> None:
        """Note again what was noted before."""
        sys.monitoring.restart_events()  # type: ignore[attr-defined]

    def relative(self, path: str) -> str | None:
        """*path* relative to the repository, or None for a file no commit changes."""
        if not path.startswith(self.root):
            return None
        rest = path[len(self.root) :]
        return None if rest.startswith(_NOT_SOURCE) or "__pycache__" in rest else rest

    # -- code ---------------------------------------------------------------------

    def _started(self, code: CodeType, _offset: int) -> Any:
        known = self._codes.get(id(code))
        if known is None:
            known = self._codes[id(code)] = (code, self._meaning(code))
        meaning = known[1]
        if meaning is None:
            return self._disable
        if len(meaning) == 2:
            if self.on and self.importing != []:  # not pytest importing a conftest
                note = self._note_imported if meaning[1] == "imported" else self._note_listed
                note(sys._getframe(1), *meaning)
            return None  # it may list another class the next time
        if self.importing is None:
            if self.on:
                self.emit(meaning)
            return self._disable
        if threading.current_thread() is threading.main_thread():
            if code.co_name == MODULE:
                self.importing.append(meaning[1])
            elif self.importing and meaning[2] != MODULE:
                self.emit(meaning)
        return None

    def _meaning(self, code: CodeType) -> Key | tuple[str, str] | None:
        name = code.co_filename
        path = self.relative(name)
        if path is not None:
            return ("ran", path, function_of(code))
        if name.startswith(_LIBRARY) and name.endswith(".py"):
            return _LISTERS.get((name[len(_LIBRARY) : -3], code.co_qualname))  # type: ignore[attr-defined]
        return None

    def _returned(self, code: CodeType, *_args: Any) -> Any:
        if code.co_name != MODULE:
            return self._disable
        self._unwound(code)
        return None

    def _unwound(self, code: CodeType, *_args: Any) -> None:
        """A module body ended."""
        if self.importing and code.co_name == MODULE:
            if self.relative(code.co_filename) == self.importing[-1]:
                self.importing.pop()

    def statement(self) -> tuple[str, int]:
        """The module whose body is running, and the line it is at (0: not in its body)."""
        assert self.importing
        module = self.importing[-1]
        file = self.root + module
        frame: FrameType | None = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_name == MODULE and frame.f_code.co_filename == file:
                return module, frame.f_lineno
            frame = frame.f_back
        return module, 0

    def _note_listed(self, frame: FrameType, variable: str, what: str) -> None:
        caller = frame.f_back
        for _ in range(3):
            if caller is None or caller.f_code.co_name == "_process_class":
                return  # `@dataclass` writes the docstring of the class it is making
            caller = caller.f_back
        subject = frame.f_locals.get(variable)
        cls = subject if isinstance(subject, type) else type(subject)
        found = self._listed.get(cls)
        if found is None:
            found = self._listed[cls] = [
                (path, base.__qualname__)
                for base in cls.__mro__
                if (path := self._home(base)) is not None and "<" not in base.__qualname__
            ]
        for path, name in found:
            self.emit((what, path, name))

    def _home(self, cls: type) -> str | None:
        return self._file_of(cls.__module__)

    def _file_of(self, module: str) -> str | None:
        file = getattr(sys.modules.get(module), "__file__", None)
        return self.relative(file) if isinstance(file, str) else None

    def _note_imported(self, frame: FrameType, variable: str, what: str) -> None:
        name = frame.f_locals.get(variable)
        if isinstance(name, str):
            stem = name.replace(".", "/")
            places = [f"{top}{stem}{end}" for top in ("src/", "test/", "") for end in _MODULE_ENDS]
            path = self._file_of(name) or next(
                (place for place in places if os.path.isfile(self.root + place)), None
            )
            if path:
                self.emit((what, path, ""))

    # -- files and programs ---------------------------------------------------------

    def _audit(self, event: str, args: tuple) -> None:
        if event == UNSEEN:
            (self._unseen.add if args[0] else self._unseen.discard)(threading.get_ident())
            return
        if not self.on or event not in _AUDITED or threading.get_ident() in self._unseen:
            return
        if self.importing is not None:
            if not self.importing or threading.current_thread() is not threading.main_thread():
                return
        try:
            _AUDITED[event](self, *args)
        except (ValueError, TypeError, OSError, UnicodeError, IndexError):
            pass  # an argument of a shape the event does not document names no file

    def _opened(self, name: Any, *_args: Any) -> None:
        path = self._local(name)
        if path is None or (path.endswith(".py") and not _reads_for_itself(sys._getframe(2))):
            return
        # `os.open` may mean a name inside a directory it has open; the event does not say so.
        found = os.path.isabs(name) or os.path.isfile(self.root + path)
        self.emit(("read" if found else "probed", path, ""))

    def _listed_directory(self, path: Any = None, *_args: Any) -> None:
        path = self._local(os.getcwd() if path in (None, "") else path, directory=True)
        if path and _reads_for_itself(sys._getframe(2)):
            self.emit(("listed", path, ""))

    def _probed(self, name: Any, call: str) -> None:
        path = self._local(os.fspath(name) if isinstance(name, os.PathLike) else name)
        caller = sys._getframe(3)
        if not path or caller.f_code.co_name in _RESOLVERS or not _reads_for_itself(caller):
            return
        self.emit(("probed", path, ""))
        asking = {call, caller.f_code.co_name}
        if (
            caller.f_code.co_filename == _PATHLIB and caller.f_back
        ):  # `Path.exists` calls `Path.stat`
            asking.add(caller.f_back.f_code.co_name)
        if not asking & _ASKS_WHETHER:
            self.emit(("read", path, ""))

    def _asked(self, root: str, question: str) -> None:
        if os.path.join(root, "") == self.root:
            self.emit(("asked", question, ""))

    def _local(self, path: Any, directory: bool = False) -> str | None:
        if not isinstance(path, (str, bytes)):
            return None  # an open file descriptor: the open itself was seen
        full = os.path.abspath(os.fsdecode(path))
        if directory:
            found = self.relative(os.path.join(full, ""))
            return None if found is None else found.rstrip("/") or "."
        return self.relative(full)

    def _program(self, program: Any, argv: Any, cwd: Any = None, env: Any = None) -> None:
        words = [argv] if isinstance(argv, (str, bytes, os.PathLike)) else list(argv)
        words = [os.fsdecode(w) if isinstance(w, (bytes, os.PathLike)) else str(w) for w in words]
        # What runs, what it is called, and what it is told: each can be a file of the repository.
        given = list(dict.fromkeys([*([os.fsdecode(program)] if program else []), *words]))
        name = os.path.basename(given[0])
        if name == "exe":  # /proc/self/exe
            name = os.path.basename(words[0])
        where = os.path.abspath(os.getcwd() if cwd is None else os.fsdecode(cwd))
        if name == "git":
            use = _git_use(words, where, self.root)
            if use:
                self.emit(("program", use, ""))
            return
        inside = os.path.join(where, "").startswith(self.root)
        named = [path for w in given for path in self._named(w, where if inside else None)]
        told = bool(named) or any(map(self._itself.search, given[1:]))
        for path in named:
            self.emit(("read", path, ""))
        inside = inside or told
        if re.fullmatch(r"python[\d.]*", name):
            options = [w for w in words[1:5] if w.startswith("-") and not w.startswith("--")]
            flags = "".join(options).partition("c")[0]
            path = (os.environ if env is None else env).get("PATH", os.defpath)
            found = shutil.which(given[0], path=path)
            # Without site-packages there is no tracer, nor in another interpreter than this one.
            # That with -I finds nothing of the repository by itself, but it can be told where it is.
            ours = found and os.path.dirname(os.path.abspath(found)) == _INTERPRETERS
            if told and not ours or "S" in flags and ("I" not in flags or told):
                self.emit(("program", UNTRACED, ""))
        elif inside:
            for top in self._reached(given, where):
                self.emit(("program", FOREIGN + top, ""))

    def _reached(self, words: list[str], where: str) -> set[str]:
        """The top-level directories of the repository a program can take files from, as in
        `FOREIGN`: where it is and where it runs, what its arguments name, and what it or a
        script among them mentions."""
        texts = [" ".join(words)]
        for word in words:
            for path in filter(os.path.isfile, map(self.root.__add__, self._named(word, where))):
                with contextlib.suppress(OSError):
                    with open(path, encoding="utf-8", errors="replace") as file:
                        texts.append(file.read(200_000))
        inside = self.relative(os.path.join(where, ""))
        tops = {found for text in texts for found in self._tops.findall(text)}
        if inside == "" or self._itself.search(texts[0]):
            tops.add(".")
        return tops | ({inside.partition("/")[0]} if inside else set())

    def _named(self, word: str, where: str | None) -> list[str]:
        """Repository paths one argument of a program names."""
        found = [
            path
            for rest in word.split(self.root)[1:]
            if (path := self.relative(self.root + re.split(r"[\s'\";:,]", rest, maxsplit=1)[0]))
        ]
        if where and not found and len(word) < 300 and word[:1] != "-" and "\n" not in word:
            full = os.path.normpath(os.path.join(where, word))
            path = self.relative(full)
            if path and os.path.lexists(full):
                found.append(path)
        return [path.rstrip("/") for path in found]


_AUDITED: dict[str, Callable[..., None]] = {
    "kirocrew.asked": Tracer._asked,
    PROBED: Tracer._probed,
    "open": Tracer._opened,
    "ctypes.dlopen": Tracer._opened,
    "os.listdir": Tracer._listed_directory,
    "os.scandir": Tracer._listed_directory,
    "subprocess.Popen": Tracer._program,
    "os.posix_spawn": lambda tracer, path, argv, env: tracer._program(path, argv, env=env),
    "os.exec": lambda tracer, path, argv, env: tracer._program(path, argv, env=env),
}


def _announce(name: str) -> None:
    """Have a function of `os` raise `PROBED` with the path it is given."""
    real = getattr(os, name)
    if hasattr(real, "__wrapped__"):
        return

    @functools.wraps(real)
    def probe(path: Any, *args: Any, **kwargs: Any) -> Any:
        sys.audit(PROBED, path, name)
        return real(path, *args, **kwargs)

    # What the function can do is looked up in these sets.
    for able in (os.supports_dir_fd, os.supports_fd, os.supports_follow_symlinks):
        if real in able:
            able.add(probe)
    if real in os.supports_effective_ids:
        os.supports_effective_ids.add(probe)
    setattr(os, name, probe)


def _reads_for_itself(frame: FrameType | None) -> bool:
    """Whether whoever opened a file wants its content: see `_IGNORED`."""
    for _ in range(12):
        if frame is None:
            return True
        name = frame.f_code.co_filename
        if name.startswith(_IGNORED) or name.endswith(_REWRITE):
            return False
        if name not in _PASSED_ON and not name.startswith("<frozen "):
            return True
        frame = frame.f_back
    return True


def _git_use(words: list[str], where: str, root: str) -> str | None:
    """What a git command that works in the repository depends on, beside its configuration."""
    index = 1
    while index < len(words) and words[index].startswith("-"):
        option = words[index]
        value = words[index + 1] if index + 1 < len(words) else ""
        name, _, joined = option.partition("=")
        if name in ("-C", "--git-dir", "--work-tree"):
            where = os.path.normpath(os.path.join(where, joined or value))
        index += 2 if option == "-C" or option in _GIT_VALUE_OPTIONS else 1
    command = " ".join(words[index : index + 9])
    if not os.path.join(where, "").startswith(root) or _GIT_NEUTRAL.match(command):
        return None
    lists = words[index] == "ls-files" and not {"-s", "--stage", "-m", "-d", "--modified"} & set(
        words[index:]
    )
    return GIT_FILES if lists else GIT_CONTENT


# -- a Python process that a test started ---------------------------------------------


def owner_file(directory: str, pid: int) -> str:
    """Names the test whose process *pid* is. Its children find it by their ancestors' ids."""
    return os.path.join(directory, f"test-{pid}")


def attach(directory: str) -> None:
    """Watch this process if a test started it, and write down what it uses as it goes."""
    if sys.monitoring.get_tool(TOOL_ID) is not None:  # type: ignore[attr-defined]
        return  # A program that calls `site` again runs its `.pth` files again.
    if any(word.startswith("--test-deps-dir") for word in sys.orig_argv):
        return  # It records for itself.
    found = _owner(directory)
    if found is not None:
        owner, root = found
        tracer = Tracer(root, writer(directory, owner))
        tracer.install()
        tracer.watch_tests()


def writer(directory: str, owner: str) -> Callable[[Key], None]:
    """Writes each new key to this process's file of the test in process *owner*, at once: a
    process that is killed keeps what it had written."""
    file = os.path.join(directory, f"{owner}.{os.getpid()}.keys")
    log = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
    seen: set[Key] = set()

    def write(key: Key) -> None:
        if key not in seen:
            seen.add(key)
            os.write(log, ("\t".join(key) + "\n").encode("utf-8", "surrogateescape"))

    return write


def _owner(directory: str) -> tuple[str, str] | None:
    """The id of the test process this one descends from, and the repository it runs in."""
    pid = os.getpid()
    for _ in range(12):
        try:
            with open(owner_file(directory, pid), encoding="utf-8") as file:
                return str(pid), file.read()
        except OSError:
            pass
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as file:
                pid = int(file.read().rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            return None
        if pid <= 1:
            return None
    return None


def collect(directory: str, pid: int) -> set[Key]:
    """What the Python processes started by the test in process *pid* used; removes their files."""
    keys: set[Key] = set()
    for name in os.listdir(directory):
        if name.startswith(f"{pid}.") and name.endswith(".keys"):
            path = os.path.join(directory, name)
            with open(path, encoding="utf-8", errors="surrogateescape") as file:
                for line in file:
                    parts = line.rstrip("\n").split("\t")
                    if len(parts) == 3:
                        keys.add((parts[0], parts[1], parts[2]))
            os.unlink(path)
    return keys


def main() -> int:
    """Have every later start of this interpreter call `attach`."""
    here = os.path.dirname(os.path.abspath(__file__))
    file = os.path.join(sysconfig.get_path("purelib"), "ci-test-deps.pth")
    with open(file, "w", encoding="utf-8") as out:
        out.write(
            f"import sys; sys.path.append({here!r}); import ci_test_deps_trace; "
            f"sys.path.remove({here!r}); ci_test_deps_trace.attach({PROCESSES!r})\n"
        )
    print(f"wrote {file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
