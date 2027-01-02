"""Ratchet: the number of places that read a runtime's pid only goes down.

A `kiro-cli` runtime is one operating-system process owned by the pool that
spawned it, and a session holds a lease on it rather than its pid. Several
sessions may hold leases on one runtime, so a pid identifies a process and
answers nothing about which session is using it. "One session, one process" is
the layout a pool cap of 1 produces, not a property the code may rely on.

Every site this test counts is therefore a place where a shared process is
attributed to one of its tenants: a signal, an RSS reading, a liveness test, a
resource name or an identity lookup that is wrong for every other session on the
same process. At a pool cap of 1 each reading happens to coincide with the right
answer, which is what lets such a site look correct in review and in manual
testing.

The count is asserted EXACTLY, not as a ceiling. A ceiling accumulates slack: a
change that removes ten readers buys room for ten new ones, and the regression
this test exists to refuse then passes. So a change that removes a site records
its file's new number in the same commit, and the failure message says which line
to write. The record is one line per file rather than one total, so two changes
to different files that are each green on the same base are still green merged.

Two families are counted, because a reader has two spellings. An attribute or
call is matched as text, with comments and string literals blanked first so prose
naming a reader is not a site. A reflective read names the reader in a string
literal -- ``getattr(client, "process_instance", "")`` -- and is resolved through
``ast`` instead, which sees a receiver that is itself a call
(``getattr(getattr(p, "client", None), "_pid", None)``) and a call the formatter
wrapped across lines. A text match cannot span either shape, and each shape is a
way to keep a reading while lowering the number.

Two readings are legitimate: the module that owns a runtime, and the one function
that ends it. Those mark their own lines rather than raising the total, and the
number of marked sites is pinned too -- otherwise marking an ordinary reader would
quietly buy a slot, and the exact-count message would even congratulate the author
for removing one.

A ratchet is only worth its number if it cannot pass vacuously, so the total is
not asserted alone: every needle must find a site, files known to hold sites must
still hold them, and the exemption is exercised end to end against a fixture tree
so deleting its branch fails a test. A scanner that silently stops matching
reports zero offenders, which reads exactly like success.

The tree is read ONCE per worker, and most of it is never tokenized. ``src`` is
~75 MB of Python; tokenizing all of it costs ~8 s on an idle core and timed out the
120 s budget on a loaded CI shard. Every text pattern here is a word-boundary
assertion around a literal, and blanking only ever writes spaces, so a file whose
raw text lacks every literal cannot hold a text-family site and is not tokenized
(``_literal_cores`` derives the literals from the patterns, and a test pins that
derivation). The reflective family is gated the way ``test/source_corpus.py``
gates its AST ratchets: on the NFKC-normalised text, because CPython folds
identifiers at parse time and a homoglyph spelling of ``getattr`` is ``getattr``
in the tree but not in the bytes. Neither gate narrows what is counted; both
skip only files that were always going to be non-matches. The retired-spelling
scan rides the same single pass instead of tokenizing the tree a second time.
"""

from __future__ import annotations

import ast
import functools
import io
import re
import tokenize
import unicodedata
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import file_facts
import pytest

#: One worker owns the whole-tree scan, so the cached walk is paid once per run
#: rather than once per worker the suite's loadgroup distribution picks.
pytestmark = pytest.mark.xdist_group("tree_scan_pid_reader_ratchet")

_SRC = Path(__file__).resolve().parent.parent / "src" / "kiro_crew"

#: Each needle names one way code gets from a session to a process, spelled as an
#: attribute or a call. Fragments are concatenated so a scan of this tree cannot
#: report this file as an offender. Every pattern is ``\b`` assertions around an
#: escaped literal (alternated with ``|``); ``_literal_cores`` relies on that shape
#: and ``test_needle_patterns_are_boundary_wrapped_literals`` pins it.
_NEEDLES: dict[str, str] = {
    # The session layer's pid accessor, and its own definitions down the chain.
    "get" + "_pid()": r"\bget" + r"_pid\(",
    # A provider or runtime handing out the pid it holds.
    "." + "_pid": r"\._" + r"pid\b",
    # The process-identity string, which is a process fact, not a session fact.
    "process" + "_instance": r"\bprocess" + r"_instance\b",
    # Liveness asked of the process rather than of the session's lease.
    "is_process" + "_alive": r"\bis_process" + r"_alive\b",
    # The pid-keyed sidecar that maps a process back to a single session key.
    "sidecar": (
        r"\bread_session"
        + r"_pid_txt\b|\bverify_session"
        + r"_pid\b|\bsession_pid"
        + r"_mapping_path\b"
    ),
}

