"""Crew against the REAL pinned KAS engine, with a loopback fake for its services.

``kas_real/drive_kas.py`` runs the engine this release pins (installed from the
published, sha-pinned bundle) through Crew's own ACP client, in a throwaway
``HOME``, ``KIROCREW_HOME`` and ``KIRO_HOME``. A test-only wrapper launcher points
the engine's runtime and control-plane addresses at ``kas_real/fake_service.py`` on
``127.0.0.1``, and Crew answers the engine's token request from a placeholder
sign-in. No account, no credential, no network beyond loopback: both processes load
a guard that refuses any other address and logs it, and these checks fail on any
line in either log. The run turns the engine's telemetry off the way a user does
(kiro-cli's ``KIRO_DISABLE_TELEMETRY``, which Crew hands the engine in
``initialize``), so zero attempts is also a check that the opt-out reaches it.

The CI job runs this file inside ``kas_real/loopback_netns.sh``: a network
namespace with only loopback, so a child process or a native module the guards
cannot see has no route out either. ``test_the_system_block_holds`` proves that
from inside, with no guard loaded. Where no namespace can be made (a host without
user namespaces), the guards are the only block, and that check skips.

The engine root comes from ``KIROCREW_KAS_REAL_ENGINE_ROOT`` (``python
test/kas_real/engine_root.py install <root>``). Without it the checks skip, or fail
under ``KIROCREW_E2E_REQUIRE=1``, which the "KAS Real Engine" CI job sets.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from real_adapter_gate import require_real_adapter

from kiro_crew import platform_compat
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
KAS_REAL = Path(__file__).resolve().parent / "kas_real"
sys.path.insert(0, str(KAS_REAL))

import engine_root  # noqa: E402
import fake_service  # noqa: E402
import scenario_oauth  # noqa: E402
import scenario_question  # noqa: E402
import scenario_registry  # noqa: E402

#: The driver's own bounds add up to about 570 s (spawn, session, turn, kill), and
#: its process deadline is half this file's timeout. The load scenario runs two
#: engines in turn, about 1,200 s, so it gets twice both.
DRIVER_DEADLINE_SECS = 600.0


def _deadline(scenario: str) -> float:
    """The driver's process deadline: the load scenario runs two engines in turn."""
    return DRIVER_DEADLINE_SECS * (2.0 if scenario == "load" else 1.0)


#: One worker holds the file, so the checks of a scenario all read its one engine run.
pytestmark = [
    pytest.mark.timeout(2 * DRIVER_DEADLINE_SECS),
    pytest.mark.xdist_group("kas-real-engine"),
]

_RUNS: dict[str, dict] = {}


def _stop(driver: subprocess.Popen) -> tuple[str, str]:
    """Kill the driver and everything it started, then reap it.

    The engines start in sessions of their own, so a group kill would miss them:
    the descendants are read from one snapshot before anything is killed.
    """
    for pid in [driver.pid, *platform_compat.process_descendants(driver.pid)]:
        try:
            platform_compat.kill_pid(pid, platform_compat.SIGKILL)
        except OSError:
            pass
    return driver.communicate(timeout=FALLBACK_TIMEOUT_SECS)


def _run(tmp_path_factory: pytest.TempPathFactory, scenario: str = "plain") -> dict:
    """One driver run per scenario; a failed run fails that scenario's later tests at once."""
    run = _RUNS.setdefault(scenario, {})
    if "failed" in run:
        pytest.fail(f"the shared {scenario} driver run failed: {run['failed']}")
    if run:
        return run
    try:
        run.update(_drive(tmp_path_factory, scenario))
    except BaseException as exc:
        if not isinstance(exc, pytest.skip.Exception):
            run["failed"] = f"{type(exc).__name__}: {exc}"[:500]
        raise
    return run


