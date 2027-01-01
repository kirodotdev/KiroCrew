"""CLI setup subcommand — interactive config wizard (channel credentials are opt-in)."""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from zoneinfo import ZoneInfo

from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from kiro_crew import platform_compat, slack_manifest
from kiro_crew.agent_sdk import kas_bundle
from kiro_crew.cli_chat import _ensure_default_agent_in_config
from kiro_crew.cli_setup_chat_folder import dashboard_chat_folder_lines
from kiro_crew.cli_setup_progress import SetupProgress, abort_message, rerun_command
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import (
    _WORKSPACE_DIR_NAME,
    CRED_OWNER_ID,
    CRED_SLACK_APP_TOKEN,
    CRED_SLACK_BOT_TOKEN,
    ConfigReadError,
    EnvFileWideEncodingError,
    _create_workspace_root,
    _default_workspace_base,
    _env_name_key,
    _read_saved_workspace_dir,
    _workspace_dir_file,
    coerce_config_field,
    config_path,
    env_path,
    normalize_workspace_path,
    read_config_text,
    read_env_text,
    resolve_env_credential,
    unsandboxed_exec_declared,
    unsandboxed_exec_platform_default,
    update_config_locked,
)
from kiro_crew.config.superseded_defaults import ack_explicit_write
from kiro_crew.constants import MIN_NODE_VERSION, format_node_version
from kiro_crew.dashboard.urls import _resolve_hostname_bounded
from kiro_crew.hidden_leaf_staging import EnvStagingRefused
from kiro_crew.host_timezone import LOCAL_TIMEZONE, detect_host_timezone, is_local_timezone
from kiro_crew.sandbox import (
    CONTAINER_APPARMOR_GUIDE_URL,
    REMEDY_APPARMOR_USERNS,
    REMEDY_CONTAINER_APPARMOR_USERNS,
    REMEDY_USERNS_CAP_ZERO,
    configured_sandbox_mode,
    effective_sandbox_mode,
    unavailable_kind,
    unavailable_remedy,
)
from kiro_crew.secrets.migrate import _env_lock_path
from kiro_crew.security import redact
from kiro_crew.sel import sel
from kiro_crew.skills import remove_retired_conductor_skill
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.validation import USER_ID_RE


def _get_alias() -> str:
    """Return the user's login name, which names the Slack app.

    A ``domain\\user`` ``USER`` (Win32-OpenSSH, domain account) gives ``user``.
    """
    from kiro_crew.snapshot import plain_account_name

    alias = plain_account_name(os.environ.get("USER") or "")
    if not alias:
        try:
            alias = os.getlogin()
        except OSError:
            pass
    if not alias:
        try:
            alias = input("  Your username (e.g. johndoe): ").strip()
        except (EOFError, UnicodeDecodeError):
            # stdin at EOF or not decodable: no answer, so the error below.
            alias = ""
    if not alias:
        print(
            "❌ Cannot determine username. Set $USER or re-run with "
            "`kirocrew manifest --alias <alias>`.",
            file=sys.stderr,
        )
        sys.exit(1)
    return alias


def _manifest_features() -> frozenset[str]:
    """The Slack Code switches the saved config turns on (none if it cannot load).

    The CLI renders the SAME manifest the dashboard serves for this install, so an
    existing app updated from either one asks Slack for the same scopes.
    """
    from kiro_crew.slack.features import manifest_features

    try:
        return manifest_features(KiroCrewConfig.load())
    except Exception:
        return frozenset()


def _manifest(alias: str | None = None, output: str | None = None, url: bool = False) -> None:
    """Render slack-manifest.yaml with the user's alias and Slack Code switches."""

    alias = alias or _get_alias()
    if not slack_manifest.valid_alias(alias):
        print(
            "❌ Invalid alias — must be alphanumeric, hyphens, or underscores only, "
            f"at most {slack_manifest.ALIAS_MAX} characters.",
            file=sys.stderr,
        )
        sys.exit(1)
    features = _manifest_features()
    try:
        rendered = slack_manifest.render(alias, features=features)
    except FileNotFoundError:
        print("❌ Cannot find slack-manifest.yaml", file=sys.stderr)
        sys.exit(1)
    command = slack_manifest.slash_command(alias)
    switches = ", ".join(f"slack.{f}" for f in slack_manifest.FEATURES if f in features)
    hint = (
        f"   Slash command: /{command} — the gateway answers it as soon as the app is installed.\n"
        f"   Save the name so help text and manifest updates keep it (applies live, no restart):\n"
        f"   kirocrew config set slack.command {command}\n"
        f"   Slack Code switches rendered: {switches or 'none'}\n"
    )
    if url:
        print("\n🔗 Click to create your Slack app:\n")
        print(f"{slack_manifest.deep_link(alias, features)}\n")
        print(hint)
    elif output:
        out = Path(output)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            # A directory at the path, a file where a folder should be or a
            # read-only target: one line, not a traceback.
            shown = safe_terminal_line(str(output))
            reason = safe_terminal_line(str(exc.strerror or exc))
            print(f"❌ Could not write {shown}: {reason}", file=sys.stderr)
            sys.exit(1)
        print(f"✅ Manifest written to {output} (name: KiroCrew-{alias})")  # brand-ok
        print(hint)
    else:
        print(rendered)
        print(hint, file=sys.stderr)


def _fix_shell_profiles() -> None:
    """Remove stale KiroCrew PATH entries from shell profiles."""
    home = Path.home()
    profiles = [
        home / ".zshrc",
        home / ".bashrc",
        home / ".bash_profile",
        home / ".profile",
    ]
    stale_markers = [
        ".kirocrew-app",
    ]
    cleaned_profiles: list[str] = []
    for profile in profiles:
        if not profile.is_file():
            continue
        try:
            lines = profile.read_text(encoding="utf-8").splitlines(keepends=True)
            cleaned = []
            removed = False
            for line in lines:
                if any(m in line for m in stale_markers) and "PATH" in line:
                    removed = True
                    continue
                cleaned.append(line)
            if removed:
                profile.write_text("".join(cleaned), encoding="utf-8")
                print(f"  🔧 Cleaned stale Kiro Crew PATH from {profile.name}")
                cleaned_profiles.append(profile.name)
        except OSError:
            pass
    if cleaned_profiles:
        sources = " or ".join(f"`source ~/{p}`" for p in cleaned_profiles)
        print(f"  ⚠️  Run {sources} or open a new terminal for PATH changes to take effect.")


def _ensure_prerequisites() -> bool:
    """Report on optional prerequisites resolved from PATH.

    The public build's agent backend is ``kiro-cli``. This performs no installs
    and never blocks setup — it only prints guidance for tooling that is missing
    from PATH. Always returns True so setup proceeds.
    """
    header_printed = False

    def _header() -> None:
        nonlocal header_printed
        if not header_printed:
            print("── Prerequisites ──\n")
            header_printed = True

    # Node is required for the dashboard build (and for MCP servers shipped as
    # npm packages, e.g. the Playwright browser MCP). On the KAS bundle route the
    # engine runs the Node its bundle ships, so `kirocrew doctor`'s node row
    # calls a missing one not needed, and setup says the same.
    if not shutil.which("node"):
        _header()
        if kas_bundle.kas_selected_for_every_role():
            engine = kas_bundle.installed_bundle()
            own = f"Node {engine.node_version}" if engine and engine.node_version else "Node"
            print(f"  ⏭  node not on PATH; not needed (KAS runs its engine bundle's own {own})\n")
        else:
            print(
                f"  ⚠️  node not found on PATH — install Node.js >= v{format_node_version(MIN_NODE_VERSION)} from https://nodejs.org\n"
            )

    # Every KAS chat runs Crew's own engine on Crew's own sign-in, so setup names
    # that sign-in, never kiro-cli, in every edition.
    if not _crew_signed_in():
        _header()
        print(
            "  ℹ️  Kiro is not signed in. Sign in on the dashboard's Kiro account page, "
            "or run 'kirocrew kas login'.\n"
        )

    return True


def _crew_signed_in() -> bool:
    """Whether Kiro Crew's own sign-in serves the engine. True when unknown: a hint
    that cannot be checked is not printed."""
    try:
        from kiro_crew.agent_sdk.engine_sign_in import NONE, engine_sign_in

        return engine_sign_in(warn=False).kind != NONE
    except Exception:  # noqa: BLE001 - an unreadable vault prints no hint
        return True


def _find_electron_dir() -> Path | None:
    """Locate the in-repo electron app sources (website/electron).

    The pip-installed package does NOT ship the desktop-app sources, so this
    only resolves from a source checkout: first via KIROCREW_PROJECT_DIR, then
    by walking up from this module's location and the cwd.
    """
    candidates = []
    proj = os.environ.get("KIROCREW_PROJECT_DIR")
    if proj:
        candidates.append(Path(proj))
    for base in (Path(__file__).resolve(), Path.cwd()):
        for parent in [base] + list(base.parents):
            candidates.append(parent)
    seen = set()
    for root in candidates:
        if root in seen:
            continue
        seen.add(root)
        electron_dir = root / "website" / "electron"
        if electron_dir.is_dir():
            return electron_dir
    return None


def _print_no_desktop_sources() -> None:
    print("  ⚠️  Desktop app sources not found, so there is nothing to build.")
    print("     If you are running the packaged desktop app, you already have it.")
    print(
        "     To build it from source, run setup from a source checkout "
        "or run `make desktop` there."
    )


def _run_desktop_build_step(label: str, cmd: list[str], cwd: Path, timeout: int) -> bool:
    """Run one desktop-app build command; print why it failed and return False."""
    try:
        result = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            # npm and electron-builder are node programs: their pipes carry
            # UTF-8, not the locale's code page.
            **UTF8_TEXT,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        print(f"  ❌ {label} timed out after {timeout}s.")
        print("     Check your network and re-run: kirocrew setup --electron-only")
        return False
    except OSError as exc:
        print(f"  ❌ {label} could not start: {exc}")
        return False
    if result.returncode != 0:
        # npm / electron-builder print the failing error LAST: redact the whole
        # stream (it can echo registry URLs with tokens), then keep the tail.
        print(f"  ❌ {label} failed: {redact(result.stderr.strip())[-200:]}")
        return False
    return True