#: The name under which the reflective family is reported.
_REFLECTIVE = "getattr-string"

#: Builtins that take an attribute name as a string.
_REFLECTIVE_FUNCS = frozenset({"get" + "attr", "has" + "attr", "set" + "attr"})

#: Reader names worth catching in that string position. Same readers as above; the
#: sidecar functions are absent because they are module functions, not attributes.
#: A retired reader keeps its entry here. Unlike ``_NEEDLES``, these names are not
#: witnessed one by one -- every reflective hit is reported under the single
#: ``_REFLECTIVE`` key -- so a name that matches nothing cannot make
#: ``test_every_needle_finds_a_site`` pass vacuously, and keeping it costs nothing
#: while leaving the arithmetic honest: a reintroduced ``getattr(p, "runtime_info")``
#: raises the total and fails the exact-count rule.
_REFLECTIVE_NAMES = frozenset(
    {
        "_" + "pid",
        "get" + "_pid",
        "runtime" + "_info",
        "process" + "_instance",
        "is_process" + "_alive",
    }
)

#: Spellings that once named a reader and are now gone from ``src``. They cannot
#: stay in ``_NEEDLES`` -- a needle matching nothing is how a scan passes for the
#: wrong reason, which ``test_every_needle_finds_a_site`` refuses -- so their
#: absence is asserted directly instead. That keeps the retirement from quietly
#: becoming permission to bring the reader back under its old name. Same pattern
#: shape as ``_NEEDLES``, for the same pre-filter.
_RETIRED_READERS: dict[str, str] = {
    # A provider handed the session layer ``(runtime_pid, gateway_socket_path)``,
    # which is how every consumer of the abort seam could re-derive a pid. The
    # provider now mints an opaque abort target and the wire module opens it.
    "runtime"
    + "_info": r"\bruntime"
    + r"_info\b",
}

#: Test support and in-tree test modules are not product surface.
_EXCLUDED_PARTS = ("kiro_crew/testing/", "container_tests/")

#: A site the pool itself owns carries this marker as a comment on one of the
#: lines the site spans, and is counted separately instead of against the total.
#: Two readings are legitimate: the pool that spawns a runtime owns its pid, and
#: the one function that ends the process needs it. Nothing else does. The pool
#: marks the sites where it reads its own spare's pid to hand it out for
#: measurement and teardown, so those sites carry the marker rather than raising
#: the total, which the exact-count rule would otherwise refuse. Spelled like the
#: tree's other in-line exemptions (``brand-ok``, ``testpaths-ok``).
_OWNER_MARKER = "pid-owner" + "-ok"

