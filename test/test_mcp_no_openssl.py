"""The stdio MCP servers that never speak TLS run without OpenSSL (``kiro_crew.mcp_no_openssl``).

Each check starts the server's real command (``python -m kiro_crew <command>``) in a fresh
interpreter, has it list its tools (which, with no relay, imports its tool handlers first),
and reads at exit whether ``ssl``, ``_ssl`` or ``_hashlib`` was imported: each one maps
``libcrypto``, about 4.6 MB RSS a server.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_mcp_slim_entry import SRC, _child_env

from kiro_crew import mcp_entry, mcp_no_openssl
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.xdist_group(name="mcp_no_openssl")

_MARK = "OPENSSL-AT-EXIT "
#: Loaded before the package, so it sees the whole run; reports at exit.
_SITECUSTOMIZE = f"""
import atexit, json, sys

def _report():
    names = ("ssl", "_ssl", "_hashlib")
    loaded = [n for n in names if sys.modules.get(n) is not None]
    sys.stderr.write({_MARK!r} + json.dumps(loaded) + "\\n")

atexit.register(_report)
"""
_REQUESTS = "".join(
    json.dumps(frame) + "\n"
    for frame in (
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "no-openssl", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
)


def _run(
    command: str, tmp_path: Path, config: dict | None = None, model: bool = False
) -> tuple[list[dict], list[str]]:
    """The frames *command* answered, and which OpenSSL modules it had imported at exit.

    *config*, when given, is written as the data home's ``config.json``; *model* puts a
    (sparse) embedding model file in its models folder.
    """
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    (tmp_path / "home").mkdir()
    if config is not None:
        (tmp_path / "home" / "config.json").write_text(json.dumps(config), encoding="utf-8")
    if model:
        path = tmp_path.joinpath("home", *mcp_no_openssl.MODEL_LEAF)
        path.parent.mkdir()
        with open(path, "wb") as f:
            f.truncate(mcp_no_openssl.MODEL_MIN_BYTES + 1)
    done = subprocess.run(
        [sys.executable, "-m", "kiro_crew", command],
        input=_REQUESTS,
        env=_child_env(
            tmp_path,
            PYTHONPATH=f"{probe}{os.pathsep}{SRC}",
            KIROCREW_PROJECT_DIR=str(tmp_path),
            KIROCREW_SESSION_KEY="dashboard:no-openssl",
        ),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert marked, done.stderr[-4000:]
    frames = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    return frames, json.loads(marked[-1][len(_MARK) :])


def test_every_server_without_openssl_is_a_slim_server() -> None:
    assert mcp_no_openssl.SERVERS <= set(mcp_entry.SLIM_SERVERS)
    assert mcp_no_openssl.LOCAL_EMBEDDER_SERVERS == {"mcp-core"}
    assert not mcp_no_openssl.SERVERS & mcp_no_openssl.LOCAL_EMBEDDER_SERVERS


_REAL_COMPANION_SCAN = mcp_no_openssl._companion_installed
_REAL_MODEL_MISSING = mcp_no_openssl.model_missing
#: A host with a companion edition installed keeps OpenSSL by design.
_no_companion_here = pytest.mark.skipif(
    _REAL_COMPANION_SCAN(), reason="a kirocrew.plugins companion is installed on this host"
)


@_no_companion_here
@pytest.mark.parametrize("command", sorted(mcp_no_openssl.SERVERS))
def test_the_server_lists_its_tools_without_openssl(command: str, tmp_path: Path) -> None:
    frames, loaded = _run(command, tmp_path)
    by_id = {frame.get("id"): frame for frame in frames}
    assert by_id[2]["result"]["tools"], "the list went out empty"
    assert loaded == []


_OLLAMA = {"memory": {"embedding_provider": "ollama_http", "ollama_url": "https://ollama.example"}}


@_no_companion_here
@pytest.mark.parametrize(
    ("config", "model", "without"),
    [(None, True, True), (_OLLAMA, True, False), (None, False, False)],
    ids=["local model", "ollama", "no model"],
)
def test_core_starts_without_openssl_only_with_a_local_embedder(
    config: dict | None, model: bool, without: bool, tmp_path: Path
) -> None:
    """An Ollama server, or the model's download, is what would need https."""
    frames, loaded = _run("mcp-core", tmp_path, config, model)
    by_id = {frame.get("id"): frame for frame in frames}
    assert by_id[2]["result"]["tools"], "the list went out empty"
    assert (loaded == []) is without
    assert ("ssl" in loaded) is not without


