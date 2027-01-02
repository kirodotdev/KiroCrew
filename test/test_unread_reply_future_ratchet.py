"""Ratchet: a request whose send fails must not drop its reply future unread.

A request/reply client registers a reply future in a pending map, writes the request,
and drops the entry in an ``except`` or ``finally``. A reader, a close or a timeout
handler fails every pending future when the connection goes, so a future can hold an
exception while its own write is still in flight. When that write then raises (a
broken pipe, a cancellation), the drop must read the failure first: a future whose
exception nobody read is reported as "Future exception was never retrieved" when it
is collected, and the gateway's loop handler logs that at ERROR and writes it to the
crash log.

The scan reads every function under ``src/kiro_crew`` that stores a future it builds
(``<loop>.create_future()``, ``asyncio.Future()``) in a mapping, either itself or
inside an object a call builds around it (``pending[fid] = _PendingRequest(future=fut)``).
A site is a ``try`` whose body awaits something other than that future (a write, a
send, a lock) and that either

* pops or deletes the mapping's entry in an ``except`` or ``finally`` without reading
  the future: ``.exception()`` or ``.result()``; or
* drops the entry only in ``except`` arms narrower than ``BaseException``, with no
  ``finally`` or catch-all arm that drops it too, in that ``try`` or one around it. A
  cancellation during the await then leaves the entry registered, and a later close
  fails it with nobody reading it.

A block that resolves the future itself (``.set_result(...)``) owns its completion and
is not a site, and neither is a ``finally`` whose ``try`` reads the future in an
``except BaseException`` arm. The scan sees the pops and deletes written in the
function itself: a drop made by a helper, or an entry the function never drops, is
outside it. A site that cannot leak for a reason the scan does not see is listed in
:data:`_KNOWN` with that reason; ``test_every_known_site_still_matches`` fails on an
entry the scan does not report, so the list only shrinks.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterable, Iterator

import pytest
import source_corpus

# The tree-wide tests share one cached scan, so they run on one worker per run.
pytestmark = pytest.mark.xdist_group(name="tree_scan_unread_reply_future_ratchet")

#: ``<path under src>::<qualified function>`` -> why the site cannot leak today.
_KNOWN: dict[str, str] = {
    "kiro_crew/wecom/client.py::WeComClient.send_proactive": (
        "an ack future only ever gets a result: the reader sets the errcode, close() sets -1, "
        "also on one a cancelled send left registered"
    ),
    "kiro_crew/wecom/client.py::WeComClient.send_file_proactive": (
        "an ack future only ever gets a result: the reader sets the errcode, close() sets -1, "
        "also on one a cancelled send left registered"
    ),
}

_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCS, ast.ClassDef, ast.Lambda)
_TRIES = (ast.Try, ast.TryStar)
#: Calls that read a future's failure, or resolve the future as its owner.
_SETTLES = frozenset({"exception", "result", "set_result"})


def _own_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """Every node under *node*, not entering a nested function, class or lambda."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        yield child
        if not isinstance(child, _SCOPES):
            stack.extend(ast.iter_child_nodes(child))


def _block_nodes(stmts: Iterable[ast.stmt]) -> Iterator[ast.AST]:
    for stmt in stmts:
        yield stmt
        if not isinstance(stmt, _SCOPES):
            yield from _own_nodes(stmt)


def _catches_all(handler: ast.ExceptHandler) -> bool:
    return handler.type is None or ast.unparse(handler.type) == "BaseException"


def _is_future_ctor(node: ast.AST | None) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        if func.attr == "create_future":
            return True
        return (
            func.attr == "Future"
            and isinstance(func.value, ast.Name)
            and func.value.id == "asyncio"
        )
    return isinstance(func, ast.Name) and func.id == "Future"


