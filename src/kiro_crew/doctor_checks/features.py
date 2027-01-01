"""Optional in-process feature rows of ``kirocrew doctor``: vector memory, speech,
saved prompts.

A prerequisite of a feature this install runs is an issue: the embedding runtime on a
platform that ships one, an unusable custom embedding model, the recogniser and audio
decoder of an enabled speech-to-text provider where the install ships them (a desktop
release, off Windows), a local recogniser that is installed but cannot run (off
Windows), and a selected Apple speech provider the host cannot run (on every
platform). An optional accelerator, a cloud extra, weights fetched on first use, or a
recogniser or decoder an install does not ship is a note. So is a saved prompt a
built-in command shadows.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import platform as _plat
import sys
from typing import TYPE_CHECKING

from kiro_crew import cli_doctor
from kiro_crew.doctor_checks import confinement

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.config import KiroCrewConfig


def _os_fix_hint(mac: str, linux: str, windows: str | None = None) -> str:
    """Return the OS-appropriate Fix hint (brew on macOS, the *windows* arm on
    Windows, else Linux guidance).

    Without a Windows arm Windows would fall through to the Linux text, telling a
    Windows user to ``pipx``/drop a static build in ``~/.local/bin``, neither of
    which applies. When *windows* is omitted the Linux text is still used, so
    callers only pass it where a Windows-specific remedy exists.
    """
    if _plat.system() == "Darwin":
        return mac
    if windows is not None and _plat.system() == "Windows":
        return windows
    return linux


# Where the Speech-to-Text controls live in the dashboard: a section of the Voice
# tab, not a tab of its own. The labels are the English catalog's
# ``settings.tabs.voice.label`` and ``pages.settings.voicePanel.speech_to_text``.
_STT_SETTINGS_PATH = "Settings → Voice → Speech-to-Text"

# The Linux arm of the missing-ffmpeg remedy, a module constant so the test can hold
# it against the resolver's real search set. It must not name ``~/.local/bin``, which
# ``transcribe._find_ffmpeg`` deliberately never searches (``_ffmpeg_candidate_dirs``
# documents leaving it out: a generic user-writable PATH dir would let agent-written
# code run as the gateway), because a user who follows that advice still ends at
# "not found".
# Name only remedies that actually resolve: the dashboard's decoder download
# installs into the digest-verified store ``_find_ffmpeg`` checks last and needs
# no PATH reasoning (the working fix on distros with no packaged ffmpeg, e.g.
# AL2023 — pinned artifacts exist for x86_64 and aarch64, the Linux ISAs the
# desktop matrix ships; on any other ISA the fetch is refused and the second
# clause is the remedy), and ``/usr/local/bin`` is both a real
# ``_FFMPEG_CANDIDATE_DIRS`` entry and the conventional manual-install prefix.
_FFMPEG_LINUX_HINT = (
    f"download the audio decoder from the dashboard ({_STT_SETTINGS_PATH}), "
    "or install ffmpeg into /usr/local/bin"
)

# The Windows arm of the same rule. It must not name ``winget install Gyan.FFmpeg``:
# winget lays that package out under ``%LOCALAPPDATA%\Microsoft\WinGet\Packages\
# Gyan.FFmpeg_<source>\ffmpeg-<version>-full_build\bin`` with a link in
# ``WinGet\Links``, and ``_ffmpeg_candidate_dirs`` searches neither (``Links`` holds
# every portable package's executables, a generic user-writable directory). The
# download has a pinned windows-x86_64 artifact; on any other ISA it is refused and
# the second clause, a real ``_FFMPEG_CANDIDATE_DIRS`` entry, is the remedy.
_FFMPEG_WINDOWS_HINT = (
    f"download the audio decoder from the dashboard ({_STT_SETTINGS_PATH}), "
    "or install ffmpeg into %ProgramFiles%\\ffmpeg\\bin"
)


def _embedding_model_refusal(path: Path) -> list[str]:
    """The reasons the loader refuses the model file at *path*; empty when it does not.

    Asks the loader's own file check (:func:`_model_file_stamp_unaliased`), which opens
    the file and judges it but loads nothing, and returns the text of what it logs.
    A file the check cannot open is not a refusal: the model row already says so.
    """
    from kiro_crew.embeddings import _model_file_stamp_unaliased

    held = logging.handlers.BufferingHandler(capacity=16)
    loader_log = logging.getLogger("kiro_crew.embeddings")
    saved_level, saved_propagate = loader_log.level, loader_log.propagate
    if not loader_log.isEnabledFor(logging.ERROR):
        loader_log.setLevel(logging.ERROR)
        loader_log.propagate = False
    loader_log.addHandler(held)
    try:
        refused = _model_file_stamp_unaliased(path) is None
    except OSError:
        refused = False
    finally:
        loader_log.removeHandler(held)
        loader_log.setLevel(saved_level)
        loader_log.propagate = saved_propagate
    if not refused:
        return []
    return [r.getMessage() for r in held.buffer if r.levelno >= logging.ERROR]


def _doctor_model_refused(path: Path, issues: list[str]) -> None:
    """Print the ``model load`` row when the loader refuses the model file at *path*.

    The loader logs the refusal and returns no model, after which every memory is
    stored without a vector and recall reads words only. Nothing else reports it.
    Skipped while an Ollama server makes the vectors, since the file is not opened then.
    """
    from kiro_crew.embeddings import ollama_backend_selected

    if ollama_backend_selected():
        return
    reasons = _embedding_model_refusal(path)
    if not reasons:
        return
    print("  model load:  ❌ the loader refuses this model file")
    for reason in reasons:
        print(f"               {reason}")
    print("               Until it loads, meaning-based recall, duplicate folding and the lesson")
    print("               topic index fall back to word matching, and new memories get no vector.")
    issues.append("embedding model refused")


def _doctor_vector_memory(issues: list[str]) -> None:
    """Render the ``Vector Memory (in-process embeddings)`` section.

    With ``memory.embedding_provider: "ollama_http"`` neither the in-process
    runtime nor its model file is used, so neither is loaded, judged or fetched
    here, nor is its lib path noted, and their rows say only that; whether the
    Ollama server serves is not this section's to claim.
    """
    from kiro_crew.embeddings import ollama_backend_selected

    print("\nVector Memory (in-process embeddings)")
    server_backend = ollama_backend_selected()

    # Through the startup leaf's rule for what counts as an override, so the
    # report and the loader cannot disagree about which directory the libs came
    # from: a bundled directory inherited from another Kiro Crew process is not
    # one. Entry preludes remove that value before doctor runs, so the startup
    # record preserves the raw value for this diagnostic.
    _lib_path_raw = os.environ.get(cli_doctor._LIB_PATH_ENV)
    _lib_path_from_startup_record = False
    if _lib_path_raw is None:
        _lib_path_raw = cli_doctor.dropped_inherited_lib_path()
        _lib_path_from_startup_record = _lib_path_raw is not None
    _lib_path_override = cli_doctor.operator_lib_path_override() or ""

    # The loader returns only None when it refuses the runtime; why is in the
    # WARNING it logs. Held for this one call, so the row can say it too.
    refusals = logging.handlers.BufferingHandler(capacity=64)
    loader_log = logging.getLogger("kiro_crew.embeddings")  # embeddings_native's logger
    saved_level, saved_propagate = loader_log.level, loader_log.propagate
    if not loader_log.isEnabledFor(logging.WARNING):
        # A quieter agent.log_level would drop it: record it for the buffer alone.
        loader_log.setLevel(logging.WARNING)
        loader_log.propagate = False
    loader_log.addHandler(refusals)
    try:
        runtime_loaded = not server_backend and cli_doctor._load_llama_class() is not None
    finally:
        loader_log.removeHandler(refusals)
        loader_log.setLevel(saved_level)
        loader_log.propagate = saved_propagate
    if server_backend:
        print("  runtime:     ⏹ not used: memory.embedding_provider is ollama_http")
    elif runtime_loaded:
        print("  runtime:     ✅ vendored llama-cpp-python importable")
    elif cli_doctor._platform_libs_dirname() is None:
        # Designed degradation, not a defect: no vendored native libs exist for
        # this platform (e.g. linux/armv7l or win32/arm64 — Intel Macs are NOT
        # an example, darwin/x86_64 maps to the shipped macos_x86_64) and
        # embeddings_native.py documents the keyword-search fallback. Nothing for the
        # user to fix — don't fail.
        print(
            "  runtime:     ⏹ unsupported platform "
            f"({sys.platform}/{_plat.machine()}) — memory uses keyword search"
        )
    else:
        print("  runtime:     ❌ vendored runtime failed to load")
        # Distinguish an incomplete SHIPPED payload from a load failure on a
        # complete one. Both surface as the same ctypes "base name 'llama' not
        # found", but only the former is a packaging defect the user cannot fix
        # by configuration — and naming the absent files is what stops the
        # diagnosis from being misread as an unsupported architecture.
        #
        # Mirrors the loader's LLAMA_CPP_LIB_PATH exemption: under an override
        # the libs load from the operator's directory, so blaming the bundled
        # tree would send them to reinstall a package they are deliberately not
        # loading from, while saying nothing about the dir that actually failed.
        _plat_dir = cli_doctor._platform_libs_dirname()
        _absent = (
            [] if _lib_path_override else cli_doctor.verify_vendored_libs().get(_plat_dir or "", [])
        )
        if _absent:
            print(f"               Missing native libs for {_plat_dir}: {', '.join(_absent)}")
            print("               This install's vendored llama.cpp is incomplete (packaging")
            print("               defect, not an unsupported platform) — reinstall Kiro Crew")
            print("               from a current release to restore vector memory.")
        elif _lib_path_override and any(
            # The loader's own refusal of the override (agent-writable tree).
            r.getMessage().startswith(f"Refusing {cli_doctor._LIB_PATH_ENV}=")
            for r in refusals.buffer
        ):
            print(f"               {cli_doctor._LIB_PATH_ENV} is set but refused, so nothing")
            print("               loads from it and memory falls back to keyword search:")
        elif _lib_path_override:
            print(f"               {cli_doctor._LIB_PATH_ENV} is set — the libs load from")
            print(f"               {_lib_path_override}, not the bundled tree.")
            print("               Verify that directory holds a complete llama.cpp closure.")
        if not _absent:
            # Missing files are named above; any other refusal is named only in
            # the loader's record, so the row repeats it. Unwrapped: it can name a
            # path, and a wrapped path pastes as two fragments.
            for record in refusals.buffer:
                if record.levelno >= logging.WARNING:
                    reason = record.getMessage()
                    if record.exc_info and record.exc_info[1] is not None:
                        reason = f"{reason}: {record.exc_info[1]}"
                    print(f"               {reason}")
        issues.append("embedding runtime")

    if not server_backend and _lib_path_raw is not None and not _lib_path_override:
        # Set, yet not an override by the shared rule: a bundled directory of
        # some Kiro Crew install or an empty value. This remains a note rather
        # than an issue because this install uses its own bundled tree.
        shown = _lib_path_raw or "(empty)"
        print(f"  lib path:    ⏹ {cli_doctor._LIB_PATH_ENV}={shown}")
        if not _lib_path_raw:
            # Empty on either path: the record only establishes it was empty and
            # removed, so neither spelling may claim inheritance.
            if _lib_path_from_startup_record:
                print("               was empty and removed at startup; treated as unset.")
            else:
                print("               is empty, so it is treated as unset.")
        elif _lib_path_from_startup_record:
            print("               inherited from another Kiro Crew process and removed at startup.")
        else:
            print("               is ignored; this install uses its own bundled tree.")
        print("               To override, point it at a directory of your own.")

    # FAISS is an optional accelerator — never a dependency, on any platform.
    # Without it, episodic recall uses the stdlib cosine fallback (correct, just
    # slower on a large store). Report it as an informational note, never an
    # issue, so the user knows the speed-up exists without doctor failing.
    try:
        import faiss  # noqa: F401

        print("  faiss:       ✅ vector-search accelerator installed")
    except ImportError:
        print(
            "  faiss:       ⏹ not installed (optional) — episodic recall uses "
            "the stdlib fallback; installing faiss-cpu accelerates it"
        )
        # The command names THIS interpreter, not a bare `pip`. On a packaged or
        # minimal install the gateway's python is not what a bare `pip` resolves
        # to -- it may not be on PATH under that name at all -- so the wheel
        # lands somewhere this process never imports from, and the next doctor
        # run prints the identical advice with no sign the install missed.
        #
        # Printed only where that command can actually run. On the bundled
        # desktop interpreter it would write into the code-signed bundle, which
        # breaks later launches and is discarded on the next app update, so
        # naming it there is worse advice than naming nothing. The dashboard's
        # install card offers no command in the same state.
        if cli_doctor.pip_install_channel_available():
            print(f"               Install: {cli_doctor.pip_install_command_for('faiss-cpu')}")

    if not server_backend:
        _custom = cli_doctor.resolve_custom_model()
        if _custom is not None:
            # A custom model is configured. Never suggest the CDN here: the default
            # model is deliberately not downloaded in this mode, so its reachability
            # is irrelevant and pointing at it would be misleading advice.
            if _custom.error:
                print(f"  model:       ❌ custom model unusable — {_custom.error}")
                issues.append("custom embedding model unusable")
            elif cli_doctor.model_file_present():
                print(f"  model:       ✅ {_custom.path} (custom)")
                print(f"  vector space: {_custom.model_id} @ {_custom.dim}d")
                _doctor_model_refused(_custom.path, issues)
            else:
                print(f"  model:       ❌ custom model not readable: {_custom.path}")
                issues.append("custom embedding model unreadable")
        elif cli_doctor.model_file_present():
            print(f"  model:       ✅ {cli_doctor.default_model_path()}")
            _doctor_model_refused(cli_doctor.default_model_path(), issues)
        else:
            print("  model:       ⏹ not downloaded yet (downloads in background on gateway start)")
            cli_doctor._doctor_model_url_reachable(issues)
    else:
        print("  model:       ⏹ not used: memory.embedding_provider is ollama_http")

    print("  embeddings:  ✅ always-on")


def _doctor_memory_index(cfg: KiroCrewConfig) -> None:
    """One note under Vector Memory when the memory index is switched on but its
    ``local`` backend cannot load usearch, so recall still reads every memory.

    A note, never an issue: the full read is the correct answer, only slower. It
    prints nothing while ``memory.index.mode`` is ``off`` or another backend is
    chosen, since neither needs the extra.
    """
    index = cfg.memory.index
    if index.mode == "off" or index.backend != "local":
        return
    try:
        import usearch.index  # noqa: F401
    except ImportError:
        print(
            f"  index:       ⏹ memory.index.mode is '{index.mode}' but the memory-index "
            "extra is missing — recall reads every memory"
        )
        if cli_doctor.pip_install_channel_available():
            print(f"               Install: {cli_doctor.pip_install_command('memory-index')}")
        return
    print(f"  index:       ✅ memory index '{index.mode}' (local backend)")


def _doctor_speech_to_text(cfg: KiroCrewConfig, issues: list[str]) -> None:
    """Render the ``Speech-to-Text`` section: the recogniser, its model, the audio
    decoder, and the cloud or on-device provider's own prerequisites."""
    print("\nSpeech-to-Text")
    stt_active = cfg.stt.enabled

    if not stt_active:
        print(f"  status:      ⏹ disabled (enable from dashboard → {_STT_SETTINGS_PATH})")
    else:
        print(f"  provider:    ✅ {cfg.stt.provider}")

    # STT is enabled by default, but a CLI or source install does not pull in the
    # optional voice extra or a system ffmpeg, so a gap there is a note with its
    # install hint and never fails doctor. Only a desktop release that ships both
    # parts (build-gated) is broken without them, so that gap stays a hard issue.
    # Windows keeps its historical non-fatal report everywhere.
    stt_fatal = not cli_doctor.platform_compat.IS_WINDOWS and cli_doctor.bundle_carries_decoder()
    stt_mark = "❌" if stt_fatal else "⚠️ "

    if stt_active and cfg.stt.provider == "local":
        engine = cli_doctor.availability_detail(cfg.stt)
        if engine.ok:
            print("  engine:      ✅ local recogniser loadable (whisper.cpp, in-process)")
        else:
            # Only "not installed" is optional. A recogniser that is installed but
            # cannot run (import, CPU or load failure) is still broken on POSIX.
            not_installed = engine.code in (
                cli_doctor.stt.CODE_EXTRA_MISSING,
                cli_doctor.stt.CODE_NO_WHEEL,
            )
            engine_fatal = stt_fatal or (
                not cli_doctor.platform_compat.IS_WINDOWS and not not_installed
            )
            engine_mark = "❌" if engine_fatal else stt_mark
            print(f"  engine:      {engine_mark} {engine.detail}")
            if engine_fatal:
                issues.append(f"speech recogniser ({engine.code})")
        # The weights are fetched on first use, so "not downloaded" is the normal
        # first-run state and never an issue. Naming the size is the useful part,
        # because that transfer is what a first dictation waits on.
        model = cli_doctor.stt.resolve_model(cfg.stt.model)
        if cli_doctor.stt.is_present(model):
            print(
                f"  model:       ✅ {model.name} at {cli_doctor.stt.models_dir() / model.filename}"
            )
        else:
            print(
                f"  model:       ⏹ {model.name} not downloaded yet "
                f"({model.size_bytes // 1_000_000} MB, fetched on first use)"
            )

    cli_doctor.ensure_ffmpeg_in_path()
    # The same resolver the transcode path uses, so what doctor REPORTS is what would
    # actually be exec'd. A bare `which` here reported a PATH-chosen ffmpeg that
    # `_find_ffmpeg` would decline, which is the more misleading of the two failures.
    ffmpeg_bin = cli_doctor._find_ffmpeg()
    if ffmpeg_bin:
        # The resolved path can contain a username or a credential-bearing mount
        # name. Doctor only needs to confirm the exact resolver found a decoder.
        print("  ffmpeg:      ✅ available")
    elif (
        stt_active
        and cli_doctor.platform_compat.IS_MACOS
        and confinement._doctor_vantage_confined()
    ):
        # Every macOS decoder but a fixed system one runs from a snapshot staged under
        # a root the agent sandbox denies, so a miss there looks the same as that denial.
        print("  ffmpeg:      ⏭  not checkable from this shell")
        print("               Run `kirocrew doctor` from your own terminal to check the decoder.")
    elif stt_active:
        # A prerequisite of every provider, not of one of them: a Slack voice memo
        # arrives as ogg/Opus and the dashboard records webm, so the only input
        # that reaches a recogniser without ffmpeg is a 16 kHz mono WAV.
        print(f"  ffmpeg:      {stt_mark} not found")
        if cli_doctor.bundle_carries_decoder():
            print("               Fix: reinstall Kiro Crew (the bundled audio decoder is missing)")
        else:
            print(
                "               Fix: "
                + _os_fix_hint(
                    "brew install ffmpeg",
                    _FFMPEG_LINUX_HINT,
                    windows=_FFMPEG_WINDOWS_HINT,
                )
            )
        if stt_fatal:
            issues.append("ffmpeg")
    else:
        print("  ffmpeg:      ⏭  not installed (not needed)")

    # Cloud transcription (AWS Transcribe) is an OPTIONAL feature requiring
    # user-provided AWS credentials and the `amazon-transcribe`/`boto3` extras.
    # It is never a hard failure on a standard install — report gracefully.
    if stt_active and cfg.stt.provider == "transcribe":
        try:
            import amazon_transcribe.client  # noqa: F401

            print("  transcribe:  ✅ amazon_transcribe importable (optional)")
        except ImportError:
            print("  transcribe:  ⏹ optional cloud STT not installed")
            # Same reasoning as the faiss line above: this process imports the
            # package, so the command has to name this interpreter, and it is
            # printed only where that command can actually run.
            if cli_doctor.pip_install_channel_available():
                print(f"               Install: {cli_doctor.pip_install_command('voice-aws')}")

        try:
            import boto3  # noqa: F401

            print("  boto3:       ✅ importable (optional)")
        except ImportError:
            print("  boto3:       ⏹ optional AWS SDK not installed")
            if cli_doctor.pip_install_channel_available():
                print(f"               Install: {cli_doctor.pip_install_command('voice-aws')}")

    # Apple's on-device speech is a host capability rather than an install, so the
    # only useful thing to print is the reason it cannot run. Reaching a not-ok
    # state here means the operator selected a provider this machine does not
    # support, which is a real configuration fault and not a first-run state.
    #
    # Deliberately fatal on EVERY platform, so it does not take the Windows
    # downgrade above. That carve-out exists for prerequisites a user can simply
    # install; this is a provider that cannot be made to work on the host at all,
    # and reporting it as a note would have `kirocrew doctor` exit 0 on a
    # configuration that can only ever fail at the first recording.
    if stt_active and cfg.stt.provider == "apple":
        apple = cli_doctor.availability_detail(cfg.stt)
        if apple.ok:
            print("  apple:       ✅ on-device SpeechAnalyzer available")
        else:
            print(f"  apple:       ❌ {apple.detail}")
            issues.append(f"apple speech ({apple.code})")


