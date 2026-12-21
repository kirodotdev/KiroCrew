"""The spawn audit's benign-spawn rows for the desktop: computer use, speech and voice.

These spawns run on a desktop session, the user's own or the private desktop: the
computer-use overlay, app launches and private desktop trees, the speech and
transcription helpers, and the host voice list.
``spawn_audit_helpers.BENIGN_PACKAGE_SPAWNS`` is the union of this table, the agent
harness table in ``spawn_audit_agent_spawns.py`` and the rest of the package's rows. A
row is keyed by ``<relpath>::<enclosing function>``, and a comment above a row or a run
of rows justifies them; the rule for adding one is the comment above ``BENIGN_SPAWNS``
in ``test_spawn_audit.py``.
"""

from __future__ import annotations

BENIGN_DESKTOP_SPAWNS: frozenset[str] = frozenset(
    {
        # The speech-runtime preflight child: `sys.executable -I -S -c <module-level
        # string constant> <extension path>`, no shell, a bounded timeout, cwd
        # pinned to the interpreter prefix, `-I` keeping the working directory
        # off `sys.path` so nothing the gateway was started from can shadow the
        # import, `-S` keeping `site` -- and with it every `.pth` in the venv's
        # site-packages -- from running at all in a child that is unsandboxed on
        # purpose, and an environment reduced to a fixed allow-list (no credentials,
        # no `PYTHON*`, no `KIROCREW_*`). The one argument is the path of the
        # installed `_pywhispercpp` extension as the interpreter's OWN finder
        # resolved it (`binary_identity()`, i.e. `importlib.util.find_spec`), never
        # anything an agent supplied; it is passed so the `-I` child, which cannot
        # see a user-site install by name, loads the same file the parent would.
        # The child prints the build's compile-time feature string. It is a
        # subprocess for exactly one reason: that load can SIGILL on a CPU the build
        # was not compiled for, which kills the process it runs in, so it must not
        # be this one (kirodotdev/KiroCrew#13179); the child zeroes its own
        # RLIMIT_CORE first so that death writes no core file. The interpreter is
        # the one running the gateway, like the userns probe in
        # ``spawn_audit_helpers.py``.
        "stt/preflight.py::_run_probe_child",
        # Cursor Motion overlay renderer: `<this interpreter> -m
        # kiro_crew.computer_use.overlay_proc` on macOS, or `-m
        # kiro_crew.computer_use.overlay_win_proc` on Windows (with no console), a
        # fixed argv built from sys.executable plus a module constant: no shell, no
        # PATH lookup, and nothing agent-supplied (pinned structurally by
        # test_computer_use_unsupported.py::test_overlay_spawn_is_a_fixed_module_launch).
        # The only agent-influenced values in the subsystem are numeric screen
        # coordinates, and they travel as JSON on the child's stdin, never as argv.
        # It exists as a subprocess because a window needs an event loop on the
        # thread that made it and the gateway's main thread is the asyncio loop;
        # drawing in-process is impossible, and a native fault in the gateway would
        # take the chat sessions, cron scheduler and Slack socket down with it. NOT
        # sandbox-routed: the child's entire purpose is to draw on the user's real
        # desktop session, which a sandbox that rewrites the process identity would
        # deny. The child is purely cosmetic: it captures no pixels, reads only the
        # state of the window it is drawn above, and imports none of the
        # tree/capture modules (asserted in
        # test_computer_use_overlay.py::test_the_renderer_never_reaches_into_the_ax_or_capture_surface
        # and test_computer_use_overlay_windows.py::test_the_windows_renderer_imports_no_driver_module).
        "computer_use/overlay.py::_spawn",
        # ``computer_launch_app``: opening an application IS creating a process, so
        # this verb cannot exist without a spawn. Listed here rather than routed
        # through ``sandboxed_spawn_argv`` for the same reason as the overlay above
        # (the child's whole purpose is to appear on the operator's real desktop, which
        # a sandbox that rewrites the process identity would deny), and the argv is
        # bounded by verification rather than by the sandbox:
        #
        #  * the argv is exactly ``[executable]`` (Windows) or
        #    ``[/usr/bin/open, -g, -a, <bundle>]`` (macOS), with NO agent-supplied
        #    element: no document, no flag, no URL. Pinned structurally by
        #    test_computer_use_unsupported.py::
        #    test_a_launch_spawn_interpolates_nothing_into_its_argv;
        #  * the target is a NAME resolved against an OS catalog, never a path the
        #    caller supplied; the MCP schema has one ``app`` field and no others
        #    (pinned by test_computer_use_launch.py::
        #    test_the_schema_accepts_no_path_or_argument_field);
        #  * on Windows the resolved executable must sit under an install root this
        #    user cannot write AND be named after the catalog key that found it, which
        #    is what neutralises the measured fact that ``HKCU``'s ``App Paths`` and
        #    ``%LOCALAPPDATA%\Microsoft\WindowsApps`` (on PATH) are both agent-writable.
        #
        # The honest residual, stated rather than discovered: this DOES let the agent
        # start an installed application the operator did not ask for, and the built-in
        # denylist is the only thing narrowing which. That is the same posture the rest
        # of computer use takes once the operator enables it (see
        # computer-use.md § Known limitations), not a new plane.
        "computer_use/launch_windows.py::spawn_detached",
        "computer_use/launch_macos.py::spawn_detached",
        # The upstream desktop driver child: argv is the installed, hash-verified
        # pinned binary plus the fixed ``mcp`` verb; env is the allowlist fence in
        # ``driver_runtime/env.py``; cwd its private home. Tool calls travel on its
        # pipes as data, never as argv, and only a closed allowlist of tool names.
        "computer_use/driver_runtime/supervisor.py::_default_spawn",
        # Linux app launch: the argv is the Exec line of a root-owned desktop entry
        # in a root-owned system directory, resolved to a root-owned program, with
        # every field code removed; the caller supplies only the NAME that selects
        # the entry (pinned by test_computer_use_launch_linux.py).
        "computer_use/launch_linux.py::spawn_detached",
        # The private desktop's tied trees: fixed helper argv and the launch targets above.
        "computer_use/private_desktop.py::_spawn_tree",
        # The send gate's fresh Accessibility read: `<this interpreter> -P -m
        # kiro_crew.computer_use.ax_trust_probe`, a fixed argv (a module constant)
        # with no shell, stdin on DEVNULL, a 3 s timeout and nothing from a caller.
        # Spawned as the permission probe child is, and NOT sandbox-routed for the
        # same reason: it reads the grant macOS holds for this gateway's
        # responsible app, which a sandbox that rewrites the process identity would
        # answer wrongly. A subprocess because the gateway's own reading never
        # changes after its first one, and a ctypes fault ends the child, not the
        # gateway.
        "computer_use/ax_trust_probe.py::_spawn",
        # Apple on-device speech (macOS only). None of these takes an agent-authored
        # command: the argv is a fixed toolchain path or the helper Kiro Crew itself
        # compiled. `_build_helper` runs swiftc over a file that ships inside the
        # package, writing to the data home's `run/` dir (sensitive-path fenced,
        # 0700). The three spawns that EXECUTE the compiled helper
        # (`transcribe`, `inventory`, `StreamingSession.start`) now route through
        # `sandbox.sandboxed_spawn_argv(mode="strict")` via `_sandboxed`, so they are
        # wrapped rather than merely declared; `strict` was verified to leave batch,
        # inventory and streaming all working. `_swiftc` and `_sdk_path` spawn only `/usr/bin/xcrun` with a
        # fixed flag and no agent input; both pass `env=_build_env()`, which strips
        # `DEVELOPER_DIR`/`SDKROOT`/`TOOLCHAINS`/`SWIFT_EXEC` and pins PATH, and both
        # trust-check the returned path via `_is_trusted_toolchain` before it is used,
        # so a redirected toolchain is refused rather than compiled with.
        "apple_speech/__init__.py::_build_helper",
        "apple_speech/__init__.py::_sdk_path",
        "apple_speech/__init__.py::_swiftc",
        "apple_speech/__init__.py::_to_native_audio",
        "apple_speech/__init__.py::inventory",
        "apple_speech/__init__.py::start",
        "apple_speech/__init__.py::transcribe",
        # Every runtime audio conversion now converges here so the authenticated
        # bundled image stays bound until spawn. The executable is either that
        # digest-verified image or a fixed-directory system candidate; the three
        # current callers pass fixed ffmpeg flags and positional audio/temp paths,
        # never a shell, custom cwd, or agent-controlled environment. A hostile path
        # can only name a bad input, not a second command. `_SPAWN_NAMES` propagates
        # this audit through the generic helper, so each caller remains independently
        # reviewed and a future caller fails the gate until it is classified.
        "transcribe_ffmpeg.py::_create_ffmpeg_subprocess",
        # The macOS authenticity oracle for the bundled ffmpeg: spawns the
        # absolute /usr/bin/codesign (never PATH) with constant flags and a
        # requirement string built from a module-level team-ID constant. The
        # only variable argument is the path of the process-private snapshot
        # (`/proc/self/fd/N`-style descriptor or the 0o500 snapshot dir this
        # module itself just wrote and digest-verified); no agent influence
        # over command, args, cwd, or env. It cannot route through
        # sandboxed_spawn_argv: codesign must read the system trust store and
        # evaluate the Apple certificate chain, which the OS sandbox denies.
        "transcribe_ffmpeg.py::_macos_developer_id_authentic",
        # NOT a subprocess spawn: ``asyncio.run`` drives a coroutine; no process is spawned.
        "speech_providers.py::_run",
        # `_pcm_via_ffmpeg` decodes a container the stdlib cannot read (a Slack
        # voice memo's ogg/Opus, an uploaded m4a) down to the 16 kHz mono PCM the
        # recogniser takes. Fixed argv, ffmpeg only; the sole variable part is a
        # positional audio path that `_is_sensitive_audio_path` has already
        # cleared, so a hostile value can only name a bad file, not a command.
        # (`audio_exceeds_secs`, the meetings import route's duration probe, is
        # the same ffmpeg on the same class of path and routes through
        # `_create_ffmpeg_subprocess` above; `_SPAWN_NAMES` propagates the audit
        # to each caller, so it is classified here like the other three: a null
        # decode with fixed flags, `-t` bounded at the duration cap, no output
        # file at all (`-f null -`), and the only variable argv element a
        # positional path that `_vet_audio_file` validated and the route then
        # snapshot-copied via `pinned_fs` into its own 0700 directory.)
        "transcribe_local.py::_pcm_via_ffmpeg",
        "transcribe.py::audio_exceeds_secs",
        # The two spawns that split an over-cap recording for the meetings import
        # route, both ffmpeg-only through `_create_ffmpeg_subprocess` above, so
        # `_SPAWN_NAMES` propagates the same audit and both are classified here.
        # `_detect_silence_ends` is a null decode (`-f null -`) with the fixed
        # `silencedetect` filter and no output file; `_extract_segment` decodes one
        # `-ss`/`-t` span to a 16 kHz mono WAV in the route's own 0700 snapshot dir.
        # In both the only variable argv element is the positional input, which the
        # route hands in as the process-private pinned descriptor path
        # (`/dev/fd/N`) of the snapshot it already validated and copied: a hostile
        # value can only name a bad input, never a second command, and the output
        # path (`_extract_segment`) is a gateway-chosen name under the snapshot dir,
        # not agent input. `_registered_clip` reuses `_extract_segment` to give a
        # registered STT provider a WAV copy: same fixed flags, the input is the
        # clip `transcribe_audio` already path-checked, and the output a fresh
        # mkstemp name.
        "transcribe.py::_detect_silence_ends",
        "transcribe.py::_extract_segment",
        "transcribe_aws.py::_transcribe_aws",
        # The build probe executes the same authenticated image with the single
        # fixed `-version` argument; it accepts no external input at all. Both
        # streams are CAPTURED rather than discarded, so a refusal can name itself
        # in the build log, and are decoded with errors="replace" because a loader
        # complaint arrives in the host's console encoding.
        "transcribe_ffmpeg.py::_packaged_ffmpeg_version_probe",
        # Enumerating the host speech engine's voices. The whole argv is fixed
        # by this module: the binary comes from ``trusted_system_bin`` (a system
        # directory, resolved WITHOUT consulting PATH, so a shim in an
        # agent-writable directory cannot be reached), and the arguments are
        # module constants: ``-v ?`` for ``say``, ``--voices`` for
        # ``espeak-ng``, or a constant base64 ``-EncodedCommand`` for Windows
        # PowerShell. Nothing from the agent, the model, or user config enters
        # the command, no stdin is written, and the output is only parsed.
        # It stands on those properties ALONE, and deliberately not by analogy to
        # the synthesis path: that path always goes through
        # ``sandboxed_spawn_argv_async``, claiming the first-party carve-out only
        # on the SAPI branch, so citing it here would teach the next reader an
        # invariant the tree does not have. What makes this probe benign is that
        # it parses no untrusted text, while synthesis parses a reply the model
        # wrote, which is exactly why synthesis is confined and this is not.
        # Fixed argv + trusted-directory binary + read-only output ⇒ benign, not
        # routed.
        "voice_reply.py::list_system_voices",
    }
)
