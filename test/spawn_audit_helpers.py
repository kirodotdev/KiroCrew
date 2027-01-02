"""The spawn audit's benign-spawn rows for spawns outside ``apps/builtins/``.

``test_spawn_audit.py`` checks the unrouted spawns in ``src/kiro_crew`` against
``BENIGN_SPAWNS``, the union of ``BENIGN_PACKAGE_SPAWNS`` here and ``BENIGN_APP_SPAWNS``
in ``spawn_audit_app_spawns.py``. ``BENIGN_PACKAGE_SPAWNS`` joins three tables: the
desktop rows (computer use, speech and voice) in ``spawn_audit_desktop_spawns.py``, the
agent harness rows in ``spawn_audit_agent_spawns.py``, and every other package row in
``BENIGN_OTHER_SPAWNS`` below. A row is keyed by ``<relpath>::<enclosing function>``,
and a comment above a row or a run of rows justifies them; the rule for adding one is
the comment above ``BENIGN_SPAWNS`` in ``test_spawn_audit.py``.
"""

from __future__ import annotations

from spawn_audit_agent_spawns import BENIGN_AGENT_SPAWNS
from spawn_audit_desktop_spawns import BENIGN_DESKTOP_SPAWNS

BENIGN_OTHER_SPAWNS: frozenset[str] = frozenset(
    {
        # boxd lifecycle: resolved operator CLI, fixed machine verbs, validated
        # generated names, saved snapshot/CPU and retention duration; no shell or
        # agent cwd, stdin DEVNULL. Needs the host login.
        "boxd_session/cli.py::_run",
        # asyncio.run drives the terminal bridge in-process, not a child spawn.
        "sprites_session/terminal.py::main",
        # asyncio.run drives the app backend exit sweep in-process on the force
        # exit's thread; the stops it waits for are stop_app_backend signals.
        "apps/hooks_integration.py::stop_spawned_backends_blocking",
        # Coder lifecycle: resolved operator CLI, fixed verbs, saved template/preset
        # and validated generated names; cwd the data home, stdin DEVNULL, no shell.
        "coder/client.py::_run",
        # Channel server: the argv is `channel_servers.servers.<name>.command` from
        # config.json, which the operator writes and the agent cannot (a READONLY
        # leaf). No shell, stdin DEVNULL, env built from that same entry.
        "channel_host/host.py::_start",
        # App snapshot: this interpreter, -P, a fixed program, and the staging folders and
        # component list the gateway picks; cwd is its private scratch folder, stdin DEVNULL,
        # no shell. The app names nothing and only gets the redacted copy made afterwards.
        "apps/host_exports_sdk.py::_snapshot_apart",
        # Embedding child: this interpreter, -P, a fixed module and the gateway's
        # own pid and creation token; requests travel on its pipes as data, never
        # as argv. No agent input reaches the spawn.
        "embeddings_child.py::spawn",
        # Memory graph layout build: this interpreter, -P, the fixed module
        # `kiro_crew.memory_graph_build_child build`, the store database, a work file
        # (pid + random part) and the gateway's pid and creation token, all derived
        # by the gateway (`memory_graph_service._start_build`). stdin is a pipe the gateway writes,
        # carrying nothing (off Windows its end-of-file ends the child); stdout and
        # stderr are DEVNULL. No agent or model text reaches argv, env or cwd.
        "memory_graph_layout.py::spawn_rebuild",
        # `kirocrew eval run --suite tasks` (rfc-builtin-eval.md §3-§5). Every argv
        # below is built by the runner from fixed strings, the suite's case files
        # and paths the runner created; none comes from the agent or the model.
        # The case's `build.sh`, run on a fresh empty directory before any agent.
        "eval/tasks.py::build_repo",
        # A followup's `prepare` script from the case directory, run as `sh <script>
        # <stage>` on a fresh directory the runner made, never the agent's repo: its
        # files are then placed in the repo with no link followed (`_place_file`).
        "eval/tasks.py::_prepare_round",
        # `git add/commit` in a repo `build_repo` just made, for the
        # no-model `--check` gate only; no agent has touched that repo.
        "eval/tasks.py::apply_reference",
        # `git -c core.hooksPath=/dev/null --git-dir <origin> fetch <repo> trunk:trunk`:
        # fixed argv and two paths the runner created. It runs in the runner's own
        # bare origin with hooks off, so no remote, push URL or hook the agent set in
        # the repo decides where the branch goes; the agent's commits are only read
        # as data, the same objects the hidden check (`_run_check`) then imports.
        "eval/tasks.py::sync_task_branch",
        # Read-only git on the runner's own bare origin after a run (`rev-parse`,
        # `log -1 --format=%ct`, `show --stat`, `read-tree` into a throwaway index,
        # `status --short` with the repo only as `--work-tree`): fixed verbs, refs and
        # paths the runner created, hooks and fsmonitor off, stdin DEVNULL, a time
        # limit. The agent's `.git` config is never read, so no command it names runs.
        "eval/tasks.py::_origin_git",
        # This package's own gateway (`python -P -m kiro_crew gateway --port auto
        # --no-open --no-tunnel`) in the run's fresh data home; it sandboxes the
        # agents it spawns itself.
        "eval/tasks.py::start_gateway",
        # The harness under test: `kirocrew chat --headless` (this package) or
        # the operator's `claude` binary, with flags fixed in eval/arms.py and the
        # case's seed as data. The agent runs INSIDE that harness: Crew confines
        # it with its own strict sandbox; Claude Code's containment is the
        # dedicated eval OS user the preflight requires (RFC §4.1, §4.2, §11).
        "eval/tasks.py::drive_arm",
        # `--use-operator-credentials` preflight (RFC §4.3): `kiro-cli whoami` or
        # `claude -p "say ok"`, fixed argv, the operator's own env by their explicit
        # choice, stdin DEVNULL, a time limit. Runs before any case or agent exists.
        "eval/arms.py::_probe",
        # The case's hidden check (`python <suite>/hidden/check.py <origin>`).
        # Not routed on purpose: the check's child process imports the code the
        # agent pushed, by design, so a strict-sandbox route is a recorded
        # follow-up (RFC §14.1). Containment today is the dedicated eval OS user
        # with no credentials that preflight enforces, a scrubbed env (PATH and
        # locale only), a time limit, and deletion of the run directory after.
        "eval/tasks.py::_run_check",
        # Consolidation write child: this interpreter, -P, a fixed module and the
        # gateway's own pid and creation token; jobs travel on its pipes as data,
        # never as argv. No agent input reaches the spawn.
        "consolidation_write_child.py::_spawn",
        # Pin scan child: this interpreter, -P, a fixed module and a fixed scan kind;
        # the reply is one JSON line on stdout. No agent input reaches the spawn.
        "sandbox_pin_scan_child.py::scan_in_child",
        # Slot backfill child: this interpreter, -P, a fixed module; the home, slot and
        # folds travel on stdin as one JSON object, never as argv. No agent input
        # reaches the spawn.
        "crew_log/slot_backfill_child.py::backfill_group",
        # Recall pool child (both pools spawn through it): this interpreter, -P, a
        # fixed module and the gateway's own pid and creation token; jobs travel on its pipes as data, never as argv. No agent input
        # reaches the spawn.
        "recall_pool.py::spawn_child",
        # Page-cache read-ahead child: this interpreter, -I -c with a fixed program;
        # argv is a chunk size and the gateway's own database paths. stdio DEVNULL,
        # no shell or cwd. A child so closing its descriptors keeps our SQLite locks.
        "page_cache.py::_read_through",
        # Gateway transport: argv from the resolved CLI, saved deployment and
        # validated workspace; the shell text is a quoted GUEST command and payloads
        # ride stdin. Host credential isolation would prevent coder login.
        "coder/remote_worker.py::run_collect",
        # The fixed coder ssh attach argv plus a numeric port; stdin is framed bytes.
        "remote_session/client.py::dial",
        # asyncio.run drives the desktop update's feed read and download in-process;
        # it is not a child spawn (the helper it hands off to is audited apart).
        "cli_desktop_update.py::apply_after_stop",
        "cli_desktop_update.py::update_desktop_install",
        # asyncio.run drives the owner's `security ssh-ports` keystone write in-process;
        # it is not a child spawn.
        "cli_security_ssh_ports.py::_write",
        # asyncio.run drives the CLI loop in-process; it is not a child spawn.
        "remote_session/client.py::main",
        "remote_session/worker.py::main",
        # Guest-script rule, per execution function: these stdlib-only files run
        # inside the remote workspace, never on the gateway, so the guest is the
        # isolation boundary and the gateway sandbox is unavailable.
        "remote_session/worker.py::run",
        "remote_session/workspace_tools.py::run_command",
        "remote_session/workspace_tools.py::_run_grouped",
        # Windows only: taskkill /T from the system directory on a read the
        # guest itself started, so a deadline leaves no orphaned git.exe.
        "remote_session/workspace_tools.py::_stop_tree",
        # Gateway credential reads: the callers supply fixed CLI verbs and a
        # host from HOSTS, not guest argv. Git helper discovery uses trusted git,
        # its install cwd, a discovery ceiling and a scrubbed GIT_* environment;
        # the operator's global helpers remain available. No local shell parses
        # guest input. Host logins must remain visible to these credential CLIs.
        "remote_session/git_gateway.py::_run_quiet",
        # Gateway readiness uses fixed auth-status argv for a HOSTS entry, with
        # all three streams discarded. It reads no credential or guest cwd.
        "remote_session/git_gateway.py::login_status",
        # Connected computers (local machine). asyncio.run drives the CLI's one
        # revoke pass and the desktop host's stdio loop in-process; neither spawns.
        "connected_computers/cli.py::_tell_remotes",
        "connected_computers/desktop_host.py::run_desktop_host",
        # The connector's tool servers. The argv is chosen on THIS computer: this
        # interpreter, -I, the installed workspace_tools.py and the root the user
        # picked in native consent, or an MCP server's command/args/env as the
        # grant snapshotted it at consent. The remote gateway only names a kind,
        # which selects among those entries; it supplies no path, argv, env or cwd,
        # and agent input reaches the child only as MCP frames on its pipes. Each
        # child already runs under confinement.wrap_off_loop (bwrap on the granted
        # root, env built from nothing), which self_test proves holds;
        # the gateway's own sandbox wrapper would replace that fence, not add one.
        "connected_computers/connector.py::_spawn",
        # That self-test's probe: this interpreter, -I -c with a fixed program; its
        # argv tail is the JSON of witnesses this check created, cwd the granted
        # root. stdin DEVNULL, no shell. Confined by the plan on the second run.
        "connected_computers/confinement.py::_run_probe",
        # OS keyring for the local grant key: secret-tool resolved from fixed system
        # folders, with fixed verbs and a hashed account id; the key travels on
        # stdin, never argv. No shell, no agent input.
        "connected_computers/protected_store.py::_run",
        # The spawn primitive for three fixed-argv kiro-cli one-shots
        # (`chat --list-models`, `whoami`, the `/usage` scrape). Every caller has
        # already wrapped the argv with sandbox.wrap_argv and cgroup_scope_argv
        # before handing it over; this function only prefixes the immutable
        # process-group supervisor and spawns through create_subprocess_limited
        # in a new session. Nothing agent-influenced reaches the argv here.
        "kiro_prerequisite_process.py::spawn_supervised_oneshot",
        # The spawn primitive for a tree its starter owns (``supervised_tree``): it only
        # puts the immutable process-group supervisor, in control mode, in front of the
        # caller's argv, with the caller's whole environment and no shell. Its name is
        # in the audit's bare-name list, so every caller is a spawn site of its own,
        # routed or allowlisted there.
        "supervised_tree.py::spawn_supervised",
        # The Windows off-loop one-shot for provider CLI reads. Its only caller,
        # dashboard/source_providers/runner.py::_run_provider, has already
        # OS-isolated and env-scrubbed the argv (through its own routed sandbox
        # spawn-prep) before handing it over; this function only adds the
        # resource-limit shim via popen_limited and drains the bounded spawn on a
        # worker thread so CreateProcess leaves the gateway loop. Same pre-wrapped
        # rationale as spawn_supervised_oneshot above.
        "dashboard/source_providers/runner.py::_oneshot_drain_limited",
        # The sandbox's own pre-spawn gather of the gateway checkout's git control
        # files: ``git config --file <f> --path --show-origin -z
        # --get-regexp <fixed keys>``, one file per read. The binary is the host's git and the argv is
        # fixed; the only paths are the checkout's own config files and the include
        # files they name. Listing config executes nothing a config names, GIT_DIR /
        # GIT_COMMON_DIR are pinned (no repository discovery, no ``commondir``), and
        # system and global config are off. It runs in the gateway BEFORE the sandbox
        # exists, to decide what to seal, so it cannot route through it.
        "sandbox_git_control.py::_config_closure",
        # The subprocess-pool child interpreter: ONE fixed argv, ``sys.executable -I -S
        # -c <leaf source>``, where the source is the text of a module-relative
        # constant script (the sensitive-path resolver's
        # ``security/_child_realpath.py``; tests pass their own stub) captured when
        # the executor module loads, so a later edit to the file reaches no respawn.
        # No agent value reaches the command, the args or the cwd -- the
        # path to resolve travels over stdin as a length-prefixed frame, never as an
        # argument, and no shell is involved. It is listed rather than routed because
        # this child exists to ``lstat``/``readlink`` the very paths the
        # sensitive-path gate is checking, sensitive ones included: under the agent
        # sandbox it would be denied exactly those reads, and a resolver answering
        # "cannot resolve" where the true answer is a credential symlink's target
        # would weaken the gate rather than harden it. ``-I`` drops ``PYTHONPATH``
        # and the working directory ``-c`` would add from ``sys.path`` so nothing can
        # be planted in front of the child's imports; the cwd is inherited
        # deliberately, so a path resolves in the child to what it resolves to in the
        # parent.
        "subprocess_pool/executor.py::_spawn",
        # The PDF extractor child: ONE fixed argv, ``sys.executable -P -m
        # kiro_crew.pdf_extract_child --max-chars=N --max-pages=M`` with both
        # numbers module constants of the two callers (file-grep, knowledge
        # ingest). The untrusted input -- the document -- travels on stdin, never
        # on argv, cwd or env, and the env is ``scrub_env()``. It is spawned
        # through ``popen_limited`` under ``RLIMIT_PROFILE_EXTRACTOR``, whose
        # fixed ``RLIMIT_AS`` is the containment this spawn exists to add:
        # ``pdfplumber`` commits a page's whole character list before any caller
        # can measure it, so the memory bound has to sit one process down.
        "pdf_extract.py::extract_pdf_segments",
        # The Office parser child, under the same terms: ONE fixed argv (``-P -m
        # kiro_crew.office_extract_child --max-rss=N``, N a module constant), the
        # document on stdin only, ``scrub_env()``, and ``popen_limited`` under
        # ``RLIMIT_PROFILE_EXTRACTOR``. A process is what lets a parse be stopped.
        "office_extract.py::_spawn",
        # ``asyncio.run`` driving the async consent gate — matched because the
        # detector's receiver set covers asyncio.* and attr set covers .run,
        # but this is an event-loop entrypoint, not a subprocess primitive.
        # The one subprocess it transitively reaches is the STS identity probe
        # in cloud/aws.run_aws: fixed argv (aws sts get-caller-identity) with
        # profile/region from operator-typed source config, never from agent
        # output, and the probe result only ever REFUSES the retrieval.
        "knowledge/connectors/bedrock_kb.py::_consent_allows",
        # The shadow-venv update engine's one spawn seam. Nothing it runs is
        # agent-influenced, and none of it can route through sandboxed_spawn_argv,
        # because the engine's whole job is to build the NEXT gateway install
        # outside the agent sandbox. _spawn_build_child runs, in its own session
        # (inside the gateway with the trusted-PATH scrubbed environment, under
        # `kirocrew update` with the operator's own shell environment; interpreter
        # children run -I either way): the openssl binary
        # resolved via trusted_system_bin (never PATH), which reads the pinned key
        # on stdin and the key and signature over anonymous pipe FDs (no file is
        # staged by name; the Windows fallback opens each one
        # O_CREAT|O_EXCL|O_NOFOLLOW), `sys.executable -I -m venv <tree>`, the shadow
        # interpreter's `-I -m pip` refresh, install and `pip check`, and the `-I`
        # import probe. The tree name is composed from the SIGNED manifest's
        # validated version string and the wheel path from the same workdir. The
        # update flow is reachable only from the CLI on the operator's terminal,
        # the gateway's approve endpoint behind the OQ7 host-local step-up, and the
        # gateway's own update coordinator (auto_update or a policy floor, against
        # the check's own verdict) — the agent's own bash path is closed by the
        # self-update denied rule.
        "platform/wheel_engine_build_child.py::_spawn_build_child",
        # The userns probe child: ONE fixed argv, `sys.executable -I -S -c <shim>`,
        # no shell, no cwd, stdin/stdout are the two handshake pipes. Nothing is
        # agent-influenced -- the shim is a module-level string constant and takes
        # no arguments. It CANNOT route through sandboxed_spawn_argv: this probe is
        # what decides whether that sandbox exists at all, so routing it would be
        # circular (wrap_argv consults the verdict this child is producing). The
        # child does two unshare() calls against its own fresh process and exits;
        # it executes nothing else (the shim dlopens the already-loaded libc
        # rather than letting ctypes.util.find_library exec ldconfig/gcc).
        "sandbox_probe.py::_probe_unshare_via_spawn",
        # (_bootstrap.py::_self_heal removed — the console-entry self-heal now
        # delegates its install to dep_sync.sync_or_reinstall, so the spawn lives
        # at that key below and an entry here would be stale.)
        # Diagnostics support-bundle version probe: fixed argv
        # ``[<kiro-cli>, "--version"]`` with a 5s timeout, no shell, no cwd, and
        # no agent-influenced args — it only stamps the collected kiro-cli
        # version into versions.txt. The binary is the absolute path
        # ``kiro_cli.pin_kiro_cli`` returns from the known install directories
        # with the inherited PATH excluded (no pin, no spawn), so nothing an
        # agent can write to names the executable; a resource ceiling / sandbox
        # adds nothing to a `--version` call.
        "diagnostics.py::_kiro_cli_version",
        # The Windows agent launcher's proof run: fixed argv ``[<staged
        # kirocrew.exe>, "--version"]`` with a 60s timeout, no shell, stdin
        # DEVNULL, output to a temporary file, not a pipe. The gateway wrote the
        # staged launcher itself a moment before, under a random name in the crew
        # home's ``kirocrew-bin`` (write-protected at the file-edit tool; Windows
        # has no OS sandbox), from pip's stub in this interpreter's prefix;
        # nothing an agent sets names the executable or an argument, and stdout
        # is only compared with this install's version line.
        "env_own_kirocrew.py::_prints_this_version",
        # Tailnet origin derivation + forwarded-peer whois (RFC:
        # rfc-tailnet-dashboard-access): one fixed argv — ``["<tailscale>",
        # "status", "--json"]`` or ``["<tailscale>", "whois", "--json",
        # <validated tailnet address>]`` — with a 3s timeout,
        # no shell and no cwd. The binary is resolved from a vetted absolute
        # allowlist (``_CLI_CANDIDATE_PATHS``) and NOT from ``PATH`` — a ``PATH``
        # lookup made the executable itself agent-selectable even though the
        # arguments never were, since ``~/.local/bin`` is both on ``PATH`` and
        # agent-writable. The child also gets ``sandbox.scrub_env()`` rather than
        # the inherited environment. Deliberately NOT routed through
        # ``sandboxed_spawn_argv``: this is a read-only query of the local daemon
        # on the dashboard's startup path, and the module's load-bearing property
        # is that *nothing raises* so the gateway still boots on a host with no
        # Tailscale. Routing it would make dashboard startup depend on sandbox
        # availability, which is exactly the failure that property rules out.
        # The same spawn also serves Shared Crew's daemon query fallback when no
        # LocalAPI socket answers (``tailnet_localapi._run_cli`` calls it with
        # ``["<tailscale>", "status", "--json", "--peers=false"]`` or a whois of
        # the connecting socket's own peer, binary from ``cli_candidates``), so
        # there is one spawn site for both daemon readers.
        "dashboard/tailnet.py::run_cli_json",
        # Tailnet publish/withdraw (same RFC): three fixed argv shapes —
        # ``serve status --json``, ``serve --bg --https=443 http://127.0.0.1:<port>``
        # and ``serve --https 443 off``. The only interpolated value is the
        # dashboard's own port, read from config and rendered as an int. Same
        # hardening as the read path and for the same reasons: the binary comes
        # from ``_cli_path``'s vetted absolute allowlist and never from ``PATH``,
        # and the child gets ``sandbox.scrub_env()`` instead of the gateway's
        # environment — both shared with ``tailnet.py`` by import rather than
        # copied, so the two cannot drift apart.
        #
        # Deliberately NOT routed through ``sandboxed_spawn_argv``: the whole
        # purpose of the call is to mutate the LOCAL Tailscale daemon's serve
        # configuration through its unix socket, which is precisely the ambient
        # authority a sandbox exists to remove. A routed call would either fail
        # or need the socket handed back in, which is the sandbox in name only.
        # This is an operator-initiated action, gated on the
        # ``capabilities.tailnet_origin`` ceiling at the enforcement call, and
        # never reached from a tool dispatch path.
        "dashboard/tailnet_serve.py::_run",
        # macOS loopback proxy proof: a fixed argv, ``netstat -anv -p tcp``, with the
        # binary resolved by ``platform_compat.trusted_system_bin`` from fixed system
        # directories. Nothing the agent supplies reaches the argv, the cwd or the
        # environment, and the gateway runs it for its own authentication decision
        # on a request, never on behalf of an agent tool call.
        "dashboard/tailnet_proxy_proof_darwin.py::_netstat",
        # PID-reuse guard for app-backend reap and source-stable Browser
        # descendant checks. Only the macOS/other-POSIX arm spawns, and it uses
        # the fixed ``ps -o lstart= -p <pid>`` argv: no shell, the binary comes
        # from ``trusted_system_bin`` rather than PATH, and the sole interpolated
        # value is a pid the gateway itself recorded, rendered through ``str()``.
        # Nothing here is agent-influenced.
        "platform_compat_identity.py::_process_lstart",
        "apps/backend.py::_resolve_nvm_path",
        # py-spy attach for `kirocrew perf sample --pid`: fixed list-argv (no
        # shell=True), binary resolved via shutil.which rather than from input,
        # and every value is either a range-validated int (pid/seconds/rate) or a
        # path passed as a flag VALUE. NOT sandboxed because py-spy's whole job is
        # reading another process's memory (ptrace / task_for_pid) — a sandbox that
        # scrubbed that capability would break the feature it is guarding. Gated
        # behind KIROCREW_DEBUG and reachable only from the CLI.
        "cli_perf.py::_sample_out_of_process",
        # `kirocrew config edit`: the operator's own editor on a copy of config.json.
        # List argv (no shell): `$EDITOR` (default `vi`) from the operator's shell
        # environment, plus the path of a file this command just created in a fresh
        # `mkdtemp` folder. Reached only from that CLI verb. NOT sandbox-routed: the
        # editor is the operator's terminal tool, and the copy it saves sits in the
        # sealed config-provenance folder, which no sandboxed process can write.
        "cli_config.py::_run_editor",
        # `kirocrew app install <git-url>`: the operator's own `git clone` of the
        # URL they typed, and a `git rev-parse HEAD --abbrev-ref HEAD` in the folder
        # it made. Reached only from that CLI verb, never from a tool dispatch
        # path. Fixed list argv (no shell), binary from PATH as the operator's
        # own git; the URL passes the registry's https/ssh transport allowlist
        # with no credentials, query or fragment, the ref and subdirectory are
        # charset-validated, the URL follows `--`, and the destination is a
        # fresh `mkdtemp` folder under the data home. Every spawn carries
        # core.hooksPath=<devnull>, core.fsmonitor=false, an https/ssh-only
        # protocol allowlist, no submodules and an empty template, so nothing
        # the repository supplies runs. NOT sandbox-routed because the feature
        # IS the operator's own git access: the clone needs their SSH agent,
        # ~/.ssh and credential helpers, which the sandbox hides.
        "apps/git_install.py::_run_clone",
        "apps/git_install.py::_cloned_head",
        # Reads the owner's own TLS and credential-helper keys from their global
        # and system git config, for an owner-designated registry transfer only.
        # Fixed list argv (`git config --get <constant key>` and one constant
        # `--get-regexp`), the validated absolute git, a neutral temp cwd, and no
        # repository in scope, so nothing an agent or a repository supplies
        # reaches the spawn. NOT sandbox-routed because it reads the owner's
        # config, which the sandbox hides.
        "apps/registry_pipeline/checkout.py::_config",
        # The SINGLE shared gh spawn chokepoint (github_runner.run_gh), serving
        # the app registry's private fetch (`gh_credential`), an app's
        # `ctx.github_cli` (`github_cli_sdk`), and any future gh caller.
        # A fixed `gh api`-style LIST argv (never shell=True): owner/repo
        # segments are charset-validated (^[A-Za-z0-9._-]+$) plus a github.com
        # host allowlist by parse_github_repo_url before they ever reach the
        # argv; issue numbers are int()-coerced;
        # write bodies travel as JSON stdin (--input -), never argv; jq filters
        # are hardcoded module constants. NOT sandbox-routed because gh needs
        # the host's OWN authenticated session (~/.config/gh + the keychain),
        # which the sandbox would hide, breaking auth. As defense-in-depth
        # WITHIN this benign classification, run_gh refuses a non-absolute
        # argv[0] (binding callers to the validated resolve_gh path, never a
        # shim on the agent-writable front of PATH), passes a MINIMAL env
        # (safe-key base + gh's own auth/network/TLS vars — no AWS/Slack/SSH
        # secrets), and emits an SEL audit event on success/failure/timeout.
        "github_runner.py::run_gh",
        # Fixed `git -C <package root> rev-parse HEAD` / `git diff --quiet HEAD -- <root>`
        # argv (shell=False). The only path is the kiro_crew package directory this
        # process imported, derived from `__file__`; no agent-influenced input reaches
        # it, and it runs once per process (lru_cache) to name the code revision the
        # MCP gateway daemon and its owner compare.
        "code_fingerprint.py::_git_fingerprint",
        # Fixed `git log -1 --format=%ct` argv (shell=False), run against the same
        # `code_fingerprint._PACKAGE_ROOT` the entry above uses, and derived from
        # `__file__` rather than from any request. No agent-influenced input reaches
        # the command, the args or the cwd: `debug_gateway` takes no parameters at
        # all. It answers HEAD's commit time so the route can say whether the running
        # gateway predates the caller's fix, and it is bounded by a 5s timeout with
        # every failure answering None.
        "dashboard/handlers/debug.py::_head_commit_time",
        # dep_sync stands in for `pip install -e .` on a checkout whose console
        # script is locked, and it spawns the same shapes that step did:
        # `<target python> -c <fixed metadata/version probe>` and `<target python>
        # -m pip install <requirements the merged revision declares>`. It spawns no
        # git at all -- it runs after the merge, so it reads the declarations
        # straight from the working tree. The interpreter is the target repo's own
        # venv python (handed down, never resolved from PATH here); the repo comes
        # from the operator-configured checkout, and the requirement specs are read
        # from that checkout's own declarations -- the same ones `pip install -e .`
        # would have read, so this adds no surface the step it replaces did not
        # already have. Routing here would also NEST sandboxes: dep_sync runs as a
        # sync step, which runtime.py::worker already wrapped through
        # sandboxed_spawn_argv, and a filesystem-scoped wrapper around pip would
        # block the venv writes that are the point of the step.
        #
        # sync_or_reinstall spawns the EDITABLE REINSTALL for the same callers, and
        # is allowlisted on the same grounds: it is the identical argv those callers
        # spelled out inline before, with the target read from sys.executable and
        # the repo from the operator-configured checkout. Sandboxing it now would
        # refuse a step every platform has always run unsandboxed.
        #
        # The three interpreter probes (interpreter_version,
        # installed_package_origin, installed_console_script_target) share one
        # fixed-argv helper, _probe_interpreter, which is where their single
        # spawn now lives: `<target python> -I -X utf8 -c <fixed probe>` with a
        # neutral cwd, so the answer describes the venv instead of the caller.
        # The doctor's venv deps check (cli_doctor._venv_deps_ok) routes
        # through the same helper for the same reason: its argv is equally
        # fixed, and an
        # unisolated `python -c` would let a decoy on the caller's
        # PYTHONPATH/CWD answer for the interpreter under test.
        "dep_sync.py::_probe_interpreter",
        # The relaunch probe behind dep_sync.imports_gateway_entry_point:
        # `<python> -X utf8 -c "import kiro_crew.cli, kiro_crew.cli_server"`
        # from `/`, a fixed literal. The interpreter is the one
        # the service manager's own loaded command names, run under that unit's
        # environment, which the supervisor's relaunch would execute anyway; it
        # is unisolated on purpose, because the relaunch is.
        "dep_sync.py::_probe_relaunch_import",
        "dep_sync.py::sync",
        "dep_sync.py::sync_or_reinstall",
        # _git_blob_text is the pre-mutation interpreter-floor gate's one read:
        # `<git> show <ref>:<fixed filename>` (pyproject.toml / setup.cfg) in the
        # operator-configured checkout, so an update can refuse a revision the
        # venv cannot import BEFORE the pull/reset moves the tree to it. Nothing
        # in the argv is agent-influenced: the ref is either the literal `@{u}`
        # or the OID the auto-apply already resolved and is about to reset to,
        # the filenames are fixed, and the git binary is whatever the calling
        # update path already uses for its own pull/reset (the trusted pinned
        # binary on the unattended path).
        "dep_sync.py::_git_blob_text",
        # Browser Mode setup/install path, run only from the dashboard settings
        # save (off the event loop) or the `kirocrew browse setup` CLI. Fixed
        # argv of trusted node-toolchain tools resolved via find_node_tool
        # (npm/npx/node) plus the ``playwright install <engine>`` subcommand,
        # Browser Harness (``browser_harness/``), the agent's one browser
        # driver. Both spawns are fixed argv the AGENT never
        # contributes to, and neither can be sandboxed without defeating it:
        #   * ``install.py::_run`` runs ``<sys.executable> -I -m venv --clear
        #     <prefix>/venv`` (``--without-pip`` when the gateway's pip installs or
        #     the runtime's harness is copied; ``--upgrade --without-pip`` instead
        #     re-points a venv whose base Python is gone),
        #     then ``<sys.executable> -I -m pip --python <prefix>/venv/bin/python
        #     install --require-hashes --no-input --disable-pip-version-check -r
        #     <lock>`` when the gateway's interpreter has pip, else
        #     ``<prefix>/venv/bin/python -I -m pip install ...`` with the same flags,
        #     plus ``-I -c`` module checks of either interpreter.
        #     Every token is a module constant or a path under the data home; the
        #     lock file ships in the package and pins each wheel by sha256; the only
        #     trigger is the owner pressing Install in Settings (the route refuses
        #     internal-secret callers) or the gateway's startup auto-install. When
        #     the user set a pip index, the pip step first runs once with the index
        #     keys the user set (of the five in ``sdk_extras._PIP_INDEX_ENV``) in its
        #     env and ``--only-binary :all:``, then, if that attempt fails, times out
        #     or cannot start, once more exactly as without them. The argv is not
        #     agent-influenced; the first attempt's index is: an agent can write a pip
        #     config file the owner's pip reads (an accepted residual in browser.md's
        #     threat table), and the hash lock still pins every file. The install
        #     needs a package index and writes the read-only prefix, which the
        #     sandbox exists to deny.
        #   * ``supervisor.py::_spawn`` starts three children of the gateway: Kiro's
        #     Chromium (the downloaded binary under the sealed prefix, flags from
        #     ``_CHROMIUM_ARGS``, the profile path under the data home), the Harness
        #     daemon (``<prefix>/bin/python -I daemon_launch.py`` on Linux,
        #     ``-I -m browser_harness.daemon`` elsewhere) and the helper worker
        #     (``<prefix>/bin/python -I helper_worker.py``), each in
        #     the fenced environment ``env.daemon_env`` builds. The agent's browser
        #     ops reach these children only through ``HarnessSupervisor.call``'s
        #     helper allowlist, never through argv; the children must reach the
        #     real browser and the loopback relay, so a sandbox would break them.
        "browser_harness/install.py::_run",
        # ``sdk_extras.py::_lay_down`` (called by ``install_extra``) runs ``<sys.executable> -I -m
        # pip install --target
        # <data home>/extras/<extra>/.<tag>.partial --no-deps --require-hashes
        # --only-binary :all: -r <shipped lock>``. Every token is a module constant, the
        # shipped hash lock or a data-home path. Two callers, both gateway-owned: the
        # owner's Install press (owner + local only) and the background install at
        # gateway start for an enabled, credentialed Feishu channel
        # (``feishu/gateway.py::_schedule_sdk_install``). Scrubbed PYTHON*/PIP_* env, with
        # only the user's own index settings (``_configured_index_env``) passed back on
        # the first attempt; a download failure there retries once against pypi.org.
        # The argv is not agent-influenced; the first attempt's index is: an agent can
        # write a pip config file the owner's pip reads (an accepted residual in
        # browser.md's threat table), and the hash lock still pins every file.
        "sdk_extras.py::_lay_down",
        # ``sdk_extras.py::_pip_config_list`` runs ``<interpreter> -I -m pip config list``
        # (fixed argv, read-only, 15 s timeout, PYTHON* scrubbed) so an installer can
        # find the index the user configured for pip. The interpreter is the one whose
        # pip installs: the gateway's own for ``_lay_down``; for the browser harness
        # installer (``install.py::_pip_install``) the gateway's when it has pip, else
        # the harness venv's under the sealed prefix. Callers are gateway-owned
        # (``_lay_down``'s two, the harness Install press and its startup auto-install);
        # only its index-url/extra-index-url/trusted-host/cert/client-cert lines are
        # used. The argv is not agent-influenced; the config files it reads can be.
        "sdk_extras.py::_pip_config_list",
        "browser_harness/supervisor.py::_spawn",
        # The registry loopback site (Crew's own MCP servers on a KAS session under
        # an MCP registry). `_Bridge.start` runs one session's recorded launch of
        # a Crew control-plane server: only a `KIROCREW_BIN_MCP_SERVERS` name is
        # recorded, only when it carries the session token Crew stamps on the stub
        # entries it wrote for that session (`attach_stub_session_token`), and only
        # for the engine process the kernel names as the caller. The command is the
        # gateway rewriter's stub launch, which the engine would otherwise start
        # itself; the stub then asks gatewayd for the backend, as it does there.
        "dashboard/registry_loopback_site.py::start",
        # The offline run of an authored dashboard page (``dashboard_verify``). The argv
        # is fixed: a system Python and a browser path, each from a fixed list of system
        # locations and each past the strict provider-executable check (root-owned, not a
        # link, not writable by this account, so nothing the agent can write is ever
        # run), a launcher stub that moves the DevTools pipe onto descriptors 3 and 4,
        # and flags that are constants of ours plus a throwaway profile directory we
        # created. The page is DATA sent over the pipe; it reaches no flag, path or
        # environment variable.
        # Not routed through the sandbox chokepoint, on purpose: Chromium's own sandbox
        # is the containment and it must create namespaces, which the chokepoint's mount
        # namespace would deny; the process runs on a scrubbed environment, with every
        # request but the page refused, no listening port, and its process group killed
        # at the end.
        "dashboard_verify.py::_spawn",
        "cli_knowledge.py::_consolidate_cmd",
        "cli_gateway_boot.py::_ensure_node",
        "cli_gateway_boot.py::_node_ok",
        "cli.py::main",
        "gateway_entry.py::start",
        "cli_chat.py::_run_chat",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``), here used only to drive the now-async
        # ``deregister_app_crons_from_service`` coroutine from the loop-less CLI
        # disable/uninstall path. No child process is created; the sole input is
        # the operator-typed app name. Same classification as the other
        # ``asyncio.run`` sites below (cli_doctor.py::_doctor, workflows
        # server.py::handle_run).
        "cli_commands_app.py::_cleanup_app_crons_from_scheduler",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``) driving the async
        # ``register_app_crons_with_service`` coroutine from the loop-less CLI
        # enable path — the exact enable-direction mirror of
        # ``_cleanup_app_crons_from_scheduler`` above. No child process is
        # created; the sole input is the operator-typed app name.
        "cli_commands_app.py::_register_app_crons_to_scheduler",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``) driving the shared ``_remove_member_leftovers``
        # teardown from the loop-less ``kirocrew agent delete``. No child process is
        # created here; the only input is the operator-typed agent name. The
        # worktree step's git calls run inside ``crewmate_worktree``'s own runner.
        "cli_commands_agent.py::_remove_deleted_agent_leftovers",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``) driving the shared ``resolve_pending`` writer
        # from the loop-less ``kirocrew config pending apply|discard``; the matched call
        # starts no child. The inputs are an operator-typed file name and version.
        "cli_config_pending.py::_resolve",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``) driving ``CronHistoryStore``'s async readers
        # from the loop-less, read-only ``kirocrew cron history``; the matched calls
        # start no child. The inputs are an operator-typed job id and run id.
        "cli_cron_history.py::cron_history",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``) driving ``KasLoginService``'s device-code
        # sign-in and sign-out coroutines from the loop-less ``kirocrew kas
        # login`` / ``kas logout`` verbs. No child process is created: the
        # inputs are operator-typed flags (provider, start URL, region) that go
        # into HTTPS requests to the issuer and into Crew's own vault, never
        # into an argv. Same classification as ``cli_doctor.py::_doctor``.
        "cli_kas_login.py::_login",
        "cli_kas_login.py::_logout",
        "cli_doctor.py::_doctor",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``) driving the async Discord
        # privileged-intent probe from the loop-less doctor path. No child
        # process is created: the probe is one HTTPS GET to Discord's own
        # ``/oauth2/applications/@me`` with a bot token read from the operator's
        # own credential store, and every failure is folded into its result. Same
        # classification as ``cli_doctor.py::_doctor`` above.
        "cli_doctor_parts/host_probes.py::_discord_intent_grants",
        # ``<kiro-cli> --version`` with a fixed argv and a 5 s timeout, read-only,
        # for the Connectivity row. The binary is the one ``resolve_kiro_cli``
        # found; no agent-influenced argument, cwd or env reaches it. Split out
        # of ``_doctor``; same classification as ``host_probes.py::_report_node``.
        "cli_doctor.py::_kiro_cli_version_row",
        "cli_doctor_parts/mcp_sections.py::_doctor_mcp_tools",
        # ``node -v`` with a fixed argv and a 5 s timeout, read-only, to judge the
        # installed Node against ``MIN_NODE_VERSION``. Split out of ``_doctor``
        # unchanged; same classification as ``cli_gateway_boot.py::_node_ok``.
        "cli_doctor_parts/host_probes.py::_report_node",
        # The AST heuristic matches ``asyncio.run`` (attr ``run`` on base
        # ``asyncio``) driving one async capability-manager read from the
        # loop-less doctor path so the Credentials section can report whether this
        # host mounts a credential-vending MCP server. Unlike the sibling
        # ``asyncio.run`` entries above this one is not purely a false positive:
        # on a composed edition the awaited ``list_mcp()`` does reach that
        # edition's own package manager as a child process. It is benign for the
        # reasons the allowlist asks for — the argv is the manager's own fixed
        # subcommand with no agent-influenced component, the result is read-only
        # and never carries a credential value, and the public default spawns
        # nothing at all (``available()`` is False, so the await is never issued).
        # Note this section IS reachable from a tool call, so the waiver rests on
        # those three legs rather than on who invokes doctor.
        "cli_doctor_parts/host_probes.py::_credential_vendor_line",
        # ``aws configure list-profiles`` / ``aws configure get credential_process``
        # for the Credentials section. Fixed argv — the subcommand is a literal and
        # NOTHING is interpolated, so no component is agent-influenced; the binary
        # is resolved through ``platform_compat.trusted_system_bin("aws")`` rather
        # than ``PATH`` — which can lead with an agent-writable worktree venv
        # ``bin`` while doctor runs as the operator — and a miss means no spawn at
        # all.
        # Read-only and 10s-capped. These two exist SO THAT doctor does not parse
        # ``~/.aws/config`` itself: that file is inside a directory the sensitive-
        # path floor fences from the agent, and ``kirocrew doctor`` is reachable
        # from a tool call, so reading it here would vend through a diagnostic what
        # the floor refuses directly. ``aws configure`` is the sanctioned path the
        # deny-remediation text itself names, and the profile set it returns is the
        # same information an allowed command already gives the agent — a
        # credential VALUE is never requested or printed.
        "cli_doctor_parts/host_probes.py::_aws_profile_names",
        "cli_doctor_parts/host_probes.py::_aws_auto_refreshes",
        # ``aws --version`` for the same Credentials section, asked only once
        # ``_aws_profile_names`` could not answer, to name AWS CLI v1 (which has no
        # ``configure list-profiles``) as the cause. Same binary resolution, env,
        # timeout and classification as the two rows above: a fixed argv with
        # nothing interpolated, read-only, and a version string is all it returns.
        "cli_doctor_parts/host_probes.py::_aws_cli_is_v1",
        # Read-only diagnostic for the Source Checkout section: ``git -C <repo>
        # rev-parse/rev-list`` with a hardcoded argv whose only variable is the
        # install's own source directory (derived from the package's module
        # path, never agent-supplied). The binary itself is pinned via
        # ``platform_compat.trusted_system_bin("git")`` with a Windows-only
        # fallback to the fixed Git for Windows install roots under Program
        # Files (literal paths, never ``%ProgramFiles%`` — the environment is
        # exactly what the pin declines to trust); a miss on both means no
        # spawn at all. Operator-invoked doctor, 10s-capped, queries only — no
        # fetch, no mutation. Same classification as the other fixed-argv
        # doctor probes (``_detect_userspace_oom_killer``).
        "cli_doctor_parts/host_probes.py::_git_line",
        # Read-only system-metrics probe for the Memory section on macOS, where
        # the ``platform_compat`` shim has no ctypes-only per-pid RSS path:
        # ``ps -o rss= -p <pid>`` with a hardcoded argv whose only variable is
        # the gateway pid read from our own lock file (never agent-supplied).
        # The binary is pinned via ``platform_compat.trusted_system_bin("ps")``;
        # a miss means no spawn at all. Operator-invoked doctor, 2s-capped, no
        # shell. Same classification as the ``ps``-based probe in
        # ``acp/runtime_process_tree.py::_get_rss_mb``.
        "cli_doctor_parts/host_probes.py::_gateway_rss_bytes",
        # ``<kiro-cli> whoami`` sign-in probe for the declaration-driven auth row:
        # fixed argv (the binary name is a module constant and the subcommand is a
        # literal), 10s-capped, no shell, no agent-influenced argument. It reads only
        # the EXIT CODE -- stdout is captured so it cannot reach a terminal and is
        # never parsed, so nothing the child prints enters the process. The child's
        # environment is this shell's plus the ``KIRO_API_KEY`` the data home's
        # ``.env`` holds, the same one a session spawn is handed
        # (``inject_kiro_cli_api_key``): the key goes into the child's copy only,
        # never into ``os.environ``.
        #
        # This is the one harness whose credential state the doctor probes at all, and
        # deliberately so: kiro-cli signs in to the HOST identity store, so its state
        # is the host's own. Every other harness keeps its entitlement in a file it
        # owns, and reading that file is what the credential floor exists to forbid --
        # a probe there would be the one reader the floor cannot fence. Those rows
        # print their declared remedy unprobed instead (``_doctor_agent_auth``).
        "cli_doctor_parts/host_probes.py::_kiro_cli_signed_in",
        # ``kiro-cli-chat --version``: fixed argv with nothing interpolated, a 5 s
        # timeout, read-only. The binary is the one the resolved kiro-cli launcher
        # itself execs for every session (``~/.local/bin``, then ``PATH``, or the
        # sibling in a macOS ``.app`` bundle), or the launcher's sibling that a
        # vault-signed relay KAS spawn execs, so probing it runs nothing a
        # session start would not already run; no agent-influenced component.
        "doctor_checks/services.py::_probe_chat_binary",
        # ``systemctl is-active <unit>`` probes for the memory-pressure
        # preparedness check: argv is hardcoded (systemd-oomd/earlyoom unit
        # names), no agent influence, 5s-capped, read-only query.
        "cli_doctor_parts/host_probes.py::_detect_userspace_oom_killer",
        # ``systemd-tmpfiles --cat-config`` probe for the Temp directories row:
        # fixed argv (the binary resolved through ``trusted_system_bin`` against
        # the fixed system dirs, the subcommand a literal), no agent influence,
        # 5s-capped, read-only query. Reads only stdout (the ageing config) to
        # decide whether a tmpfiles rule ages the temp dir.
        "doctor_checks/resources.py::_tmpfiles_ages",
        "cli_server_service.py::_logs_cmd",
        "cli_server_restart.py::_spawn_detached_gateway",
        # Foreground last-resort restart (a cutover on a host with no drivable
        # service manager): a detached `kirocrew restart --port <marker port>`,
        # fixed argv whose binary is validated (basenamed kirocrew, absolute,
        # executable) from the gateway's own keystone-fenced run-marker — never
        # agent input. Deliberately NOT sandboxed for the same reason as
        # cli_server_restart.py::_spawn_detached_gateway above: the child must
        # outlive and REPLACE the gateway (kill + respawn + own session), which a
        # scoped/sandboxed child cannot do.
        "service/gateway_backends.py::default_detached_spawn",
        "cli_server_update.py::_update",
        # `git ls-remote` for a checkout on no branch, split out of _update: the
        # same `git` the fetch runs, under the same env, after the same source-pin
        # and exec-config checks. The argv is literals plus the refs asked about:
        # the three reviewed primary branch refs, or the release tags
        # `release_channel.release_refs` builds for `--release`; stdin=DEVNULL,
        # 60s timeout. Pinned by the `checkout_on_no_branch` tests in
        # test_cli_server_more_coverage.py and test_cli_update_release_tag.py.
        "cli_server_update.py::_remote_refs_present",
        # The release-tag probes for `kirocrew update --release`: `git rev-parse
        # --verify HEAD^{commit}` and `git for-each-ref --points-at=HEAD` over
        # refs/tags. Literal argv, the update's own git env, cwd the detected
        # checkout, stdin=DEVNULL, 10s timeout, read-only. Pinned by
        # test_cli_update_release_tag.py.
        "cli_server_update.py::_head_oid",
        "cli_server_update.py::_release_tag_checkout",
        # `git rev-parse --is-shallow-repository`, which picks `--depth 1` for the
        # `--release` fetch only on a shallow clone. Literal argv, the update's own
        # git env, cwd the detected checkout, stdin=DEVNULL, 10s timeout,
        # read-only. Pinned by test_cli_update_release_tag.py.
        "cli_server_update.py::_is_shallow_clone",
        # The changed-path listing before the reset: `git diff --name-status -z
        # --no-renames HEAD <pinned commit>`. Literal flags plus the commit pinned
        # right after the fetch, the same `git` under the same env as the fetch and
        # reset beside it, cwd the detected install, stdin=DEVNULL, 30s timeout,
        # read-only. Pinned by test_update_restart_round3_review.py.
        "cli_server_update.py::_untracked_collisions",
        # The agent-only config refresh extracted from _update: a fixed argv
        # (`<this interpreter> -m kiro_crew setup --agent-only`) built from
        # sys.executable plus literals, cwd from the detected install layout —
        # no shell, no PATH lookup, nothing agent-influenced. stdin=DEVNULL
        # and TimeoutExpired handling are pinned by
        # test_update_agent_refresh.py.
        "cli_server_update.py::_refresh_agent_config",
        # (_divergence_verdict removed — its counting now delegates to the
        # git_divergence module, allowlisted below, and spawns nothing itself.)
        "cli_server_update.py::_update_wheel",
        # Desktop app build for `setup --electron-only`: fixed npm / npx argv,
        # run by the operator from the CLI, each call capped by a timeout.
        "cli_setup.py::_run_desktop_build_step",
        # NOT subprocess spawns: the AST heuristic matches ``asyncio.run``
        # (attribute ``run`` on base ``asyncio``). Both sites drive an in-process
        # coroutine from the loop-less CLI entry point; the network I/O is
        # aiohttp in the same process and no child is created. Same
        # classification as the other ``asyncio.run`` sites in this list.
        "connections/l0_probe.py::_run_record",
        "connections/l0_probe.py::main",
        # Same classification as l0_probe: a CLI entry point driving an
        # in-process aiohttp sweep with asyncio.run.
        "connections/l1_smoke.py::main",
        # NOT a gateway spawn: `cloud/host_pod_job.py` is never imported here. Its source
        # is shipped in a Run Command and runs ON a host an app launched (`ctx.hosts.pod`),
        # as that host's own user, where it spawns fixed argvs only: `git` against its own
        # clone of the public repository, `systemctl`/`systemd-run --user`, `journalctl`,
        # `loginctl show-user`, `sudo -n loginctl enable-linger` and the host's
        # `kirocrew pod` verbs. Every variable part is checked against a fixed pattern by the gateway
        # (`cloud/host_pod_scripts.py`) and again by the job, and no shell is used.
        # Every command of that program goes through this one bounded runner (the same fixed
        # argvs), with its sibling's `ps` and `/bin/rm -rf` of a path under the job's own
        # folder for a `down`.
        "cloud/host_pod_job_env.py::run_bounded",
        "cloud/host_pod_job_stop.py::_ps",
        "cloud/host_pod_job_stop.py::remove",
        # The same program starting ITSELF (`sys.executable` and its own file, with a verb
        # and arguments it checked) as a detached job on a host not booted with systemd.
        "cloud/host_pod_job.py::launch",
        # The same program reading one process's start time and state with the host's own
        # `ps` (a fixed path from `_PS_PATHS`, a pid it parsed as an int, no shell).
        "cloud/host_pod_job.py::_ps_start",
        # The same program reading this user's Linger property (fixed argv) once, before
        # its own env exists, to pick its runner on a host where it runs no sudo.
        "cloud/host_pod_job_env.py::linger_now",
        # Its sibling, shipped beside it and imported by it on the host: the user's own
        # login shell printing its PATH (a fixed argv: `$SHELL -l -c 'printf ...'`, no
        # terminal, 10 s), and `node --version` (`_version`) for each node found on the two PATHs.
        "cloud/host_pod_job_env.py::read_login_path",
        "cloud/host_pod_job_env.py::_version",
        # The gateway's own counterpart: the owner's login shell printing its PATH (fixed
        # argv `$SHELL -l -c 'printf ...'`, no terminal, its own session, 10 s, nothing
        # agent-influenced), read once a process to append its folders to the attach
        # lane's ssh children only.
        "cloud/owner_login_path.py::read_login_path",
        "cloud/source.py::_git_tracked_files",
        # `check-attr filter` over the same tracked list: reads attributes, runs
        # no driver, fixed argv, the hardened env. Same classification.
        "cloud/source.py::_tracked_attr_values",
        "cloud/source.py::_tracked_tree_is_dirty",
        "cloud/source.py::_use_git_archive",
        # Release-tag probe before a packaged install's cloud launch: `<trusted
        # git> ls-remote --exit-code --tags -- <repo> refs/tags/<ref>` (on Windows
        # with `-c http.sslBackend=schannel` first), a fixed argv with no shell.
        # The binary comes from `platform_compat.trusted_git_bin` (never PATH); `ref` is built by
        # `release_channel.release_refs` from this build's own `__version__`
        # through a `\d+\.\d+\.\d+` regex, and `repo` is the template's public
        # URL or a caller argument `ec2.deploy` charset-validates -- neither is
        # agent-reachable. Env drops every inherited `GIT_*` and pins global /
        # system config off; stdin is DEVNULL; the exit code is the only thing
        # read. Same classification as the `cloud/source.py` git probes above.
        "cloud/ec2.py::release_tag_exists",
        # Windows tunnel teardown: `taskkill /T /F /PID <pid>`, a fixed argv whose
        # only variable is the pid of a child THIS process created (the Popen handed
        # to kill_port_forward) -- never agent-supplied, no shell, no PATH shim
        # (taskkill is a System32 binary). It exists because Windows has no
        # os.killpg: without a tree kill the session-manager-plugin child survives
        # and keeps the forwarded local port bound, which is the exact leak
        # kill_port_forward exists to prevent. NOT sandbox-routed for the same
        # reason as its sibling `open_port_forward` below -- a sandbox that rewrites
        # the process identity could not signal our own already-running child.
        "cloud/ssm.py::_kill_tree_windows",
        "cloud/ssm.py::_run_install_command",
        # After a step of the operator-confirmed plugin install fails, with no
        # terminal: the fixed argv `sudo -n true`, no shell, stdio on DEVNULL, only
        # the exit code read, to word the failure.
        # Same classification as `_run_install_command` beside it.
        "cloud/ssm.py::_sudo_cannot_prompt",
        "cloud/ssm.py::open_port_forward",
        # Local identity probe: `<resolved kiro-cli> whoami --format json`, a
        # fixed argv with no shell and no agent-reachable input — the binary
        # comes from `kiro_cli.resolve_kiro_cli` (the same resolution every
        # other kiro-cli spawn uses), stdin is DEVNULL and the output is only
        # parsed, never executed. Same classification as the whoami probes
        # in `cloud/ssm.py` above.
        "cloud/login_target.py::discover_local_identity",
        "dashboard/chat_voice.py::api_voice_voices",
        # Computer-use permission probe: `<this interpreter> -P -m
        # kiro_crew.computer_use.permission_probe`, a fixed argv (a module
        # constant) with no shell and no agent-reachable input; the handler
        # passes nothing from the request body. The interpreter is the gateway's
        # own `sys.executable`, i.e. the SAME install as the running gateway,
        # never a PATH shim the agent could plant. It exists as a
        # subprocess precisely to keep the native ctypes probe OUT of the
        # gateway: a missing ctypes argtypes is a SIGSEGV, not an exception, and
        # in-process it would take the chat sessions, cron scheduler and Slack
        # socket down with it. NOT sandbox-routed because the whole point of the
        # probe is to read the HOST's own macOS TCC grants, which a sandbox that
        # rewrites the process identity would answer wrongly.
        "dashboard/handlers/computer_use.py::_probe_permissions",
        "dashboard/file_api/editor.py::_run",
        # The file panel's and the remote Git panel's diff: fixed list-argv
        # `git diff --no-index -- a b` (no shell) with the same textconv/
        # attributes/fsmonitor hardening as the editor's `_run`, over two files
        # the gateway itself wrote into a fresh private temp dir. No argument,
        # path or cwd comes from the request.
        "git_no_index_diff.py::no_index_diff",
        # The paged file diff's git calls: the same hardened list-argv
        # (`-c diff.textconv= -c core.attributesFile=/dev/null -c core.fsmonitor=`,
        # `--no-textconv --no-ext-diff`, no shell) and `git_command_env()` pins as
        # the editor's `_run`, run only after `repo_exec_driver_reason` refuses a
        # repository-named driver. A ref the caller names is checked with
        # `rev-parse --verify --end-of-options` first, so it cannot be an option.
        "dashboard/file_diff/sides.py::run_git",
        # The editor's size probe names HEAD and the file's blob once, by object
        # id: the same fixed list-argv and `git_command_env()` as `_run`; the
        # caller's path is one argument after `--end-of-options`, so it cannot be
        # an option.
        "dashboard/file_api/editor.py::_object",
        "dashboard/file_api/desktop.py::api_screenshot",
        "dashboard/file_api/desktop.py::api_upload",
        "dashboard/handlers/knowledge_sources.py::_run_folder_dialog",
        # Terminal live-cwd probe on hosts without /proc (macOS/BSD): fixed
        # `lsof -a -p <pid> -d cwd -Fn` list-argv (no shell=True) where <pid>
        # is the gateway's own PTY child pid (an int from asyncio.subprocess),
        # never agent input. Read-only introspection of our own process tree;
        # sandboxing would break lsof's access to host process state.
        "dashboard/handlers/terminal.py::_proc_cwd",
        "dashboard/handlers/terminal.py::api_terminal_ws",
        # The update check's git side: fixed `git fetch` / `rev-parse` / `show` /
        # `diff` list-argv (no shell=True) run in KIROCREW_PROJECT_DIR, an operator
        # environment value, never agent input. Read-only version comparison —
        # nothing here writes to the tree.
        "dashboard/handlers/updates_check.py::_check_git_checkout",
        # (_venv_pip_install removed — it now delegates the install to
        # dep_sync.sync_or_reinstall and spawns nothing itself.)
        "dashboard/handlers_system.py::_collect_system_metrics",
        # Split out of _collect_system_metrics above so the whole-machine process
        # walk can be cached on its own (much longer) TTL instead of the live
        # graph's. Identical trust profile to its former enclosing function,
        # which is still listed: one fixed argv (`ps -eo pid,command`) with a 5s
        # timeout, no shell, no cwd, no agent-influenced arguments.
        "dashboard/handlers_system.py::_scan_mcp_processes",
        "dashboard/handlers_system.py::_get_static_system_info",
        "dashboard/port_reclaim.py::_listeners_on_port",
        # Bundle-freshness startup probe: fixed `git rev-parse HEAD:website`
        # list-argv (no shell=True) with git PINNED via trusted_git_bin (fixed
        # system dirs, never PATH; absent trusted git → skip, no spawn) under
        # code_fingerprint.hardened_git_env (no planted config). `-C` is the
        # package's OWN install directory, never a request- or agent-supplied
        # path. Runs once at dashboard startup, only in a source checkout where
        # the baked _build_info WEBSITE_TREE is absent, and its output is
        # compared (read-only) against the dist's website/ tree stamp to log a
        # staleness warning. No agent input reaches command, args, or cwd.
        "dashboard/stale_bundle_guard.py::_backend_website_tree",
        "env.py::git_build_info",
        "env.py::mise_env_changes",
        # Node bootstrap: runs the bundled ``ensure-node.sh`` (a fixed `bash
        # <script>` argv, script path derived from KIROCREW_PROJECT_DIR / the
        # module's own location, never agent input) when no node resolves. Same
        # class as cli_gateway_boot.py::_ensure_node, which invokes the identical script.
        "env.py::ensure_node",
        # Fixed argv (`npm run build`) in the operator's own checkout. The npm
        # binary and project path arrive from the caller: the Dev Fleet sync
        # resolves npm via its trusted-bin allowlist and the path from the
        # operator-registered worktree, never from agent input.
        "frontend.py::_npm_build_and_stage_locked",
        "frontend.py::build_frontend_async",
        "frontend.py::build_frontend_sync",
        # The gateway's two bytecode builds, the opt-2 cache of the ``-OO`` chat
        # servers (``opt2_fill.py``) and its own boot image (``boot_image_fill``):
        # the install's own interpreter running a fixed script of this package over
        # the interpreter's stdlib/site-packages and the installed package directory.
        # No argv, path or env value is agent input.
        "background_compile.py::run",
        # _write_build_source_fingerprint stamps the built bundle's source
        # identity beside static/dist, with two read-only spawns:
        # `<git> -C <root> status --porcelain -- website` and
        # `<git> -C <root> rev-parse HEAD:website`. Fixed list-argv, shell-free,
        # no agent-supplied component: <root> is the operator's own registered
        # checkout, the subcommands and pathspec are literals, and neither call
        # writes anything (only the resulting tree id is written to a file, by
        # Python, not by git). The git binary is the sync's _trusted_bin absolute
        # path when Dev Fleet calls build_and_stage (git= is threaded through);
        # the standalone callers fall back to a PATH `git`, the same resolution
        # the sibling frontend.py::_npm_build_and_stage_locked already uses for
        # npm. Same trust class as git_divergence.py::count_divergence.
        "frontend.py::_write_build_source_fingerprint",
        # The shared ahead/behind divergence count: a read-only ``git rev-list
        # --count --left-right HEAD...<upstream>`` fixed list-argv (no shell)
        # run against the install's own checkout. Callers pass the repo path
        # (KIROCREW_PROJECT_DIR, an operator environment value) and the
        # upstream spelling — a literal ``@{u}`` or ``origin/<branch>`` where
        # <branch> is git's own ``rev-parse --abbrev-ref HEAD`` output sitting
        # after the ``origin/`` prefix so it cannot become an option. Nothing
        # agent-supplied, nothing written; same trust profile as the update
        # surfaces it serves (``_check_git_checkout`` / ``api_update_apply`` /
        # ``_update`` above).
        "git_divergence.py::count_divergence",
        "git_divergence.py::count_divergence_sync",
        # The shared isolated update fetch: a `git fetch <url> <branch>`, then on a
        # partial clone the ids of the files its caller names, into a throwaway bare
        # git dir fetch_and_pin_upstream builds and owns, so the checkout's
        # own config can name no hook that fires on the fetch's ref write. git is
        # the trusted-bin absolute path the caller resolved (threaded as `git=`);
        # the env is `git_command_env()` (trusted PATH, built-in transports only,
        # every fixed-key exec vector pinned); the URL is the governance-validated
        # `resolve_remote_url`, the branch git's own `branch.<b>.merge`. The
        # spawn carries start_new_session and the shared kill-and-reap on timeout
        # or cancellation. Same trust class as git_divergence.py::count_divergence;
        # it replaced the inline fetch spawns in _check_git_checkout and
        # _auto_apply_update.
        "platform/update_fetch.py::_run_fetch",
        # `kirocrew update` on a partial clone: two read-only git calls (literal
        # argv plus the commit pinned right after the fetch), then a `git fetch` of
        # the objects they name from the same `origin`, under the env and after the
        # source-pin and exec-config checks of the fetch in
        # cli_server_update.py::_update. The ids go in on stdin, each call has a
        # timeout. Pinned by test_cli_update_partial_clone.py.
        "platform/update_partial_clone.py::_is_partial_clone",
        "platform/update_partial_clone.py::_missing_objects",
        "platform/update_partial_clone.py::_download",
        "instances/ssh_tunnel_manager_child.py::start",
        # The one ssh spawn behind the token mint, the remote run, the two
        # diagnosis probes and the ssh tunnel: an argv built by token_mint's
        # _build_ssh_argv or the tunnel's _build_argv, in a process group of its
        # own so a ProxyCommand it leaves behind can be ended.
        "instances/token_mint.py::spawn_one_shot_ssh",
        # Its blocking twin for the attach lane's pod transport: the same argv
        # builders' output, the same env and group leader.
        "instances/token_mint.py::popen_one_shot_ssh",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` in the
        # desktop tunnel keeper's CLI entry point. The only child it creates is the
        # forward ``_SshTunnel.start`` spawns, listed just above.
        "instances/tunnel_keeper.py::run",
        # The iMessage bridge child (`<cli_path> rpc [--db-path <p>]`). Fixed
        # list-argv, no shell: both paths come from the operator's own
        # `config.json` `imessage` section, which the settings API writes only
        # from a direct-local request and which rejects a line break or NUL, so
        # neither value can be agent-supplied or split into extra arguments.
        # Sandboxing it would defeat the point: the child exists to reach
        # Messages.app through the operator's own Full Disk Access and
        # Automation grants, which a scrubbed-env sandbox strips.
        "imessage/rpc.py::start",
        # The managed-environment lane's ssh: `ssh -T -o ... crew-sbx-<id> sh -s`, a
        # fixed argv whose one variable, the alias, is checked against the lane's
        # `crew-sbx-<id>` shape first; the script travels on stdin and is rendered by
        # the lane from its closed list (managed_env/install.py, machine.py). No agent
        # input reaches it, and it must reach the operator's ssh config and plugin.
        "managed_env/remote.py::_default_runner",
        # A shared MCP backend: inside the global sandbox through
        # ``_sandboxed_backend_argv`` (the limited spawn below). The unlimited
        # branch is only Kiro Crew's own managed servers, and a host with no
        # confinement (Windows), as before this spawn moved here. There a
        # ``.cmd`` or ``.bat`` head starts through the system ``cmd.exe`` on the
        # line ``deploy.engine.aws_spawn_command`` writes, with the same argv.
        "mcp_gateway/backend.py::_spawn_backend_process",
        # Asks the host's own ``systemctl`` (``trusted_system_bin_quiet``) whether a scope
        # unit is gone. The unit's name is the one gatewayd minted and recorded for a
        # copy; nothing an agent chose reaches the argv.
        "mcp_gateway/backend_record.py::_scope_absent",
        # NOT a subprocess spawn: the AST heuristic matches ``asyncio.run`` (attr
        # ``run`` on base ``asyncio``), used here only to drive the one-shot
        # ``_ping_async`` coroutine from a synchronous CLI path -- ``kirocrew
        # doctor`` and ``kirocrew stop`` have no event loop of their own. The
        # coroutine opens a local endpoint (``AF_UNIX`` socket or named pipe) and
        # exchanges two frames with a daemon that is already running; no child
        # process is created and there is no argv to sandbox. Same classification
        # as the other ``asyncio.run`` sites in this list.
        "mcp_gateway/daemon_control.py::_ping_detailed",
        # NOT a subprocess spawn either: ``asyncio.run`` drives the async
        # ``backend_record.reap`` from this synchronous stop on Windows. The reap
        # kills identity-confirmed backend trees through the pinned kill helpers;
        # it launches nothing an agent chose.
        "mcp_gateway/daemon_control.py::stop_daemon",
        # NOT a subprocess spawn either: the same ``asyncio.run`` match, driving
        # the one-shot ``_recycle_async`` coroutine for ``kirocrew mcp reload``.
        # It sends one recycle-server frame to the already-running daemon over
        # the same local endpoint; no child process and no argv here.
        "mcp_gateway/daemon_control.py::recycle_server",
        "mcp_gateway/gatewayd.py::main",
        "mcp_gateway/manager.py::_spawn_once",
        "mcp_gateway/stub.py::main",
        # The Windows arm of the stub's degrade path. Same spawn as
        # ``stub.py::main`` and the same argv: the target command and args the
        # rewriter resolved out of the operator's own ``~/.kiro/agents/*.json``,
        # plus the env from the 0600 sidecar it wrote beside them -- an MCP
        # backend on the trusted side of the sandbox boundary, like every other
        # ``mcp_gateway`` entry above. Nothing on this path is agent-supplied;
        # the stub receives it all as its own argv from the overlay.
        #
        # It is a spawn only because Windows has no in-place exec: the POSIX
        # sibling of this call is ``os.execvpe``, which is not a spawn at all and
        # so needed no entry. Sandboxing it would be strictly wrong rather than
        # merely pointless -- the child must inherit THIS process's stdio fds to
        # keep serving kiro-cli's existing pipe, which is the whole fix, and a
        # scrubbed env would drop the credentials the sidecar exists to restore.
        "mcp_gateway/stub_fallback.py::_fallback_spawn_child",
        # The degrade path of a stub told the tools its agent spec grants one at a
        # time (``--granted-tools``), on every OS. The same target command, args
        # and sidecar env as the two entries above, from the operator's own agent
        # spec through the rewriter; nothing agent-supplied. A child rather than an
        # exec only so the stub can stay between kiro-cli and the server and
        # narrow the server's ``tools/list`` answers to that grant; it is not
        # sandboxed for the same reason as ``_fallback_spawn_child``: the stub
        # already runs in the session's own sandbox, and the server must keep the
        # sidecar's env. The MCP relay (``acp/mcp_tool_relay.py``) runs through it
        # too: a harness starts the relay in place of a stdio server the session's
        # agent spec mounts, and the child is that server's own command, args and
        # env, unchanged, the argv the harness would have started itself, from the
        # operator's agent spec through ``acp/mcp_relay_launch.py`` (codex also
        # through ``acp/harness/codex.py``). Not sandboxed for the same reason: the
        # relay already runs where the harness runs the server.
        "mcp_gateway/stub_fallback.py::_start_filtered_child",
        # The trial start of the direct launch with the runtime fabric on: the same
        # target command, already vetted as Kiro Crew's own control plane, with
        # ``--help`` and no session token, to learn whether it starts without the
        # inherited loader keys. Not sandboxed for the same reason as the two above:
        # the stub already runs in the session's own sandbox.
        "mcp_gateway/stub_fallback_fabric.py::_trial_status",
        # The stub's reader of a file a tool call sends. ONE fixed argv, this core's own
        # interpreter and module (``isolated_python_argv``), no shell, a 20s limit. The
        # stub already runs inside the chat's sandbox and the child inherits it, which
        # is the point: the path from the call goes in as JSON on stdin, never as argv,
        # and the child can open only what the chat can.
        "mcp_sent_file.py::copy_for_call",
        # The KAS MCP launcher's Windows branch, the same shape as the entry above:
        # the KAS engine (already inside Crew's sandbox) starts the launcher, which
        # runs the command and env the gateway recorded in an owner-only snapshot
        # from the operator's own agent spec. The agent cannot write the snapshot
        # (sealed leaf, file-tool floor), and the launcher refuses one that does not
        # match its reference. A spawn only because Windows has no in-place exec;
        # the POSIX path is ``os.execvpe``. It must keep this process's stdio pipe.
        "kas_env_shim.py::_spawn_child",
        # The KAS lazy MCP launcher's server process (``_Backend.__init__``, the
        # one spawn among the file's ``__init__``s; the key covers every
        # ``__init__`` in kas_mcp_lazy.py). The KAS engine, already inside Crew's
        # sandbox (acp/launch.py's wrap_argv_async), starts the launcher from the
        # session array, and the launcher starts the argv after its ``--``: the
        # declared server's own command and args, the env KAS gives that server,
        # no cwd. Main starts that same argv straight from the engine, in the
        # same layer, so this adds a process, not an exit from the sandbox. A
        # stricter chat has its own engine (ChatRuntimeKey keys the tier). No
        # gateway or gatewayd path runs it: the list ask only connects to a
        # running launcher's socket.
        "kas_mcp_lazy.py::__init__",
        # Same launcher, Windows only: fixed argv ``taskkill /T /F /PID`` on the
        # pid of its own server child; nothing else reaches the argv.
        "kas_mcp_lazy.py::_signal_group",
        # The KAS bridge's ``headersHelper`` run, the same shape as the launcher
        # above: the bridge is that launcher's child, inside the session's sandbox,
        # and the helper argv comes from the same owner-only snapshot of the
        # operator's own entry (a project entry's helper only after its approval
        # card showed the full command). No shell unless the operator wrote a string
        # helper; bounded in time and bytes; stdout is parsed as headers only.
        "kas_http_bridge.py::_run_helper",
        # The managed-environment ProxyCommand's Windows branch, shaped like the shim: ssh
        # (started by the owner's own Connect) runs the proxy, which starts
        # ``session-manager-plugin`` found by the core's AWS tool lookup, with the argv
        # and env ``plugin_env_and_argv`` builds for the POSIX ``os.execvpe``. Nothing
        # agent-supplied. A spawn only because Windows has no in-place exec; the plugin
        # must keep ssh's stdio pipe.
        "managed_env/mint_and_attach.py::_run_plugin_as_child",
        # The update seam's one read-only git chokepoint: `git config` (the
        # `updates.source` pin's remote, the repo-driver probe, and which remote a
        # branch tracks) and `git ls-remote --get-url`. Fixed list-argv (no
        # shell=True), no agent input: the branch lands mid-key
        # (`branch.<x>.remote`) so it cannot lead with a dash, and the remote
        # name — which is read out of git config and COULD — is passed after
        # `--`. Must NOT be sandboxed: it reads the real checkout's git metadata.
        # It does carry `git_neutralizer_env()`, so repo config cannot make these
        # reads exec a program (`core.fsmonitor` and friends are pinned).
        # Its `check-attr -z --stdin filter diff`, fed the tracked path list on
        # stdin, reads attributes and runs no driver. With the nested probe's
        # `run=` set, every git goes through that runner instead (the backend
        # SDK's sandboxed one).
        # The backend SDK's `nested_repo_driver_reason_unsandboxed` sets none, so its
        # gits run here, in the calling process.
        "platform/update_governance.py::_git_probe",
        # `git config --system|--global --includes -z --get-all safe.directory`,
        # run so `git_command_env` can forward those values after it stops git
        # reading the home's config files. Fixed list-argv (no shell=True), no
        # agent input, cwd is the filesystem root. Must NOT be sandboxed: it
        # reads the operator's real config. Reading config runs no program.
        "platform/update_governance.py::_read_protected_safe_directories",
        # Read-only `git rev-parse --show-toplevel` deciding whether the install
        # root IS a working tree. Fixed list-argv (no shell=True); the only
        # variable is the path, which comes from KIROCREW_PROJECT_DIR — an
        # operator environment value, never agent input — and is absolutized,
        # NUL-rejected and dash-rejected before being passed to `-C`, so it cannot
        # be read as an option. The environment is stripped of the GIT_DIR family
        # so no inherited value can redirect the answer to another repository.
        # Must NOT be sandboxed: the answer is about the real checkout's own
        # metadata.
        "platform/update_capability.py::_git_toplevel",
        # Signature verification for both signed documents: the feed manifest
        # gating the forced-update floor, and the feature-video manifest. Both
        # verifiers share this one helper, which is where the spawn lives.
        # One fixed argv (`openssl dgst -sha256 -verify …`) whose binary comes
        # from platform_compat.trusted_system_bin or, on Windows, Git for
        # Windows' copy under its fixed install roots (a vetted absolute path,
        # never PATH — asserted by test_feed_trust's PATH-shim test), no
        # shell, a 10s timeout, and a private TemporaryDirectory as cwd. The
        # untrusted document bytes travel as FILE CONTENT inside it; the three
        # path arguments are fixed file names in it, so nothing
        # agent- or network-influenced ever reaches argv. Must NOT be
        # sandboxed: the spawn's whole purpose is to REJECT tampered input,
        # and every failure (openssl missing included) already fails safe to
        # "no floor".
        "platform/feed_trust.py::_verify_signature",
        # File-manager launchers for the dashboard's reveal action. The
        # command is an absolute literal resolved in this module (never a bare
        # argv name, so an agent-writable PATH entry cannot supply it), the
        # spawn gets a PATH pinned to the trusted system directories, and the
        # only caller-supplied element is the path being revealed — which is
        # passed as a later argv element, never as the command.
        "platform_compat_trust.py::open_with_default_app",
        # The desktop-session lookup those launchers ask on a Linux gateway whose
        # own environment names no display: one fixed, read-only argv
        # (`systemctl --user show-environment`) with the binary from the trusted
        # system directories, no shell or cwd, stdin DEVNULL, the environment
        # `service.common.systemctl_user_env` gives every `systemctl --user` spawn
        # with the pinned PATH on top, and a timeout. Nothing from a request
        # reaches it, and only five allowlisted, validated variables are read
        # from its output.
        "platform_compat_trust.py::_user_manager_environment",
        # Read-only process-table snapshot through the trusted absolute ``ps``
        # binary. It uses fixed argv, no shell or cwd, and accepts no agent input.
        # It cannot route through sandbox because sandbox imports this module.
        "platform_compat_descendants.py::_posix_process_snapshot",
        "platform_compat_ports.py::probe_port_listeners",
        # Read-only kernel socket attribution: trusted absolute lsof binary,
        # fixed flags and a validated numeric port, no shell/user command.
        "platform_compat_ports.py::_macos_tcp_peer_pids",
        "platform_compat_runtime.py::find_python_interpreter",
        # Opener child for os.startfile (Windows) / webbrowser.open. Fixed argv:
        # `sys.executable -I -c` plus a module constant (and an int for `new`); the
        # target travels over stdin, no shell, and the env is the user's own
        # os.environ. Not agent-influenced: the target is Kiro Crew's own dashboard,
        # sign-in or cloud link, or a `kirocrew://` link for the desktop app.
        "platform_compat_runtime.py::_run_opener_child",
        "platform_compat_kill.py::kill_pid",
        "platform_compat_kill.py::kill_process_tree",
        # ``subprocess.run`` with a timeout that also ends the child's tree on
        # Windows. Like run_limited it spawns whatever argv it is handed, so it
        # cannot route on its own behalf; _SPAWN_NAMES keeps each caller visible
        # here under its own row. It cannot import the sandbox, which imports it.
        "platform_compat_kill.py::run_killing_tree_on_timeout",
        "platform_compat_kill.py::stdlib_run_killing_tree_on_timeout",
        # The same for a child kept in the caller's process group: argv as handed.
        "platform_compat_kill.py::run_stopping_own_tree_on_timeout",
        "platform_compat_trust.py::reveal_in_file_manager",
        "platform_compat_identity.py::process_command_line",
        # Same class as process_command_line: a read-only process-attribute query
        # (``ps -o uid=`` / ``/proc/<pid>`` stat) in the platform leaf module,
        # with a fixed argv containing only an int-coerced pid. It cannot route
        # through the sandbox helper because sandbox imports platform_compat.
        "platform_compat_identity.py::process_owner_uid",
        "platform_compat_identity.py::process_matches",
        # Same class as process_matches: a read-only process-attribute query
        # (macOS ``ps -ww -o command= -p <pid>``; Linux reads /proc without
        # spawning) whose only interpolated value is an int-guarded pid — the
        # expected argv is compared IN PYTHON, never passed to the child. It is
        # the strict identity check consulted before reclaiming a recorded
        # forwarder pid, and cannot route through the sandbox helper because
        # sandbox imports platform_compat.
        "platform_compat_identity.py::process_argv_matches_exact",
        # OS keep-awake helper for the prevent-sleep feature (power.py). FIXED
        # argv — `caffeinate -i -w <pid>` on macOS, `systemd-inhibit
        # --what=idle:sleep --mode=block … /bin/sh -c 'while kill -0 <pid> …'`
        # on Linux — whose binaries are resolved from fixed absolute system
        # paths (never PATH), and whose ONLY variable is os.getpid() (an int,
        # never agent input). No shell PATH lookup, no cwd, nothing
        # agent-influenced. It is an OS power utility, not an agent/LLM
        # subprocess, so the AcpClient sandbox chokepoint does not apply and a
        # resource ceiling adds nothing to a fixed caffeinate/systemd-inhibit.
        "power.py::_spawn_posix_inhibitor",
        # `pod logs`'s journal read, run by `_logs` under `--expect-checkout`'s lock.
        "pod/cli.py::_logs_of",
        # `kirocrew pod create/up --env KIROCREW_KAS_ENGINE_DIR=<root>` asks the pod
        # checkout's own venv python (provision.venv_bin_dir, the interpreter
        # provision.py::_run built) to run the literal _ENGINE_PROBE through the
        # resolver the pod gateway uses. The only variable is the engine root the
        # operator typed on their own command line, passed as an env value, never
        # argv; no shell, cwd is the checkout, bounded timeout, read-only answer.
        # Same trust as the pod's own gateway start, which runs that checkout
        # unsandboxed today.
        "pod/env_overrides.py::engine_root_refusal",
        # launchd twin of pod/runtime.py::_run below: the single chokepoint for
        # `launchctl <verb> gui/<uid>/dev.kirocrew.pod.<name>`. Argv is a fixed
        # verb set plus a label built from a validate_name-checked pod name —
        # not agent-influenced. Same disposition as the systemctl wrapper.
        "pod/launchd.py::launchctl",
        # Windows interpreter discovery for the worktree venv, the same class as
        # platform_compat_runtime.py::find_python_interpreter above. Fixed argv: the `py`
        # launcher plus `-<version>` and a literal `-I -X utf8 -c` probe that
        # prints sys.executable. The only variable is the version string, built
        # by _python_candidates from this module's own MIN_PYTHON/_NAMED_MINORS
        # constants and sys.version_info -- never agent input -- and it is a later
        # argv element, never the command. No shell, no cwd, bounded timeout,
        # stderr discarded, and the result is used only after it is confirmed to
        # name a real file.
        "pod/provision.py::_find_python_via_launcher",
        # Interpreter probe for the worktree venv: runs a candidate interpreter
        # with a literal `-I -m venv --without-pip <tempdir>`, then that temp
        # venv's own python with a literal `-I -c` snippet built from the
        # MIN_PYTHON constant. Candidates are this process's own interpreter and
        # names resolved from fixed install dirs / PATH -- the same interpreters
        # `_run` then builds the venv with, unsandboxed, today. No shell, no
        # cwd, no worktree code runs, bounded timeout, stdin closed.
        "pod/provision.py::_probe_python",
        # `uv python find --no-python-downloads '>=<MIN_PYTHON>'`: a fixed argv
        # from resolve_uv() (the wheel's own locator, then an absolute PATH hit)
        # and a module constant. Read-only lookup, never a download, bounded
        # timeout, stdin closed, stderr discarded.
        "pod/provision.py::_uv_found_python",
        "pod/provision.py::_run",
        # Build-state provenance probes: fixed `git -C <checkout> rev-parse
        # HEAD:<pathspec>` / `rev-parse --git-path <const>` list-argv (no
        # shell=True) with git PINNED via trusted_git_bin (fixed system dirs,
        # never PATH; absent trusted git → return None, no spawn) under
        # code_fingerprint.hardened_git_env (no planted config). The pathspec is
        # a module constant from _ART_INPUTS / _PROVENANCE_FILE, never agent
        # input; `-C` is the checkout the Dev Fleet view already enumerates,
        # never a request- or agent-supplied path. Read-only — the output is an
        # object id compared against a stamp to decide build staleness. Same
        # shape as dashboard/stale_bundle_guard.py::_backend_website_tree above.
        "pod/provision.py::_resolve_oid",
        "pod/provision.py::_manifest_path",
        # `git -C <checkout> status --porcelain --untracked-files=normal --
        # website`: the same pinned git and hardened_git_env as the probes
        # above, a fixed argv, read-only, bounded timeout. git status can run a
        # repo-named `filter.<name>.clean` driver, so the caller refuses first
        # with update_governance.repo_exec_driver_reason and treats the tree as
        # dirty instead, as frontend.py::_write_build_source_fingerprint does.
        # Runs only from build_dist (an explicit provision), never the Fleet poll.
        "pod/provision.py::_website_dirty",
        "pod/runtime.py::_git_worktrees",
        "pod/runtime.py::_run",
        # `kirocrew pod exec` on Windows. POSIX execs the pod's own kirocrew in
        # place; Windows has no exec, so the CLI runs the same binary as a child
        # and returns its exit code. Argv is the pod venv's entry point plus a
        # verb that already passed require_pod_safe_verb, run from the user's own
        # terminal, not from an agent turn.
        "pod/runtime_boot.py::_run_in_pod_as_child",
        # The live-target hand-over on Windows. POSIX execve()s into the pinned
        # checkout's kirocrew; Windows has no exec, so the gateway runs that same
        # binary as a child with the same argv and env and exits with its status.
        # The binary is derived from the keystone-fenced live_target.json pointer
        # that only a human-driven dashboard action writes, and the argv is the
        # gateway's own command line. Not agent-influenced.
        "service/live_target.py::maybe_reexec",
        # Task Scheduler twin of launchctl above: the single chokepoint for
        # `schtasks.exe /<verb> /TN KiroCrewPod-<name> ...`. Argv is a fixed verb
        # set plus a task name built from a validate_name-checked pod name and a
        # script path under the pod dir. `schtasks()` routes through it, and the
        # gate's own create-and-delete probe of a throwaway task calls it
        # directly. Not agent-influenced.
        "pod/windows.py::_schtasks_raw",
        # The pod's own gateway. On Linux and macOS the service manager execs
        # it; Windows has no exec, so the task's wrapper spawns
        # `<python> -m kiro_crew gateway ...` itself and supervises it. Argv is
        # the interpreter plus a fixed module and flags from the pod's config,
        # created CREATE_SUSPENDED so the Job object ceiling is applied before
        # the first instruction. It IS the product, not an agent subprocess; the
        # agent-facing spawns inside it go through the normal chokepoints.
        "pod/windows.py::supervise_gateway",
        # The detached backend's twin of `systemctl --user start`: the pod's own
        # checkout `kirocrew pod _run <name>` (the command the systemd drop-in runs),
        # in its own session with a login-only environment. Argv is the venv binary of
        # the checkout the pod CLI pinned plus a validate_name-checked name, run from
        # the operator's `pod up` or, on a host whose pods are detached, from an app's
        # `ctx.pods.cli` `up`/`restart` (`apps/pods_cli.py`): the gateway's own pod CLI
        # child, behind the pods grant's `detachedLifecycle` approval, a fixed grammar,
        # a checkout pinned under the pod's lock and a venv it never builds. Never from
        # an agent turn's shell; `pod up` refuses inside the sandbox, which the pod would
        # otherwise inherit.
        "pod/detached.py::_spawn",
        # ctx.pods.cli on a host whose pods are detached processes: the gateway's own
        # `python -m kiro_crew pod <args>`, never a path an app names, for the fixed
        # grammar pods_cli.admission admits (no --provision, --seed, --approval or
        # --crons), behind the permissions.pods grant, with every credential and the
        # sandbox markers dropped from its environment. It runs outside the sandbox
        # because a sandboxed CLI can neither start a detached pod outside it nor read
        # a pod's identity across the sandbox's user namespace.
        "apps/pods_cli.py::_spawn_cli",
        "sandbox_probe.py::_probe_sandbox_exec",
        "sandbox_argv.py::_ssh_supports_accept_new",
        # The aggregate slice-ceiling apply: `systemctl --user set-property
        # --runtime kirocrew-agents.slice MemoryMax=<N>M MemorySwapMax=0
        # TasksMax=<N>`. Argv is a fixed verb plus the module-constant unit name
        # (inside a pod, its child `kirocrew-agents-<hex token>.slice`, the
        # token hashed from the data home); the only variable tokens are
        # integers derived from config/sysconf
        # (type-checked, junk falls back to defaults) — not agent-influenced.
        # Runs once at gateway startup, not from an agent turn. Sandboxing it
        # would be circular: it constructs the cgroup boundary agent spawns
        # are confined by.
        "sandbox_slice.py::ensure_agents_slice_limits",
        # A pod's fill of the parent from the same startup call: `systemctl
        # --user show --property=MemoryMax --property=TasksMax
        # kirocrew-agents.slice`, then `set-property --runtime` on that
        # constant unit with only the properties shown as `infinity`. Same
        # trusted systemctl and config-derived integers as the apply above.
        "sandbox_slice.py::_fill_unset_parent_limits",
        # The sampler's MemoryMax restore of the same unit: `systemctl --user
        # set-property --runtime <unit> MemoryMax=<N>M MemorySwapMax=0`. Same
        # trusted systemctl, unit names and config-derived integer as the apply.
        "sandbox_slice_fabric.py::_write_memory_max",
        # Shared Crew per-principal slices: `systemctl --user set-property
        # --runtime <slice> CPUQuota=<N>% MemoryMax=<N>M MemorySwapMax=0
        # TasksMax=<N>`, `start|stop <slice>` and `is-active <unit>`. The binary
        # is resolved from trusted system directories, the unit name is minted
        # by shared_crew.containment (sha256 hex of a principal id) and checked
        # against a unit-name pattern, and every number comes from the bounded
        # dashboard.shared_crew config -- nothing is agent-influenced. Like the
        # aggregate ceiling above, it builds the boundary agents are confined by.
        "shared_crew/containment.py::_run",
        # The agent-slice MemoryHigh reconciler. Fixed argv: `systemctl --user
        # set-property --runtime kirocrew-agents.slice MemoryHigh=<value>`, where
        # the binary is resolved with shutil.which (never a caller-supplied PATH)
        # and <value> is derived from host RAM, never from agent input.
        # Sandboxing it would also be circular: it CONFIGURES the cgroup
        # containment that agent spawns are wrapped in.
        "sandbox_slice.py::_ensure_agent_slice_memory_high",
        # A clean stop of a gateway with the runtime fabric on (sandbox_slice_fabric): the
        # slice's two memory lines read, and main's written back. As above: a trusted
        # systemctl, the fixed kirocrew-agents.slice, and numbers sized from host RAM or the
        # operator's config; nothing an agent chose.
        "sandbox_slice_fabric.py::_slice_reads",
        "sandbox_slice_fabric.py::give_back_main_pair",
        # Fixed `systemd-run --user --scope -p OOMPolicy=continue <true>` from
        # trusted system dirs; nothing agent-influenced.
        "sandbox_slice.py::probe_scope_oom_policy",
        # The chokepoint wrapper itself. It spawns whatever argv it is handed, so
        # it cannot route on its own behalf — its CALLERS are the ones this audit
        # holds to sandboxed_spawn_argv / wrap_argv, and they still appear here
        # individually because _SPAWN_NAMES collects bare-name calls to it.
        "sandbox_rlimit.py::create_subprocess_limited",
        # The gateway Unix loop's off-loop Popen: it builds, on a worker thread, the
        # child an asyncio subprocess call already asked for, with that call's argv.
        # The call sites are the ones this audit holds to the chokepoint.
        "platform_compat_offloop_spawn.py::_posix_popen",
        # The synchronous siblings of the above, same reasoning: they wrap an argv
        # they are handed and cannot route on its behalf.
        "sandbox_rlimit.py::run_limited",
        "sandbox_rlimit.py::popen_limited",
        # The AppArmor profile installer. All three spawn FIXED, operator-facing
        # tooling with no agent-influenced input: `apparmor_parser --version`,
        # `apparmor_parser -Q --skip-cache <temp profile this module generated>`.
        # (The aa-exec enforcement check is NOT here: it must run under sudo, so
        # it goes through the caller's privileged runner rather than spawning.)
        # The binaries are resolved with shutil.which (never a caller-supplied PATH),
        # the only variable argument is a tempfile path this module just wrote,
        # and the whole flow runs from `kirocrew service install` on a TTY, not
        # from an agent turn. Sandboxing them would also be circular: their
        # purpose is to make the sandbox constructible in the first place.
        "service/apparmor.py::parser_version",
        "service/apparmor.py::validate",
        "service/linux_unit.py::_current_group",
        # Read-only diagnostic: `loginctl show-user <user> -p Linger`, with
        # `Linger=` parsed from the Key=value output (no `--value`), a
        # fixed argv whose only variable is the service account name taken from
        # $USER/$LOGNAME (never agent-supplied). Same class as
        # service/linux_unit.py::_current_group — an identity/state query the install
        # makes to warn the operator when runtimes would die at logout. No shell,
        # no agent-influenced argument, nothing written.
        "service/linux_unit.py::_linger_enabled",
        # Gateway maintenance of its own account: `loginctl enable-linger <own uid>`,
        # binary from trusted_system_bin's fixed directories, the uid from
        # os.getuid(), no sudo and no shell. Nothing an agent supplies reaches it.
        "service/linger_keep.py::_enable_linger",
        # Read-only state query: `systemctl --user is-system-running`, a fixed argv
        # from trusted_system_bin, run after a refused scope start. No agent input.
        "acp/user_manager_exit.py::manager_state",
        "service/linux_systemctl.py::_sudo_run",
        "service/linux_systemctl.py::_systemctl",
        "service/linux_install.py::_sudo_install_stdin",
        "service/macos.py::_launchctl",
        "session_pid.py::kill_orphan_mcps",
        "session_pid_orphan_scan.py::_our_orphan_pids",
        "session_pid_orphan_scan.py::find_orphan_mcp_candidates",
        # The abandoned-agent-scope reaper's two systemctl calls are gateway
        # maintenance against this install's own units, not agent work. The binary
        # comes only from platform_compat.trusted_system_bin("systemctl")'s fixed
        # system directories; a miss returns without spawning, so PATH and agent
        # input cannot choose it. Argv is fixed `--user show` / `--user stop`
        # apart from a unit name enumerated from this install's own per-instance
        # `kirocrew-agents-<token>.slice` cgroup tree. The unit is one separate
        # list-argv element, shell is never enabled, and no cwd is passed.
        "session_scope_reap.py::_scope_active_enter_us",
        "session_scope_reap.py::_systemctl_stop",
        # A per-chat copy's scope stop. The binary comes only from
        # platform_compat.trusted_system_bin_quiet("systemctl")'s fixed system
        # directories; a miss returns without spawning. Argv is fixed
        # `--user stop <unit>` or `--user show -p LoadState --value <unit>`; the
        # unit is one separate list-argv element, shell is never enabled, and no
        # cwd is passed. The unit is either the name this gatewayd minted, read
        # back from the copy's own argv, or the third field of a
        # `<socket>.backends` row that matched backend_record._COPY_UNIT
        # (`\Akirocrew-pc-[0-9a-f]{16}\.scope\Z`); any other field is skipped.
        # Limit: that record sits in the data home beside the socket and is not
        # a sealed sandbox leaf, so a process of the same user may be able to
        # rewrite it; the most a rewritten row does is stop a per-chat copy unit
        # of this user.
        "mcp_gateway/per_chat_copy.py::_systemctl",
        # The stale-asset watchdog's re-entry check reads the gateway's own unit:
        # `systemctl [--user] show -p <fixed properties> kirocrew.service`, a fixed
        # argv with no agent input, bounded by a timeout. The binary comes only from
        # platform_compat.trusted_system_bin("systemctl"); a miss is inconclusive
        # and spawns nothing, so neither PATH nor an agent can choose it.
        "gateway_restart.py::_systemd_show",
        # The restart idle check's launchd identity read: `launchctl print
        # <domain>/<label>`, a fixed argv (this uid's gui/user domain and
        # LAUNCHD_LABEL) with no agent input, bounded by a timeout. The binary
        # comes only from platform_compat.trusted_system_bin("launchctl"); a miss
        # answers unknown and spawns nothing.
        "service/gateway_identity.py::_launchd_pids",
        # The boot-time apply's one child: `<this interpreter> -m kiro_crew update`
        # (isolated_python_argv), a fixed argv with no shell and no agent input,
        # run before the gateway serves or restores a session, bounded by a timeout
        # and tree-killed on timeout or cancel. It is the operator's own update
        # command; sandboxing it would block the install it exists to run.
        "update_boot_apply.py::_run_apply_child",
        # A headless Windows desktop install's update. `read_signature` runs
        # System32 PowerShell (platform_compat.trusted_system_bin) with a fixed
        # -Command; the file path travels in an environment variable, and the
        # file is the installer this process downloaded into its own data home.
        # `_spawn_detached` starts that same PowerShell with an -EncodedCommand
        # this module renders from fixed text and validated literals (feed sha512,
        # pinned signer, install dir, the gateway's own argv). `desktop_app_running`
        # runs that PowerShell with a fixed -Command counting the app's processes;
        # the install's own executable paths travel in an environment variable.
        # None takes agent input, and a sandbox would stop the installer replacing
        # the install.
        "platform/desktop_installer_update.py::desktop_app_running",
        "platform/desktop_installer_update.py::read_signature",
        "platform/desktop_installer_update.py::_spawn_detached",
        # Pluggable update provider: CommandProvider runs operator-configured
        # shell commands from security_policy.json or config.json (sensitive
        # home dirs the agent cannot write). The check command probes for a
        # newer version; the apply command performs the update. Both are
        # operator-authored, not agent-influenced. NOT sandbox-routed because
        # the command must reach the host's package manager / registry.
        "platform/update_provider.py::check",
        "platform/update_provider.py::apply",
        "slack/gateway_runtime/install_repair.py::_check_missing_deps",
        # The kiro-cli version probe. Fixed argv ("kiro-cli --version"), no
        # agent-influenced input; sandboxing the probe would be circular for the
        # same reason as the other boot-time self-checks above.
        "slack/gateway_runtime/install_repair.py::_warn_if_kiro_cli_outdated",
        # Only spawn_feature_gateway calls this helper, for initial boot and
        # restart. It fixes sys.executable -m kiro_crew gateway --test-mode;
        # no executable/argv parameter exists. Home/env come from the isolated
        # test supervisor, never HTTP/MCP requests. Dynamic projected MCP
        # commands in workflow_memory_scenario instead use sandboxed_spawn_argv.
        "testing/harness.py::_launch_gateway",
        # before_spawn still seeds via sys.executable -c with a literal seed
        # program and the test's fixture name as data, never interpolated code.
        # harness_environment pins the owned temporary home and checkout src;
        # seed keeps its fixture-containment/main-home/nonempty guards and the
        # call has timeout=30. No HTTP/MCP-selected command reaches this site.
        "testing/harness.py::spawn_feature_gateway",
        # JSON-Schema ``pattern`` validation for MCP app→gateway tool-call args
        # (validate_mcp_tool_arguments). The spawn's command surface is FULLY
        # fixed and NOT agent-selectable: binary is our own ``sys.executable``,
        # argv is the constant ``-I -S -c <_PATTERN_CHILD_SRC>``, ``env=`` holds
        # only what an interpreter may need to start (``PATH``, ``SYSTEMROOT``,
        # the loader paths, the locale names), cwd is inherited (never set from
        # input). ``-I`` = no PYTHON* vars, no user site, no script directory on
        # the path. ``-S`` = no ``site`` import, so no ``.pth`` line and no
        # ``sitecustomize`` in site-packages runs; ``-I`` alone still runs both
        # and passes the whole environment on. The only agent/server-influenced
        # values — the regex
        # ``pattern`` (from the server's declared inputSchema) and the ``value``
        # (from the app) — are passed as a JSON **stdin** body, never as argv,
        # and the child does nothing but ``re.search(p, v)`` then exits with a
        # status code. Its source execs no shell and imports only re/json/sys,
        # from the standard library. The subprocess exists SOLELY so a backtracking
        # (ReDoS) pattern can be hard-KILLED on wall-clock timeout (an in-process
        # thread cannot be stopped — it holds the GIL for the whole match); that
        # ``subprocess.run(timeout=...)`` kill is the DoS bound, plus the pattern
        # and value are size-capped before the spawn. Fixed argv + isolated
        # interpreter + stdin-only data + killed on timeout ⇒ benign, not routed.
        "validation_parts/json_schema_args.py::_bounded_pattern_search",
        # The same shape for ``spawn_status``'s grep: our own ``sys.executable``
        # with the constant argv ``-I -S -c <_CHILD_SRC>`` (no ``site`` import),
        # ``env=`` only its ``_CHILD_ENV_KEEP``, cwd inherited. The
        # model-written pattern and the transcript lines travel only as a JSON
        # stdin body; the child compiles the pattern, runs ``search`` per line and
        # writes the matching indexes, nothing else. It exists so a backtracking
        # pattern is KILLED at ``GREP_TIMEOUT_SECS`` instead of holding the GIL on
        # the gateway loop. Fixed argv + isolated interpreter + stdin-only data +
        # killed on timeout => benign, not routed.
        "dashboard/grep_lines.py::grep_line_indexes",
        "voice_reply.py::stitch_mp3s",
        # Asking a Windows PowerShell for its language mode, before the voice engine
        # is reported or the headless desktop update arms a night: the binary is the
        # one ``trusted_system_bin`` resolved, every argument is a module constant,
        # nothing is written to stdin, and the one output line is compared, never
        # run. Fixed argv + read-only output => benign, not routed.
        "powershell_language_mode.py::full_language",
        # The macOS proxy settings read behind the setup-script (PAC) startup
        # notice: `/usr/sbin/scutil --proxy` by absolute path, fixed argv, no
        # shell or cwd, stdin DEVNULL, a 2 s timeout. Its output is parsed for two
        # keys and never run. Nothing from a request or an agent reaches it.
        "http_proxy.py::_macos_pac_script_url",
    }
)

BENIGN_PACKAGE_SPAWNS: frozenset[str] = (
    BENIGN_DESKTOP_SPAWNS | BENIGN_AGENT_SPAWNS | BENIGN_OTHER_SPAWNS
)
