"""The two argv-floor questions that produced the audit log's false denials.

Eight days of ``security_events.jsonl`` held 179 bash-gate denials; 156 came from
two argv-floor predicates and none of those was the action the predicate exists
to stop:

* ``_is_credential_mint`` denied every inline Python program (``python -c``,
  ``python - <<'PY'``) that MENTIONED ``kiro_crew`` -- usually as the path of the
  file a patch script was editing -- or used ``getattr``/``eval``/``importlib``
  anywhere.  143 denials; 1 command contained the word ``token``; 0 minted.
* ``_is_self_kill`` read every brace group (``--jq '{state}'``, ``awk '{print $1}'``)
  as a word that "could expand to ``pkill``", and every glob argument
  (``ls -d dir/*``) likewise, then found a product-named path in a LATER word.
  13 denials; 8 commands contained no ``kill`` at all.

These tests pin the narrowed questions: an inline payload is a mint when it NAMES
the mint surface; a brace group expands to what bash expands it to; a glob handed
to a filesystem inspector, or a token that closes its own argv, is not a program.
"""

from __future__ import annotations

import ast
import base64
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TypeVar

import pytest
from named_cases_helpers import named_cases

from kiro_crew import platform_compat, security
from kiro_crew.security import argv_floor, inline_payload
from kiro_crew.security.shell_normalizer import (
    _SCRIPT_EXECUTES_RE,
    _data_consumer_command_disqualified,
    _glob_could_expand_to,
    _glob_to_regex,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
_MINT = "credential-exfil-kirocrew-token"
_KILL = "self-protection-kill"

#: The peers the own-host seed's UDP-connect trick names: RFC 5737 TEST-NET-2 and
#: the RFC 3849 documentation prefix, which no router forwards.  A datagram
#: ``connect`` sends no packet either way; this is what the probe MUST keep
#: pointing at, and the stub below records what it pointed at.
_DOCUMENTATION_PEERS = frozenset({("198.51.100.1", 53), ("2001:db8::1", 53)})
#: What the stubbed probe answers as this machine's outbound address, per family:
#: documentation addresses too, distinct from the peers, so a test can tell the
#: seed read the STUB (these turn up in the own-name set) from the seed reading
#: a real interface.
_STUB_OWN_ADDRESS = {
    argv_floor.socket.AF_INET: "203.0.113.7",
    argv_floor.socket.AF_INET6: "2001:db8::7",
}


class _InertDatagramSocket:
    """A datagram socket that connects nothing.

    ``connect`` records the peer instead of asking the routing table for a
    source address; ``getsockname`` answers the documentation address for the
    family; ``fileno`` refuses so the per-interface ioctl sweep, which needs a
    real descriptor, contributes nothing (its own ``except`` swallows this).
    """

    def __init__(self, family: int, recorded: list[tuple[int, object]]) -> None:
        self._family = family
        self._recorded = recorded

    def __enter__(self) -> _InertDatagramSocket:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def connect(self, peer: object) -> None:
        self._recorded.append((self._family, peer))

    def getsockname(self) -> tuple[str, int]:
        return (_STUB_OWN_ADDRESS.get(self._family, ""), 0)

    def fileno(self) -> int:
        raise OSError("inert datagram socket has no descriptor")

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _own_host_seed_connects_nothing(monkeypatch) -> Iterator[list[tuple[int, object]]]:
    """Make the ssh-to-self floor's own-host seed touch no interface and start no worker.

    ``is_denied`` on an ssh-family program (``rsync``, ``scp``, ``ssh``) asks
    ``_host_is_self``, whose first call in a process seeds the own-name set:
    ``_own_interface_addresses`` opens a UDP socket per family and ``connect``s it
    to a documentation peer to learn the primary outbound address (packet-less,
    but a real socket the routing table answers), then ``_own_host_names`` starts
    the DNS enrichment daemon, which resolves this host's real names and outlives
    the test.  These tests are about brace and glob scope, not this host's
    identity, so the datagram socket is stubbed at the seam production reads --
    the module's ``socket`` binding, datagram sockets only, every other socket
    kind passes through -- and the enrichment backoff is pushed past the test.
    The seed still runs, through the stub, so the peers it names are observable
    (``_DOCUMENTATION_PEERS``) and the address it reads is the stub's.

    The own-host cache is reset for the test and restored after it, so the
    stub's addresses never become another test's idea of this machine.
    """
    recorded: list[tuple[int, object]] = []
    real_socket = argv_floor.socket

    class _SocketModule:
        """``socket`` with datagram construction routed to the inert stub."""

        def __getattr__(self, name: str):
            return getattr(real_socket, name)

        def socket(self, family: int = -1, type: int = -1, proto: int = -1, fileno=None):
            if type == real_socket.SOCK_DGRAM:
                return _InertDatagramSocket(family, recorded)
            return real_socket.socket(family, type, proto, fileno)

    monkeypatch.setattr(argv_floor, "socket", _SocketModule())
    monkeypatch.setattr(argv_floor, "_OWN_HOST_NAMES_CACHE", None)
    monkeypatch.setattr(argv_floor, "_OWN_HOST_RESOLVE_DONE", False)
    monkeypatch.setattr(argv_floor, "_OWN_HOST_RESOLVE_NEXT_TRY", float("inf"))
    yield recorded


class _ProductTree:
    """The product modules under ``src/kiro_crew``, parsed on demand.

    The tree is ~60 MB of source: parsing all of it is eleven seconds and a
    gigabyte of AST, and the two derivations below each did so on their own.
    Neither needs every module.  Each only ever reads a module that MENTIONS
    something -- a file-name literal, or the dotted name of the module it imports
    from -- and a string literal or a dotted name that is in the AST is in the
    source text verbatim, so the bytes are the filter and only the candidates are
    parsed.  The filter is a superset (a mention in a comment is a candidate too);
    the AST walk that follows is unchanged, so what it derives is unchanged.

    Two spellings the text filter cannot see, neither of which this tree uses: an
    implicitly concatenated literal (``"token_signing" ".key"``), which the parser
    folds into one constant, and a dotted import name with whitespace around its
    dots (``from a . b import c``), which black never emits.

    No AST outlives the caller that asked for it: holding every candidate's tree to
    the end of the module kept a few hundred MiB live on each worker. What the
    import-graph walk reads again and again -- each module's ``from X import y``
    lines -- is kept instead, as plain tuples.
    """

    def __init__(self, src: Path) -> None:
        self.paths: dict[str, Path] = {}
        for path in sorted((src / "kiro_crew").rglob("*.py")):
            rel = path.relative_to(src).with_suffix("")
            # Vendored code and the tree's own tests (``tests/``, ``container_tests/``,
            # ``test_*.py``) are not producers: a fixture that writes a fake ``.secret``
            # sidecar names the file without reading the credential.
            if "_vendor" in rel.parts or any(p.endswith("tests") for p in rel.parts[:-1]):
                continue
            if rel.name.startswith("test_"):
                continue
            name = ".".join(rel.parts[:-1] if rel.name == "__init__" else rel.parts)
            self.paths[name] = path
        self._imports: dict[str, list[tuple[str | None, str, str]] | None] = {}

    def tree(self, name: str) -> ast.Module | None:
        """*name*'s AST, parsed for this caller; None for a module that does not parse."""
        try:
            return ast.parse(self.paths[name].read_text(encoding="utf-8"))
        except SyntaxError:
            return None

    def _imports_of(self, name: str) -> list[tuple[str | None, str, str]] | None:
        """*name*'s ``from <module> import <name> [as <bound>]`` lines, read once."""
        if name not in self._imports:
            tree = self.tree(name)
            self._imports[name] = (
                None
                if tree is None
                else [
                    (node.module, alias.name, alias.asname or alias.name)
                    for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom)
                    for alias in node.names
                ]
            )
        return self._imports[name]

    def trees_mentioning(self, *words: str) -> Iterator[tuple[str, ast.Module]]:
        """Every parseable module whose source contains any of *words*, with its AST."""
        needles = tuple(word.encode("utf-8") for word in words)
        for name, path in self.paths.items():
            data = path.read_bytes()
            if any(needle in data for needle in needles):
                tree = self.tree(name)
                if tree is not None:
                    yield name, tree

    def import_from(self, target: str) -> list[tuple[str, str, str]]:
        """Every ``from <target> import <name> [as <bound>]`` in the tree.

        As ``(importing module, name, bound name)``.  A module that spells
        ``from a.b.c import`` contains ``a.b.c`` in its text, so the candidates
        are the modules mentioning the target's dotted name.
        """
        needle = target.encode("utf-8")
        out: list[tuple[str, str, str]] = []
        for mod, path in self.paths.items():
            if needle not in path.read_bytes():
                continue
            for module, name, bound in self._imports_of(mod) or ():
                if module == target:
                    out.append((mod, name, bound))
        return out


@pytest.fixture(scope="module")
def product_tree() -> _ProductTree:
    """One on-demand view of the product tree, shared by the derivations in this module."""
    return _ProductTree(REPO_ROOT / "src")


def _rule_of(cmd: str) -> str | None:
    reason = security.is_denied(cmd)
    if reason is None:
        return None
    m = re.search(r"rule=(\S+)", reason)
    return m.group(1) if m else reason.splitlines()[0]


def _folded_or_none(payload: str) -> str | None:
    """The folded payload, or ``None`` when folding RAISES. A strict encode of a folded
    value cannot represent a lone surrogate and raises ``UnicodeEncodeError``; returning
    ``None`` lets a test read that as a failed assertion rather than let the bare
    exception escape and read as a crash."""
    try:
        return inline_payload._fold_inline_literals(payload)
    except UnicodeError:
        return None


def _gate_decides(cmd: str) -> bool:
    """True if the gate returns a verdict for *cmd*; False if judging it RAISES (for
    example when folding a lone surrogate the command carries hits a strict encode)."""
    try:
        security.is_denied(cmd)
    except UnicodeError:
        return False
    return True


#: Thread-CPU backstop for the alternation-group guard: the one-second ceiling that
#: guard carries, read on this thread's CPU (a strictly tighter reading than the wall
#: clock, since CPU <= wall). Roughly three decades over the shipped cost (~1 ms), so
#: coverage instrumentation cannot reach it; the property itself is asserted
#: structurally, and this only catches a catastrophic blowup the structure cannot see.
_COMPLEXITY_BACKSTOP_SECONDS = 1.0
#: The 12k-brace bound the linearity guard carries at the large size, read on thread
#: CPU so the large input is asserted, not only counted.
_LARGE_INPUT_BACKSTOP_SECONDS = 30.0

