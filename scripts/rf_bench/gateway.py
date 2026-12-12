"""Boot one isolated harness gateway from a chosen source tree against the fake ACP agent.

The gateway is the real ``kirocrew gateway --test-mode`` process from ``src``: own
throwaway ``KIROCREW_HOME`` and ``KIRO_HOME``, an OS-assigned port, and the packaged
fake ACP backend (``kiro_crew.testing.fake_acp_backend``) reached through
``KIROCREW_KIRO_BIN``, the seam the offline E2E suite uses. Nothing in the product
changes for a real backend.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Iterator

#: Matches the EC2 burst scripts (``burst.sh`` sets it before every run).
SHARING_MAX_SESSIONS = 64
#: What the test host ran (kiro-cli 3.6.2, engine 0.66.119); only the sharing gate reads them.
KIRO_CLI_VERSION = "3.6.2"
KAS_ENGINE_VERSION = "0.66.119"
#: ``kiro_prerequisite_identity_tracking.TEST_RIG_SPAWN_IDENTITY_ENV``, spelled
#: here because older trees (the calibration shas) do not define it.
SPAWN_IDENTITY_ENV = "KIROCREW_TEST_RIG_SPAWN_IDENTITY"
#: Where a signed-in install keeps the embedding model (``embeddings_settings``).
DEFAULT_EMBED_MODEL = Path.home() / ".kiro" / "crew" / "models" / "qwen3-embedding-0.6b.gguf"


def _import_from(src: Path) -> tuple[Any, Any]:
    """Import ``kiro_crew.testing`` from ``src``, never from whatever is installed."""
    sys.path.insert(0, str(src))
    for name in list(sys.modules):
        if name == "kiro_crew" or name.startswith("kiro_crew."):
            del sys.modules[name]
    harness = importlib.import_module("kiro_crew.testing.harness")
    fake = importlib.import_module("kiro_crew.testing.fake_acp_backend")
    loaded = Path(harness.__file__).resolve()
    if src.resolve() not in loaded.parents:
        raise SystemExit(f"rf-bench: imported {loaded}, expected under {src}")
    return harness, fake


def _seed_config(
    env: dict[str, str], _cwd: Path, extra: dict[str, Any], embed_model: Path | None
) -> None:
    if embed_model is not None:
        # A hard link, not a copy: the gateway finds the model where it would have
        # downloaded it, so memory embeds every turn as on the test host.
        models = Path(env["KIROCREW_HOME"]) / "models"
        models.mkdir(parents=True, exist_ok=True)
        try:
            os.link(embed_model, models / embed_model.name)
        except OSError:
            shutil.copy2(embed_model, models / embed_model.name)
    path = Path(env["KIROCREW_HOME"]) / "config.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    agent = doc.setdefault("agent", {})
    agent["chat_runtime_sharing_max_sessions"] = SHARING_MAX_SESSIONS
    for dotted, value in extra.items():
        node = doc
        *head, leaf = dotted.split(".")
        for part in head:
            node = node.setdefault(part, {})
        node[leaf] = value
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def _fake_kiro_cli(work: Path, fake: Any, frames: dict[str, int]) -> Path:
    """A launcher that runs the fake ACP agent and reports a real kiro-cli version.

    The chat-sharing gate shares a KAS process only when it can read kiro-cli's
    version and the engine kiro-cli unpacked (``relay_engine_version``); the
    packaged fake answers neither, so every chat would get its own process, which
    is not what the EC2 runs measured. The launcher answers ``--version`` and an
    engine manifest under ``XDG_DATA_HOME`` names a shareable engine; every other
    call is the fake itself.
    """
    engine = work / "xdg" / "kiro-cli" / "kas" / f"{KIRO_CLI_VERSION}-bench"
    manifest = engine.joinpath("node_modules", "@kiro", "agent", "package.json")
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"name": "@kiro/agent", "version": KAS_ENGINE_VERSION}))
    launcher = work / "kiro-cli"
    stub = Path(__file__).resolve().parent / "stub_agent.py"
    knobs = " ".join(f"{k}={int(v)}" for k, v in frames.items())
    launcher.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo "kiro-cli {KIRO_CLI_VERSION}"; exit 0; fi\n'
        f"exec env {knobs} {shlex.quote(sys.executable)} {shlex.quote(str(stub))} "
        f'{shlex.quote(str(Path(fake.__file__).resolve()))} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher


@contextlib.contextmanager
def boot(
    src: Path,
    work: Path,
    config: dict[str, Any],
    env_extra: dict[str, str],
    frames: dict[str, int],
    embed_model: Path | None = None,
) -> Iterator[Any]:
    """Yield a running ``GatewayHandle``; the gateway and its home are gone on exit.

    *frames* sizes the stub agent's readiness frames (``stub_agent.py``).
    """
    harness, fake = _import_from(src)
    keys = ("KIROCREW_KIRO_BIN", "XDG_DATA_HOME", SPAWN_IDENTITY_ENV, *env_extra)
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["KIROCREW_KIRO_BIN"] = str(_fake_kiro_cli(work, fake, frames))
    os.environ["XDG_DATA_HOME"] = str(work / "xdg")
    # One account era for every start, as a signed-in install has; without it a
    # test-mode gateway founds a process per chat (``read_spawn_identity``).
    os.environ[SPAWN_IDENTITY_ENV] = "rf-bench"
    os.environ.update(env_extra)
    try:
        with harness.spawn_feature_gateway(
            fixture="minimal",
            approval="reads",
            timeout=180,
            before_spawn=lambda env, cwd: _seed_config(env, cwd, config, embed_model),
        ) as handle:
            yield handle
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