def _drive(tmp_path_factory: pytest.TempPathFactory, scenario: str) -> dict:
    # Absolute, because the driver runs in the scratch directory, not the checkout.
    configured = os.environ.get(engine_root.ENGINE_ROOT_ENV, "")
    if configured:
        configured = str(Path(configured).resolve())
    engine = engine_root.installed(Path(configured)) if configured else None
    require_real_adapter(
        engine,
        what="the pinned KAS engine",
        install="python test/kas_real/engine_root.py install <root>, then set "
        f"{engine_root.ENGINE_ROOT_ENV}=<root>",
    )
    root = tmp_path_factory.mktemp(f"kas-real-{scenario}")
    home, crew, kiro, work = root / "home", root / "crew", root / "kiro", root / "work"
    for path in (home, crew, kiro, work, root / "tmp"):
        path.mkdir()
    # Built from nothing, so no variable of the runner or of a developer's shell
    # (a real sign-in, a proxy, an endpoint override) reaches either process.
    env = {
        "PATH": os.pathsep.join(
            (os.path.dirname(sys.executable), "/usr/local/bin", "/usr/bin", "/bin")
        ),
        "HOME": str(home),
        "USER": "kas-e2e",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "KIROCREW_HOME": str(crew),
        "KIRO_HOME": str(kiro),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(root / "tmp"),
        "PYTHONPATH": str(ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_BROWSER": "1",
        "DO_NOT_TRACK": "1",
        "KIROCREW_SKIP_KAS_ENGINE_INSTALL": "1",
        "KIRO_DISABLE_TELEMETRY": "1",
        "KAS_E2E_SCENARIO": scenario,
        engine_root.ENGINE_ROOT_ENV: configured,
    }
    if scenario == "question":
        env["KIROCREW_RUNTIME_FABRIC"] = "1"
    driver = subprocess.Popen(
        [sys.executable, str(KAS_REAL / "drive_kas.py"), "kas", str(root)],
        env=env,
        cwd=str(work),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
    )
    try:
        stdout, stderr = driver.communicate(
            timeout=_deadline(
                scenario
            )  # flake-ok: sized to a real engine run, under the file timeout
        )
    except subprocess.TimeoutExpired:
        stdout, stderr = _stop(driver)
        pytest.fail(f"driver past {_deadline(scenario):.0f} s\n{stdout[-3000:]}\n{stderr[-3000:]}")
    except BaseException:
        _stop(driver)
        raise
    out_file = root / "out.json"
    if not out_file.exists():
        pytest.fail(
            f"no out.json, exit {driver.returncode}\n" f"{stdout[-3000:]}\n{stderr[-3000:]}"
        )
    return json.loads(out_file.read_text(encoding="utf-8"))


@pytest.mark.real_adapter
def test_nothing_leaves_loopback(tmp_path_factory):
    run = _run(tmp_path_factory)
    assert run["node_guard_loaded"] > 0, "the Node guard never loaded in the engine"
    assert run["net_node"] == [], run["net_node"]
    assert run["net_py"] == [], run["net_py"]


@pytest.mark.real_adapter
def test_one_plain_turn_answers_from_the_fake(tmp_path_factory):
    run = _run(tmp_path_factory)
    assert run["ok"], run.get("traceback") or run.get("error")
    assert run["stop_reason"] == "end_turn", run
    assert run["text"].strip() == "Hello from the loopback fake.", run
    assert "shutdown_error" not in run, run["shutdown_error"]


@pytest.mark.real_adapter
def test_the_engine_signs_every_call_with_crews_placeholder_token(tmp_path_factory):
    run = _run(tmp_path_factory)
    assert fake_service.PROMPT_OPERATION in run["operations"], run["operations"]
    assert run["placeholder_bearer_everywhere"], run["operations"]


@pytest.mark.real_adapter
def test_no_call_the_fake_does_not_know(tmp_path_factory):
    """A pin bump that adds a call lands here by name; teach the fake, then re-run."""
    run = _run(tmp_path_factory)
    assert run["unexpected"] == [], run["unexpected"]


#: Set by ``kas_real/loopback_netns.sh`` inside the namespace it made.
NETNS_ENV = "KAS_E2E_NETNS"

_UNGUARDED_NODE = """
const net = require("node:net");
const s = net.connect({ host: process.argv[1], port: 443 });
s.setTimeout(5000, () => { console.log("TIMEOUT"); s.destroy(); });
s.on("connect", () => { console.log("CONNECTED"); s.destroy(); });
s.on("error", (e) => console.log(e.code));
"""


@pytest.mark.real_adapter
def test_the_system_block_holds():
    """From inside the namespace, with no guard: Node and a child process both find
    no route to an outside address, and loopback still works."""
    require_real_adapter(
        os.environ.get(NETNS_ENV) == "1",
        what="a loopback-only network namespace",
        install="run pytest through test/kas_real/loopback_netns.sh",
    )
    import shutil
    import socket

    node = shutil.which("node")
    require_real_adapter(node, what="node", install="install Node 22 or newer")
    outside = "203.0.113.1"
    seen = subprocess.run(
        [node, "-e", _UNGUARDED_NODE, outside],
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()
    assert seen in {"ENETUNREACH", "EHOSTUNREACH"}, seen
    child = subprocess.run(
        [
            "/bin/sh",
            "-c",
            f"exec {sys.executable} -c 'import socket; socket.create_connection((\"{outside}\", 443), {FALLBACK_TIMEOUT_SECS})'",
        ],
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert child.returncode != 0 and "unreachable" in child.stderr.lower(), child.stderr
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    socket.create_connection(server.getsockname(), FALLBACK_TIMEOUT_SECS).close()
    server.close()


@pytest.mark.real_adapter
def test_every_runtime_fabric_change_fits_the_engine():
    """A pin whose engine wrote one of the spots anew lands here by name: cut that row's texts
    from the new file, or delete the row."""
    from kiro_crew.acp import kas_engine_edits_fabric

    root = os.environ.get(engine_root.ENGINE_ROOT_ENV, "")
    engine = engine_root.installed(Path(root).resolve()) if root else None
    require_real_adapter(engine, what="the pinned KAS engine", install="see this file's docstring")
    assert kas_engine_edits_fabric.main([str(engine.acp_server)]) == 0


def _differs_at(script: str, module: str) -> int | None:
    """Where in the engine's *module* its *script* holds something else, None for nowhere.

    Only an import and an ``import.meta`` may differ: the script has a mark in place of each.
    """
    mark = re.escape("""("]/#",'#',`#`""")
    pieces = re.split(rf";{mark}\);|{mark},__kcMeta\)", script.removesuffix("\n})"))
    module = re.sub(r"\A#!", "//", module)
    pieces[0] = pieces[0][pieces[0].index(module.partition("\n")[0]) :]  # cuts off what goes before
    marked = re.compile(r'import\.meta|import[^"\'`;()]*"[^"\n]+";?')
    at = 0
    for number, piece in enumerate(pieces):
        if number:
            place = marked.match(module, at)
            if place is None:
                return at
            at = place.end()
        if not module.startswith(piece, at):
            return at + len(os.path.commonprefix([piece, module[at:]]))
        at += len(piece)
    return None if at == len(module) else at


@pytest.mark.real_adapter
def test_the_engine_starts_from_its_compiled_code(monkeypatch, runtime_fabric_on):
    """A pin whose file cannot be made a script lands here with the reason. Its users start the
    engine from the file, which takes longer: `acp/kas_engine_start_fabric.py`.

    What the model gets is in that code, and no run reaches all of it: so the code has to hold the
    changed engine letter by letter."""
    from kiro_crew.acp import kas_engine_edits_fabric, node_compile_cache
    from kiro_crew.acp.kas_transport import build_kas_bundle_argv
    from kiro_crew.agent_sdk.kas_bundle import engine_edits_line

    root = os.environ.get(engine_root.ENGINE_ROOT_ENV, "")
    engine = engine_root.installed(Path(root).resolve()) if root else None
    require_real_adapter(engine, what="the pinned KAS engine", install="see this file's docstring")
    monkeypatch.setattr(
        "kiro_crew.sandbox_spawn.sandboxed_spawn_argv",
        lambda argv, *, env, **_kw: (argv, env, None),
    )
    shipped = build_kas_bundle_argv(str(engine.node_bin), str(engine.acp_server))
    argv = kas_engine_edits_fabric.apply(shipped)
    assert node_compile_cache.prewarm_engine_bundle_cache(argv, None, engine.node_version)
    for name in ("NODE_OPTIONS", "NODE_COMPILE_CACHE", "NODE_DISABLE_COMPILE_CACHE"):
        monkeypatch.delenv(name, raising=False)
    row = engine_edits_line(engine)
    assert "✅ starts from compiled code" in row, row

    cache = node_compile_cache.node_compile_cache_dir(node_compile_cache.ROUTE_ENGINE_BUNDLE)
    (held,) = Path(cache).glob("*/compiled-*")
    text = "v8.deserialize(fs.readFileSync(process.argv[1]).subarray(4)).text"
    script = subprocess.run(
        # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- the pinned engine's own files, no shell
        [engine.node_bin, "-e", f"process.stdout.write({text})", held],
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout.decode("utf-8")
    module = engine.acp_server.read_bytes().decode("utf-8")
    for edit in kas_engine_edits_fabric.EDITS:
        module = module.replace(edit.find, edit.put)
    at = _differs_at(script, module)
    assert at is None, module[max(at - 99, 0) : at + 99]

    env = {"PATH": os.defpath, "HOME": os.environ["HOME"], "NODE_COMPILE_CACHE": cache}
    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    hello["params"] = {"protocolVersion": 1, "clientCapabilities": {}}
    said = []
    for one in (shipped, argv):
        done = subprocess.run(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- the pinned engine's own files, no shell
            one,
            input=json.dumps(hello) + "\n",
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=True,
        )
        # It names its log folder after the time and its process.
        said.append(sorted(re.sub(r"\d{8}T\d+-\d+", "<run>", done.stdout).splitlines()))
    assert '"compiled":"used"' in done.stderr, done.stderr
    assert said[0] == said[1] and any('"result":' in line for line in said[0]), said


@pytest.mark.real_adapter
def test_a_stdio_server_gets_its_env_value_and_no_file_keeps_it(tmp_path_factory):
    """Scenario c: the user's stdio server runs with its ``env``; the raw value is in no
    session file or log the engine writes, and in no request to the fake."""
    run = _run(tmp_path_factory, "stdio-env")
    assert run["ok"], run.get("traceback") or run.get("error")
    assert "shutdown_error" not in run, run["shutdown_error"]
    assert run["server_listed"], "the user's stdio server never answered tools/list"
    assert run["env_tool_in_catalogue"], "the engine listed no env tool to the model"
    assert run["env_tool_called"], run["operations"]
    assert run["env_hash_in_history"], "the tool result did not carry the value's hash"
    assert run["env_search_saw_session"], "the search never reached the engine's session store"
    assert run["env_raw_value_files"] == [], run["env_raw_value_files"]
    assert not run["env_raw_value_in_requests"], "the raw value reached a request to the fake"
    assert run["stop_reason"] == "end_turn", run
    assert run["net_node"] == [] and run["net_py"] == [], (run["net_node"], run["net_py"])
    assert run["unexpected"] == [], run["unexpected"]


@pytest.mark.real_adapter
@pytest.mark.timeout(2 * _deadline("load"))
def test_a_loaded_session_keeps_its_history_and_its_tools(tmp_path_factory):
    """Scenario d: turn one, the engine closed, the session loaded in a new engine
    (which must replay it), then turn two: its request holds turn one, and a call to
    the user's stdio tool still works."""
    run = _run(tmp_path_factory, "load")
    assert run["ok"], run.get("traceback") or run.get("error")
    assert run["first_stop_reason"] == "end_turn", run
    assert "first_shutdown_error" not in run, run["first_shutdown_error"]
    assert run["first_turn_in_later_requests"], "turn two's request did not carry turn one"
    assert run["server_listed"], "the user's stdio server never answered tools/list"
    assert run["env_tool_called"], run["operations"]
    assert run["env_hash_in_history"], "the tool result did not carry the value's hash"
    assert run["env_search_saw_session"], "the search never reached the engine's session store"
    assert run["env_raw_value_files"] == [], run["env_raw_value_files"]
    assert not run["env_raw_value_in_requests"], "the raw value reached a request to the fake"
    assert run["stop_reason"] == "end_turn", run
    assert "shutdown_error" not in run, run["shutdown_error"]
    assert run["net_node"] == [] and run["net_py"] == [], (run["net_node"], run["net_py"])
    assert run["unexpected"] == [], run["unexpected"]


@pytest.mark.real_adapter
def test_a_remote_server_signs_in_with_the_declared_oauth_client(tmp_path_factory):
    """Scenario b: a remote server answers 401; Crew's sign-in hands the session the
    consent URL with the declared client id, scope and redirect URI; after the browser
    step the engine lists the server's tools with the issued token and Crew stores it."""
    run = _run(tmp_path_factory, "oauth")
    assert run["ok"], run.get("traceback") or run.get("error")
    assert run["sign_in_started"], "Crew refused to start the sign-in"
    assert run["unauthorized_mcp"] > 0, "the engine never met the server's 401"
    assert run["consent_url"], "no consent URL reached the session"
    gate = run["gate"]
    assert gate.get("raw_refused") is True, gate
    assert gate.get("https_refused_unapproved") is True, gate
    assert gate.get("approval_recorded") is True, gate
    assert gate.get("https_refused_approved") is False, gate
    assert run["authorize_client_id"] == scenario_oauth.CLIENT_ID, run["authorize_client_id"]
    assert run["authorize_scope"] == scenario_oauth.SCOPE, run["authorize_scope"]
    assert run["authorize_redirect_as_declared"], run["authorize_redirect_uri"]
    assert run["authorize_challenge_method"] == "S256", run["authorize_challenge_method"]
    assert run["authorize_requests"] == 1, run["authorize_requests"]
    assert run["authorize_has_state"] and run["authorize_has_challenge"], run["consent_url"]
    assert run["callback_status"] == 200, run
    assert run["token_statuses"] == [200], run["token_statuses"]
    assert run["token_client_ids"] == [scenario_oauth.CLIENT_ID], run["token_client_ids"]
    assert run["signed_in_list"], run["signed_in_rpcs"]
    assert any(f.endswith("/secrets.enc") for f in run["grant_files"]), run["grant_files"]
    assert run["node_guard_loaded"] > 0, "the Node guard never loaded in the engine"
    assert run["placeholder_bearer_everywhere"], "a call was signed with something else"
    assert "shutdown_error" not in run, run["shutdown_error"]
    assert run["net_node"] == [] and run["net_py"] == [], (run["net_node"], run["net_py"])
    assert run["unexpected"] == [], run["unexpected"]


@pytest.mark.real_adapter
def test_registry_mode_keeps_a_session_to_the_catalog(tmp_path_factory):
    """Scenario a: the organization's profile turns registry mode on; the catalog's
    user server and Crew's own servers start from it, the model's call to the user
    server reaches the catalog's remote, and an undeclared server is kept out."""
    run = _run(tmp_path_factory, "registry")
    assert run["ok"], run.get("traceback") or run.get("error")
    assert "shutdown_error" not in run, run["shutdown_error"]
    assert run["catalog_fetches"] > 0, "the engine never fetched the registry catalog"
    assert run["servers_ready"], (
        "a catalog server never answered tools/list or e2e-reg was never reported ready",
        run.get("mcp_report"),
    )
    expected = sorted([scenario_registry.SERVER, *scenario_registry.CREW_SERVERS])
    assert run["registry_servers_reached"] == expected, run["registry_servers_reached"]
    assert run["registry_tool_in_catalogue"], "the engine listed no catalog tool to the model"
    assert run["registry_tool_called"], run["operations"]
    assert run["registry_reply_in_history"], "the tool result did not come back to the model"
    assert not run["registry_session_token_sent"], "a catalog server got Crew's session token"
    assert not run["rogue_started"], "the server the catalog does not list was started"
    assert not run["rogue_in_catalogue"], "the unlisted server's tools reached the model"
    assert run["mcp_registry_dropped"] == [scenario_registry.ROGUE], run["mcp_registry_dropped"]
    assert run["node_guard_loaded"] > 0, "the Node guard never loaded in the engine"
    assert run["placeholder_bearer_everywhere"], "a call was signed with something else"
    assert run["stop_reason"] == "end_turn", run
    assert run["net_node"] == [] and run["net_py"] == [], (run["net_node"], run["net_py"])
    assert run["unexpected"] == [], run["unexpected"]


@pytest.mark.real_adapter
def test_two_chats_a_remote_server_asks_at_once_each_see_their_own_question(tmp_path_factory):
    """Scenario e: two chats share one engine and call one remote server that keeps no
    session. It asks both at once; each chat sees its own question and its answer
    reaches its own tool call."""
    run = _run(tmp_path_factory, "question")
    chats = scenario_question.CHATS
    assert run["ok"], run.get("traceback") or run.get("error")
    assert run["servers_ready"], "the engine never reported the remote server ready in both chats"
    assert run["questions_shown"] == {c: [scenario_question.question(c)] for c in chats}, run
    assert run["answer_heard"] == dict.fromkeys(chats, True), run["answer_heard"]
    assert run["ask_handshakes"] == len(chats), run["ask_handshakes"]
    assert "shutdown_error" not in run, run["shutdown_error"]
    assert run["net_node"] == [] and run["net_py"] == [], (run["net_node"], run["net_py"])
    assert run["unexpected"] == [], run["unexpected"]
