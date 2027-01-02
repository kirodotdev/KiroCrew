"""What each chat helper server holds once it has booted and answered a chat's first calls.

Every chat runs its own helper servers (``mcp-core``, ``mcp-guide``, ``mcp-cron``,
``mcp-dashboard``, and ``mcp-work``, ``mcp-panel``, ``mcp-mate``), and each keeps every
module it imported for the chat's whole life. Their sum after the first calls is the
"helper memory per chat" reading, which lazy imports brought to within about 1.4 MB of
its 250 MB goal. One new eager import on a boot or first-call path is enough to pass it,
and one on a path every server shares (``kiro_crew.security``, ``mcp_shared``,
``mcp_entry``) is paid seven times a chat.

Each check starts the server the way a chat does (``argv`` is the bare command, so
``kiro_crew.mcp_no_openssl`` applies), runs its entry function and stdio loop on
``initialize``, ``tools/list`` and the calls a chat sends first (none for the three that
are mostly idle), and reads what is loaded. RSS is too noisy for CI, so the modules stand
in for it:

- A named list (:data:`FORBIDDEN_AFTER_THE_FIRST_CALLS`) says which known heavy graph came
  back. It holds on every platform.
- :data:`BASELINE_FILE` lists, per server, what is loaded then beyond a bare ``-S``
  interpreter's startup set: each ``kiro_crew`` module by name, and each other top-level
  package (``xml``, ``croniter``), since submodules of the standard library and of
  unpinned dependencies move between releases; build and private names
  (``_sysconfigdata_*``, ``_cython_*``, ``_uuid``) are left out. The measured process
  adds the interpreter's site directories to its hook-free ``-S`` search path; no
  ``.pth`` import line, ``sitecustomize`` or ``usercustomize`` hook runs in it, so host
  startup hooks cannot enter the baseline. A module or package loaded now
  that the list lacks fails, however small. A ``kiro_crew`` module the list holds that does not load
  fails too, so the list stays exact: loading fewer modules is the goal, and the change
  that does it lowers the list in the same PR (run ``--update``), the way the repository's
  other ratchets click (``test_wait_discipline_ratchet``), so a dropped module cannot come
  back unseen. The record is one line per module, so two changes
  that each add a module edit different lines and both land checked; there is no shared
  total or headroom to use up. It holds on :data:`BASELINE_PLATFORM`, the CI lane the
  list is read on; ``--update`` refuses to run anywhere else.

A module list cannot see a module that grows, so one more check compares this change
with its merge base: it compiles each server's listed ``kiro_crew`` modules at the base
and here, with the same Python (``-OO``, no line tables, then the length of
``marshal.dumps``, see :func:`_code_bytes`), and fails when this change grows one
server's start-up code by more than :data:`CODE_GROWTH_BYTES`, unless the pull request
body has a ``Helper code growth: <why>`` line. No size is stored, so nothing on ``main``
goes stale and a change that was green cannot turn ``main`` red. Not seen: many changes
that each grow a server by less than the limit (the daily helper memory reading shows
their sum), and memory a module builds at import from small code (a large computed
table); that is the price of not reading RSS.

A failure names the import that began each new graph. Move that import into the function
that needs it (a lazy import), or, when the module must load there (a line-cap split
moves code into one, for instance), refresh the list on purpose and say why in the PR::

    PYTHONPATH=src python test/test_mcp_helper_after_first_calls_budget.py --update

Refresh it on Linux with Python 3.12, in a virtual environment installed the way the
Backend Tests job installs one (``uv pip install -e ".[voice,desktop,otlp]" --group dev``):
a venv without an optional dependency drops that package's line, and CI then fails on it.
"""

from __future__ import annotations

import contextlib
import http.server
import importlib.util
import json
import marshal
import os
import re
import site
import socketserver
import subprocess
import sys
import threading
import types
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_mcp_slim_entry import _child_env

from kiro_crew import mcp_no_openssl
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

# Keep interpreter cold starts on one worker and the module-scoped readings shared.
pytestmark = pytest.mark.xdist_group(name="mcp_helper_after_first_calls_budget")

BASELINE_FILE = Path(__file__).resolve().parent / "mcp_helper_after_first_calls_baseline.json"