#: The pid-reader sites this branch measures, by file under ``src/kiro_crew``:
#: ``(counted, owner-marked)``. Each entry is EQUALITY, not an upper bound: an upper
#: bound accumulates slack, so a change that removes ten readers silently buys room
#: for ten new ones. A change that removes a site lowers its file's entry in the same
#: commit; a change that wants a new reader takes the lease handle instead, or marks
#: the site as the pool's own and raises that file's owner-marked number, because
#: marking an ordinary reader would otherwise move a site out of the count for free.
#:
#: One line per file, never one total: two changes that each add a site to
#: different files edit different lines and both land with the table right, and two
#: changes to one file edit one line and conflict. A single total is the one line
#: two changes would both rewrite to the same number, which git merges cleanly and
#: wrong. The residual is
#: two changes that move the SAME file's entry to the same pair.
_BASELINE: dict[str, tuple[int, int]] = {
    "acp/client_class.py": (3, 0),
    "acp/client_lifecycle.py": (8, 0),
    "acp/client_mcp_array.py": (0, 1),
    "acp/client_start.py": (14, 0),
    "acp/client_turn.py": (1, 0),
    "acp/runtime_class.py": (3, 0),
    "acp/runtime_host_requests.py": (3, 0),
    "acp/runtime_liveness.py": (12, 2),
    "acp/runtime_session_create.py": (1, 0),
    "acp/runtime_session_load.py": (1, 0),
    "acp/runtime_session_setup.py": (0, 1),
    "acp/runtime_spawn_launch.py": (14, 0),
    "acp/runtime_tree_kill.py": (4, 0),
    "acp/session_provider.py": (3, 0),
    "acp/session_provider_context.py": (1, 0),
    "acp/tool_commands.py": (0, 1),
    "connections/mint.py": (2, 1),
    "connections/mint_kas.py": (0, 4),
    "dashboard/chat_turn/mcp_session.py": (2, 0),
    "dashboard/chat_utils_display.py": (2, 0),
    "kiro_prerequisite_spawn_identity.py": (1, 0),
    "knowledge/llm_pool.py": (3, 0),
    "mcp_core_parts/identity.py": (4, 0),
    "messaging/identity.py": (1, 0),
    "platform_compat_offloop_spawn.py": (0, 1),
    "process_identity.py": (1, 0),
    "providers/acp.py": (5, 0),
    "providers/base.py": (3, 0),
    "runtime_ownership.py": (1, 0),
    "session_allocation.py": (3, 0),
    "session_allocation_parts/get_or_create.py": (2, 0),
    "session_background.py": (0, 2),
    "session_capabilities.py": (7, 0),
    "session_cleanup.py": (3, 0),
    "session_lifecycle_parts/teardown.py": (1, 0),
    "session_parts/claims.py": (2, 0),
    "session_parts/provider_probes.py": (1, 0),
    "session_pid_provider_kill.py": (1, 0),
    "session_pid_sig.py": (3, 0),
    "session_pid_tracking.py": (1, 0),
    "session_pool.py": (9, 2),
    "subagent_manager/cancellation.py": (1, 0),
    "subagent_manager/monitoring.py": (7, 0),
    "subagent_manager/run_start.py": (1, 0),
    "subagent_manager/terminal.py": (1, 0),
    "subagent_manager/turn_session.py": (2, 0),
    "subagent_parts/admission_surface.py": (1, 0),
    "subagent_parts/terminal_surface.py": (1, 0),
    "workflows/agent_pool.py": (1, 0),
}

#: Files that hold sites at the baseline and are not yet migrated. Each must still
#: be found, so a scanner that matches nothing cannot pass as a clean tree. Drop a
#: name here in the same change that removes its last site.
_KNOWN_SITE_FILES = (
    "acp/client_start.py",
    "acp/runtime_class.py",
    "acp/runtime_host_requests.py",
    "acp/runtime_liveness.py",
    "acp/runtime_session_create.py",
    "acp/runtime_session_load.py",
    "acp/runtime_spawn_launch.py",
    "acp/runtime_tree_kill.py",
    "acp/session_provider.py",
    "providers/base.py",
    "session_parts/claims.py",
    "session_parts/provider_probes.py",
    "session_pid_sig.py",
    # Reached ONLY by the reflective family, so one of these failing is the signal
    # that the string-literal form stopped being counted.
    "process_identity.py",
    "workflows/agent_pool.py",
)


class Scan(NamedTuple):
    """One reading of one tree."""

    per_needle: Counter[str]
    per_file: Counter[str]
    witnesses: tuple[tuple[str, tuple[str, ...]], ...]
    owner_marked: int
    #: ``file:line (name)`` for every retired spelling found, in walk order.
    retired: tuple[str, ...]
    #: Owner-marked sites by file, what ``owner_marked`` sums.
    owner_per_file: Counter[str]


def _literal_cores(pattern: str) -> tuple[str, ...]:
    """The literal each alternative of ``pattern`` must contain to match.

    Valid for the one shape this file uses -- ``\\b`` assertions around an
    ``re.escape``-d literal, alternatives joined with ``|`` -- which
    ``test_needle_patterns_are_boundary_wrapped_literals`` pins by round-tripping
    the result through ``re.escape``. Such a pattern cannot match text that lacks
    its literal, and ``_blanked`` only ever replaces characters with spaces, so a
    file whose RAW text holds none of the literals has no text-family site and
    need not be tokenized. That is the whole pre-filter: it removes files that were
    always going to be non-matches and nothing else.
    """
    return tuple(re.sub(r"\\(.)", r"\1", alt.replace(r"\b", "")) for alt in pattern.split("|"))


#: The literals a file must contain for the text or retired family to find a site.
_TEXT_FAMILY_CORES: tuple[str, ...] = tuple(
    core
    for pattern in (*_NEEDLES.values(), *_RETIRED_READERS.values())
    for core in _literal_cores(pattern)
)


