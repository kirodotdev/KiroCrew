"""Keep OpenSSL out of the stdio MCP servers that never speak TLS.

Every Kiro Crew process imports ``asyncio`` (the package's ``__init__``), and
``asyncio`` imports ``ssl``; ``hashlib`` imports ``_hashlib``. Both map
``libcrypto`` and ``libssl``, and an OpenSSL-backed process holds about 4.6 MB
more RSS than one without (``ssl``'s CA store and OpenSSL's own heap), once per
server, in every chat.

The servers in :data:`SERVERS` reach the network only through the loopback
gateway, in plain http (``kiro_crew.loopback_http``, which refuses ``https://``
anyway). So when one starts, :func:`keep_openssl_out` marks ``ssl``, ``_ssl``
and ``_hashlib`` as absent before anything imports them. The standard library
takes that as a build without OpenSSL: ``asyncio`` and ``http.client`` run
without TLS, ``urllib.request`` has no ``HTTPSHandler``, and ``hashlib`` serves
md5, sha1, sha2, sha3 and blake2 from its built-in modules. A Python built
without one of those (:data:`BUILTIN_HASHES`) keeps ``_hashlib``.

**Only where no security policy can be fetched.** A governed server fetches its
central policy itself (over https, refreshing the sign-in through ``aiohttp``),
and neither can get TLS back once ``asyncio`` and ``urllib`` loaded without it.
So OpenSSL stays, exactly as before, whenever :func:`policy_signal` sees any sign
of a policy: an LTS build, ``KIROCREW_POLICY_URL``, ``KIROCREW_SECURITY_POLICY``,
a ``security_policy.json`` in the data home, or an installed companion edition.
The one governed case it is skipped in is ``KIROCREW_POLICY_CACHE_ONLY``: that
server adopts its gateway's policy cache and never fetches
(``platform.policy_distribution_source.cache_only``). When in doubt, it loads.

**``mcp-core`` only where its embedder is local** (:data:`LOCAL_EMBEDDER_SERVERS`).
Its tools reach the gateway over loopback like the others. The one https peer it
can have of its own is an Ollama server: :func:`ollama_selected` keeps OpenSSL
whenever ``memory.embedding_provider`` is ``ollama_http`` in ``config.json`` or
``config.local.json``, or either file cannot be read. The gateway downloads the
bundled model; core keeps OpenSSL anyway while that file is missing
(:func:`model_missing`), so a fresh install or a cleared models folder keeps the
old start. That setting needs a restart; a core that started before it was
set refuses an https Ollama URL with an error that says to restart
(``kiro_crew.embeddings_ollama``), and sends nothing. ``hashlib.pbkdf2_hmac`` and
``hashlib.scrypt`` exist only with OpenSSL; none of these servers calls them
(the engine sign-in that does runs in the gateway).

shortcut: a server in the set that grows an https call fails it with
``unknown url type: https`` (urllib) or an ``ImportError`` (``import ssl``);
take that server out of :data:`SERVERS` then. A policy file created while such a
server runs is read by its next start. ``test_mcp_no_openssl`` holds both.

Standard library only (``os``, ``sys``, ``json``, ``importlib.util``, and ``kiro_crew.edition``):
it runs from the package's ``__init__``, before ``asyncio``.
"""

import os
import sys

#: The commands that start without OpenSSL.
SERVERS = frozenset(("mcp-cron", "mcp-dashboard", "mcp-guide", "mcp-mate", "mcp-panel", "mcp-work"))
#: The commands that start without OpenSSL only while no Ollama embedder is configured.
LOCAL_EMBEDDER_SERVERS = frozenset(("mcp-core",))
#: The modules that load OpenSSL. ``None`` in ``sys.modules`` makes their import raise
#: ``ImportError``, which is how the standard library meets a build without them.
BLOCKED = ("ssl", "_ssl", "_hashlib")
#: What ``hashlib`` falls back to without ``_hashlib`` (``__get_builtin_constructor``).
BUILTIN_HASHES = ("_md5", "_sha1", "_sha2", "_sha3", "_blake2")

# Copies, so nothing heavier loads before asyncio; ``test_mcp_no_openssl`` pins each to
# its owner (policy_distribution_source, governance_parts.tiers, config.paths,
# platform.discovery, constants).
CACHE_ONLY_ENV = "KIROCREW_POLICY_CACHE_ONLY"
POLICY_ENVS = ("KIROCREW_POLICY_URL", "KIROCREW_SECURITY_POLICY")
POLICY_LEAF = "security_policy.json"
DEFAULT_HOME = (".kiro", "crew")
PLUGIN_GROUP = "kirocrew.plugins"
TRUTHY = frozenset({"1", "true", "yes", "on"})
CONFIG_LEAVES = ("config.json", "config.local.json")
OLLAMA_HTTP_PROVIDER = "ollama_http"
MODEL_LEAF = ("models", "qwen3-embedding-0.6b.gguf")
MODEL_MIN_BYTES = 1_000_000