#: The interpreter the baseline is read on and held on: the Linux CI lane.
BASELINE_PLATFORM = "linux 3.12"

#: How much one pull request may grow one server's start-up ``kiro_crew`` code (see
#: :func:`_code_bytes`) without saying why. Both sides are compiled by the same Python,
#: so an unchanged module gives the same bytes and the limit is not room for noise:
#: about one or two new functions of the size the start-up modules hold.
CODE_GROWTH_BYTES = 2 * 1024

#: The pull request body line that lets one change grow past :data:`CODE_GROWTH_BYTES`.
_GROWTH_OPT_OUT = re.compile(r"^[ \t>*-]*Helper code growth:[ \t]*(\S.*)$", re.I | re.M)

#: Set to a revision to measure against it instead of the merge base.
_GROWTH_BASE_ENV = "HELPER_CODE_GROWTH_BASE"

_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "ratchet_scope", _ROOT / "scripts" / "ratchet_scope.py"
)
assert _SPEC is not None and _SPEC.loader is not None
ratchet_scope = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ratchet_scope)

#: server -> the calls a chat sends it first (the whole-chat rig's workload). The three
#: with no calls are read idle: booted, listed, handlers imported.
CALLS: dict[str, tuple[tuple[str, dict], ...]] = {
    "mcp-core": (
        ("resource_status", {}),
        ("spawn_list", {}),
        ("memory_recall", {"query": "what did we decide"}),
    ),
    "mcp-cron": (("cron_list", {}),),
    "mcp-dashboard": (("chat_folder_tree", {}),),
    "mcp-guide": (("find_ui", {"query": "where is the model setting"}),),
    "mcp-mate": (),
    "mcp-panel": (),
    "mcp-work": (),
}

#: OpenSSL stays out of every helper (``mcp_no_openssl``) unless a ``kirocrew.plugins``
#: companion is installed, which keeps it by design (``mcp_no_openssl.policy_signal``).
OPENSSL = ("_hashlib", "_ssl", "ssl")
_COMPANION_HERE = mcp_no_openssl._companion_installed()

#: Never loaded by any helper's boot and first calls: the cloud and HTTP client stacks,
#: the local model runtimes, ``jsonschema`` (``config.schema_check`` replaced it),
#: OpenSSL, and the package graphs only another kind of call needs.
_NEVER = (() if _COMPANION_HERE else OPENSSL) + (
    "aiohttp",
    "awscrt",
    "boto3",
    "botocore",
    "faiss",
    "jsonschema",
    "llama_cpp",
    "multiprocessing",
    "numpy",
    "slack_sdk",
    "usearch",
    "kiro_crew.acp.client",
    "kiro_crew.autonudge",
    "kiro_crew.channel",
    "kiro_crew.cli",
    "kiro_crew.context",
    "kiro_crew.history_consolidation",
    "kiro_crew.llm_helpers",
    "kiro_crew.mcp_gateway.manager",
    "kiro_crew.security.argv_floor",
    "kiro_crew.session",
    "kiro_crew.subagent",
)
#: Also never loaded by the servers that keep no database and do not reach the core
#: server's graph: the conversation store, the hook and roster graph, the validation
#: facade, memory and embeddings, telemetry.
_SMALL = (
    "kiro_crew.embeddings",
    "kiro_crew.history",
    "kiro_crew.hooks",
    "kiro_crew.knowledge",
    "kiro_crew.mcp_core",
    "kiro_crew.members",
    "kiro_crew.skills",
    "kiro_crew.validation",
    "opentelemetry",
    "pysqlite3",
    "sqlite3",
)
#: And by the servers that never read a schedule: the cron engine, its date stack, and the
#: sandbox planner (``sandbox_tiers`` imports ``sandbox_plan`` only where it builds a plan).
_NO_SCHEDULE = (
    "croniter",
    "dateutil",
    "kiro_crew.cron",
    "kiro_crew.sandbox",
    "kiro_crew.sandbox_plan",
    "pytz",
    "zoneinfo",
)

