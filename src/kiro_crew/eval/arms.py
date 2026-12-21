"""The harness arms ``kirocrew eval run --suite tasks`` can drive, one adapter each.

An arm turns a case's seed into one headless command line, and turns what that
command printed into an :class:`ArmOutcome` the scorer reads (status, asks, cost).
The runner owns everything else: the eval home, the env, the wall cap, the
hidden check. Design: docs/request-for-change/rfc-builtin-eval.md §3.2 and §5.

- ``crew-chat`` and ``crew-conductor`` run ``kirocrew chat --headless`` (§12)
  against a gateway the runner started in the run's own data home; the
  conductor arm adds ``--mode conductor --until-done``, so the agent is whatever
  ``crew_mode_agent`` resolves, and the CLI's ``--json`` names it.
- ``claude-code`` runs ``claude -p`` in ``dontAsk`` mode with only the case's tools
  and no MCP server.
- ``kiro-cli-v3`` and ``codex`` are not built yet: each run of them is VOID with
  that reason, never a made-up result.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from kiro_crew import model_registry, platform_compat
from kiro_crew.subprocess_utf8 import UTF8_TEXT

#: What a Crew headless ``--json`` status means for the scorer (§12.5): a status
#: here is VOID (the harness could not run the task), every other one is scored.
_CREW_VOID_STATUSES = frozenset({"not_signed_in", "sandbox_refused", "no_gateway", "interrupted"})
#: Claude Code tools that wait on a person (§5, the ask detector's Claude column).
_CLAUDE_ASK_TOOLS = frozenset({"AskUserQuestion", "ExitPlanMode"})
#: The model every arm is pinned to unless ``--crew-model`` / ``--claude-model`` say
#: otherwise; the ids live in the model registry.
CREW_MODEL = model_registry.EVAL_CREW_MODEL
CLAUDE_MODEL = model_registry.EVAL_CLAUDE_MODEL
#: The alias that names no model: never a pin, never a served match.
AUTO_MODEL = "auto"
#: The reasoning effort every arm runs at unless ``--effort`` says otherwise.
EFFORT = "xhigh"


@dataclass
class Caps:
    """The limits one run gets, already narrowed to the case's own values."""

    timeout_s: float
    credits: float
    usd: float


@dataclass
class ArmOutcome:
    """What one arm reported about its run, before the hidden check.

    ``status``: ``done`` | ``asked`` | ``timeout`` | ``budget`` | ``incomplete`` |
    ``error`` | ``void``. ``void`` means the run never really started (no sign-in,
    no gateway, an arm that is not built); it is rerun, never scored.
    """

    status: str
    asks: int = 0
    ask_events: list[dict[str, Any]] = field(default_factory=list)
    cost: float | None = None
    cost_unit: str = ""
    agent: dict[str, Any] | None = None
    note: str = ""
    #: When ``cost`` is unknown (None): the spend counted so far, a lower bound.
    cost_floor: float | None = None
    #: Tool calls the harness refused on the spot (Claude Code ``dontAsk``): nobody
    #: was asked, so they are not asks; kept apart so a run record still shows them.
    denials: list[dict[str, Any]] = field(default_factory=list)
    #: Every model the harness reported serving, sorted: what ``auto`` (or a pin)
    #: resolved to, as opposed to the ``--model`` the run asked for.
    models: list[str] = field(default_factory=list)


class Arm:
    """One harness. Subclasses fill in the command line and the result parser."""

    name = ""
    #: Whether the runner must start a Crew gateway in the run's data home first.
    needs_gateway = False
    #: Env variables passed through to the arm (its eval-only sign-in, §4.3).
    env_keys: tuple[str, ...] = ()
    #: ``--use-operator-credentials`` (§4.3): run as the operator, with their own env,
    #: ``HOME`` and existing sign-ins, instead of inside the eval-user fence.
    operator_credentials = False
    cost_unit = ""
    #: Whether a continued run reports its session's running total (not the round's
    #: own spend) as its cost, so a multi-round run's cost is its last round's.
    cumulative_cost = False
    #: The reasoning effort the run asks for ("" leaves the harness default).
    effort = ""

    def unavailable(self) -> str:
        """Why this arm cannot run on this host at all, or "" when it can."""
        return ""

    def missing_credential(self, env: dict[str, str]) -> str:
        """Why the eval sign-in this arm needs is absent from *env*, or ""."""
        return ""

    def operator_check(self, env: dict[str, str]) -> str:
        """With ``--use-operator-credentials``: why the operator's own sign-in fails, or ""."""
        return ""

    def argv(
        self,
        seed: str,
        repo: str,
        caps: Caps,
        model: str,
        tools: list[str],
        keep_open: bool = False,
    ) -> list[str]:
        """The command line of a run's first round.

        *keep_open*: another round follows, so the run must leave what it needs to
        be continued (a Crew chat stays open).
        """
        raise NotImplementedError

    def followup_argv(
        self,
        seed: str,
        previous: str,
        repo: str,
        caps: Caps,
        model: str,
        tools: list[str],
        keep_open: bool = False,
    ) -> list[str]:
        """The command line that sends *seed* as the next turn of the run.

        *previous* is what the round before printed; *caps* are what is left of
        the run's own. Raises ValueError when *previous* names nothing to continue.
        """
        raise ValueError(f"{self.name} cannot continue a run")

    def parse(self, returncode: int, stdout: str) -> ArmOutcome:
        raise NotImplementedError