def _companion_installed():
    """Does any installed distribution register a :data:`PLUGIN_GROUP` entry point?

    Read from the ``entry_points.txt`` files on ``sys.path`` (``importlib.metadata``
    costs about 55 ms to import). An unreadable file answers yes.
    """
    marker = f"[{PLUGIN_GROUP}]"
    stdlib_zip = f"python{sys.version_info[0]}{sys.version_info[1]}.zip"
    for entry in sys.path:
        root = entry or "."
        if os.path.isfile(root):
            # A zip or egg file can carry metadata this scan does not open: in doubt.
            if os.path.basename(root).lower() == stdlib_zip:
                continue
            return True
        try:
            names = os.listdir(root)
        except OSError:
            continue  # a missing directory: no distribution metadata there
        for name in names:
            if name.endswith((".dist-info", ".egg-info")):
                meta = os.path.join(root, name, "entry_points.txt")
            elif name.endswith(".egg"):
                meta = os.path.join(root, name, "EGG-INFO", "entry_points.txt")
            else:
                continue
            try:
                with open(meta, encoding="utf-8") as f:
                    if marker in f.read():
                        return True
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (OSError, ValueError):
                return True
    return False


def _homes():
    """The default data home and, when set, ``KIROCREW_HOME`` (raw, as config.paths reads it)."""
    homes = [os.path.join(os.path.expanduser("~"), *DEFAULT_HOME)]
    override = os.environ.get("KIROCREW_HOME", "")
    if override:
        homes.append(os.path.expanduser(override))
    return homes


def policy_signal():
    """Could this process have a security policy to fetch? Yes on any sign of one."""
    if any(os.environ.get(name, "").strip() for name in POLICY_ENVS):
        return True
    from kiro_crew import edition

    if edition.is_lts():
        return True
    if any(os.path.lexists(os.path.join(home, POLICY_LEAF)) for home in _homes()):
        return True
    return _companion_installed()


def ollama_selected():
    """Does a config file in either home select the Ollama embedder? Yes when one cannot be read.

    Each file is read on its own, so a value either one sets counts, whichever wins
    the merge. A missing file, or one that is not a JSON object, selects nothing (the
    loader ignores it too).
    """
    import json  # every server loads it to speak JSON-RPC
    import stat

    for home in _homes():
        # Before asyncio: don't import the backend selector. Only an active
        # generation retires the legacy file. When the view is masked or the
        # selector is unreadable, keep TLS without reading generation bytes.
        parent = os.path.join(home, "memory-generation")
        try:
            info = os.lstat(parent)
            if (
                not stat.S_ISDIR(info.st_mode)
                or bool(getattr(info, "st_reparse_tag", 0))
                or os.environ.get("KIROCREW_SANDBOX_ACTIVE")
            ):
                return True
            os.lstat(os.path.join(parent, "active"))
        except FileNotFoundError:
            pass
        except OSError:
            return True
        else:
            return True
        for leaf in CONFIG_LEAVES:
            try:
                with open(os.path.join(home, leaf), encoding="utf-8-sig") as f:
                    document = json.load(f)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, RecursionError):
                return True  # unreadable: in doubt
            memory = document.get("memory") if isinstance(document, dict) else None
            if (
                isinstance(memory, dict)
                and memory.get("embedding_provider") == OLLAMA_HTTP_PROVIDER
            ):
                return True
    return False


def model_missing():
    """Is the bundled embedding model absent from the data home (or a truncated file)?"""
    home = _homes()[-1]  # the override when set, as config.paths resolves the home
    try:
        return os.path.getsize(os.path.join(home, *MODEL_LEAF)) <= MODEL_MIN_BYTES
    except OSError:
        return True


def keep_openssl_out(argv=None):
    """Mark :data:`BLOCKED` absent when *argv* (default ``sys.argv``) starts a server in
    :data:`SERVERS` that has no policy to fetch, or one in :data:`LOCAL_EMBEDDER_SERVERS`
    that also has no Ollama embedder; change nothing otherwise, or for a module
    already imported.

    The server command is the only argument: ``kirocrew mcp-work`` and
    ``python -m kiro_crew mcp-work`` (whose ``argv[0]`` is ``-m`` while the package
    imports) alike.
    """
    argv = sys.argv if argv is None else argv
    if len(argv) != 2 or argv[1] not in SERVERS | LOCAL_EMBEDDER_SERVERS:
        return False
    cache_only = os.environ.get(CACHE_ONLY_ENV, "").strip().lower() in TRUTHY
    if not cache_only and policy_signal():
        return False
    if argv[1] in LOCAL_EMBEDDER_SERVERS and (ollama_selected() or model_missing()):
        return False
    import importlib.util  # its imports (threading, functools) load with asyncio anyway

    builtin_hashes = all(importlib.util.find_spec(name) for name in BUILTIN_HASHES)
    for name in BLOCKED if builtin_hashes else ("ssl", "_ssl"):
        sys.modules.setdefault(name, None)  # type: ignore[arg-type]
    return True