def _doctor_saved_prompts() -> None:
    """Render the ``Saved prompts`` section, only when a prompt there cannot run.

    A ``slash_command`` prompt named after a built-in command never runs: typing
    the name runs the command. A prompt saved as UTF-16 or UTF-32 is never read
    as one. Each is a rename or a re-save for the user, never an issue. Each
    printed token is token-shaped, so it holds only letters, digits and
    hyphens; the file name is printed as it is on disk.
    """
    from kiro_crew import quick_prompts

    shadowed = quick_prompts.reserved_user_prompts()
    wide = quick_prompts.wide_encoded_user_prompts()
    if not shadowed and not wide:
        return
    print("\nSaved prompts")
    for path in shadowed:
        token = f"/{path.stem.lower()}"
        print(
            f"  {token + ':':<13}⚠️  ~/.kiro/prompts/{path.name} never runs: "
            f"{token} is a built-in command"
        )
        # Lowercase: a prompt is read as ``<token>.md``, so ``Fork-prompt.md``
        # would still not load on a case-sensitive filesystem.
        print(f"               Fix: rename the file, for example to {token[1:]}-prompt.md")
    for path, reason in wide:
        token = f"/{path.stem.lower()}"
        print(f"  {token + ':':<13}⚠  ~/.kiro/prompts/{path.name} never runs as {token}: {reason}")