def _setup_electron() -> bool:
    """Build and install the Kiro Crew desktop app (macOS only).

    Returns False when the install was attempted and failed, so
    ``setup --electron-only`` can exit non-zero. A platform without the app and
    a packaged install with no sources to build are not failures.
    """
    if platform.system() != "Darwin":
        print("  ⚠️  Kiro Crew desktop app is only available on macOS.")
        return True

    electron_dir = _find_electron_dir()
    if electron_dir is None:
        _print_no_desktop_sources()
        return True

    if not shutil.which("node"):
        print("  ❌ Node.js not found — required to build the desktop app.")
        print("     Install Node.js and re-run: kirocrew setup --electron-only")
        return False

    print("  🔨 Building Kiro Crew desktop app…")
    if not _run_desktop_build_step(
        "npm install",
        ["npm", "install", "--no-audit", "--no-fund", "--loglevel=error"],
        electron_dir,
        120,
    ):
        return False
    if not _run_desktop_build_step(
        "Electron build",
        ["npx", "electron-builder", "--mac", "--dir"],
        electron_dir,
        300,
    ):
        return False

    arch = "mac-arm64" if platform.machine() == "arm64" else "mac"
    app_src = electron_dir / "dist" / arch / "KiroCrew.app"
    if not app_src.is_dir():
        for candidate in ("mac-arm64", "mac", "mac-x64"):
            app_src = electron_dir / "dist" / candidate / "KiroCrew.app"
            if app_src.is_dir():
                break
    if not app_src.is_dir():
        print("  ❌ Build succeeded but KiroCrew.app not found in dist/")
        return False

    app_dest = Path.home() / "Applications" / "KiroCrew.app"
    app_dest.parent.mkdir(parents=True, exist_ok=True)
    if app_dest.is_dir():
        shutil.rmtree(app_dest)
    shutil.copytree(str(app_src), str(app_dest))
    print("  ✅ KiroCrew.app installed to ~/Applications")
    print("     Launch via Spotlight (⌘+Space → KiroCrew) or Finder → ~/Applications")
    return True


def _setup(
    agent_only: bool = False,
    electron_only: bool = False,
    clean: bool = False,
    slack: bool = False,
    whatsapp: bool = False,
) -> None:
    """Install agent config and optionally configure credentials."""
    from kiro_crew.mcp_file_save import finish_interrupted

    finish_interrupted()
    progress = SetupProgress()
    try:
        _setup_impl(
            agent_only=agent_only,
            electron_only=electron_only,
            clean=clean,
            slack=slack,
            whatsapp=whatsapp,
            _progress=progress,
        )
    except _SetupAborted as exc:
        # A closed/piped stdin mid-wizard. A clean message instead of a stack
        # trace at whichever prompt hit it first — every guarded prompt raises,
        # so the exit point is deterministic — naming the steps it did not
        # finish and the command that finishes them. Bare `input()` calls still
        # exist in some steps and traceback the old way; converting them all is
        # a sweep for its own change. Exit 1 so a provisioning script can tell
        # a setup that stopped from one that finished.
        command = rerun_command(agent_only=agent_only, clean=clean, slack=slack, whatsapp=whatsapp)
        print(abort_message(str(exc), progress, command))
        sys.exit(1)


def _setup_impl(
    agent_only: bool = False,
    electron_only: bool = False,
    clean: bool = False,
    slack: bool = False,
    whatsapp: bool = False,
    _progress: SetupProgress | None = None,
) -> None:
    from kiro_crew.agent import (  # circular import: agent imports cli
        CrewConfigUnreadable,
        install_agent,
    )
    from kiro_crew.cli import _project_dir_file  # circular import: cli -> cli_setup -> cli
    from kiro_crew.host_import_ledger import RecordFilesBlocked  # imports agent
    from kiro_crew.unusable_agent_settings import unusable_settings_files

    if electron_only:
        print("── Desktop App ──\n")
        if not _setup_electron():
            # The desktop app was the whole ask: a failed build is a failed run.
            sys.exit(1)
        return

    print("Kiro Crew Setup 👻\n")

    # The steps below, in the order they run, so an abort can name the ones it
    # did not reach. The names are what the user reads in that message.
    progress = _progress if _progress is not None else SetupProgress()
    steps = [] if agent_only else ["workspace folder"]
    steps += ["agent config", "sandbox check"]
    if not agent_only:
        if slack:
            steps += ["Slack tokens", "slash command"]
        if whatsapp:
            steps.append("WhatsApp")
        steps += ["timezone", "dashboard URL"]
        if platform.system() == "Darwin":
            steps.append("desktop app")
        steps.append("AWS launch offer")
    progress.plan(steps)

    # Report on optional prerequisites.
    _ensure_prerequisites()

    # 0. Save project dir so kirocrew works from anywhere
    proj = os.environ.get("KIROCREW_PROJECT_DIR")
    if proj:
        _project_dir_file().parent.mkdir(parents=True, exist_ok=True)
        _project_dir_file().write_text(proj + "\n", encoding="utf-8")
        print(f"  ✅ Project dir saved: {proj}")

    # 1. Choose workspace directory (skip for agent-only — not relevant)
    if not agent_only:
        progress.begin("workspace folder")
        _setup_workspace_dir()

    # 2. Install the agent config
    progress.begin("agent config")
    print("Installing agent config...")
    wrote_out: list[bool] = []
    try:
        agent_path = install_agent(clean=clean, _wrote_out=wrote_out)
    except RecordFilesBlocked as exc:
        sys.exit(f"  ❌ Agent config not written: {exc}, then run this command again.")
    except CrewConfigUnreadable as exc:
        # No spec to keep: nothing is installed until the file is fixed.
        print(f"  ❌ Agent config not installed: {exc}. Then run this command again.")
        sys.exit(1)
    if wrote_out == [False]:
        # The rebuild left the spec as it was: this instance may not rewrite a
        # shared agent home, or the existing spec could not be read. The log
        # names which; reporting it installed would claim a write that did not land.
        print(
            f"  ⚠️  Agent config left unchanged: {agent_path} "
            "(see the log for why it was not rewritten)"
        )
    else:
        print(f"  ✅ Agent installed: {agent_path}")
    for problem in unusable_settings_files():
        print(
            f"  ⚠️  Some agents keep their last settings: {problem}. Then run this command again."
        )

    # 2a. Ensure `kirocrew` is reachable on PATH (the packaged Electron app
    #     doesn't run install.sh) and purge stale predecessor MCP entries left
    #     in the user's global provider config by the rename from the upstream
    #     project. Both run only here, on the explicit setup/migration path.
    from kiro_crew.agent import ensure_kirocrew_on_path
    from kiro_crew.mcp_cleanup import clean_stale_managed_mcp
    from kiro_crew.mcp_file_save import HalfSaved

    # `claim_existing`: this is the explicit setup path, so the user has named
    # THIS install as the one they want `kirocrew` to mean. Gateway startup
    # deliberately does not, so a background start never takes the command away
    # from a working install (see ensure_kirocrew_on_path).
    shim = ensure_kirocrew_on_path(claim_existing=True)
    if shim:
        print(f"  ✅ Linked kirocrew on PATH: {shim}")
    try:
        removed_mcp = clean_stale_managed_mcp()
    except (OSError, HalfSaved) as exc:
        print(f"  ⚠️  Skipped the check for stale MCP entries: {exc}")
        removed_mcp = []
    if removed_mcp:
        print(f"  ✅ Removed stale MCP entries: {', '.join(removed_mcp)}")

    # 2b. Ensure config.json has default KiroCrew agent for fresh installs
    _ensure_default_agent_in_config()

    # 2c. Remove the delegation skill the retired `agent.conductor_skill` flag
    #     generated. Only bytes that generator itself wrote are removed, so a
    #     user skill that happens to share the directory name is left alone.
    _remove_retired_conductor_skill()

    # 2d. Offer the unconfined-exec opt-in on a host with no sandbox backend.
    #     Runs BEFORE the agent-only early return: the servers this unblocks are
    #     the ones install_agent() just wrote, so `--agent-only` needs it too.
    progress.begin("sandbox check")
    no_agent = _setup_sandbox_consent()

    if agent_only:
        # --agent-only returns before the channel steps below, so an explicit
        # channel flag has nothing to act on. Say so instead of dropping it
        # silently, and name each flag the caller actually passed.
        requested = (("--slack", slack), ("--whatsapp", whatsapp))
        for flag in [name for name, on in requested if on]:
            print(
                f"\n  ⚠️  {flag} is ignored with --agent-only. Run "
                f"'kirocrew setup {flag}' for its guided setup."
            )
        print(_NO_AGENT_CLOSING if no_agent else "\n👻 Done! Try: kirocrew gateway")
        return

    # 3. Messaging channels (optional, configured after setup by default).
    #    Channel prompts run only on explicit opt-in (`kirocrew setup --slack`,
    #    `kirocrew setup --whatsapp`); the dashboard and CLI need no channel
    #    credentials, and every channel (Slack, Discord, Telegram, Teams, Webex,
    #    WeCom, WeChat, WhatsApp, iMessage) can be connected later from the
    #    dashboard or its setup guide.
    if slack or whatsapp:
        if slack:
            progress.begin("Slack tokens")
            _setup_slack_tokens()

            # 3b. Slash command name (Slack-only concept)
            progress.begin("slash command")
            _setup_slash_command()
        if whatsapp:
            progress.begin("WhatsApp")
            _setup_whatsapp()
    else:
        print("── Messaging Channels ──\n")
        print("  The dashboard works without any messaging credentials.")
        print("  Connect Slack, Discord, Telegram, Teams, Webex, WeCom, WeChat,")
        print("  WhatsApp, or iMessage (macOS only)")
        print("  later from the dashboard (Settings → Messaging Channels) or run")
        print("  'kirocrew setup --slack' or 'kirocrew setup --whatsapp' for a")
        print("  guided setup.\n")

    # 4. Timezone
    progress.begin("timezone")
    _setup_timezone()

    # 5. Dashboard URL (remote access)
    progress.begin("dashboard URL")
    _maybe_setup_dashboard_url()

    _maybe_setup_custom_domain()

    # 6. Desktop app (macOS only)
    if platform.system() == "Darwin":
        progress.begin("desktop app")
        print("── Desktop App ──\n")
        if _find_electron_dir() is None:
            _print_no_desktop_sources()
            print()
        else:
            answer = (
                _input_or_skip("  Install Kiro Crew desktop app to ~/Applications? [Y/n]: ") or ""
            ).lower()
            if answer in ("", "y", "yes"):
                _setup_electron()
            else:
                print("  ⏭  Skipped. Install later: kirocrew setup --electron-only\n")

    # 7. Cloud (run KiroCrew on the user's own AWS EC2) — optional, delegated.
    progress.begin("AWS launch offer")
    _maybe_setup_cloud()

    # No `&&`: Windows PowerShell 5.1 cannot parse it. The words keep its condition.
    if no_agent:
        print(_NO_AGENT_CLOSING)
    else:
        print(
            "\n👻 Done! Run `kirocrew doctor`; when it reports no issues, run `kirocrew gateway`."
        )