def _nfkc(text: str) -> str:
    """NFKC-normalise, matching how CPython folds identifiers at parse time.

    Same rule as ``test/source_corpus.py``: a reflective call written with a
    compatibility homoglyph of ``getattr`` is ``getattr`` in the AST but not in
    the bytes, so the reflective pre-filter looks at the normalised text. NFKC is
    the identity on ASCII, and ``isascii`` is O(1), so most files skip the pass.
    """
    if text.isascii():
        return text
    return unicodedata.normalize("NFKC", text)


def _blanked_pair(source: str) -> tuple[str, str]:
    """``source`` blanked two ways from ONE tokenization.

    First element: comments AND string literals blanked, what the text family
    reads. Second: comments blanked but STRING LITERALS LEFT IN PLACE, what the
    retired-reader scan reads -- a retired name comes back in two spellings and
    the reflective one puts it inside a string, which the first form erases.

    Spaces replace a blanked token's characters and newlines are kept, so offsets
    and line numbers still line up with the file on disk and a needle cannot match
    across a blanked region. Only ``COMMENT`` and ``STRING`` tokens are blanked --
    the token set the recorded baseline was measured with.
    """
    starts = [0]
    for line in source.split("\n"):
        starts.append(starts[-1] + len(line) + 1)
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        # An unparseable module is scanned raw rather than skipped: a file the
        # tokenizer refuses is the one place a site could hide for free.
        return source, source
    code: list[str] = []
    strings_kept: list[str] = []
    cursor = 0
    for token in tokens:
        if token.type not in (tokenize.COMMENT, tokenize.STRING):
            continue
        (start_row, start_col), (end_row, end_col) = token.start, token.end
        start = starts[start_row - 1] + start_col
        end = min(starts[end_row - 1] + end_col, len(source))
        if start < cursor or end <= start:
            continue
        kept = source[cursor:start]
        segment = source[start:end]
        blank = "\n".join(" " * len(part) for part in segment.split("\n"))
        code.append(kept)
        code.append(blank)
        strings_kept.append(kept)
        strings_kept.append(blank if token.type == tokenize.COMMENT else segment)
        cursor = end
    tail = source[cursor:]
    return "".join(code) + tail, "".join(strings_kept) + tail


def _blanked(source: str) -> str:
    """``source`` with every comment and string literal blanked in place."""
    return _blanked_pair(source)[0]


def _comments_blanked(source: str) -> str:
    """``source`` with comments blanked but STRING LITERALS LEFT IN PLACE.

    What the retired-reader scan reads, and the difference matters: a retired name
    comes back in two spellings, and the reflective one puts it inside a string
    (``getattr(p, "runtime_info", None)``). ``_blanked`` blanks strings, so a scan
    built on it sees the attribute spelling only and the reflective spelling
    returns for free. Comments are still blanked, because a comment naming a
    retired reader is prose about it, not a reading -- the same line the rest of
    this file draws.
    """
    return _blanked_pair(source)[1]


@file_facts.per_text
def _reflective_spans(source: str) -> list[tuple[int, int]]:
    """(first line, last line) of every reflective reader call in ``source``.

    A call qualifies when its function is one of ``_REFLECTIVE_FUNCS`` and its
    second positional argument is a string constant naming a reader. Resolving
    this through the syntax tree rather than the text is what makes a nested
    receiver and a formatter-wrapped call visible, and it also means a docstring
    quoting the pattern is not a site.
    """
    folded = _nfkc(source)
    if not any(func in folded for func in _REFLECTIVE_FUNCS):
        return []
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Name) or func.id not in _REFLECTIVE_FUNCS:
            continue
        if len(node.args) < 2:
            continue
        name = node.args[1]
        if not isinstance(name, ast.Constant) or not isinstance(name.value, str):
            continue
        if name.value not in _REFLECTIVE_NAMES:
            continue
        spans.append((node.lineno, node.end_lineno or node.lineno))
    return spans


def _in_scope(path: Path) -> bool:
    text = path.as_posix()
    if any(part in text for part in _EXCLUDED_PARTS):
        return False
    return not path.name.startswith("test_")