FORBIDDEN_AFTER_THE_FIRST_CALLS: dict[str, tuple[str, ...]] = {
    "mcp-core": _NEVER,
    "mcp-cron": _NEVER + _SMALL,
    "mcp-dashboard": _NEVER + _SMALL + _NO_SCHEDULE,
    "mcp-guide": _NEVER + _SMALL + _NO_SCHEDULE,
    "mcp-mate": _NEVER + _SMALL + _NO_SCHEDULE,
    "mcp-panel": _NEVER + _SMALL + _NO_SCHEDULE,
    "mcp-work": _NEVER + _SMALL + _NO_SCHEDULE,
}

#: Loaded by then, so the check is not blind: each server's handlers.
HANDLERS = {
    "mcp-core": "kiro_crew.mcp_core",
    "mcp-cron": "kiro_crew.mcp_cron",
    "mcp-dashboard": "kiro_crew.mcp_dashboard",
    "mcp-guide": "kiro_crew.mcp_guide",
    "mcp-mate": "kiro_crew.mcp_mate",
    "mcp-panel": "kiro_crew.mcp_panel",
    "mcp-work": "kiro_crew.mcp_work",
}

_MARK = "AFTER-FIRST-CALLS "
#: The first id of the ``tools/call`` requests; ``initialize`` is 1 and ``tools/list`` 2.
_FIRST_CALL_ID = 10

# shortcut: a dependency reachable only through a plain .pth path line other than src is
# not on the measured path; read .pth path lines (never import lines) if one appears.
_SITE_DIRS = site.getsitepackages()

#: ``argv`` is ``["-c", "<command>"]``, the shape the package's ``__init__`` reads to
#: start a server without OpenSSL. ``-S`` keeps startup hooks out and the probe adds the
#: interpreter's site directories back. A finder records who imported each module, for
#: the failure message. The server then runs as a chat runs it: the entry, its entry
#: function and its stdio loop, which answers the requests the test writes to stdin and
#: returns at EOF. What is loaded then is the reading.
_PROBE = f"""
import sys
sys.path.extend({_SITE_DIRS!r})

startup = set(sys.modules)
importers = {{}}


class _Who:
    def find_spec(self, name, path=None, target=None):
        if name not in importers:
            frame = sys._getframe(1)
            while frame is not None and (
                frame.f_code.co_filename.startswith("<frozen")
                or frame.f_globals.get("__name__", "").startswith("importlib")
                or frame.f_globals.get("__name__") == __name__
            ):
                frame = frame.f_back
            importers[name] = frame.f_globals.get("__name__", "?") if frame else "?"
        return None


sys.meta_path.insert(0, _Who())

import json, os
from kiro_crew import mcp_entry

server = mcp_entry.slim_server([sys.argv[1]])
assert server is not None, sys.argv[1]
server()
modules = {{}}
for name, module in sorted(sys.modules.items()):
    if module is None:
        continue  # marked absent (mcp_no_openssl), not loaded
    path = getattr(module, "__file__", None) or ""
    try:
        size = os.path.getsize(path) if path.endswith(".py") else 0
    except OSError:
        size = 0
    modules[name] = [size, importers.get(name, "")]
shim = sys.modules.get("kiro_crew._sqlite_compat")
driver = shim.sqlite3.__name__ if shim else ""
reading = {{"modules": modules, "startup": sorted(startup), "driver": driver}}
sys.stderr.write({_MARK!r} + json.dumps(reading) + "\\n")
"""