class _Function:
    """The futures one function builds and stores in a mapping."""

    def __init__(self, node: ast.AST) -> None:
        self.node = node
        self.names: set[str] = set()
        self.entries: set[str] = set()
        self.maps: set[str] = set()
        self._collect()

    def _collect(self) -> None:
        assigns = [n for n in _own_nodes(self.node) if isinstance(n, (ast.Assign, ast.AnnAssign))]
        for node in assigns:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if not _is_future_ctor(node.value):
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    self.names.add(target.id)
                elif isinstance(target, ast.Subscript):
                    self.maps.add(ast.unparse(target.value))
                    self.entries.add(ast.unparse(target))
        for node in _own_nodes(self.node):
            if isinstance(node, ast.Assign) and self._keeps_a_future(node.value):
                for target in node.targets:
                    if isinstance(target, ast.Subscript):
                        self.maps.add(ast.unparse(target.value))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "setdefault"
                and len(node.args) == 2
                and isinstance(node.args[1], ast.Name)
                and node.args[1].id in self.names
            ):
                self.maps.add(ast.unparse(node.func.value))
        for node in assigns:
            if isinstance(node.value, ast.Subscript) and ast.unparse(node.value) in self.entries:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                self.names.update(t.id for t in targets if isinstance(t, ast.Name))

    def _keeps_a_future(self, value: ast.expr) -> bool:
        """Whether *value*, stored in a mapping, keeps one of the futures there."""
        if isinstance(value, ast.Name):
            return value.id in self.names
        if isinstance(value, ast.Call):
            # An object built around the future: ``_PendingRequest(apps_future=fut)``.
            parts = [*value.args, *(keyword.value for keyword in value.keywords)]
            return any(isinstance(part, ast.Name) and part.id in self.names for part in parts)
        return False

    def _mentions(self, node: ast.AST) -> bool:
        return any(
            (isinstance(sub, ast.Name) and sub.id in self.names)
            or (isinstance(sub, ast.Subscript) and ast.unparse(sub) in self.entries)
            for sub in ast.walk(node)
        )

    def _settles(self, stmts: Iterable[ast.stmt]) -> bool:
        return any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _SETTLES
            and self._mentions(node.func.value)
            for node in _block_nodes(stmts)
        )

    def _drop_line(self, stmts: Iterable[ast.stmt]) -> int | None:
        for node in _block_nodes(stmts):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "pop"
                and ast.unparse(node.func.value) in self.maps
            ):
                return node.lineno
            if isinstance(node, ast.Delete) and any(
                isinstance(t, ast.Subscript) and ast.unparse(t.value) in self.maps
                for t in node.targets
            ):
                return node.lineno
        return None

    def _awaits_another(self, stmts: Iterable[ast.stmt]) -> bool:
        return any(
            isinstance(node, (ast.AsyncWith, ast.AsyncFor))
            or (isinstance(node, ast.Await) and not self._mentions(node.value))
            for node in _block_nodes(stmts)
        )

    def _drops_on_every_exit(self, node: ast.Try | ast.TryStar) -> bool:
        return self._drop_line(node.finalbody) is not None or any(
            _catches_all(h) and self._drop_line(h.body) is not None for h in node.handlers
        )

    def unread_drops(self) -> list[int]:
        """Lines that drop a stored future, after another await, without reading it,
        or in an ``except`` arm a cancellation skips with nothing else dropping it."""
        if not self.maps:
            return []
        tries = [node for node in _own_nodes(self.node) if isinstance(node, _TRIES)]
        # A try inside one that drops the entry on every exit leaves nothing registered.
        enclosed = {
            id(inner)
            for outer in tries
            if self._drops_on_every_exit(outer)
            for inner in _block_nodes(outer.body)
            if isinstance(inner, _TRIES)
        }
        lines: set[int] = set()
        for node in tries:
            if not self._awaits_another(node.body):
                continue
            catch_all_reads = any(_catches_all(h) and self._settles(h.body) for h in node.handlers)
            blocks = [(h.body, False) for h in node.handlers] + [(node.finalbody, True)]
            for block, is_finally in blocks:
                line = self._drop_line(block)
                if line is None or self._settles(block) or (is_finally and catch_all_reads):
                    continue
                lines.add(line)
            if id(node) in enclosed or self._drops_on_every_exit(node):
                continue
            for handler in node.handlers:
                line = self._drop_line(handler.body)
                if line is not None:
                    lines.add(line)
        return sorted(lines)


def sites(source: str, rel: str) -> dict[str, list[int]]:
    """``<rel>::<qualified function>`` -> unread drop lines, for every site in *source*."""
    found: dict[str, list[int]] = {}

    def visit(node: ast.AST, stack: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, [*stack, child.name])
            elif isinstance(child, _FUNCS):
                lines = _Function(child).unread_drops()
                if lines:
                    found[f"{rel}::{'.'.join([*stack, child.name])}"] = lines
                visit(child, [*stack, child.name])
            else:
                visit(child, stack)

    visit(ast.parse(source), [])
    return found