def _builtin_cloud_lane_offered() -> bool:
    """Whether the composed platform offers the built-in ``aws_ec2`` lane.

    Reads the list through ``platform.provisioner_listing``, the same read and
    degraded-seam fallback the Set-up tab is drawn from, so the wizard and the
    tab cannot disagree about whether this deployment offers EC2. Not through
    ``dashboard/handlers_cloud.py``: importing that graph cold kept the terminal
    silent for seconds before this prompt, and an Enter typed into the silence
    answered the prompt before it was ever seen.
    ``PlatformCompositionError`` still propagates, per ``safe_context_call``.
    """
    from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID
    from kiro_crew.platform.provisioner_listing import offered_provisioners

    return any(r.id == BUILTIN_PROVISIONER_ID for r in offered_provisioners())


def _maybe_setup_cloud() -> None:
    """Offer to launch KiroCrew on the user's own AWS EC2.

    A thin delegating step — all AWS/CloudFormation/SSM logic lives in the
    testable ``kiro_crew.cloud`` module. This just asks and hands off to the
    launcher wizard (``kirocrew cloud launch``).

    Offered only while the deployment's ``remote_provisioners`` seam still
    lists the built-in EC2 lane, the same list the dashboard's Set-up tab is
    drawn from. An edition that withdraws that lane (a managed fleet whose
    users must not stand up hosts in a personal account) must not have its
    first-run wizard put the same launch in front of every new user.
    ``kirocrew cloud launch`` itself is left reachable as the explicit path.
    """
    if not _builtin_cloud_lane_offered():
        return
    print("\n── Run on AWS (optional) ──\n")
    print("  Kiro Crew can run 24/7 on your own AWS EC2 instance (bring your own")
    print("  AWS account; credentials stay in the aws CLI — never stored here).")
    try:
        answer = input("  Launch KiroCrew on AWS now? [y/N]: ").strip().lower()
    except (EOFError, UnicodeDecodeError):
        # Piped/non-interactive setup or a non-UTF-8 locale (e.g. C/POSIX on
        # Amazon Linux Cloud Desktop) — input() decodes stdin with the locale
        # encoding and can raise UnicodeDecodeError before it ever returns a
        # string. Treat it like EOF: no usable answer, so take the default.
        answer = ""
    if answer not in ("y", "yes"):
        print("  ⏭  Skipped. Launch later: kirocrew cloud launch\n")
        return
    try:
        import argparse

        from kiro_crew.cli_cloud import handle_cloud

        # hold_tunnel=False: setup still has steps to print after this one, so
        # the wizard must return instead of blocking on the SSM tunnel.
        args = argparse.Namespace(
            cloud_action="launch",
            profile="",
            region="",
            size="",
            yes=False,
            hold_tunnel=False,
            # Same identity behaviour as `kirocrew cloud launch` with no flags:
            # inherit this machine's kiro-cli sign-in (Identity Center users get
            # their organization's sign-in, not the Builder ID portal). The wizard
            # asks for the Identity Center region interactively when needed.
            identity_provider="",
            license="",
            idp_region="",
            no_inherit_identity=False,
        )
        handle_cloud(args)
    except Exception as exc:  # pragma: no cover - non-fatal, informative
        print(f"  Cloud launch could not start: {exc}")
        print("  Run it directly: kirocrew cloud launch\n")


def _setup_workspace_dir() -> None:
    """Prompt for the workspace directory; a refused typed answer keeps the folder shown.

    At a terminal a refused typed answer is asked again. Off one it is not, for
    the reason :func:`_prompt_verified_slack_value` gives: a re-ask would read the
    next line of a piped answer file.
    """
    try:
        platform_default = _default_workspace_base() / _WORKSPACE_DIR_NAME
    except OSError:
        # The macOS probe of /Volumes/workplace raises when /Volumes cannot be
        # searched; setup is the step the start-up fallback warning names.
        platform_default = Path.home() / "workplace" / _WORKSPACE_DIR_NAME
    default = platform_default
    label = "Default"
    configured = _read_saved_workspace_dir(_workspace_dir_file())
    if configured:
        default = normalize_workspace_path(configured)
        label = "Configured"
    print("── Workspace Directory ──\n")
    print("  LLM sessions and task output are stored in a workspace directory.")
    print("  Change it later by running `kirocrew setup` again, or with KIROCREW_WORKSPACE.")
    print(f"  {label}: {default}\n")
    # This answer does not move where dashboard chats start, so name that folder
    # rather than let the two read as one.
    for line in dashboard_chat_folder_lines():
        print(line)
    print()
    while True:
        # EOF raises _SetupAborted, which _setup reports as a message, not a traceback.
        answer = _input_or_skip(f"  Workspace path [{default}]: ") or ""
        chosen = default if answer.lower() in ("", "y", "yes") else normalize_workspace_path(answer)
        try:
            if not chosen.is_absolute():
                raise OSError("not an absolute path")
            _create_workspace_root(chosen)
            _workspace_dir_file().parent.mkdir(parents=True, exist_ok=True)
            _workspace_dir_file().write_text(str(chosen) + "\n", encoding="utf-8")
            print(f"  ✅ Workspace: {chosen}\n")
            return
        except OSError as e:
            print(f"  ❌ Cannot create {chosen}: {e}")
        if chosen == default:
            # The folder shown is unusable, so the runtime falls back from a configured one.
            print(f"  Falling back to platform default: {platform_default}\n")
            return
        if not _stdio_is_interactive():
            print(f"  Keeping the {label.lower()} folder: {default}\n")
            return
        print("  Enter an absolute path, or press Enter to keep the folder shown.")


#: Per-call timeout, in seconds, for the Slack API round-trips that check a
#: pasted credential. Mirrors the dashboard credential handler's
#: ``_TOKEN_VERIFY_TIMEOUT``: long enough for a slow corporate proxy, short
#: enough that an unreachable Slack does not read as a hung wizard.
_SLACK_VERIFY_TIMEOUT = 8

#: How many times a value Slack REJECTED is re-asked before the save is
#: abandoned. Only ever more than one at a terminal (see
#: :func:`_stdio_is_interactive`).
_SLACK_VERIFY_ATTEMPTS = 3

#: The only ``users.info`` errors that indict the pasted member ID itself.
#: Every other Slack error indicts the CHECK — a missing ``users:read`` scope,
#: a rate limit, a bot token that has since been revoked — and must degrade to
#: "unverifiable", because refusing an operator's own member ID over a scope
#: they never granted is worse than not checking it.
_SLACK_OWNER_REJECTIONS = frozenset({"user_not_found", "users_not_found"})


def _stdio_is_interactive() -> bool:
    """True when both ends of stdio are a real terminal.

    The wizard may only stop to re-ask a question, or to ask for consent, when
    a human is there to see it: ``kirocrew update`` re-runs setup with its
    output captured and stdin on ``/dev/null``, and a question asked there is a
    hang, not a correction. Same two conditions as ``cli_chat._can_prompt``.
    """
    return sys.stdin.isatty() and sys.stdout.isatty()


def _slack_error_code(exc: Exception) -> str:
    """Slack's own error code from a ``SlackApiError``, bounded and safe.

    Slack's codes (``invalid_auth``, ``not_allowed_token_type``, …) are the
    actionable half of a rejection, so they are surfaced verbatim; anything
    unexpected in the response degrades to a generic label rather than raising
    out of the check.
    """
    try:
        return str(getattr(exc, "response", {}).get("error", "") or "rejected")[:60]
    except Exception:
        return "rejected"


def _verify_slack_secret(key: str, token: str) -> tuple[bool | None, str]:
    """Ask Slack whether it accepts a pasted token, BEFORE it is stored.

    Returns ``(True, detail)`` when Slack accepts it — ``detail`` is the
    workspace name for a bot token and ``""`` otherwise; ``(False, error)``
    when Slack rejects it, carrying Slack's own code; and ``(None, reason)``
    when Slack could not be reached at all. Unverifiable is NOT invalid: being
    offline must never cost the operator the credentials they just typed, so
    callers keep the value on that verdict.

    Same two calls, and the same contract, as the dashboard's credential save
    (``dashboard/handlers/messaging.py::_validate_slack_token``): app-level
    tokens are checked with ``apps.connections.open`` — the call the gateway
    itself makes at startup, so a token that passes here will connect at boot —
    and everything else with ``auth.test``.

    A kept ``.env`` value that is a ``secret://`` reference is checked as the
    vault secret it names; one that cannot be resolved is rejected without a
    call to Slack.
    """
    from kiro_crew.slack.web_api import proxy_kwargs

    token = resolve_env_credential(key, token)
    if not token:
        return False, "the secret:// reference cannot be resolved from the vault"
    client = WebClient(token=token, **proxy_kwargs(timeout=_SLACK_VERIFY_TIMEOUT))
    try:
        if key == CRED_SLACK_APP_TOKEN:
            client.apps_connections_open(app_token=token)
            return True, ""
        resp = client.auth_test()
    except SlackApiError as exc:
        return False, _slack_error_code(exc)
    except Exception as exc:
        # Transport, DNS, proxy, TLS — Slack never answered, so the token is
        # unjudged rather than invalid.
        return None, type(exc).__name__
    return True, str(resp.get("team") or resp.get("team_id") or "")