class CrewChatArm(Arm):
    name = "crew-chat"
    needs_gateway = True
    env_keys = ("KIRO_API_KEY",)
    cost_unit = "credits"
    mode_flags: tuple[str, ...] = ()

    def missing_credential(self, env: dict[str, str]) -> str:
        return "" if env.get("KIRO_API_KEY") else "KIRO_API_KEY is not set (an eval-only key, §4.3)"

    def operator_check(self, env: dict[str, str]) -> str:
        # The run's gateway runs KAS on Kiro Crew's own sign-in in the run's fresh
        # data home, which holds none, and never reads kiro-cli's: no operator
        # sign-in reaches it, so the mode is refused before any run starts.
        return (
            "--use-operator-credentials is not supported for a Kiro Crew arm: its gateway "
            "signs in with Kiro Crew's own sign-in, never kiro-cli's; use an eval-only "
            "KIRO_API_KEY instead"
        )

    def argv(
        self,
        seed: str,
        repo: str,
        caps: Caps,
        model: str,
        tools: list[str],
        keep_open: bool = False,
    ) -> list[str]:
        from kiro_crew.platform_compat import isolated_python_argv

        cmd = isolated_python_argv("-P", "-m", "kiro_crew", "chat", "--headless", "-m", seed)
        cmd += [*self.mode_flags, "--approval-mode", "trust", "--cwd", repo]
        cmd += self._caps_flags(caps, keep_open)
        if model:
            cmd += ["--model", model]
        return cmd

    def followup_argv(
        self,
        seed: str,
        previous: str,
        repo: str,
        caps: Caps,
        model: str,
        tools: list[str],
        keep_open: bool = False,
    ) -> list[str]:
        """The next turn on the chat the round before left open (``--continue-slot``).

        The chat keeps the project, model and Trust the first round gave it.
        """
        from kiro_crew.platform_compat import isolated_python_argv

        slot = str((_last_json_object(previous) or {}).get("slot") or "")
        if not slot:
            raise ValueError("the round before named no chat to continue")
        cmd = isolated_python_argv("-P", "-m", "kiro_crew", "chat", "--headless", "-m", seed)
        cmd += [*self.mode_flags, "--continue-slot", slot]
        return cmd + self._caps_flags(caps, keep_open)

    @staticmethod
    def _caps_flags(caps: Caps, keep_open: bool) -> list[str]:
        cmd = ["--timeout", f"{caps.timeout_s:g}", "--budget", f"{caps.credits:g}", "--json"]
        return cmd + (["--keep-open"] if keep_open else [])

    def parse(self, returncode: int, stdout: str) -> ArmOutcome:
        payload = _last_json_object(stdout)
        if payload is None:
            return ArmOutcome("error", note=f"no --json result (exit {returncode})")
        status = str(payload.get("status") or "error")
        # An error before the agent ever answered (the chat was refused, the
        # agent was missing) means the harness did not start: the run says
        # nothing about the task. A CLI too old to report ``started`` stays scored.
        not_started = status == "error" and payload.get("started") is False
        events = payload.get("ask_events")
        # A chat the CLI could not close never saved its last turn's usage, so the
        # credits it counted are a floor, not the run's spend: unknown, not a number.
        unclosed = payload.get("unclosed")
        return ArmOutcome(
            "void" if status in _CREW_VOID_STATUSES or not_started else status,
            asks=int(payload.get("asks") or 0),
            ask_events=list(events) if isinstance(events, list) else [],
            cost=None if unclosed else _number(payload.get("credits")),
            cost_floor=_number(payload.get("credits")) if unclosed else None,
            cost_unit=self.cost_unit,
            agent=payload.get("agent") if isinstance(payload.get("agent"), dict) else None,
            note=str(payload.get("error") or ("" if status == "done" else status))[:500],
        )