def _scan_tree(root: Path) -> Scan:
    """Read ``root`` once. Uncached, so a test may point it at a fixture tree.

    Every ``*.py`` in scope is read; only the files that can hold a site are
    tokenized or parsed (see ``_literal_cores`` and ``_nfkc``). Nothing but the
    counts is retained, so the walk leaves no source text behind on the worker.
    """
    per_needle: Counter[str] = Counter()
    per_file: Counter[str] = Counter()
    owner_per_file: Counter[str] = Counter()
    witnesses: dict[str, list[str]] = {name: [] for name in (*_NEEDLES, _REFLECTIVE)}
    owner_marked = 0
    retired: list[str] = []
    base = f"{root.as_posix()}/"
    for path in sorted(root.rglob("*.py")):
        if not _in_scope(path):
            continue
        relative = path.as_posix().removeprefix(base)
        source = path.read_text(encoding="utf-8", errors="replace")
        raw_lines: list[str] | None = None

        def line_of(offset: int) -> int:
            return source.count("\n", 0, offset) + 1

        def record(name: str, count: int, exempt: bool) -> None:
            nonlocal owner_marked
            if exempt:
                owner_marked += count
                owner_per_file[relative] += count
                return
            per_needle[name] += count
            per_file[relative] += count
            if relative not in witnesses[name]:
                witnesses[name].append(relative)

        if any(core in source for core in _TEXT_FAMILY_CORES):
            code, strings_kept = _blanked_pair(source)
            for name, pattern in _NEEDLES.items():
                for match in re.finditer(pattern, code):
                    if raw_lines is None:
                        raw_lines = source.split("\n")
                    record(name, 1, _OWNER_MARKER in raw_lines[line_of(match.start()) - 1])
            for name, pattern in _RETIRED_READERS.items():
                for match in re.finditer(pattern, strings_kept):
                    retired.append(f"{relative}:{line_of(match.start())} ({name})")
            del code, strings_kept

        for first, last in _reflective_spans(source):
            if raw_lines is None:
                raw_lines = source.split("\n")
            span = raw_lines[first - 1 : last]
            record(_REFLECTIVE, 1, any(_OWNER_MARKER in line for line in span))
    frozen = tuple((name, tuple(files)) for name, files in witnesses.items())
    return Scan(per_needle, per_file, frozen, owner_marked, tuple(retired), owner_per_file)


@functools.lru_cache(maxsize=1)
def _scan() -> Scan:
    """The product tree's reading. Cached: every assertion reads the same one."""
    return _scan_tree(_SRC)