def _verify_slack_owner_id(bot_token: str, owner_id: str) -> tuple[bool | None, str]:
    """Check a pasted Slack member ID, with the same verdict triple.

    Two independent checks. The FORMAT check catches the common paste error and
    needs no network: a channel ID (``C…``) or a bot ID (``B…``) is not a member
    ID. It uses ``validation.USER_ID_RE``, the same regex the dashboard's Slack
    save enforces, so the two surfaces cannot disagree about what a member ID
    is — and it admits the ``W…`` ids Enterprise Grid issues. Then
    ``users.info`` confirms the ID exists in the workspace the bot token belongs
    to and names its owner, so a well-formed but WRONG id is visible too.

    Only :data:`_SLACK_OWNER_REJECTIONS` indicts the id; every other Slack error
    degrades to unverifiable.
    """
    if not USER_ID_RE.fullmatch(owner_id):
        return False, (
            "not a member ID — 'C…' is a channel and 'B…' is a bot; yours starts "
            "with U (or W on Enterprise Grid), from your profile → ⋯ More → Copy member ID"
        )
    from kiro_crew.slack.web_api import proxy_kwargs

    client = WebClient(
        token=resolve_env_credential(CRED_SLACK_BOT_TOKEN, bot_token),
        **proxy_kwargs(timeout=_SLACK_VERIFY_TIMEOUT),
    )
    try:
        resp = client.users_info(user=owner_id)
    except SlackApiError as exc:
        code = _slack_error_code(exc)
        if code in _SLACK_OWNER_REJECTIONS:
            return False, f"{code} — no such member in this workspace"
        return None, code
    except Exception as exc:
        return None, type(exc).__name__
    user = resp.get("user") or {}
    return True, str(user.get("real_name") or user.get("name") or "")


def _prompt_verified_slack_value(
    prompt: str,
    current: str,
    noun: str,
    check: Callable[[str], tuple[bool | None, str]],
) -> tuple[str | None, str]:
    """Prompt for one Slack value and hand back Slack's verdict on it.

    Returns ``(value, detail)`` for a value the caller should save — accepted or
    unverifiable — and ``(None, "")`` when Slack rejected every attempt, which the
    caller turns into "nothing was saved". No detail on that leg: each rejection
    code was already printed to the operator as it happened.

    The check runs ONLY at a terminal. Its whole purpose is to put a verdict in
    front of the person who just pasted the value so they can retype it, and
    off a terminal there is neither: nobody sees the verdict, and re-asking
    would consume the NEXT line of a piped answer file and misassign every
    remaining answer in the wizard. So a non-interactive run — ``kirocrew
    update`` re-runs setup with its output captured and stdin on ``/dev/null``
    — stays exactly as it was before this check existed, rather than paying a
    Slack round-trip (and an 8s stall on a host with no egress) for an outcome
    that cannot change. ``kirocrew doctor`` reports on the stored tokens.
    """
    if not _stdio_is_interactive():
        return input(prompt).strip() or current, ""
    for _attempt in range(_SLACK_VERIFY_ATTEMPTS):
        value = input(prompt).strip() or current
        if not value:
            # Nothing typed and nothing configured — the caller reports the
            # missing credential; there is no value to judge.
            return "", ""
        verdict, detail = check(value)
        if verdict is None:
            print(f"  ⚠️  Could not reach Slack to check the {noun} ({detail}) — saved as typed.")
            return value, ""
        if verdict:
            return value, detail
        print(f"  ❌ Slack rejected the {noun}: {detail}")
    return None, ""


def _fold_env_spellings(pairs: dict[str, str], name: str) -> None:
    """Leave *name* as the one spelling of its ``os.environ`` entry in *pairs*.

    Windows ``os.environ`` is case-insensitive, so ``slack_bot_token`` and
    ``SLACK_BOT_TOKEN`` are one entry, and boot keeps the first non-empty
    spelling in file order. *name* takes that value and the other spellings go.
    On POSIX the only spelling is *name*, which is left as it is.
    """
    canon = _env_name_key(name)
    spellings = [k for k in pairs if _env_name_key(k) == canon]
    live = next((pairs[k] for k in spellings if pairs[k]), "")
    for k in spellings:
        if k != name:
            del pairs[k]
    if spellings:
        pairs[name] = live


def _read_env_pairs(cred_path: Path) -> dict[str, str]:
    """Parse ``KEY=VALUE`` lines of *cred_path*; ``{}`` when it does not exist.

    Each Slack name this step writes is folded to one spelling holding the value
    in force, so the prompts show it and the save replaces it.

    Raises :class:`EnvFileWideEncodingError` for a UTF-16 or UTF-32 file,
    which the caller reports instead of rewriting.
    """
    pairs: dict[str, str] = {}
    if cred_path.exists():
        for line in read_env_text(cred_path, encoding="utf-8").splitlines():
            # Stripped first, as the boot parser does, so an indented
            # ``  # KEY=value`` comment is a comment and not a ``# KEY`` key.
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, _, v = line.partition("=")
                pairs[k.strip()] = v.strip()
    for name in (CRED_SLACK_APP_TOKEN, CRED_SLACK_BOT_TOKEN, CRED_OWNER_ID):
        _fold_env_spellings(pairs, name)
    return pairs


def _print_wide_env_remedy(cred_path: Path, exc: EnvFileWideEncodingError) -> None:
    print(
        f"  ❌ {cred_path} is saved as {exc.wide_encoding}, which Kiro Crew cannot read. "
        "Re-save it as UTF-8 and run 'kirocrew setup --slack' again. "
        "Nothing was changed.\n",
        file=sys.stderr,
    )


def _setup_slack_tokens() -> None:
    """Prompt for Slack tokens and owner ID, write to config_dir/.env."""
    cred_path = env_path()
    try:
        existing = _read_env_pairs(cred_path)
    except EnvFileWideEncodingError as exc:
        _print_wide_env_remedy(cred_path, exc)
        return

    print("── Slack Credentials ──\n")
    print(
        "  How to create a Slack app: "
        "https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/slack-setup.md\n"
    )

    answer = input("  Configure Slack tokens? [Y/n]: ").strip().lower()
    if answer in ("n", "no"):
        print("  ⏭  Skipped. Slack integration will be disabled.\n")
        return

    def _mask(val: str) -> str:
        return val[:8] + "…" if len(val) > 12 else val

    cur_app = existing.get(CRED_SLACK_APP_TOKEN, "")
    cur_bot = existing.get(CRED_SLACK_BOT_TOKEN, "")
    cur_owner = existing.get(CRED_OWNER_ID, "")

    hint_app = f" [{_mask(cur_app)}]" if cur_app else ""
    hint_bot = f" [{_mask(cur_bot)}]" if cur_bot else ""
    hint_owner = f" [{cur_owner}]" if cur_owner else ""

    def _abort_rejected(noun: str) -> None:
        print(
            f"  ⚠️  Slack rejected the {noun} {_SLACK_VERIFY_ATTEMPTS} times — nothing "
            f"was saved. Re-run 'kirocrew setup --slack' once you have a working value.\n"
        )

    # Each value is checked against Slack as it is typed, so a typo, a revoked
    # token, or a channel ID pasted where a member ID belongs is reported HERE —
    # instead of being written as typed and surfacing hours later as a "Slack
    # disabled" line in the gateway log. All of it happens BEFORE the .env lock
    # below is taken: these prompts can block on the user for minutes, and the
    # lock covers only the read-merge-write.
    app_token, _detail = _prompt_verified_slack_value(
        f"  App Token (xapp-...){hint_app}: ",
        cur_app,
        "app token",
        lambda value: _verify_slack_secret(CRED_SLACK_APP_TOKEN, value),
    )
    if app_token is None:
        _abort_rejected("app token")
        return

    bot_token, team = _prompt_verified_slack_value(
        f"  Bot Token (xoxb-...){hint_bot}: ",
        cur_bot,
        "bot token",
        lambda value: _verify_slack_secret(CRED_SLACK_BOT_TOKEN, value),
    )
    if bot_token is None:
        _abort_rejected("bot token")
        return
    if team:
        print(f"  ✅ Bot token verified — workspace: {team}")

    owner_rejected = False
    owner_id, owner_name = _prompt_verified_slack_value(
        f"  Your Slack Member ID{hint_owner}: ",
        cur_owner,
        "member ID",
        lambda value: _verify_slack_owner_id(bot_token or "", value),
    )
    if owner_id is None:
        # NOT an abort. The member ID is optional at write time (see the
        # `if owner_id:` guard below), and the tokens above are already verified —
        # discarding them over an optional field would cost the operator the
        # credentials they just typed, which is the one thing this whole
        # verify-as-you-type flow promises not to do. The full abort stays for a
        # rejected REQUIRED token.
        print(
            f"  ⚠️  Slack rejected the member ID {_SLACK_VERIFY_ATTEMPTS} times — saving "
            "the verified tokens without it. Set it later with "
            "'kirocrew setup --slack'.\n"
        )
        owner_id = ""
        owner_rejected = True
    if owner_name:
        print(f"  ✅ Owner verified: {owner_name} ({owner_id})")
    elif not owner_id:
        print(
            "  No member ID saved. Once the gateway runs, use 'Claim in Slack' under "
            "Settings → Messaging channels → Slack to become the owner from a DM.\n"
        )

    if not app_token or not bot_token:
        print("  ⚠️  Missing tokens — Slack integration will be disabled.\n")
        return

    # Serialize the read-modify-write against every OTHER .env writer (the
    # `kirocrew secrets import` migrator, the WeChat/Weixin QR handler, and the
    # dashboard channel-credential handlers) on the SAME advisory lock, derived
    # from the shared helper. Without this, a concurrent importer commit (its
    # final CAS + atomic_write) could interleave with this write and clobber the
    # freshly-typed Slack tokens. The prompts above run OUTSIDE the lock (they
    # can block on the user for minutes); the lock wraps only the short
    # re-read → merge → atomic-rename critical section, and we RE-READ .env
    # fresh under the lock so we merge onto the latest on-disk state rather than
    # the possibly-stale snapshot read before the prompts.
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _env_lock_path(cred_path)
    lock_fd = platform_compat.open_create_or_existing(lock_path, os.O_RDWR, 0o600)
    if not platform_compat.try_acquire_lock(lock_fd, exclusive=True):
        os.close(lock_fd)
        print(
            "  ⚠️  .env is locked by another process (a secrets import or "
            "credential save is in progress); tokens not saved. Retry once the "
            "other operation finishes.\n",
            file=sys.stderr,
        )
        return
    try:
        # Re-read fresh under the lock, then merge the just-collected tokens on
        # top so a concurrent write that landed during the prompts is preserved.
        try:
            merged = _read_env_pairs(cred_path)
        except EnvFileWideEncodingError as exc:
            # Re-saved as UTF-16 or UTF-32 while the prompts ran: never
            # overwrite it.
            _print_wide_env_remedy(cred_path, exc)
            return
        updates: dict[str, str | None] = {
            CRED_SLACK_APP_TOKEN: app_token,
            CRED_SLACK_BOT_TOKEN: bot_token,
        }
        if owner_id:
            updates[CRED_OWNER_ID] = owner_id
        elif owner_rejected and merged.get(CRED_OWNER_ID):
            # The operator's member ID was rejected, so `merged` still holds the
            # PREVIOUS one, re-read from disk — and the tokens above are brand new.
            # Keeping it blind would pair a stale owner with fresh workspace
            # credentials, which is exactly wrong when the tokens point at a
            # DIFFERENT workspace than the one that owner belongs to.
            #
            # Deleting it blind is not right either: an operator who simply
            # mistyped, on the same workspace, would silently lose a good owner ID.
            # So the stale value is re-checked against the NEW bot token and only
            # dropped when Slack INDICTS it (wrong workspace / not a member ID).
            # `None` means unverifiable (a network or scope error), where deleting
            # would be data loss on a transient failure, so it is kept.
            stale_owner = merged[CRED_OWNER_ID]
            stale_ok, stale_detail = _verify_slack_owner_id(bot_token or "", stale_owner)
            if stale_ok is False:
                updates[CRED_OWNER_ID] = None
                print(
                    f"  ⚠️  Also dropped the saved member ID {stale_owner} — it is not "
                    f"valid for these tokens ({stale_detail}). Set it with "
                    "'kirocrew setup --slack'.\n"
                )
            else:
                print(f"  ℹ️  Keeping the saved member ID {stale_owner}.\n")
        if CRED_OWNER_ID not in updates and CRED_OWNER_ID in merged:
            # A kept member ID is written back under its one folded spelling.
            updates[CRED_OWNER_ID] = merged[CRED_OWNER_ID]
        # Only the lines of the keys above are replaced (every case-equivalent
        # spelling of each, as the read above folds them); every other line --
        # comments, blank lines, unrelated keys -- is kept byte for byte, and a
        # key not yet in the file is appended. The dashboard credential writer
        # does the same, so this reuses its locked rewrite: the .env lock is
        # already held here, and that function never takes it. Imported here,
        # not at module top, so the wizard loads the dashboard handlers only
        # when it saves.
        from kiro_crew.dashboard.handlers.messaging import _write_env_updates_locked

        # That rewrite publishes through publish_env, not write_text +
        # chmod(0o600) or a plain atomic_write: a bare chmod is a silent no-op
        # for Windows ACLs, and a plain atomic_write stages its temp beside
        # .env, at a name no sandbox mask covers. publish_env stages inside the masked staging directory, locks the temp down
        # to its owner before any content reaches it and renames only on success,
        # so the tokens never sit under a wider mode or an unmasked name, and a
        # failure leaves the previous .env untouched. A refused lockdown of the
        # temp file warns, as the dashboard credential writers do. An unusable
        # staging directory refuses the save and prints its fix, not a traceback.
        try:
            _write_env_updates_locked(cred_path, updates)
        except EnvStagingRefused as exc:
            print(f"  ⚠  Nothing was saved. {exc}\n")
            return
    finally:
        platform_compat.release_lock(lock_fd)
        os.close(lock_fd)
    print(f"  ✅ Credentials saved to {cred_path}\n")
    # Slack credentials are read once, at gateway startup, so tokens written by
    # this step stay inert until it restarts -- and the bug the operator then
    # reports is "I fixed the token and Slack is still silent". Naming the command
    # removes that surprise; OFFERING to run it was ~80 lines and 8 tests to save
    # one command, and it could drop every in-flight session or spawn a gateway
    # nobody asked this wizard to start.
    print("  Restart the gateway to pick them up: kirocrew restart\n")