class CrewConductorArm(CrewChatArm):
    name = "crew-conductor"
    mode_flags = ("--mode", "conductor", "--until-done")


class ClaudeCodeArm(Arm):
    name = "claude-code"
    env_keys = (
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_USE_BEDROCK",
        "AWS_BEARER_TOKEN_BEDROCK",
        "AWS_REGION",
    )
    cost_unit = "usd"
    # `total_cost_usd` carries the session's earlier cost across `--resume`.
    cumulative_cost = True

    def binary(self) -> str:
        """``claude`` by its real path: a PATH shim may not work under the run's HOME.

        Under the operator's own ``HOME`` (``--use-operator-credentials``) the shim
        works, so it is kept as found.
        """
        found = shutil.which("claude")
        if not found:
            return ""
        # Absolute either way: the arm starts in the task repo, not the caller's directory.
        return os.path.abspath(found) if self.operator_credentials else os.path.realpath(found)

    def unavailable(self) -> str:
        return "" if self.binary() else "claude is not on PATH"

    def operator_check(self, env: dict[str, str]) -> str:
        return _probe([self.binary()], ["-p", "say ok"], env)

    def missing_credential(self, env: dict[str, str]) -> str:
        if env.get("ANTHROPIC_API_KEY"):
            return ""
        if env.get("CLAUDE_CODE_USE_BEDROCK") and env.get("AWS_BEARER_TOKEN_BEDROCK"):
            return ""
        return (
            "neither ANTHROPIC_API_KEY nor CLAUDE_CODE_USE_BEDROCK with "
            "AWS_BEARER_TOKEN_BEDROCK is set (an eval-only key, §4.3)"
        )

    def argv(
        self,
        seed: str,
        repo: str,
        caps: Caps,
        model: str,
        tools: list[str],
        keep_open: bool = False,
    ) -> list[str]:
        cmd = [self.binary() or "claude", "-p", seed, "--output-format", "stream-json", "--verbose"]
        cmd += ["--permission-mode", "dontAsk", "--permission-prompts", "none"]
        cmd += ["--allowedTools", ",".join(tools), "--strict-mcp-config"]
        cmd += ["--max-budget-usd", f"{caps.usd:g}"]
        if model:
            cmd += ["--model", model]
        if self.effort:
            cmd += ["--effort", self.effort]
        return cmd

    def followup_argv(
        self,
        seed: str,
        previous: str,
        repo: str,
        caps: Caps,
        model: str,
        tools: list[str],
        keep_open: bool = False,
    ) -> list[str]:
        """The next turn of the session the round before ran (``--resume <session_id>``)."""
        session = ""
        for line in reversed(previous.splitlines()):
            obj = _json_line(line)
            if obj is not None and isinstance(obj.get("session_id"), str) and obj["session_id"]:
                session = obj["session_id"]
                break
        if not session:
            raise ValueError("the round before named no Claude Code session to resume")
        return [*self.argv(seed, repo, caps, model, tools), "--resume", session]

    def parse(self, returncode: int, stdout: str) -> ArmOutcome:
        events: list[dict[str, Any]] = []
        result: dict[str, Any] | None = None
        models: set[str] = set()
        for line in stdout.splitlines():
            obj = _json_line(line)
            if obj is None:
                continue
            if obj.get("type") == "result":
                result = obj
            elif obj.get("type") == "assistant":
                # Only an assistant message names a model that answered: the ``system``
                # (init) frame echoes the ``--model`` the run asked for.
                message = obj.get("message") or {}
                models.add(str(message.get("model") or ""))
                for block in message.get("content") or []:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool_use"
                        and block.get("name") in _CLAUDE_ASK_TOOLS
                    ):
                        events.append({"kind": "question", "text": str(block.get("name"))})
        # "<synthetic>" marks a message Claude Code wrote itself (an error notice).
        served = sorted(models - {"", "<synthetic>"})
        if result is None:
            return ArmOutcome(
                "error",
                ask_events=events,
                asks=len(events),
                note=f"no result line (exit {returncode})",
                models=served,
            )
        # In dontAsk mode a tool outside the allowed set is refused at once and the
        # agent carries on; no person is waited on, so a denial is not an ask.
        denials = result.get("permission_denials")
        refused = [
            {"tool": str((d.get("tool_name") if isinstance(d, dict) else "") or "denied")}
            for d in (denials if isinstance(denials, list) else [])
        ]
        subtype = str(result.get("subtype") or "")
        if subtype == "error_max_budget_usd":
            status = "budget"
        elif result.get("is_error") or subtype != "success":
            status = "error"
        else:
            status = "done"
        return ArmOutcome(
            status,
            asks=len(events),
            ask_events=events,
            cost=_number(result.get("total_cost_usd")),
            cost_unit=self.cost_unit,
            note="" if status == "done" else subtype,
            denials=refused,
            models=served,
        )