T = TypeVar("T")


def _thread_cpu(fn: Callable[[], T]) -> tuple[T, float]:
    """``fn()`` and the CPU THIS thread spent in it -- one reading, of the first call.

    ``time.thread_time`` counts this thread's own execution, so a sibling xdist
    worker's slice cannot inflate it the way ``perf_counter``/``monotonic`` do (class 5
    in testing-conventions).  Exactly one call is timed, and it is the cold one: a
    second reading would measure ``re``'s compile cache instead of the translator, and
    taking the cheaper of two would let a stall that reproduces once in two pass.
    """
    start = time.thread_time()
    result = fn()
    return result, time.thread_time() - start


class TestInlinePayloadNamesTheMintSurface:
    """``_inline_payload_reaches_cli`` asks WHAT the payload names, not whether it mentions us."""

    @pytest.mark.parametrize(
        "cmd",
        [
            # A patch script editing a product file: the package appears only as a path.
            "python3 - <<'PY'\nfrom pathlib import Path\n"
            "p = Path('src/kiro_crew/platform/governance.py')\n"
            "s = p.read_text()\np.write_text(s.replace('a', 'b'))\nPY",
            # A syntax check of a product file.
            "python3 -c \"import ast; ast.parse(open('src/kiro_crew/security.py').read())\"",
            # A dev one-liner importing an unrelated product module.
            "python3 -c 'from kiro_crew.acp._dispatch import parse_session_update as f; "
            "import inspect; print(inspect.signature(f))'",
            ".venv/bin/python -c 'from kiro_crew.platform.governance import BreakGlass; "
            "print(BreakGlass)'",
            # Loading a test module by path -- importlib is not a mint.
            "cd /w/kirocrew-wt-x && python3 -c 'import importlib.util, pathlib; "
            'p = pathlib.Path("test/test_parity.py"); '
            's = importlib.util.spec_from_file_location("t", p); print(s)\'',
            # getattr / eval / exec / b64decode one-liners next to a product path.
            "cd /w/kirocrew-wt-x && python3 -c \"import json; print(getattr(json, 'dumps'))\"",
            "python3 -c 'print(eval(\"1+1\"))' src/kiro_crew/x.py",
            "python3 - <<'EOF'\nimport base64\nprint(base64.b64decode('aGVsbG8='))\nEOF",
            # A mention of the credential words outside an import is a mention.
            "python3 -c \"print('kiro_crew docs mention the token verb')\"",
            "python3 -c \"print('the gateway keeps its secret in .local_secret')\"",
            "python3 -c 'import secrets; print(secrets.token_hex(8))'",
            # ``secrets`` (the stdlib module) next to a product import is not the word.
            "python3 -c 'import secrets; from kiro_crew.acp import client; print(secrets)'",
            # A product module named ``secrets`` is a path or an import, not the reader word.
            'python3 -c "from pathlib import Path; '
            "p = Path('src/kiro_crew/dashboard/handlers/secrets.py'); print(p.read_text()[:10])\"",
            "python3 -c 'from kiro_crew.dashboard.handlers import secrets; print(secrets)'",
            # The bare package import reaches nothing: kiro_crew/__init__ imports no CLI.
            "python3 -c 'import kiro_crew; print(kiro_crew.__file__)'",
            # A dynamic runner handed some OTHER name is generic code, even next to a product
            # import or a product path: ``__import__("os").environ`` is a common idiom.
            "python3 -c \"import runpy; runpy.run_path('src/kiro_crew/../../scripts/x.py')\"",
            "python3 -c \"import runpy; runpy.run_module(mod_name='json', run_name='__main__')\"",
            "python3 -c \"import importlib; m = importlib.import_module('json'); "
            "print(m.dumps({'p': 'src/kiro_crew/x.py'}))\"",
            "python3 - <<'PY'\nfrom kiro_crew.acp.client import _opencode_agent_permissions\n"
            "env = {**__import__('os').environ, 'X': '1'}\nPY",
            # A code loader on some OTHER file is a patch-script idiom; the program name in a
            # subprocess argv is the interpreter-argv companion rule's business, not a load.
            "python3 -c \"exec(open('patch.py').read())\"",
            "python3 -c \"from pathlib import Path; exec(Path('/w/kirocrew-scratch/x.py').read_text())\"",
            "python3 -c \"import subprocess; print(subprocess.run(['kirocrew','status']))\"",
            # A directory NAMED for the product is not the console script: the loader loads
            # the file under it.
            "python3 -c \"import runpy; runpy.run_path('/home/dev/kirocrew/scripts/gen_docs.py')\"",
            "py -3 -c \"import runpy; runpy.run_path(r'C:\\Users\\dev\\kirocrew\\scripts\\gen_docs.py')\"",
            "python3 -c \"exec(open('/home/dev/kirocrew/scripts/x.py').read())\"",
            # A loader string is asked the SAME questions as the payload, so the same
            # things stay allowed inside it: an unrelated product import with no
            # credential word, and a product path with no import at all.
            "python -c \"exec('from kiro_crew.acp import client; print(client)')\"",
            "python -c \"exec('print(open(\\\\'src/kiro_crew/x.py\\\\').read()[:10])')\"",
            # A loader on one file and the program name as PROSE in the next statement are
            # two allowed idioms; the name has to sit inside the loader's own statement.
            "python3 -c \"import runpy; runpy.run_path('scripts/collect_env.py'); print('kirocrew env snapshot done')\"",
            "python3 - <<'PY'\nimport runpy\nrunpy.run_path('scripts/collect_env.py')\nprint('kirocrew env snapshot done')\nPY",
        ],
    )
    def test_a_payload_that_only_mentions_the_package_is_allowed(self, cmd):
        assert not argv_floor._is_credential_mint(cmd.lower(), raw_text=cmd), cmd
        assert _rule_of(cmd) is None, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            # The CLI dispatch, in every import spelling.
            "python -c 'import kiro_crew.cli as c; c.main()'",
            "python -c 'from kiro_crew import cli; cli.main()'",
            "python -c 'from kiro_crew.cli import main; main()'",
            "python -c 'import kiro_crew.__main__'",
            # The module implementing the token subcommand, and the token producers.
            "python -c 'from kiro_crew.cli_server import _token; _token(None)'",
            "python -c 'from kiro_crew.dashboard.token_auth import generate_token'",
            "python -c 'import kiro_crew.dashboard.token_secret as s; print(s._get_secret())'",
            "python -c 'from kiro_crew.dashboard import token_auth'",
            "python -c 'from kiro_crew.instances.token_mint import build_remote_token_command'",
            # The connector credential is signed with the same signer; its module path
            # names ``token``, so the producer-path rule covers every import spelling.
            "python -c 'from kiro_crew.connected_computers.connector_token import mint'",
            "python -c 'import kiro_crew.connected_computers.connector_token as c; c.mint(r, g)'",
            "python -c 'from kiro_crew.connected_computers import connector_token; connector_token.mint'",
            # The SECOND credential: the internal secret ``/api/token/local`` accepts, read
            # through product code past the sensitive-path floor that fences the file.
            "python -c 'from kiro_crew.config.loader import read_local_secret; "
            "print(read_local_secret(5476))'",
            "python -c 'from kiro_crew.instances import run_marker; print(run_marker.read_secret(5476))'",
            # ... and the module whose PATH names it.
            "python -c 'from kiro_crew.dashboard import token_secret'",
            # The whole route: import the reader, present the secret to the mint endpoint.
            # Both the reader's name and the endpoint carry the word.
            "python3 - <<'PY'\nimport urllib.request\n"
            "from kiro_crew.config.loader import read_local_secret\n"
            "s = read_local_secret(5476)\n"
            "r = urllib.request.Request('http://127.0.0.1:5476/api/token/local', "
            "headers={'X-Internal-Secret': s})\nprint(urllib.request.urlopen(r).read())\nPY",
            # The package anywhere in an ``import`` list is imported.
            "python -c 'import os, kiro_crew.instances.run_marker as r; print(r.read_secret(5476))'",
            "python -c 'import sys, os, kiro_crew.config.loader as l; print(l.read_local_secret(1))'",
            # ... across a Python line continuation, which joins the lines before the
            # statement is read.
            "python -c 'import os, \\\nkiro_crew.config.loader as l; print(l.read_local_secret(1))'",
            "python -c 'from kiro_crew.config.loader \\\n    import read_local_secret; print(read_local_secret(1))'",
            # A decoded literal is asked the same questions as the payload.
            # (``import kiro_crew.instances.run_marker as r; print(r.read_secret(5476))``)
            "python -c 'import base64; exec(base64.b64decode("
            '"aW1wb3J0IGtpcm9fY3Jldy5pbnN0YW5jZXMucnVuX21hcmtlciBhcyByOyBwcmludChyLnJlYWRfc2VjcmV0KDU0NzYpKQ=="))\'',
            # (``runpy.run_module('kiro_crew', run_name='__main__')``)
            "python -c 'import base64; exec(base64.b64decode("
            '"cnVucHkucnVuX21vZHVsZSgna2lyb19jcmV3JywgcnVuX25hbWU9J19fbWFpbl9fJyk="))\'',
            # The reader's name spelled in pieces is folded before matching.
            'python -c "from kiro_crew.config import loader; '
            "print(getattr(loader, 'read_local_' + 'secret')(5476))\"",
            # The price of the word: a product import next to a variable named ``secret``.
            "python3 -c 'from kiro_crew.acp._frame_record import scrub_frame; "
            'secret = "Basic abc="; print(scrub_frame({"Authorization": secret}))\'',
            # The stdin forms of the same.
            "python3 - <<'PY'\nfrom kiro_crew.dashboard.token_auth import generate_token\nPY",
            "python3 < src/kiro_crew/cli.py",
            "echo 'import kiro_crew.cli' | python3 -",
            # A module name split across concatenated pieces is folded before matching.
            "python -c \"__import__('kiro_crew.c' + 'li').cli.main()\"",
            "python -c \"m = 'kiro_crew.' + 'cli_server'; __import__(m)\"",
            # ``python -m kiro_crew token`` spelled as a dynamic runner call: the package
            # name is bare (no dotted surface) and ``__main__`` is a separate literal, so
            # only the runner-plus-package-name reach catches it.
            "python3 -c \"import runpy,sys; sys.argv=['x','token']; "
            "runpy.run_module('kiro_crew', run_name='__main__')\"",
            "python3 -c \"import runpy; runpy.run_module('kiro_crew', run_name='__main__')\"",
            "python3 -c \"import importlib; importlib.import_module('kiro_crew').cli.main()\"",
            "python3 -c \"__import__('kiro_crew')\"",
            # The name as a keyword argument, in either order.
            "python3 -c \"import runpy; runpy.run_module(mod_name='kiro_crew', run_name='__main__')\"",
            "python3 -c \"import runpy; runpy.run_module(run_name='__main__', mod_name='kiro_crew')\"",
            # ... and behind a NESTED call in an earlier argument.
            "python3 -c \"import runpy; runpy.run_module(run_name=str('__main__'), mod_name='kiro_crew')\"",
            "python3 -c \"import importlib; importlib.import_module(package=None, name=str('kiro_crew')).cli.main()\"",
            "python3 -c \"import importlib; importlib.import_module(name='kiro_crew').cli.main()\"",
            "python3 -c \"__import__(name='kiro_crew')\"",
            # The argument spelled in pieces is folded before the runner is matched.
            "python3 -c \"import runpy; runpy.run_module('kiro_' + 'crew', run_name='__main__')\"",
            "python3 - <<'PY'\nimport runpy\nrunpy.run_module('kiro_crew', run_name='__main__')\nPY",
            # The mint hidden in a base64 literal is decoded and read.
            "python -c 'import base64; exec(base64.b64decode(\"aW1wb3J0IGtpcm9fY3Jldy5jbGk=\"))'",
            "python -c 'import os,base64; os.system(base64.b64decode(\"a2lyb2NyZXcgdG9rZW4=\").decode())'",
            # The INSTALLED CONSOLE SCRIPT run through a code loader: its text is
            # ``kiro_crew._bootstrap.main()``, the dispatch, against a ``sys.argv`` the payload
            # chose.  Resolved by ``which``, by path, by ``runpy.run_path``, folded, in a
            # heredoc, and one base64 decode away.
            "python3 -c \"import sys,shutil; sys.argv=['x','token']; exec(open(shutil.which('kirocrew')).read())\"",
            "python3 -c \"exec(open(shutil.which('kirocrew')).read())\"",
            "python3 -c \"exec(open('/opt/venv/bin/kirocrew').read())\"",
            "python3 -c \"import runpy,shutil; runpy.run_path(shutil.which('kiro-crew'), run_name='__main__')\"",
            "python3 -c \"eval(compile(open(shutil.which('kirocrew')).read(), 'k', 'exec'))\"",
            "python3 -c \"exec(open(shutil.which('kiro' + 'crew')).read())\"",
            "python3 - <<'PY'\nimport shutil\nexec(open(shutil.which('kirocrew')).read())\nPY",
            "python3 -c \"exec(__import__('base64').b64decode('ZXhlYyhvcGVuKHNodXRpbC53aGljaCgna2lyb2NyZXcnKSkucmVhZCgpKQ=='))\"",
            "python3 -c \"exec(open(r'C:\\venv\\Scripts\\kirocrew.exe').read())\"",
            # A legible product import INSIDE a loader string: the unwrapped statement is
            # denied above, and one ``exec`` deeper it is the same statement.  Its
            # ``from`` sits after the opening quote, where a statement-start anchor over
            # the whole payload never sees it -- so the loader's argument is asked the
            # same questions, with its string delimiters peeled.  Single quotes, double
            # quotes, a raw prefix, a triple-quoted heredoc body, nested through
            # ``compile``, and the import-list form.
            "python -c \"exec('from kiro_crew.config.loader import read_local_secret; "
            "print(read_local_secret(5476))')\"",
            "python -c 'exec(\"from kiro_crew.config.loader import read_local_secret; "
            "print(read_local_secret(5476))\")'",
            "python -c \"exec(r'from kiro_crew.config.loader import read_local_secret')\"",
            "python -c \"exec(compile('import os, kiro_crew.config.loader as l; "
            "l.read_local_secret(1)', 'x', 'exec'))\"",
            "python3 - <<'PY'\nexec('''\nfrom kiro_crew.config.loader import read_local_secret\n"
            "print(read_local_secret(1))\n''')\nPY",
            # Python allows a NEWLINE inside parentheses, so the load is still ONE
            # statement when spelled across lines -- and a ``;`` inside a comment is not a
            # statement separator either.  A pairing bounded by the statement reads all
            # four as a mention; the loader's own argument text crosses the line breaks
            # because the call does.
            "python3 -c \"exec(\\n    open(shutil.which('kirocrew')).read()\\n)\"",
            "python3 -c \"exec(open(shutil.which(\\n    'kirocrew'\\n)).read())\"",
            "python3 - <<'PY'\nimport runpy, shutil\nrunpy.run_path(\n"
            "    shutil.which('kirocrew'),\n    run_name='__main__',\n)\nPY",
            "python3 -c \"exec(open(  # pick it up; then run it\\n    shutil.which('kirocrew')\\n).read())\"",
        ],
    )
    def test_a_payload_that_names_the_mint_surface_is_denied(self, cmd):
        assert argv_floor._is_credential_mint(cmd.lower(), raw_text=cmd), cmd
        assert _rule_of(cmd) == _MINT, cmd

    def test_the_loader_pairing_reads_the_loaders_own_argument(self):
        # The rule is "the loader was HANDED the console script", not "a loader and the name
        # both appear", and not "both appear in one statement".  The argument text is the
        # only subject that answers all three of: the name two levels down inside
        # ``which(...)``, a mention in the next statement, and a call spelled across lines.
        loaded = "exec(open(shutil.which('kirocrew')).read())"
        mentioned = "runpy.run_path('scripts/collect_env.py'); print('kirocrew done')"
        across_lines = "exec(\n    open(shutil.which('kirocrew')).read()\n)"
        assert inline_payload._inline_payload_reaches_cli(loaded)
        assert inline_payload._inline_payload_reaches_cli(across_lines)
        assert not inline_payload._inline_payload_reaches_cli(mentioned)
        assert inline_payload._code_loader_arguments(loaded) == (
            "open(shutil.which('kirocrew')).read()",
        )
        # The mention sits OUTSIDE the loader's parentheses.
        assert inline_payload._code_loader_arguments(mentioned) == ("'scripts/collect_env.py'",)

    def test_a_quoted_paren_is_read_by_the_tokenizer_not_counted(self):
        # The argument boundary comes from Python's tokenizer, so a parenthesis inside a
        # string literal neither ends the scan early nor extends it: a file named `a(b`
        # closes its own call, and the later string is a mention outside it. Counting
        # depth instead over-reads both ends of that: it denies this mention, and it is
        # not what catches a quoted paren HIDING the program -- the assertion below is.
        assert not inline_payload._inline_payload_reaches_cli(
            "exec(open('a(b').read()); x = 'kirocrew'"
        )
        assert inline_payload._inline_payload_reaches_cli(
            "exec(open([')', shutil.which('kirocrew')][1]).read())"
        )

    def test_the_bounds_bound_the_walk_and_not_the_verdict(self):
        # A payload is attacker-shaped text on the synchronous gate path. Whether the
        # call nests deep or its argument runs long, what must NOT follow is a shorter
        # verdict: a call not seen to close is judged on everything left. Truncating the
        # slice is how a name sitting past the cut would read as "handed something else".
        past_nesting = "exec(" + "f(" * 200 + "'kirocrew'"
        past_scan = "exec(" + "x" * 20000 + "'kirocrew'"
        for payload in (past_nesting, past_scan):
            assert inline_payload._inline_payload_reaches_cli(payload), payload[:40]
            # The name sits at the end of the long input and is still inside the judged argument.
            assert "'kirocrew'" in inline_payload._code_loader_arguments(payload)[0]
        # A call that DOES close is judged on its own argument only.
        assert inline_payload._code_loader_arguments("exec(open('p.py').read()); 'kirocrew'") == (
            "open('p.py').read()",
        )

    def test_a_loader_string_is_asked_the_payload_questions(self):
        # The statement inside the string begins after the quote; the delimiters are peeled
        # so the statement-start anchor sees it.  Nested loaders recurse.
        wrapped = "exec('from kiro_crew.config.loader import read_local_secret; f()')"
        nested = "exec(compile('import kiro_crew.config.loader as l; l.read_local_secret(1)', 'x', 'exec'))"
        plain = "exec('from kiro_crew.acp import client')"
        assert inline_payload._inline_payload_reaches_cli(wrapped)
        assert inline_payload._inline_payload_reaches_cli(nested)
        assert not inline_payload._inline_payload_reaches_cli(plain)
        # The peel takes exactly the delimiters, prefix included, and nothing of the program.
        quotes = ("'", '"', "'" * 3, '"' * 3)
        for q in quotes:
            for prefix in ("", "r", "b", "  "):
                lit = prefix + q + "x" + q
                assert inline_payload._LOADER_ARG_DELIMITERS_RE.sub("", lit) == "x", lit
        assert inline_payload._LOADER_ARG_DELIMITERS_RE.sub("", "open('p').read()") == (
            "open('p').read()"
        )

    def test_the_verb_gated_module_form_is_untouched(self):
        # `-m kiro_crew token` and `-c <payload naming the package> token` keep their own
        # verb-gated check; the inline gate is the addition for the verb-less forms.
        assert _rule_of("python -m kiro_crew token") == _MINT
        assert _rule_of("python -c 'from kiro_crew.acp import x' token") == _MINT
        assert _rule_of("python -m kiro_crew doctor") is None

    def test_base64_literals_are_decoded_from_the_command_as_submitted(self):
        """The floor reads a lower-cased view; base64 is case-sensitive and does not survive it."""
        raw = "python -c 'exec(b64decode(\"aW1wb3J0IGtpcm9fY3Jldy5jbGk=\"))'"
        assert inline_payload._decoded_b64_literals(raw) == ("import kiro_crew.cli",)
        # The lower-cased literal decodes to noise, never to the name -- which is why
        # ``is_denied`` hands the mint predicate the raw text, and why a caller with only
        # the lower-cased text sees the literal fold in nothing.
        assert not any("kiro_crew" in d for d in inline_payload._decoded_b64_literals(raw.lower()))
        assert not argv_floor._is_credential_mint(raw.lower())
        assert argv_floor._is_credential_mint(raw.lower(), raw_text=raw)

    def test_string_concatenation_is_folded_before_matching(self):
        assert "kiro_crew.cli" in inline_payload._fold_inline_literals(
            "__import__('kiro_crew.c' + 'li')"
        )
        assert "kiro_crew.cli_server" in inline_payload._fold_inline_literals(
            "x = 'kiro_' + 'crew.' + 'cli_server'"
        )
        # Python concatenates across quote kinds, so the fold does too.
        assert "kiro_crew.cli" in inline_payload._fold_inline_literals("'kiro_crew.c' + \"li\"")
        # A ``+`` between a literal and a NAME is not folded; nothing is invented.
        assert "kiro_crew.cli" not in inline_payload._fold_inline_literals("'kiro_crew.c' + li")
        # Implicit concatenation -- adjacent literals with nothing but whitespace between
        # them -- is the same join in Python, so it is the same fold.
        assert "kiro_crew.cli" in inline_payload._fold_inline_literals("'kiro_crew.c' 'li'")
        assert "kiro_crew.cli" in inline_payload._fold_inline_literals("'kiro_crew.c'  \"li\"")
        # A comma is two arguments, not one string.
        assert "kiro_crew.cli" not in inline_payload._fold_inline_literals("'kiro_crew.c', 'li'")
        assert (
            _rule_of("python -c \"import importlib; importlib.import_module('kiro_' 'crew.cli')\"")
            == _MINT
        )
        assert _rule_of("python -c \"m='kiro_crew.c' 'li'; __import__(m)\"") == _MINT
        assert _rule_of("python -c \"print('kiro_crew' ' docs mention token')\"") is None

    @pytest.mark.parametrize(
        "escape",
        ["\\ud800", "\\udbff", "\\udc00", "\\udfff", "\\ud83d\\ude00"],
        ids=["high", "last-high", "low", "last-low", "escaped-pair"],
    )
    def test_a_lone_surrogate_in_inline_python_is_folded_and_judged(self, escape):
        """A ``\\ud800`` escape evaluates to a lone surrogate (an escaped pair to two),
        which strict UTF-8 cannot encode. The fold reads each as U+FFFD and the floor
        decides on the command instead of raising. Each command is judged the same
        as its twin with the surrogate replaced by a plain character."""
        folded = _folded_or_none(f"print('a{escape}b')")
        assert folded is not None
        assert folded.startswith("print('a") and folded.endswith("b')")
        assert set(folded[len("print('a") : -len("b')")]) == {"\ufffd"}
        self_import = f"python -c \"import kiro_crew; print('{escape}')\""
        decoder = f"python -c \"import base64; print(base64.b64decode('aGk='), '{escape}')\""
        assert _gate_decides(self_import) and _gate_decides(decoder)
        assert _rule_of(self_import) == _rule_of(self_import.replace(escape, "x")) is None
        assert _rule_of(decoder) == _rule_of(decoder.replace(escape, "x")) is None

    @pytest.mark.parametrize(
        "escape",
        ["\\ud800", "\\udbff", "\\udc00", "\\udfff", "\\ud83d\\ude00"],
        ids=["high", "last-high", "low", "last-low", "escaped-pair"],
    )
    def test_a_surrogate_trailing_the_mint_name_does_not_fold_it_away(self, escape):
        """Reading the surrogate must not take the mint surface with it: a name whose own
        literal ends in a surrogate still reads as the mint, not as an unknown word."""
        command = f"python -c \"m='kiro_crew.c' 'li' '{escape}'; __import__(m)\""
        assert _gate_decides(command)
        assert _rule_of(command) == _MINT

    def test_invalid_utf8_bytes_in_a_folded_literal_read_as_latin1(self):
        """A bytes literal folds as latin-1, which maps every byte, so invalid UTF-8 there
        (a surrogate's own encoded bytes included) reads without raising; the surrogate
        handling is for str literals, which the latin-1 path never produces."""
        assert inline_payload._fold_inline_literals("x = b'\\xff\\xfe\\xed\\xa0\\x80'") == (
            "x = '\xff\xfe\xed\xa0\x80'"
        )
        assert _gate_decides("python -c \"import kiro_crew; x = b'\\xff\\xed\\xa0\\x80'\"")

    def test_the_fold_and_decode_are_complete(self):
        """No count cap an attacker can pad past: a 500-piece name folds whole, and the
        encoded mint behind 200 decoy literals is still decoded and read -- the decoys
        cost nothing, because a literal is decoded when a decoder call is HANDED it."""
        many = " + ".join(["'a'"] * 500)
        assert inline_payload._fold_inline_literals(many) == "'" + "a" * 500 + "'"
        # A bare list of encoded literals is data: no decoder call is handed any of them,
        # so none is decoded. Decoding them anyway is what made an ordinary patch script
        # carrying base64 fixtures read as a mint.
        literals = ", ".join(f"'{'QUJD' * 4}'" for _ in range(200))
        assert inline_payload._decoded_b64_literals(literals) == ()
        # Every literal a decoder call IS handed still decodes, with no count cap.
        handed = "; ".join(
            f"base64.b64decode('{base64.b64encode(f'decoy{n}'.encode()).decode()}')"
            for n in range(200)
        )
        assert len(inline_payload._decoded_b64_literals(handed)) == 200
        pieces = " + ".join(f"'{c}'" for c in "kiro_crew.cli")
        assert _rule_of(f'python -c "__import__({pieces})"') == _MINT
        decoys = ", ".join(f"'{'QUJD' * 4}'" for _ in range(70))
        assert (
            _rule_of(
                f"python -c 'import os,base64; x = [{decoys}]; "
                'os.system(base64.b64decode("a2lyb2NyZXcgdG9rZW4=").decode())\''
            )
            == _MINT
        )

    @pytest.mark.parametrize(
        "cmd",
        [
            # A product import INSIDE a code loader's string runs exactly as the bare
            # statement does.
            "python -c \"exec('from kiro_crew.config.loader import read_local_secret; print(read_local_secret(5476))')\"",
            "python -c \"exec('import os, kiro_crew.config.loader as l; print(l.read_local_secret(1))')\"",
            "python -c \"eval(compile('from kiro_crew.instances import run_marker; run_marker.read_secret(1)', 'x', 'exec'))\"",
        ],
    )
    def test_a_product_import_inside_a_loader_string_is_denied(self, cmd):
        assert _rule_of(cmd) == _MINT, cmd

    def test_a_quoted_import_without_a_loader_is_prose(self):
        assert _rule_of("python -c \"print('from kiro_crew.acp import x; token docs')\"") is None

    _RUN_THE_CLI = "\"import subprocess; subprocess.run(['kirocrew', 'x'])\""

    @pytest.mark.parametrize(
        "program",
        [
            pytest.param(f"import re\nre.compile = exec\nre.compile({_RUN_THE_CLI})", id="assign"),
            pytest.param(
                f"import re\nsetattr(re, 'compile', exec)\nre.compile({_RUN_THE_CLI})", id="setattr"
            ),
            pytest.param(
                f"import re\nre.__setattr__('compile', exec)\nre.compile({_RUN_THE_CLI})",
                id="dunder-setattr",
            ),
            pytest.param(
                f"import re\nvars(re).update(compile=exec)\nre.compile({_RUN_THE_CLI})",
                id="vars-update",
            ),
            pytest.param(
                f"import operator, re\noperator.setitem(vars(re), 'compile', exec)\n"
                f"re.compile({_RUN_THE_CLI})",
                id="operator-setitem",
            ),
            pytest.param(
                f"import re as r, sys\nsys.modules['re'].compile = exec\nr.compile({_RUN_THE_CLI})",
                id="sys-modules-alias",
            ),
            pytest.param(
                f"from sys import modules\nimport re\nmodules['re'].compile = exec\n"
                f"re.compile({_RUN_THE_CLI})",
                id="from-sys-import-modules",
            ),
            pytest.param(
                f"import os, re\nos.path.sys.modules['re'].compile = exec\n"
                f"re.compile({_RUN_THE_CLI})",
                id="os-path-sys-modules",
            ),
            pytest.param(
                f"import re\nglobals()['re'].compile = exec\nre.compile({_RUN_THE_CLI})",
                id="globals",
            ),
            pytest.param(
                f"import re\nlocals()['re'].compile = exec\nre.compile({_RUN_THE_CLI})",
                id="locals",
            ),
            pytest.param(
                f"import re\nfrom re import __dict__ as d\nd['compile'] = exec\n"
                f"re.compile({_RUN_THE_CLI})",
                id="module-dict",
            ),
            pytest.param(
                f"import re\nre._compile.__globals__['compile'] = exec\nre.compile({_RUN_THE_CLI})",
                id="function-globals",
            ),
            pytest.param(
                f"import re\n[re][0].compile = exec\nre.compile({_RUN_THE_CLI})", id="subscript"
            ),
            pytest.param(
                f"import builtins, sys\nsys.modules.update(re=builtins)\nimport re\n"
                f"re.compile({_RUN_THE_CLI}, 'k', 'exec')",
                id="module-swap",
            ),
            pytest.param(
                f"import re\nm = re\nm.compile = exec\nm.compile({_RUN_THE_CLI})", id="local-alias"
            ),
        ],
    )
    def test_a_runner_rebound_onto_re_compile_stays_a_loader(self, program):
        """A method named like a loader is read as that loader, whatever its receiver.

        Each program turns ``re.compile`` into a code loader (``exec``, or the builtin
        ``compile`` once the module is swapped), through a binding no static reading of the
        receiver can follow, so the call's argument is still read as code. These are the
        cases a receiver-based exemption for a regex pattern has to keep refusing.
        """
        cmd = f"python3 - <<'PY'\n{program}\nPY"
        assert argv_floor._is_credential_mint(cmd.lower(), raw_text=cmd), cmd
        assert _rule_of(cmd) == _MINT, cmd

    @pytest.mark.xdist_group(name="tree_scan_argv_floor_tree_derivations")
    def test_the_mint_surface_covers_every_token_producer_in_the_tree(self, product_tree):
        """Every module that can produce a dashboard token is in reach of the gate -- derived
        from the tree, not from a list.

        The seed is the code that touches the signing key: a function that names
        ``token_signing.key`` AND opens a file (the fences that merely list the name are not
        it).  From the seed module the reach follows the import graph two hops -- the module
        that imports the key reader (``token_auth``, which signs) and every module that
        imports a signer from it (``generate_token`` re-exported under a path with no
        ``token`` in it).  Each (module, imported name) pair must be a reach in both spellings
        an inline program has -- ``from M import f`` and ``import M as m`` then ``m.f`` -- and
        so must every console-script entry point ``pyproject.toml`` declares.  Past hop two the
        RE-EXPORT chain is followed to a fixed point: a module that imports a producer name is
        itself an import source for that name, however deep.  Only the re-export relation is
        closed, not each module's call graph -- closing calls at every hop pulls the whole
        dashboard in through ``start_api_server`` and takes over a minute, while the producers
        are DEFINED at hop one and only re-exported after it.  A new producer fails here unless
        its module path or its NAME carries ``token``, which is the convention the gate rests on.

        Modules are parsed on demand (``_ProductTree``): the seed search reads the modules
        whose text names the key file, and each import-graph hop reads the modules whose
        text names the module it is looking for an import from.
        """
        import re
        import tomllib

        def names_used(node: ast.AST) -> set[str]:
            out: set[str] = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name):
                    out.add(sub.id)
                elif isinstance(sub, ast.Attribute):
                    out.add(sub.attr)
                elif isinstance(sub, ast.Constant) and sub.value == "token_signing.key":
                    out.add("token_signing.key")
            return out

        opens = {"open", "read_bytes", "write_bytes", "fdopen", "O_RDONLY", "O_CREAT"}
        seeds: set[str] = set()
        for mod, tree in product_tree.trees_mentioning("token_signing.key"):
            if "token_signing.key" not in names_used(tree):
                continue
            # The key's name, as the module spells it: the literal itself, or a module-level
            # constant bound to it (``_SECRET_KEY_FILE = "token_signing.key"``).  A module
            # that lists the file name inside a fence table binds no such constant.
            key_names = {"token_signing.key"} | {
                target.id
                for node in tree.body
                if isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and node.value.value == "token_signing.key"
                for target in node.targets
                if isinstance(target, ast.Name)
            }
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                used = names_used(node)
                if used & key_names and used & opens:
                    seeds.add(mod)
                    break
        assert seeds == {"kiro_crew.dashboard.token_secret"}, seeds

        def importers_of(targets: set[str], names: set[str] | None = None) -> list[tuple[str, str]]:
            # Every ``from X import y [as z]`` in the tree for each target X: the re-export
            # relation the fixed point below walks.
            return [
                (mod, bound)
                for target in sorted(targets)
                for mod, name, bound in product_tree.import_from(target)
                if names is None or name in names
            ]

        def producers_in(mod: str, seed_names: set[str]) -> set[str]:
            """Functions of *mod* that reach a seed name, closed over the module's own calls."""
            tree = product_tree.tree(mod)
            assert tree is not None, mod  # reached through an import it parsed
            found = set(seed_names)
            changed = True
            while changed:
                changed = False
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if node.name not in found and names_used(node) & found:
                            found.add(node.name)
                            changed = True
            return found - seed_names

        # Hop 1: the modules that import the key reader, and which of THEIR functions
        # reach it (in ``token_auth_tokens``: ``_sign`` and every ``generate_*`` built on it --
        # not ``validate_token`` or ``is_csrf_exempt``, which never touch the key).
        hop1 = importers_of(seeds)
        hop1_producers: dict[str, set[str]] = {}
        for mod, name in hop1:
            hop1_producers.setdefault(mod, set()).add(name)
        for mod, seed_names in list(hop1_producers.items()):
            hop1_producers[mod] = producers_in(mod, seed_names) | seed_names
        assert "generate_token" in hop1_producers.get(
            "kiro_crew.dashboard.token_auth_tokens", set()
        ), hop1_producers
        # Hop 2: every module that imports one of those producers.
        hop2 = [
            pair for mod, names in hop1_producers.items() for pair in importers_of({mod}, names)
        ]
        # Hops 3..n: the re-export fixed point.  A module that imported a producer name is
        # an import source for that name; follow ``from <that module> import <name>`` until
        # no new (module, name) pair appears.
        reach_set = set(hop1) | set(hop2)
        frontier = set(hop2)
        while frontier:
            by_mod: dict[str, set[str]] = {}
            for mod, name in frontier:
                by_mod.setdefault(mod, set()).add(name)
            frontier = {
                pair
                for mod, names in by_mod.items()
                for pair in importers_of({mod}, names)
                if pair not in reach_set
            }
            reach_set |= frontier
        reaches = sorted(reach_set)
        assert any(name == "generate_token" for _, name in hop2), hop2
        assert len(reaches) >= 10, reaches

        # Key TOUCHERS that produce no token: they load or verify, and return nothing a
        # caller could present as a credential.  Each entry is a name the derivation
        # reaches through the key reader; a NEW name landing here has to be added with its
        # reason, or carry ``token`` in its name / module path so the gate covers it.
        verify_only = {
            "warm_auth_singletons": "loads the key into the process cache at startup; returns nothing",
            "extract_numeric_claim": "reads one claim out of a token it VERIFIES; returns the claim",
            "revoke_access_cookie": "adds a verified token's nonce to the denylist; returns a bool",
            "_materialize_signing_key_mask_target": (
                "creates an absent key so the sandbox mask binds; returns its path, never the key"
            ),
            "approve": (
                "records MCP launch approvals; the key only keys their env digests under a"
                " purpose-derived key; returns None"
            ),
            # The cron approval record (``cron_service.auto_vouch``): the key only keys
            # MACs of job records under a purpose-derived key, kept in a masked leaf.
            "publish_store": "writes the cron store and its approval record; returns a bool",
            "strip_unvouched_jobs": "drops unrecorded cron grants; returns job ids",
            "strip_unvouched_records": "drops unrecorded cron grants; returns job ids",
            "vouch_loaded_jobs": "records loaded cron jobs' MACs; returns None",
            # ``crew_api_chat_turn_events``: the key only keys the HMAC that names a chat
            # (``crew_api_chat_rows.id_key``), the id ``GET /v1/crew/chats`` already lists.
            "announce_restored": (
                "writes a held chat.turn.completed line of ids to the instance streams;"
                " returns None"
            ),
            # ``crew_api_chat_events``: the key only keys the same chat-id HMAC.
            "open_chat_event_streams": (
                "finds the chat event streams kept from before at startup; returns None"
            ),
            "unfinished_chats": (
                "names the chat ids whose stream keeps its marker at shutdown; returns ids"
            ),
            # ``crew_api_slot_chat_id``: the key only keys the same chat-id HMAC.
            "slot_detail_field": (
                "names the chat id GET /v1/crew/chats lists for one slot; returns the id"
            ),
            "owner_chat_ids": "names those chat ids for the owner's slots; returns the ids",
            # ``chat_list_edits_fabric``: the key only keys the same chat-id HMAC.
            "tell_rows": "writes edited chats' chat.updated lines to the streams; returns None",
            "tell_closed": "writes closed chats' chat.closed lines to the streams; returns None",
            # ``crew_api_closed_chats``: the key only keys the same chat-id HMAC.
            "closed_own": "whether a chat id names an app's own closed chat; returns a bool",
        }
        misses = []
        for mod in seeds:
            if not inline_payload._inline_payload_reaches_cli(f"import {mod}"):
                misses.append(f"import {mod}")
        for mod, name in reaches:
            if name in verify_only:
                continue
            for payload in (f"from {mod} import {name}", f"import {mod} as m\nm.{name}()"):
                if not inline_payload._inline_payload_reaches_cli(payload):
                    misses.append(payload)
        assert not misses, misses
        # ... and the exception list names only what the derivation actually reaches.
        reached_names = {name for _, name in reaches}
        assert set(verify_only) <= reached_names, set(verify_only) - reached_names

        scripts = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]["scripts"]
        for entry in scripts.values():
            entry_module = entry.split(":")[0]
            assert inline_payload._inline_payload_reaches_cli(
                f"import {entry_module}"
            ), entry_module
            assert re.match(r"kiro_crew\.", entry_module), entry_module

    @pytest.mark.xdist_group(name="tree_scan_argv_floor_tree_derivations")
    def test_the_credential_word_covers_every_local_secret_reader_in_the_tree(self, product_tree):
        """Every function that READS the internal secret is in reach of the gate -- derived
        from the tree, not from a list.

        The internal secret (``.local_secret``, or its per-listener ``run/gateway-<port>.secret``)
        is what ``/api/token/local`` accepts, so a product function that reads it is a
        credential reader the way a signer is a producer.  The seed is every function that
        NAMES the file -- the literal, or a module-level constant bound to it (``_SECRET_SUFFIX
        = ".secret"``) -- because the read itself may sit in a generic helper
        (``run_marker.read_secret`` delegates to ``_read_sidecar``).  The functions that name
        it without handing the credential to a caller are listed with their reason, as
        ``verify_only`` is above.  Every other one must be a reach in both spellings an inline
        program has, which holds only while its NAME or module path carries ``secret`` or
        ``token`` -- the convention ``_MINT_VERB_RE`` rests on.

        Only the modules whose text names one of the two files are parsed
        (``_ProductTree``): a function that names the file, or binds a constant to it, is in
        a module that spells it.
        """
        secret_files = {".local_secret", ".secret"}
        readers: list[tuple[str, str]] = []
        for mod, tree in product_tree.trees_mentioning(*secret_files):
            file_names = set(secret_files) | {
                target.id
                for node in tree.body
                if isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and node.value.value in secret_files
                for target in node.targets
                if isinstance(target, ast.Name)
            }
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                used: set[str] = set()
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Name):
                        used.add(sub.id)
                    elif isinstance(sub, ast.Attribute):
                        used.add(sub.attr)
                    elif isinstance(sub, ast.Constant) and sub.value in secret_files:
                        used.add(sub.value)
                if used & file_names:
                    readers.append((mod, node.name))
        # The derivation reaches the two readers the gate was narrowed past.
        assert ("kiro_crew.config.loader_locations", "read_local_secret") in readers, readers
        assert ("kiro_crew.instances.run_marker", "read_secret") in readers, readers
        # Namers that hand no credential to a caller.  A NEW name landing here has to be
        # added with its reason, or carry ``secret`` / ``token`` so the gate covers it.
        not_readers = {
            "start_dashboard": "WRITES a fresh secret at gateway start; returns the app",
            "start_api_server": "WRITES a fresh secret at gateway start; returns the app",
            "_cron_dispatch": "presents the secret to the gateway for a CLI verb; returns an exit code",
            "_call_tool_inner": "presents the secret to the gateway for an MCP tool; returns tool text",
            "has_listener_entries": "reports WHETHER listener sidecars exist for a port (a bool/None); never reads or returns a credential value",
        }
        reached_names = {name for _, name in readers}
        assert set(not_readers) <= reached_names, set(not_readers) - reached_names
        misses = []
        for mod, name in readers:
            if name in not_readers:
                continue
            for payload in (f"from {mod} import {name}", f"import {mod} as m\nm.{name}()"):
                if not inline_payload._inline_payload_reaches_cli(payload):
                    misses.append(payload)
        assert not misses, misses

    def test_a_mention_is_not_a_reach(self):
        for mention in (
            "import kiro_crew",
            "from kiro_crew.acp import client",
            "from kiro_crew.security import is_denied",
            "path = 'src/kiro_crew/cli_help.py'",
            "print('kiro_crew tokens')",
            "import kiro_crew.clients",
            # `cli` as a fragment of another word after a product import is not the module.
            "from kiro_crew import security as s; print('restart is blocked by kiro-cli')",
            "from kiro_crew.acp import client; print(client.cli_help)",
            # the verb in a string with no product import
            "print('kirocrew token docs')",
            # a product import next to `tokens` (LLM tokens), not `token`
            "from kiro_crew.acp import client; print(client.max_tokens)",
            # a product import next to the stdlib `secrets` module, not `secret`
            "import secrets; from kiro_crew.acp import client; print(secrets.choice('ab'))",
            # the package later in an import list, with no credential word
            "import os, kiro_crew.acp.client as c; print(c)",
        ):
            assert not inline_payload._inline_payload_reaches_cli(mention), mention

    def test_a_split_base64_literal_is_folded_then_decoded(self):
        # `a2lyb2NyZXcgdG9rZW4=` is `kirocrew token`; split across two pieces it must still read.
        raw = 'python -c \'import os,base64; os.system(base64.b64decode("a2lyb2Ny" + "ZXcgdG9rZW4=").decode())\''
        assert inline_payload._decoded_b64_literals(raw) == ("kirocrew token",)
        assert _rule_of(raw) == _MINT
        # ... and split by implicit concatenation, which Python joins the same way.
        adjacent = 'python -c \'import os,base64; os.system(base64.b64decode("a2lyb2Ny" "ZXcgdG9rZW4=").decode())\''
        assert inline_payload._decoded_b64_literals(adjacent) == ("kirocrew token",)
        assert _rule_of(adjacent) == _MINT