def _setup_whatsapp() -> None:
    """Guided WhatsApp opt-in: report the prerequisites, then enable the channel.

    There is no token to collect: WhatsApp pairs as a linked device on the
    operator's own account, and pairing is a QR scan served by the RUNNING gateway.
    So this step's whole job is the three things an operator cannot discover from
    anywhere else: that automating a personal account carries a ban risk, whether
    the optional wheel the channel needs is installed, and that enabling the
    channel is a config flag separate from pairing it.

    ``neonize_available()`` is a ``find_spec`` check, so nothing here imports
    neonize or opens the session store: the wizard reports on the credential's
    path, never through it.
    """
    from kiro_crew import extras
    from kiro_crew.config.paths import data_home
    from kiro_crew.doctor_checks.render import _probe_file
    from kiro_crew.whatsapp.client import (
        default_db_path,
        neonize_available,
        store_has_paired_device,
    )

    print("── WhatsApp ──\n")
    print("  WhatsApp links as a device on your OWN account. There is no bot")
    print("  identity, so the agent sends as you.")
    print("  Automating a personal account is against WhatsApp's Terms of Service")
    print("  and carries a small risk of the linked number being banned. Keep")
    print("  volumes personal-scale.\n")

    if neonize_available():
        print("  ✅ The 'whatsapp' dependency extra is installed")
    else:
        print("  ⚠️  The 'whatsapp' extra (neonize) is NOT installed, so the channel cannot start")
        # Same rule as the doctor's rows: name THIS interpreter, and only where
        # pip can install into it (never on the desktop app's bundled Python).
        if extras.pip_install_channel_available():
            print(f"     Install: {extras.pip_install_command('whatsapp')}")
        else:
            print("     This install's Python cannot add packages with pip;")
            print("     see Settings → Messaging Channels → WhatsApp")

    store = default_db_path(data_home())
    # Doctor's WhatsApp row probes the store the same way, so the two cannot
    # disagree about one store. ``_probe_file`` and not ``Path.exists()``, which
    # raises a refused ``stat`` (the macOS agent sandbox's answer) on Python 3.12
    # and 3.13. The Linux agent sandbox binds an empty stand-in over
    # ``whatsapp/`` instead, so there an absent store proves nothing either.
    present, refused = _probe_file(store)
    masked = False
    if not present and refused is None:
        # Through the cron script facade, the import path its owner module names.
        from kiro_crew.cron_script import _vault_is_masked

        masked = _vault_is_masked(store.parent)
    # The gateway's own reading (`session_exists`): a store it cannot read counts.
    if present and store_has_paired_device(store) is not False:
        print(f"  ✅ A paired session store already exists: {store}")
    elif refused is not None or masked:
        reason = (
            (refused.strerror or type(refused).__name__)
            if refused is not None
            else "hidden from this shell"
        )
        # Not "Not paired yet": that would send a paired operator to pair again.
        print(f"  ⚠  Could not check the session store ({reason}): {store}")
        print("     If this shell runs inside an agent sandbox, the sandbox hides it:")
        print("     run 'kirocrew setup --whatsapp' from your own terminal to see")
        print("     whether a device is paired.")
        if refused is not None:
            print("     Otherwise check the ownership and permissions of that folder.")
    else:
        print("  ℹ️  Not paired yet. Pairing is a QR scan from the dashboard:")
        print("     Settings → Messaging Channels → WhatsApp, with the gateway running.")
    print()

    answer = _input_or_skip("  Enable the WhatsApp channel? [y/N]: ")
    if not answer or answer.lower() not in ("y", "yes"):
        print("  ⏭  Left disabled. Enable it later from Settings → Messaging Channels.\n")
        return

    cfg_file = config_path()
    cfg: dict = {}
    if cfg_file.exists():
        try:
            loaded = json.loads(read_config_text(cfg_file))
        except Exception as exc:
            print(f"  ⚠️  Could not read {cfg_file}: {exc}\n")
            return
        # A top-level non-object is not something this step may repair: writing our
        # own object over it would destroy whatever the operator meant. Mirrors
        # _setup_sandbox_consent.
        if not isinstance(loaded, dict):
            print(f"  ⚠️  {cfg_file} does not contain a JSON object; skipping.\n")
            return
        cfg = loaded
    if not isinstance(cfg.get("whatsapp"), dict) and "whatsapp" in cfg:
        print("  ⚠️  'whatsapp' section is not an object; leaving config untouched.\n")
        return

    # The read above answered "may this step run"; it is NOT the read the write
    # is derived from. That one happens inside ``update_config_locked``'s hold on
    # the ``<config>.lock`` sidecar, so a dashboard settings write or a
    # ``kirocrew config set`` landing between the two is carried forward instead
    # of being replaced by this older snapshot.
    section_clash: list[str] = []

    def _enable(data: dict) -> dict | None:
        section = data.get("whatsapp")
        if not isinstance(section, dict):
            if "whatsapp" in data:
                # Re-checked under the lock: another writer may have replaced the
                # section since the read above. Skip the write, report outside.
                section_clash.append("whatsapp")
                return None
            section = {}
            data["whatsapp"] = section
        section["enabled"] = True
        return data

    try:
        update_config_locked(cfg_file, mutate=_enable, stamp_meta=False)
    except ConfigReadError as exc:
        # Does not inherit OSError, so it needs naming next to the write failure.
        print(f"  ⚠️  Could not read {cfg_file}: {exc}\n")
        return
    except OSError as exc:
        print(f"  ⚠️  Could not write {cfg_file}: {exc}")
        print("     Nothing was enabled. Enable it from Settings → Messaging Channels instead.\n")
        return
    if section_clash:
        print("  ⚠️  'whatsapp' section is not an object; leaving config untouched.\n")
        return
    print("  ✅ Recorded: whatsapp.enabled = true")
    print("     Next: start the gateway, then scan the QR from")
    print("     Settings → Messaging Channels → WhatsApp.\n")