@functools.cache
def _src_scan() -> dict[str, list[int]]:
    """``src/kiro_crew`` is read once per worker; only the results are kept."""
    package = source_corpus.src_root()
    found: dict[str, list[int]] = {}
    with source_corpus.untraced():
        for path, text in source_corpus.iter_candidate_sources(
            require_any=("create_future", source_corpus.called("Future"))
        ):
            rel = path.relative_to(package.parent)
            if "tests" in rel.parts:
                continue
            found.update(sites(text, rel.as_posix()))
    return found


def test_no_new_site_drops_a_reply_future_unread() -> None:
    new = {key: lines for key, lines in _src_scan().items() if key not in _KNOWN}
    assert not new, (
        "these functions drop a stored future after another await without reading it, or "
        "only in an except arm a cancellation skips. A reader or a close can fail the "
        "future while that await is in flight, and asyncio then reports the failure as "
        "never retrieved. Drop the entry on every exit (a finally), and before the drop add "
        "`if fut.done() and not fut.cancelled(): fut.exception()`; or, if no other path "
        "can fail the future, add the site to _KNOWN with the reason:\n"
        + "\n".join(f"  {key}: drop at lines {lines}" for key, lines in sorted(new.items()))
    )


def test_every_known_site_still_matches() -> None:
    stale = sorted(set(_KNOWN) - set(_src_scan()))
    assert not stale, (
        "these _KNOWN entries no longer match (fixed, renamed or moved); remove them so "
        "the list only shrinks:\n" + "\n".join(f"  {key}" for key in stale)
    )


@pytest.mark.parametrize(
    ("module", "function", "read"),
    [
        ("imessage/rpc.py", "JsonRpcPeer.call", "future.exception()"),
        # The future is stored inside a _PendingRequest, not by itself.
        ("mcp_gateway/backend_mcp_apps.py", "_read_ui_resource", "fut.exception()"),
    ],
)
def test_the_scan_still_sees_a_real_site(module: str, function: str, read: str) -> None:
    # Request/reply clients the scan must keep seeing, so a blind scan cannot pass.
    key = f"kiro_crew/{module}::{function}"
    assert key not in _src_scan()
    source = (source_corpus.src_root() / module).read_text(encoding="utf-8")
    assert read in source
    assert list(sites(source.replace(read, "pass"), f"kiro_crew/{module}")) == [key]


def test_the_scan_still_sees_a_real_drop_a_cancellation_skips() -> None:
    # The ACP requests drop their entry in a catch-all arm; narrowed, a cancellation skips it.
    source = (source_corpus.src_root() / "acp" / "runtime_wire.py").read_text(encoding="utf-8")
    catch_all = "    except BaseException as exc:\n"
    assert source.count(catch_all) == 2
    narrowed = source.replace(catch_all, "    except AcpRuntimeDead as exc:\n")
    assert sorted(sites(narrowed, "kiro_crew/acp/runtime_wire.py")) == [
        "kiro_crew/acp/runtime_wire.py::_send_and_await",
        "kiro_crew/acp/runtime_wire.py::send_request_for_answer",
    ]


# -- the detector counts what it says, and only that --------------------------------

_REGISTER = (
    "import asyncio\n"
    "class C:\n"
    "    async def call(self, w, rid):\n"
    "        fut = asyncio.get_running_loop().create_future()\n"
    "        self._pending[rid] = fut\n"
)

_POSITIVES = {
    "finally": _REGISTER
    + "        try:\n"
    + "            await w.send(rid)\n"
    + "            return await asyncio.wait_for(fut, 1)\n"
    + "        finally:\n"
    + "            self._pending.pop(rid, None)\n",
    "except": _REGISTER
    + "        try:\n"
    + "            await w.drain()\n"
    + "        except OSError:\n"
    + "            self._pending.pop(rid, None)\n"
    + "            raise\n"
    + "        return await fut\n",
    "del": _REGISTER
    + "        try:\n"
    + "            async with self._lock:\n"
    + "                w.write(rid)\n"
    + "            return await fut\n"
    + "        finally:\n"
    + "            del self._pending[rid]\n",
    "stored straight from the constructor": "import asyncio\n"
    "async def call(pending, w, rid, loop):\n"
    "    pending[rid] = loop.create_future()\n"
    "    try:\n"
    "        await w.send(rid)\n"
    "        return await pending[rid]\n"
    "    finally:\n"
    "        pending.pop(rid, None)\n",
    "a catch-all that fails it without reading": _REGISTER
    + "        try:\n"
    + "            await w.send(rid)\n"
    + "        except BaseException as exc:\n"
    + "            fut.set_exception(exc)\n"
    + "            raise\n"
    + "        finally:\n"
    + "            self._pending.pop(rid, None)\n",
    "stored inside an object built around it": "import asyncio\n"
    "class C:\n"
    "    async def call(self, w, rid):\n"
    "        fut = asyncio.get_running_loop().create_future()\n"
    "        self._pending[rid] = Pending(rid, reply=fut)\n"
    "        try:\n"
    "            await w.send(rid)\n"
    "            return await asyncio.wait_for(fut, 1)\n"
    "        finally:\n"
    "            self._pending.pop(rid, None)\n",
    "an arm that reads it but a cancellation skips": _REGISTER
    + "        try:\n"
    + "            await w.drain()\n"
    + "        except OSError:\n"
    + "            self._pending.pop(rid, None)\n"
    + "            if fut.done() and not fut.cancelled():\n"
    + "                fut.exception()\n"
    + "            raise\n"
    + "        return await fut\n",
}