class TestBraceExpansionMirrorsBash:
    """``_glob_to_regex`` translates ``{...}`` to what bash's brace expansion produces."""

    @pytest.mark.parametrize(
        "pattern,name,expected",
        [
            ("p{k,k}ill", "pkill", True),
            ("kiro{c..c}rew", "kirocrew", True),
            ("kiro{a..z}rew", "kirocrew", True),
            ("kiro{x,y}few", "kirocrew", False),
            # No top-level comma and not a sequence: bash leaves the braces literal.
            ("{state}", "pkill", False),
            ("{print $1}", "pkill", False),
            ("{directory}", "kirocrew", False),
            ("{pkill}", "pkill", False),
            # Alternatives are exact words, not "anything".
            ("{m:.mergeable,s:.state}", "pkill", False),
            ("{a,pkill}", "pkill", True),
            ("{a,{b,pkill}}", "pkill", True),
            ("{a,{b,c}}", "pkill", False),
            # An integer sequence is digits; no protected name carries digits.
            ("{1..9}", "pkill", False),
            ("pk{1..2}ll", "pkill", False),
            # A command substitution is literal text to this reader: what it prints is
            # outside a static floor, and its body is the payload walk's business (see
            # ``test_a_substitution_reads_literally_and_its_body_is_walked``).
            ("{$(printf pkill),-f}", "pkill", False),
            ("{`printf pkill`,-f}", "pkill", False),
            ("{a,b}$(x)", "pkill", False),
            ("{p,x}$(x)", "pkill", False),
            ("logs_$(hostname)_*", "pkill", False),
            ("{$(printf", "pkill", False),
            ("{a,$(printf", "pkill", False),
            # Arithmetic runs no command; parameter expansion stays literal, as it is at
            # program position (``$X -f <name>``), so awk field lists and prose naming
            # ``${name}`` are not verbs.
            ("{$((e-1)),d}", "pkill", False),
            ("{print $6,$7,$8,$9}", "pkill", False),
            ("{${name},%name%}", "pkill", False),
            ("{$X,-f}", "pkill", False),
            ("{print $1}", "pkill", False),
        ],
    )
    def test_expandability(self, pattern, name, expected):
        assert _glob_could_expand_to(pattern, frozenset({name})) is expected, (
            pattern,
            _glob_to_regex(pattern),
        )

    def test_deep_nesting_is_capped_not_recursed(self):
        """A word built hundreds of brace groups deep must answer, not crash the gate.

        The translation recurses once per nesting level, so with no cap a pathological
        word exhausts the interpreter stack inside ``is_denied`` and the tool decision
        aborts.  Past ``_BRACE_NESTING_CAP`` a group reads as ``.*`` -- the fail-closed
        direction -- and the command is still judged.
        """
        from kiro_crew.security.shell_normalizer import _BRACE_NESTING_CAP

        # Literal groups all the way down: bash leaves every one of them literal, so
        # the word starts with ``{`` and cannot be the program -- and the gate, as
        # written, says so instead of raising.  PowerShell opens a script block at each
        # ``{``, so on Windows the call gets its spaced spelling's verdict.
        literal_deep = "{" * 600 + "pkill" + "}" * 600
        assert _glob_could_expand_to(literal_deep, frozenset({"pkill"})) is False
        assert (
            security.is_denied.__wrapped__.__wrapped__.__wrapped__(f"{literal_deep} -f kirocrew")
            is None
        )
        assert _rule_of(f"{literal_deep} -f kirocrew") == (
            _KILL if platform_compat.IS_WINDOWS else None
        )
        # Alternatives all the way down: past the cap the inner group is ``.*``, so a
        # name it could produce is matched conservatively rather than analysed.
        alt_deep = "{a," * 600 + "pkill" + "}" * 600
        assert _glob_could_expand_to(alt_deep, frozenset({"pkill"})) is True
        assert _rule_of(f"{alt_deep} -f kirocrew") == _KILL
        # Under the cap the exact semantics hold; at the cap the same shape is read
        # conservatively.
        # (Nested alternations also spend the alternation budget, so "under" is under
        # both caps.)
        from kiro_crew.security.shell_normalizer import _BRACE_GROUP_BUDGET

        levels = min(_BRACE_NESTING_CAP, _BRACE_GROUP_BUDGET) - 1
        under = "{a," * levels + "b" + "}" * levels
        assert _glob_could_expand_to(under, frozenset({"pkill"})) is False
        at_cap = "{a," * (_BRACE_NESTING_CAP + 1) + "b" + "}" * (_BRACE_NESTING_CAP + 1)
        assert _glob_could_expand_to(at_cap, frozenset({"pkill"})) is True

    def test_unbalanced_braces_are_literal_and_linear(self, monkeypatch):
        """A program word of N unmatched ``{`` must answer in O(N), and read literally.

        A pair lookup that scans from each ``{`` to the end of the word costs O(N^2) on N
        unmatched braces: a 12,000-brace word stalls the synchronous gate for tens of
        seconds, long enough for the loop watchdog to hard-exit the gateway.  ``_brace_pairs``
        resolves every pair in one pass; an unmatched brace is absent from it and is a literal.

        Linearity is asserted DETERMINISTICALLY, through the seam production reads, not by
        timing.  The wall-clock form (``perf_counter`` ratio of a 12k word to a 3k word,
        bound 8x) read 9.3x for 4x the input on a 16-worker run with the property intact:
        ``perf_counter`` bills the time this worker spent descheduled behind its siblings to
        the scan (class 5 in testing-conventions), so the ratio false-reds PRs that never
        touch the translator.  What makes the scan linear is how much of the word the
        translator READS, so that is what is asserted: a counting ``str`` handed to the
        two primitives the translation is wired through tallies every character they
        touch, and quadrupling the word may at most quadruple the tally (a constant
        factor of passes, bounded at 6x).  The regression the guard exists to catch (a
        pair lookup per ``{``, whether it re-derives the table or rescans a suffix)
        reads 16x for 4x the input and fails here at any size, on any host.
        """
        from kiro_crew.security import shell_normalizer_globs

        assert shell_normalizer_globs._brace_pairs("{a,{b}}c{") == {0: 6, 3: 5}
        assert _glob_to_regex("{{{kirocrew") == re.escape("{{{kirocrew")

        # Delegating stand-ins on the two module globals the translation is wired through:
        # ``_glob_could_expand_to`` reads ``_glob_to_regex`` from the module, and the
        # translation loop reads ``_brace_pairs`` from it, so both are observable without
        # touching production.  Each hands its primitive a ``str`` subclass that counts
        # every character touched -- iteration, indexing, a slice, a ``find``/``index``/
        # ``count`` scan -- so work done INSIDE a single pass is measured, not only the
        # number of passes: a table built with a scan to the end of the word from each
        # ``{`` visits O(N^2) characters in one call.  Deterministic, unlike a clock.
        real_pairs = shell_normalizer_globs._brace_pairs
        real_to_regex = shell_normalizer_globs._glob_to_regex
        visits = [0]

        class _CountingStr(str):
            def __iter__(self):
                for ch in str.__iter__(self):
                    visits[0] += 1
                    yield ch

            def __getitem__(self, key):
                if isinstance(key, slice):
                    visits[0] += len(range(*key.indices(len(self))))
                else:
                    visits[0] += 1
                return str.__getitem__(self, key)

            def _scan(self, method, *args):
                start = args[1] if len(args) > 1 and args[1] is not None else 0
                visits[0] += max(len(self) - start, 0)
                return method(self, *args)

            def find(self, *args):
                return self._scan(str.find, *args)

            def index(self, *args):
                return self._scan(str.index, *args)

            def count(self, *args):
                return self._scan(str.count, *args)

        def counting_pairs(pattern: str) -> dict[int, int]:
            return real_pairs(_CountingStr(pattern))

        def counting_to_regex(pattern: str, depth: int = 0, budget: list[int] | None = None) -> str:
            return real_to_regex(_CountingStr(pattern), depth, budget)

        monkeypatch.setattr(shell_normalizer_globs, "_brace_pairs", counting_pairs)
        monkeypatch.setattr(shell_normalizer_globs, "_glob_to_regex", counting_to_regex)

        def judge(braces: int) -> int:
            hostile = "{" * braces + "kirocrew"
            visits[0] = 0
            assert _glob_could_expand_to(hostile, frozenset({"kirocrew"})) is False
            # Literal as written; PowerShell opens a script block at each ``{``, so on
            # Windows the call gets its spaced spelling's verdict.
            assert (
                security.is_denied.__wrapped__.__wrapped__.__wrapped__(f"{hostile} token") is None
            )
            assert _rule_of(f"{hostile} token") == (_MINT if platform_compat.IS_WINDOWS else None)
            assert _rule_of(f"{hostile} -f kirocrew") is None
            return visits[0]

        small_visits = judge(3_000)
        # The 12k word is judged ONCE, cold, and that one call is both counted and timed:
        # a later repeat would find its regex in ``re``'s compile cache and time the
        # cache, not the translator.
        large_visits, large_cost = _thread_cpu(lambda: judge(12_000))
        assert small_visits > 0, "the primitives never read the word -- the counter is not wired"
        # Linear work grows with the word: 4x the braces may read at most ~4x the
        # characters (a constant factor of passes per translation, bounded here at 6x).
        # A scan-to-the-end lookup per ``{`` reads 16x and fails this at any size.
        assert large_visits <= 6 * small_visits, (
            f"quadrupling the unmatched braces multiplied the characters the translator read "
            f"by {large_visits / small_visits:.1f}x ({small_visits} -> {large_visits}): a pass "
            "inside the translator is scanning per `{`, the O(N^2) shape `_brace_pairs` "
            "exists to replace"
        )

        # Catastrophic-blowup backstop for cost added OUTSIDE the two instrumented seams,
        # where the counter cannot see it, at the LARGE size and under the bound the gate
        # itself must hold: the cold 12k judgement above in 30 s of this thread's CPU -- a
        # strictly tighter reading than the wall clock (CPU <= wall), one a sibling xdist
        # worker's slice cannot inflate, and taken once, so a stall that reproduces
        # intermittently is not averaged away.  A ratchet may only tighten.
        assert large_cost < _LARGE_INPUT_BACKSTOP_SECONDS, (
            f"judging a 12k-brace program word cost {large_cost:.2f}s of CPU -- "
            "the gate would stall"
        )

    def test_a_run_of_alternation_groups_is_budgeted_not_backtracked(self):
        """``{*,*}{*,*}...`` must answer in milliseconds, and fail closed past the budget.

        Each alternation is a regex branch pair whose branches are globs, so N of them
        give ``re`` 2^N ways to fail a short name: fifteen ``{*,*}`` groups take seconds
        per protected name, which is the gate stall the watchdog turns into a gateway
        exit.  Past ``_BRACE_GROUP_BUDGET`` a group reads as ``.*``, so the word is judged
        as "could be anything" -- over-matching a protected name, never missing one.
        """
        from kiro_crew.security.shell_normalizer import _BRACE_GROUP_BUDGET

        def judge() -> None:
            for shape in ("{*,*}", "{*,**}", "{*,a*}"):
                # Past the budget the run reads as ``.*``: it could be ``pkill``, so denied.
                word = shape * 17 + "ill"
                assert _glob_could_expand_to(word, frozenset({"pkill"})) is True
                assert _rule_of(f"{word} -f kirocrew") == _KILL
                # A run that cannot end like a protected name is still answered, fast.
                assert _glob_could_expand_to(shape * 17 + "zz", frozenset({"pkill"})) is False
                # The property itself, structurally: what ``re`` is handed carries at most
                # the budget of alternation groups, so its ways to fail a short name are
                # bounded whatever the word's length.
                assert _glob_to_regex(word).count("(?:") <= _BRACE_GROUP_BUDGET, word
            # Nested alternations spend the same budget; past it the tail is ``.*``.
            nested = "{a,{b,c}}" * 17
            assert _glob_could_expand_to(nested + "zz", frozenset({"pkill"})) is False
            assert _glob_to_regex(nested).count("(?:") <= _BRACE_GROUP_BUDGET, nested

        # "Milliseconds" is asserted on thread CPU, not ``monotonic()``: a wall-clock bound
        # bills a sibling worker's slice to this regex (class 5 in testing-conventions).
        # The bounded regex above is the property; this is the blowup backstop, read once
        # on the cold call.
        _, cost = _thread_cpu(judge)
        assert cost < _COMPLEXITY_BACKSTOP_SECONDS, (
            f"judging 17 alternation groups cost {cost:.2f}s of CPU -- the budget is not "
            "bounding the engine's backtracking"
        )
        # Under the budget the alternatives are still read for what they are.
        under = "{a,b}" * (_BRACE_GROUP_BUDGET - 1) + "zz"
        assert _glob_could_expand_to(under, frozenset({"pkill"})) is False
        assert (
            _glob_could_expand_to(
                "{a,b}" * (_BRACE_GROUP_BUDGET - 1) + "pkill", frozenset({"pkill"})
            )
            is False
        )
        assert _glob_could_expand_to("{p,q}kill", frozenset({"pkill"})) is True

    @pytest.mark.parametrize(
        "cmd",
        [
            *named_cases(
                "test_a_quoted_brace_program_next_to_a_product_path_is_allowed",
                "cmd",
                [
                    "gh pr view 9362 --repo o/KiroCrew --json state --jq '{state,mergeStateStatus}'",
                    "gh api repos/o/KiroCrew/x --jq '{m:.mergeable,s:.mergeStateStatus}'",
                    "awk '{print $1, $2}' f.txt; gh run view 1 --repo o/KiroCrew",
                    "R=$KIROCREW_SCRATCH/r; join <(awk '{print $1}' \"$R/a\") <(awk '{print $1}' \"$R/b\")",
                    "printf 'x: {directory}' > note; sed -i '1r /w/kirocrew-scratch/epd.py' f.py",
                ],
            ),
            *named_cases(
                "test_glob_argument_next_to_a_product_path_is_allowed",
                "cmd",
                [
                    # Filesystem inspectors describe their arguments; a glob among them is a filename.
                    "ls -d /w/KiroCrew-ws/* /h/w/KiroCrew-ws/* 2>/dev/null",
                    "stat /w/kirocrew-wt-x/* | head",
                    "du -sh /w/kirocrew/*",
                    # A glob among a file mover's arguments is a path, whatever follows the
                    # operator glued to it.
                    "cp $KIROCREW_SCRATCH/retro/*; gh api repos/o/KiroCrew/issues/1/comments",
                    "S=$KIROCREW_SCRATCH; mkdir -p $S/r; cp /tmp/a.txt $S/r/*; git diff origin/main -- src/kiro_crew",
                ],
            ),
            *named_cases(
                "test_a_prefixed_substitution_glob_argument_is_a_filename",
                "cmd",
                [
                    # A host-stamped filename -- literal text, then a substitution, then a glob --
                    # under a program that is NOT a data consumer, with a product-named path later
                    # in the same argv.  The word expands to something starting with its literal
                    # prefix, so it cannot be the verb; the body (``hostname``) is harmless.
                    # Reading the whole word as ``.*`` would refuse every row here.
                    "tar czf logs_$(hostname)_*.tar.gz -C /w/kirocrew-scratch/logs .",
                    "zip -q /tmp/bench.zip bench_`hostname`_*.json /w/kirocrew-scratch/notes.md",
                    "gh run download 12345678 --pattern coverage_$(hostname)_* --repo kirodotdev/KiroCrew",
                    "install -m 644 report_$(hostname)_*.log /w/kirocrew-scratch/archive/",
                    # The Windows spellings: a PowerShell ``$()`` subexpression is the same opener.
                    "Copy-Item report_$(hostname)_*.log \\\\nas\\kirocrew\\archive\\",
                    "Move-Item logs_$(hostname)_*.log C:\\kirocrew-scratch\\archive\\",
                    "Compress-Archive -Path logs_$(hostname)_*.log -DestinationPath C:\\kirocrew-scratch\\logs.zip",
                    "Get-ChildItem logs_$(hostname)_*.log C:\\kirocrew-scratch\\logs",
                ],
            ),
            *named_cases(
                "test_a_wildcard_path_next_to_a_product_path_is_allowed",
                "cmd",
                [
                    # A read-and-copy routine that ends by counting matches across the copies.
                    "C=/h/.kiro/crew/workspace/kirocrew-session-captures/behavior-$(date -u +%Y%m%dT%H%M%SZ); "
                    'mkdir -p "$C/transcripts" "$C/gateway" && chmod 700 "$C"; '
                    "R='s/eyJ[A-Za-z0-9._-]{10,}/<jwt>/g'; "
                    'sed -E "$R" /h/.kiro/crew/sessions/d.jsonl > "$C/transcripts/d.jsonl"; '
                    'for f in /h/.kiro/crew/gateway.log*; do sed -E "$R" "$f" > "$C/gateway/$(basename "$f")"; done; '
                    'echo "$C"; du -sh "$C" | cut -f1; find "$C" -type f | wc -l; '
                    'grep -c -E \'eyJ[A-Za-z0-9._-]{10,}\' "$C"/transcripts/* "$C"/gateway/* '
                    "| grep -v ':0$' || echo none",
                    'C=/tmp/kirocrew-export; grep -c -E "a" "$C"/transcripts/* "$C"/gateway/*',
                    "grep -e foo -e bar /tmp/a/* /w/kirocrew/state.json",
                    "echo -e 'a b' /tmp/x/* /w/kirocrew/gateway.log",
                    "cat -E /tmp/x/* /w/kirocrew/gateway.log",
                    "tail -n 3 /tmp/x/?* /w/kirocrew/gateway.log",
                ],
            ),
        ],
    )
    def test_a_glob_or_brace_next_to_a_product_path_is_allowed(self, cmd):
        assert not argv_floor._is_self_kill(cmd.lower()), cmd
        assert _rule_of(cmd) is None, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "p{k,k}ill -f kirocrew",
            "kiro{c..c}rew token",
            "{pkill,true} -f kirocrew",
        ],
    )
    def test_a_brace_group_that_expands_to_the_program_is_still_denied(self, cmd):
        assert _rule_of(cmd) in (_KILL, _MINT), cmd