class NotBuiltArm(Arm):
    """An arm the RFC names that v1 does not drive yet: every run is VOID."""

    def __init__(self, name: str) -> None:
        self.name = name

    def unavailable(self) -> str:
        return f"{self.name} is not available in this version of kirocrew eval run"


ARMS: dict[str, Arm] = {
    arm.name: arm
    for arm in (
        CrewChatArm(),
        CrewConductorArm(),
        NotBuiltArm("kiro-cli-v3"),
        ClaudeCodeArm(),
        NotBuiltArm("codex"),
    )
}


def model_fault(pin: str, served: list[str]) -> str:
    """Why *served* (every model the run's turns name) is not the run's *pin*, or "".

    A run with a pin must name a model on every turn, and only that one: ``auto``, a
    turn with no model ("") or a fallback to another model means the arms did not run
    the same model, so the run says nothing the comparison can use. A Bedrock id
    (``global.anthropic.<pin>``) is the pin as Bedrock spells it, and a ``[1m]``
    suffix names the same model's long-context window. No pin, no check.
    """
    if not pin:
        return ""
    if not served:
        return f"no turn named the model it ran on (pin {pin})"
    base = pin.removesuffix("[1m]")
    bedrock = f"anthropic.{base}"

    def same(m: str) -> bool:
        m = m.removesuffix("[1m]")
        # ``auto`` names no model, so it never matches, not even a pin of ``auto``.
        return m != AUTO_MODEL and (m in (base, bedrock) or m.endswith(f".{bedrock}"))

    other = [m for m in served if not same(m)]
    if other:
        shown = ", ".join(repr(m) for m in other)
        return f"served {shown}, not the pinned {pin}"
    return ""


def operator_kiro_cli(env: dict[str, str]) -> str | None:
    """The kiro-cli a gateway session would run, as an absolute path (symlinks kept).

    One answer for the ``--use-operator-credentials`` preflight ``whoami`` and the
    runs' pinned ``KIROCREW_KIRO_BIN``, which start in other directories.
    """
    from kiro_crew.kiro_cli import resolve_kiro_cli

    found = resolve_kiro_cli(environ=env)
    return os.path.abspath(found) if found else None


#: Seconds a ``--use-operator-credentials`` sign-in probe may take.
_PROBE_TIMEOUT_S = 120.0


def _probe(cmd: list[str], args: list[str], env: dict[str, str]) -> str:
    """Run a fixed sign-in probe in the operator's env; "" on exit 0, else why not."""
    shown = " ".join([os.path.basename(cmd[0]), *(f'"{a}"' if " " in a else a for a in args)])
    try:
        # Its own process group, killed whole on every exit: a wrapper that forks the
        # real CLI must not leave it running with the operator's sign-in.
        proc = subprocess.Popen(
            [*cmd, *args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            **UTF8_TEXT,
        )
    except OSError as exc:
        return f"`{shown}` could not run: {exc}"
    try:
        # kiro-cli whoami may refresh a token; claude -p calls the model.
        out, err = proc.communicate(timeout=_PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return f"`{shown}` did not answer within {_PROBE_TIMEOUT_S:g} s"
    finally:
        try:
            platform_compat.kill_process_group(proc.pid, platform_compat.SIGKILL)
        except (OSError, ValueError):
            pass  # the group is already gone
        # Bounded reap, pipes closed: a child that left the group may still hold them.
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
    if proc.returncode != 0:
        tail = (err or out).strip().splitlines()[-1:] or [""]
        return f"`{shown}` failed (exit {proc.returncode}): {tail[0][:200]}"
    return ""


def _json_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def _last_json_object(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        obj = _json_line(line)
        if obj is not None:
            return obj
    return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