_CUSTOM_DOMAIN = "kirocrew.localhost"


def _configured_port() -> int:
    """Return the dashboard port using the same resolution as other CLI commands.

    Read from ``port_resolution``, the chain's own light module, not from
    ``cli_server``: importing that graph cold stalled the wizard's output for
    seconds between the timezone answer and the next prompt.
    """
    from kiro_crew.port_resolution import resolve_client_port

    return resolve_client_port(None)


def _detect_system_timezone() -> str:
    """Return the system IANA tz name, or empty string if it can't be detected.

    The read lives in :func:`kiro_crew.host_timezone.detect_host_timezone`, which a
    running gateway also uses to follow a laptop that changes zone.
    """
    return detect_host_timezone()


class _SetupAborted(Exception):
    """Raised when stdin is closed mid-wizard.

    The wizard is a sequential chain of interactive prompts; if stdin closes at
    ANY prompt, every subsequent bare ``input()`` would traceback. Callers use
    ``_input_or_skip`` for guarded prompts (workspace, slash-command, timezone);
    the top-level ``_setup`` catches this and exits with code 1, so a
    ``kirocrew setup < /dev/null`` — or a Windows console quirk that closes
    stdin — surfaces one clean message instead of a stack trace.
    """


def _input_or_skip(prompt: str) -> str | None:
    """``input(prompt).strip()``, or raise ``_SetupAborted`` on EOF.

    Returns ``None`` when the user hit Enter with no input, which callers treat
    as "keep the default / skip this step". A closed/piped stdin is a different
    condition and must not be silently coerced to ``""`` (coercing it admits an
    empty default and cascades the failure into the NEXT step's bare
    ``input()``) — see ``_SetupAborted``. A non-UTF-8 locale (e.g. C/POSIX)
    makes ``input()`` raise ``UnicodeDecodeError`` the same way, so it is
    treated identically.
    """

    try:
        answer = input(prompt).strip()
    except (EOFError, UnicodeDecodeError) as exc:
        raise _SetupAborted("stdin closed; setup cannot continue") from exc
    return answer or None


def _setup_slash_command() -> None:
    """Prompt for custom slash command name, save to config.json."""
    cfg_file = config_path()
    cfg: dict = {}
    if cfg_file.exists():
        try:
            cfg = json.loads(read_config_text(cfg_file))
        except Exception as exc:
            print(f"  ⚠️  Could not read {cfg_file}: {exc}")
            return
        if not isinstance(cfg, dict):
            print(f"  ⚠️  {cfg_file} is not a JSON object; leaving config untouched.")
            return

    print("── Slash Command ──\n")
    # A non-object ``slack`` is an operator value this step cannot merge into.
    # Guarded HERE as well as in the write below, because this read is what runs
    # first: ``.get("slack", {}).get(...)`` raised AttributeError on a scalar and
    # took the whole wizard down with a traceback. Refusing the step is the same
    # answer the whatsapp and sandbox steps give for their own sections.
    slack_section = cfg.get("slack")
    if slack_section is not None and not isinstance(slack_section, dict):
        print("  ⚠️  'slack' section is not an object; leaving config untouched.\n")
        return
    # A wrong-typed ``command`` (an operator typo in config.json) must not take
    # the wizard down: it is assigned into ``raw`` below and then fed to a char
    # loop that raises TypeError on a non-string. Coerce it to the default the
    # way the validated loader degrades a mistyped field.
    current = coerce_config_field(slack_section or {}, "command", str, "kirocrew")
    # EOF keeps the current value (same reasoning as the workspace step).
    prompt = (
        f"  Slash command name (must match your Slack app, e.g. kirocrew-<alias>) [{current}]: "
    )
    raw = _input_or_skip(prompt) or ""
    if raw:
        raw = raw.lstrip("/").strip()
    if not raw:
        raw = current
    if not all(c.isalnum() or c in "-_" for c in raw):
        print("  ⚠️  Command name should only contain letters, numbers, hyphens, or underscores.")
        raw = current
    if len(raw) > 32:
        print("  ⚠️  Command name too long (max 32 chars).")
        raw = current

    # Re-checked under the lock, and it must ABORT rather than replace: a
    # non-dict ``slack`` is an operator value this step did not write and cannot
    # merge into, so overwriting it with a fresh object would destroy it while
    # reporting success. Absent is the only case that may be created. Same rule
    # as the whatsapp and sandbox steps above.
    section_clash: list[str] = []

    def _apply(data: dict) -> dict | None:
        section = data.get("slack")
        if not isinstance(section, dict):
            if "slack" in data:
                section_clash.append("slack")
                return None
            section = {}
            data["slack"] = section
        section["command"] = raw
        return data

    try:
        update_config_locked(cfg_file, mutate=_apply, stamp_meta=False)
    except ConfigReadError as exc:
        print(f"  ⚠️  Could not read {cfg_file}: {exc}")
        return
    if section_clash:
        print("  ⚠️  'slack' section is not an object; leaving config untouched.\n")
        return
    print(f"  ✅ Slash command: /{raw}\n")


def _remove_retired_conductor_skill() -> None:
    """Run retired conductor skill cleanup without interrupting setup."""
    try:
        if remove_retired_conductor_skill():
            print("  ✅ Removed retired conductor skill")
    except Exception as exc:
        print(f"  ⚠️  Retired conductor skill cleanup failed: {exc}")


_NO_AGENT_CLOSING = (
    "\n⚠️  Setup finished, but no agent can run on this host yet: its sandbox"
    "\n   refuses them. Run `kirocrew doctor` for the fix."
)