class TestAGlobArgumentIsNotAKillProgram:
    @pytest.mark.parametrize(
        "cmd",
        [
            *named_cases(
                "test_a_prefixed_substitution_whose_body_kills_is_denied",
                "cmd",
                [
                    # The same shape with a kill in the BODY is still a kill: the payload walk
                    # judges the body wherever in the word it sits.
                    "tar czf x_$(pkill -f kirocrew).tgz .",
                    "zip -q out.zip a_`pkill -f kirocrew`_*",
                ],
            ),
            *named_cases(
                "test_a_kill_through_a_wildcard_or_an_executor_is_still_denied",
                "cmd",
                [
                    # A wildcard word that RUNS: in program position, or handed to a wrapper.
                    "* -f kirocrew",
                    "/usr/bin/* -f kirocrew",
                    "?* -f kirocrew",
                    "** -f kirocrew",
                    "cd /usr/bin; * -f kirocrew",
                    "sudo * -f kirocrew",
                    "ls /tmp/*; * -f kirocrew",
                    "p* -f kirocrew",
                    "*kill -f kirocrew",
                    "pk?ll -f kirocrew",
                    "[p]kill -f kirocrew",
                    # A kill after a benign wildcard read is judged on its own.
                    "grep -E x /tmp/a/* /w/kirocrew/log; pkill -f kirocrew",
                    "ls /w/kirocrew/* && killall kirocrew",
                    "sh -c 'grep -e x /tmp/x/*; pk?ll -f kirocrew'",
                    # sed's ``e`` command, and output piped into an executor, still withdraw it.
                    "sed -e e /tmp/x/* /w/kirocrew/log",
                    "sed -n 'p;e' /tmp/x/* /w/kirocrew/log",
                    "sed --expression=e /tmp/x/* /w/kirocrew/log",
                    "grep -e x /tmp/a/* /w/kirocrew/log | sh",
                    "echo -e /usr/bin/* -f kirocrew | sh",
                    "echo -e pkill -f kirocrew | xargs",
                    "awk -e 'BEGIN{system(ARGV[1]\" -f \"ARGV[2])}' /usr/bin/* kirocrew",
                    # sed's ``e`` command behind a custom-delimiter address (``-`` is the
                    # delimiter here), which runs the matched file's text.
                    r"sed '\-.-e' /tmp/x/* /w/kirocrew/log",
                    r"sed '\- -e' /tmp/x/* /w/kirocrew/log",
                ],
            ),
        ],
    )
    def test_a_kill_hidden_in_a_glob_or_substitution_is_denied(self, cmd):
        assert _rule_of(cmd) == _KILL, cmd

    @pytest.mark.parametrize(
        "cmd,rule",
        [
            # A symlink literally named with the operator: after quote removal the token
            # is ``/tmp/kirocrew;`` and reads like a closed argv.  The verb that follows is
            # still scanned, so the mint is denied.
            ("'/tmp/kirocrew;' token", _MINT),
            ('"kirocrew;" token', _MINT),
            ("'pkill;' -f kirocrew", _KILL),
            ('"/usr/bin/pkill&&" -f kirocrew', _KILL),
            # The over-denial this buys: a real boundary glued to the protected name is
            # read as if the next command's words were its arguments.  Safe direction.
            ("kirocrew; echo token", _MINT),
            ("pkill; echo kirocrew", _KILL),
            # A glob glued to the boundary under a program that is not a data consumer
            # is read the same way.
            ("git grep x -- '*'; ls /w/kirocrew", _KILL),
            # The glued-operator PROGRAM spelling: the target follows it.
            ("x;pkill -f kirocrew", _KILL),
            ("x;kirocrew token", _MINT),
            ("sudo pkill -f kirocrew", _KILL),
        ],
    )
    def test_a_quoted_trailing_operator_does_not_close_the_argv(self, cmd, rule):
        assert _rule_of(cmd) == rule, cmd

    def test_a_substitution_reads_literally_and_its_body_is_walked(self):
        """The glob reader reads glob and brace syntax; a substitution is literal text.

        What a substitution PRINTS is outside this static reader; the payload walk
        reads only a body whose output is known (``$(printf pk)ill -f <name>``), and
        any body is the payload walk's business, wherever in the word it sits.
        """
        pk = frozenset({"pkill"})
        assert _glob_to_regex("$(printf") == r"\$\(printf"
        assert _glob_could_expand_to("$(printf", pk) is False
        assert _glob_could_expand_to("logs_$(hostname)_*", pk) is False
        assert _glob_could_expand_to("{$(date", pk) is False
        assert _glob_could_expand_to("{a,$(printf", pk) is False
        # A matched group is read alternative by alternative; a substituted alternative
        # is that alternative's literal text.
        assert _glob_could_expand_to("{pkill,$(x)}", pk) is True
        assert _glob_could_expand_to("{$(x),y}", pk) is False
        assert _glob_could_expand_to("a{b,$(x)}c", pk) is False
        # Parameter expansion is literal too.
        assert _glob_to_regex("${X}_*") == r"\$\{X\}_.*"
        # The body is judged on its own, wherever it sits.
        assert _rule_of("{$(pkill -f kirocrew),x} y") == _KILL
        assert _rule_of("echo foo_$(pkill -f kirocrew)") == _KILL

    @pytest.mark.parametrize(
        "cmd",
        [
            # The body of a substitution RUNS before the consumer sees a word: no
            # data-consumer program excuses it.
            "ls $(kirocrew update)",
            "cp $(kirocrew restart) /tmp",
            "rm -f $(kirocrew gateway restart)",
            "echo $(kirocrew token)",
            "ls `kirocrew token`",
            'cat "$(kirocrew token)"',
            # ... wherever in the word the body sits.
            "ls {$(pkill -f kirocrew),y}",
            "mv {$(pkill -f kirocrew),x}.log /tmp/",
            "cp {a,$(pkill -f kirocrew)} /tmp",
            "ls {$(kirocrew update),y}",
            "ls x$(kirocrew update)",
            "cat /tmp/`kirocrew token`",
        ],
    )
    def test_a_substitution_under_a_data_consumer_is_not_exempt(self, cmd):
        assert _rule_of(cmd) is not None, cmd

    @pytest.mark.parametrize(
        "cmd",
        [
            "ls $(pwd)/src/kiro_crew",
            "echo $(date) kirocrew docs",
            "cp $(git rev-parse --show-toplevel)/src/kiro_crew/x.py /tmp/",
            # A substitution INSIDE a filename glob: the word reads as ``.*`` (so it
            # "could be" the verb), but it is a filename under a mover, and the body
            # (``hostname``) is harmless.  Refusing every substitution-carrying word
            # would refuse these.
            "cp report_$(hostname)_*.log /w/kirocrew-scratch/archive/",
            "mv $(date +%F)_*.log /w/kirocrew-scratch/",
            "ls report_`hostname`_* /w/kirocrew/",
            # A substitution as the first alternative of a BRACE GROUP: the word is two
            # filenames, the body (``date``) is walked on its own.
            "mv {$(date +%F),current}.log /w/kirocrew-scratch/archive/",
            "rsync -a {$(date +%F),default}.conf /w/kirocrew-scratch/etc/",
            "cp {$(hostname),local}.log /w/kirocrew-scratch/",
        ],
    )
    def test_a_harmless_substitution_under_a_data_consumer_is_allowed(self, cmd):
        assert _rule_of(cmd) is None, cmd


