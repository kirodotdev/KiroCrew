"""The spawn audit's benign-spawn rows for the agent harnesses.

These spawns start or probe the agent harnesses and their runtime: the ACP clients'
process-tree reads, each harness's version and routing probe, the kiro-cli probes and
the bundled engine's tools. ``spawn_audit_helpers.BENIGN_PACKAGE_SPAWNS`` is the union
of this table, the desktop table in ``spawn_audit_desktop_spawns.py`` and the rest of
the package's rows. A row is keyed by ``<relpath>::<enclosing function>``, and a
comment above a row or a run of rows justifies them; the rule for adding one is the
comment above ``BENIGN_SPAWNS`` in ``test_spawn_audit.py``.
"""

from __future__ import annotations

BENIGN_AGENT_SPAWNS: frozenset[str] = frozenset(
    {
        # Four pre-existing spawns in ``acp/client.py`` and
        # ``acp/runtime_process_tree.py`` that the scan could not see until receivers
        # were derived from each file's imports (``acp/client.py`` binds the module
        # as ``subprocess_mod``). None is
        # agent-influenced and each is a fixed argv with a bounded timeout and no
        # shell: ``mise which <tool>`` where the tool is a module-level binary-name
        # constant; ``pgrep -P <pid>``, ``ps -o lstart= -p <pid>`` and
        # ``ps -o comm= -p <pid>``, all against a pid this core is already managing,
        # with ``ps`` resolved through ``platform_compat.trusted_system_bin`` rather
        # than PATH. They are listed rather than routed for the same reason the rest
        # of this group is: they are how process management and toolchain discovery
        # observe the machine, and the sandbox they would route through is a thing
        # they run underneath.
        "acp/client.py::_mise_which",
        "acp/runtime_process_tree.py::_direct_children",
        "acp/runtime_process_tree.py::_get_start_time",
        "acp/runtime_process_tree.py::_read_basename",
        # The opencode 2.x MCP launcher's Windows start, where ``os.execve`` with an
        # environment crashes CPython. Its argv and environment are the ones the POSIX
        # path hands ``os.execve``: read from the owner-only stamp this core wrote from
        # its own projected stdio server list (``acp/harness/opencode_v2.py``), never
        # from a turn. A batch-file head runs as the ``cmd.exe`` line
        # ``deploy.engine.aws_spawn_command`` writes from that argv. The launcher
        # already runs inside the harness's sandboxed process tree, so the child keeps
        # that confinement, as the exec'd image does.
        "opencode_mcp_launch.py::_run_child",
        # The opencode routing read-back children. ONE fixed argv each -- the
        # resolved harness binary plus the literal words in
        # ``_OPENCODE_CONFIG_READBACK_ARGS`` (``debug config``) on 1.x, or one of
        # ``_OPENCODE_V2_READBACKS`` (``debug agents --standalone``, ``debug config
        # --standalone``) on 2.x -- with no shell, a 30s timeout, and a cwd that is
        # the session work dir rather than anything the agent names in a turn. The
        # only variable input is the child's ``OPENCODE_CONFIG_CONTENT``, which this
        # core composes from its own permission-setting table (see
        # ``acp/harness/opencode.py::_opencode_routing_config`` and
        # ``acp/harness/opencode_v2.py``); the agent supplies nothing to it.
        # Stdout is read and nothing else: the JSON document is judged for the
        # harness's resolved permission rules, which decide whether the session may
        # start at all.
        #
        # It is SANDBOX-WRAPPED before it is spawned: the caller runs the floor
        # check first, then hands this function an argv already through
        # ``wrap_argv_async`` with the same ``extra_hidden_dirs`` credential mask the
        # session spawn gets. That matters because the child is the harness's own
        # binary resolving config out of the work dir, which can load a project's
        # plugins -- unwrapped, it would read the credential homes the mask exists to
        # deny it. It is listed here rather than routed through
        # ``sandboxed_spawn_argv`` because that wrapper is for agent-INFLUENCED argv,
        # and nothing about this one comes from a turn.
        # Called from a worker thread, never the event loop --
        # ``test_the_routing_read_back_runs_off_the_event_loop`` in
        # ``test/test_acp_opencode_backend.py`` pins that.
        "acp/harness/opencode.py::_run_opencode_readback",
        # The opencode version gate's probe. ONE fixed argv -- the resolved
        # harness binary plus the literal words in ``_OPENCODE_VERSION_ARGS``
        # (``--version``) -- no shell, a 15s timeout, and a cwd that is the session
        # work dir rather than anything the agent names in a turn; the agent
        # supplies nothing to it, and stdout is read for the major version alone.
        # SANDBOX-WRAPPED before it is spawned, exactly like the routing read-back
        # above: the caller (``_opencode_version_refusal``) hands it an argv already
        # through ``wrap_argv_async`` with the same ``extra_hidden_dirs`` credential
        # mask, and reclaims the launcher artifact on every path. Listed rather than
        # routed for the same reason the read-back is: ``sandboxed_spawn_argv`` is
        # for agent-INFLUENCED argv, and nothing about this one comes from a turn.
        # Called from a worker thread, never the event loop --
        # ``test_the_version_child_is_wrapped_like_the_read_back`` in
        # ``test/test_acp_opencode_backend.py`` pins that.
        "acp/harness/opencode.py::_opencode_reported_major",
        # MiMo Code's routing read-back and version probe: the same two shapes as
        # the opencode pair above, in MiMo Code's own launch module. ONE fixed argv
        # each -- the resolved ``mimo`` binary plus the literal words in
        # ``_MIMOCODE_CONFIG_READBACK_ARGS`` (``debug config``) or ``_MIMOCODE_VERSION_ARGS``
        # (``--version``) -- no shell, a 30s / 15s timeout, and the session work dir
        # as cwd. The read-back's only variable input is the child's
        # ``MIMOCODE_CONFIG_CONTENT``, composed by ``_mimocode_routing_config`` from this
        # core's permission-setting table; the probe carries no seed. Both children
        # get this harness's strip and pin of ``MIMOCODE_*`` variables, and the
        # read-back refuses before spawning when a refused variable is set. Both are
        # SANDBOX-WRAPPED by their callers through ``wrap_argv_async`` with the
        # session's credential mask, and both run on a worker thread --
        # ``test_the_read_back_and_the_version_probe_run_wrapped_and_off_the_loop``
        # in ``test/test_acp_mimocode_backend.py`` pins that.
        "acp/harness/mimocode.py::_verify_mimocode_routing",
        "acp/harness/mimocode.py::_mimocode_reported_version",
        # The pi gate read-back, the same shape as the opencode one above. ONE fixed
        # argv -- Kiro Crew's own gate launcher (a file this core wrote into the
        # sandbox run directory, execing the resolved ``pi`` binary) plus the three
        # literal words in ``_PI_RPC_ARGS`` (``--mode rpc --no-themes``, what the
        # adapter itself passes) -- no shell, a 30s timeout, and a cwd that is the
        # session work dir. The only input written to the child is
        # ``_PI_READBACK_REQUEST``, a constant ``get_commands`` frame on stdin; the
        # agent supplies nothing to it. Stdout is read for one response, whose
        # command list decides whether the session may start at all.
        #
        # SANDBOX-WRAPPED before it is spawned, by the same caller pattern: the
        # floor check runs first and the argv arrives through ``wrap_argv_async``
        # with the same credential mask the session spawn gets, because the child
        # is the agent itself loading extensions out of the operator's own
        # directories. Called from a worker thread, never the event loop --
        # ``test/test_acp_pi_backend_spawn.py`` pins that.
        "acp/harness/pi.py::_verify_pi_gate",
        # pi's Node-engine probe, the same shape as the opencode version probe
        # above. ONE fixed argv -- a ``node`` executable found on the session's
        # PATH, beside the resolved ``pi`` or in pi's npm prefix, plus the literal
        # ``--version`` -- no shell, a 10s timeout, stdin closed, an environment of
        # only ``PATH`` and ``HOME``, and a cwd that is the session work dir; the
        # agent supplies nothing to it in a turn, and stdout is read for a version
        # alone. SANDBOX-WRAPPED for the life of the child by the caller's wrap
        # (``acp/harness/pi.py::_pi_probe_wrap``: ``wrap_argv`` with the session's
        # credential mask, run after the floor check, launcher reclaimed on exit),
        # because a version-manager shim reads config from that work dir. Called
        # from a worker thread, never the event loop --
        # ``test/test_acp_pi_node_guard.py`` pins the wrap, the order and the thread.
        "acp/harness/pi_node.py::_node_version",
        # The codex host-binary version probe, the same shape as the opencode
        # version probe above. ONE fixed argv -- the host ``codex`` the harness
        # resolved (mise, then the augmented PATH) plus the literal ``--version``
        # -- no shell, a 10s timeout, stdin closed, an environment of only ``PATH``
        # and ``HOME`` (plus, on Windows, the fixed start-up variables a process
        # needs to start), and a cwd that is the session work dir; the agent
        # supplies nothing to it in a turn, and stdout is read for a version alone.
        # SANDBOX-WRAPPED before it is spawned: the caller
        # (``acp/harness/codex.py::_host_codex_version``) hands it an argv already
        # through ``wrap_argv_async`` with the session's credential mask, after the
        # floor check in ``resolve_spawn_masks``, and reclaims the launcher on every
        # path. The child runs in its own process group, killed and reaped on
        # timeout. Called from a worker thread, never the event loop --
        # ``test/test_codex_host_binary.py`` (``TestVersionProbeIsSandboxed``,
        # ``TestVersionChild``) pins the wrap and the reaping.
        "acp/harness/codex.py::_codex_version_child",
        # The DeepSeek Harness gate read-back, the same shape as the pi one above:
        # the argv is the SESSION'S own argv already wrapped by ``wrap_argv_async``
        # before it reaches this function, so the sandbox and credential mask are
        # applied by the caller rather than here. Nothing in it is agent-influenced
        # -- the harness binary comes from its ``ACP_BACKEND_LAUNCH`` row, the sealed
        # plugin and its patch from the owner-only gate-artifact directory, and the
        # marker path from the probe's OWN private scratch window (allocated by the
        # adapter, passed as ``extra_private_dirs``, removed in its ``finally``) -- the
        # one argument the child writes, and it lands nowhere the child could plant
        # something a later session loads. stdin is a pipe that carries nothing and
        # is closed once the plugin publishes its marker (EOF is the profile's own
        # shutdown). The env adds only the operator's configured key NAMES under
        # canary values, never the key. Called from a worker thread, never the
        # event loop.
        "acp/harness/deepseek.py::_verify_deepseek_gate",
        # The Strands gate read-back, the same shape as the pi and DeepSeek ones above:
        # the argv is the SESSION'S own argv already wrapped by ``wrap_argv_async`` in
        # ``StrandsLaunch._prove_gate`` before it reaches this function, so the sandbox
        # and credential mask are applied by the caller. Nothing in it is
        # agent-influenced -- the ``strands`` binary from its ``ACP_BACKEND_LAUNCH``
        # row, the sealed gate module from the owner-only gate-artifact directory, and
        # the marker path from the probe's OWN private scratch window. stdin carries
        # two fixed requests (``initialize``, ``session/new``) and is closed once the
        # marker exists; a ``finally`` kills and reaps the probe on every exit path.
        # The env adds the configured key NAMES under canary values through the
        # one-time key file, never a key. Called from a worker thread, never the
        # event loop.
        "acp/harness/strands.py::_verify_strands_gate",
        # The Strands gate module's child-environment probe. It runs INSIDE the
        # Strands CLI's Python worker -- itself the sandboxed, credential-masked child
        # Kiro Crew spawned -- and never in the gateway. ONE fixed argv:
        # ``sys.executable -c <constant probe source> <the withheld NAMES>``, through
        # the local sandbox's own ``_stream_process`` (the path the agent's shell
        # commands take, which is exactly what it proves), to report which names a
        # child still sees. No agent value reaches it; it runs once at load, before
        # any tool call.
        "agent_sdk/gate_extensions/strands/kiro_crew_strands_gate.py::in_thread",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run``, which
        # here only drives ``kiro_prerequisite_process._run_process`` -- the
        # sandbox-routed probe runner listed below -- and that runner makes the spawn.
        "agent_sdk/drivers/acp.py::_sandboxed_acp_help",
        # Same pattern for the pinned kiro-cli's own fixed-argv probes (``--version``,
        # ``acp --help``, ``chat --help``): the ``asyncio.run`` drives
        # ``kiro_prerequisite._run_process``, which sandboxes, supervises and bounds
        # the child; on a running loop the same call runs in one worker thread. No
        # process is created here.
        "kiro_cli.py::_sandboxed_probe",
        # Same pattern again, for a kiro-cli found only through ``PATH``: one fixed
        # ``--version`` argv, and the ``asyncio.run`` drives
        # ``kiro_prerequisite._run_process`` in strict mode with
        # ``require_crew_sandbox``, so the file an agent may have planted is run
        # inside Kiro Crew's own sandbox or not at all. No process is created here.
        "kiro_cli_path_probe.py::_sandboxed_version",
        # The single-pid RSS read on macOS when libproc gives no footprint: one
        # fixed argv (`ps -o rss= -p <pid>`) against a pid this core already manages,
        # `ps` resolved through platform_compat.trusted_system_bin, a 2s timeout and
        # no shell. Nothing here is agent-influenced.
        "acp/runtime_process_tree.py::_get_rss_mb",
        # _get_rss_tree_mb is deliberately NOT listed: its own spawn moved into
        # _ps_process_table below, so an entry for it would be stale and would
        # mask a future regression that put a spawn back inline.
        #
        # Whole-machine process-table snapshot behind _get_rss_tree_mb's macOS
        # branch, extracted so N pids share ONE walk. Same trust profile as
        # _get_rss_mb above: one fixed argv (`ps -Ao pid=,ppid=,rss=`) with a 2s
        # timeout, no shell, no cwd, and no arguments at all; nothing here is
        # agent-influenced, and the binary is resolved through
        # platform_compat.trusted_system_bin (a vetted absolute path), not PATH.
        "acp/runtime_process_tree.py::_ps_process_table",
        # The KAS engine installer (`kirocrew kas install`, operator terminal, outside
        # the sandbox). `_open_tar` runs the host's `zstd -d -c` on an archive whose
        # name the manifest validated as a bare object name and whose bytes were
        # sha256-pinned before extraction; `_probe_node` runs the just-extracted Node
        # with `--version` from the gateway-owned staging directory. No agent input
        # reaches either argv. `_run_tool` runs `lipo -create`/`lipo -archs` for
        # `make_universal_node`, called only by packaging/build-desktop.sh at build
        # time: the paths are the installed Node and the other arch's sha256-pinned
        # Node, both under the build's own staging root. `_store_source_one_byte` runs
        # the same probed Node with `--check` on a temp file it wrote in the staging
        # tree, from a pinned-sha256 source.
        "acp/kas_bundle.py::_open_tar",
        "acp/kas_bundle.py::_probe_node",
        "acp/kas_bundle.py::_run_tool",
        "acp/kas_bundle.py::_store_source_one_byte",
    }
)