def _setup_sandbox_consent() -> bool:
    """Surface the unconfined-exec decision when this host has NO sandbox backend.

    Which WAY this step asks depends on what an undeclared key resolves to here,
    via :func:`~kiro_crew.sandbox.unsandboxed_exec_platform_default`.

    On a platform where a backend is BROKEN or missing but installable — a Linux
    kernel refusing user namespaces, a macOS host — fail-closed remains the
    shipped posture and this step offers the opt-IN, writing the key only on an
    explicit yes. The reasoning is unchanged and the threat is concrete: an
    agent-selected repo's ``include.path`` reaches ``~/.aws/credentials``, and a
    crafted ``.tex`` typesets a secret into a PDF. Such a host also has a remedy
    that RESTORES isolation, so pointing at the profile beats disabling the check.

    On a platform with no backend to install at all — Windows, where there is
    neither a user namespace nor ``sandbox-exec`` — the effective default is now
    ALLOW, and this step offers the opt-OUT instead. This is a deliberate product
    decision with a real cost, recorded here rather than glossed: it removes a
    deny-by-default authorization, and the attack above is exactly as available
    afterwards as it was before. It was taken because fail-closed there is not a
    security posture anyone can act on — no operator action produces a backend, so
    the check refused every MCP server, app backend and provider CLI on the
    platform in perpetuity, and the practical outcome was users hand-editing the
    same flag from an error message with no risk statement attached at all.

    What stands in the deny-by-default's place, none of it equivalent to it:

    * this step, which STATES the exposure in the same words the opt-in used and
      offers the lockdown, including a printed notice on a non-interactive run;
    * a per-spawn SEL ``outcome="unconfined"`` event naming whether an operator or
      the platform permitted it, so an unconfined spawn is never unrecorded;
    * the loud once-per-process ``SECURITY`` log line from ``_warn_no_isolation``;
    * a governance ``sandbox.min_level`` floor, which still OVERRIDES the default
      fleet-wide and keeps a managed host fail-closed;
    * a declared ``false``, which still outranks the platform default — an
      operator who locked this host down stays locked down.

    Only a genuine ``"no_backend"`` classification reaches either prompt.
    ``detect_backend() == "none"`` alone is not sufficient: it also covers a
    momentary fork/resource failure, which self-heals on the next spawn and must
    never buy a permanent bypass, and a foreign outer sandbox, where this host's
    sandbox works and the remedy hands isolation back to Kiro Crew rather than
    disabling it. Neither prompt is shown when stdin/stdout are not both a
    terminal, because an unseen question is a hang rather than consent — but on a
    default-allow platform the notice is printed there anyway, since that run is
    otherwise told nothing.

    Silent no-op when a backend exists (the Linux/macOS norm) or when the key is
    already declared in either state, in ``config.json`` OR the
    ``config.local.json`` overlay that deep-merges over it — the overlay wins at
    load time, so ignoring it would let this step prompt a user who already
    decided and then report a state the effective config contradicts. Declining —
    including a non-interactive EOF, which :func:`_input_or_skip` reports as
    ``None`` — leaves the config untouched in BOTH directions, so the host keeps
    this platform's default AND stays undeclared, and a later change to that
    default still reaches it.

    Returns True when the step leaves an undeclared no-backend host on its
    fail-closed default with the chat agent refused too (effective
    ``agent.sandbox`` not ``"off"``), so setup's closing line can say so.
    """
    try:
        kind = unavailable_kind()
    except Exception as exc:  # pragma: no cover — defensive
        print(f"  ⚠️  Could not probe for a sandbox backend: {exc}")
        return False
    if kind == "transient" and unavailable_remedy() == REMEDY_USERNS_CAP_ZERO:
        # Still not grounds for an opt-in (the verdict is uncached, like any
        # transient one), but the cause is certain, so it is named instead of
        # being called momentary pressure that a retry clears.
        print("── Sandbox ──\n")
        print("  User namespaces are disabled on this host (user.max_user_namespaces=0),")
        print("  so Kiro Crew cannot build its sandbox and no opt-in is offered.")
        print("  Run `kirocrew doctor` for the fix.\n")
        return False
    if kind == "transient":
        # A momentary fork/resource failure is NOT grounds for a permanent
        # bypass: it is not cached, the next spawn re-probes, and the sandbox
        # layer's own guidance says explicitly not to disable the sandbox for it.
        print("── Sandbox ──\n")
        print("  The sandbox probe failed for what looks like a TRANSIENT reason")
        print("  (momentary resource pressure). It re-probes automatically, so no")
        print("  opt-in is offered. Retry the operation instead.\n")
        return False
    if kind != "no_backend":
        # "" (a backend exists — the Linux/macOS norm) or "foreign_sandbox",
        # where this host's sandbox works and the remedy hands isolation back to
        # Kiro Crew rather than disabling it. Neither warrants this opt-in.
        return False
    # Which way this step ASKS depends on what an undeclared key now resolves to
    # on this platform. Resolved once, up front, because the non-interactive
    # notice, the question and the value written must all describe the same
    # default -- and on a platform whose default is "allowed" the old wording
    # ("subprocesses are refused") would be simply false.
    unconfined_by_default = unsandboxed_exec_platform_default()
    # Nothing to surface once the operator DECLARED the key, in either state, in
    # config.json OR the config.local.json overlay that deep-merges over it — the
    # overlay wins at load time, so ignoring it would let this step address a user
    # who already decided. This check comes BEFORE the non-TTY notice on purpose:
    # that notice describes the PLATFORM DEFAULT, so printing it to a host that
    # declared the opposite would tell an operator who locked the host down that it
    # runs unconfined.
    if unsandboxed_exec_declared():
        return False
    # Fail-closed refuses the chat agent too, except under "off": it runs unconfined.
    blocked = (
        not unconfined_by_default and effective_sandbox_mode(configured_sandbox_mode()) != "off"
    )
    remedy = "" if unconfined_by_default else unavailable_remedy()
    apparmor = remedy == REMEDY_APPARMOR_USERNS
    in_container = remedy == REMEDY_CONTAINER_APPARMOR_USERNS
    fix = {
        REMEDY_APPARMOR_USERNS: "run `kirocrew service install` (needs sudo).",
        REMEDY_CONTAINER_APPARMOR_USERNS: f"see {CONTAINER_APPARMOR_GUIDE_URL}",
    }.get(remedy)
    # A prompt nobody can see is a hang, not consent: `kirocrew update` runs
    # setup with its output captured and stdin on DEVNULL, so a question asked
    # there is invisible and reads EOF. This guard keeps the decision at a real
    # terminal rather than letting a non-interactive run answer it.
    if not _stdio_is_interactive():
        if unconfined_by_default:
            # Still printed, not skipped: this is the only notice a non-interactive
            # install gets that its agent subprocesses run unconfined, and the
            # whole point of a platform default is that nobody had to consent to
            # it. Saying nothing here is what would make the change silent.
            print("  ⚠️  This platform offers no OS-level sandbox backend, so agent")
            print("     subprocesses run WITHOUT credential isolation by default.")
            print("     Run `kirocrew setup` from a terminal to review that, or set")
            print("     agent.sandbox_allow_unsandboxed_exec=false by hand to refuse")
            print("     them instead.\n")
        else:
            print("  ⚠️  The sandbox cannot run on this host, so agent subprocesses are")
            print("     refused, the chat agent included." if blocked else "     refused.")
            if fix:
                print(f"     To fix it, {fix}")
            print("     Run `kirocrew setup` from a terminal to decide, or set")
            print("     agent.sandbox_allow_unsandboxed_exec=true by hand to opt in.\n")
        return blocked

    cfg_file = config_path()
    cfg: dict = {}
    if cfg_file.exists():
        try:
            loaded = json.loads(read_config_text(cfg_file))
        except Exception as exc:
            print(f"  ⚠️  Could not read {cfg_file}: {exc}")
            return blocked
        # A top-level non-object (`[]`, `"x"`, `null`) is not something this step
        # may repair: writing our own object over it would destroy whatever the
        # operator meant, and `.get()` on it raises. Report and leave it alone —
        # the effective default stays fail-closed either way.
        if not isinstance(loaded, dict):
            print(f"  ⚠️  {cfg_file} does not contain a JSON object; skipping.\n")
            return blocked
        cfg = loaded

    print("── Sandbox ──\n")
    if unconfined_by_default:
        # INFORM, then offer the restriction. The risk paragraph is identical to
        # the opt-in branch's on purpose: what changed is who has to act, not how
        # dangerous it is, and a default that describes itself in softer words
        # than the opt-in did would be the silent change this branch exists to
        # avoid.
        print("  This platform offers no OS-level sandbox backend for Kiro Crew to")
        print("  apply — there is no Linux user namespace and no macOS sandbox-exec,")
        print("  and unlike a misconfigured Linux host there is no profile to")
        print("  install that would produce one.")
        print()
        print("  Agent subprocesses therefore run unconfined here BY DEFAULT: an")
        print("  agent-driven subprocess can read your home directory, including")
        print("  ~/.aws and ~/.ssh, with no OS confinement. Kiro Crew still scrubs")
        print("  credential environment variables and audits every such spawn, but")
        print("  it cannot stop a hostile repo or document from reading files.")
        print()
        print("  Refusing them instead disables MCP servers, Dev Fleet and the")
        print("  Papyrus compiler on this host — they will report a sandbox error.")
        print()
        answer = _input_or_skip("  Refuse unsandboxed execution on this host? [y/N]: ")
        granting = False
    else:
        if fix:
            print("  This host restricts unprivileged user namespaces through AppArmor,")
            print("  which blocks Kiro Crew's sandbox, so Kiro Crew REFUSES to run agent")
        else:
            print("  This host offers no OS-level sandbox backend (Linux user namespaces")
            print("  or macOS sandbox-exec), so Kiro Crew currently REFUSES to run agent")
        print("  subprocesses at all — MCP servers, Dev Fleet and the Papyrus")
        print("  compiler will report a sandbox error until you decide.")
        if blocked:
            print("  The chat agent is refused too, so no agent can run here yet.")
        print()
        if apparmor:
            print("  The fix is `kirocrew service install` (needs sudo): it installs and starts")
            print("  the gateway as a system service confined by Kiro Crew's AppArmor profile,")
            print("  so the sandbox can run in it. The other way out is to allow unsandboxed")
            print("  execution:")
            print()
        elif in_container:
            print("  The fix is an AppArmor profile on the host of this container:")
            print(f"  {CONTAINER_APPARMOR_GUIDE_URL}")
            print("  The other way out is to allow unsandboxed execution:")
            print()
        print("  Allowing them to run unconfined means an agent-driven subprocess can")
        print("  read your home directory, including ~/.aws and ~/.ssh, with no OS")
        print("  confinement. Kiro Crew still scrubs credential environment variables,")
        print("  but it cannot stop a hostile repo or document from reading files.")
        print()
        answer = _input_or_skip("  Allow unsandboxed execution? [y/N]: ")
        granting = True
    if not answer or answer.lower() not in ("y", "yes"):
        # Declining writes nothing in BOTH directions, so the effective state
        # stays whatever this platform's default is -- and stays undeclared, so a
        # later change to that default still reaches this host. Writing the
        # current default on a decline would freeze it silently.
        if unconfined_by_default:
            print("  ⏭  Left as-is — agent subprocesses keep running unconfined here.")
            print("     To refuse them later, set")
            print("     agent.sandbox_allow_unsandboxed_exec=false")
            print(f"     in {cfg_file}\n")
        else:
            if blocked:
                print("  ⏭  Left fail-closed — no agent can run on this host yet, chat included.")
            else:
                print("  ⏭  Left fail-closed — MCP tooling stays disabled on this host.")
            if fix:
                print(f"     To fix it, {fix}")
            print("     To opt in later, set agent.sandbox_allow_unsandboxed_exec=true")
            print(f"     in {cfg_file}\n")
        return blocked

    if not isinstance(cfg.get("agent"), dict) and "agent" in cfg:
        print("  ⚠️  'agent' section is not an object; leaving config untouched.\n")
        return blocked

    # Audit BEFORE the write: this persists an execution permission, so it belongs
    # in the tamper-evident log next to the ``denied`` event ``wrap_argv`` emits
    # when it refuses a spawn — otherwise the refusals are recorded and the grant
    # that silences them is not. Audit-then-write is the safe ordering: a failure
    # between the two leaves a record without a grant, never a grant without a
    # record. The documented manual ``config.json`` edit remains available; it is
    # outside this wizard's control and is not a bypass this step introduces.
    #
    # ``critical`` — and whether an audit failure ABORTS — depends on the
    # direction, because the two directions fail unsafe in opposite ways. A GRANT
    # is audit-or-deny: ``critical=True`` makes SEL write synchronously and
    # re-raise, and the grant is refused rather than persisted unaudited. A
    # RESTRICTION is best-effort: refusing to record "keep this host fail-closed"
    # because the audit log is broken would LEAVE THE HOST UNCONFINED, which is
    # the more dangerous of the two outcomes, so the write proceeds and the audit
    # gap is reported instead.
    try:
        sel().log_tool_invocation(
            session_key="setup",
            agent="system",
            source="cli_setup._setup_sandbox_consent",
            tool_name="sandbox_allow_unsandboxed_exec",
            tool_kind="config",
            outcome="allowed" if granting else "denied",
            resources=str(cfg_file),
            metadata={
                "reason": (
                    "operator_consent_at_setup" if granting else "operator_lockdown_at_setup"
                ),
                "probe_kind": kind,
            },
            critical=granting,
        )
    except Exception as exc:
        print(f"  ⚠️  Could not record the security audit event: {exc}")
        if granting:
            print("     Refusing to grant unsandboxed execution unaudited —")
            print("     left fail-closed. Fix the audit log, then re-run setup.\n")
            return blocked
        print("     Recording the restriction anyway: refusing to fail-close this")
        print("     host because the audit log is broken would leave it unconfined.\n")

    # Under the sidecar lock, and the grant is applied to the document as it
    # stands there -- the snapshot read before the prompt is only what decided
    # whether to ask. The audit above stays ahead of the acquire, so the
    # audit-then-write ordering is unchanged.
    section_clash: list[str] = []

    def _grant(data: dict) -> dict | None:
        section = data.get("agent")
        if not isinstance(section, dict):
            if "agent" in data:
                section_clash.append("agent")
                return None
            section = {}
            data["agent"] = section
        # A false written here is the operator's answer, so ack it before the
        # write: unacked, the next load on Windows would adopt it as the stale
        # pre-0.6.0 false (``superseded_defaults``).
        ack_explicit_write("agent.sandbox_allow_unsandboxed_exec", granting)
        section["sandbox_allow_unsandboxed_exec"] = granting
        return data

    # A failed write left the key UNDECLARED, so the host keeps this platform's
    # default -- which is not "fail-closed" everywhere. Naming the wrong outcome
    # here would tell an operator their host is protected when nothing confines
    # it, so both messages state the default that actually now applies.
    unchanged = (
        "agent subprocesses keep running unconfined here"
        if unconfined_by_default
        else "the host stays fail-closed"
    )
    byhand = "false" if unconfined_by_default else "true"
    try:
        update_config_locked(cfg_file, mutate=_grant, stamp_meta=False)
    except ConfigReadError as exc:
        print(f"  ⚠️  Could not read {cfg_file}: {exc}")
        print(f"     Nothing was recorded — {unchanged}.\n")
        return blocked
    except OSError as exc:
        # A locked or read-only config (common on Windows when another process
        # holds it) must not abort the whole wizard after the user has already
        # answered. Report it and continue: nothing was written, so the host keeps
        # whatever this platform's default is.
        print(f"  ⚠️  Could not write {cfg_file}: {exc}")
        print(f"     Nothing was recorded — {unchanged}. Set")
        print(f"     agent.sandbox_allow_unsandboxed_exec={byhand} by hand instead.\n")
        return blocked
    if section_clash:
        print("  ⚠️  'agent' section is not an object; leaving config untouched.\n")
        return blocked
    print(f"  ✅ Recorded: agent.sandbox_allow_unsandboxed_exec = {str(granting).lower()}\n")
    return False