def _report(scan: Scan) -> str:
    total = sum(scan.per_needle.values())
    by_needle = "\n".join(f"  {c:4d}  {n}" for n, c in sorted(scan.per_needle.items()))
    by_file = "\n".join(
        f"  {c:4d}  {n}" for n, c in sorted(scan.per_file.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    return (
        f"pid-reader sites: {total} in {len(scan.per_file)} files "
        f"(recorded {sum(c for c, _ in _BASELINE.values())}, "
        f"owner-marked and counted apart: {scan.owner_marked})\n"
        f"by needle:\n{by_needle}\n"
        f"by file:\n{by_file}"
    )


def test_needle_patterns_are_boundary_wrapped_literals() -> None:
    """The pre-filter is only sound for the pattern shape ``_literal_cores`` assumes.

    Each pattern must be ``\\b`` assertions around ``re.escape``-d literals joined
    by ``|``, with no whitespace in a literal (blanking writes spaces, so a literal
    containing one could be manufactured by blanking). A needle written any other
    way -- a character class, a quantifier, an optional group -- could match a file
    the raw-text pre-filter skips, and this test is what refuses it.
    """
    for name, pattern in (*_NEEDLES.items(), *_RETIRED_READERS.items()):
        cores = _literal_cores(pattern)
        assert cores and all(cores), f"{name}: a pattern alternative has no literal core"
        assert "|".join(re.escape(core) for core in cores) == pattern.replace(r"\b", ""), (
            f"{name}: pattern {pattern!r} is not word boundaries around escaped literals; "
            "the raw-text pre-filter cannot vouch for it"
        )
        assert not any(
            ch.isspace() for core in cores for ch in core
        ), f"{name}: a literal with whitespace could be created by blanking"
        assert all(
            re.search(pattern, core) for core in cores
        ), f"{name}: pattern does not match its own literal"


def test_every_needle_is_reachable_through_the_prefilter(tmp_path: Path) -> None:
    """A file holding exactly one site per needle is tokenized and counted.

    The real-tree witness test proves the same thing against ``src``; this one
    proves it against a tree the pre-filter has never seen, so a needle whose
    literal the pre-filter failed to derive fails here with its own name rather
    than as a mysterious drop in the total.
    """
    sites: dict[str, str] = {
        "get" + "_pid()": "def f(s):\n    return s.get" + "_pid()\n",
        "." + "_pid": "def f(p):\n    return p." + "_pid\n",
        "process" + "_instance": "def f(p):\n    return p.process" + "_instance\n",
        "is_process" + "_alive": "def f(p):\n    return p.is_process" + "_alive()\n",
        "sidecar": "def f(k):\n    return verify_session" + "_pid(k)\n",
    }
    assert set(sites) == set(_NEEDLES), "every needle needs a fixture spelling here"
    for index, (name, body) in enumerate(sites.items()):
        (tmp_path / f"m{index}.py").write_text(body, encoding="utf-8")
    scan = _scan_tree(tmp_path)
    assert {name: scan.per_needle[name] for name in _NEEDLES} == {name: 1 for name in _NEEDLES}
    assert scan.owner_marked == 0 and scan.retired == ()


def test_every_needle_finds_a_site() -> None:
    """A needle that matches nothing makes the ratchet pass for the wrong reason."""
    dead = sorted(name for name, files in _scan().witnesses if not files)
    assert not dead, (
        "these pid-reader needles match nothing in src/kiro_crew: "
        + ", ".join(dead)
        + ". Either the surface is genuinely gone -- then remove the needle and "
        "lower the baseline in the same change -- or the spelling drifted and the "
        "ratchet is measuring an empty set."
    )


def test_a_retired_reader_spelling_stays_retired() -> None:
    """A reader removed from ``src`` must not return under the name it had.

    The needle for it is gone, because a needle that matches nothing is exactly
    the vacuous pass this file refuses. Without this assertion that removal also
    removes the guard, so the old spelling could be reintroduced for free and the
    total would not move.

    Read off the same cached scan as the count, where the retired patterns run
    over the comments-blanked text (string literals kept, so the reflective
    spelling is refused too) rather than tokenizing the tree a second time.
    """
    offenders = list(_scan().retired)
    assert not offenders, (
        "a retired pid-reader spelling is back in src/kiro_crew: "
        + ", ".join(offenders)
        + ". Take the opaque handle the owning module mints instead. If the name "
        "is genuinely wanted for something unrelated to reading a process, drop it "
        "from _RETIRED_READERS and say why in the same change."
    )


def test_both_spellings_of_a_retired_reader_are_refused(tmp_path: Path) -> None:
    """The attribute form AND the string form, with prose still allowed.

    A retired name returns in two shapes and only one of them is an attribute, so
    a guard reading ``_blanked`` would let the reflective shape back in silently
    while the count stayed put. Exercised against a fixture tree rather than
    asserted about the scanner, because that is the shape the escape actually had.
    """
    retired = "runtime" + "_info"
    pattern = _RETIRED_READERS[retired]

    attribute_form = f"def f(p):\n    return p.{retired}()\n"
    reflective_form = f'def f(p):\n    return getattr(p, "{retired}", None)\n'
    prose_only = (
        f"def f(p):\n    # the {retired} pair is retired; take the handle\n    return None\n"
    )

    for label, source in (("attribute", attribute_form), ("reflective", reflective_form)):
        code = _comments_blanked(source)
        assert re.search(pattern, code), f"the {label} spelling escaped the retired-reader scan"

    assert not re.search(pattern, _comments_blanked(prose_only)), (
        "a comment naming a retired reader is prose about it, not a reading, and "
        "must not be reported as a site"
    )

    # The same three shapes through the real tree scan, which is what the ratchet
    # asserts on: both readings are reported with their line, the prose is not.
    fixture = tmp_path / "kiro_crew"
    fixture.mkdir()
    (fixture / "attribute.py").write_text(attribute_form, encoding="utf-8")
    (fixture / "m.py").write_text(reflective_form, encoding="utf-8")
    (fixture / "prose.py").write_text(prose_only, encoding="utf-8")
    scan = _scan_tree(fixture)
    assert scan.retired == (f"attribute.py:2 ({retired})", f"m.py:2 ({retired})")

    # The reflective shape must ALSO move the count, so the two guards disagree on
    # nothing: the name stays in _REFLECTIVE_NAMES for exactly this reason.
    assert sum(scan.per_needle.values()) == 1


def test_known_reader_files_are_still_counted() -> None:
    """The scanner reaches the modules the migration is about."""
    per_file = _scan().per_file
    missing = [name for name in _KNOWN_SITE_FILES if per_file.get(name, 0) == 0]
    assert not missing, (
        "no pid-reader site found in: "
        + ", ".join(missing)
        + ". If a module is genuinely migrated, drop it from _KNOWN_SITE_FILES in "
        "the same change; otherwise the scan is not reaching the tree."
    )


def test_reflective_reads_survive_nesting_and_wrapping(tmp_path: Path) -> None:
    """The shapes a text match cannot see are counted.

    Each of these keeps the reading while moving the number: a receiver that is
    itself a call, and a call the formatter splits across lines.
    """
    name = "_" + "pid"
    module = tmp_path / "shapes.py"
    module.write_text(
        "def plain(p):\n"
        f'    return getattr(p, "{name}", None)\n'
        "\n\n"
        "def nested(p):\n"
        f'    return getattr(getattr(p, "client", None), "{name}", None)\n'
        "\n\n"
        "def wrapped(p):\n"
        "    return getattr(\n"
        "        p,\n"
        f'        "{name}",\n'
        "        None,\n"
        "    )\n"
        "\n\n"
        "def prose(p):\n"
        f'    """Not a site: getattr(p, "{name}", None) inside a docstring."""\n'
        "    return None\n",
        encoding="utf-8",
    )
    scan = _scan_tree(tmp_path)
    assert scan.per_needle[_REFLECTIVE] == 3, (
        "expected the plain, nested and wrapped calls and NOT the docstring: "
        f"{dict(scan.per_needle)}"
    )
    assert scan.owner_marked == 0


def test_a_homoglyph_reflective_call_is_still_counted(tmp_path: Path) -> None:
    """The reflective pre-filter reads the text the way the parser does.

    CPython NFKC-folds identifiers, so ``\\uff47etattr`` (a fullwidth ``g``) IS
    ``getattr`` in the AST while the raw bytes hold no ``getattr`` at all. A
    pre-filter on raw bytes would skip the file and let the reading through green;
    the normalised pre-filter must not.
    """
    name = "_" + "pid"
    module = tmp_path / "wide.py"
    module.write_text(
        "def f(p):\n    return \uff47et" + f'attr(p, "{name}", None)\n',
        encoding="utf-8",
    )
    scan = _scan_tree(tmp_path)
    assert scan.per_needle[_REFLECTIVE] == 1, dict(scan.per_needle)


def test_owner_marker_exempts_a_site_and_is_counted_apart(tmp_path: Path) -> None:
    """The exemption is exercised through the real scan, not a synthetic match.

    Deleting the exemption branch has to fail a test, and a marked site has to
    stay visible as marked -- otherwise marking an ordinary reader would move it
    out of the total for free.
    """
    name = "_" + "pid"
    module = tmp_path / "owned.py"
    module.write_text(
        "def ordinary(p):\n"
        f"    return p.{name}\n"
        "\n\n"
        "def owned(p):\n"
        f"    return p.{name}  # {_OWNER_MARKER}: the pool owns this runtime\n"
        "\n\n"
        "def owned_reflective(p):\n"
        f'    return getattr(p, "{name}", None)  # {_OWNER_MARKER}: same\n',
        encoding="utf-8",
    )
    scan = _scan_tree(tmp_path)
    assert sum(scan.per_needle.values()) == 1, (
        "only the unmarked site counts toward the total: " f"{dict(scan.per_needle)}"
    )
    assert scan.owner_marked == 2, (
        "both marked sites must be reported as marked rather than dropped: " f"{scan.owner_marked}"
    )
    assert scan.owner_per_file == {"owned.py": 2}, dict(scan.owner_per_file)
    assert _measured(scan) == {"owned.py": (1, 2)}


def test_a_site_inside_prose_is_not_counted(tmp_path: Path) -> None:
    """Blanking still runs on a file the pre-filter lets through.

    The pre-filter admits a file on its RAW text, which includes comments and
    strings, so a file whose only spelling of a reader is prose is tokenized and
    must then come out empty -- the half of the contract the pre-filter does not
    cover.
    """
    name = "_" + "pid"
    module = tmp_path / "prose.py"
    module.write_text(
        "def f(p):\n"
        f"    # p.{name} used to be read here; take the lease handle\n"
        f'    return "p.{name} is retired"\n',
        encoding="utf-8",
    )
    scan = _scan_tree(tmp_path)
    assert sum(scan.per_needle.values()) == 0, dict(scan.per_needle)


def _measured(scan: Scan) -> dict[str, tuple[int, int]]:
    """``(counted, owner-marked)`` per file that holds either, in ``_BASELINE``'s shape."""
    files = set(scan.per_file) | set(scan.owner_per_file)
    return {name: (scan.per_file[name], scan.owner_per_file[name]) for name in sorted(files)}


def _drift(
    measured: dict[str, tuple[int, int]], baseline: dict[str, tuple[int, int]]
) -> dict[str, tuple[tuple[int, int], tuple[int, int]]]:
    """``file -> (recorded, measured)`` for every file whose pair differs."""
    return {
        name: (baseline.get(name, (0, 0)), measured.get(name, (0, 0)))
        for name in sorted(set(measured) | set(baseline))
        if baseline.get(name, (0, 0)) != measured.get(name, (0, 0))
    }


def _lines_to_write(drift: dict[str, tuple[tuple[int, int], tuple[int, int]]]) -> str:
    """The ``_BASELINE`` lines that make the table match, one per drifted file."""
    return "\n".join(
        (
            f"  delete the line for {name!r}  # was {was}"
            if now == (0, 0)
            else f'    "{name}": {now},  # was {was}'
        )
        for name, (was, now) in drift.items()
    )


def test_drift_names_each_file_and_the_line_to_write() -> None:
    baseline = {"a.py": (3, 0), "b.py": (1, 1), "gone.py": (2, 0)}
    measured = {"a.py": (3, 0), "b.py": (1, 2), "new.py": (1, 0)}
    drift = _drift(measured, baseline)
    assert drift == {
        "b.py": ((1, 1), (1, 2)),
        "gone.py": ((2, 0), (0, 0)),
        "new.py": ((0, 0), (1, 0)),
    }
    assert _lines_to_write(drift).splitlines() == [
        '    "b.py": (1, 2),  # was (1, 1)',
        "  delete the line for 'gone.py'  # was (2, 0)",
        '    "new.py": (1, 0),  # was (0, 0)',
    ]


def test_the_baseline_holds_no_empty_entry() -> None:
    """A ``(0, 0)`` line matches a file with no site, so it would never go stale."""
    assert sorted(name for name, pair in _BASELINE.items() if pair == (0, 0)) == []


def test_owner_marked_sites_match_the_recorded_count() -> None:
    """Marking a reader is a declaration, so each file's number of marks is pinned too."""
    scan = _scan()
    drift = {
        name: pair
        for name, pair in _drift(_measured(scan), _BASELINE).items()
        if pair[0][1] != pair[1][1]
    }
    assert not drift, (
        f"owner-marked pid readers changed in {len(drift)} file(s). The marker says a reading "
        "belongs to the module that owns a runtime or the one function that ends it. Adding "
        "one is a declaration: set that file's entry in _BASELINE in the same commit, so "
        "marking an ordinary reader cannot quietly move it out of the count:\n"
        + _lines_to_write(drift)
        + "\n"
        + _report(scan)
    )


def test_pid_reader_sites_match_the_recorded_count_exactly() -> None:
    scan = _scan()
    drift = {
        name: pair
        for name, pair in _drift(_measured(scan), _BASELINE).items()
        if pair[0][0] != pair[1][0]
    }
    risen = {name: pair for name, pair in drift.items() if pair[1][0] > pair[0][0]}
    if risen:
        raise AssertionError(
            "this change ADDS a place that reads a runtime's pid. A runtime is shared, so a "
            "per-session pid reading attributes one process to one of its tenants. Take the "
            "lease handle instead. If the reading really is the pool's own -- the module that "
            f"owns the runtime, or the one function that ends it -- put `# {_OWNER_MARKER}: "
            "<why>` on the line and raise that file's owner-marked number in _BASELINE.\n"
            + _lines_to_write(risen)
            + "\n"
            + _report(scan)
        )
    if drift:
        raise AssertionError(
            "this change removes pid reader(s), which is the point -- now record it: set "
            "these _BASELINE entries in this same commit. Each entry is an exact count rather "
            "than a ceiling, because a ceiling would leave room for a future reader to fill "
            "silently.\n" + _lines_to_write(drift) + "\n" + _report(scan)
        )