def _requests(command: str) -> str:
    """The frames a chat sends *command* first: ``initialize``, ``tools/list``, its calls."""
    frames: list[dict] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "first-call", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    frames += [
        {
            "jsonrpc": "2.0",
            "id": _FIRST_CALL_ID + index,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        for index, (name, args) in enumerate(CALLS[command])
    ]
    return "".join(json.dumps(frame) + "\n" for frame in frames)


def _answers(stdout: Path) -> dict[int, dict]:
    """The responses *stdout* holds so far, by id."""
    answers = {}
    for line in stdout.read_text(encoding="utf-8").splitlines():
        if line.startswith("{"):
            with contextlib.suppress(ValueError):
                frame = json.loads(line)
                if isinstance(frame, dict) and "id" in frame:
                    answers[frame["id"]] = frame
    return answers


#: path -> the body the stub gateway answers, so each first call takes its success path:
#: no folders and the caller's own unfiled chat for ``chat_folder_tree`` (its slot is
#: ``KIROCREW_SESSION_KEY``), an empty job list for ``cron_list``. Every other read and
#: write gets an empty object.
_GATEWAY_ANSWERS = {
    "/api/chat/folders": b"[]",
    "/api/chat/slots": b'[{"key": "first-call", "title": "First call"}]',
    "/api/crons/tools": b'{"result": "No cron jobs."}',
}


class _Gateway(http.server.BaseHTTPRequestHandler):
    """Answers the gateway reads and writes the calls make (:data:`_GATEWAY_ANSWERS`)."""

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        body = _GATEWAY_ANSWERS.get(self.path.split("?")[0], b"{}")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _answer  # noqa: N815 - the handler protocol's names

    def log_message(self, *_args: object) -> None:
        pass


class _LoopbackServer(http.server.ThreadingHTTPServer):
    """Binds without ``HTTPServer.server_bind``'s host-name lookup, which can stall."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)


def _read_all(tmp_root: Path, port: int) -> dict[str, dict]:
    """What each server holds after its first calls: ``{command: {"modules": {name:
    [bytes, importer]}, "startup": [name], "replies": {tool: text}}}``.

    The servers run side by side, each in its own home, with stdout and stderr in files
    (a reading is larger than a pipe's buffer). Each one's stdin stays open until it has
    answered every request, as a chat's does, then closes, and the loop returns."""
    started: list[tuple[str, subprocess.Popen, Path, Path]] = []
    readings = {}
    with contextlib.ExitStack() as files:
        try:
            for command in sorted(CALLS):
                tmp_path = tmp_root / command
                home = tmp_path / "home"
                (home / "models").mkdir(parents=True)
                # Core starts without OpenSSL only while its local model is on disk; a
                # sparse file past the size check stands in for it (nothing embeds: the
                # store is empty).
                with open(home / "models" / mcp_no_openssl.MODEL_LEAF[-1], "wb") as model:
                    model.truncate(mcp_no_openssl.MODEL_MIN_BYTES + 1)
                out, err = tmp_path / "stdout.txt", tmp_path / "stderr.txt"
                child = subprocess.Popen(
                    [sys.executable, "-S", "-c", _PROBE, command],
                    env=_child_env(
                        tmp_path,
                        KIROCREW_PROJECT_DIR=str(tmp_path),
                        KIROCREW_PORT=str(port),
                        KIROCREW_SESSION_KEY="dashboard:first-call",
                    ),
                    cwd=str(tmp_path),
                    stdin=subprocess.PIPE,
                    stdout=files.enter_context(open(out, "wb")),
                    stderr=files.enter_context(open(err, "wb")),
                )
                started.append((command, child, out, err))
                assert child.stdin is not None
                child.stdin.write(_requests(command).encode("utf-8"))
                child.stdin.flush()
            for command, child, out, err in started:
                ids = {1, 2} | {_FIRST_CALL_ID + i for i in range(len(CALLS[command]))}
                wait_until(
                    lambda: ids <= set(_answers(out)) or child.poll() is not None,
                    describe=lambda: err.read_text(encoding="utf-8", errors="replace")[-4000:],
                )
                assert child.stdin is not None
                child.stdin.close()
                returncode = child.wait(timeout=FALLBACK_TIMEOUT_SECS)
                stderr = err.read_text(encoding="utf-8", errors="replace")
                marked = [line for line in stderr.splitlines() if line.startswith(_MARK)]
                assert returncode == 0 and marked, (command, stderr[-4000:])
                answers = _answers(out)
                assert ids <= set(answers), (command, sorted(answers), stderr[-4000:])
                reading = json.loads(marked[-1][len(_MARK) :])
                reading["replies"] = {
                    name: _reply_text(answers[_FIRST_CALL_ID + i])
                    for i, (name, _args) in enumerate(CALLS[command])
                }
                readings[command] = reading
        finally:
            for _command, child, _out, _err in started:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=FALLBACK_TIMEOUT_SECS)
    return readings


def _reply_text(answer: dict) -> str:
    """The text of a ``tools/call`` answer (its first content item), or the error."""
    if "error" in answer:
        return f"Error: {answer['error']}"
    content = answer.get("result", {}).get("content") or [{}]
    return str(content[0].get("text", ""))


def _is_package(name: str) -> bool:
    return name.split(".")[0] == "kiro_crew"


#: Module names that name a build, not the import graph: the Cython runtime a compiled
#: wheel carries. Private top-level names (``_sysconfigdata_*``, ``_cython_*``, C
#: accelerators such as ``_uuid``, which a Python build has or lacks) are left out too:
#: the public module that imports one is listed, and the forbidden list names the
#: private ones that matter (``_ssl``, ``_hashlib``).
_BUILD_NAMES = ("cython_runtime",)

#: The module that picks a server's SQLite driver: ``pysqlite3`` where the host has its wheel,
#: as the CI lane does, and the standard library's ``sqlite3`` anywhere else (Linux on ARM).
_DRIVER_SHIM = "kiro_crew._sqlite_compat"


def _key(name: str, reading: dict) -> str | None:
    """What the list records for module *name*: a ``kiro_crew`` module by its full name
    (the package is this checkout, so the names are exact), any other module by its
    top-level package (submodules of the standard library and of unpinned dependencies
    move between patch releases), and nothing for a build-specific or private name.
    The list names the CI lane's driver, so the ``sqlite3`` that the shim of *reading*
    loaded as its driver counts as ``pysqlite3``."""
    if _is_package(name):
        return name
    root = name.split(".")[0]
    if root.startswith("_") or root in _BUILD_NAMES:
        return None
    if root == reading["driver"] == "sqlite3" and reading["modules"][root][1] == _DRIVER_SHIM:
        return "pysqlite3"
    return root


def _held(reading: dict) -> set[str]:
    """The list keys a reading holds beyond the bare interpreter's startup set."""
    startup = set(reading["startup"])
    keys = {_key(name, reading) for name in reading["modules"] if name not in startup}
    return {key for key in keys if key is not None} - {_key(name, reading) for name in startup}


def _without_line_tables(code: types.CodeType) -> types.CodeType:
    consts = tuple(
        _without_line_tables(const) if isinstance(const, types.CodeType) else const
        for const in code.co_consts
    )
    return code.replace(co_consts=consts, co_linetable=b"")


def _code_bytes(name: str, source: bytes) -> int:
    """The bytes of module *name*'s code as an optimized helper loads it: compiled under
    its own name (so no path is in it) with ``-OO`` (the launcher's optimized start drops
    docstrings and asserts), without line tables (they move between patch releases),
    marshalled as a ``.pyc`` holds it."""
    code = compile(source, name, "exec", dont_inherit=True, optimize=2)
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- dumps this checkout's own code to count bytes; nothing is loaded
    return len(marshal.dumps(_without_line_tables(code)))


def _blobs_at(base: str, paths: list[str]) -> dict[str, bytes]:
    """``{path: bytes}`` for each of *paths* that exists at revision *base* (one git call)."""
    asks = [f"{base}:{path}" for path in paths]
    out = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=_ROOT,
        input="\n".join(asks).encode() + b"\n",
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout
    blobs: dict[str, bytes] = {}
    at = 0
    for path in paths:
        end = out.index(b"\n", at)
        header = out[at:end].split()
        at = end + 1
        if header[-1] != b"missing":
            size = int(header[2])
            blobs[path] = out[at : at + size]
            at += size + 1
    return blobs


def _sizes_at(base: str | None, names: set[str]) -> dict[str, int]:
    """``{module: code bytes}`` for each ``kiro_crew`` module in *names* with a source
    file in the working tree (*base* ``None``) or at revision *base*."""
    candidates = {}
    for name in names:
        stem = "src/" + name.replace(".", "/")
        candidates[name] = (stem + ".py", stem + "/__init__.py")
    if base is None:
        blobs = {
            path: (_ROOT / path).read_bytes()
            for paths in candidates.values()
            for path in paths
            if (_ROOT / path).is_file()
        }
    else:
        blobs = _blobs_at(base, [path for paths in candidates.values() for path in paths])
    sizes = {}
    for name, paths in candidates.items():
        found = [path for path in paths if path in blobs]  # path-text-ok: our own keys
        if found:
            sizes[name] = _code_bytes(name, blobs[found[0]])
    return sizes


def _growth(
    was: dict[str, int], was_listed: set[str], now: dict[str, int], now_listed: set[str]
) -> tuple[int, dict[str, int]]:
    """``(bytes one server's listed code grew, {module: bytes it moved})``: the sum of
    *now* over *now_listed* minus the sum of *was* over *was_listed*."""
    moved = {
        name: (now.get(name, 0) if name in now_listed else 0)
        - (was.get(name, 0) if name in was_listed else 0)
        for name in was_listed | now_listed
    }
    return sum(moved.values()), {name: delta for name, delta in moved.items() if delta}


def _growth_reason(body: str) -> str | None:
    """The reason a pull request body gives on its ``Helper code growth:`` line, if any."""
    found = _GROWTH_OPT_OUT.search(body or "")
    return found.group(1).strip() if found else None


def _pull_request_body() -> str:
    """The pull request body this CI run was started with (empty off a pull request)."""
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not path or not Path(path).is_file():
        return ""
    event = json.loads(Path(path).read_text(encoding="utf-8"))
    return (event.get("pull_request") or {}).get("body") or ""


def _platform() -> str:
    return f"{sys.platform} {sys.version_info[0]}.{sys.version_info[1]}"


def _load_baseline() -> dict:
    return json.loads(BASELINE_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def gateway_port() -> Iterator[int]:
    server = _LoopbackServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=FALLBACK_TIMEOUT_SECS)


@pytest.fixture(scope="module")
def readings(tmp_path_factory: pytest.TempPathFactory, gateway_port: int) -> dict[str, dict]:
    return _read_all(tmp_path_factory.mktemp("after_first_calls"), gateway_port)


def test_each_server_starts_without_startup_hooks(readings: dict[str, dict]) -> None:
    for command, reading in readings.items():
        assert not {"site", "sitecustomize", "usercustomize", "_virtualenv"} & set(
            reading["startup"]
        ), command


def test_the_baseline_names_every_budgeted_server() -> None:
    baseline = _load_baseline()
    assert set(baseline["servers"]) == set(CALLS) == set(FORBIDDEN_AFTER_THE_FIRST_CALLS)
    assert set(HANDLERS) == set(CALLS)


@pytest.mark.parametrize("command", sorted(CALLS))
def test_each_first_call_got_an_answer(command: str, readings: dict[str, dict]) -> None:
    replies = readings[command]["replies"]
    assert set(replies) == {name for name, _args in CALLS[command]}
    for name, reply in replies.items():
        assert isinstance(reply, str) and reply, name
        assert not reply.startswith("Error"), (name, reply[:200])
    assert HANDLERS[command] in readings[command]["modules"]


@pytest.mark.parametrize("command", sorted(CALLS))
def test_no_heavy_graph_is_loaded_after_the_first_calls(
    command: str, readings: dict[str, dict]
) -> None:
    modules = readings[command]["modules"]
    loaded = set(FORBIDDEN_AFTER_THE_FIRST_CALLS[command]) & set(modules)
    if not loaded:
        return
    # The imports that began a graph first: those a module the baseline held made.
    known = set(_load_baseline()["servers"][command]) | set(readings[command]["startup"])
    order = sorted(loaded, key=lambda name: (modules[name][1] not in known, name))
    lines = [f"{command} loaded heavy modules after its first calls:"]
    lines += [f"  {name}  (imported by {modules[name][1] or '?'})" for name in order]
    if loaded & set(OPENSSL):
        lines.append(
            "OpenSSL: keep ssl out of the server's start path. kiro_crew.mcp_no_openssl "
            "marks it absent before asyncio loads, under its start rule (no policy signal; "
            "for core, a local embedder and the model on disk); see test_mcp_no_openssl."
        )
    if loaded - set(OPENSSL):
        lines.append("Import it inside the function that needs it (a lazy import).")
    pytest.fail("\n".join(lines), pytrace=False)


@pytest.mark.parametrize("command", sorted(CALLS))
def test_no_module_loads_that_the_baseline_does_not_list(
    command: str, readings: dict[str, dict]
) -> None:
    known = set(_listed_baseline()["servers"][command])
    modules = readings[command]["modules"]
    new = _held(readings[command]) - known
    if not new:
        return
    old = {name for name in modules if _key(name, readings[command]) not in new}
    graphs = _new_graphs(modules, old)
    count = sum(n for n, _size in graphs.values())
    lines = [
        f"{command} loads {count} module(s) after its first calls that the baseline does not "
        f"list ({len(new)} new list entries): {sorted(new)}"
    ]
    lines += _graph_lines(graphs)
    lines.append(
        "Fix: import the module inside the function that needs it (a lazy import). "
        "If it must load there, refresh the baseline on purpose and say why in the PR: " + _UPDATE
    )
    pytest.fail("\n".join(lines), pytrace=False)


def test_sqlite3_counts_as_pysqlite3_only_as_the_driver_the_shim_loaded() -> None:
    def held(driver: str, importer: str, *others: str) -> set[str]:
        modules = {name: [1, ""] for name in others}
        modules |= {"sqlite3": [1, importer], "sqlite3.dbapi2": [1, "sqlite3"]}
        return _held({"startup": [], "modules": modules, "driver": driver})

    assert held("sqlite3", _DRIVER_SHIM) == {"pysqlite3"}
    assert held("sqlite3", "opentelemetry") == {"sqlite3"}
    assert held("pysqlite3", _DRIVER_SHIM, "pysqlite3") == {"pysqlite3", "sqlite3"}


@pytest.mark.parametrize("command", sorted(CALLS))
def test_every_listed_package_module_still_loads(command: str, readings: dict[str, dict]) -> None:
    """Exact both ways for the package: a change that stops loading a module drops its line."""
    listed = {name for name in _listed_baseline()["servers"][command] if _is_package(name)}
    gone = sorted(listed - _held(readings[command]))
    assert gone == [], (
        f"Good: {command} loads {len(gone)} fewer listed module(s) after its first calls "
        f"than the baseline: {gone[:20]}. Lower the baseline in this same change, so a "
        f"module dropped here cannot come back unseen (the ratchet clicking): {_UPDATE}"
    )


_UPDATE = "PYTHONPATH=src python test/test_mcp_helper_after_first_calls_budget.py --update"


def test_growth_is_this_change_against_its_base() -> None:
    a, b = "kiro_crew.a", "kiro_crew.b"
    assert _growth({a: 100, b: 100}, {a, b}, {a: 100, b: 100}, {a, b}) == (0, {})
    assert _growth({a: 100}, {a}, {a: 150, b: 40}, {a, b}) == (90, {a: 50, b: 40})
    assert _growth({a: 100, b: 100}, {a, b}, {a: 300}, {a}) == (100, {a: 200, b: -100})
    assert _growth_reason("x\nHelper code growth: the new card table loads at start\n") == (
        "the new card table loads at start"
    )
    assert _growth_reason("- helper code growth: none") == "none"
    assert _growth_reason("no Helper code growth: here") is None
    assert _growth_reason("Helper code growth:   \n") is None
    assert _growth_reason("") is None


def test_this_change_grows_no_server_code_past_the_limit() -> None:
    """Catches a module that grows, which the module list cannot see; measured against
    this change's own merge base, so a change that was green cannot turn ``main`` red."""
    servers = _listed_baseline()["servers"]
    if os.environ.get("GITHUB_ACTIONS") and os.environ.get("GITHUB_EVENT_NAME") != ("pull_request"):
        pytest.skip("only a pull request has one change and a body to measure")
    base, how = ratchet_scope.change_merge_base(_GROWTH_BASE_ENV, cwd=_ROOT)
    if base is None:
        pytest.skip(f"no base to measure this change against: {how}")
    shown = ratchet_scope.show_at(base, "test/" + BASELINE_FILE.name, cwd=_ROOT)
    base_servers = json.loads(shown)["servers"] if shown else servers
    now_listed = {c: {n for n in servers[c] if _is_package(n)} for c in servers}
    was_listed = {c: {n for n in base_servers.get(c, ()) if _is_package(n)} for c in servers}
    now = _sizes_at(None, set().union(*now_listed.values()))
    was = _sizes_at(base, set().union(*was_listed.values()))
    lines = []
    for command in sorted(servers):
        grew, moved = _growth(was, was_listed[command], now, now_listed[command])
        if grew <= CODE_GROWTH_BYTES:
            continue
        lines.append(
            f"{command}: start-up kiro_crew code grew {grew:+,} B (limit {CODE_GROWTH_BYTES:,} B):"
        )
        for name in sorted(moved, key=lambda name: (-moved[name], name)):
            if moved[name] > 0:
                lines.append(f"  {moved[name]:+,} B  {name}")
    if not lines:
        return
    reason = _growth_reason(_pull_request_body())
    if reason:
        print(f"helper code growth allowed by the pull request body: {reason}")
        return
    lines.insert(0, f"Measured against {base[:12]} ({how}).")
    lines.append(
        "Fix: keep the new code off the servers' start and first-call path (move it into a "
        "module only the call that needs it imports), or shrink what grew. If it must load "
        "there, add a line `Helper code growth: <what grew and why>` to the pull request "
        "body, then push (a re-run reads the body the run started with)."
    )
    pytest.fail("\n".join(lines), pytrace=False)


def _listed_baseline() -> dict:
    """The baseline, or a skip where it is not held."""
    baseline = _load_baseline()
    if _platform() != BASELINE_PLATFORM:
        pytest.skip(f"the baseline is read on {BASELINE_PLATFORM}, not {_platform()}")
    if _COMPANION_HERE:
        pytest.skip("a kirocrew.plugins companion is installed here: OpenSSL loads by design")
    return baseline


def test_the_baseline_was_read_on_the_ci_lane() -> None:
    """A baseline refreshed elsewhere would turn the checks off on CI without a word."""
    assert (
        _load_baseline()["platform"] == BASELINE_PLATFORM
    ), f"refresh the baseline on Linux with Python 3.12: {_UPDATE}"


def _new_graphs(modules: dict[str, list], known: set[str]) -> dict[tuple[str, str], tuple]:
    """The imports that brought in modules *known* lacks: ``{(importer, module):
    (modules it brought in, their source bytes)}``, one entry per import a known module
    made of a new one."""
    new = {name for name in modules if name not in known}

    def root(name: str) -> str:
        seen = set()
        while modules[name][1] in new and name not in seen:
            seen.add(name)
            name = modules[name][1]
        return name

    graphs: dict[str, list[str]] = {}
    for name in new:
        graphs.setdefault(root(name), []).append(name)
    return {
        (modules[top][1] or "?", top): (len(names), sum(modules[n][0] for n in names))
        for top, names in graphs.items()
    }


def _graph_lines(graphs: dict[tuple[str, str], tuple]) -> list[str]:
    """Message lines for :func:`_new_graphs`, largest first."""
    order = sorted(graphs, key=lambda edge: (-graphs[edge][1], edge))
    total = sum(count for count, _size in graphs.values())
    lines = [f"  {total} modules, by the import that began each:"]
    for importer, top in order[:15]:
        count, size = graphs[(importer, top)]
        lines.append(f"  {importer} imports {top}: {count} modules, {size:,} B of source")
    if len(order) > 15:
        lines.append(f"  ... and {len(order) - 15} more")
    return lines


def _update(tmp_root: Path) -> None:
    """Read every server now and write :data:`BASELINE_FILE`."""
    server = _LoopbackServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        servers = {
            command: sorted(_held(reading))
            for command, reading in _read_all(tmp_root, server.server_address[1]).items()
        }
    finally:
        server.shutdown()
        server.server_close()
    document = {
        "_about": "Read by test/test_mcp_helper_after_first_calls_budget.py; refresh with "
        "PYTHONPATH=src python test/test_mcp_helper_after_first_calls_budget.py --update",
        "platform": BASELINE_PLATFORM,
        "servers": servers,
    }
    BASELINE_FILE.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    for command, names in servers.items():
        print(command, len(names), "modules")


if __name__ == "__main__":
    if sys.argv[1:] != ["--update"]:
        raise SystemExit(f"usage: PYTHONPATH=src python {sys.argv[0]} --update")
    if _platform() != BASELINE_PLATFORM:
        raise SystemExit(
            f"refused: the baseline is read on {BASELINE_PLATFORM} (the CI lane), "
            f"and this is {_platform()}; a baseline read here would turn the checks off on CI"
        )
    import tempfile

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    with tempfile.TemporaryDirectory() as tmp:
        _update(Path(tmp))