def _setup_timezone() -> None:
    """Auto-detect timezone and save to config.json."""
    cfg_file = config_path()

    # Check if already configured
    data: dict = {}
    if cfg_file.exists():
        try:
            data = json.loads(read_config_text(cfg_file))
        except Exception as exc:
            print(f"  ⚠️  Could not read {cfg_file}: {exc}")
            return
        if not isinstance(data, dict):
            print(f"  ⚠️  {cfg_file} is not a JSON object; leaving config untouched.")
            return
    current = data.get("timezone", "")

    # Auto-detect from system
    detected = _detect_system_timezone()

    print("── Timezone ──\n")
    if current:
        print(f"  Current: {current}")
        answer = _input_or_skip(f"  Timezone [{current}]: ")
        if not answer:
            print(f"  ✅ Keeping: {current}\n")
            return
        tz_val = answer
    elif detected:
        # The default is "local", not the detected name: a fixed name is right only
        # until the laptop travels, and "local" keeps following it.
        print(f"  Detected: {detected}")
        print(f"  '{LOCAL_TIMEZONE}' follows this computer's time zone wherever it is.")
        answer = _input_or_skip(f"  Timezone [{LOCAL_TIMEZONE}]: ")
        tz_val = answer or LOCAL_TIMEZONE
    else:
        # The runtime reads the zone the same way, so "local" means UTC here until
        # the zone can be detected (TZ set, or /etc/localtime linked to a zone).
        print(
            f"  Could not detect this computer's time zone; '{LOCAL_TIMEZONE}' "
            "runs in UTC until it can be."
        )
        raw = _input_or_skip(f"  IANA timezone (e.g. America/Los_Angeles), or '{LOCAL_TIMEZONE}': ")
        if not raw:
            print(
                "  ⏭  Skipped. Cron schedules run in UTC until this computer's "
                "time zone can be detected.\n"
            )
            return
        tz_val = raw

    # Validate with retry
    abbrev_to_iana: dict[str, str] = {
        "PST": "America/Los_Angeles",
        "PDT": "America/Los_Angeles",
        "MST": "America/Denver",
        "MDT": "America/Denver",
        "CST": "America/Chicago",
        "CDT": "America/Chicago",
        "EST": "America/New_York",
        "EDT": "America/New_York",
        "GMT": "Etc/GMT",
        "BST": "Europe/London",
        "CET": "Europe/Berlin",
        "CEST": "Europe/Berlin",
        "IST": "Asia/Kolkata",
        "JST": "Asia/Tokyo",
        "AEST": "Australia/Sydney",
        "AEDT": "Australia/Sydney",
        "NZST": "Pacific/Auckland",
        "NZDT": "Pacific/Auckland",
    }
    max_retries = 3
    for attempt in range(max_retries):
        if is_local_timezone(tz_val):
            tz_val = LOCAL_TIMEZONE
            break
        try:
            ZoneInfo(tz_val)
            break  # valid
        except (KeyError, Exception):
            suggestion = abbrev_to_iana.get(tz_val.upper())
            if suggestion:
                print(f"  ❌ '{tz_val}' is an abbreviation, not an IANA timezone.")
                print(f"     Did you mean: {suggestion}?")
            else:
                print(f"  ❌ Unknown timezone '{tz_val}'.")
                print("     Use IANA format, e.g. America/Los_Angeles, Europe/London")
            if attempt < max_retries - 1:
                retry = _input_or_skip("  Timezone: ")
                if not retry:
                    print("  ⏭  Skipped.\n")
                    return
                tz_val = retry
            else:
                print("  ⏭  Skipped after too many attempts.\n")
                return

    def _apply(existing: dict) -> dict:
        existing["timezone"] = tz_val
        return existing

    try:
        update_config_locked(cfg_file, mutate=_apply, stamp_meta=False)
    except ConfigReadError as exc:
        # The pre-prompt read already refuses a corrupt config; this covers a
        # file that went bad while the operator was answering, and refuses the
        # same way rather than surfacing a traceback out of the wizard.
        print(f"  ⚠️  Could not read {cfg_file}: {exc}")
        return
    print(f"  ✅ Timezone saved: {tz_val}\n")


def _maybe_setup_dashboard_url() -> None:
    """Prompt for dashboard.url when running on a remote host with Slack configured."""

    cfg_file = config_path()
    cfg = KiroCrewConfig.load()
    creds = cfg.load_credentials()
    has_slack = bool(creds.get("SLACK_APP_TOKEN") and creds.get("SLACK_BOT_TOKEN"))

    if not has_slack:
        return  # No Slack → local-only, no URL needed

    # Detect if this looks like a remote host. Bounded, because
    # `socket.gethostbyname` has no timeout of its own: on a host whose own name
    # does not resolve (an mDNS `*.local` with no responder) the bare call sits
    # for 15+ seconds, which here stalls an INTERACTIVE prompt the operator is
    # waiting on. Same resolver, same hazard and same remedy as the dashboard's
    # startup path, so it reads through the one helper rather than growing a
    # second bounded copy. `None` means unresolved, which is the same answer as
    # a raised OSError: treat the host as local.
    ip = _resolve_hostname_bounded(socket.gethostname())
    is_remote = ip is not None and not ip.startswith("127.")

    if not is_remote and not cfg.dashboard.url:
        return  # Localhost machine with no existing URL config — skip

    current = cfg.dashboard.url
    hostname = socket.gethostname()

    print("── Dashboard URL (remote access) ──\n")
    if is_remote:
        print(f"  This host ({hostname}) appears to be a remote machine.")
        print("  Setting a dashboard URL enables direct browser access with token auth.")
        print("  Leave blank for localhost-only (SSH tunnel required).\n")
    else:
        print("  Configure a custom dashboard URL for remote access.")
        print("  Leave blank for localhost-only.\n")

    hint = f" [{current}]" if current else ""
    answer = (
        _input_or_skip(f"  Dashboard URL (e.g. http://{hostname}:{_configured_port()}){hint}: ")
        or ""
    )

    # A Windows console returns Ctrl+D as U+0004, which strip() keeps.
    if any(c < " " or c == "\x7f" for c in answer):
        print("  ❌ Not saved: the URL contains a control character.")
        answer = ""

    if answer == "" and current:
        print(f"  ✅ Keeping: {current}\n")
        return
    if answer == "" and not current:
        print("  ⏭  Skipped. Dashboard will bind to localhost only.\n")
        return

    # Persist to config.json. The read is inside the lock hold, so the URL
    # cannot be written over a document that predates another writer's change.
    #
    # A non-dict ``dashboard`` RAISES rather than being replaced: it is an
    # operator value this step cannot merge into, and the broad handler below
    # already reports exactly that as "Failed to save" and writes nothing --
    # which is what this step did before it took the lock, when the same shape
    # raised out of ``setdefault``.
    def _apply(data: dict) -> dict:
        dashboard = data.get("dashboard")
        if dashboard is None and "dashboard" not in data:
            dashboard = {}
            data["dashboard"] = dashboard
        elif not isinstance(dashboard, dict):
            raise TypeError(f"'dashboard' in {cfg_file} is not an object; refusing to replace it")
        dashboard["url"] = answer
        return data

    try:
        update_config_locked(cfg_file, mutate=_apply, stamp_meta=False)
        print(f"  ✅ Dashboard URL saved: {answer}")
        print("  Token auth will be required for all requests.\n")
    except Exception as e:
        print(f"  ❌ Failed to save: {e}\n")


def _maybe_setup_custom_domain() -> None:
    """Inform user of the dashboard URL and clean up legacy mesh.claw from /etc/hosts."""
    port = _configured_port()
    print("\n── Dashboard URL ──\n")
    print(f"  The dashboard opens at http://localhost:{port} while Kiro Crew runs.")
    print("  `kirocrew gateway` starts it and prints a sign-in link for your browser.")
    print(f"  Optional friendlier alias: http://{_CUSTOM_DOMAIN}:{port}")
    print(
        "  (the alias needs no /etc/hosts edit only on browsers that honor RFC 6761\n"
        "   *.localhost — Chrome/Firefox/Linux. Safari and the macOS resolver do NOT\n"
        "   map *.localhost, so prefer plain localhost, especially when tunneling in.)\n"
    )

    # Advise removal of legacy "mesh.claw" entry from /etc/hosts if present
    try:
        if "mesh.claw" in Path("/etc/hosts").read_text(encoding="utf-8"):
            print("  ⚠  Legacy mesh.claw entry found in /etc/hosts.")
            print(
                "  To remove it: sudo sed -i.bak '/mesh\\.claw/d' /etc/hosts\n"
                "  (the original is kept as /etc/hosts.bak)\n"
            )
    except Exception:
        # An unreadable /etc/hosts only skips this hint.
        pass