#: Imported by a centrally governed server's boot as it adopts the gateway's policy cache
#: (``load_security_policy`` -> ``parse_distributed_policy``); none may need ``ssl`` then.
GOVERNED_BOOT_MODULES = (
    "kiro_crew.platform.enterprise_policy_fetch",
    "kiro_crew.platform.policy_distribution",
    "kiro_crew.platform.policy_distribution_boot",
    "kiro_crew.platform.policy_distribution_source",
)


def test_a_governed_server_boot_imports_without_openssl(tmp_path: Path) -> None:
    probe = (
        "import sys\n"
        "for name in ('ssl', '_ssl', '_hashlib'):\n"
        "    sys.modules[name] = None\n"
        f"for name in {GOVERNED_BOOT_MODULES!r}:\n"
        "    __import__(name)\n"
        "from kiro_crew.platform.enterprise_policy_fetch import _unreachable\n"
        "print(_unreachable(OSError()))\n"
    )
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", probe],
        env=_child_env(tmp_path),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    assert "could not be reached (OSError)" in done.stdout


@pytest.fixture
def ungoverned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host with no sign of a security policy, and the embedding model; returns its home."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in (*mcp_no_openssl.POLICY_ENVS, mcp_no_openssl.CACHE_ONLY_ENV, "KIROCREW_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    monkeypatch.setattr(mcp_no_openssl, "_companion_installed", lambda: False)
    for name in mcp_no_openssl.BLOCKED:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(mcp_no_openssl, "model_missing", lambda: False)
    return tmp_path


@pytest.mark.parametrize(
    ("argv", "blocks"),
    [
        (["-m", "mcp-work"], True),
        (["/usr/local/bin/kirocrew", "mcp-guide"], True),
        (["kirocrew", "mcp-core"], True),
        (["kirocrew", "mcp-work", "--extra"], False),
        (["kirocrew", "gateway"], False),
        (["-c"], False),
    ],
)
def test_only_a_listed_server_command_blocks_openssl(
    argv: list[str], blocks: bool, ungoverned: Path
) -> None:
    assert mcp_no_openssl.keep_openssl_out(argv) is blocks
    for name in mcp_no_openssl.BLOCKED:
        assert (name in sys.modules) is blocks
        assert sys.modules.get(name) is None