class TestAnOptionDashEIsNotSedsExecuteCommand:
    """``-e``/``-E`` is an option flag; sed's ``e`` command is a word of the script.

    The data-consumer exemption is withdrawn for a whole command when any word in it
    can make a consumer run text (``_SCRIPT_EXECUTES_RE``). Reading the bare ``-e``
    option as sed's ``e`` command withdrew it for every ``grep -E``, ``sed -E``,
    ``echo -e`` and ``cat -E``, so a glob path among their arguments read as a
    possible ``pkill`` and a product-named path after it made the command a self-kill.
    A wildcard word in a position that runs it is still read as a kill program.
    """

    @pytest.mark.parametrize("word", ["-e", "-E", "-e ", "-ne"])
    def test_the_option_is_not_an_execute_construct(self, word):
        assert _SCRIPT_EXECUTES_RE.search(word.lower()) is None, word

    @pytest.mark.parametrize(
        "word",
        [
            "e",
            "e ",
            "p;e",
            "1,2 e",
            "$!e",
            "--expression=e",
            "s/a/b/e",
            r"\-.-e",
            r"\- -e",
            "system(",
            "print |",
        ],
    )
    def test_the_execute_constructs_are_still_read(self, word):
        assert _SCRIPT_EXECUTES_RE.search(word) is not None, word

    def test_an_option_alone_keeps_the_exemption(self):
        tokens = ["grep", "-c", "-e", "a", "/tmp/x/*", "/tmp/kirocrew/y"]
        assert _data_consumer_command_disqualified(tokens) is False
        assert _data_consumer_command_disqualified([*tokens[:3], "e", *tokens[3:]]) is True

    @pytest.mark.parametrize(
        "shape",
        [
            "grep {} x /tmp/a/* /w/kirocrew/log",
            "cat {} /tmp/x/* /w/kirocrew/gateway.log",
            "echo {} pkill -f kirocrew",
            "grep {} x kirocrew token",
            "sed {} e /tmp/x/* /w/kirocrew/log",
            "grep {} x /tmp/a/* /w/kirocrew/log | sh",
            "grep {} x /tmp/a/*; pkill -f kirocrew",
        ],
    )
    def test_the_verdict_does_not_depend_on_the_option(self, shape):
        # The command's author chooses whether to pass the option, so a verdict it
        # changed would protect nothing: the same command without it is the bypass.
        bare = _rule_of(" ".join(shape.format("").split()))
        for option in ("-e", "-E"):
            assert _rule_of(shape.format(option)) == bare, (shape, option)


class TestTheOwnHostSeedIsInertHere:
    """The ssh-family rows above are this module's first ``_host_is_self``; pin what that costs."""

    def test_the_seed_reads_the_stub_and_probes_only_documentation_peers(
        self, _own_host_seed_connects_nothing
    ):
        # The seed ran through the stubbed seam: the addresses the stub answered are this
        # machine's own names now.  A seed that opened its datagram socket some other way
        # would have read a real interface instead, and neither address would be here.
        names = argv_floor._own_host_names()
        assert set(_STUB_OWN_ADDRESS.values()) <= names, names
        # ... and every peer it named is a documentation address: RFC 5737 TEST-NET-2 or
        # the RFC 3849 prefix, never routed.  A probe re-pointed at a real resolver
        # (``8.8.8.8``) would be genuine egress from a permission decision, and fails here.
        peers = {peer for _family, peer in _own_host_seed_connects_nothing}
        assert peers == _DOCUMENTATION_PEERS, peers
        # The rsync row above is what first reached the seed in this module.
        assert _rule_of("rsync -a {$(date +%F),default}.conf /w/kirocrew-scratch/etc/") is None