_NEAR_MISSES = {
    "reads a done future first": _REGISTER
    + "        try:\n"
    + "            await w.send(rid)\n"
    + "            return await asyncio.wait_for(fut, 1)\n"
    + "        finally:\n"
    + "            self._pending.pop(rid, None)\n"
    + "            if fut.done() and not fut.cancelled():\n"
    + "                fut.exception()\n",
    "only awaits the future": _REGISTER
    + "        try:\n"
    + "            return await asyncio.wait_for(fut, 1)\n"
    + "        finally:\n"
    + "            self._pending.pop(rid, None)\n",
    "resolves it as the owner": _REGISTER
    + "        try:\n"
    + "            await w.work()\n"
    + "        finally:\n"
    + "            del self._pending[rid]\n"
    + "            fut.set_result(None)\n",
    "a catch-all that reads it": _REGISTER
    + "        try:\n"
    + "            await w.send(rid)\n"
    + "        except BaseException as exc:\n"
    + "            fut.set_exception(exc)\n"
    + "            fut.exception()\n"
    + "            raise\n"
    + "        finally:\n"
    + "            self._pending.pop(rid, None)\n",
    "never stored in a mapping": "import asyncio\n"
    "async def call(w, loop):\n"
    "    fut = loop.create_future()\n"
    "    try:\n"
    "        await w.send(fut)\n"
    "    finally:\n"
    "        w.pending.pop(1, None)\n",
    "a nested function's await": _REGISTER
    + "        try:\n"
    + "            async def later():\n"
    + "                await w.send(rid)\n"
    + "            w.later = later\n"
    + "        finally:\n"
    + "            self._pending.pop(rid, None)\n",
    "a catch-all arm drops it too": _REGISTER
    + "        try:\n"
    + "            await w.drain()\n"
    + "        except OSError:\n"
    + "            self._pending.pop(rid, None)\n"
    + "            fut.exception()\n"
    + "            raise\n"
    + "        except BaseException:\n"
    + "            self._pending.pop(rid, None)\n"
    + "            if fut.done() and not fut.cancelled():\n"
    + "                fut.exception()\n"
    + "            raise\n"
    + "        return await fut\n",
    "a try around it drops it on every exit": _REGISTER
    + "        try:\n"
    + "            try:\n"
    + "                await w.drain()\n"
    + "            except OSError:\n"
    + "                self._pending.pop(rid, None)\n"
    + "                fut.exception()\n"
    + "                raise\n"
    + "            return await fut\n"
    + "        finally:\n"
    + "            self._pending.pop(rid, None)\n"
    + "            if fut.done() and not fut.cancelled():\n"
    + "                fut.exception()\n",
    "an object built around something else": "import asyncio\n"
    "class C:\n"
    "    async def call(self, w, rid, other):\n"
    "        fut = asyncio.get_running_loop().create_future()\n"
    "        self._pending[rid] = Pending(rid, reply=other)\n"
    "        try:\n"
    "            await w.send(fut)\n"
    "        finally:\n"
    "            self._pending.pop(rid, None)\n",
}


@pytest.mark.parametrize("shape", sorted(_POSITIVES))
def test_an_unread_drop_is_a_site(shape: str) -> None:
    assert list(sites(_POSITIVES[shape], "m.py")) in (["m.py::C.call"], ["m.py::call"])


@pytest.mark.parametrize("shape", sorted(_NEAR_MISSES))
def test_a_read_owned_or_unregistered_future_is_not_a_site(shape: str) -> None:
    assert sites(_NEAR_MISSES[shape], "m.py") == {}