def test_a_python_without_a_builtin_hash_keeps_hashlib(
    ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its hashlib takes that algorithm from OpenSSL only (e.g. FIPS builds)."""
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == "_sha2" else real(name, *a)
    )
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-work"]) is True
    assert sys.modules.get("ssl", "missing") is None
    assert sys.modules.get("_ssl", "missing") is None
    assert "_hashlib" not in sys.modules


def _governed_by(how: str, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if how == "lts":
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    elif how == "home policy":
        (home / ".kiro" / "crew").mkdir(parents=True)
        (home / ".kiro" / "crew" / mcp_no_openssl.POLICY_LEAF).write_text("{}", encoding="utf-8")
    elif how == "KIROCREW_HOME policy":
        (home / "elsewhere").mkdir()
        (home / "elsewhere" / mcp_no_openssl.POLICY_LEAF).write_text("{}", encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(home / "elsewhere"))
    elif how in ("companion", "companion egg"):
        leaf = "acme_companion-1.0.dist-info" if how == "companion" else "acme-1.0.egg/EGG-INFO"
        dist = home / "site" / leaf
        dist.mkdir(parents=True)
        (dist / "entry_points.txt").write_text(
            f"[{mcp_no_openssl.PLUGIN_GROUP}]\nacme = acme:root\n", encoding="utf-8"
        )
        monkeypatch.syspath_prepend(str(home / "site"))
        monkeypatch.setattr(mcp_no_openssl, "_companion_installed", _REAL_COMPANION_SCAN)
    elif how == "zip on sys.path":
        (home / "bundle.zip").write_bytes(b"PK\x05\x06" + bytes(18))
        monkeypatch.syspath_prepend(str(home / "bundle.zip"))
        monkeypatch.setattr(mcp_no_openssl, "_companion_installed", _REAL_COMPANION_SCAN)
    else:
        monkeypatch.setenv(how, "https://policy.example/fleet.json")


GOVERNED_HOW = (
    "lts",
    "home policy",
    "KIROCREW_HOME policy",
    "companion",
    "companion egg",
    "zip on sys.path",
    *mcp_no_openssl.POLICY_ENVS,
)


@pytest.mark.parametrize("command", ["mcp-work", "mcp-core"])
@pytest.mark.parametrize("how", GOVERNED_HOW)
def test_any_sign_of_a_policy_keeps_openssl(
    how: str, command: str, ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _governed_by(how, ungoverned, monkeypatch)
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", command]) is False
    assert not any(name in sys.modules for name in mcp_no_openssl.BLOCKED)


@pytest.mark.parametrize("elsewhere", (False, True))
def test_the_created_policy_file_is_no_sign_of_a_policy(
    elsewhere: bool, ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.home_policy_placeholder import PLACEHOLDER

    home = ungoverned / ("elsewhere" if elsewhere else ".kiro/crew")
    home.mkdir(parents=True)
    if elsewhere:
        monkeypatch.setenv("KIROCREW_HOME", str(home))
    policy = home / mcp_no_openssl.POLICY_LEAF
    policy.write_bytes(PLACEHOLDER)
    assert mcp_no_openssl.policy_signal() is False
    policy.write_bytes(PLACEHOLDER + b" ")
    assert mcp_no_openssl.policy_signal() is True


_OLLAMA_TEXT = json.dumps({"memory": {"embedding_provider": "ollama_http"}})

#: Where a config can select the Ollama embedder, or leave core unsure: (file, text).
OLLAMA_HOW = {
    "config.json": (".kiro/crew/config.json", _OLLAMA_TEXT),
    "config.local.json": (".kiro/crew/config.local.json", _OLLAMA_TEXT),
    "KIROCREW_HOME config.json": ("elsewhere/config.json", _OLLAMA_TEXT),
    "a BOM": (".kiro/crew/config.json", "\ufeff" + _OLLAMA_TEXT),
    "not JSON": (".kiro/crew/config.json", "{"),
    "not UTF-8": (".kiro/crew/config.json", "\udcff"),
}


@pytest.mark.parametrize("how", sorted(OLLAMA_HOW))
def test_an_ollama_embedder_or_an_unreadable_config_keeps_core_openssl(
    how: str, ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leaf, text = OLLAMA_HOW[how]
    path = ungoverned / leaf
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    monkeypatch.setenv("KIROCREW_HOME", str(ungoverned / "elsewhere"))
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-core"]) is False
    assert not any(name in sys.modules for name in mcp_no_openssl.BLOCKED)
    # The servers in SERVERS embed nothing; the setting is not theirs to read.
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-work"]) is True


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"memory": {"embedding_provider": "llama_cpp", "ollama_url": "https://x"}}),
        json.dumps({"memory": None}),
        json.dumps(["not", "an", "object"]),
    ],
)
def test_a_local_embedder_lets_core_start_without_openssl(
    text: str, ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (ungoverned / ".kiro" / "crew").mkdir(parents=True)
    (ungoverned / ".kiro" / "crew" / "config.json").write_text(text, encoding="utf-8")
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-core"]) is True
    assert sys.modules.get("ssl", "missing") is None


@pytest.mark.parametrize(
    ("size", "missing"), [(None, True), (10, True), (mcp_no_openssl.MODEL_MIN_BYTES + 1, False)]
)
def test_a_missing_or_truncated_model_keeps_core_openssl(
    size: int | None, missing: bool, ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh install or a cleared models folder: the model is fetched over https."""
    monkeypatch.setattr(mcp_no_openssl, "model_missing", _REAL_MODEL_MISSING)
    monkeypatch.setenv("KIROCREW_HOME", str(ungoverned / "home"))
    model = ungoverned.joinpath("home", *mcp_no_openssl.MODEL_LEAF)
    model.parent.mkdir(parents=True)
    if size is not None:
        with open(model, "wb") as f:
            f.truncate(size)  # sparse: no real bytes written
    assert mcp_no_openssl.model_missing() is missing
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-core"]) is not missing
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-work"]) is True


def test_core_without_tls_refuses_an_https_ollama_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set after core started: the backend never sends, and says what fixes it."""
    from kiro_crew import embeddings_ollama

    memory = {"embedding_provider": "ollama_http", "ollama_model": "nomic-embed-text"}
    monkeypatch.setitem(sys.modules, "ssl", None)
    https = embeddings_ollama.resolve_ollama_settings(
        {**memory, "ollama_url": "https://127.0.0.1:1"}
    )
    assert "started without TLS" in https.error and "restart Kiro Crew" in https.error
    plain = embeddings_ollama.resolve_ollama_settings(
        {**memory, "ollama_url": "http://127.0.0.1:1"}
    )
    assert plain.error == ""


@pytest.mark.parametrize("how", GOVERNED_HOW)
def test_a_cache_only_server_never_fetches_so_it_starts_without_openssl(
    how: str, ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _governed_by(how, ungoverned, monkeypatch)
    monkeypatch.setenv(mcp_no_openssl.CACHE_ONLY_ENV, "1")
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-work"]) is True


def test_a_cache_only_value_that_is_not_truthy_keeps_openssl(
    ungoverned: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _governed_by("KIROCREW_POLICY_URL", ungoverned, monkeypatch)
    monkeypatch.setenv(mcp_no_openssl.CACHE_ONLY_ENV, "0")
    assert mcp_no_openssl.keep_openssl_out(["kirocrew", "mcp-work"]) is False


def test_the_copied_names_match_their_owners() -> None:
    from kiro_crew import embeddings_settings
    from kiro_crew.config import loader_locations, memory_sections, paths
    from kiro_crew.constants import ENV_TRUTHY
    from kiro_crew.platform import discovery, policy_distribution_source
    from kiro_crew.platform.governance_parts import carriers, tiers

    assert mcp_no_openssl.CACHE_ONLY_ENV == policy_distribution_source.POLICY_CACHE_ONLY_ENV
    assert mcp_no_openssl.POLICY_ENVS == (
        carriers._POLICY_DISTRIBUTION_URL_ENV,
        tiers._POLICY_ENV,
    )
    assert mcp_no_openssl.POLICY_LEAF == tiers._POLICY_HOME_LEAF
    assert mcp_no_openssl.DEFAULT_HOME == (paths.KIRO_BASE_DIR_NAME, paths.CONFIG_DIR_LEAF)
    assert mcp_no_openssl.PLUGIN_GROUP == discovery.PLUGIN_GROUP
    assert mcp_no_openssl.TRUTHY == ENV_TRUTHY
    assert mcp_no_openssl.OLLAMA_HTTP_PROVIDER == memory_sections.OLLAMA_HTTP_PROVIDER
    assert mcp_no_openssl.MODEL_LEAF == (
        embeddings_settings._MODELS_DIR_NAME,
        embeddings_settings._GGUF_FILENAME,
    )
    assert mcp_no_openssl.MODEL_MIN_BYTES == embeddings_settings._GGUF_MIN_BYTES
    assert mcp_no_openssl.CONFIG_LEAVES == (
        loader_locations.config_path().name,
        loader_locations.config_local_path().name,
    )


# ── a governed server fetches its policy over verified TLS, as on main ──────────────


def _self_signed(tmp_path: Path) -> tuple[Path, Path]:
    """A certificate for 127.0.0.1 and its key, as PEM files."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class _PolicyServer:
    """An https server on 127.0.0.1 that records each handshake failure and request path.

    Its context is the standard library's: a truststore context verifies the peer inside
    ``wrap_socket``, which a listening socket has not got, and the rootdir floor
    (``_lift_truststore_injection``) takes truststore back out of ``ssl`` before every test.
    """

    def __init__(self, cert: Path, key: Path) -> None:
        import ssl
        import threading

        self.paths: list[str] = []
        self.handshake_errors: list[str] = []
        self._closed = False
        self._refused = threading.Event()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        self._listener = context.wrap_socket(
            __import__("socket").create_server(("127.0.0.1", 0)), server_side=True
        )
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        import ssl

        while not self._closed:
            try:
                conn, _ = self._listener.accept()
            except ssl.SSLError as exc:
                self.handshake_errors.append(str(exc))
                self._refused.set()
                continue
            except ConnectionError as exc:
                # A client that refuses the certificate sends its alert and resets the
                # connection; on Windows the reset can discard the unread alert first.
                self.handshake_errors.append(f"reset during the handshake ({exc!r})")
                self._refused.set()
                continue
            except OSError:
                return  # the listener was closed
            with conn:
                try:
                    conn.settimeout(FALLBACK_TIMEOUT_SECS)
                    request = conn.recv(65536).decode("latin-1")
                    if not request:
                        # The client closed without a request: on macOS truststore checks
                        # the chain after the handshake and hangs up when it fails.
                        self.handshake_errors.append("closed after the handshake, no request")
                        self._refused.set()
                        continue
                    self.paths.append(request.split(" ", 2)[1] if " " in request else request)
                    conn.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    continue

    def wait_for_handshake_error(self) -> bool:
        return self._refused.wait(FALLBACK_TIMEOUT_SECS)

    def close(self) -> None:
        import socket

        self._closed = True
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()
        self._thread.join(timeout=FALLBACK_TIMEOUT_SECS)


def _governed_run(command: str, tmp_path: Path, policy_url: str, **extra: str):
    probe = tmp_path / "probe"
    probe.mkdir(parents=True)
    (probe / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-m", "kiro_crew", command],
        input=_REQUESTS,
        env=_child_env(
            tmp_path,
            PYTHONPATH=f"{probe}{os.pathsep}{SRC}",
            KIROCREW_PROJECT_DIR=str(tmp_path),
            KIROCREW_SESSION_KEY="dashboard:no-openssl",
            KIROCREW_POLICY_URL=policy_url,
            **extra,
        ),
        cwd=str(tmp_path),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stderr.splitlines() if line.startswith(_MARK)]
    assert marked, done.stderr[-4000:]
    return done, json.loads(marked[-1][len(_MARK) :])


@pytest.mark.parametrize("command", sorted(mcp_no_openssl.SERVERS))
def test_a_governed_server_fetches_over_verified_tls(command: str, tmp_path: Path) -> None:
    """An untrusted certificate is refused before any request; a trusted one is fetched."""
    cert, key = _self_signed(tmp_path)
    server = _PolicyServer(cert, key)
    url = f"https://127.0.0.1:{server.port}/fleet.json"
    try:
        _done, loaded = _governed_run(command, tmp_path / "untrusted", url)
        assert "ssl" in loaded
        assert server.paths == [], "a request went out past an unverified certificate"
        assert server.wait_for_handshake_error(), "the policy was never fetched"

        _done, loaded = _governed_run(command, tmp_path / "trusted", url, SSL_CERT_FILE=str(cert))
        assert "ssl" in loaded
        assert server.paths and set(server.paths) == {"/fleet.json"}
    finally:
        server.close()
